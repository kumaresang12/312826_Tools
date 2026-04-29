"""Tool executor – runs tool calls from the registry."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, TYPE_CHECKING
from jsonschema import validate as jsonschema_validate, ValidationError

import structlog

from ..registry.types import ToolCall, ToolResult
from ..tools import ExecutionContext
from ..services.idempotency import IdempotencyChecker
from ..services.auth import get_auth_user, is_auth_enabled

if TYPE_CHECKING:
    from ..registry.tool_registry import ToolRegistry

logger = structlog.get_logger(__name__)


def _build_context_for_standard_tool(arguments: dict[str, Any]) -> ExecutionContext:
    """Build ExecutionContext for a standard (ToolBase) tool from request arguments.

    If arguments contains a "ctx" object with full context fields, use it.
    Otherwise raise because standard tools require an explicit context payload.
    """
    if isinstance(arguments.get("ctx"), dict):
        raw = dict(arguments["ctx"])
        if "params" not in raw:
            raw["params"] = {}
        try:
            return ExecutionContext(**raw)
        except Exception:
            pass
    raise ValueError("Missing or invalid 'ctx' for standard tool execution.")


def _validate_schema(schema: dict[str, Any] | None, payload: Any, *, label: str, tool_name: str) -> None:
    if not schema:
        return
    try:
        jsonschema_validate(instance=payload, schema=schema)
    except ValidationError as exc:
        msg = getattr(exc, "message", str(exc))
        raise ValueError(f"{label} schema validation failed for tool '{tool_name}': {msg}") from exc


def _normalize_result(result: Any) -> Any:
    if hasattr(result, "model_dump"):
        return result.model_dump()
    if hasattr(result, "dict"):
        return result.dict()
    return result


class ToolExecutor:
    """Executor for running tool calls."""

    def __init__(self, registry: "ToolRegistry", enable_idempotency: bool = True) -> None:
        self.registry = registry
        self._execution_count = 0
        self._enable_idempotency = enable_idempotency

    async def execute(self, call: ToolCall, skip_idempotency: bool = False) -> ToolResult:
        """Execute a single tool call with idempotency checking.
        
        Args:
            call: The tool call to execute
            skip_idempotency: If True, bypass idempotency check (force execution)
            
        Returns:
            ToolResult containing the execution result
        """
        start_time = datetime.utcnow()

        # Extract trace context from caller's payload
        _trace_id = None
        _idem_key = None
        ctx_arg = call.arguments.get("ctx") if isinstance(call.arguments, dict) else None
        if isinstance(ctx_arg, dict):
            _trace_id = ctx_arg.get("trace_id")
            _idem_key = ctx_arg.get("idempotency_key")
        _ctx_vars = {"tool_name": call.name}
        if _trace_id:
            _ctx_vars["trace_id"] = _trace_id
        if _idem_key:
            _ctx_vars["idempotency_key"] = _idem_key
        structlog.contextvars.bind_contextvars(**_ctx_vars)

        auth_user = get_auth_user()
        if auth_user is None and is_auth_enabled():
            return ToolResult(
                call_id=call.id,
                tool_name=call.name,
                success=False,
                result=None,
                error="Missing or invalid Authorization header",
                duration_ms=0,
            )
      
        idempotency_checker = None
        if self._enable_idempotency and not skip_idempotency:
            idempotency_checker = IdempotencyChecker(call.name, call.arguments)
            cached_result = await idempotency_checker.get_cached()
            if cached_result:
                logger.info(
                    "Returning cached result (idempotency hit)",
                    tool_name=call.name,
                    call_id=call.id,
                    trace_id=_trace_id,
                    idempotency_key=_idem_key,
                )
                structlog.contextvars.unbind_contextvars(*_ctx_vars.keys())
                return ToolResult(
                    call_id=cached_result.get("call_id", call.id),
                    tool_name=cached_result.get("tool_name", call.name),
                    success=cached_result.get("success", True),
                    result=cached_result.get("result"),
                    error=cached_result.get("error"),
                    duration_ms=cached_result.get("duration_ms", 0),
                )
        
        self._execution_count += 1

        tool = self.registry.get(call.name)
        if not tool:
            return ToolResult(
                call_id=call.id,
                tool_name=call.name,
                success=False,
                result=None,
                error=f"Tool '{call.name}' not found",
                duration_ms=0,
            )

        try:
            if "standard" in (tool.tags or []):
                _validate_schema(tool.input_schema, call.arguments, label="Input", tool_name=call.name)
                ctx = _build_context_for_standard_tool(call.arguments)
                result = await tool.execute(ctx=ctx)
                _validate_schema(tool.output_schema, _normalize_result(result), label="Output", tool_name=call.name)
            else:
                result = await tool.execute(**call.arguments)
            duration = (datetime.utcnow() - start_time).total_seconds() * 1000

            logger.info(
                "Tool executed successfully",
                tool_name=call.name,
                duration_ms=duration,
                trace_id=_trace_id,
                idempotency_key=_idem_key,
            )

            tool_result = ToolResult(
                call_id=call.id,
                tool_name=call.name,
                success=True,
                result=result,
                error=None,
                duration_ms=duration,
            )
            
            if idempotency_checker:
                cache_data = tool_result.to_dict()
                cache_data["result"] = _normalize_result(cache_data.get("result"))
                await idempotency_checker.cache(cache_data)
            
            structlog.contextvars.unbind_contextvars(*_ctx_vars.keys())
            return tool_result
        except Exception as e:
            duration = (datetime.utcnow() - start_time).total_seconds() * 1000

            logger.error(
                "Tool execution failed",
                tool_name=call.name,
                error=str(e),
                duration_ms=duration,
                trace_id=_trace_id,
                idempotency_key=_idem_key,
            )

            structlog.contextvars.unbind_contextvars(*_ctx_vars.keys())
            return ToolResult(
                call_id=call.id,
                tool_name=call.name,
                success=False,
                result=None,
                error=str(e),
                duration_ms=duration,
            )

    async def execute_batch(self, calls: list[ToolCall]) -> list[ToolResult]:
        """Execute multiple tool calls."""
        results = []
        for call in calls:
            result = await self.execute(call)
            results.append(result)
        return results

    async def execute_parallel(self, calls: list[ToolCall]) -> list[ToolResult]:
        """Execute multiple tool calls in parallel."""
        tasks = [self.execute(call) for call in calls]
        return await asyncio.gather(*tasks)

    def get_execution_count(self) -> int:
        """Get the total number of tool executions."""
        return self._execution_count

    def parse_openai_tool_call(self, tool_call: dict[str, Any]) -> ToolCall:
        """Parse an OpenAI tool call response into a ToolCall."""
        import json

        fn = tool_call.get("function") or {}
        args_raw = fn.get("arguments", "{}")
        return ToolCall(
            id=tool_call.get("id", ""),
            name=fn.get("name", ""),
            arguments=json.loads(args_raw) if isinstance(args_raw, str) else (args_raw or {}),
        )

    def parse_anthropic_tool_use(self, tool_use: dict[str, Any]) -> ToolCall:
        """Parse an Anthropic tool use response."""
        return ToolCall(
            id=tool_use.get("id", ""),
            name=tool_use["name"],
            arguments=tool_use.get("input", {}),
        )
