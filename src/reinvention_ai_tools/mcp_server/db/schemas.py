"""MCP server's own schemas for DB tool registration. No backend imports."""

from __future__ import annotations

from enum import Enum


class ToolStatus(str, Enum):
    ACTIVE = "active"
    DEPRECATED = "deprecated"
    RETIRED = "retired"
