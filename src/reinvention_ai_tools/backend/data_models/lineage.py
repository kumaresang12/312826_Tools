from sqlalchemy import Column, String, DateTime, func, JSON, BigInteger, ForeignKey, Text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
import uuid
from reinvention_ai_tools.backend.db_operations.database import Base

class LineageRecord(Base):
    """
    SQLAlchemy model for LINEAGE_RECORDS.
    Tracks the provenance and execution context of artifact creation.
    """
    __tablename__ = "lineage_records"

    lineage_record_id = Column(String, primary_key=True, index=True)
    artifact_id = Column(String, ForeignKey("artifacts.artifact_id"), nullable=True)
    artifact_version = Column(String(20), nullable=True)
    artifact_type = Column(String(50), nullable=True)
    tool_id = Column(String, nullable=False)
    tool_version = Column(String(20), nullable=False)
    run_id = Column(String, nullable=True)
    step_id = Column(String, nullable=True)
    invocation_id = Column(String, nullable=True)
    inputs = Column(JSON, default={}, server_default='{}')
    input_artifact_hashes = Column(JSON, default={}, server_default='{}')
    parameters_hash = Column(String(64), nullable=True)
    tenant_id = Column(String, nullable=False, index=True)
    region = Column(String(50), nullable=True)
    classification = Column(String(50), nullable=True)
    policy_decisions = Column(JSON, default={}, server_default='{}')
    approval_ids = Column(ARRAY(String), default=[], server_default='{}')
    execution = Column(JSON, default={}, server_default='{}')
    trace_id = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    created_by_system = Column(String, nullable=True)
    record_hash = Column(String(64), nullable=False)
    signature = Column(String, nullable=True)
    previous_record_hash = Column(String(64), nullable=True)
    chain_index = Column(BigInteger, nullable=True)


class LineageGraphEdge(Base):
    """
    Denormalized lineage graph for fast ancestry/derivation queries.
    Represents 'artifact A was derived from artifact B'.
    """
    __tablename__ = "lineage_graph_edges"

    edge_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_artifact_id = Column(String, ForeignKey("artifacts.artifact_id"), nullable=False, index=True)
    source_version = Column(String(50), nullable=True)
    target_artifact_id = Column(String, ForeignKey("artifacts.artifact_id"), nullable=False, index=True)
    target_version = Column(String(50), nullable=False)
    lineage_record_id = Column(String, ForeignKey("lineage_records.lineage_record_id"), nullable=False)
    tool_id = Column(String, nullable=False)
    tenant_id = Column(String, nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class LineageIntegrityCheck(Base):
    """
    Tracks daily integrity verification runs.
    """
    __tablename__ = "lineage_integrity_checks"

    check_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    check_started_at = Column(DateTime(timezone=True), nullable=False)
    check_completed_at = Column(DateTime(timezone=True), nullable=True)
    total_records_checked = Column(BigInteger, nullable=False, default=0)
    records_passed = Column(BigInteger, nullable=False, default=0)
    records_failed = Column(BigInteger, nullable=False, default=0)
    failures = Column(JSON, nullable=True)
    status = Column(String(50), nullable=False, default="in_progress")
    region = Column(String(50), nullable=False)

