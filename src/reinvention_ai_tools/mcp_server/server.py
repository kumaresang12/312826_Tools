"""FastMCP server for tool registry and execution."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.responses import Response

from .registry.tool import Tool, validate_tool_id
from .registry.tool_registry import get_registry, register_tools
from .tools import ExecutionContext, ToolBase, ToolResult
from .services.idempotency import IdempotencyChecker
from .services.auth import (
    AuthenticationError,
    authenticate_request,
    get_auth_token,
    get_auth_user,
    is_auth_enabled,
    set_auth_context,
)
from reinvention_ai_tools.config import settings

import structlog

__version__ = "0.1.0"

# Module-level logger — used by both _register_registry_tools and register_standard_tool
_logger = structlog.get_logger(__name__)

# Logger used by MCP SDK streamable HTTP; we filter noisy ClosedResourceError after client disconnect
_MCP_STREAMABLE_HTTP_LOGGER = "mcp.server.streamable_http"


class _SuppressClosedResourceErrorFilter(logging.Filter):
    """Suppress 'Error in message router' + ClosedResourceError from MCP SDK.

    After a successful tool run the client often closes the stream; the server
    then sees anyio.ClosedResourceError. This is expected and not a real failure.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != _MCP_STREAMABLE_HTTP_LOGGER:
            return True
        msg = record.getMessage()
        if "Error in message router" not in msg:
            return True
        # exc_text is set when the handler formats; exc_info is set at log call time
        if record.exc_text and "ClosedResourceError" in record.exc_text:
            return False
        if record.exc_info:
            exc_type = record.exc_info[0]
            if exc_type is not None and "ClosedResourceError" in (exc_type.__name__ or ""):
                return False
        if "ClosedResourceError" in msg:
            return False
        return True


# Inspector browser URL mode compatibility:
# keep server MCP-protocol-only while normalizing headers/CORS for GET/OPTIONS on /mcp.
_CORS_HEADERS = [
    (b"allow", b"GET, POST, DELETE, OPTIONS"),
    (b"access-control-allow-origin", b"*"),
    (b"access-control-allow-methods", b"GET, POST, DELETE, OPTIONS"),
    (b"access-control-allow-headers", b"Content-Type, Accept, Authorization, mcp-session-id, mcp-protocol-version"),
    (b"access-control-max-age", b"86400"),
]
_CORS_RESPONSE_HEADERS = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-allow-methods", b"GET, POST, DELETE, OPTIONS"),
    (b"access-control-allow-headers", b"Content-Type, Accept, Authorization, mcp-session-id, mcp-protocol-version"),
]

class _TraceDiagnosticMiddleware:
    """Diagnostic ASGI middleware — logs raw W3C trace headers as received on the wire.

    Purpose: confirm whether `traceparent` / `tracestate` reach the Tools pod from Canvas.
    Runs OUTERMOST so it sees headers before any other middleware can mutate them.
    Compares the raw header to what the OTel propagator can extract, so we can tell
    apart "header missing" vs "header present but propagator misconfigured".

    Read the log line `INCOMING-TRACE` after a Canvas->Tools call:
      - traceparent=<32hex>...  propagated_trace_id=<same 32hex>  -> header arrives, OTel joins trace
      - traceparent=None                                          -> header stripped in network path (ingress/ALB/OneAgent)
      - traceparent=<value>     propagated_trace_id=None          -> header arrives but propagator misconfigured (check OTEL_PROPAGATORS)
      - traceparent=None        x-amzn-trace-id=Root=...          -> AWS ALB is the culprit
    """

    def __init__(self, app: Any, mcp_path: str = "/mcp", **kwargs: Any) -> None:
        self.app = app
        self._mcp_path = mcp_path

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "")
        path = scope.get("path", "")

        # Skip CORS preflight — no trace headers expected there
        if method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        raw_headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        tp = raw_headers.get("traceparent")
        ts = raw_headers.get("tracestate")
        amzn = raw_headers.get("x-amzn-trace-id")

        propagated_trace_id: str | None = None
        otel_current_trace_id: str | None = None
        try:
            from opentelemetry import propagate, trace as _otel_trace
            # What the propagator would extract from raw headers (independent of context attachment)
            extracted_ctx = propagate.extract(raw_headers)
            sc = _otel_trace.get_current_span(extracted_ctx).get_span_context()
            if sc.is_valid:
                propagated_trace_id = format(sc.trace_id, "032x")
            # What OTel is actually using right now — set by OpenTelemetryMiddleware if it ran above us
            current_sc = _otel_trace.get_current_span().get_span_context()
            if current_sc.is_valid:
                otel_current_trace_id = format(current_sc.trace_id, "032x")
        except Exception as exc:
            _logger.warning("INCOMING-TRACE propagator-extract-failed", error=str(exc))

        _logger.warning(
            "INCOMING-TRACE",
            path=path,
            method=method,
            traceparent=tp,
            tracestate=ts,
            x_amzn_trace_id=amzn,
            propagated_trace_id=propagated_trace_id,
            otel_current_trace_id=otel_current_trace_id,
            all_headers=raw_headers,
        )

        await self.app(scope, receive, send)


