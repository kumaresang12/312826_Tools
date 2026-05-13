from __future__ import annotations

import base64
import inspect
import json
import os
import re
import time
from typing import Any

import structlog
from pathlib import Path
import httpx

from reinvention_ai_tools.mcp_server.services.llm_usage_events import (
    LLMUsageEventContext,
    emit_llm_usage_event,
    extract_foundry_usage_details,
)

from .prompts import CONTEXT_EXTRACTION_SYSTEM, PPT_SKILLS_SYSTEM

logger = structlog.get_logger(__name__)

ANTHROPIC_VERSION = "2023-06-01"
SKILLS_BETA = "skills-2025-10-02"
CODE_EXEC_BETA = "code-execution-2025-08-25"
FILES_BETA = "files-api-2025-04-14"
# code_execution is only added when explicitly needed (e.g. data analysis uploads)
CODE_EXECUTION_TOOL = {"type": "code_execution_20250825", "name": "code_execution"}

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
    logger.info("foundry_file_upload_start", filename=filename, size_bytes=len(content), mime=mime)
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        response = await client.post(url, headers=headers, files=files)
        response.raise_for_status()
        payload = response.json()
    file_id = payload.get("id") or payload.get("file_id")
    if not file_id:
        raise RuntimeError("Files API response missing file id.")
    logger.info("foundry_file_upload_done", filename=filename, file_id=file_id)
    return str(file_id)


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


async def extract_context_with_llm(
    *,
    prompt_text: str,
    model: str | None,
    temperature: float,
    max_tokens: int,
    observability_context: LLMUsageEventContext | None = None,
) -> str:
    """Use the Foundry LLM to extract a concise executive briefing from evidence.

    Returns a plain-text briefing that can be passed directly to Claude Skills
    for file generation, keeping the Skills prompt small.
    """
    client = await _foundry_client()
    resolved_model = _resolve_foundry_model()

    logger.info(
        "context_extraction_llm_start",
        model=resolved_model,
        prompt_len=len(prompt_text),
        max_tokens=max_tokens,
    )

    collected_text: list[str] = []
    response: Any | None = None
    started_at = time.monotonic()
    call_context = (
        observability_context.with_updates(operation_name="extract_context_with_llm")
        if observability_context
        else None
    )
    try:
        async with client.messages.stream(
            model=resolved_model,
            max_tokens=max_tokens,
            temperature=temperature,
            system=CONTEXT_EXTRACTION_SYSTEM,
            messages=[{"role": "user", "content": prompt_text}],
        ) as stream:
            async for text in stream.text_stream:
                collected_text.append(text)
            response = await stream.get_final_message()
    except Exception as exc:
        await emit_llm_usage_event(
            context=call_context,
            provider="ms_foundry",
            model_name=resolved_model,
            request_id=None,
            status="failure",
            latency_ms=int((time.monotonic() - started_at) * 1000),
            input_tokens=None,
            output_tokens=None,
            total_tokens=None,
            cost_usd="NA",
            cost_status="not_available",
            error_type=type(exc).__name__,
        )
        logger.error(
            "context_extraction_llm_stream_error",
            error=str(exc),
            error_type=type(exc).__name__,
        )
        raise

    usage_details = extract_foundry_usage_details(response=response, requested_model=resolved_model)
    await emit_llm_usage_event(
        context=call_context,
        provider="ms_foundry",
        model_name=usage_details["model_name"],
        request_id=usage_details["request_id"],
        status="success",
        latency_ms=int((time.monotonic() - started_at) * 1000),
        input_tokens=usage_details["input_tokens"],
        output_tokens=usage_details["output_tokens"],
        total_tokens=usage_details["total_tokens"],
        cost_usd=usage_details["cost_usd"],
        cost_status=usage_details["cost_status"],
    )

    raw_text = "".join(collected_text)
    logger.info(
        "context_extraction_llm_done",
        response_len=len(raw_text),
    )
    return raw_text.strip()


