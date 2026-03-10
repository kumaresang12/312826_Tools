"""
Test data factories for generating test artifacts and related objects.
"""

from datetime import datetime, timedelta
from typing import Optional, Dict, Any
import uuid

from tools.data_models.artifact import Artifact as ArtifactModel, ArtifactVersion as VersionModel
from tools.data_models.lineage import LineageRecord
from tools.schemas.artifact_schemas import (
    CreateArtifactRequest,
    ArtifactMetadata,
    ArtifactResponse,
    ClassificationLevel,
    SUPPORTED_ARTIFACT_TYPES,
    ArtifactStatus
)


def create_test_artifact_metadata(
    title: str = "Test Artifact",
    description: str = "Test artifact description",
    format: str = "markdown",
    created_by_tool: str = "test.tool.create",
    tool_version: str = "1.0.0",
    **kwargs
) -> ArtifactMetadata:
    """
    Factory for creating test ArtifactMetadata.
    
    Args:
        title: Artifact title
        description: Artifact description
        format: File format
        created_by_tool: Tool identifier
        tool_version: Tool version
        **kwargs: Additional metadata fields
    
    Returns:
        ArtifactMetadata instance
    """
    return ArtifactMetadata(
        title=title,
        description=description,
        format=format,
        created_by_tool=created_by_tool,
        tool_version=tool_version,
        **kwargs
    )


def create_test_artifact_request(
    idempotency_key: Optional[str] = None,
    tenant_id: str = "test-tenant",
    artifact_type: SUPPORTED_ARTIFACT_TYPES = SUPPORTED_ARTIFACT_TYPES.DOCUMENT,
    classification: ClassificationLevel = ClassificationLevel.INTERNAL,
    content_uri: str = "temp-storage/test-file.md",
    lineage_record_id: Optional[str] = None,
    tags: Optional[list] = None,
    metadata: Optional[ArtifactMetadata] = None
) -> CreateArtifactRequest:
    """
    Factory for creating test CreateArtifactRequest.
    
    Args:
        idempotency_key: Unique idempotency key
        tenant_id: Tenant identifier
        artifact_type: Type of artifact
        classification: Classification level
        content_uri: URI to artifact content
        lineage_record_id: Lineage record ID
        tags: List of tags
        metadata: Artifact metadata
    
    Returns:
        CreateArtifactRequest instance
    """
    if idempotency_key is None:
        idempotency_key = f"test-run-{uuid.uuid4()}-step-1-artifact-1"
    
    if lineage_record_id is None:
        lineage_record_id = f"lineage_{uuid.uuid4()}"
    
    if tags is None:
        tags = ["test", "unit-test"]
    
    if metadata is None:
        metadata = create_test_artifact_metadata()
    
    return CreateArtifactRequest(
        idempotency_key=idempotency_key,
        tenant_id=tenant_id,
        artifact_type=artifact_type,
        metadata=metadata,
        classification=classification,
        content_uri=content_uri,
        lineage_record_id=lineage_record_id,
        tags=tags
    )


def create_test_artifact_model(
    artifact_id: Optional[str] = None,
    tenant_id: str = "test-tenant",
    version: str = "1.0.0",
    artifact_type: str = "document",
    classification: str = "Internal",
    residency: str = "US-EAST",
    storage_uri: Optional[str] = None,
    size_bytes: int = 1024,
    content_hash: str = "test-hash-123",
    metadata_json: Optional[Dict[str, Any]] = None,
    tags: Optional[list] = None,
    lineage_record_id: Optional[str] = None,
    created_by_tool: str = "test.tool.create",
    tool_version: str = "1.0.0",
    status: str = "active"
) -> ArtifactModel:
    """
    Factory for creating test Artifact database model.
    
    Args:
        artifact_id: Unique artifact identifier
        tenant_id: Tenant identifier
        version: Semantic version
        artifact_type: Type of artifact
        classification: Classification level
        residency: Data residency region
        storage_uri: Storage location URI
        size_bytes: Size in bytes
        content_hash: Content hash
        metadata_json: Metadata dictionary
        tags: List of tags
        lineage_record_id: Lineage record ID
        created_by_tool: Tool identifier
        tool_version: Tool version
        status: Artifact status
    
    Returns:
        ArtifactModel instance
    """
    if artifact_id is None:
        artifact_id = f"artifact://{tenant_id}/{artifact_type}/test-file-{uuid.uuid4()}"
    
    if storage_uri is None:
        storage_uri = f"{tenant_id}/{artifact_type}/test-file.md"
    
    if metadata_json is None:
        metadata_json = {
            "title": "Test Artifact",
            "description": "Test artifact",
            "format": "markdown",
            "created_by_tool": created_by_tool,
            "tool_version": tool_version
        }
    
    if tags is None:
        tags = ["test"]
    
    if lineage_record_id is None:
        lineage_record_id = f"lineage_{uuid.uuid4()}"
    
    return ArtifactModel(
        artifact_id=artifact_id,
        tenant_id=tenant_id,
        version=version,
        artifact_type=artifact_type,
        classification=classification,
        residency=residency,
        storage_uri=storage_uri,
        size_bytes=size_bytes,
        content_hash=content_hash,
        metadata_json=metadata_json,
        tags=tags,
        lineage_record_id=lineage_record_id,
        created_by_tool=created_by_tool,
        tool_version=tool_version,
        status=status,
        retention_expires_at=datetime.utcnow() + timedelta(days=90)
    )


