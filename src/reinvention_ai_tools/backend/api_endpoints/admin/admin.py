from fastapi import APIRouter, Depends, Query, Path, HTTPException, status, Response, Request
from typing import List, Optional
from datetime import datetime, timezone
import logging

from reinvention_ai_tools.backend.services.admin_service import AdminService
from reinvention_ai_tools.backend.db_operations.database import get_db
from sqlalchemy.ext.asyncio import AsyncSession
from reinvention_ai_tools.backend.schemas.admin_schemas import (
    ToolRegistrationRequest,
    ToolRegistrationResponse,
    ToolListResponse,
    ToolStatus,
    # TenantSettingsResponse,
    # UpdateTenantSettingsRequest,
    # UsageStatisticsResponse,
    # UsageHistoryResponse,
    # DiagnosticBundleRequest,
    # DiagnosticBundleResponse,
    # DeprecateToolRequest,
    # DeprecateToolResponse,
    # RetireToolRequest,
    # RetireToolResponse,
    # UpdateKillSwitchRequest,
    # ToolInvokeRequest,
    # ToolInvokeResponse
)

router = APIRouter()

logger = logging.getLogger(__name__)

# Dependency to get AdminService
def get_admin_service(db_session: AsyncSession = Depends(get_db)):
    return AdminService(db_session)

@router.post(
    "/tools", 
    response_model=ToolRegistrationResponse, 
    status_code=status.HTTP_201_CREATED,
    summary="Register new tool or version"
)
async def register_tool(
    request: ToolRegistrationRequest,
    http_request: Request,
    service: AdminService = Depends(get_admin_service),
):
    """
    Register a new MCP tool or a new version of an existing tool.
    Tool ID must follow naming convention (reinvention_ai_tools.<domain>.<action>).
    """
    _auth = http_request.headers.get("authorization", "").split()
    _jwt = _auth[1] if len(_auth) == 2 and _auth[0].lower() == "bearer" else None
    try:
        result = await service.register_tool(request, jwt_token=_jwt)
        logger.info("Tool registered: tool_id=%s version=%s", request.tool_id, request.version)
        return result
    except ValueError as e:
        logger.warning("Tool registration rejected: tool_id=%s version=%s error=%s", request.tool_id, request.version, str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception("Tool registration failed: tool_id=%s version=%s error=%s", request.tool_id, request.version, str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="An internal error occurred")

@router.get(
    "/tools", 
    response_model=ToolListResponse,
    summary="List registered tools"
)
async def list_tools(
    tool_id: Optional[str] = Query(None, description="Filter by tool ID"),
    status: Optional[ToolStatus] = Query(None, description="Filter by tool status"),
    service: AdminService = Depends(get_admin_service),
):
    """List all registered MCP tools (all versions or specific tool)."""
    try:
        result = await service.list_tools(tool_id=tool_id, status=status)
        count = len(result.tools) if hasattr(result, "tools") else "?"
        logger.info(
            "Tools listed: filter_tool_id=%s filter_status=%s count=%s",
            tool_id, status, count,
        )
        return result
    except Exception as e:
        logger.exception("Failed to list tools: filter_tool_id=%s error=%s", tool_id, str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="An internal error occurred")

@router.get(
    "/tools/{tool_id}/versions/{version}", 
    response_model=ToolRegistrationResponse,
    summary="Get tool registration details"
)
async def get_tool_registration(
    tool_id: str = Path(..., description="Tool ID (MCP namespace)", example="tools.rfp.parseProposal"),
    version: str = Path(..., description="Tool version (SemVer)", pattern=r'^\d+\.\d+\.\d+$', example="1.0.0"),
    service: AdminService = Depends(get_admin_service),
):
    """Retrieve full tool registration (schema, metadata)."""
    try:
        result = await service.get_tool_registration(tool_id, version)
    except Exception as e:
        logger.exception("Failed to get tool registration: tool_id=%s version=%s error=%s", tool_id, version, str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="An internal error occurred")
    if not result:
        logger.warning("Tool not found: tool_id=%s version=%s", tool_id, version)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Tool {tool_id} version {version} not found"
        )
    logger.info("Tool registration retrieved: tool_id=%s version=%s", tool_id, version)
    return result

#<<<<<<< feat/RIAI-2538-kafka-deployment
#@router.post(
#    "/tools/{tool_id}/versions/{version}:deprecate", 
#    response_model=DeprecateToolResponse,
#    summary="Deprecate tool version"
#)
#async def deprecate_tool(
#    request: DeprecateToolRequest,
#    http_request: Request,
#    tool_id: str = Path(...),
#    version: str = Path(...),
#    service: AdminService = Depends(get_admin_service),
#):
#    """Mark tool version as deprecated (not recommended for use)."""
#    _auth = http_request.headers.get("authorization", "").split()
#    _jwt = _auth[1] if len(_auth) == 2 and _auth[0].lower() == "bearer" else None
#    try:
#        return await service.deprecate_tool(tool_id, version, request, jwt_token=_jwt)
#    except ValueError as e:
#        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

