from sqlalchemy import Column, String, Text, DateTime, func, Integer, JSON, Boolean, BigInteger
from sqlalchemy.dialects.postgresql import ARRAY
from reinvention_ai_tools.backend.db_operations.database import Base

class TenantSettings(Base):
    """
    SQLAlchemy model for Tenant-specific configurations and limits.
    Controls tool access, API quotas, and emergency kill switches.
    """
    __tablename__ = "tenant_settings"

    tenant_id = Column(String, primary_key=True, index=True)
    tool_allowlist = Column(ARRAY(String), default=[], server_default='{}')
    max_tokens_per_day = Column(BigInteger, nullable=True)
    max_artifacts_per_day = Column(Integer, nullable=True)
    max_exports_per_day = Column(Integer, nullable=True)
    export_settings = Column(JSON, default={}, server_default='{}')
    kill_switch_enabled = Column(Boolean, default=False, server_default='false')
    kill_switch_reason = Column(Text, nullable=True)
    kill_switch_enabled_at = Column(DateTime(timezone=True), nullable=True)
    kill_switch_expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

