from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

import structlog

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class LLMUsageEventContext:
    execution_context: Any | None = None
    tool_id: str | None = None
    metadata: dict[str, Any] | None = None

    def with_updates(self, **updates: Any) -> "LLMUsageEventContext":
        metadata = dict(self.metadata or {})
        new_metadata = updates.pop("metadata", None)
        if isinstance(new_metadata, dict):
            metadata.update(new_metadata)
        if updates:
            metadata.update(updates)
        return replace(self, metadata=metadata)


async def emit_llm_usage_event(
    *,
    context: LLMUsageEventContext | None,
    provider: str,
    model_name: str,
    request_id: str | None,
    status: str,
    latency_ms: int | None,
    input_tokens: int | None,
    output_tokens: int | None,
    total_tokens: int | None,
    cost_usd: str | float | int | None,
    cost_status: str,
    error_type: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Best-effort telemetry hook; safe to no-op if no backend event sink is configured."""
    try:
        payload = {
            "provider": provider,
            "model_name": model_name,
            "request_id": request_id,
            "status": status,
            "latency_ms": latency_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
            "cost_usd": cost_usd,
            "cost_status": cost_status,
            "error_type": error_type,
            "metadata": metadata or {},
            "context": context.metadata if context else {},
            "tool_id": context.tool_id if context else None,
        }
        logger.debug("llm_usage_event", **payload)
    except Exception:
        pass


def extract_foundry_usage_details(*, response: Any, requested_model: str) -> dict[str, Any]:
    usage = getattr(response, "usage", None)
    return {
        "model_name": getattr(response, "model", None) or requested_model,
        "request_id": getattr(response, "id", None),
        "input_tokens": getattr(usage, "input_tokens", None) if usage is not None else None,
        "output_tokens": getattr(usage, "output_tokens", None) if usage is not None else None,
        "total_tokens": getattr(usage, "total_tokens", None) if usage is not None else None,
        "cost_usd": "NA",
        "cost_status": "not_available",
    }


def extract_litellm_usage_details(*, response: Any, requested_model: str) -> dict[str, Any]:
    usage = getattr(response, "usage", None)
    return {
        "model_name": getattr(response, "model", None) or requested_model,
        "request_id": getattr(response, "id", None),
        "input_tokens": getattr(usage, "prompt_tokens", None) if usage is not None else None,
        "output_tokens": getattr(usage, "completion_tokens", None) if usage is not None else None,
        "total_tokens": getattr(usage, "total_tokens", None) if usage is not None else None,
        "cost_usd": "NA",
        "cost_status": "not_available",
    }


def build_llm_usage_event_context(
    *,
    execution_context: Any | None = None,
    tool_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> LLMUsageEventContext:
    return LLMUsageEventContext(
        execution_context=execution_context,
        tool_id=tool_id,
        metadata=metadata or {},
    )
