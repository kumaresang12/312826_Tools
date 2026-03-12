from sqlalchemy import (
    Column,
    String,
    Text,
    DateTime,
    func,
    ForeignKey,
    Integer,
    JSON,
    Boolean,
    BigInteger,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
import uuid
from reinvention_ai_tools.backend.db_operations.database import Base

class Artifact(Base):
    __tablename__ = "artifacts"

    artifact_id = Column(String, primary_key=True, default=lambda: f"artifact://default/unknown/{uuid.uuid4()}")
    tenant_id = Column(String, ForeignKey("tenant_settings.tenant_id"), nullable=False, index=True)
    version = Column(String(20), nullable=False)
    parent_version = Column(String(20), nullable=True)
    artifact_type = Column(String(50), nullable=False)
    classification = Column(String(50), nullable=False)
    residency = Column(String(50), nullable=False)
    storage_uri = Column(Text, nullable=False)
    size_bytes = Column(BigInteger, nullable=False)
    content_hash = Column(String(64), nullable=False)
    metadata_json = Column("metadata", JSON, default=dict)
    tags = Column(ARRAY(String), default=list)
    lineage_record_id = Column(String, ForeignKey("lineage_records.lineage_record_id"), nullable=True)
    created_by_tool = Column(String, nullable=False)
    tool_version = Column(String(20), nullable=False)
    status = Column(String(20), default="active")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    deleted_by = Column(String, nullable=True)
    deletion_reason = Column(String, nullable=True)
    retention_expires_at = Column(DateTime(timezone=True), nullable=False)
    legal_hold = Column(Boolean, default=False)
    legal_hold_case_id = Column(String, nullable=True)
    legal_hold_applied_at = Column(DateTime(timezone=True), nullable=True)


class ArtifactVersion(Base):
    __tablename__ = "artifact_versions" 
    __table_args__ = (
        UniqueConstraint("artifact_id", "tenant_id", "version", name="uq_artifact_versions_artifact_tenant_version"),
    )

    version_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    artifact_id = Column(String, ForeignKey("artifacts.artifact_id"), nullable=False, index=True)
    tenant_id = Column(String, nullable=False)
    version = Column(String(20), nullable=False)
    parent_version = Column(String(20), nullable=True)
    change_summary = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    created_by_tool = Column(String, nullable=False)
    lineage_record_id = Column(String, ForeignKey("lineage_records.lineage_record_id"), nullable=True)
    status = Column(String(20), default="active")
