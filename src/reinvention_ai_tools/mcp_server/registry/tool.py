"""Tool - Base tool definition and decorator."""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field
from typing import Any, Callable, get_type_hints

from .types import ParameterSchema, ToolSchema


@dataclass
class Tool:
    """A tool that can be executed by an AI agent."""

    name: str
    description: str
    function: Callable[..., Any]
    schema: ToolSchema
    tags: list[str] = field(default_factory=list)
    is_async: bool = False
    version: str | None = None
    schema_version: str | None = None
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    error_schema: dict[str, Any] | None = None
    policy_annotations: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None

    async def execute(self, **kwargs: Any) -> Any:
        """Execute the tool with given arguments."""
        if self.is_async:
            return await self.function(**kwargs)
        return self.function(**kwargs)

    async def __call__(self, **kwargs: Any) -> Any:
        """Allow calling a Tool instance like its wrapped function."""
        return await self.execute(**kwargs)

    def to_openai_format(self) -> dict[str, Any]:
        """Convert to OpenAI function calling format."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": {
                        param.name: {
                            "type": param.type,
                            "description": param.description,
                        }
                        for param in self.schema.parameters
                    },
                    "required": [
                        param.name
                        for param in self.schema.parameters
                        if param.required
                    ],
                },
            },
        }

    def to_anthropic_format(self) -> dict[str, Any]:
        """Convert to Anthropic tool use format."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {
                "type": "object",
                "properties": {
                    param.name: {
                        "type": param.type,
                        "description": param.description,
                    }
                    for param in self.schema.parameters
                },
                "required": [
                    param.name
                    for param in self.schema.parameters
                    if param.required
                ],
            },
        }


def tool(
    name: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
    version: str | None = None,
    schema_version: str | None = None,
) -> Callable[[Callable[..., Any]], Tool]:
    """Decorator to create a tool from a function."""

    def decorator(func: Callable[..., Any]) -> Tool:
        tool_name = name or func.__name__
        tool_description = description or func.__doc__ or ""

        # Extract parameter information from type hints and signature
        sig = inspect.signature(func)
        hints = get_type_hints(func) if hasattr(func, "__annotations__") else {}

        parameters: list[ParameterSchema] = []
        for param_name, param in sig.parameters.items():
            if param_name in ("self", "cls"):
                continue

            param_type = _python_type_to_json_type(hints.get(param_name, str))
            parameters.append(
                ParameterSchema(
                    name=param_name,
                    type=param_type,
                    description=f"Parameter: {param_name}",
                    required=param.default == inspect.Parameter.empty,
                )
            )

        schema = ToolSchema(
            name=tool_name,
            description=tool_description,
            parameters=parameters,
        )

        return Tool(
            name=tool_name,
            description=tool_description,
            function=func,
            schema=schema,
            tags=tags or [],
            is_async=inspect.iscoroutinefunction(func),
            version=version,
            schema_version=schema_version,
        )

    return decorator


def _python_type_to_json_type(python_type: type) -> str:
    """Convert Python type to JSON Schema type."""
    type_mapping = {
        str: "string",
        int: "integer",
        float: "number",
        bool: "boolean",
        list: "array",
        dict: "object",
    }
    return type_mapping.get(python_type, "string")


_TOOL_ID_PATTERN = re.compile(
    r"^tools\.[a-z][a-zA-Z0-9]*\.[a-z][a-zA-Z0-9]*(?:\.[a-z][a-zA-Z0-9]*)?$"
)


def is_valid_tool_id(name: str) -> bool:
    """Check tool ID against ADR-001 namespace rules."""
    return bool(_TOOL_ID_PATTERN.fullmatch(name))


def validate_tool_id(name: str) -> None:
    """Validate tool ID and raise if invalid."""
    if not is_valid_tool_id(name):
        raise ValueError(
            "Tool ID must follow ADR-001 namespace format "
            "'tools.<domain>.<action>[.<variant>]' using camelCase."
        )