#@router.post(
#    "/tools/{tool_id}/versions/{version}:retire", 
#    response_model=RetireToolResponse,
#    summary="Retire tool version"
#)
#async def retire_tool(
#    request: RetireToolRequest,
#    http_request: Request,
#    tool_id: str = Path(...),
#    version: str = Path(...),
#    service: AdminService = Depends(get_admin_service),
#):
#    """Retire tool version (no longer functional)."""
#    _auth = http_request.headers.get("authorization", "").split()
#    _jwt = _auth[1] if len(_auth) == 2 and _auth[0].lower() == "bearer" else None
#    try:
#        return await service.retire_tool(tool_id, version, request, jwt_token=_jwt)
#    except ValueError as e:
#        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
#=======
# @router.post(
#     "/tools/{tool_id}/versions/{version}:deprecate", 
#     response_model=DeprecateToolResponse,
#     summary="Deprecate tool version"
# )
# async def deprecate_tool(
#     request: DeprecateToolRequest,
#     tool_id: str = Path(...),
#     version: str = Path(...),
#     service: AdminService = Depends(get_admin_service),
# ):
#     """Mark tool version as deprecated (not recommended for use)."""
#     try:
#         return await service.deprecate_tool(tool_id, version, request)
#     except ValueError as e:
#         raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

# @router.post(
#     "/tools/{tool_id}/versions/{version}:retire", 
#     response_model=RetireToolResponse,
#     summary="Retire tool version"
# )
# async def retire_tool(
#     request: RetireToolRequest,
#     tool_id: str = Path(...),
#     version: str = Path(...),
#     service: AdminService = Depends(get_admin_service),
# ):
#     """Retire tool version (no longer functional)."""
#     try:
#         return await service.retire_tool(tool_id, version, request)
#     except ValueError as e:
#         raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
#>>>>>>> dev

# @router.get(
#     "/tenants/{tenant_id}/toolsSettings", 
#     response_model=TenantSettingsResponse,
#     summary="Get tenant tool settings"
# )
# async def get_tenant_settings(
#     tenant_id: str = Path(..., description="Tenant ID", example="acme"),
#     service: AdminService = Depends(get_admin_service),
# ):
#     """Retrieve tenant-specific tool configuration."""
#     return await service.get_tenant_settings(tenant_id)

# @router.put(
#     "/tenants/{tenant_id}/toolsSettings", 
#     response_model=TenantSettingsResponse,
#     summary="Update tenant tool settings"
# )
# async def update_tenant_settings(
#     request: UpdateTenantSettingsRequest,
#     tenant_id: str = Path(...),
#     service: AdminService = Depends(get_admin_service),
# ):
#     """Update tenant-specific tool configuration."""
#     return await service.update_tenant_settings(tenant_id, request)

#<<<<<<< feat/RIAI-2538-kafka-deployment
#@router.post(
#    "/tenants/{tenant_id}/toolsSettings/killSwitch",
#    summary="Enable/disable tenant kill switch"
#)
#async def update_kill_switch(
#    request: UpdateKillSwitchRequest,
#    http_request: Request,
#    tenant_id: str = Path(...),
#    service: AdminService = Depends(get_admin_service),
#):
#=======
# @router.post(
#     "/tenants/{tenant_id}/toolsSettings/killSwitch",
#     summary="Enable/disable tenant kill switch"
# )
# async def update_kill_switch(
#     request: UpdateKillSwitchRequest,
#     tenant_id: str = Path(...),
#     service: AdminService = Depends(get_admin_service),
# ):
#>>>>>>> dev
    """Emergency control to disable all tool execution for a tenant."""
    _auth = http_request.headers.get("authorization", "").split()
    _jwt = _auth[1] if len(_auth) == 2 and _auth[0].lower() == "bearer" else None
    return await service.update_kill_switch(tenant_id, request, jwt_token=_jwt)

# @router.get(
#     "/tenants/{tenant_id}/toolsUsage", 
#     response_model=UsageStatisticsResponse,
#     summary="Get tenant tool usage statistics"
# )
# async def get_tenant_usage(
#     tenant_id: str = Path(...),
#     start_date: Optional[datetime] = Query(None, description="Start date for usage window"),
#     end_date: Optional[datetime] = Query(None, description="End date for usage window"),
#     granularity: str = Query("daily", description="Time granularity for aggregation"),
#     service: AdminService = Depends(get_admin_service),
# ):
#     """Retrieve tool usage metrics for a tenant."""
#     try:
#         return await service.get_tenant_usage(tenant_id, start_date, end_date, granularity)
#     except ValueError as e:
#         raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

