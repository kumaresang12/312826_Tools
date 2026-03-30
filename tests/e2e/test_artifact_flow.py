import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reinvention_ai_tools.backend.schemas.admin_schemas import ToolInvokeRequest
from reinvention_ai_tools.backend.services.admin_service import AdminService
from reinvention_ai_tools.mcp_server.services.artifact_persister import DefaultArtifactPersister
from reinvention_ai_tools.mcp_server.tools.standard import ExecutionContext, ToolResult


def _sample_ctx(params: dict | None = None) -> ExecutionContext:
    return ExecutionContext(
        tenant_id="acme",
        region="us-east-1",
        classification_context="INTERNAL",
        idempotency_key="idem-123",
        trace_id="trace-1",
        params=params or {},
    )


def _sample_result(bucket: str = "temp-storage", key: str = "run/output.json") -> ToolResult:
    return ToolResult(
        tool_id="tools.rfp.generateSummary",
        tool_version="1.0.0",
        schema_version="1.0.0",
        artifact_refs=[],
        lineage_record_id="lineage-001",
        metrics={"self": {}},
        bucket=bucket,
        key=key,
    )


@pytest.mark.asyncio
async def test_mcp_persister_create_artifact_via_backend_api():
    persister = DefaultArtifactPersister(artifact_type="structured_json")
    ctx = _sample_ctx()
    result = _sample_result()

    response_payload = {
        "artifact_id": "artifact://acme/structured_json/a1",
        "version": "1.0.0",
        "storage_uri": "acme/structured_json/a1/v1.0.0/output.json",
        "lineage_record_id": "lineage-001",
    }
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = response_payload

    with patch("reinvention_ai_tools.mcp_server.services.artifact_persister.httpx.AsyncClient") as mock_client_cls, \
        patch("reinvention_ai_tools.mcp_server.services.artifact_persister.ensure_bucket", return_value="artifacts-us-east"), \
        patch("reinvention_ai_tools.mcp_server.services.artifact_persister.build_download_url", return_value="https://example.local/file"):
        mock_client = MagicMock()
        mock_client.post = AsyncMock(return_value=mock_response)
        mock_client_cls.return_value.__aenter__.return_value = mock_client
        mock_client_cls.return_value.__aexit__.return_value = False

        persisted = await persister.create_artifact_from_tool_result(
            ctx=ctx,
            result=result,
            tool_namespace="tools.rfp.generateSummary",
            tool_version="1.0.0",
        )

    assert persisted is not None
    assert persisted.artifact_id == "artifact://acme/structured_json/a1"
    assert persisted.lineage_record_id == "lineage-001"
    assert persisted.bucket is not None
    assert persisted.key == "acme/structured_json/a1/v1.0.0/output.json"

    called_url = mock_client.post.call_args.args[0]
    called_params = mock_client.post.call_args.kwargs["params"]
    called_json = mock_client.post.call_args.kwargs["json"]
    assert called_url.endswith("/v1/artifacts")
    assert called_params == {"tenant_id": "acme", "region": "us-east-1"}
    assert called_json["content_uri"] == "temp-storage/run/output.json"


@pytest.mark.asyncio
async def test_mcp_persister_create_version_via_backend_api():
    persister = DefaultArtifactPersister(artifact_type="structured_json")
    base_artifact_id = "artifact://acme/structured_json/a1"
    ctx = _sample_ctx(
        params={
            "artifact_id": base_artifact_id,
            "new_version": "1.1.0",
            "parent_version": "1.0.0",
            "change_summary": "Added slide refinements",
        }
    )
    result = _sample_result(key="run/output-v1_1.json")

    response_payload = {
        "artifact_id": base_artifact_id,
        "version": "1.1.0",
        "storage_uri": "acme/structured_json/a1/v1.1.0/output-v1_1.json",
        "lineage_record_id": "lineage-002",
    }
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = response_payload

    with patch("reinvention_ai_tools.mcp_server.services.artifact_persister.httpx.AsyncClient") as mock_client_cls, \
        patch("reinvention_ai_tools.mcp_server.services.artifact_persister.ensure_bucket", return_value="artifacts-us-east"), \
        patch("reinvention_ai_tools.mcp_server.services.artifact_persister.build_download_url", return_value="https://example.local/file"):
        mock_client = MagicMock()
        mock_client.post = AsyncMock(return_value=mock_response)
        mock_client_cls.return_value.__aenter__.return_value = mock_client
        mock_client_cls.return_value.__aexit__.return_value = False

        persisted = await persister.create_artifact_from_tool_result(
            ctx=ctx,
            result=result,
            tool_namespace="tools.rfp.generateSummary",
            tool_version="1.0.0",
        )

    assert persisted is not None
    assert persisted.artifact_id == base_artifact_id
    assert persisted.key.endswith("/v1.1.0/output-v1_1.json")
    called_url = mock_client.post.call_args.args[0]
    called_json = mock_client.post.call_args.kwargs["json"]
    assert "/v1/artifacts/" in called_url and called_url.endswith("/versions")
    assert called_json["new_version"] == "1.1.0"
    assert called_json["parent_version"] == "1.0.0"


