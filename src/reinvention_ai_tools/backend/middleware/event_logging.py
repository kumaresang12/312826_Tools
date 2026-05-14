"""
Event logging middleware for FastAPI.

Logs a structured record for every non-public HTTP request:
  - event=api.request.received   — at the start of the request
  - event=api.request.completed  — on 1xx/2xx/3xx responses
  - event=api.request.failed     — on 4xx/5xx responses

Context is built from (in priority order):
  1. Standard headers: x-trace-id, x-request-id
  2. JWT Bearer token claims (decoded without signature verification)
  3. Query-string params: tenant_id, region
  4. Application settings fallbacks (region)
"""

from __future__ import annotations

import logging
import time
import urllib.parse
from typing import Any

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from event_library import EventContext, event_context_from_jwt
from reinvention_ai_tools.config import settings

logger = logging.getLogger(__name__)

# Paths that skip event logging (same as auth public paths)
_PUBLIC_PATHS = {"/health", "/health/ready", "/docs", "/redoc", "/openapi.json"}


def _build_context(request: Request) -> EventContext:
    """
    Build an EventContext for the current HTTP request.

    Enrichment chain (later values win):
      JWT claims → header overrides → query-param overrides → settings defaults
    """
    # ── 1. Parse query string for tenant_id / region ──────────────────────
    qs = dict(urllib.parse.parse_qsl(request.url.query))
    qs_tenant = qs.get("tenant_id")
    qs_region = qs.get("region")

    # ── 2. Standard correlation headers ──────────────────────────────────
    trace_id  = request.headers.get("x-trace-id") or request.headers.get("x-request-id")
    run_id    = request.headers.get("x-request-id") or request.headers.get("x-correlation-id")

    # ── 3. JWT extraction (no signature verification — for context only) ──
    auth_header = request.headers.get("authorization", "")
    parts = auth_header.split()
    raw_token = parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else None

    if raw_token:
        ctx = event_context_from_jwt(
            raw_token,
            actor_type="user",
            # header overrides
            trace_id=trace_id or None,
            run_id=run_id or None,
        )
    else:
        ctx = EventContext(
            actor_type="system",
            trace_id=trace_id or None,
            run_id=run_id or None,
        )

    # ── 4. Query-param overrides (explicit tenant_id / region beat JWT) ───
    overrides: dict[str, Any] = {}
    if qs_tenant:
        overrides["tenant_id"] = qs_tenant
    if qs_region:
        overrides["region"] = qs_region

    # ── 5. Settings-level region fallback ────────────────────────────────
    if not ctx.region and not qs_region:
        overrides["region"] = settings.REGION

    if overrides:
        ctx = ctx.model_copy(update=overrides)

    # ── 6. jwt_token for downstream enrichment inside send_event ─────────
    if raw_token and not ctx.jwt_token:
        ctx = ctx.model_copy(update={"jwt_token": raw_token})

    return ctx


class EventLoggingMiddleware(BaseHTTPMiddleware):
    """
    FastAPI middleware that emits Kafka events for every non-public request.

    Placement in the middleware stack: add AFTER JWTAuthMiddleware so that
    request.state.user is already populated when this middleware runs.
    (In Starlette, the last add_middleware call is the innermost middleware.)
    """

    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        # Skip CORS preflight and public endpoints
        if request.method == "OPTIONS" or request.url.path in _PUBLIC_PATHS:
            return await call_next(request)

        ctx = _build_context(request)

        logger.info(
            "event=api.request.received method=%s path=%s tenant=%s region=%s user=%s trace_id=%s run_id=%s client=%s",
            request.method,
            request.url.path,
            ctx.tenant_id or "-",
            ctx.region or "-",
            ctx.user_id or "-",
            ctx.trace_id or "-",
            ctx.run_id or "-",
            request.client.host if request.client else "-",
        )

        start = time.perf_counter()
        response: Response = await call_next(request)
        latency_ms = int((time.perf_counter() - start) * 1000)

        status_code = response.status_code
        is_failure  = status_code >= 400
        event_name  = "api.request.failed" if is_failure else "api.request.completed"

        log_fn = logger.warning if is_failure else logger.info
        log_fn(
            "event=%s method=%s path=%s status=%s latency_ms=%s tenant=%s region=%s user=%s trace_id=%s run_id=%s client=%s",
            event_name,
            request.method,
            request.url.path,
            status_code,
            latency_ms,
            ctx.tenant_id or "-",
            ctx.region or "-",
            ctx.user_id or "-",
            ctx.trace_id or "-",
            ctx.run_id or "-",
            request.client.host if request.client else "-",
        )

        return response
