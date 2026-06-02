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
    """Configure stdlib logging + structlog so all tool invocation logs are visible
    and captured by OTEL's LoggingHandler for export to Loki.

    Control verbosity with LOG_LEVEL env var (default: INFO).
    """
    log_level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    log_level = getattr(logging, log_level_name, logging.INFO)

    # stdlib "foreign" records (uvicorn, httpx, sqlalchemy, etc.)
    _shared_processors: list = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.StackInfoRenderer(),
        structlog.dev.set_exc_info,
        structlog.processors.TimeStamper(fmt="iso"),
    ]

    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.dev.ConsoleRenderer(),
        ],
        foreign_pre_chain=_shared_processors,
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)

    if not any(type(h) is logging.StreamHandler for h in root_logger.handlers):
        root_logger.addHandler(handler)

    # every structlog call (tools, artifact_persister, calls.py, etc.)
    structlog.configure(
        processors=[
            *_shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),  # KEY: uses stdlib, not PrintLogger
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
    _log = logging.getLogger(__name__)
    if run_server is None:
        _log.error("MCP runtime not available. Install fastmcp dependency.")
        sys.exit(1)
    transport = _get_transport()
    if transport in ("stdio", "streamable-http", "http"):
        run_server(
            transport=transport,
            host=_get_http_host() if transport != "stdio" else None,
            port=_get_http_port() if transport != "stdio" else None,
        )
    else:
        _log.error("Unknown transport %r. Use stdio or streamable-http.", transport)
        sys.exit(1)