def create_test_lineage_record(
    lineage_record_id: Optional[str] = None,
    tool_id: str = "test.tool.create",
    tool_version: str = "1.0.0",
    tenant_id: str = "test-tenant",
    record_hash: str = "test-hash-123",
    artifact_type: str = "document",
    artifact_id: Optional[str] = None,
    artifact_version: Optional[str] = None,
    classification: Optional[str] = None
) -> LineageRecord:
    """
    Factory for creating test LineageRecord.
    
    Args:
        lineage_record_id: Unique lineage identifier
        tool_id: Tool identifier
        tool_version: Tool version
        tenant_id: Tenant identifier
        record_hash: Content hash
        artifact_type: Type of artifact
        artifact_id: Associated artifact ID
        artifact_version: Artifact version
        classification: Classification level
    
    Returns:
        LineageRecord instance
    """
    if lineage_record_id is None:
        lineage_record_id = f"lineage_{uuid.uuid4()}"
    
    return LineageRecord(
        lineage_record_id=lineage_record_id,
        tool_id=tool_id,
        tool_version=tool_version,
        tenant_id=tenant_id,
        record_hash=record_hash,
        artifact_type=artifact_type,
        artifact_id=artifact_id,
        artifact_version=artifact_version,
        classification=classification
    )


def create_test_artifact_response(
    artifact_id: str = "artifact://test-tenant/document/test-file",
    version: str = "1.0.0",
    artifact_type: SUPPORTED_ARTIFACT_TYPES = SUPPORTED_ARTIFACT_TYPES.DOCUMENT,
    metadata: Optional[Dict[str, Any]] = None,
    classification: ClassificationLevel = ClassificationLevel.INTERNAL,
    residency: str = "US-EAST",
    tenant_id: str = "test-tenant",
    storage_uri: str = "test-tenant/document/test-file.md",
    lineage_record_id: str = "lineage_test_001",
    size_bytes: int = 1024,
    status: ArtifactStatus = ArtifactStatus.ACTIVE,
    tags: Optional[list] = None
) -> ArtifactResponse:
    """
    Factory for creating test ArtifactResponse.
    
    Args:
        artifact_id: Unique artifact identifier
        version: Semantic version
        artifact_type: Type of artifact
        metadata: Metadata dictionary
        classification: Classification level
        residency: Data residency region
        tenant_id: Tenant identifier
        storage_uri: Storage location URI
        lineage_record_id: Lineage record ID
        size_bytes: Size in bytes
        status: Artifact status
        tags: List of tags
    
    Returns:
        ArtifactResponse instance
    """
    if metadata is None:
        metadata = {
            "title": "Test Artifact",
            "description": "Test artifact",
            "format": "markdown",
            "created_by_tool": "test.tool.create",
            "tool_version": "1.0.0"
        }
    
    if tags is None:
        tags = ["test"]
    
    return ArtifactResponse(
        artifact_id=artifact_id,
        version=version,
        artifact_type=artifact_type,
        metadata=metadata,
        classification=classification,
        residency=residency,
        tenant_id=tenant_id,
        storage_uri=storage_uri,
        lineage_record_id=lineage_record_id,
        created_at=datetime.utcnow(),
        size_bytes=size_bytes,
        status=status,
        tags=tags
    )