class _EventLoggingMiddleware:
    """ASGI middleware that logs a structured event record for every MCP endpoint request.

    Logs:
      - event=mcp.request.received   — at the start of the request
      - event=mcp.request.completed  — on successful responses (< 400)
      - event=mcp.request.failed     — on error responses (>= 400)

    Context is enriched from the Authorization Bearer token when present.
    """

    def __init__(self, app: Any, mcp_path: str = "/mcp", **kwargs: Any) -> None:
        self.app = app
        self._mcp_path = mcp_path

    @staticmethod
    def _build_context(scope: dict) -> EventContext:
        """Build EventContext from ASGI scope headers and query string."""
        import urllib.parse
        from event_library import event_context_from_jwt

        headers = dict(scope.get("headers", []))
        auth_value = headers.get(b"authorization", b"").decode()
        parts = auth_value.split()
        raw_token = parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else None

        # Correlation headers
        trace_id = (headers.get(b"x-trace-id", b"") or headers.get(b"x-request-id", b"")).decode() or None
        run_id   = (headers.get(b"x-request-id", b"") or headers.get(b"x-correlation-id", b"")).decode() or None

        # Query-string overrides for tenant_id / region
        qs = dict(urllib.parse.parse_qsl((scope.get("query_string") or b"").decode()))

        if raw_token:
            ctx = event_context_from_jwt(
                raw_token,
                actor_type="user",
                trace_id=trace_id or None,
                run_id=run_id or None,
            )
        else:
            ctx = EventContext(
                actor_type="system",
                trace_id=trace_id or None,
                run_id=run_id or None,
            )

        overrides = {}
        if qs.get("tenant_id"):
            overrides["tenant_id"] = qs["tenant_id"]
        if qs.get("region"):
            overrides["region"] = qs["region"]
        if not ctx.region and not qs.get("region"):
            overrides["region"] = settings.REGION
        if raw_token and not ctx.jwt_token:
            overrides["jwt_token"] = raw_token

        return ctx.model_copy(update=overrides) if overrides else ctx

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path   = scope.get("path", "")
        method = scope.get("method", "")

        # Only instrument the MCP endpoint; skip OPTIONS
        if path != self._mcp_path or method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        ctx = self._build_context(scope)

        _logger.info(
            "mcp.request.received",
            method=method,
            path=path,
            tenant_id=ctx.tenant_id,
            region=ctx.region,
            user_id=ctx.user_id,
            trace_id=ctx.trace_id,
            run_id=ctx.run_id,
        )

        start = time.monotonic()
        status_code_holder: list[int] = []

        async def send_with_capture(message: dict) -> None:
            if message.get("type") == "http.response.start":
                status_code_holder.append(message.get("status", 200))
            await send(message)

        try:
            await self.app(scope, receive, send_with_capture)
        finally:
            latency_ms = int((time.monotonic() - start) * 1000)
            status_code = status_code_holder[0] if status_code_holder else 200
            is_failure  = status_code >= 400
            event_name  = "mcp.request.failed" if is_failure else "mcp.request.completed"

            log_fn = _logger.warning if is_failure else _logger.info
            log_fn(
                event_name,
                method=method,
                path=path,
                status_code=status_code,
                latency_ms=latency_ms,
                tenant_id=ctx.tenant_id,
                region=ctx.region,
                user_id=ctx.user_id,
                trace_id=ctx.trace_id,
                run_id=ctx.run_id,
            )


