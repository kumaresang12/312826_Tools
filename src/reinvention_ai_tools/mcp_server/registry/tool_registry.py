"""Tool Registry - Central registry for tools."""

from __future__ import annotations

import asyncio
import builtins
import importlib
import os
import sys
import structlog
import types
from typing import Callable

from .tool import Tool, validate_tool_id
from .types import ParameterSchema, ToolSchema
from ..tools import ExecutionContext, ToolBase

logger = structlog.get_logger(__name__)

_RUNNING_UNDER_SRC_NAMESPACE = __name__.startswith("src.")
_SRC_PREFIX = "src." if _RUNNING_UNDER_SRC_NAMESPACE else ""
_MCP_SERVER_PKG = __name__.split(".registry.")[0]


class ToolRegistry:
    """Central registry for managing tools."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        """Register a tool."""
        validate_tool_id(tool.name)
        if tool.name in self._tools:
            logger.warning("Tool already registered, overwriting", tool_name=tool.name)
        self._tools[tool.name] = tool
        logger.info("Tool registered", tool_name=tool.name)

    def unregister(self, name: str) -> bool:
        """Unregister a tool."""
        if name in self._tools:
            del self._tools[name]
            logger.info("Tool unregistered", tool_name=name)
            return True
        return False

    def get(self, name: str) -> Tool | None:
        """Get a tool by name."""
        return self._tools.get(name)

    def has(self, name: str) -> bool:
        """Check if a tool is registered."""
        return name in self._tools

    def list(self, tags: list[str] | None = None) -> list[Tool]:
        """List all registered tools, optionally filtered by tags."""
        tools = list(self._tools.values())
        if tags:
            tools = [t for t in tools if any(tag in t.tags for tag in tags)]
        return tools

    def get_names(self) -> list[str]:
        """Get all registered tool names."""
        return list(self._tools.keys())

    def to_openai_format(self, names: list[str] | None = None) -> list[dict]:
        """Convert tools to OpenAI function calling format."""
        tools = self.list() if names is None else [self.get(n) for n in names if self.has(n)]
        return [t.to_openai_format() for t in tools if t]

    def to_anthropic_format(self, names: list[str] | None = None) -> list[dict]:
        """Convert tools to Anthropic tool use format."""
        tools = self.list() if names is None else [self.get(n) for n in names if self.has(n)]
        return [t.to_anthropic_format() for t in tools if t]

    def clear(self) -> None:
        """Clear all registered tools."""
        self._tools.clear()
        logger.info("Tool registry cleared")

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: str) -> bool:
        return name in self._tools


# Global registry instance
_global_registry = ToolRegistry()


def get_registry() -> ToolRegistry:
    """Get the global tool registry."""
    return _global_registry


def _build_standard_tool_schema(tool_instance: ToolBase) -> ToolSchema:
    return ToolSchema(
        name=tool_instance.NAMESPACE,
        description=tool_instance.__doc__ or "",
        parameters=[
            ParameterSchema(
                name="ctx",
                type="object",
                description="Standard ExecutionContext payload for ToolBase tools.",
                required=True,
            )
        ],
    )


def register_standard_tool_instance(
    tool_instance: ToolBase,
    *,
    input_schema: dict | None = None,
    output_schema: dict | None = None,
    error_schema: dict | None = None,
    policy_annotations: dict | None = None,
    metadata: dict | None = None,
) -> None:
    """Register a ToolBase instance into the in-memory registry."""
    validate_tool_id(tool_instance.NAMESPACE)

    # Optional: inject artifact_persister so tool output is persisted to Postgres (artifact + lineage)
    if getattr(tool_instance, "artifact_persister", None) is None:
        try:
            from ..services.artifact_persister import get_artifact_persister
            persister = get_artifact_persister()
            if persister is not None:
                tool_instance.artifact_persister = persister
        except Exception:
            pass

    ctx_model = getattr(tool_instance, "EXECUTION_CONTEXT_MODEL", ExecutionContext)
    if not isinstance(ctx_model, type):
        ctx_model = ExecutionContext

    async def _entry(ctx: ExecutionContext):
        return await tool_instance.execute(ctx)
    # Allow tool-specific ExecutionContext subclasses so MCP Inspector can render
    # a richer nested `params` schema instead of a generic object.
    _entry.__annotations__["ctx"] = ctx_model

    tool = Tool(
        name=tool_instance.NAMESPACE,
        description=tool_instance.__doc__ or "",
        function=_entry,
        schema=_build_standard_tool_schema(tool_instance),
        tags=["standard"],
        is_async=True,
        version=tool_instance.VERSION,
        schema_version=tool_instance.SCHEMA_VERSION,
        input_schema=input_schema or tool_instance.INPUT_SCHEMA,
        output_schema=output_schema or tool_instance.OUTPUT_SCHEMA,
        error_schema=error_schema or tool_instance.ERROR_SCHEMA,
        policy_annotations=policy_annotations or tool_instance.POLICY_ANNOTATIONS,
        metadata=metadata,
    )
    _global_registry.register(tool)


def _is_tool_base_compatible(instance: object) -> bool:
    """True if instance has the ToolBase interface (execute, NAMESPACE, VERSION), for duck-type acceptance."""
    return (
        hasattr(instance, "execute")
        and callable(getattr(instance, "execute"))
        and hasattr(instance, "NAMESPACE")
        and hasattr(instance, "VERSION")
    )


def _load_tool_factory(module_path: str, factory_name: str) -> Callable[..., ToolBase]:
    """Load a ToolBase factory from module_path.factory_name. Respects MCP_STANDARD_TOOL_MODULE_ALLOWLIST."""
    # Compatibility: tools_jtbd moved from reinvention_ai_tools to reinvention_ai_tools.mcp_server
    if module_path == "reinvention_ai_tools.tools_jtbd" or module_path.startswith("reinvention_ai_tools.tools_jtbd."):
        module_path = module_path.replace(
            "reinvention_ai_tools.tools_jtbd", "reinvention_ai_tools.mcp_server.tools_jtbd", 1
        )
    # Compatibility: DB may point at backend; MCP server uses mcp_server implementations only
    if module_path.startswith("reinvention_ai_tools.backend."):
        module_path = module_path.replace(
            "reinvention_ai_tools.backend.", "reinvention_ai_tools.mcp_server.", 1
        )

    # IMPORTANT: This repo is often executed as `python -m src.reinvention_ai_tools...` where `src/` is a
    # namespace package. If we import some modules via `reinvention_ai_tools...` and others via
    # `src.reinvention_ai_tools...`, Python will load the same files twice under different module names,
    # causing duplicated singletons and repeated tool registration. Normalize DB module paths to match
    # the current import root when running under the `src.` namespace.
    if _SRC_PREFIX and module_path.startswith("reinvention_ai_tools."):
        module_path = f"{_SRC_PREFIX}{module_path}"

    allowed_prefixes_raw = os.getenv("MCP_STANDARD_TOOL_MODULE_ALLOWLIST", "reinvention_ai_tools")
    allowed_prefixes = [p.strip() for p in allowed_prefixes_raw.split(",") if p.strip()]
    if _SRC_PREFIX:
        # If allowlist contains reinvention_ai_tools, also allow src.reinvention_ai_tools.
        allowed_prefixes = list(dict.fromkeys(allowed_prefixes + [f"{_SRC_PREFIX}{p}" for p in allowed_prefixes]))
    if allowed_prefixes and not any(module_path.startswith(prefix) for prefix in allowed_prefixes):
        raise ValueError(
            f"Module '{module_path}' is not in allowed prefixes: {', '.join(allowed_prefixes)}"
        )
    # Compatibility: some legacy tool modules import `exceptions` as a top-level module.
    # Build a Python-2-style shim that exposes builtin warning/exception symbols
    # plus MCP service exceptions used by backend-compatible modules.
    if "exceptions" not in sys.modules:
        try:
            mcp_exceptions = importlib.import_module(f"{_MCP_SERVER_PKG}.services.exceptions")
            legacy_exceptions = types.ModuleType("exceptions")
            for name in dir(builtins):
                value = getattr(builtins, name)
                if isinstance(value, type) and issubclass(value, BaseException):
                    setattr(legacy_exceptions, name, value)
            for name in dir(mcp_exceptions):
                if not name.startswith("_"):
                    setattr(legacy_exceptions, name, getattr(mcp_exceptions, name))
            sys.modules["exceptions"] = legacy_exceptions
        except Exception:
            # Keep import behavior unchanged if alias cannot be established.
            pass
    module = importlib.import_module(module_path)
    factory = getattr(module, factory_name, None)
    if not callable(factory):
        raise TypeError(f"Factory '{factory_name}' not found in module '{module_path}'.")
    return factory


async def _register_standard_tools_with_session(db_session) -> None:
    """Register ToolBase tools from DB records (active, registration_type=standard, implementation_json). Uses MCP db only."""
    from ..db.schemas import ToolStatus
    from ..db.tool_registry_db import ToolRegistryDB

    db = ToolRegistryDB(db_session)
    tools = await db.list_tools()

    errors: list[dict[str, str]] = []
    registered_count = 0
    skipped_inactive = 0
    skipped_non_standard = 0

    def record_error(code: str, tool_id: str | None = None, **details: str) -> None:
        payload: dict[str, str] = {"code": code}
        if tool_id is not None:
            payload["tool_id"] = str(tool_id)
        if details:
            payload.update({k: str(v) for k, v in details.items()})
        errors.append(payload)

    try:
        for tool_record in tools:
            tool_id = getattr(tool_record, "tool_id", None)
            try:
                status_value = getattr(tool_record.status, "value", tool_record.status)
                if status_value != ToolStatus.ACTIVE.value:
                    skipped_inactive += 1
                    continue

                implementation = getattr(tool_record, "implementation_json", None) or {}
                if not isinstance(implementation, dict):
                    record_error("standard_tool_invalid_implementation", tool_id=tool_id)
                    continue

                if implementation.get("registration_type") != "standard":
                    skipped_non_standard += 1
                    continue

                module_path = implementation.get("module")
                factory_name = implementation.get("factory")
                factory_kwargs = implementation.get("factory_kwargs") or {}
                if not isinstance(factory_kwargs, dict):
                    record_error("standard_tool_invalid_factory_kwargs", tool_id=tool_id)
                    factory_kwargs = {}

                if not module_path or not factory_name:
                    record_error("standard_tool_missing_entrypoint", tool_id=tool_id)
                    continue

                input_schema = getattr(tool_record, "input_schema", None)
                output_schema = getattr(tool_record, "output_schema", None)
                error_schema = getattr(tool_record, "error_schema", None)

                # If DB has no schemas, load from MCP schemas folder and optionally backfill DB
                if not isinstance(input_schema, dict) or not isinstance(output_schema, dict):
                    from ..schemas.schema_loader import load_schemas_from_folder

                    file_input, file_output, file_error = load_schemas_from_folder(tool_id)
                    if isinstance(file_input, dict) and isinstance(file_output, dict):
                        input_schema = file_input
                        output_schema = file_output
                        if not isinstance(error_schema, dict):
                            error_schema = file_error if isinstance(file_error, dict) else {}
                        backfill_db = os.getenv("MCP_BACKFILL_SCHEMAS_TO_DB", "true").lower() in ("1", "true", "yes")
                        if backfill_db:
                            try:
                                await db.update_tool_schemas(
                                    tool_id,
                                    tool_record.version,
                                    input_schema,
                                    output_schema,
                                    error_schema if isinstance(error_schema, dict) else None,
                                )
                                await db.session.commit()
                                logger.info(
                                    "standard_tool_schemas_backfilled",
                                    tool_id=tool_id,
                                    version=tool_record.version,
                                )
                            except Exception as backfill_exc:
                                logger.warning(
                                    "standard_tool_schemas_backfill_failed",
                                    tool_id=tool_id,
                                    error=str(backfill_exc),
                                )
                    else:
                        record_error("standard_tool_missing_schemas", tool_id=tool_id)
                        continue
                if not isinstance(error_schema, dict):
                    error_schema = {}

                try:
                    factory = _load_tool_factory(module_path, factory_name)
                    tool_instance = factory(**factory_kwargs)
                except Exception as exc:
                    record_error(
                        "standard_tool_factory_failed",
                        tool_id=tool_id,
                        error=str(exc),
                        module=str(module_path),
                        factory=str(factory_name),
                    )
                    continue

                if not isinstance(tool_instance, ToolBase) and not _is_tool_base_compatible(tool_instance):
                    record_error("standard_tool_invalid_instance", tool_id=tool_id)
                    continue

                # Optional: persist tool output to Postgres when running via MCP
                if getattr(tool_instance, "artifact_persister", None) is None:
                    try:
                        from ..services.artifact_persister import get_artifact_persister
                        persister = get_artifact_persister()
                        if persister is not None:
                            tool_instance.artifact_persister = persister
                    except Exception:
                        pass

                if tool_instance.NAMESPACE != tool_record.tool_id:
                    record_error(
                        "standard_tool_namespace_mismatch",
                        tool_id=tool_id,
                        namespace=tool_instance.NAMESPACE,
                    )
                    continue
                if tool_instance.VERSION != tool_record.version:
                    record_error(
                        "standard_tool_version_mismatch",
                        tool_id=tool_id,
                        version=tool_instance.VERSION,
                        registered_version=tool_record.version,
                    )
                    continue

                register_standard_tool_instance(
                    tool_instance,
                    input_schema=input_schema,
                    output_schema=output_schema,
                    error_schema=error_schema,
                    policy_annotations=getattr(tool_record, "policy_annotations", None),
                    metadata=getattr(tool_record, "metadata_json", None),
                )
                registered_count += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                record_error(
                    "standard_tool_unexpected_error",
                    tool_id=tool_id,
                    error=str(exc),
                )
                continue
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        record_error(
            "standard_tool_loop_unexpected_error",
            error=str(exc),
        )

    if errors:
        sample_limit = int(os.getenv("MCP_STANDARD_TOOL_ERROR_SAMPLE_LIMIT", "25"))
        error_samples = errors[:sample_limit]
        logger.warning(
            "standard_tool_registration_errors",
            error_count=len(errors),
            error_samples=error_samples,
            error_sample_limit=sample_limit,
            errors_truncated=len(errors) > sample_limit,
            registered_count=registered_count,
            total_count=len(tools),
            skipped_inactive=skipped_inactive,
            skipped_non_standard=skipped_non_standard,
        )


async def register_standard_tools_from_db(db_session=None) -> None:
    """Load ToolBase implementations from the tool registry table (MCP's own DB client)."""
    try:
        from ..db.database import AsyncSessionLocal
    except Exception as exc:
        logger.warning("standard_tool_db_import_failed", error=str(exc))
        return

    if db_session is not None:
        await _register_standard_tools_with_session(db_session)
        return

    async with AsyncSessionLocal() as session:
        await _register_standard_tools_with_session(session)


async def _register_tools_and_dispose_engine() -> None:
    """Run DB registration then dispose the engine in the same event loop."""
    await register_standard_tools_from_db()
    try:
        from ..db.database import engine

        await engine.dispose()
        logger.info("standard_tool_db_registration_engine_disposed")
    except Exception as exc:
        logger.debug("standard_tool_db_registration_engine_dispose_failed", error=str(exc))


def register_standard_tools_from_db_sync() -> None:
    """Sync wrapper for DB-driven ToolBase registration. Uses MCP_REGISTER_STANDARD_TOOLS_FROM_DB env.
    Fails if called from within a running event loop; use register_standard_tools_from_db_async instead.
    """
    enabled = os.getenv("MCP_REGISTER_STANDARD_TOOLS_FROM_DB", "true").lower() in {
        "1",
        "true",
        "yes",
    }
    if not enabled:
        logger.info("standard_tool_db_registration_disabled")
        return

    try:
        asyncio.run(_register_tools_and_dispose_engine())
    except RuntimeError as exc:
        logger.warning("standard_tool_db_registration_skipped", error=str(exc))
    except Exception as exc:
        logger.warning("standard_tool_db_registration_failed", error=str(exc))


async def register_standard_tools_from_db_async() -> None:
    """Async DB-driven ToolBase registration. Use when event loop is already running (e.g. middleware)."""
    enabled = os.getenv("MCP_REGISTER_STANDARD_TOOLS_FROM_DB", "true").lower() in {
        "1",
        "true",
        "yes",
    }
    if not enabled:
        logger.info("standard_tool_db_registration_disabled")
        return

    try:
        await _register_tools_and_dispose_engine()
    except Exception as exc:
        logger.warning("standard_tool_db_registration_failed", error=str(exc))


_tools_registered = False


def _register_correlated_summary_tool() -> None:
    """Register CorrelatedSummaryTool (tools.rfp.generateSummary) so it works without DB."""
    # If DB-driven registration is enabled, generateSummary should come from DB, not a local fallback.
    # This prevents confusing double-registration and ensures source-of-truth is the registry table.
    db_enabled = os.getenv("MCP_REGISTER_STANDARD_TOOLS_FROM_DB", "true").lower() in {"1", "true", "yes"}
    if db_enabled:
        return
    if _global_registry.has("tools.rfp.generateSummary"):
        return
    try:
        from ..tools_jtbd.tool_rfp_generate_summary.correlated_summary import (
            create_correlated_summary_tool,
        )

        tool_instance = create_correlated_summary_tool()
        register_standard_tool_instance(tool_instance)
        logger.info("correlated_summary_tool_registered", tool_id=tool_instance.NAMESPACE)
    except Exception as exc:
        logger.warning("correlated_summary_tool_registration_failed", error=str(exc))


def _register_docx_to_text_tool() -> None:
    """Register DocxToTextTool (tools.rfp.docxToText) so it works without DB."""
    if _global_registry.has("tools.rfp.docxToText"):
        return
    try:
        from ..tools_jtbd.docx_to_txt import create_docx_to_text_tool

        tool_instance = create_docx_to_text_tool()
        register_standard_tool_instance(tool_instance)
        logger.info("docx_to_text_tool_registered", tool_id=tool_instance.NAMESPACE)
    except Exception as exc:
        logger.warning("docx_to_text_tool_registration_failed", error=str(exc))


def _register_proposal_ppt_tool() -> None:
    """Register tools.rfp.proposalPpt so it works without DB."""
    if _global_registry.has("tools.rfp.proposalPpt"):
        return
    try:
        from ..tools_jtbd.text_to_pptx import text_to_pptx

        _global_registry.register(text_to_pptx)
    except Exception as exc:
        logger.warning("proposal_ppt_tool_registration_failed", error=str(exc))


def register_tools() -> None:
    """Manually register all tools with proper initialization. Sync; use register_tools_async when in async context."""
    global _tools_registered
    if _tools_registered:
        return
    _tools_registered = True

    # Prefer DB as source-of-truth when enabled, then fall back to local implementations
    # for a predictable minimum tool set.
    register_standard_tools_from_db_sync()

    # Fallback local tools (only if DB didn't register them)
    _register_proposal_ppt_tool()
    _register_docx_to_text_tool()
    _register_correlated_summary_tool()


async def register_tools_async() -> None:
    """Async tool registration. Use when event loop is already running (e.g. HTTP middleware)."""
    global _tools_registered
    if _tools_registered:
        return
    _tools_registered = True

    # Prefer DB as source-of-truth when enabled, then fall back to local implementations
    # for a predictable minimum tool set.
    await register_standard_tools_from_db_async()

    # Fallback local tools (only if DB didn't register them)
    _register_proposal_ppt_tool()
    _register_docx_to_text_tool()
    _register_correlated_summary_tool()
