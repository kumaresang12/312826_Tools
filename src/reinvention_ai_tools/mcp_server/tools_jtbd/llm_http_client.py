"""
Direct HTTP client for LLM chat completions via a LiteLLM proxy server.

All calls are routed to the LiteLLM proxy's OpenAI-compatible endpoint:

    POST {LLM_API_BASE}/v1/chat/completions
    x-litellm-api-key: <LLM_API_KEY>
    team-id: <team_id>          # optional — for tenant isolation

The public async entry-point ``async_chat_completion`` is a drop-in
replacement for the previous ``litellm.acompletion`` call-sites.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from reinvention_ai_tools.mcp_server.services.llm_usage_events import (
    LLMUsageEventContext,
    _request_id_from_headers,
    emit_llm_usage_event,
    extract_litellm_usage_details,
)

logger = logging.getLogger(__name__)

# Default per-request timeout (seconds).
_DEFAULT_TIMEOUT = 300.0


# ---------------------------------------------------------------------------
# Lightweight response model (mirrors the OpenAI / litellm response shape)
# ---------------------------------------------------------------------------

@dataclass
class _Message:
    content: str
    role: str = "assistant"


@dataclass
class _Choice:
    message: _Message
    index: int = 0
    finish_reason: str = "stop"


@dataclass
class _Usage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


@dataclass
class _CompletionResponse:
    choices: list[_Choice] = field(default_factory=list)
    id: str = ""
    model: str = ""
    usage: _Usage = field(default_factory=_Usage)
    response_cost: float | str | None = None
    request_id: str = ""

    @classmethod
    def from_json(
        cls,
        data: dict[str, Any],
        *,
        request_id: str = "",
        default_model: str = "",
    ) -> "_CompletionResponse":
        choices: list[_Choice] = []
        for raw in data.get("choices", []):
            msg = raw.get("message") or {}
            choices.append(
                _Choice(
                    message=_Message(
                        content=str(msg.get("content") or ""),
                        role=str(msg.get("role") or "assistant"),
                    ),
                    index=int(raw.get("index") or 0),
                    finish_reason=str(raw.get("finish_reason") or "stop"),
                )
            )
        usage = data.get("usage") or {}
        return cls(
            choices=choices,
            id=str(data.get("id") or request_id or ""),
            model=str(data.get("model") or default_model or ""),
            usage=_Usage(
                prompt_tokens=int(usage.get("prompt_tokens")) if usage.get("prompt_tokens") is not None else None,
                completion_tokens=int(usage.get("completion_tokens")) if usage.get("completion_tokens") is not None else None,
                total_tokens=int(usage.get("total_tokens")) if usage.get("total_tokens") is not None else None,
            ),
            response_cost=data.get("response_cost") if data.get("response_cost") is not None else data.get("cost"),
            request_id=request_id,
        )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def async_chat_completion(
    *,
    model: str,
    messages: list[dict[str, Any]],
    api_key: str = "",
    temperature: float = 0.2,
    max_tokens: int | None = None,
    api_base: str = "",
    api_version: str = "",
    team_id: str = "",
    observability_context: LLMUsageEventContext | None = None,
    # Accepted for call-site compatibility but not used
    custom_llm_provider: str | None = None,
    **_kwargs: Any,
) -> _CompletionResponse:
    """Send a chat-completion request to the LiteLLM proxy.

    The proxy exposes a standard OpenAI-compatible endpoint, so the model name
    is passed as-is in the request body (the proxy handles provider routing).
    Any ``azure/<deployment>`` or ``groq/<model>`` prefix is stripped so that
    the bare deployment/model name is forwarded to the proxy.

    Args:
        team_id: Optional LiteLLM team ID for tenant isolation.
                 When set, sent as the ``team-id`` request header.
    """
    api_base = (api_base or "").strip().rstrip("/")
    api_key = (api_key or "").strip()
    team_id = (team_id or "").strip()

    # Fall back to env vars if caller didn't supply them
    if not api_key:
        api_key = str(os.getenv("LLM_API_KEY") or os.getenv("LLMLITE_API_KEY") or "").strip()
    if not api_base:
        api_base = str(os.getenv("LLM_API_BASE") or "").strip().rstrip("/")
    if not team_id:
        team_id = str(os.getenv("LLM_TEAM_ID") or "").strip()

    # Strip any provider prefix (e.g. "azure/gpt-5.1-chat" → "gpt-5.1-chat")
    actual_model = model.split("/", 1)[1] if "/" in model else model

    url = f"{api_base}/v1/chat/completions"
    headers: dict[str, str] = {
        "accept": "application/json",
        "Content-Type": "application/json",
    }
    if api_key:
        headers["x-litellm-api-key"] = api_key
    if team_id:
        headers["team-id"] = team_id

    body: dict[str, Any] = {
        "model": actual_model,
        "messages": messages,
        "temperature": temperature,
    }
    if max_tokens is not None:
        body["max_tokens"] = max_tokens

    started_at = time.monotonic()
    async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT) as client:
        try:
            response = await client.post(url, headers=headers, json=body)
            response.raise_for_status()
        except Exception as exc:
            await emit_llm_usage_event(
                context=observability_context,
                provider="litellm",
                model_name=actual_model,
                request_id=None,
                status="failure",
                latency_ms=int((time.monotonic() - started_at) * 1000),
                input_tokens=None,
                output_tokens=None,
                total_tokens=None,
                cost_usd="NA",
                cost_status="not_available",
                error_type=type(exc).__name__,
                jwt_token=observability_context.jwt_token if observability_context else None,
            )
            raise

        try:
            response_data = response.json()
            usage_details = extract_litellm_usage_details(
                response_data=response_data,
                response_headers=response.headers,
                requested_model=actual_model,
            )
        except Exception as exc:
            await emit_llm_usage_event(
                context=observability_context,
                provider="litellm",
                model_name=actual_model,
                request_id=_request_id_from_headers(response.headers),
                status="failure",
                latency_ms=int((time.monotonic() - started_at) * 1000),
                input_tokens=None,
                output_tokens=None,
                total_tokens=None,
                cost_usd="NA",
                cost_status="not_available",
                error_type=type(exc).__name__,
                jwt_token=observability_context.jwt_token if observability_context else None,
            )
            raise

        await emit_llm_usage_event(
            context=observability_context,
            provider="litellm",
            model_name=usage_details["model_name"],
            request_id=usage_details["request_id"],
            status="success",
            latency_ms=int((time.monotonic() - started_at) * 1000),
            input_tokens=usage_details["input_tokens"],
            output_tokens=usage_details["output_tokens"],
            total_tokens=usage_details["total_tokens"],
            cost_usd=usage_details["cost_usd"],
            cost_status=usage_details["cost_status"],
            metadata={"team_id": team_id or None},
            jwt_token=observability_context.jwt_token if observability_context else None,
        )
        return _CompletionResponse.from_json(
            response_data,
            request_id=usage_details["request_id"] or "",
            default_model=usage_details["model_name"] or actual_model,
        )