class _KeycloakAuthMiddleware:
    """ASGI middleware that extracts the Authorization header and populates auth context.

    Runs BEFORE the MCP handler so that tool wrappers can access the
    authenticated user via ``get_auth_user()``.
    """

    def __init__(self, app: Any, mcp_path: str = "/mcp", **kwargs: Any) -> None:
        self.app = app
        self._mcp_path = mcp_path

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "")

        # Skip auth for OPTIONS (CORS preflight)
        if method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        # Only enforce auth on the MCP endpoint
        if path == self._mcp_path:
            headers = dict(scope.get("headers", []))
            auth_value = headers.get(b"authorization", b"").decode()
            try:
                payload = authenticate_request(
                    auth_value or None,
                    required_roles=settings.MCP_REQUIRED_ROLES,
                )
                # Extract raw token for downstream use (notifications, OBO exchange)
                raw_token = ""
                if auth_value:
                    parts = auth_value.split(" ", 1)
                    if len(parts) == 2 and parts[0].lower() == "bearer":
                        raw_token = parts[1]
                # When auth is disabled but a token is present, decode it
                # unverified to get real user claims for downstream services.
                if not is_auth_enabled() and raw_token:
                    from .services.auth import decode_token
                    try:
                        payload = decode_token(raw_token)
                    except Exception:
                        pass
                set_auth_context(payload, raw_token)
            except AuthenticationError as exc:
                # If auth is disabled, this won't be reached (authenticate_request returns placeholder)
                import json as _json
                body = _json.dumps(exc.to_dict()).encode()
                response = Response(
                    content=body,
                    status_code=exc.status_code,
                    media_type="application/json",
                )
                await response(scope, receive, send)
                return

        await self.app(scope, receive, send)


class _MCPInspectorBrowserMiddleware:
    """Allow MCP Inspector browser URL mode without adding non-MCP routes."""

    def __init__(self, app: Any, mcp_path: str = "/mcp", **kwargs: Any) -> None:
        self.app = app
        self._mcp_path = mcp_path

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "")
        path = scope.get("path", "")
        if path == self._mcp_path and method == "OPTIONS":
            response = Response(status_code=200, headers=dict((k.decode(), v.decode()) for k, v in _CORS_HEADERS))
            await response(scope, receive, send)
            return

        if path == self._mcp_path and method == "GET":
            headers = list(scope.get("headers", []))
            has_sse = any(k.lower() == b"accept" and b"text/event-stream" in v.lower() for k, v in headers)
            if not has_sse:
                new_headers = [(k, v) for k, v in headers if k.lower() != b"accept"]
                new_headers.append((b"accept", b"application/json, text/event-stream"))
                scope = {**scope, "headers": new_headers}

        async def send_with_cors(message: dict) -> None:
            if path == self._mcp_path and message.get("type") == "http.response.start":
                headers = list(message.get("headers", []))
                seen = {h[0].lower() for h in headers}
                for k, v in _CORS_RESPONSE_HEADERS:
                    if k not in seen:
                        headers.append((k, v))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_cors)


# Initialize registry (tools are registered lazily before server run)
registry = get_registry()

# Initialize FastMCP server
mcp_app = FastMCP(
    name="reinvention-ai-tools",
    instructions="MCP server for tool registry and execution.",
    version=__version__,
)


def _build_tool_meta(tool: Tool) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "tool_id": tool.name,
        "uri": f"tools://{tool.name}",
        "schema_name": tool.schema.name,
    }
    if tool.version:
        meta["version"] = tool.version
    if tool.schema_version:
        meta["schema_version"] = tool.schema_version
    return meta


