"""MCP server's own ORM models for tool registry table. No backend imports."""

from __future__ import annotations

import enum
from sqlalchemy import Boolean, Column, DateTime, Enum, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB

from .database import Base


class ArtifactStatus(enum.Enum):
    active = "active"
    deprecated = "deprecated"
    retired = "retired"


class ToolsRegistry(Base):
    """Maps to the same tool_registry table used by the backend."""

    __tablename__ = "tool_registry"

    tool_id = Column(String, primary_key=True)
    version = Column(String, primary_key=True)

    metadata_json = Column(JSONB, nullable=False)
    implementation_json = Column(JSONB, nullable=True)  # { module, factory, factory_kwargs, registration_type }
    registration_type = Column(String, nullable=True)
    input_schema = Column(JSONB, nullable=False)
    output_schema = Column(JSONB, nullable=False)
    error_schema = Column(JSONB, nullable=True)
    policy_annotations = Column(JSONB, nullable=True)

    status = Column(Enum(ArtifactStatus, name="artifact_status"), nullable=False, default=ArtifactStatus.active)
    registered_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    registered_by = Column(String, nullable=False)
    deprecated_at = Column(DateTime(timezone=True), nullable=True)
    deprecation_reason = Column(Text, nullable=True)
    replacement_version = Column(String, nullable=True)
    support_ends_at = Column(DateTime(timezone=True), nullable=True)
    retired_at = Column(DateTime(timezone=True), nullable=True)
    schema_uri = Column(Text, nullable=False)
    notify_on_completion = Column(Boolean, nullable=False, server_default="false")
