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
from dataclasses import dataclass, field
from typing import Any

import httpx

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
class _CompletionResponse:
    choices: list[_Choice] = field(default_factory=list)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "_CompletionResponse":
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
        return cls(choices=choices)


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

    async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT) as client:
        response = await client.post(url, headers=headers, json=body)
        response.raise_for_status()
        return _CompletionResponse.from_json(response.json())

