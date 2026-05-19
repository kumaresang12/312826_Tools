"""Pydantic schemas for the Lineage API."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------

class ExecutionStatus(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    PARTIAL = "partial"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IntegrityCheckStatus(str, Enum):
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


# ---------------------------------------------------------------------------
# Sub-models (shared by request & response)
# ---------------------------------------------------------------------------

class CreatedBy(BaseModel):
    tool_id: str = Field(..., json_schema_extra={"example": "tools.rfp.parseProposal"})
    tool_version: str = Field(..., json_schema_extra={"example": "1.0.0"})
    run_id: Optional[str] = None
    step_id: Optional[str] = None
    invocation_id: Optional[str] = None


class ArtifactReference(BaseModel):
    artifact_id: str
    artifact_version: Optional[str] = None
    artifact_hash: Optional[str] = None
    artifact_type: Optional[str] = None
    role: Optional[str] = None


class MemoryReference(BaseModel):
    memory_id: str
    query: Optional[str] = None
    top_k: Optional[int] = None
    retrieved_count: Optional[int] = None
    query_hash: Optional[str] = None


class LineageInputs(BaseModel):
    artifact_refs: List[ArtifactReference] = Field(default_factory=list)
    memory_refs: List[MemoryReference] = Field(default_factory=list)
    parameters: Dict[str, Any] = Field(default_factory=dict)
    parameters_hash: Optional[str] = None


class PolicyDecision(BaseModel):
    policy_decision_id: str
    policy_name: str
    decision: str
    evaluated_at: Optional[datetime] = None


class GovernanceContext(BaseModel):
    tenant_id: str
    region: str
    classification: str
    policy_decisions: List[PolicyDecision] = Field(default_factory=list)
    approval_ids: List[str] = Field(default_factory=list)


class ExecutionMetadata(BaseModel):
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    duration_ms: Optional[int] = None
    tokens_consumed: Optional[int] = None
    model_used: Optional[str] = None
    status: ExecutionStatus = ExecutionStatus.SUCCESS


# ---------------------------------------------------------------------------
# Create lineage record
# ---------------------------------------------------------------------------

class LineageCreateRequest(BaseModel):
    lineage_record_id: Optional[str] = Field(
        None,
        description="Optional caller-supplied ID; auto-generated if omitted.",
        json_schema_extra={"example": "lineage_rfp_parse_001"},
    )
    artifact_id: str = Field(..., json_schema_extra={"example": "artifact://acme/document/proposal-456"})
    artifact_version: str = Field(..., json_schema_extra={"example": "1.0.0"})
    artifact_type: Optional[str] = None
    created_by: CreatedBy
    inputs: LineageInputs = Field(default_factory=LineageInputs)
    governance: GovernanceContext
    execution: ExecutionMetadata = Field(default_factory=ExecutionMetadata)
    trace_id: Optional[str] = None


# ---------------------------------------------------------------------------
# Lineage record response
# ---------------------------------------------------------------------------

class LineageMetadataOut(BaseModel):
    created_at: Optional[datetime] = None
    created_by_system: Optional[str] = None
    record_hash: str
    signature: Optional[str] = None
    previous_record_hash: Optional[str] = None
    chain_index: Optional[int] = None


class LineageResponse(BaseModel):
    lineage_record_id: str
    artifact_id: Optional[str] = None
    artifact_version: Optional[str] = None
    artifact_type: Optional[str] = None
    created_by: CreatedBy
    inputs: Dict[str, Any] = Field(default_factory=dict)
    governance: Dict[str, Any] = Field(default_factory=dict)
    execution: Dict[str, Any] = Field(default_factory=dict)
    trace_id: Optional[str] = None
    lineage_metadata: LineageMetadataOut

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# Ancestry / Derivations
# ---------------------------------------------------------------------------

class AncestryNode(BaseModel):
    artifact_id: str
    artifact_version: Optional[str] = None
    artifact_type: Optional[str] = None
    created_by_tool: Optional[str] = None
    created_at: Optional[datetime] = None
    depth: int


class LineageAncestryResponse(BaseModel):
    artifact_id: str
    ancestry: List[AncestryNode] = Field(default_factory=list)
    total_ancestors: int = 0
    max_depth_reached: int = 0


class DerivationNode(BaseModel):
    artifact_id: str
    artifact_version: Optional[str] = None
    artifact_type: Optional[str] = None
    created_by_tool: Optional[str] = None
    created_at: Optional[datetime] = None
    depth: int


class LineageDerivationsResponse(BaseModel):
    artifact_id: str
    derivations: List[DerivationNode] = Field(default_factory=list)
    total_derivations: int = 0
    max_depth_reached: int = 0


# ---------------------------------------------------------------------------
# Impact analysis
# ---------------------------------------------------------------------------

class LineageImpactResponse(BaseModel):
    artifact_id: str
    dependent_artifacts: List[DerivationNode] = Field(default_factory=list)
    dependent_count: int = 0
    risk_level: RiskLevel = RiskLevel.LOW


# ---------------------------------------------------------------------------
# Integrity verification
# ---------------------------------------------------------------------------

class LineageIntegrityRequest(BaseModel):
    lineage_record_ids: Optional[List[str]] = None
    verification_window_hours: int = Field(24, ge=1, le=720)


class IntegrityRecordResult(BaseModel):
    lineage_record_id: str
    is_valid: bool
    error_message: Optional[str] = None


class LineageIntegrityResponse(BaseModel):
    check_id: Optional[str] = None
    total_records_checked: int = 0
    records_passed: int = 0
    records_failed: int = 0
    results: List[IntegrityRecordResult] = Field(default_factory=list)
    status: IntegrityCheckStatus = IntegrityCheckStatus.COMPLETED
