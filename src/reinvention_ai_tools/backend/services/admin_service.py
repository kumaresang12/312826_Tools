import asyncio
import json
import logging
import time
from typing import List, Optional, Dict, Any, Union, Callable
from datetime import datetime, timezone
import httpx
from sqlalchemy.ext.asyncio import AsyncSession
from jsonschema import validate, ValidationError
from reinvention_ai_tools.config import settings

from event_library import send_event, EventContext

from reinvention_ai_tools.backend.schemas.admin_schemas import (
    ToolRegistrationRequest,
    ToolRegistrationResponse,
    ToolListResponse,
    ToolSummary,
    ToolStatus,
    TenantSettingsResponse,
    UpdateTenantSettingsRequest,
    UsageStatisticsResponse,
    UsageHistoryResponse,
    DiagnosticBundleRequest,
    DiagnosticBundleResponse,
    DeprecateToolRequest,
    RetireToolRequest,
    UpdateKillSwitchRequest,
    ToolBudgets,
    ExportSettings,
    ToolInvokeRequest,
    ToolInvokeResponse
)
from reinvention_ai_tools.backend.db_operations.tool_registry_db import ToolRegistryDB

from reinvention_ai_tools.backend.services.artifact_service import ArtifactService
from reinvention_ai_tools.backend.schemas.artifact_schemas import (
    CreateArtifactRequest, 
    CreateVersionRequest,
    ArtifactMetadata, 
    SUPPORTED_ARTIFACT_TYPES, 
    ClassificationLevel
)

logger = logging.getLogger(__name__)

