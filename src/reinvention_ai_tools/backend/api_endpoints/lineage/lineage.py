"""
Lineage API endpoints
"""

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status, Query
from fastapi.security import HTTPBearer

from reinvention_ai_tools.backend.data_models.lineage import (
    LineageCreateRequest,
    LineageResponse,
    LineageAncestryResponse,
    LineageDerivationsResponse,
    LineageImpactResponse,
    LineageIntegrityRequest,
    LineageIntegrityResponse,
)
from reinvention_ai_tools.backend.services.lineage_service import LineageService
from reinvention_ai_tools.backend.services.auth_service import get_current_tenant

router = APIRouter()
security = HTTPBearer()


def _canonicalize_artifact_id(artifact_id: str) -> str:
    """Restore artifact URI scheme when path handling collapses 'artifact://' to 'artifact:/'."""
    candidate = (artifact_id or "").strip()
    if candidate.startswith("artifact:/") and not candidate.startswith("artifact://"):
        return candidate.replace("artifact:/", "artifact://", 1)
    return candidate


@router.post("", response_model=LineageResponse, status_code=status.HTTP_201_CREATED)
async def create_lineage_record(
    request: LineageCreateRequest,
    tenant_id: str = Depends(get_current_tenant),
):
    """
    Create a tamper-evident lineage record for an artifact.
    This is typically called automatically when an artifact is created.
    """
    lineage_service = LineageService()
    try:
        lineage_record = await lineage_service.create_lineage_record(request, tenant_id)
        return lineage_record
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@router.get("/{lineage_record_id}", response_model=LineageResponse)
async def get_lineage_record(
    lineage_record_id: str,
    tenant_id: str = Depends(get_current_tenant),
):
    """
    Get lineage record by ID.
    """
    lineage_service = LineageService()
    try:
        lineage_record = await lineage_service.get_lineage_record(
            lineage_record_id, tenant_id
        )
        if not lineage_record:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Lineage record {lineage_record_id} not found"
            )
        return lineage_record
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@router.get("/ancestry/{artifact_id}", response_model=LineageAncestryResponse)
async def get_ancestry(
    artifact_id: str,
    depth: Optional[int] = Query(None, description="Maximum depth to traverse"),
    tenant_id: str = Depends(get_current_tenant),
):
    """
    Get ancestry graph (trace inputs backward).
    Shows what created this artifact and its inputs.
    """
    lineage_service = LineageService()
    canonical_artifact_id = _canonicalize_artifact_id(artifact_id)
    try:
        ancestry = await lineage_service.get_ancestry(canonical_artifact_id, depth, tenant_id)
        return ancestry
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@router.get("/derivations/{artifact_id}", response_model=LineageDerivationsResponse)
async def get_derivations(
    artifact_id: str,
    depth: Optional[int] = Query(None, description="Maximum depth to traverse"),
    tenant_id: str = Depends(get_current_tenant),
):
    """
    Get derivations graph (trace outputs forward).
    Shows what was derived from this artifact.
    """
    lineage_service = LineageService()
    canonical_artifact_id = _canonicalize_artifact_id(artifact_id)
    try:
        derivations = await lineage_service.get_derivations(canonical_artifact_id, depth, tenant_id)
        return derivations
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@router.get("/impact/{artifact_id}", response_model=LineageImpactResponse)
async def get_impact_analysis(
    artifact_id: str,
    tenant_id: str = Depends(get_current_tenant),
):
    """
    Impact analysis: assess impact of artifact changes/deletions.
    """
    lineage_service = LineageService()
    canonical_artifact_id = _canonicalize_artifact_id(artifact_id)
    try:
        impact = await lineage_service.get_impact_analysis(canonical_artifact_id, tenant_id)
        return impact
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@router.post("/integrity/verify", response_model=LineageIntegrityResponse)
async def verify_lineage_integrity(
    request: LineageIntegrityRequest,
    tenant_id: str = Depends(get_current_tenant),
):
    """
    Verify lineage record integrity (tamper-evidence check).
    """
    from reinvention_ai_tools.backend.lineage.integrity.integrity_checker import IntegrityChecker
    integrity_checker = IntegrityChecker()
    try:
        result = await integrity_checker.verify_lineage_integrity(
            request, tenant_id
        )
        return result
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )

