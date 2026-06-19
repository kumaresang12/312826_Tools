"""Tool lifecycle helpers: Kafka event publishing and notification dispatch.

Extracted from server.py to keep the server module focused on registration
and transport concerns.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from event_library import EventContext, send_event

from .notification_publisher import (
    _background_tasks,
    _extract_org_from_issuer,
    publish_tool_completion_notification,
)
from .auth import get_auth_token


def resolve_tenant_id(
    auth_user: Optional[Dict[str, Any]],
    ctx_tenant_id: Optional[str] = None,
) -> Optional[str]:
    """Resolve tenant_id with JWT claims as primary source of truth.

    Priority:
      1. auth_user JWT claims (tenant_id → tid → org_id → issuer)
      2. ctx.tenant_id (fallback from ExecutionContext)
    """
    if auth_user:
        tenant_id = (
            auth_user.get("tenant_id")
            or auth_user.get("tid")
            or auth_user.get("org_id")
            or _extract_org_from_issuer(auth_user.get("iss", ""))
            or None
        )
        if tenant_id:
            return tenant_id
    return ctx_tenant_id or None


async def emit_tool_invoked(
    *,
    tool_name: str,
    tenant_id: Optional[str],
    region: Optional[str],
    trace_id: Optional[str],
    run_id: Optional[str],
    jwt_token: Optional[str],
) -> None:
    """Fire-and-forget: publish tools.tool.invoked Kafka event."""
    try:
        await send_event(
            event_type="tools.tool.invoked",
            context=EventContext(
                tool_id=tool_name,
                tenant_id=tenant_id,
                region=region,
                trace_id=trace_id,
                run_id=run_id,
                actor_type="system",
                jwt_token=jwt_token,
            ),
            payload={"tool_id": tool_name},
        )
    except Exception:
        pass


async def emit_tool_failed(
    *,
    tool_name: str,
    tenant_id: Optional[str],
    region: Optional[str],
    trace_id: Optional[str],
    run_id: Optional[str],
    jwt_token: Optional[str],
    latency_ms: int,
    error_message: str,
    error_type: str,
) -> None:
    """Fire-and-forget: publish tools.tool.failed Kafka event."""
    try:
        await send_event(
            event_type="tools.tool.failed",
            context=EventContext(
                tool_id=tool_name,
                tenant_id=tenant_id,
                region=region,
                trace_id=trace_id,
                run_id=run_id,
                status="failure",
                latency_ms=latency_ms,
                actor_type="system",
                jwt_token=jwt_token,
            ),
            payload={"tool_id": tool_name, "error_message": error_message},
            error_code=error_type,
        )
    except Exception:
        pass


async def emit_tool_completed(
    *,
    tool_name: str,
    tenant_id: Optional[str],
    region: Optional[str],
    trace_id: Optional[str],
    run_id: Optional[str],
    jwt_token: Optional[str],
    latency_ms: int,
) -> None:
    """Fire-and-forget: publish tools.tool.completed Kafka event."""
    try:
        await send_event(
            event_type="tools.tool.completed",
            context=EventContext(
                tool_id=tool_name,
                tenant_id=tenant_id,
                region=region,
                trace_id=trace_id,
                run_id=run_id,
                status="success",
                latency_ms=latency_ms,
                actor_type="system",
                jwt_token=jwt_token,
            ),
            payload={"tool_id": tool_name, "latency_ms": latency_ms},
        )
    except Exception:
        pass


def schedule_notification(
    *,
    tool_name: str,
    elapsed_seconds: float,
    auth_claims: Dict[str, Any],
    success: bool,
    bucket: Optional[str] = None,
    key: Optional[str] = None,
    error_message: Optional[str] = None,
    fallback_used: bool = False,
    fallback_reason: Optional[str] = None,
) -> None:
    """Schedule a fire-and-forget notification as a background task.

    No-op if no auth token is available.
    """
    raw_token = get_auth_token() or ""
    if not raw_token:
        return

    task = asyncio.create_task(
        publish_tool_completion_notification(
            tool_name=tool_name,
            elapsed_seconds=elapsed_seconds,
            auth_claims=auth_claims,
            raw_token=raw_token,
            bucket=bucket,
            key=key,
            success=success,
            error_message=error_message,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
        )
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
