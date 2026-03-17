from __future__ import annotations

import base64
import json
import os
import re
from typing import Any

import structlog

from .prompts import EVIDENCE_STRUCTURING_SYSTEM, PPT_SKILLS_SYSTEM

logger = structlog.get_logger(__name__)

ANTHROPIC_VERSION = "2023-06-01"
SKILLS_BETA = "skills-2025-10-02"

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


def _resolve_foundry_model(default_model: str | None = None) -> str:
    return (
        os.getenv("ANTHROPIC_FOUNDRY_MODEL")
        or os.getenv("CLAUDE_FOUNDRY_MODEL")
        or default_model
        or "claude-opus-4-6-sbx"
    )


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


async def _foundry_client():
    api_key = _resolve_foundry_api_key()
    resource = _resolve_foundry_resource()
    if not api_key or not resource:
        raise RuntimeError("Foundry API key or resource missing (ANTHROPIC_FOUNDRY_API_KEY/RESOURCE).")
    try:
        from anthropic import AsyncAnthropicFoundry
    except Exception as exc:
        raise RuntimeError(f"anthropic SDK unavailable: {exc}") from exc
    return AsyncAnthropicFoundry(api_key=api_key, resource=resource)


async def build_structured_context_with_llm(
    *,
    prompt_text: str,
    model: str | None,
    temperature: float,
    max_tokens: int,
) -> dict[str, Any] | None:
    client = await _foundry_client()
    resolved_model = _resolve_foundry_model(model)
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


async def generate_ppt_payload_with_skills(
    *,
    prompt_text: str,
    model: str | None,
    temperature: float,
    max_tokens: int,
    skills: list[dict[str, str]] | None = None,
) -> dict[str, Any] | None:
    client = await _foundry_client()
    resolved_model = _resolve_foundry_model(model)
    payload: dict[str, Any] = {
        "model": resolved_model,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "system": PPT_SKILLS_SYSTEM,
        "messages": [{"role": "user", "content": prompt_text}],
    }
    if skills:
        payload["betas"] = [SKILLS_BETA]
        payload["container"] = {"skills": skills}

    response = await client.messages.create(**payload)
    raw_text = _extract_text_from_response(response)
    if not raw_text:
        return None
    try:
        return json.loads(_strip_json_fences(raw_text))
    except Exception as exc:
        logger.warning("ppt_payload_parse_failed", error=str(exc))
        return None
