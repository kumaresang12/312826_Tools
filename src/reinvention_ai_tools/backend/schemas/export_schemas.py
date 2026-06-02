"""Export schemas for artifact export API."""

from datetime import datetime
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field


class ExportFormat(str, Enum):
    """Supported export formats."""
    PDF = "pdf"
    MARKDOWN = "markdown"
    JSON = "json"
    YAML = "yaml"
    CSV = "csv"
    ZIP = "zip"
    DOCX = "docx"
    PPTX = "pptx"


# Maps each artifact type to its allowed export formats.
ARTIFACT_TYPE_EXPORT_FORMATS: dict[str, list[ExportFormat]] = {
    "document":        [ExportFormat.PDF, ExportFormat.MARKDOWN, ExportFormat.DOCX, ExportFormat.PPTX],
    "manifest":        [ExportFormat.JSON, ExportFormat.YAML],
    "template_bundle": [ExportFormat.ZIP],
    "dataset_snapshot":[ExportFormat.JSON, ExportFormat.CSV],
    "code_bundle":     [ExportFormat.ZIP],
    "structured_json": [ExportFormat.JSON],
}


class ExportOptions(BaseModel):
    """Format-specific export options."""
    watermark: bool = Field(
        default=True,
        description="Apply watermark (mandatory for Confidential/Restricted)",
    )
    include_metadata: bool = Field(
        default=True,
        description="Include artifact metadata in export",
    )


class ExportRequest(BaseModel):
    """Request body for artifact export."""
    format: ExportFormat = Field(
        ...,
        description="Export format; artifact type determines allowed formats",
    )
    version: Optional[str] = Field(
        None,
        description="Version to export (omit for latest)",
        json_schema_extra={"example": "1.2.0"},
    )
    options: Optional[ExportOptions] = None


class ExportResponse(BaseModel):
    """Response returned after a successful export request."""
    export_id: str = Field(..., json_schema_extra={"example": "export_12345"})
    artifact_id: str
    format: ExportFormat
    signed_url: Optional[str] = Field(
        None,
        description="Signed URL for download (expires in 24 hours)",
        json_schema_extra={"example": "https://artifacts-us-east.s3.amazonaws.com/exports/export_12345.pdf?..."},
    )
    expires_at: Optional[datetime] = Field(None, description="When signed URL expires")
    export_size_bytes: Optional[int] = None
    watermark_applied: Optional[bool] = None
    policy_decision_id: Optional[str] = Field(
        None,
        description="OPA policy decision that allowed export",
    )


class AvailableFormatsResponse(BaseModel):
    """MVP response listing formats available for a given artifact."""
    artifact_id: str
    artifact_type: str
    available_formats: List[ExportFormat]