def _register_registry_tools() -> None:
    """Register tools from the registry with FastMCP, with auth + idempotency wrapper."""
    import functools

    from .services.tool_lifecycle import (
        emit_tool_completed,
        emit_tool_failed,
        emit_tool_invoked,
        resolve_tenant_id,
        schedule_notification,
    )
    
    for tool in registry.list():
        original_fn = tool.function
        tool_name = tool.name
        _notify_on_completion = tool.notify_on_completion
        
        @functools.wraps(original_fn)
        async def _idempotent_wrapper(*args, _original_fn=original_fn, _tool_name=tool_name, _notify=_notify_on_completion, **kwargs):
            # ── Extract trace context from kwargs (ctx dict or top-level) ──
            _trace_id = None
            _idem_key = None
            ctx_arg = kwargs.get("ctx")
            if isinstance(ctx_arg, dict):
                _trace_id = ctx_arg.get("trace_id")
                _idem_key = ctx_arg.get("idempotency_key")
            elif hasattr(ctx_arg, "trace_id"):
                _trace_id = getattr(ctx_arg, "trace_id", None)
                _idem_key = getattr(ctx_arg, "idempotency_key", None)
            _ctx_vars: dict[str, str] = {"tool_name": _tool_name}
            if _trace_id:
                _ctx_vars["trace_id"] = _trace_id
            if _idem_key:
                _ctx_vars["idempotency_key"] = _idem_key
            structlog.contextvars.bind_contextvars(**_ctx_vars)

            # ── Auth gate (runs BEFORE idempotency) ──────────────
            auth_user = get_auth_user()
            if auth_user is None and is_auth_enabled():
                structlog.contextvars.unbind_contextvars(*_ctx_vars.keys())
                raise AuthenticationError(
                    401, "unauthorized", "Missing or invalid Authorization header"
                )

            # Extract ExecutionContext fields
            _ctx = kwargs.get("ctx") or (args[0] if args else None)
            if isinstance(_ctx, dict):
                _region = _ctx.get("region")
                _trace_id = _ctx.get("trace_id")
                _run_id = _ctx.get("hub_run_id")
                _auth = _ctx.get("auth_claims") or {}
                _tenant_id = resolve_tenant_id(auth_user, _ctx.get("tenant_id"))
            else:
                _region = getattr(_ctx, "region", None)
                _trace_id = getattr(_ctx, "trace_id", None)
                _run_id = getattr(_ctx, "hub_run_id", None)
                _auth = getattr(_ctx, "auth_claims", None) or {}
                _tenant_id = resolve_tenant_id(auth_user, getattr(_ctx, "tenant_id", None))
            _jwt = _auth.get("token") or _auth.get("access_token") or _auth.get("jwt") or get_auth_token() or None

            # Propagate resolved tenant_id back into ctx so downstream
            # consumers (e.g. build_llm_usage_event_context) have the
            # authoritative tenant_id (resolved from JWT claims / auth context),
            # and so the idempotency key is scoped to the correct tenant.
            if _ctx is not None and _tenant_id:
                if hasattr(_ctx, "tenant_id"):
                    _ctx.tenant_id = _tenant_id
                elif isinstance(_ctx, dict):
                    _ctx["tenant_id"] = _tenant_id

            arguments = dict(kwargs)
            if args:
                arguments["__positional_args__"] = args
            
            checker = IdempotencyChecker(_tool_name, arguments)
            cached = await checker.get_cached()
            if cached is not None:
                _logger.info(
                    "MCP idempotency hit: tool=%s trace_id=%s idempotency_key=%s",
                    _tool_name, _trace_id, _idem_key,
                    "MCP idempotency hit: tool=%s trace_id=%s idempotency_key=%s",
                    _tool_name, _trace_id, _idem_key,
                )
                structlog.contextvars.unbind_contextvars(*_ctx_vars.keys())
                return cached.get("result")

            _start = time.monotonic()
            await emit_tool_invoked(
                tool_name=_tool_name, tenant_id=_tenant_id, region=_region,
                trace_id=_trace_id, run_id=_run_id, jwt_token=_jwt,
            )

            try:
                result = await _original_fn(*args, **kwargs)
            except Exception as _exc:
                _latency = int((time.monotonic() - _start) * 1000)
                await emit_tool_failed(
                    tool_name=_tool_name, tenant_id=_tenant_id, region=_region,
                    trace_id=_trace_id, run_id=_run_id, jwt_token=_jwt,
                    latency_ms=_latency, error_message=str(_exc),
                    error_type=type(_exc).__name__,
                )
                if _notify and auth_user:
                    schedule_notification(
                        tool_name=_tool_name,
                        elapsed_seconds=(time.monotonic() - _start),
                        auth_claims=auth_user,
                        success=False,
                        error_message=str(_exc)[:500],
                    )
                raise

            _latency = int((time.monotonic() - _start) * 1000)
            await emit_tool_completed(
                tool_name=_tool_name, tenant_id=_tenant_id, region=_region,
                trace_id=_trace_id, run_id=_run_id, jwt_token=_jwt,
                latency_ms=_latency,
            )

            result_to_cache = result
            if hasattr(result, "model_dump"):
                result_to_cache = result.model_dump()
            elif hasattr(result, "dict"):
                result_to_cache = result.dict()
            
            await checker.cache({"result": result_to_cache, "tool_name": _tool_name})

            # ── Fire-and-forget success notification ──────────────
            if _notify and auth_user:
                raw_token = get_auth_token() or ""
                if raw_token:
                    _bucket = None
                    _key = None
                    if isinstance(result_to_cache, dict):
                        _bucket = result_to_cache.get("bucket")
                        _key = result_to_cache.get("key")
                    elif hasattr(result, "bucket"):
                        _bucket = getattr(result, "bucket", None)
                        _key = getattr(result, "key", None)
                    elapsed = time.monotonic() - _start
                    task = asyncio.create_task(
                        publish_tool_completion_notification(
                            tool_name=_tool_name,
                            elapsed_seconds=elapsed,
                            auth_claims=auth_user,
                            raw_token=raw_token,
                            bucket=_bucket,
                            key=_key,
                            success=True,
                        )
                    )
                    _background_tasks.add(task)
                    task.add_done_callback(_background_tasks.discard)

            return result
        
        # FastMCP's tool() decorator registers the tool with the server.
        mcp_app.tool(
            name=tool.name,
            description=tool.description,
            tags=set(tool.tags) if tool.tags else None,
            meta=_build_tool_meta(tool),
        )(_idempotent_wrapper)

