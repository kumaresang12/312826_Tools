from sqlalchemy import Column, String, DateTime, func, JSON, BigInteger, ForeignKey
from sqlalchemy.dialects.postgresql import ARRAY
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