# @router.get(
#     "/tenants/{tenant_id}/toolsUsage/history", 
#     response_model=UsageHistoryResponse,
#     summary="Get historical usage data"
# )
# async def get_tenant_usage_history(
#     tenant_id: str = Path(...),
#     metric: str = Query(..., description="Metric to retrieve"),
#     start_date: datetime = Query(..., description="Start date"),
#     end_date: datetime = Query(..., description="End date"),
#     granularity: str = Query("daily", description="Time granularity"),
#     service: AdminService = Depends(get_admin_service),
# ):
#     """Retrieve time-series usage data for trends and billing."""
#     try:
#         return await service.get_tenant_usage_history(tenant_id, metric, start_date, end_date, granularity)
#     except ValueError as e:
#         raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

# @router.post(
#     "/support/diagnostics", 
#     response_model=DiagnosticBundleResponse, 
#     status_code=status.HTTP_202_ACCEPTED,
#     summary="Generate diagnostic bundle"
# )
# async def generate_diagnostic_bundle(
#     request: DiagnosticBundleRequest,
#     service: AdminService = Depends(get_admin_service),
# ):
#     """Generate diagnostic bundle for support/debugging."""
#     try:
#         return await service.generate_diagnostic_bundle(request)
#     except ValueError as e:
#         raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

# @router.get(
#     "/support/diagnostics/{bundle_id}/download",
#     summary="Download diagnostic bundle"
# )
# async def download_diagnostic_bundle(
#     bundle_id: str = Path(..., description="Bundle ID"),
#     service: AdminService = Depends(get_admin_service),
# ):
#     """Download generated diagnostic bundle (ZIP file)."""
#     try:
#         content = await service.download_diagnostic_bundle(bundle_id)
#         return Response(
#             content=content, 
#             media_type="application/zip",
#             headers={"Content-Disposition": f"attachment; filename=diagnostic_{bundle_id}.zip"}
#         )
#     except ValueError as e:
#         raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

#<<<<<<< feat/RIAI-2538-kafka-deployment
#@router.post(
#    "/tools/invoke",
#    response_model=ToolInvokeResponse,
#    summary="Invoke a tool and create an artifact"
#)
#async def invoke_tool(
#    request: ToolInvokeRequest,
#    http_request: Request,
#    service: AdminService = Depends(get_admin_service)
#):
#    """
#    Directly invoke a tool, verify schema, and create an artifact from results.
#    """
#    _auth = http_request.headers.get("authorization", "").split()
#    _jwt = _auth[1] if len(_auth) == 2 and _auth[0].lower() == "bearer" else None
#    try:
#        return await service.invoke_tool(request, jwt_token=_jwt)
#    except ValueError as e:
#        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
#    except Exception as e:
#        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

#@router.post(
#    "/tools/invoke-api",
#    response_model=ToolInvokeResponse,
#    summary="Invoke a tool and create an artifact via API call"
#)
#async def invoke_tool_api(
#    request: ToolInvokeRequest,
#    http_request: Request,
#    service: AdminService = Depends(get_admin_service)
#):
#    """
#    Directly invoke a tool, verify schema, and create an artifact by making an actual HTTP request to the Artifacts API.
#    """
#    _auth = http_request.headers.get("authorization", "").split()
#    _jwt = _auth[1] if len(_auth) == 2 and _auth[0].lower() == "bearer" else None
#    try:
#        return await service.invoke_tool_api(request, jwt_token=_jwt)
#    except ValueError as e:
#        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
#    except Exception as e:
#        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))
#=======
# @router.post(
#     "/tools/invoke",
#     response_model=ToolInvokeResponse,
#     summary="Invoke a tool and create an artifact"
# )
# async def invoke_tool(
#     request: ToolInvokeRequest,
#     service: AdminService = Depends(get_admin_service)
# ):
#     """
#     Directly invoke a tool, verify schema, and create an artifact from results.
#     """
#     try:
#         return await service.invoke_tool(request)
#     except ValueError as e:
#         raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
#     except Exception as e:
#         raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

# @router.post(
#     "/tools/invoke-api",
#     response_model=ToolInvokeResponse,
#     summary="Invoke a tool and create an artifact via API call"
# )
# async def invoke_tool_api(
#     request: ToolInvokeRequest,
#     service: AdminService = Depends(get_admin_service)
# ):
#     """
#     Directly invoke a tool, verify schema, and create an artifact by making an actual HTTP request to the Artifacts API.
#     """
#     try:
#         return await service.invoke_tool_api(request)
#     except ValueError as e:
#         raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
#     except Exception as e:
#         raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))
#>>>>>>> dev

