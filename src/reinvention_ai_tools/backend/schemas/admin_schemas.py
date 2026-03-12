from pydantic import BaseModel, Field, HttpUrl
from typing import List, Optional, Dict, Any, Union
from datetime import datetime
from enum import Enum

class ToolStatus(str, Enum):
    ACTIVE = "active"
    DEPRECATED = "deprecated"
    RETIRED = "retired"

class ToolMetadata(BaseModel):
    title: Optional[str] = Field(None, example="RFP Proposal Parser")
    description: Optional[str] = Field(None, example="Parse RFP documents into structured proposals")
    domain: Optional[str] = Field(None, example="rfp")

class PolicyAnnotations(BaseModel):
    allowed_classifications: Optional[List[str]] = None
    required_redaction: Optional[bool] = None

class ToolRegistrationRequest(BaseModel):
    tool_id: str = Field(..., pattern=r'^tools\.[a-z][a-zA-Z0-9]*\.[a-z][a-zA-Z0-9]*(?:\.[a-z][a-zA-Z0-9]*)?$', example="tools.rfp.parseProposal")
    version: str = Field(..., pattern=r'^\d+\.\d+\.\d+$', example="1.0.0")
    implementation_json: Dict[str, Any]
    registration_type: str = Field(..., example="standard")
    metadata: Optional[ToolMetadata] = None
    input_schema: Dict[str, Any]
    output_schema: Dict[str, Any]
    error_schema: Dict[str, Any]
    policy_annotations: Optional[PolicyAnnotations] = None

class ToolRegistrationResponse(ToolRegistrationRequest):
    registered_at: datetime
    registered_by: str = Field(..., example="tools_squad_lead")
    status: ToolStatus
    schema_uri: Optional[str] = Field(None, example="https://tools.reinvention.ai/schemas/tools.rfp.parseProposal-input-v1.0.json")

class ToolSummary(BaseModel):
    tool_id: str
    latest_version: str
    all_versions: List[str]
    status: ToolStatus
    registered_at: datetime

class ToolListResponse(BaseModel):
    tools: List[ToolSummary]
    total_count: int

class ToolBudgets(BaseModel):
    max_tokens_per_day: Optional[int] = Field(None, example=1000000)
    max_artifacts_per_day: Optional[int] = Field(None, example=10000)
    max_exports_per_day: Optional[int] = Field(None, example=1000)

class ExportSettings(BaseModel):
    watermark_required: bool = True
    allowed_formats: List[str] = []

class TenantSettingsResponse(BaseModel):
    tenant_id: str
    tool_allowlist: List[str] = Field(default_factory=list, description="List of allowed tool IDs (empty = all allowed)")
    tool_budgets: Optional[ToolBudgets] = None
    export_settings: Optional[ExportSettings] = None
    kill_switch_enabled: bool = False
    updated_at: datetime

class UpdateTenantSettingsRequest(BaseModel):
    tool_allowlist: Optional[List[str]] = None
    tool_budgets: Optional[ToolBudgets] = None
    export_settings: Optional[ExportSettings] = None

class UsageTimePeriod(BaseModel):
    start_date: datetime
    end_date: datetime

class ToolInvocations(BaseModel):
    total: int
    by_tool: Dict[str, int]

class ArtifactsCreated(BaseModel):
    total: int
    by_type: Dict[str, int]

class ExportsGenerated(BaseModel):
    total: int
    by_format: Dict[str, int]

class TokensConsumed(BaseModel):
    total: int
    by_model: Dict[str, int]

class UsageStatisticsResponse(BaseModel):
    tenant_id: str
    time_period: UsageTimePeriod
    tool_invocations: ToolInvocations
    artifacts_created: ArtifactsCreated
    exports_generated: ExportsGenerated
    tokens_consumed: TokensConsumed
    storage_usage_bytes: int

class UsageHistoryDataPoint(BaseModel):
    timestamp: datetime
    value: float

class UsageHistoryResponse(BaseModel):
    tenant_id: str
    metric: str
    granularity: str
    data_points: List[UsageHistoryDataPoint]

class ErrorDetail(BaseModel):
    code: str
    message: str
    details: Optional[Dict[str, Any]] = None
    trace_id: Optional[str] = None

class ErrorResponse(BaseModel):
    error: ErrorDetail

class DeprecateToolRequest(BaseModel):
    deprecation_reason: str = Field(..., example="Security vulnerability fixed in v2.0.0")
    replacement_version: Optional[str] = Field(None, example="2.0.0")
    support_ends_at: Optional[datetime] = None

class RetireToolRequest(BaseModel):
    retirement_reason: str = Field(..., example="End of support period")
    replacement_version: str = Field(..., example="2.0.0")

class UpdateKillSwitchRequest(BaseModel):
    enabled: bool
    reason: str
    expires_at: Optional[datetime] = None

class DeprecateToolResponse(BaseModel):
    tool_id: str
    version: str
    status: str = "deprecated"
    deprecated_at: datetime
    support_ends_at: Optional[datetime] = None

class RetireToolResponse(BaseModel):
    tool_id: str
    version: str
    status: str = "retired"
    retired_at: datetime

class DiagnosticBundleRequest(BaseModel):
    tenant_id: Optional[str] = None
    include_logs: bool = True
    include_metrics: bool = True
    time_window_hours: int = 24

class DiagnosticBundleResponse(BaseModel):
    bundle_id: str
    status: str
    estimated_completion: datetime

class ToolInvokeRequest(BaseModel):
    tool_id: str = Field(..., example="tools.rfp.parseProposal")
    version: str = Field(..., example="1.0.0")
    payload: Dict[str, Any]
    tenant_id: str = Field(default="acme", example="acme")
    region: str = Field(default="us-east-1", example="us-east-1")
    classification: str = Field(default="Internal", example="Internal")
    artifact_type: str = Field(default="structured_json", example="structured_json")
    artifact_id: Optional[str] = Field(default=None, example="artifact://acme/document/proposal-456")
    base_artifact_id: Optional[str] = Field(default=None, example="artifact://acme/document/proposal-456")
    new_version: Optional[str] = Field(default=None, example="1.1.0")
    parent_version: Optional[str] = Field(default=None, example="1.0.0")
    change_summary: Optional[str] = Field(default=None, example="Added compliance section")

class ToolInvokeResponse(BaseModel):
    tool_id: str
    version: str
    response: Any
    artifact: Optional[Any] = None 

