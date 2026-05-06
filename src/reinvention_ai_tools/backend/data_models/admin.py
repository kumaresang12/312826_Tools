from sqlalchemy import (Boolean, Column, String, Text, DateTime, Enum, func)
from sqlalchemy.dialects.postgresql import JSONB
from reinvention_ai_tools.backend.db_operations.database import Base
import enum


class ArtifactStatus(enum.Enum):
    active = "active"
    deprecated = "deprecated"
    retired = "retired"


class ToolsRegistry(Base):
    __tablename__ = "tool_registry"

    # Composite Primary Key
    tool_id = Column(String, primary_key=True)
    version = Column(String, primary_key=True)

    # Metadata
    metadata_json = Column(JSONB, nullable=False)
    input_schema = Column(JSONB, nullable=False)
    output_schema = Column(JSONB, nullable=False)
    error_schema = Column(JSONB, nullable=True)
    policy_annotations = Column(JSONB, nullable=True)    
    implementation_json = Column(JSONB, nullable=False)

    # Lifecycle
    registration_type = Column(String, nullable=False)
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