_mcp_tools_bound = False


def _ensure_tools_registered_and_bound() -> None:
    """Ensure registry is populated and FastMCP has all tools bound exactly once."""
    global _mcp_tools_bound
    if _mcp_tools_bound:
        return
    # Populate registry (idempotent inside tool_registry module)
    register_tools()
    # Bind registry tools into the FastMCP app (idempotent here)
    _register_registry_tools()
    _mcp_tools_bound = True


def register_standard_tool(tool_instance: ToolBase) -> None:
    """Register a ToolBase implementation using the standard context schema, with idempotency."""
    validate_tool_id(tool_instance.NAMESPACE)
    if getattr(tool_instance, "artifact_persister", None) is None:
        try:
            from .services.artifact_persister import get_artifact_persister
            persister = get_artifact_persister()
            if persister is not None:
                tool_instance.artifact_persister = persister
        except Exception:
            pass
    tool_name = tool_instance.NAMESPACE

    async def _entry(ctx: ExecutionContext) -> ToolResult:
        _trace_id = ctx.trace_id
        _idem_key = ctx.idempotency_key
        _ctx_vars: dict[str, str] = {"tool_name": tool_name, "idempotency_key": _idem_key}
        if _trace_id:
            _ctx_vars["trace_id"] = _trace_id
        structlog.contextvars.bind_contextvars(**_ctx_vars)

        # ── Auth gate (runs BEFORE idempotency) ──────────────
        auth_user = get_auth_user()
        if auth_user is None and is_auth_enabled():
            structlog.contextvars.unbind_contextvars(*_ctx_vars.keys())
            raise AuthenticationError(
                401, "unauthorized", "Missing or invalid Authorization header"
            )

        _auth = ctx.auth_claims or {}
        _jwt = _auth.get("token") or _auth.get("access_token") or _auth.get("jwt") or None
        _tenant_id = resolve_tenant_id(auth_user, ctx.tenant_id)

        # Propagate resolved tenant_id back into ctx so downstream
        # consumers (e.g. build_llm_usage_event_context) have the
        # authoritative tenant_id (resolved from JWT claims / auth context),
        # and so the idempotency key is scoped to the correct tenant.
        if _tenant_id:
            ctx.tenant_id = _tenant_id

        arguments = {}
        if hasattr(ctx, "model_dump"):
            arguments = ctx.model_dump()
        elif hasattr(ctx, "dict"):
            arguments = ctx.dict()
        elif hasattr(ctx, "__dict__"):
            arguments = ctx.__dict__
        
        checker = IdempotencyChecker(tool_name, arguments)
        cached = await checker.get_cached()
        if cached is not None:
            _logger.info(
                "MCP idempotency hit: tool=%s trace_id=%s idempotency_key=%s",
                tool_name, _trace_id, _idem_key,
                "MCP idempotency hit: tool=%s trace_id=%s idempotency_key=%s",
                tool_name, _trace_id, _idem_key,
            )
            structlog.contextvars.unbind_contextvars(*_ctx_vars.keys())
            cached_result = cached.get("result")
            if isinstance(cached_result, dict):
                return ToolResult(**cached_result)
            return cached_result

        _start = time.monotonic()

        await emit_tool_invoked(
            tool_name=tool_name, tenant_id=_tenant_id, region=ctx.region,
            trace_id=ctx.trace_id, run_id=ctx.hub_run_id, jwt_token=_jwt,
        )

        try:
            result = await tool_instance.execute(ctx)
        except Exception as _exc:
            await emit_tool_failed(
                tool_name=tool_name, tenant_id=_tenant_id, region=ctx.region,
                trace_id=ctx.trace_id, run_id=ctx.hub_run_id, jwt_token=_jwt,
                latency_ms=int((time.monotonic() - _start) * 1000),
                error_message=str(_exc), error_type=type(_exc).__name__,
            )
            raise

        _latency_ms = int((time.monotonic() - _start) * 1000)
        await emit_tool_completed(
            tool_name=tool_name, tenant_id=_tenant_id, region=ctx.region,
            trace_id=ctx.trace_id, run_id=ctx.hub_run_id, jwt_token=_jwt,
            latency_ms=_latency_ms,
        )

        result_to_cache = result
        if hasattr(result, "model_dump"):
            result_to_cache = result.model_dump()
        elif hasattr(result, "dict"):
            result_to_cache = result.dict()
        
        await checker.cache({"result": result_to_cache, "tool_name": tool_name})
        return result

    # FastMCP's tool() decorator registers the tool with the server.
    mcp_app.tool(
        name=tool_instance.NAMESPACE,
        description=tool_instance.__doc__ or "",
        meta={
            "tool_id": tool_instance.NAMESPACE,
            "uri": f"tools://{tool_instance.NAMESPACE}",
            "version": tool_instance.VERSION,
            "schema_version": tool_instance.SCHEMA_VERSION,
        },
    )(_entry)


