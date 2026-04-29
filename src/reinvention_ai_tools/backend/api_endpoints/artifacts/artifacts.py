"""
Artifact API endpoints
"""

from reinvention_ai_tools.backend.services.exceptions import InvalidArtifactType
from reinvention_ai_tools.backend.services.exceptions import ResidencyViolation
from typing import Optional, List
from fastapi import APIRouter, HTTPException, status, Query, Response

from reinvention_ai_tools.backend.schemas.artifact_schemas import (
    CreateArtifactRequest,
    ArtifactResponse,
    CreateVersionRequest,
    ArtifactVersionListResponse,
    SearchRequest,
    SearchResponse,
    SoftDeleteArtifactRequest,
)
from reinvention_ai_tools.backend.schemas.export_schemas import (
    ExportRequest,
    ExportResponse,
)

from reinvention_ai_tools.backend.services.artifact_service import ArtifactService

router = APIRouter()


def _canonicalize_artifact_id(artifact_id: str) -> str:
    """Restore artifact URI scheme when path handling collapses 'artifact://' to 'artifact:/'."""
    candidate = (artifact_id or "").strip()
    if candidate.startswith("artifact:/") and not candidate.startswith("artifact://"):
        return candidate.replace("artifact:/", "artifact://", 1)
    return candidate


@router.post(
    "",
    response_model=ArtifactResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        201: {
            "description": "Artifact created successfully"
        },
        200: {
            "description": "Artifact already exists (idempotency)"
        }
    },
    summary="Create Artifact",
    description="""
        Create a new artifact with versioning and lineage tracking.
    """,
)
async def create_artifact(
    request: CreateArtifactRequest,
    response: Response,
    tenant_id: str = Query(..., description="Tenant ID"),
    region: str = "us-east-1",
):
    """
    Create a new artifact with versioning and lineage tracking.
    Supports idempotent creation via idempotency_key.
    """
    artifact_service = ArtifactService()
    try:
        artifact = await artifact_service.create_artifact(request, tenant_id, region, response)
        return artifact
    except ResidencyViolation as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "RESIDENCY_VIOLATION",
                "message": str(e.detail.get("error", {}).get("message", "Unknown error"))
            }
        )
    except InvalidArtifactType as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "INVALID_ARTIFACT_TYPE",
                "message": str(e.detail.get("error", {}).get("message", "Unknown error"))
            }
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"Unexpected error in create_artifact: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "ARTIFACT_CREATION_FAILED",
                "message": "Failed to create artifact due to internal error"
            }
        )


@router.get("", response_model=ArtifactResponse)
async def get_artifact(
    artifact_id: str = Query(...),
    version: Optional[str] = Query(None),
    tenant_id: str = Query(..., description="Tenant ID"),
):
    """
    Get artifact by ID and optional version.
    If version not specified, returns latest version.
    """    
    artifact_service = ArtifactService()
    try:
        artifact = await artifact_service.get_artifact(artifact_id, tenant_id, version=version)
        if not artifact:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Artifact {artifact_id} not found"
            )
        return artifact
    except HTTPException:
        raise
    except Exception as e:
        print("Exception", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@router.post(":search", response_model=SearchResponse)
async def search_artifacts(
    request: SearchRequest,
    tenant_id: str = Query(..., description="Tenant ID"),
):
    """
    Search artifacts with full-text query, typed filters and pagination.
    """
    artifact_service = ArtifactService()
    try:
        return await artifact_service.search_artifacts(request=request, tenant_id=tenant_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "ARTIFACT_SEARCH_FAILED",
                "message": f"Artifact search failed: {str(e)}",
            },
        )


@router.post("/{artifact_id:path}/versions", response_model=ArtifactResponse, status_code=status.HTTP_201_CREATED)
async def create_artifact_version(
    artifact_id: str,
    request: CreateVersionRequest,
    tenant_id: str = Query(..., description="Tenant ID"),
    region: str = "us-east-1",
):
    """Create a new immutable version for an existing artifact."""
    artifact_service = ArtifactService()
    canonical_artifact_id = _canonicalize_artifact_id(artifact_id)
    try:
        return await artifact_service.create_artifact_version(
            artifact_id=canonical_artifact_id,
            request=request,
            tenant_id=tenant_id,
            region=region,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get("/{artifact_id:path}/versions", response_model=ArtifactVersionListResponse)
async def list_artifact_versions(
    artifact_id: str,
    tenant_id: str = Query(..., description="Tenant ID"),
):
    """List all versions for an artifact."""
    artifact_service = ArtifactService()
    canonical_artifact_id = _canonicalize_artifact_id(artifact_id)
    try:
        return await artifact_service.list_artifact_versions(
            artifact_id=canonical_artifact_id,
            tenant_id=tenant_id,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

@router.post(
    "/{artifact_id:path}:export",
    response_model=ExportResponse,
    summary="Export artifact",
    responses={
        403: {"description": "Export denied (policy violation)"},
    },
)
async def export_artifact(
    artifact_id: str,
    request: ExportRequest,
    tenant_id: str = "acme",
) -> ExportResponse:
    """Export artifact in the requested format with policy gates and signed URL."""
    artifact_service = ArtifactService()
    canonical_artifact_id = _canonicalize_artifact_id(artifact_id)
    try:
        return await artifact_service.export_artifact(
            artifact_id=canonical_artifact_id,
            tenant_id=tenant_id,
            request=request,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "EXPORT_FAILED", "message": str(e)},
        )


@router.delete("/{artifact_id:path}", response_model=ArtifactResponse)
async def soft_delete_artifact(
    artifact_id: str,
    request: SoftDeleteArtifactRequest,
    tenant_id: str = Query(..., description="Tenant ID"),
):
    """
    Soft delete an artifact by marking it as deleted.
    The artifact is not physically removed but marked with deleted status,
    deletion timestamp, and reason.
    """
    artifact_service = ArtifactService()
    canonical_artifact_id = _canonicalize_artifact_id(artifact_id)
    try:
        return await artifact_service.soft_delete_artifact(
            artifact_id=canonical_artifact_id,
            tenant_id=tenant_id,
            request=request,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