class AdminService:
    """
    Administrative service for Tools product management.
    Handles tool registration, tenant settings, usage monitoring, and kill switches.
    """

    def __init__(self, db_session: AsyncSession):
        self.db = ToolRegistryDB(db_session)
        self.db_session = db_session

    async def execute_templated_action(
        self,
        action_name: str,
        payload: Dict[str, Any],
        target: Union[Callable, str],
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 30.0
    ) -> Any:
        """
        Generic execution template that can call either an HTTP endpoint or a local function.
        """
        logger.info(f"Executing admin action '{action_name}' via target type: {type(target)}")
        
        try:
            if isinstance(target, str):
                async with httpx.AsyncClient(timeout=timeout) as client:
                    response = await client.post(target, json=payload, headers=headers)
                    response.raise_for_status()
                    return response.json()
            
            elif callable(target):
                if asyncio.iscoroutinefunction(target):
                    return await asyncio.wait_for(target(payload), timeout=timeout)
                else:
                    return await asyncio.get_event_loop().run_in_executor(
                        None, lambda: target(payload)
                    )
            else:
                raise ValueError(f"Unsupported target type: {type(target)}")
        except Exception as e:
            logger.error(f"Error executing action '{action_name}': {str(e)}")
            raise

    async def register_tool(self, request: ToolRegistrationRequest, *, jwt_token: Optional[str] = None) -> ToolRegistrationResponse:
        """Register a new MCP tool or a new version of an existing tool."""
        existing = await self.db.get_tool(request.tool_id, request.version)
        if existing:
            raise ValueError(f"Tool {request.tool_id} version {request.version} is already registered")

        tool_data = {
            "tool_id": request.tool_id,
            "version": request.version,
            "metadata_json": request.metadata.dict() if request.metadata else None,
            "input_schema": request.input_schema,
            "output_schema": request.output_schema,
            "error_schema": request.error_schema,
            "implementation_json": request.implementation_json,
            "registration_type": request.registration_type,
            "policy_annotations": request.policy_annotations.dict() if request.policy_annotations else None,
            "status": ToolStatus.ACTIVE,
            "registered_by": "system_admin",
            "registered_at": datetime.now(timezone.utc),
            "schema_uri": f"https://tools.reinvention.ai/schemas/{request.tool_id}-v{request.version}.json"
        }
        
        tool = await self.db.register_tool(tool_data)
        await self.db_session.commit()

        try:
            await send_event(
                event_type="tools.tool.registered",
                context=EventContext(
                    tool_id=request.tool_id,
                    status="active",
                    actor_type="system",
                    jwt_token=jwt_token,
                ),
                payload={
                    "tool_id": request.tool_id,
                    "version": request.version,
                    "registration_type": request.registration_type,
                    "registered_by": tool_data["registered_by"],
                    "schema_uri": tool_data["schema_uri"],
                    "metadata": tool_data["metadata_json"],
                    "policy_annotations": tool_data["policy_annotations"],
                },
            )
        except Exception:
            pass

        return ToolRegistrationResponse(
            **request.dict(),
            registered_at=tool.registered_at,
            registered_by=tool.registered_by,
            status=tool.status,
            schema_uri=tool.schema_uri
        )

    async def list_tools(self, tool_id: Optional[str] = None, status: Optional[ToolStatus] = None) -> ToolListResponse:
        """List all registered MCP tools with optional filtering."""
        tools = await self.db.list_tools(tool_id, status)
        logger.info("List tools response count before summarization: %d", len(tools))
        
        def semver_key(v):
            try:
                return [int(x) for x in v.split('.')]
            except ValueError:
                return [0, 0, 0]
                
        summaries = {}
        for t in tools:
            if t.tool_id not in summaries:
                summaries[t.tool_id] = {
                    "tool_id": t.tool_id,
                    "latest_version": t.version,
                    "all_versions": [t.version],
                    "status": t.status,
                    "registered_at": t.registered_at
                }
            else:
                summaries[t.tool_id]["all_versions"].append(t.version)

                if semver_key(t.version) > semver_key(summaries[t.tool_id]["latest_version"]):
                    summaries[t.tool_id]["latest_version"] = t.version
                    summaries[t.tool_id]["status"] = t.status

        for summary in summaries.values():
            summary["all_versions"].sort(key=semver_key, reverse=True)
        
        return ToolListResponse(
            tools=[ToolSummary(**s) for s in summaries.values()],
            total_count=len(summaries)
        )

    async def get_tool_registration(self, tool_id: str, version: str) -> Optional[ToolRegistrationResponse]:
        """Retrieve full tool registration details."""
        tool = await self.db.get_tool(tool_id, version)
        if not tool:
            return None
            
        return ToolRegistrationResponse(
            tool_id=tool.tool_id,
            version=tool.version,
            metadata=tool.metadata_json,
            input_schema=tool.input_schema,
            output_schema=tool.output_schema,
            error_schema=tool.error_schema,
            policy_annotations=tool.policy_annotations,
            registered_at=tool.registered_at,
            registered_by=tool.registered_by,
            status=tool.status,
            schema_uri=tool.schema_uri
        )

    async def deprecate_tool(self, tool_id: str, version: str, request: DeprecateToolRequest, *, jwt_token: Optional[str] = None) -> Dict[str, Any]:
        """Mark a tool version as deprecated."""
        success = await self.db.update_tool_status(tool_id, version, ToolStatus.DEPRECATED)
        if not success:
            raise ValueError(f"Tool {tool_id} v{version} not found")

        await self.db_session.commit()

        try:
            await send_event(
                event_type="tools.tool.deprecated",
                context=EventContext(tool_id=tool_id, status="deprecated", actor_type="system", jwt_token=jwt_token),
                payload={
                    "tool_id": tool_id,
                    "version": version,
                    "deprecation_reason": request.deprecation_reason,
                    "replacement_version": request.replacement_version,
                    "support_ends_at": str(request.support_ends_at) if request.support_ends_at else None,
                    "deprecated_at": str(datetime.now(timezone.utc)),
                },
            )
        except Exception:
            pass

        return {
            "tool_id": tool_id,
            "version": version,
            "status": "deprecated",
            "deprecated_at": datetime.now(timezone.utc),
            "support_ends_at": request.support_ends_at
        }

    async def retire_tool(self, tool_id: str, version: str, request: RetireToolRequest, *, jwt_token: Optional[str] = None) -> Dict[str, Any]:
        """Retire a tool version."""
        success = await self.db.update_tool_status(tool_id, version, ToolStatus.RETIRED)
        if not success:
            raise ValueError(f"Tool {tool_id} v{version} not found")

        await self.db_session.commit()

        try:
            await send_event(
                event_type="tools.tool.retired",
                context=EventContext(tool_id=tool_id, status="retired", actor_type="system", jwt_token=jwt_token),
                payload={
                    "tool_id": tool_id,
                    "version": version,
                    "retirement_reason": request.retirement_reason,
                    "replacement_version": request.replacement_version,
                    "retired_at": str(datetime.now(timezone.utc)),
                },
            )
        except Exception:
            pass

        return {
            "tool_id": tool_id,
            "version": version,
            "status": "retired",
            "retired_at": datetime.now(timezone.utc)
        }

    async def get_tenant_settings(self, tenant_id: str) -> TenantSettingsResponse:
        """Retrieve tenant-specific tool configuration."""
        settings = await self.db.get_tenant_settings(tenant_id)
        if not settings:
            return TenantSettingsResponse(tenant_id=tenant_id, updated_at=datetime.now(timezone.utc))
            
        return TenantSettingsResponse(
            tenant_id=settings.tenant_id,
            tool_allowlist=settings.tool_allowlist,
            tool_budgets = ToolBudgets(
                max_tokens_per_day=settings.max_tokens_per_day,
                max_artifacts_per_day=settings.max_artifacts_per_day,
                max_exports_per_day=settings.max_exports_per_day,
            ),
            export_settings=ExportSettings(**settings.export_settings) if settings.export_settings else None,
            kill_switch_enabled=settings.kill_switch_enabled,
            updated_at=settings.updated_at
        )

    async def update_tenant_settings(self, tenant_id: str, request: UpdateTenantSettingsRequest) -> TenantSettingsResponse:
        """Update tenant-specific tool configuration."""
        settings_data = {}
        if request.tool_allowlist is not None:
            settings_data["tool_allowlist"] = request.tool_allowlist
        if request.tool_budgets is not None:
            settings_data["max_tokens_per_day"] = request.tool_budgets.max_tokens_per_day
            settings_data["max_artifacts_per_day"] = request.tool_budgets.max_artifacts_per_day
            settings_data["max_exports_per_day"] = request.tool_budgets.max_exports_per_day
        if request.export_settings is not None:
            settings_data["export_settings"] = request.export_settings.dict()

        settings = await self.db.upsert_tenant_settings(tenant_id, settings_data)
        await self.db_session.commit()
        
        return await self.get_tenant_settings(tenant_id)

    async def update_kill_switch(self, tenant_id: str, request: UpdateKillSwitchRequest, *, jwt_token: Optional[str] = None) -> Dict[str, Any]:
        """Emergency control to enable/disable all tool execution for a tenant."""
        await self.db.update_kill_switch(
            tenant_id, request.enabled, request.reason, request.expires_at
        )
        await self.db_session.commit()

        try:
            await send_event(
                event_type="tools.tenant.kill_switch_updated",
                context=EventContext(tenant_id=tenant_id, actor_type="system", jwt_token=jwt_token),
                payload={
                    "tenant_id": tenant_id,
                    "kill_switch_enabled": request.enabled,
                    "reason": request.reason,
                    "expires_at": str(request.expires_at) if request.expires_at else None,
                    "enabled_at": str(datetime.now(timezone.utc)) if request.enabled else None,
                },
            )
        except Exception:
            pass

        return {
            "tenant_id": tenant_id,
            "kill_switch_enabled": request.enabled,
            "enabled_at": datetime.now(timezone.utc) if request.enabled else None,
            "expires_at": request.expires_at
        }

    async def get_tenant_usage(
        self,
        tenant_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        granularity: str = "daily"
    ) -> UsageStatisticsResponse:
        """Retrieve tool usage metrics for a tenant."""
        settings = await self.db.get_tenant_settings(tenant_id)
        if not settings:
            raise ValueError(f"Tenant '{tenant_id}' not found")

        logger.info(f"Fetching usage for tenant {tenant_id}")
        
        from reinvention_ai_tools.backend.schemas.admin_schemas import (
            UsageTimePeriod, ToolInvocations, ArtifactsCreated, 
            ExportsGenerated, TokensConsumed
        )

        return UsageStatisticsResponse(
            tenant_id=tenant_id,
            time_period=UsageTimePeriod(
                start_date=start_date or datetime.now(timezone.utc),
                end_date=end_date or datetime.now(timezone.utc)
            ),
            tool_invocations=ToolInvocations(
                total=150, 
                by_tool={"tools.rfp.parse": 100, "tools.billing.check": 50}
            ),
            artifacts_created=ArtifactsCreated(
                total=45, 
                by_type={"pdf": 20, "json": 25}
            ),
            exports_generated=ExportsGenerated(
                total=12, 
                by_format={"zip": 12}
            ),
            tokens_consumed=TokensConsumed(
                total=500000, 
                by_model={"gpt-4": 300000, "claude-3": 200000}
            ),
            storage_usage_bytes=1024 * 1024 * 50
        )

    async def get_tenant_usage_history(
        self,
        tenant_id: str,
        metric: str,
        start_date: datetime,
        end_date: datetime,
        granularity: str = "daily"
    ) -> UsageHistoryResponse:
        """Retrieve time-series usage data."""
        settings = await self.db.get_tenant_settings(tenant_id)
        if not settings:
            raise ValueError(f"Tenant '{tenant_id}' not found")

        from reinvention_ai_tools.backend.schemas.admin_schemas import UsageHistoryDataPoint

        return UsageHistoryResponse(
            tenant_id=tenant_id,
            metric=metric,
            granularity=granularity,
            data_points=[
                UsageHistoryDataPoint(timestamp=datetime.now(timezone.utc), value=10.5),
                UsageHistoryDataPoint(timestamp=datetime.now(timezone.utc), value=15.2)
            ]
        )

    async def generate_diagnostic_bundle(self, request: DiagnosticBundleRequest) -> DiagnosticBundleResponse:
        """Trigger background diagnostic bundle generation."""
        if request.tenant_id:
            settings = await self.db.get_tenant_settings(request.tenant_id)
            if not settings:
                raise ValueError(f"Tenant '{request.tenant_id}' not found")

        bundle_id = f"diag_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
        logger.info(f"Generating diagnostic bundle {bundle_id} (Logs: {request.include_logs}, Metrics: {request.include_metrics})")
        
        return DiagnosticBundleResponse(
            bundle_id=bundle_id,
            status="pending",
            estimated_completion=datetime.now(timezone.utc)
        )

    async def download_diagnostic_bundle(self, bundle_id: str) -> bytes:
        """Download a generated diagnostic bundle."""
        if not bundle_id.startswith("diag_"):
            raise ValueError(f"Invalid bundle ID: {bundle_id}")
            
        return b"mock_zip_content_for_" + bundle_id.encode()

    def _build_mcp_arguments(self, request: ToolInvokeRequest) -> Dict[str, Any]:
        """Build MCP tools/call arguments with a standard ctx wrapper if needed."""
        if isinstance(request.payload, dict) and "ctx" in request.payload:
            return request.payload
        return {
            "ctx": {
                "tenant_id": request.tenant_id,
                "region": request.region,
                "classification_context": request.classification.upper(),
                "idempotency_key": f"invoke-{request.tool_id}-{request.version}-{int(datetime.now(timezone.utc).timestamp())}",
                "params": request.payload or {},
            }
        }

    async def _invoke_mcp_tool(self, request: ToolInvokeRequest) -> Dict[str, Any]:
        """Invoke MCP tool through MCP protocol endpoint (/mcp) using JSON-RPC tools/call."""
        rpc_payload = {
            "jsonrpc": "2.0",
            "id": int(datetime.now(timezone.utc).timestamp() * 1000),
            "method": "tools/call",
            "params": {
                "name": request.tool_id,
                "arguments": self._build_mcp_arguments(request),
            },
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(f"{settings.MCP_URL}/mcp", json=rpc_payload)
            response.raise_for_status()
            body = response.json()

        if isinstance(body, dict) and body.get("error"):
            raise ValueError(f"MCP tool call failed: {body['error']}")
        result = (body or {}).get("result")
        if not isinstance(result, dict):
            raise ValueError("Invalid MCP response: missing JSON-RPC result object")
        return result

    @staticmethod
    def _extract_tool_result_payload(mcp_result: Dict[str, Any]) -> Dict[str, Any]:
        """Extract actual tool result payload from MCP JSON-RPC response."""
        # FastMCP commonly returns {"content":[{"type":"text","text":"{...json...}"}], "isError": false}
        # and some runtimes may return direct payload shape.
        if "content" in mcp_result and isinstance(mcp_result.get("content"), list):
            for item in mcp_result["content"]:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    try:
                        parsed = json.loads(item["text"])
                        if isinstance(parsed, dict):
                            return parsed
                    except Exception:
                        continue
        return mcp_result

    @staticmethod
    def _extract_bucket_key(tool_output: Dict[str, Any]) -> tuple[str, str]:
        if isinstance(tool_output.get("result"), dict):
            nested = tool_output["result"]
            bucket = nested.get("bucket")
            key = nested.get("key")
            if bucket and key:
                return bucket, key
        bucket = tool_output.get("bucket")
        key = tool_output.get("key")
        if not bucket or not key:
            raise ValueError("Tool output does not contain bucket/key for artifact persistence")
        return str(bucket), str(key)

    @staticmethod
    def _resolve_classification(value: str) -> ClassificationLevel:
        normalized = (value or "Internal").strip().lower()
        mapping = {
            "public": ClassificationLevel.PUBLIC,
            "internal": ClassificationLevel.INTERNAL,
            "confidential": ClassificationLevel.CONFIDENTIAL,
            "restricted": ClassificationLevel.RESTRICTED,
        }
        return mapping.get(normalized, ClassificationLevel.INTERNAL)

    @staticmethod
    def _resolve_artifact_type(value: str) -> SUPPORTED_ARTIFACT_TYPES:
        normalized = (value or "structured_json").strip().lower()
        for item in SUPPORTED_ARTIFACT_TYPES:
            if item.value == normalized:
                return item
        return SUPPORTED_ARTIFACT_TYPES.STRUCTURED_JSON

    async def _persist_artifact(
        self,
        request: ToolInvokeRequest,
        bucket: str,
        key: str,
    ) -> Any:
        artifact_service = ArtifactService()
        content_uri = f"{bucket}/{key}"
        now_ts = int(datetime.now(timezone.utc).timestamp())
        requested_artifact_id = request.artifact_id or request.base_artifact_id

        if requested_artifact_id and request.new_version and request.parent_version:
            return await artifact_service.create_artifact_version(
                artifact_id=requested_artifact_id,
                request=CreateVersionRequest(
                    new_version=request.new_version,
                    parent_version=request.parent_version,
                    content_uri=content_uri,
                    change_summary=request.change_summary,
                ),
                tenant_id=request.tenant_id,
                region=request.region,
            )

        return await artifact_service.create_artifact(
            CreateArtifactRequest(
                idempotency_key=f"invoke-{request.tenant_id}-{request.tool_id}-{request.version}-{now_ts}",
                tenant_id=request.tenant_id,
                artifact_type=self._resolve_artifact_type(request.artifact_type),
                metadata=ArtifactMetadata(
                    title=f"Execution Result: {request.tool_id}",
                    description=f"Automated artifact from tool {request.tool_id} (v{request.version}) invocation",
                    format="json",
                    created_by_tool=request.tool_id,
                    tool_version=request.version,
                    run_id=f"run_{now_ts}",
                ),
                classification=self._resolve_classification(request.classification),
                content_uri=content_uri,
                tags=["tool-invocation", request.tool_id],
                base_artifact_id=requested_artifact_id,
            ),
            request.tenant_id,
            request.region,
        )

    async def invoke_tool(self, request: ToolInvokeRequest, *, jwt_token: Optional[str] = None) -> ToolInvokeResponse:
        """
        Verify tool existence, validate input schema, call dummy tool, 
        and create an artifact from the response.
        """
        tool = await self.db.get_tool(request.tool_id, request.version)
        if not tool:
            raise ValueError(f"Tool {request.tool_id} v{request.version} not found")

        try:
            validate(instance=request.payload, schema=tool.input_schema)
        except ValidationError as e:
            logger.warning("Input validation failed: tool_id=%s error=%s", request.tool_id, e.message)
            raise ValueError(f"Input validation failed: {e.message}")

        _start = time.monotonic()
        try:
            await send_event(
                event_type="tools.tool.invoked",
                context=EventContext(
                    tool_id=request.tool_id,
                    tenant_id=request.tenant_id,
                    region=request.region,
                    actor_type="system",
                    jwt_token=jwt_token,
                ),
                payload={
                    "tool_id": request.tool_id,
                    "version": request.version,
                    "classification": request.classification,
                    "artifact_type": request.artifact_type,
                },
            )
        except Exception:
            pass

        try:
            mcp_result = await self._invoke_mcp_tool(request)
            tool_output = self._extract_tool_result_payload(mcp_result)
            bucket, key = self._extract_bucket_key(tool_output)
            artifact = await self._persist_artifact(request, bucket=bucket, key=key)
        except Exception as _exc:
            try:
                await send_event(
                    event_type="tools.tool.failed",
                    context=EventContext(
                        tool_id=request.tool_id,
                        tenant_id=request.tenant_id,
                        region=request.region,
                        status="failure",
                        latency_ms=int((time.monotonic() - _start) * 1000),
                        actor_type="system",
                        jwt_token=jwt_token,
                    ),
                    payload={"tool_id": request.tool_id, "version": request.version, "error_message": str(_exc)},
                    error_code=type(_exc).__name__,
                )
            except Exception:
                pass
            raise

        try:
            _latency_ms = int((time.monotonic() - _start) * 1000)
            _artifact_id = getattr(artifact, "artifact_id", None)
            await send_event(
                event_type="tools.tool.completed",
                context=EventContext(
                    tool_id=request.tool_id,
                    tenant_id=request.tenant_id,
                    region=request.region,
                    artifact_id=_artifact_id,
                    status="success",
                    latency_ms=_latency_ms,
                    actor_type="system",
                    jwt_token=jwt_token,
                ),
                payload={
                    "tool_id": request.tool_id,
                    "version": request.version,
                    "artifact_id": _artifact_id,
                    "latency_ms": _latency_ms,
                },
            )
        except Exception:
            pass

        return ToolInvokeResponse(
            tool_id=request.tool_id,
            version=request.version,
            response=tool_output,
            artifact=artifact,
        )

    async def invoke_tool_api(self, request: ToolInvokeRequest, *, jwt_token: Optional[str] = None) -> ToolInvokeResponse:
        """
        Verify tool existence, validate input schema, call dummy tool,
        and create an artifact by calling the actual API.
        """
        # Keep backward compatibility for callers that use invoke-api route.
        # Internally this now follows the same MCP protocol + backend artifact flow.
        return await self.invoke_tool(request, jwt_token=jwt_token)

