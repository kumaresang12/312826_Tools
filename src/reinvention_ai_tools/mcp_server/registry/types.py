"""Type definitions for reinvention_ai_tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ParameterSchema:
    """Schema for a tool parameter."""

    name: str
    type: str
    description: str
    required: bool = True
    default: Any = None
    enum: list[str] | None = None


@dataclass
class ToolSchema:
    """Schema for a tool."""

    name: str
    description: str
    parameters: list[ParameterSchema] = field(default_factory=list)


@dataclass
class ToolCall:
    """A request to execute a tool."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolResult:
    """The result of a tool execution."""

    call_id: str
    tool_name: str
    success: bool
    result: Any
    error: str | None
    duration_ms: float

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "call_id": self.call_id,
            "tool_name": self.tool_name,
            "success": self.success,
            "result": self.result,
            "error": self.error,
            "duration_ms": self.duration_ms,
        }

