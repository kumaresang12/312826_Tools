import sys
import os

from .handlers.tool_handler import ToolExecutor
from .registry.tool import Tool, tool
from .registry.tool_registry import ToolRegistry, get_registry, register_tools
from .registry.types import ToolCall, ToolResult, ToolSchema

try:
    from .server import __version__, mcp_app, register_standard_tool, run_server
except ImportError:
    run_server = None
    mcp_app = None
    register_standard_tool = None

__product__ = "Reinvention.AI Tools"

__all__ = [
    "Tool",
    "tool",
    "ToolRegistry",
    "get_registry",
    "register_tools",
    "ToolExecutor",
    "ToolCall",
    "ToolResult",
    "ToolSchema",
    "run_server",
    "mcp_app",
    "register_standard_tool",
    "__version__",
    "__product__",
]