async def generate_file_with_skills(
    *,
    prompt_text: str,
    temperature: float,
    max_tokens: int,
    system_prompt: str | None = None,
    skills: list[dict[str, str]] | None = None,
    container_uploads: list[str] | None = None,
    tools: list[dict[str, str]] | None = None,
    default_filename: str = "claude_skills_output",
    continuation_message: str = "Please continue and finish generating the output file.",
    observability_context: LLMUsageEventContext | None = None,
) -> tuple[bytes, str]:
    client = await _foundry_client()
    resolved_model = _resolve_foundry_model()
    if not skills:
        skills = [{"type": "anthropic", "skill_id": "pptx", "version": "latest"}]

    # Only include tools that were explicitly requested
    resolved_tools = tools if tools else []

    content_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
    for file_id in container_uploads or []:
        content_blocks.append({"type": "container_upload", "file_id": file_id})
    messages: list[dict[str, Any]] = [{"role": "user", "content": content_blocks}]
    container_payload: dict[str, Any] = {"skills": skills}

    # Skills/container require the beta API surface – fail fast if unavailable.
    beta_messages = getattr(getattr(client, "beta", None), "messages", None)
    if not beta_messages:
        raise RuntimeError(
            "client.beta.messages is required for Skills/container usage. "
            "Upgrade the anthropic SDK or check the Foundry client configuration."
        )
    messages_client = beta_messages
    client_label = "beta.messages"

    logger.info(
        "skills_generation_start",
        model=resolved_model,
        prompt_len=len(prompt_text),
        skills=[s.get("skill_id") for s in skills],
        container_uploads_count=len(container_uploads or []),
        messages_client=client_label,
    )

    # code_execution is mandatory when using container/skills (API requirement).
    # Always include it in tools and betas.
    all_tools = list(resolved_tools) if resolved_tools else []
    if not any(t.get("name") == "code_execution" for t in all_tools):
        all_tools.insert(0, CODE_EXECUTION_TOOL)

    call_kwargs: dict[str, Any] = dict(
        model=resolved_model,
        max_tokens=max_tokens,
        temperature=temperature,
        container=container_payload,
        system=system_prompt or PPT_SKILLS_SYSTEM,
        messages=messages,
        tools=all_tools,
        betas=[CODE_EXEC_BETA, SKILLS_BETA, FILES_BETA],
    )

    async def _run_stream_call(*, stream_kwargs: dict[str, Any], phase: str, continuation_index: int | None = None) -> Any:
        started_at = time.monotonic()
        call_context = (
            observability_context.with_updates(
                operation_name="generate_file_with_skills",
                metadata={"phase": phase, "continuation_index": continuation_index},
            )
            if observability_context
            else None
        )
        try:
            async with messages_client.stream(**stream_kwargs) as stream:
                response_local = await stream.get_final_message()
        except Exception as exc:
            await emit_llm_usage_event(
                context=call_context,
                provider="ms_foundry",
                model_name=resolved_model,
                request_id=None,
                status="failure",
                latency_ms=int((time.monotonic() - started_at) * 1000),
                input_tokens=None,
                output_tokens=None,
                total_tokens=None,
                cost_usd="NA",
                cost_status="not_available",
                error_type=type(exc).__name__,
                metadata={"client": client_label},
            )
            raise

        usage_details = extract_foundry_usage_details(response=response_local, requested_model=resolved_model)
        await emit_llm_usage_event(
            context=call_context,
            provider="ms_foundry",
            model_name=usage_details["model_name"],
            request_id=usage_details["request_id"],
            status="success",
            latency_ms=int((time.monotonic() - started_at) * 1000),
            input_tokens=usage_details["input_tokens"],
            output_tokens=usage_details["output_tokens"],
            total_tokens=usage_details["total_tokens"],
            cost_usd=usage_details["cost_usd"],
            cost_status=usage_details["cost_status"],
            metadata={
                "client": client_label,
                "stop_reason": getattr(response_local, "stop_reason", None),
            },
        )
        return response_local

    # ── Initial call (streaming to avoid 10-min SDK hard limit) ──────
    try:
        response = await _run_stream_call(stream_kwargs=call_kwargs, phase="initial")
        logger.info(
            "skills_initial_response",
            stop_reason=getattr(response, "stop_reason", None),
        )
    except Exception as exc:
        logger.error(
            "skills_stream_error",
            error=str(exc),
            error_type=type(exc).__name__,
            client=client_label,
        )
        raise

    # ── Continuation loop (streaming) ────────────────────────────────
    continuation_count = 0
    max_tokens_retries = 0
    _MAX_TOKEN_RETRIES = 2
    _MAX_PAUSE_TURN_CONTINUATIONS = 8
    while getattr(response, "stop_reason", None) in {"pause_turn", "max_tokens"}:
        stop_reason = getattr(response, "stop_reason", None)

        if stop_reason == "max_tokens":
            max_tokens_retries += 1
            if max_tokens_retries > _MAX_TOKEN_RETRIES:
                logger.warning(
                    "skills_max_token_retries_exhausted",
                    retries=max_tokens_retries - 1,
                    hint="Increase max_tokens or reduce prompt size",
                )
                break
            # Bump token budget on retry to avoid hitting the same ceiling
            max_tokens = min(max_tokens * 2, 32_768)
            logger.info(
                "skills_max_tokens_retry",
                retry=max_tokens_retries,
                new_max_tokens=max_tokens,
            )

        if continuation_count >= _MAX_PAUSE_TURN_CONTINUATIONS:
            logger.warning("skills_max_continuations_reached", count=continuation_count)
            break
        continuation_count += 1
        logger.info(
            "skills_continuation",
            iteration=continuation_count,
            stop_reason=stop_reason,
        )
        if stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
        if stop_reason == "max_tokens":
            assistant_text_blocks = _extract_text_blocks(response.content)
            if assistant_text_blocks:
                messages.append({"role": "assistant", "content": assistant_text_blocks})
            messages.append(
                {
                    "role": "user",
                    "content": continuation_message,
                }
            )

        cont_kwargs = dict(
            model=resolved_model,
            max_tokens=max_tokens,
            temperature=temperature,
            container={"id": response.container.id, "skills": skills},
            system=system_prompt or PPT_SKILLS_SYSTEM,
            messages=messages,
            tools=all_tools,
            betas=[CODE_EXEC_BETA, SKILLS_BETA, FILES_BETA],
        )

        try:
            response = await _run_stream_call(
                stream_kwargs=cont_kwargs,
                phase="continuation",
                continuation_index=continuation_count,
            )
        except Exception as exc:
            logger.error(
                "skills_continuation_error",
                iteration=continuation_count,
                error=str(exc),
                error_type=type(exc).__name__,
            )
            raise

    logger.info(
        "skills_generation_complete",
        final_stop_reason=getattr(response, "stop_reason", None),
        continuations=continuation_count,
    )

    payload = (
        response.model_dump(mode="json")
        if hasattr(response, "model_dump")
        else json.loads(str(response))
    )
    file_ids = _extract_file_ids(payload)
    if not file_ids:
        try:
            debug_dir = Path(os.getenv("CLAUDE_SKILLS_DEBUG_DIR") or os.getcwd())
            debug_dir.mkdir(parents=True, exist_ok=True)
            debug_path = debug_dir / "claude_skills_last_response.json"
            debug_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            logger.warning("skills_response_no_file_ids", debug_path=str(debug_path))
        except Exception:
            pass
        raise RuntimeError("No generated file IDs found in Claude skills response.")

    chosen_file_id = file_ids[0]
    logger.info("skills_downloading_file", file_id=chosen_file_id, total_files=len(file_ids))

    filename = default_filename
    files_client = getattr(getattr(client, "beta", None), "files", None) or getattr(client, "files", None)
    if not files_client:
        raise RuntimeError("Files API is unavailable on the Foundry client.")
    try:
        metadata = await files_client.retrieve_metadata(file_id=chosen_file_id, betas=[FILES_BETA])
        if getattr(metadata, "filename", None):
            filename = metadata.filename
    except Exception as exc:
        logger.warning("skills_file_metadata_failed", file_id=chosen_file_id, error=str(exc))

    content = await files_client.download(file_id=chosen_file_id, betas=[FILES_BETA])
    if hasattr(content, "read"):
        data = content.read()
        if inspect.isawaitable(data):
            data = await data
    else:
        data = bytes(content)
    if not data:
        raise RuntimeError("Downloaded file is empty.")
    logger.info("skills_file_downloaded", filename=filename, size_bytes=len(data))
    return data, filename
