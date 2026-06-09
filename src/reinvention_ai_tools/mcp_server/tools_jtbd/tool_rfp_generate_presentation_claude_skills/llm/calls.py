from __future__ import annotations

import json
import os
import time
from typing import Any

import structlog
from pathlib import Path
import httpx

from reinvention_ai_tools.mcp_server.services.llm_usage_events import (
    LLMUsageEventContext,
    emit_llm_usage_event,
    extract_foundry_usage_details,
    extract_litellm_usage_details,
)

from .prompts import CONTEXT_EXTRACTION_SYSTEM, PPT_SKILLS_SYSTEM

logger = structlog.get_logger(__name__)

ANTHROPIC_VERSION = "2023-06-01"
SKILLS_BETA = "skills-2025-10-02"
CODE_EXEC_BETA = "code-execution-2025-08-25"
FILES_BETA = "files-api-2025-04-14"
BETAS = [CODE_EXEC_BETA, SKILLS_BETA, FILES_BETA]
CODE_EXECUTION_TOOL = {"type": "code_execution_20250825", "name": "code_execution"}

# ── LiteLLM configuration ───────────────────────────────────────────
# Standard LiteLLM calls (context extraction) use the OpenAI-compatible API.
# Skills generation uses the passthrough endpoint for Anthropic-native features.


def _resolve_litellm_base() -> str:
    """Resolve the LiteLLM proxy base URL from environment."""
    base = os.getenv("LLM_API_BASE", "").strip()
    if not base:
        raise RuntimeError("LLM_API_BASE is required for LiteLLM routing.")
    return base.rstrip("/")


def _resolve_litellm_api_key() -> str:
    """Resolve the LiteLLM API key from environment."""
    key = os.getenv("LLM_API_KEY", "").strip()
    if not key:
        raise RuntimeError("LLM_API_KEY is required for LiteLLM routing.")
    return key


def _resolve_skills_model() -> str:
    """Resolve the Claude model for passthrough skills generation."""
    model = os.getenv("CLAUDE_SKILLS_LLM", "").strip()
    if not model:
        raise RuntimeError(
            "CLAUDE_SKILLS_LLM is required (e.g. 'claude-sonnet-4-6'). "
            "Set it in .env for the passthrough skills generation model."
        )
    return model


def _resolve_litellm_claude_model() -> str:
    """Resolve the Claude model name as listed on LiteLLM (for standard API calls).

    Used for context extraction and non-skills LLM calls.
    Falls back to CLAUDE_SKILLS_LLM if not set.
    """
    model = os.getenv("CLAUDE_LITELLM_MODEL", "").strip()
    if not model:
        model = os.getenv("CLAUDE_SKILLS_LLM", "").strip()
    if not model:
        raise RuntimeError(
            "CLAUDE_LITELLM_MODEL (or CLAUDE_SKILLS_LLM) is required. "
            "Set the LiteLLM-listed model name (e.g. 'azure-claude-sonnet-4-6')."
        )
    return model


def _passthrough_base_url() -> str:
    """LiteLLM passthrough endpoint for Anthropic messages API."""
    return f"{_resolve_litellm_base()}/azure-anthropic"


def _files_base_url() -> str:
    """Custom upload endpoint for Anthropic-compatible file uploads."""
    return f"{_resolve_litellm_base()}/azure-anthropic-files"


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


