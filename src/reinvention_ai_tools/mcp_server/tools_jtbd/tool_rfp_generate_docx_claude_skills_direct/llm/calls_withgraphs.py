from __future__ import annotations

import base64
import inspect
import json
import os
import re
from typing import Any

import structlog
from pathlib import Path
import httpx

from .prompts import DIRECT_DOCX_SKILLS_SYSTEM, DOCUMENT_DRAFT_SYSTEM, EVIDENCE_STRUCTURING_SYSTEM

logger = structlog.get_logger(__name__)

ANTHROPIC_VERSION = "2023-06-01"
SKILLS_BETA = "skills-2025-10-02"
CODE_EXEC_BETA = "code-execution-2025-08-25"
FILES_BETA = "files-api-2025-04-14"
TOOLS = [{"type": "code_execution_20250825", "name": "code_execution"}]

try:
    import boto3
    from botocore.exceptions import ClientError

    _HAS_BOTO3 = True
except ImportError:
    boto3 = None
    ClientError = Exception
    _HAS_BOTO3 = False


def _resolve_foundry_resource() -> str | None:
    resource = os.getenv("ANTHROPIC_FOUNDRY_RESOURCE")
    if resource:
        return resource.strip()
    base = os.getenv("ANTHROPIC_FOUNDRY_BASE_URL") or os.getenv("ANTHROPIC_FOUNDRY_API_BASE")
    if not base:
        return None
    match = re.match(r"https://([a-z0-9-]+)\\.services\\.ai\\.azure\\.com/anthropic/?", base.strip(), re.I)
    if match:
        return match.group(1)
    return None


def _resolve_foundry_base_url() -> str:
    base = os.getenv("ANTHROPIC_FOUNDRY_BASE_URL") or os.getenv("ANTHROPIC_FOUNDRY_API_BASE")
    if base:
        return base.rstrip("/")
    resource = _resolve_foundry_resource()
    if not resource:
        raise RuntimeError("Foundry base URL or resource missing (ANTHROPIC_FOUNDRY_BASE_URL/RESOURCE).")
    return f"https://{resource}.services.ai.azure.com/anthropic"


def _get_secret_from_aws(secret_name: str, region_name: str) -> str | None:
    if not _HAS_BOTO3:
        raise RuntimeError("boto3 is required for AWS Secrets Manager access.")
    session = boto3.session.Session()
    client = session.client(service_name="secretsmanager", region_name=region_name)
    try:
        response = client.get_secret_value(SecretId=secret_name)
    except ClientError:
        raise
    secret = response.get("SecretString")
    if secret:
        return secret
    binary = response.get("SecretBinary")
    if binary:
        try:
            return base64.b64decode(binary).decode("utf-8")
        except Exception:
            return None
    return None


def _resolve_foundry_api_key() -> str | None:
    api_key = (
        os.getenv("ANTHROPIC_FOUNDRY_API_KEY")
        or os.getenv("ANTHROPIC_API_KEY")
        or os.getenv("LLM_API_KEY")
    )
    if api_key:
        return api_key

    secret_name = os.getenv("ANTHROPIC_FOUNDRY_API_KEY_SECRET_NAME") or os.getenv(
        "ANTHROPIC_API_KEY_SECRET_NAME"
    )
    if not secret_name:
        return None
    region_name = (
        os.getenv("AWS_SECRETS_REGION")
        or os.getenv("AWS_REGION")
        or os.getenv("AWS_DEFAULT_REGION")
        or "us-east-1"
    )
    try:
        secret = _get_secret_from_aws(secret_name, region_name)
    except Exception as exc:
        logger.warning("aws_secret_fetch_failed", secret_name=secret_name, error=str(exc))
        return None
    if not secret:
        return None
    try:
        parsed = json.loads(secret)
        if isinstance(parsed, dict):
            for key in ("api_key", "anthropic_api_key", "key", "value", "secret"):
                if parsed.get(key):
                    return str(parsed[key]).strip()
    except Exception:
        pass
    return str(secret).strip() if secret else None


def _resolve_foundry_model() -> str:
    model = os.getenv("ANTHROPIC_FOUNDRY_MODEL") or os.getenv("CLAUDE_FOUNDRY_MODEL")
    if not model:
        raise RuntimeError(
            "Foundry model missing (set ANTHROPIC_FOUNDRY_MODEL or CLAUDE_FOUNDRY_MODEL in .env)."
        )
    return model