@pytest.mark.asyncio
async def test_admin_service_invoke_tool_extracts_bucket_key_and_persists():
    db_session = AsyncMock()
    service = AdminService(db_session)
    service.db = MagicMock()
    service.db.get_tool = AsyncMock(
        return_value=SimpleNamespace(
            tool_id="tools.rfp.generateSummary",
            version="1.0.0",
            input_schema={"type": "object"},
        )
    )

    mcp_tool_payload = {
        "tool_id": "tools.rfp.generateSummary",
        "tool_version": "1.0.0",
        "schema_version": "1.0.0",
        "artifact_refs": [],
        "lineage_record_id": "lineage-abc",
        "bucket": "temp-storage",
        "key": "run/generated.json",
    }
    service._invoke_mcp_tool = AsyncMock(
        return_value={
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(mcp_tool_payload),
                }
            ],
            "isError": False,
        }
    )
    service._persist_artifact = AsyncMock(
        return_value={
            "artifact_id": "artifact://acme/structured_json/a2",
            "version": "1.0.0",
        }
    )

    request = ToolInvokeRequest(
        tool_id="tools.rfp.generateSummary",
        version="1.0.0",
        payload={"hello": "world"},
        tenant_id="acme",
        region="us-east-1",
    )
    response = await service.invoke_tool(request)

    assert response.tool_id == "tools.rfp.generateSummary"
    assert response.response["bucket"] == "temp-storage"
    assert response.artifact["artifact_id"] == "artifact://acme/structured_json/a2"
    service._persist_artifact.assert_awaited_once()


@pytest.mark.asyncio
async def test_admin_service_persist_artifact_create_path():
    db_session = AsyncMock()
    service = AdminService(db_session)

    with patch("reinvention_ai_tools.backend.services.admin_service.ArtifactService") as mock_artifact_service_cls:
        mock_artifact_service = MagicMock()
        mock_artifact_service.create_artifact = AsyncMock(return_value={"artifact_id": "artifact://acme/structured_json/a3"})
        mock_artifact_service.create_artifact_version = AsyncMock()
        mock_artifact_service_cls.return_value = mock_artifact_service

        request = ToolInvokeRequest(
            tool_id="tools.rfp.generateSummary",
            version="1.0.0",
            payload={},
            tenant_id="acme",
            region="us-east-1",
            classification="Internal",
            artifact_type="structured_json",
        )
        out = await service._persist_artifact(request, bucket="temp-storage", key="run/new.json")

        assert out["artifact_id"] == "artifact://acme/structured_json/a3"
        mock_artifact_service.create_artifact.assert_awaited_once()
        mock_artifact_service.create_artifact_version.assert_not_called()


@pytest.mark.asyncio
async def test_admin_service_persist_artifact_version_path():
    db_session = AsyncMock()
    service = AdminService(db_session)

    with patch("reinvention_ai_tools.backend.services.admin_service.ArtifactService") as mock_artifact_service_cls:
        mock_artifact_service = MagicMock()
        mock_artifact_service.create_artifact = AsyncMock()
        mock_artifact_service.create_artifact_version = AsyncMock(
            return_value={"artifact_id": "artifact://acme/structured_json/a4", "version": "1.2.0"}
        )
        mock_artifact_service_cls.return_value = mock_artifact_service

        request = ToolInvokeRequest(
            tool_id="tools.rfp.generateSummary",
            version="1.0.0",
            payload={},
            tenant_id="acme",
            region="us-east-1",
            artifact_id="artifact://acme/structured_json/a4",
            new_version="1.2.0",
            parent_version="1.1.0",
            change_summary="updated calculations",
        )
        out = await service._persist_artifact(request, bucket="temp-storage", key="run/versioned.json")

        assert out["version"] == "1.2.0"
        mock_artifact_service.create_artifact.assert_not_called()
        mock_artifact_service.create_artifact_version.assert_awaited_once()
