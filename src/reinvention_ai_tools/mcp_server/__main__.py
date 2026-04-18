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
    """
    log_level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    log_level = getattr(logging, log_level_name, logging.INFO)

    # stdlib root handler — catches logs from stdlib loggers (auth, idempotency, etc.)
    logging.basicConfig(
        format="%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        level=log_level,
        stream=sys.stderr,
        force=True,
    )

    # structlog — used by tools, calls.py, extraction.py, etc.
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.StackInfoRenderer(),
            structlog.dev.set_exc_info,
            structlog.processors.TimeStamper(fmt="iso"),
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