def _extract_text_from_response(response: Any) -> str:
    if response is None:
        return ""
    content = getattr(response, "content", None)
    if content is None and isinstance(response, dict):
        content = response.get("content")
    if isinstance(content, list):
        parts = []
        for item in content:
            text = getattr(item, "text", None)
            if text is None and isinstance(item, dict):
                text = item.get("text")
            if text:
                parts.append(str(text))
        return "\n".join(parts).strip()
    if isinstance(content, str):
        return content.strip()
    return ""


def _strip_json_fences(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"^```(?:json)?", "", text.strip(), flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"```$", "", cleaned).strip()
    return cleaned


async def upload_file_to_foundry(
    *,
    filename: str,
    content: bytes,
    content_type: str | None = None,
    timeout_seconds: float = 120.0,
) -> str:
    api_key = _resolve_foundry_api_key()
    if not api_key:
        raise RuntimeError("Foundry API key missing (ANTHROPIC_FOUNDRY_API_KEY).")
    base_url = _resolve_foundry_base_url()
    url = f"{base_url.rstrip('/')}/v1/files"
    headers = {
        "x-api-key": api_key,
        "api-key": api_key,
        "anthropic-version": ANTHROPIC_VERSION,
        "anthropic-beta": FILES_BETA,
    }
    mime = content_type or "application/octet-stream"
    files = {"file": (filename, content, mime)}
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        response = await client.post(url, headers=headers, files=files)
        response.raise_for_status()
        payload = response.json()
    file_id = payload.get("id") or payload.get("file_id")
    if not file_id:
        raise RuntimeError("Files API response missing file id.")
    return str(file_id)


def _extract_text_blocks(content: Any) -> list[dict[str, str]]:
    text_blocks: list[dict[str, str]] = []
    if not isinstance(content, list):
        return text_blocks
    for block in content:
        if isinstance(block, dict):
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                text_blocks.append({"type": "text", "text": block["text"]})
            continue
        block_type = getattr(block, "type", None)
        block_text = getattr(block, "text", None)
        if block_type == "text" and isinstance(block_text, str):
            text_blocks.append({"type": "text", "text": block_text})
    return text_blocks


def _extract_file_ids(payload: Any) -> list[str]:
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            file_id = node.get("file_id")
            if isinstance(file_id, str) and file_id:
                found.add(file_id)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    return sorted(found)


async def _foundry_client():
    api_key = _resolve_foundry_api_key()
    base_url = os.getenv("ANTHROPIC_FOUNDRY_BASE_URL") or os.getenv("ANTHROPIC_FOUNDRY_API_BASE")
    if not api_key:
        raise RuntimeError("Foundry API key missing (ANTHROPIC_FOUNDRY_API_KEY).")
    if not base_url and not _resolve_foundry_resource():
        raise RuntimeError("Foundry base URL or resource missing (ANTHROPIC_FOUNDRY_BASE_URL/RESOURCE).")
    try:
        from anthropic import AsyncAnthropicFoundry
    except Exception as exc:
        raise RuntimeError(f"anthropic SDK unavailable: {exc}") from exc
    if base_url:
        # Prevent SDK conflict if resource is also set in env.
        os.environ.pop("ANTHROPIC_FOUNDRY_RESOURCE", None)
        return AsyncAnthropicFoundry(api_key=api_key, base_url=base_url)
    resource = _resolve_foundry_resource()
    return AsyncAnthropicFoundry(api_key=api_key, resource=resource)


async def build_structured_context_with_llm(
    *,
    prompt_text: str,
    model: str | None,
    temperature: float,
    max_tokens: int,
) -> dict[str, Any] | None:
    client = await _foundry_client()
    resolved_model = _resolve_foundry_model()
    response = await client.messages.create(
        model=resolved_model,
        max_tokens=max_tokens,
        temperature=temperature,
        system=EVIDENCE_STRUCTURING_SYSTEM,
        messages=[{"role": "user", "content": prompt_text}],
    )
    raw_text = _extract_text_from_response(response)
    if not raw_text:
        return None
    try:
        return json.loads(_strip_json_fences(raw_text))
    except Exception as exc:
        logger.warning("structured_context_parse_failed", error=str(exc))
        return None


