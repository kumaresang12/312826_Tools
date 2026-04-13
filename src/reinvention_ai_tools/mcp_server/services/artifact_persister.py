"""Persist tool output by calling backend artifact APIs."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote

import httpx
import structlog

from reinvention_ai_tools.config import settings
from reinvention_ai_tools.mcp_server.services.auth import get_auth_token
# from reinvention_ai_tools.mcp_server.services.token_exchange import exchange_token
from reinvention_ai_tools.mcp_server.tools import ExecutionContext, ToolResult
from reinvention_ai_tools.mcp_server.tools.standard import ArtifactPersistenceResult
from reinvention_ai_tools.storage.minio_client import build_download_url, ensure_bucket

logger = structlog.get_logger(__name__)


def _classification_from_context(classification_context: str) -> str:
    """Map ExecutionContext.classification_context to backend ClassificationLevel string."""
    if not classification_context:
        return "Internal"
    upper = (classification_context or "").strip().upper()
    if upper == "PUBLIC":
        return "Public"
    if upper == "CONFIDENTIAL":
        return "Confidential"
    if upper == "RESTRICTED":
        return "Restricted"
    return "Internal"


class DefaultArtifactPersister:
    """
    Creates artifact records by delegating to backend artifact APIs.
    """

    def __init__(self, artifact_type=None):
        self.artifact_type = (
            artifact_type.value if hasattr(artifact_type, "value") else artifact_type
        ) or "structured_json"
        self.backend_api_base = (
            os.getenv("BACKEND_API_URL")
            or getattr(settings, "BACKEND_API_URL", None)
        ).rstrip("/")
        #backend_audience is part of OBO implementation, which is currently disabled/commented out. It should be set to the client_id of the backend API's Keycloak client.
        #self._backend_audience = os.getenv("BACKEND_API_AUDIENCE", "hub-backend-core") 
        # Audience string to use when exchanging tokens for backend API access. 
        #Should match the client_id of the backend API's Keycloak client.
        self._timeout = httpx.Timeout(connect=5.0, read=60.0, write=60.0, pool=10.0)
        self._limits = httpx.Limits(max_connections=300, max_keepalive_connections=100)

    async def create_artifact_from_tool_result(
        self,
        ctx: ExecutionContext,
        result: ToolResult,
        tool_namespace: str,
        tool_version: str,
    ) -> Optional[ArtifactPersistenceResult]:
        """
        Call backend Artifact API to copy artifact to permanent storage.
        Returns lineage_record_id and download URL when successful.
        """
        if not result.bucket or not result.key:
            return None

        content_uri = f"{result.bucket}/{result.key}"
        requested_artifact_id = (ctx.params or {}).get("artifact_id") or (ctx.params or {}).get("base_artifact_id")
        requested_new_version = (ctx.params or {}).get("new_version") or (ctx.params or {}).get("artifact_version")
        requested_parent_version = (ctx.params or {}).get("parent_version")
        change_summary = (ctx.params or {}).get("change_summary")
        idempotency_key = (
            f"tool-{ctx.tenant_id}-{tool_namespace}-{ctx.idempotency_key}-{requested_artifact_id or 'new'}-{requested_new_version or '1.0.0'}"
        )
        run_id = ctx.idempotency_key or f"run_{int(datetime.now(timezone.utc).timestamp())}"

        try:
            params = {"tenant_id": ctx.tenant_id, "region": ctx.region}
            payload = {
                "idempotency_key": idempotency_key,
                "tenant_id": ctx.tenant_id,
                "artifact_type": self.artifact_type,
                "metadata": {
                    "title": f"Execution result: {tool_namespace}",
                    "description": f"Artifact from tool {tool_namespace} (v{tool_version})",
                    "format": "json",
                    "created_by_tool": tool_namespace,
                    "tool_version": tool_version,
                    "run_id": run_id,
                },
                "classification": _classification_from_context(ctx.classification_context),
                "content_uri": content_uri,
                "lineage_record_id": result.lineage_record_id or None,
                "tags": ["tool-invocation", tool_namespace],
                "base_artifact_id": requested_artifact_id,
            }
            if requested_artifact_id and requested_new_version and requested_parent_version:
                encoded_artifact_id = quote(requested_artifact_id, safe="")
                url = f"{self.backend_api_base}/v1/artifacts/{encoded_artifact_id}/versions"
                version_payload = {
                    "new_version": requested_new_version,
                    "parent_version": requested_parent_version,
                    "content_uri": content_uri,
                    "change_summary": change_summary,
                    "lineage_record_id": result.lineage_record_id or None,
                }
            else:
                url = f"{self.backend_api_base}/v1/artifacts"
                version_payload = payload

            # OBO token exchange: swap caller's token for one scoped to the backend API
            # subject_token = get_auth_token()            
            # print(f"Exchanging token for backend API access...")  # Debug log
            # print(f"Subject token (truncated): {subject_token[:20]}...")  # Debug log (don't print full token in real logs)
            # backend_token = exchange_token(subject_token, self._backend_audience)
            # print(f"Exchanged token for backend API access: {backend_token[:20]}...")  # Debug log (don't print full token in real logs)
            _token = get_auth_token()
            headers = {"Authorization": f"Bearer {_token}"} if _token else {}

            async with httpx.AsyncClient(timeout=self._timeout, limits=self._limits) as client:
                response = await client.post(url, params=params, json=version_payload, headers=headers)
                #response = await client.post(url, params=params, json=version_payload)
                response.raise_for_status()
                artifact = response.json()

            dest_bucket = ensure_bucket()
            dest_key = artifact.get("storage_uri")
            download_url = (
                build_download_url(dest_bucket, dest_key)
                if dest_bucket and dest_key
                else None
            )
            return ArtifactPersistenceResult(
                lineage_record_id=artifact.get("lineage_record_id"),
                bucket=dest_bucket,
                key=dest_key,
                artifact_id=artifact.get("artifact_id"),
                download_url=download_url,
            )
        except Exception:
            logger.exception(
                "artifact_persister_failed",
                tool=tool_namespace,
                tenant_id=ctx.tenant_id,
                region=ctx.region,
                bucket=result.bucket,
                key=result.key,
                idempotency_key=ctx.idempotency_key,
                trace_id=ctx.trace_id,
            )
            raise


_default_persister: Optional[DefaultArtifactPersister] = None


def get_artifact_persister(artifact_type=None) -> Optional[DefaultArtifactPersister]:
    """
    Return a shared DefaultArtifactPersister instance, or None if persistence
    dependencies (MinIO) are not configured. Safe to call from tool registry.
    """
    global _default_persister
    if _default_persister is not None:
        return _default_persister
    try:
        _default_persister = DefaultArtifactPersister(artifact_type=artifact_type)
        return _default_persister
    except Exception as e:
        logger.debug("artifact_persister_not_available", error=str(e))
        return None
