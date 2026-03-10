"""MCP server's own tool registry DB client. No backend imports."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import and_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from .models import ToolsRegistry
from .schemas import ToolStatus


class ToolRegistryDB:
    """Read and optionally update tool registry table. Used only by MCP server."""

    def __init__(self, db_session: AsyncSession) -> None:
        self.session = db_session

    async def list_tools(
        self,
        tool_id: Optional[str] = None,
        status: Optional[ToolStatus] = None,
    ) -> List[ToolsRegistry]:
        query = select(ToolsRegistry)
        if tool_id:
            query = query.where(ToolsRegistry.tool_id == tool_id)
        if status is not None:
            query = query.where(ToolsRegistry.status == status)
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def update_tool_schemas(
        self,
        tool_id: str,
        version: str,
        input_schema: Dict[str, Any],
        output_schema: Dict[str, Any],
        error_schema: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Update input/output/error schemas for a tool (e.g. after backfilling from YAML)."""
        values: Dict[str, Any] = {
            "input_schema": input_schema,
            "output_schema": output_schema,
        }
        if error_schema is not None:
            values["error_schema"] = error_schema
        result = await self.session.execute(
            update(ToolsRegistry)
            .where(
                and_(
                    ToolsRegistry.tool_id == tool_id,
                    ToolsRegistry.version == version,
                )
            )
            .values(**values)
        )
        return result.rowcount > 0