async def generate_document_payload_with_llm(
    *,
    prompt_text: str,
    temperature: float,
    max_tokens: int,
    container_uploads: list[str] | None = None,
) -> dict[str, Any] | None:
    """Generate strict JSON for local DOCX rendering."""
    client = await _foundry_client()
    resolved_model = _resolve_foundry_model()

    content_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
    for file_id in container_uploads or []:
        content_blocks.append({"type": "container_upload", "file_id": file_id})
    messages: list[dict[str, Any]] = [{"role": "user", "content": content_blocks}]

    messages_client = getattr(getattr(client, "beta", None), "messages", None) or client.messages

    def _request_kwargs(previous_response: Any | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": resolved_model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "betas": [CODE_EXEC_BETA, FILES_BETA],
            "system": DOCUMENT_DRAFT_SYSTEM,
            "messages": messages,
            "tools": TOOLS,
        }
        container_id = getattr(getattr(previous_response, "container", None), "id", None)
        if container_id:
            kwargs["container"] = {"id": container_id}
        return kwargs

    response = await messages_client.create(**_request_kwargs())

    continuation_count = 0
    while getattr(response, "stop_reason", None) in {"pause_turn", "max_tokens"}:
        if continuation_count >= 8:
            break
        continuation_count += 1
        stop_reason = getattr(response, "stop_reason", None)
        if stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
        if stop_reason == "max_tokens":
            assistant_text_blocks = _extract_text_blocks(response.content)
            if assistant_text_blocks:
                messages.append({"role": "assistant", "content": assistant_text_blocks})
            messages.append(
                {
                    "role": "user",
                    "content": "Please continue and return only the remaining strict JSON for the DOCX document payload.",
                }
            )
        response = await messages_client.create(**_request_kwargs(response))

    raw_text = _extract_text_from_response(response)
    if not raw_text:
        return None
    cleaned = _strip_json_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
    except Exception as exc:
        try:
            debug_dir = Path(os.getenv("CLAUDE_SKILLS_DEBUG_DIR") or os.getcwd())
            debug_dir.mkdir(parents=True, exist_ok=True)
            debug_path = debug_dir / "claude_docx_last_response.txt"
            debug_path.write_text(cleaned, encoding="utf-8")
            logger.warning("document_payload_parse_failed", debug_path=str(debug_path), error=str(exc))
        except Exception:
            logger.warning("document_payload_parse_failed", error=str(exc))
        return None
    return parsed if isinstance(parsed, dict) else None


