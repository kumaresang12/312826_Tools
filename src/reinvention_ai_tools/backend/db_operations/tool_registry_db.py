from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import update, and_
from typing import List, Optional, Dict, Any
from datetime import datetime

from reinvention_ai_tools.backend.data_models.tenant import TenantSettings
from reinvention_ai_tools.backend.data_models.admin import ToolsRegistry
from reinvention_ai_tools.backend.schemas.admin_schemas import ToolStatus

class ToolRegistryDB:
    def __init__(self, db_session: AsyncSession):
        self.session = db_session

    async def register_tool(self, tool_data: Dict[str, Any]) -> ToolsRegistry:
        tool = ToolsRegistry(**tool_data)
        self.session.add(tool)
        await self.session.flush()
        return tool

    async def get_tool(self, tool_id: str, version: str) -> Optional[ToolsRegistry]:
        result = await self.session.execute(
            select(ToolsRegistry).where(
                and_(ToolsRegistry.tool_id == tool_id, ToolsRegistry.version == version)
            )
        )
        return result.scalars().first()

    async def list_tools(self, tool_id: Optional[str] = None, status: Optional[ToolStatus] = None) -> List[ToolsRegistry]:
        query = select(ToolsRegistry)
        if tool_id:
            query = query.where(ToolsRegistry.tool_id == tool_id)
        if status:
            query = query.where(ToolsRegistry.status == status)
        
        result = await self.session.execute(query)
        return result.scalars().all()

    async def update_tool_status(self, tool_id: str, version: str, status: ToolStatus) -> bool:
        result = await self.session.execute(
            update(ToolsRegistry)
            .where(and_(ToolsRegistry.tool_id == tool_id, ToolsRegistry.version == version))
            .values(status=status)
        )
        return result.rowcount > 0

    async def get_tenant_settings(self, tenant_id: str) -> Optional[TenantSettings]:
        result = await self.session.execute(
            select(TenantSettings).where(TenantSettings.tenant_id == tenant_id)
        )
        return result.scalars().first()

    async def upsert_tenant_settings(self, tenant_id: str, settings_data: Dict[str, Any]) -> TenantSettings:
        existing = await self.get_tenant_settings(tenant_id)
        if existing:
            for key, value in settings_data.items():
                setattr(existing, key, value)
            existing.updated_at = datetime.utcnow()
        else:
            existing = TenantSettings(tenant_id=tenant_id, **settings_data)
            self.session.add(existing)
        
        await self.session.flush()
        return existing

    async def update_kill_switch(self, tenant_id: str, enabled: bool, reason: str, expires_at: Optional[datetime]) -> bool:
        result = await self.session.execute(
            update(TenantSettings)
            .where(TenantSettings.tenant_id == tenant_id)
            .values(
                kill_switch_enabled=enabled,
                kill_switch_reason=reason,
                kill_switch_expires_at=expires_at,
                updated_at=datetime.utcnow()
            )
        )
        if result.rowcount == 0 and enabled:
            new_settings = TenantSettings(
                tenant_id=tenant_id,
                kill_switch_enabled=enabled,
                kill_switch_reason=reason,
                kill_switch_expires_at=expires_at
            )
            self.session.add(new_settings)
            return True
        return result.rowcount > 0

