"""MCP server entry point.

Supports:
- stdio: for MCP Inspector subprocess / Claude Desktop (default with --transport stdio)
- streamable-http: for MCP Inspector URL (default). Use URL http://<host>:<port>/mcp

Host/port apply only to streamable-http (CLI: --host, --port; env: MCP_HTTP_HOST, MCP_HTTP_PORT).
"""

from __future__ import annotations

import logging
import os
import sys
import warnings

import structlog

# Suppress Pydantic deprecation warnings from litellm (class-based config -> ConfigDict).
# These come from litellm's dependencies and are fixed in newer litellm; harmless until then.
warnings.filterwarnings(
    "ignore",
    message=r".*class-based `config` is deprecated.*ConfigDict.*",
)


def _configure_logging() -> None:
    """Configure stdlib logging + structlog so all tool invocation logs are visible.

    Control verbosity with LOG_LEVEL env var (default: INFO).

    Uses structlog's ``ProcessorFormatter`` as the stdlib handler so that
    **both** structlog loggers *and* stdlib loggers go through the same
    processor chain.  This ensures ``trace_id`` / ``idempotency_key``
    bound via ``structlog.contextvars`` appear in *every* log line,
    regardless of which logging API the call site uses.
    """
    log_level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    log_level = getattr(logging, log_level_name, logging.INFO)

    # Shared pre-chain: applied to *foreign* (stdlib) log entries before
    # they enter the final renderer, AND to native structlog entries.
    _shared_processors: list = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.StackInfoRenderer(),
        structlog.dev.set_exc_info,
        structlog.processors.TimeStamper(fmt="iso"),
    ]

    # ── stdlib root handler via structlog ProcessorFormatter ──────────
    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.dev.ConsoleRenderer(),
        ],
        foreign_pre_chain=_shared_processors,
    )
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(log_level)

    # ── structlog (native) ────────────────────────────────────────────
    structlog.configure(
        processors=[
            *_shared_processors,
            structlog.dev.ConsoleRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )

try:
    from .server import run_server
except ImportError:
    run_server = None   # type: ignore[assignment]

_DEFAULT_HTTP_HOST = "0.0.0.0"
_DEFAULT_HTTP_PORT = 8003


def _get_transport() -> str:
    if "--transport" in sys.argv:
        idx = sys.argv.index("--transport")
        if idx + 1 < len(sys.argv):
            return sys.argv[idx + 1].strip().lower()
    return os.environ.get("MCP_TRANSPORT", "streamable-http")


def _get_http_host() -> str:
    if "--host" in sys.argv:
        idx = sys.argv.index("--host")
        if idx + 1 < len(sys.argv):
            return sys.argv[idx + 1]
    return os.environ.get("MCP_HTTP_HOST", _DEFAULT_HTTP_HOST)


def _get_http_port() -> int:
    if "--port" in sys.argv:
        idx = sys.argv.index("--port")
        if idx + 1 < len(sys.argv):
            return int(sys.argv[idx + 1])
    return int(os.environ.get("MCP_HTTP_PORT", str(_DEFAULT_HTTP_PORT)))


if __name__ == "__main__":
    _configure_logging()
    if run_server is None:
        print("Error: MCP runtime not available. Install fastmcp dependency.", file=sys.stderr)
        sys.exit(1)
    transport = _get_transport()
    if transport in ("stdio", "streamable-http", "http"):
        run_server(
            transport=transport,
            host=_get_http_host() if transport != "stdio" else None,
            port=_get_http_port() if transport != "stdio" else None,
        )
    else:
        print(
            f"Error: Unknown transport {transport!r}. Use stdio or streamable-http.",
            file=sys.stderr,
        )
        sys.exit(1)