def _coerce_stream_chunk_text(content: Any) -> str:
    """Normalize streamed chunk content from OpenAI-compatible SDKs into text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, bytes):
        return content.decode("utf-8", errors="replace")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
                continue
            if isinstance(item, bytes):
                parts.append(item.decode("utf-8", errors="replace"))
                continue

            text = getattr(item, "text", None)
            if text is None and isinstance(item, dict):
                text = item.get("text") or item.get("value")
            if isinstance(text, bytes):
                text = text.decode("utf-8", errors="replace")
            if text:
                parts.append(str(text))
        return "".join(parts)
    return str(content)


def _trim_prompt_text(text: str, *, max_chars: int, label: str) -> str:
    """Trim prompt text defensively to avoid provider context overflows."""
    trim_enabled = os.getenv("CLAUDE_PPT_ENABLE_PROMPT_TRIMMING", "").strip().lower() in {
        "1", "true", "yes", "on"
    }
    if not trim_enabled:
        return text
    if len(text) <= max_chars:
        return text
    logger.warning(
        "slide_mapping_prompt_trimmed",
        label=label,
        original_len=len(text),
        trimmed_len=max_chars,
    )
    return text[:max_chars]


async def _get_anthropic_client():
    """Create an AsyncAnthropic client routed through LiteLLM passthrough."""
    try:
        from anthropic import AsyncAnthropic
    except ImportError as exc:
        raise RuntimeError(f"anthropic SDK is required: {exc}") from exc

    api_key = _resolve_litellm_api_key()
    base_url = _passthrough_base_url()
    beta_value = ",".join(BETAS)

    return AsyncAnthropic(
        api_key=api_key,
        base_url=base_url,
        default_headers={
            "x-pass-anthropic-beta": beta_value,
            "x-pass-anthropic-version": ANTHROPIC_VERSION,
        },
    )


async def upload_file_to_foundry(
    *,
    filename: str,
    content: bytes,
    content_type: str | None = None,
    timeout_seconds: float = 120.0,
) -> str:
    """Upload a file via the custom Anthropic-compatible file upload endpoint."""
    # Generated by GitHub Copilot
    logger.info("litellm_file_upload_start", filename=filename, size_bytes=len(content))

    api_key = _resolve_litellm_api_key()
    upload_url = _files_base_url()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "x-pass-anthropic-beta": FILES_BETA,
        "x-pass-anthropic-version": ANTHROPIC_VERSION,
    }

    try:
        # Generated by GitHub Copilot
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(
                upload_url,
                headers=headers,
                files={"file": (filename, content, content_type or "application/octet-stream")},
            )
            response.raise_for_status()

        payload = response.json() if response.content else {}
        file_id = payload.get("id")
        if not file_id:
            raise RuntimeError(f"Upload succeeded but file id was missing in response: {payload}")

        logger.info("litellm_file_upload_done", filename=filename, file_id=file_id)
        return str(file_id)
    except Exception as exc:
        logger.error("litellm_file_upload_failed", filename=filename, error=str(exc))
        raise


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


async def _download_file_via_litellm(file_id: str, *, timeout_seconds: float = 60.0) -> tuple[bytes, str]:
    """Download a generated file via the custom file upload service.

    Returns (file_bytes, filename).
    """
    # Generated by GitHub Copilot
    logger.info("litellm_file_download_start", file_id=file_id)

    api_key = _resolve_litellm_api_key()
    content_url = f"{_files_base_url()}/{file_id}/content"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "x-pass-anthropic-beta": FILES_BETA,
        "x-pass-anthropic-version": ANTHROPIC_VERSION,
    }

    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.get(content_url, headers=headers)
            response.raise_for_status()
            data = response.content

        if not data:
            raise RuntimeError(f"Downloaded file is empty (file_id={file_id}).")

        # Prefer filename from Content-Disposition header when available.
        cd = response.headers.get("content-disposition", "")
        filename = ""
        if "filename=" in cd:
            parts = cd.split("filename=")
            if len(parts) > 1:
                filename = parts[1].strip().strip('"').strip("'")
        if not filename:
            filename = file_id

        logger.info("litellm_file_download_done", file_id=file_id, size_bytes=len(data), filename=filename)
        return data, filename
    except Exception as exc:
        logger.error("litellm_file_download_failed", file_id=file_id, error=str(exc))
        raise


async def extract_context_with_llm(
    *,
    prompt_text: str,
    model: str | None,
    temperature: float,
    max_tokens: int,
    observability_context: LLMUsageEventContext | None = None,
) -> str:
    """Use Claude via standard LiteLLM API to extract a concise executive briefing from evidence.

    This is a plain chat completion call (NOT passthrough/skills).
    Uses the OpenAI-compatible endpoint on LiteLLM with the listed Claude model.
    """
    try:
        from openai import AsyncOpenAI
    except ImportError as exc:
        raise RuntimeError(f"openai SDK is required for LiteLLM calls: {exc}") from exc

    resolved_model = _resolve_litellm_claude_model()
    api_key = _resolve_litellm_api_key()
    base_url = _resolve_litellm_base()

    client = AsyncOpenAI(api_key=api_key, base_url=base_url)

    logger.info(
        "context_extraction_llm_start",
        model=resolved_model,
        prompt_len=len(prompt_text),
        max_tokens=max_tokens,
    )

    collected_text: list[str] = []
    started_at = time.monotonic()
    call_context = (
        observability_context.with_updates(operation_name="extract_context_with_llm")
        if observability_context
        else None
    )
    try:
        stream = await client.chat.completions.create(
            model=resolved_model,
            max_tokens=max_tokens,
            temperature=temperature,
            messages=[
                {"role": "system", "content": CONTEXT_EXTRACTION_SYSTEM},
                {"role": "user", "content": prompt_text},
            ],
            stream=True,
        )
        async for chunk in stream:
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta and delta.content:
                chunk_text = _coerce_stream_chunk_text(delta.content)
                if chunk_text:
                    collected_text.append(chunk_text)
    except Exception as exc:
        await emit_llm_usage_event(
            context=call_context,
            provider="litellm",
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

    # Get usage from a non-streaming call is not available in stream mode,
    # so we estimate and log what we can.
    raw_text = "".join(collected_text)
    latency_ms = int((time.monotonic() - started_at) * 1000)

    await emit_llm_usage_event(
        context=call_context,
        provider="litellm",
        model_name=resolved_model,
        request_id=None,
        status="success",
        latency_ms=latency_ms,
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
        cost_usd="NA",
        cost_status="not_available",
    )

    logger.info(
        "context_extraction_llm_done",
        response_len=len(raw_text),
        latency_ms=latency_ms,
    )
    return raw_text.strip()


async def generate_slide_mapping_with_llm(
    *,
    prompt_text: str,
    system_prompt: str,
    temperature: float,
    max_tokens: int,
    observability_context: LLMUsageEventContext | None = None,
) -> str:
    """Generate slide mapping JSON via LiteLLM call using Sonnet.

    Uses non-streaming mode intentionally to avoid proxy/sdk stream chunk type
    inconsistencies observed in some environments (bytes vs str).
    """
    try:
        from openai import AsyncOpenAI
    except ImportError as exc:
        raise RuntimeError(f"openai SDK is required for LiteLLM calls: {exc}") from exc

    resolved_model = _resolve_litellm_claude_model()
    api_key = _resolve_litellm_api_key()
    base_url = _resolve_litellm_base()
    client = AsyncOpenAI(api_key=api_key, base_url=base_url)
    safe_system_prompt = _coerce_stream_chunk_text(system_prompt)
    safe_prompt_text = _coerce_stream_chunk_text(prompt_text)

    # Hard safety caps: keeps mapping robust even if upstream metadata expands unexpectedly.
    safe_system_prompt = _trim_prompt_text(
        safe_system_prompt,
        max_chars=180_000,
        label="system_prompt",
    )
    safe_prompt_text = _trim_prompt_text(
        safe_prompt_text,
        max_chars=180_000,
        label="user_prompt",
    )

    logger.info(
        "slide_mapping_llm_start",
        model=resolved_model,
        prompt_len=len(safe_prompt_text),
        max_tokens=max_tokens,
    )

    started_at = time.monotonic()
    call_context = (
        observability_context.with_updates(operation_name="generate_slide_mapping_with_llm")
        if observability_context
        else None
    )

    response = None
    last_exc: Exception | None = None
    used_structured_output = False
    for attempt_index, extra_kwargs in enumerate(
        (
            {"response_format": {"type": "json_object"}},
            {},
        ),
        start=1,
    ):
        try:
            response = await client.chat.completions.create(
                model=resolved_model,
                max_tokens=max_tokens,
                temperature=temperature,
                messages=[
                    {"role": "system", "content": safe_system_prompt},
                    {"role": "user", "content": safe_prompt_text},
                ],
                **extra_kwargs,
            )
            used_structured_output = attempt_index == 1
            break
        except Exception as exc:
            last_exc = exc
            if attempt_index == 1:
                logger.warning(
                    "slide_mapping_structured_output_failed",
                    error=str(exc),
                    error_type=type(exc).__name__,
                )
                continue

            await emit_llm_usage_event(
                context=call_context,
                provider="litellm",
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
                "slide_mapping_llm_call_error",
                error=str(exc),
                error_type=type(exc).__name__,
                prompt_type=type(prompt_text).__name__,
                system_prompt_type=type(system_prompt).__name__,
            )
            raise

    if response is None:
        assert last_exc is not None
        raise last_exc

    choice0 = response.choices[0] if getattr(response, "choices", None) else None
    content = choice0.message.content if choice0 is not None else ""
    raw_text = _coerce_stream_chunk_text(content).strip()
    finish_reason = getattr(choice0, "finish_reason", None) if choice0 is not None else None
    usage = getattr(response, "usage", None)
    prompt_tokens = getattr(usage, "prompt_tokens", None) if usage is not None else None
    completion_tokens = getattr(usage, "completion_tokens", None) if usage is not None else None
    total_tokens = getattr(usage, "total_tokens", None) if usage is not None else None
    latency_ms = int((time.monotonic() - started_at) * 1000)

    await emit_llm_usage_event(
        context=call_context,
        provider="litellm",
        model_name=resolved_model,
        request_id=None,
        status="success",
        latency_ms=latency_ms,
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
        cost_usd="NA",
        cost_status="not_available",
    )

    logger.info(
        "slide_mapping_llm_done",
        response_len=len(raw_text),
        latency_ms=latency_ms,
    )
    logger.info(
        "slide_mapping_response_diagnostics",
        structured_output=used_structured_output,
        finish_reason=finish_reason,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        open_curly=raw_text.count("{"),
        close_curly=raw_text.count("}"),
        quote_count=raw_text.count('"'),
        response_tail=raw_text[-200:].replace("\n", "\\n"),
    )
    if finish_reason in {"length", "max_tokens"}:
        logger.warning(
            "slide_mapping_response_truncated",
            finish_reason=finish_reason,
            response_len=len(raw_text),
            completion_tokens=completion_tokens,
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
    client = await _get_anthropic_client()
    resolved_model = _resolve_skills_model()
    if not skills:
        skills = [{"type": "anthropic", "skill_id": "pptx", "version": "latest"}]

    resolved_tools = tools if tools else []

    content_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
    for file_id in container_uploads or []:
        content_blocks.append({"type": "container_upload", "file_id": file_id})
    messages: list[dict[str, Any]] = [{"role": "user", "content": content_blocks}]
    container_payload: dict[str, Any] = {"skills": skills}

    # Skills/container require the beta API surface
    beta_messages = getattr(getattr(client, "beta", None), "messages", None)
    if not beta_messages:
        raise RuntimeError(
            "client.beta.messages is required for Skills/container usage. "
            "Upgrade the anthropic SDK or check the client configuration."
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
                provider="litellm_passthrough",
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
            provider="litellm_passthrough",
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

    data, filename = await _download_file_via_litellm(chosen_file_id)
    if not filename or filename == chosen_file_id:
        filename = default_filename

    logger.info("skills_file_downloaded", filename=filename, size_bytes=len(data))
    return data, filename