def run_server(
    transport: str = "streamable-http",
    host: str | None = None,
    port: int | None = None,
    path: str = "/mcp",
) -> None:
    """Run the MCP server with the given transport.

    Transports:
    - stdio: For MCP Inspector (and Claude Desktop) subprocess mode. Reads
      JSON-RPC from stdin, writes to stdout. No host/port.
    - streamable-http (or http): HTTP server. MCP protocol is at path (default /mcp).
      Connect with MCP Inspector using URL: http://<host>:<port>/mcp
    """
    # Suppress noisy "Error in message router" + ClosedResourceError from MCP SDK
    # (client closes stream after successful tool run)
    _mcp_logger = logging.getLogger(_MCP_STREAMABLE_HTTP_LOGGER)
    if not any(isinstance(f, _SuppressClosedResourceErrorFilter) for f in _mcp_logger.filters):
        _mcp_logger.addFilter(_SuppressClosedResourceErrorFilter())

    # EVENT_LIBRARY_LOG_LEVEL (e.g. "DEBUG"). Defaulting to DEBUG for every
    if settings.EVENT_LIBRARY_LOG_LEVEL:
        logging.getLogger("event_library").setLevel(
            settings.EVENT_LIBRARY_LOG_LEVEL.upper()
        )

    # Tool registration / binding must happen before the server starts accepting connections
    _ensure_tools_registered_and_bound()

    if transport in ("streamable-http", "http"):
        kwargs: dict[str, Any] = {
            "path": path,
            #"json_response": True, # converting the mcp to SSE transport from streamable-http, we need to disable the json_response to allow streaming responses. The mcp protocol messages are still JSON objects, but they are sent as text/event-stream with SSE framing instead of application/json.
            "stateless_http": True,
            "middleware": [
                # Trace propagation is handled by opentelemetry-instrumentation-starlette
                # (loaded via OTEL_PYTHON_INSTRUMENTATIONS env var). It patches the
                # Starlette class FastMCP uses internally, so every incoming request
                # has its W3C traceparent extracted and attached automatically — no
                # explicit middleware needed here. _TraceDiagnosticMiddleware logs both
                # the raw header and the resulting otel_current_trace_id so we can
                # confirm the auto-instrumentation actually wired up.
                Middleware(_TraceDiagnosticMiddleware, mcp_path=path),
                Middleware(_MCPInspectorBrowserMiddleware, mcp_path=path),
                Middleware(_KeycloakAuthMiddleware, mcp_path=path),
                Middleware(_EventLoggingMiddleware, mcp_path=path),
            ],
            "uvicorn_config": {
                "timeout_keep_alive": 900,
            },
        }
        if host:
            kwargs["host"] = host
        if port:
            kwargs["port"] = port
        # Use "http" - FastMCP's modern name for streamable-http; both work
        mcp_app.run(transport="http", **kwargs)
    elif transport == "stdio":
        # Stdio: no host/port; Inspector runs this as a subprocess and talks over stdin/stdout
        mcp_app.run(transport="stdio")
    else:
        raise ValueError(
            "Unsupported transport. Use 'stdio' or 'streamable-http' (or 'http')."
        )
