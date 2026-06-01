from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Mapping

logger = logging.getLogger(__name__)


def _coerce_non_empty_str(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _hash_user_id(user_id: str | None) -> str | None:
    if not user_id:
        return None
    return hashlib.sha256(user_id.encode("utf-8")).hexdigest()


def _extract_user_id(auth_claims: Mapping[str, Any] | None) -> str | None:
    claims = auth_claims or {}
    for key in ("user_id", "sub", "uid", "upn", "preferred_username"):
        value = _coerce_non_empty_str(claims.get(key))
        if value:
            return value
    return None


def _request_id_from_headers(headers: Mapping[str, Any] | None) -> str | None:
    if not headers:
        return None
    for key in ("x-request-id", "request-id", "x-ms-request-id"):
        value = _coerce_non_empty_str(headers.get(key))
        if value:
            return value
    return None


@dataclass(frozen=True)
class LLMUsageEventContext:
    tenant_id: str | None
    module_name: str = "tools"
    operation_name: str | None = None
    tool_id: str | None = None
    trace_id: str | None = None
    run_id: str | None = None
    region: str | None = None
    source_event_id: str | None = None
    idempotency_key: str | None = None
    user_id: str | None = None
    jwt_token: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    def with_updates(self, **updates: Any) -> "LLMUsageEventContext":
        merged_metadata = dict(self.metadata)
        extra_metadata = updates.pop("metadata", None)
        if extra_metadata:
            merged_metadata.update(dict(extra_metadata))
        return replace(self, metadata=MappingProxyType(merged_metadata), **updates)


def build_llm_usage_event_context(
    *,
    execution_context: Any,
    tool_id: str | None = None,
    module_name: str = "tools",
    operation_name: str | None = None,
    source_event_id: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> LLMUsageEventContext:
    auth_claims = getattr(execution_context, "auth_claims", None) or {}
    jwt_token = (
        auth_claims.get("token")
        or auth_claims.get("access_token")
        or auth_claims.get("jwt")
        or None
    )
    return LLMUsageEventContext(
        tenant_id=_coerce_non_empty_str(getattr(execution_context, "tenant_id", None)),
        module_name=module_name,
        operation_name=operation_name,
        tool_id=tool_id,
        trace_id=_coerce_non_empty_str(getattr(execution_context, "trace_id", None)),
        run_id=_coerce_non_empty_str(getattr(execution_context, "hub_run_id", None)),
        region=_coerce_non_empty_str(getattr(execution_context, "region", None)),
        source_event_id=source_event_id or _coerce_non_empty_str(getattr(execution_context, "idempotency_key", None)),
        idempotency_key=_coerce_non_empty_str(getattr(execution_context, "idempotency_key", None)),
        user_id=_extract_user_id(auth_claims),
        jwt_token=jwt_token,
        metadata=MappingProxyType(dict(metadata or {})),
    )


def extract_litellm_usage_details(
    *,
    response_data: Mapping[str, Any],
    response_headers: Mapping[str, Any] | None = None,
    requested_model: str | None = None,
) -> dict[str, Any]:
    usage = response_data.get("usage") if isinstance(response_data.get("usage"), Mapping) else {}
    cost = response_data.get("response_cost")
    if cost is None:
        cost = response_data.get("cost")
    if cost is None and response_headers:
        header_cost = response_headers.get("x-litellm-response-cost")
        if header_cost is not None:
            try:
                cost = float(header_cost)
            except (TypeError, ValueError):
                pass
    return {
        "request_id": _coerce_non_empty_str(response_data.get("id")) or _request_id_from_headers(response_headers),
        "model_name": _coerce_non_empty_str(response_data.get("model")) or requested_model,
        "input_tokens": _coerce_int(usage.get("prompt_tokens")),
        "output_tokens": _coerce_int(usage.get("completion_tokens")),
        "total_tokens": _coerce_int(usage.get("total_tokens")),
        "cost_usd": cost if cost is not None else "NA",
        "cost_status": "available" if cost is not None else "not_available",
    }


def extract_foundry_usage_details(*, response: Any, requested_model: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if hasattr(response, "model_dump"):
        try:
            payload = response.model_dump(mode="json")
        except Exception:
            payload = {}
    elif isinstance(response, Mapping):
        payload = dict(response)

    usage = payload.get("usage") if isinstance(payload.get("usage"), Mapping) else {}
    model_name = (
        _coerce_non_empty_str(payload.get("model"))
        or _coerce_non_empty_str(getattr(response, "model", None))
        or requested_model
    )
    input_tokens = _coerce_int(
        usage.get("input_tokens")
        or usage.get("prompt_tokens")
        or getattr(getattr(response, "usage", None), "input_tokens", None)
    )
    output_tokens = _coerce_int(
        usage.get("output_tokens")
        or usage.get("completion_tokens")
        or getattr(getattr(response, "usage", None), "output_tokens", None)
    )
    total_tokens = _coerce_int(usage.get("total_tokens") or getattr(getattr(response, "usage", None), "total_tokens", None))
    cost_usd = (
        payload.get("response_cost")
        or payload.get("cost")
        or payload.get("cost_usd")
        or (usage.get("cost") if isinstance(usage, Mapping) else None)
        or (usage.get("cost_usd") if isinstance(usage, Mapping) else None)
        or getattr(response, "cost", None)
    )
    return {
        "request_id": _coerce_non_empty_str(payload.get("id")) or _coerce_non_empty_str(getattr(response, "id", None)),
        "model_name": model_name,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "cost_usd": cost_usd if cost_usd is not None else "NA",
        "cost_status": "available" if cost_usd is not None else "not_available",
    }


def _build_event_idempotency_key(
    *,
    context: LLMUsageEventContext,
    provider: str,
    request_id: str | None,
    model_name: str | None,
    status: str,
    input_tokens: int | None,
    output_tokens: int | None,
    total_tokens: int | None,
    cost_usd: Any,
    error_type: str | None,
) -> str:
    key_material = "|".join(
        [
            context.idempotency_key or "",
            context.source_event_id or "",
            context.module_name or "",
            context.operation_name or "",
            context.tool_id or "",
            provider,
            request_id or "",
            model_name or "",
            status,
            str(input_tokens if input_tokens is not None else ""),
            str(output_tokens if output_tokens is not None else ""),
            str(total_tokens if total_tokens is not None else ""),
            str(cost_usd if cost_usd is not None else ""),
            error_type or "",
        ]
    )
    return hashlib.sha256(key_material.encode("utf-8")).hexdigest()


async def emit_llm_usage_event(
    *,
    context: LLMUsageEventContext | None,
    provider: str,
    model_name: str | None,
    request_id: str | None,
    status: str,
    latency_ms: int,
    input_tokens: int | None,
    output_tokens: int | None,
    total_tokens: int | None,
    cost_usd: Any,
    cost_status: str,
    error_type: str | None = None,
    jwt_token: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> None:
    if context is None:
        return

    jwt_token = jwt_token or (context.jwt_token if context else None)

    merged_metadata = dict(context.metadata)
    if metadata:
        merged_metadata.update(dict(metadata))

    payload = {
        "event_schema_version": "1.0",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "module_name": context.module_name,
        "operation_name": context.operation_name,
        "tool_id": context.tool_id,
        "provider": provider,
        "model_name": model_name,
        "request_id": request_id,
        "source_event_id": context.source_event_id,
        "tenant_id": context.tenant_id,
        "trace_id": context.trace_id,
        "run_id": context.run_id,
        "region": context.region,
        "user_id_hash": _hash_user_id(context.user_id),
        "status": status,
        "outcome": status,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "end_to_end_latency_ms": latency_ms,
        "cost_usd": cost_usd,
        "cost_status": cost_status,
        "error_type": error_type,
        "idempotency_key": _build_event_idempotency_key(
            context=context,
            provider=provider,
            request_id=request_id,
            model_name=model_name,
            status=status,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
            error_type=error_type,
        ),
        "metadata": merged_metadata,
    }

    try:
        from event_library import EventContext, send_event

        await send_event(
            event_type="tools.llm.usage.recorded",
            context=EventContext(
                tenant_id=context.tenant_id,
                region=context.region,
                trace_id=context.trace_id,
                run_id=context.run_id,
                tool_id=context.tool_id,
                actor_type="system",
                status=status if status in {"success", "failure", "pending"} else None,
                latency_ms=max(0, latency_ms),
                token_count=total_tokens if total_tokens is not None and total_tokens >= 0 else None,
                source=context.module_name,
                jwt_token=jwt_token,
            ),
            payload=json.loads(json.dumps(payload, default=str)),
            key=context.run_id or context.trace_id or context.tenant_id,
        )
    except Exception:
        logger.exception(
            "Failed to emit llm.usage.recorded event",
            extra={"provider": provider, "operation_name": context.operation_name},
        )