async def generate_docx_with_skills(
    *,
    prompt_text: str,
    temperature: float,
    max_tokens: int,
    skills: list[dict[str, str]] | None = None,
    container_uploads: list[str] | None = None,
) -> tuple[bytes, str]:
    """Generate a DOCX artifact directly through Claude skills and return bytes + filename."""
    client = await _foundry_client()
    resolved_model = _resolve_foundry_model()
    if not skills:
        skills = [{"type": "anthropic", "skill_id": "docx", "version": "latest"}]

    content_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
    for file_id in container_uploads or []:
        content_blocks.append({"type": "container_upload", "file_id": file_id})
    messages: list[dict[str, Any]] = [{"role": "user", "content": content_blocks}]
    container_payload: dict[str, Any] = {"skills": skills}

    messages_client = getattr(getattr(client, "beta", None), "messages", None) or client.messages
    response = await messages_client.create(
        model=resolved_model,
        max_tokens=max_tokens,
        temperature=temperature,
        betas=[CODE_EXEC_BETA, SKILLS_BETA, FILES_BETA],
        container=container_payload,
        system=DIRECT_DOCX_SKILLS_SYSTEM,
        messages=messages,
        tools=TOOLS,
    )

    # Track cumulative token usage across continuations
    total_input_tokens = getattr(response.usage, "input_tokens", 0) if hasattr(response, "usage") else 0
    total_output_tokens = getattr(response.usage, "output_tokens", 0) if hasattr(response, "usage") else 0

    continuation_count = 0
    while getattr(response, "stop_reason", None) in {"pause_turn", "max_tokens"}:
        if continuation_count >= 3:
            break
        continuation_count += 1
        stop_reason = getattr(response, "stop_reason", None)
        if stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
        if stop_reason == "max_tokens":
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Please continue and return exactly one DOCX file artifact now. "
                        "Do not use code execution tools; produce only the file artifact."
                    ),
                }
            )
        response = await messages_client.create(
            model=resolved_model,
            max_tokens=max_tokens,
            temperature=temperature,
            betas=[CODE_EXEC_BETA, SKILLS_BETA, FILES_BETA],
            container={"id": response.container.id, "skills": skills},
            system=DIRECT_DOCX_SKILLS_SYSTEM,
            messages=messages,
            tools=TOOLS,
        )

        # Accumulate token usage from continuations
        if hasattr(response, "usage"):
            total_input_tokens += getattr(response.usage, "input_tokens", 0)
            total_output_tokens += getattr(response.usage, "output_tokens", 0)

    payload = (
        response.model_dump(mode="json")
        if hasattr(response, "model_dump")
        else json.loads(str(response))
    )

    # Log usage metrics with estimated cost (Claude 3 Opus pricing: $15/1M input, $45/1M output)
    estimated_cost = (total_input_tokens * 15 + total_output_tokens * 45) / 1_000_000
    logger.info(
        "docx_direct_generation_usage",
        input_tokens=total_input_tokens,
        output_tokens=total_output_tokens,
        total_tokens=total_input_tokens + total_output_tokens,
        estimated_cost_usd=round(estimated_cost, 6),
        continuations=continuation_count,
    )
    file_ids = _extract_file_ids(payload)
    if not file_ids:
        # Recovery attempt: ask for a file-only DOCX output in a fresh follow-up turn.
        try:
            recovery_messages = [
                {
                    "role": "user",
                    "content": (
                        "Generate and attach exactly one .docx file artifact now using the docx skill. "
                        "Do not return plain text, JSON, or markdown."
                    ),
                }
            ]
            recovery_response = await messages_client.create(
                model=resolved_model,
                max_tokens=max_tokens,
                temperature=temperature,
                betas=[CODE_EXEC_BETA, SKILLS_BETA, FILES_BETA],
                container={"id": response.container.id, "skills": skills},
                system=DIRECT_DOCX_SKILLS_SYSTEM,
                messages=recovery_messages,
                tools=TOOLS,
            )
            recovery_payload = (
                recovery_response.model_dump(mode="json")
                if hasattr(recovery_response, "model_dump")
                else json.loads(str(recovery_response))
            )
            file_ids = _extract_file_ids(recovery_payload)
            if file_ids:
                payload = recovery_payload
                response = recovery_response
        except Exception as exc:
            logger.warning("direct_docx_recovery_attempt_failed", error=str(exc))

    if not file_ids:
        try:
            debug_dir = Path(os.getenv("CLAUDE_SKILLS_DEBUG_DIR") or os.getcwd())
            debug_dir.mkdir(parents=True, exist_ok=True)
            debug_path = debug_dir / "claude_docx_direct_last_response.json"
            debug_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            logger.warning("direct_docx_response_no_file_ids", debug_path=str(debug_path))
        except Exception:
            pass
        raise RuntimeError("No generated file IDs found in Claude skills response.")

    chosen_file_id = file_ids[0]
    filename = "claude_skills_document.docx"
    files_client = getattr(getattr(client, "beta", None), "files", None) or getattr(client, "files", None)
    if not files_client:
        raise RuntimeError("Files API is unavailable on the Foundry client.")
    try:
        metadata = await files_client.retrieve_metadata(file_id=chosen_file_id, betas=[FILES_BETA])
        if getattr(metadata, "filename", None):
            filename = metadata.filename
    except Exception as exc:
        logger.warning("direct_docx_file_metadata_failed", file_id=chosen_file_id, error=str(exc))

    content = await files_client.download(file_id=chosen_file_id, betas=[FILES_BETA])
    if hasattr(content, "read"):
        data = content.read()
        if inspect.isawaitable(data):
            data = await data
    else:
        data = bytes(content)
    if not data:
        raise RuntimeError("Downloaded DOCX file is empty.")
    return data, filename
