import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone
from reinvention_ai_tools.backend.services.admin_service import AdminService
from reinvention_ai_tools.backend.schemas.admin_schemas import (
    ToolRegistrationRequest, ToolStatus, DeprecateToolRequest, 
    RetireToolRequest, UpdateKillSwitchRequest, ToolMetadata,
    UpdateTenantSettingsRequest, ToolBudgets, ToolInvokeRequest
)

@pytest.fixture
def mock_db_session():
    mock = AsyncMock()
    # Mock commit to be awaitable
    mock.commit = AsyncMock()
    return mock

@pytest.fixture
def admin_service(mock_db_session, mocker):
    # Patch the ToolRegistryDB class in the admin_service module
    mock_db_class = mocker.patch("reinvention_ai_tools.backend.services.admin_service.ToolRegistryDB")
    # The return_value of the class mock is the instance of the DB
    mock_db_instance = mock_db_class.return_value
    
    # Configure DB instance methods as AsyncMocks by default
    mock_db_instance.register_tool = AsyncMock()
    mock_db_instance.get_tool = AsyncMock()
    mock_db_instance.list_tools = AsyncMock()
    mock_db_instance.update_tool_status = AsyncMock()
    mock_db_instance.get_tenant_settings = AsyncMock()
    mock_db_instance.upsert_tenant_settings = AsyncMock()
    mock_db_instance.update_kill_switch = AsyncMock()
    
    service = AdminService(mock_db_session)
    return service

@pytest.mark.asyncio
async def test_register_tool_success(admin_service, mock_db_session):
    # Setup
    admin_service.db.get_tool.return_value = None
    
    mock_tool = MagicMock()
    mock_tool.registered_at = datetime.now(timezone.utc)
    mock_tool.registered_by = "system_admin"
    mock_tool.status = ToolStatus.ACTIVE
    mock_tool.schema_uri = "http://example.com/schema"
    admin_service.db.register_tool.return_value = mock_tool
    
    request = ToolRegistrationRequest(
        tool_id="tools.test.action",
        version="1.0.0",
        metadata=ToolMetadata(title="Test Tool"),
        input_schema={},
        output_schema={},
        error_schema={}
    )
    
    # Execute
    result = await admin_service.register_tool(request)
    
    # Assert
    assert result.tool_id == "tools.test.action"
    assert result.version == "1.0.0"
    admin_service.db.get_tool.assert_called_once_with("tools.test.action", "1.0.0")
    admin_service.db.register_tool.assert_called_once()
    mock_db_session.commit.assert_called_once()

@pytest.mark.asyncio
async def test_register_tool_already_exists(admin_service):
    # Setup
    admin_service.db.get_tool.return_value = MagicMock()
    
    request = ToolRegistrationRequest(
        tool_id="tools.test.action",
        version="1.0.0",
        input_schema={},
        output_schema={},
        error_schema={}
    )
    
    # Execute & Assert
    with pytest.raises(ValueError, match="already registered"):
        await admin_service.register_tool(request)

@pytest.mark.asyncio
async def test_list_tools_sorting(admin_service):
    # Setup
    mock_tools = [
        MagicMock(tool_id="t1", version="1.0.0", status=ToolStatus.ACTIVE, registered_at=datetime.now(timezone.utc)),
        MagicMock(tool_id="t1", version="2.0.0", status=ToolStatus.ACTIVE, registered_at=datetime.now(timezone.utc)),
        MagicMock(tool_id="t1", version="1.5.0", status=ToolStatus.ACTIVE, registered_at=datetime.now(timezone.utc)),
    ]
    admin_service.db.list_tools.return_value = mock_tools
    
    # Execute
    result = await admin_service.list_tools()
    
    # Assert
    assert result.total_count == 1
    assert result.tools[0].latest_version == "2.0.0"
    # Testing SemVer sorting: 2.0.0 > 1.5.0 > 1.0.0
    assert result.tools[0].all_versions == ["2.0.0", "1.5.0", "1.0.0"]

@pytest.mark.asyncio
async def test_get_tool_registration_success(admin_service):
    # Setup
    mock_tool = MagicMock()
    mock_tool.tool_id = "tools.test.action"
    mock_tool.version = "1.0.0"
    mock_tool.metadata_json = {"title": "Test"}
    mock_tool.input_schema = {}
    mock_tool.output_schema = {}
    mock_tool.error_schema = {}
    mock_tool.policy_annotations = None
    mock_tool.registered_at = datetime.now(timezone.utc)
    mock_tool.registered_by = "admin"
    mock_tool.status = ToolStatus.ACTIVE
    mock_tool.schema_uri = "uri"
    
    admin_service.db.get_tool.return_value = mock_tool
    
    # Execute
    result = await admin_service.get_tool_registration("tools.test.action", "1.0.0")
    
    # Assert
    assert result is not None
    assert result.tool_id == "tools.test.action"
    assert result.version == "1.0.0"

@pytest.mark.asyncio
async def test_get_tool_registration_not_found(admin_service):
    admin_service.db.get_tool.return_value = None
    result = await admin_service.get_tool_registration("none", "1.0.0")
    assert result is None

@pytest.mark.asyncio
async def test_deprecate_tool_success(admin_service, mock_db_session):
    admin_service.db.update_tool_status.return_value = True
    request = DeprecateToolRequest(deprecation_reason="security", support_ends_at=datetime.now(timezone.utc))
    
    result = await admin_service.deprecate_tool("t1", "1.0.0", request)
    
    assert result["status"] == "deprecated"
    admin_service.db.update_tool_status.assert_called_once_with("t1", "1.0.0", ToolStatus.DEPRECATED)
    mock_db_session.commit.assert_called_once()

@pytest.mark.asyncio
async def test_deprecate_tool_not_found(admin_service):
    admin_service.db.update_tool_status.return_value = False
    request = DeprecateToolRequest(deprecation_reason="old")
    
    with pytest.raises(ValueError, match="not found"):
        await admin_service.deprecate_tool("t1", "1.0.0", request)

@pytest.mark.asyncio
async def test_retire_tool_success(admin_service, mock_db_session):
    admin_service.db.update_tool_status.return_value = True
    request = RetireToolRequest(retirement_reason="obsolete", replacement_version="2.0.0")
    
    result = await admin_service.retire_tool("t1", "1.0.0", request)
    
    assert result["status"] == "retired"
    admin_service.db.update_tool_status.assert_called_once_with("t1", "1.0.0", ToolStatus.RETIRED)
    mock_db_session.commit.assert_called_once()

@pytest.mark.asyncio
async def test_update_kill_switch(admin_service, mock_db_session):
    request = UpdateKillSwitchRequest(enabled=True, reason="Emergency")
    result = await admin_service.update_kill_switch("tenant1", request)
    assert result["kill_switch_enabled"] is True
    admin_service.db.update_kill_switch.assert_called_once()
    mock_db_session.commit.assert_called_once()

@pytest.mark.asyncio
async def test_update_tenant_settings(admin_service, mock_db_session):
    # Setup
    mock_settings = MagicMock()
    mock_settings.tenant_id = "tenant1"
    mock_settings.tool_allowlist = ["tool1"]
    mock_settings.max_tokens_per_day = 100
    mock_settings.max_artifacts_per_day = 10
    mock_settings.max_exports_per_day = 5
    mock_settings.export_settings = None
    mock_settings.kill_switch_enabled = False
    mock_settings.updated_at = datetime.now(timezone.utc)
    
    admin_service.db.upsert_tenant_settings.return_value = mock_settings
    admin_service.db.get_tenant_settings.return_value = mock_settings
    
    request = UpdateTenantSettingsRequest(
        tool_allowlist=["tool1"],
        tool_budgets=ToolBudgets(max_tokens_per_day=100)
    )
    
    # Execute
    result = await admin_service.update_tenant_settings("tenant1", request)
    
    # Assert
    assert result.tenant_id == "tenant1"
    assert result.tool_allowlist == ["tool1"]
    admin_service.db.upsert_tenant_settings.assert_called_once()
    mock_db_session.commit.assert_called_once()

@pytest.mark.asyncio
async def test_execute_templated_action_callable(admin_service):
    # Setup
    mock_action = AsyncMock(return_value={"status": "ok"})
    payload = {"foo": "bar"}
    
    # Execute
    result = await admin_service.execute_templated_action("test", payload, mock_action)
    
    # Assert
    assert result == {"status": "ok"}
    mock_action.assert_called_once_with(payload)

@pytest.mark.asyncio
async def test_execute_templated_action_http(admin_service):
    # Mocking httpx.AsyncClient
    payload = {"foo": "bar"}
    target_url = "http://example.com/api"
    
    with patch("httpx.AsyncClient.post") as mock_post:
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "ok"}
        mock_response.raise_for_status = MagicMock()
        mock_post.return_value = mock_response
        
        # Execute
        result = await admin_service.execute_templated_action("test", payload, target_url)
        
        # Assert
        assert result == {"status": "ok"}
        mock_post.assert_called_once()

@pytest.mark.asyncio
async def test_invoke_tool_success(admin_service, mock_db_session):
    # Setup
    mock_tool = MagicMock()
    mock_tool.tool_id = "test.tool"
    mock_tool.version = "1.0.0"
    mock_tool.input_schema = {"type": "object"}
    admin_service.db.get_tool.return_value = mock_tool

    request = ToolInvokeRequest(
        tool_id="test.tool",
        version="1.0.0",
        payload={"key": "value"}
    )

    mock_response = {"success": True, "result": {"path": "output.pptx"}}

    with patch.object(AdminService, 'execute_templated_action', new_callable=AsyncMock) as mock_execute:
        mock_execute.return_value = mock_response

        with patch("reinvention_ai_tools.backend.services.admin_service.ArtifactService.create_artifact", new_callable=AsyncMock) as mock_create_artifact:
            mock_create_artifact.return_value = {"id": "art_123"}

            # Execute
            result = await admin_service.invoke_tool(request)

            # Assert
            assert result.tool_id == "test.tool"
            assert result.response == mock_response
            assert result.artifact == {"id": "art_123"}

            mock_execute.assert_called_once()
            call_args = mock_execute.call_args[1]
            assert call_args["target"] == "http://localhost:8025/api/tools/test.tool/execute"
            assert call_args["payload"] == {"arguments": {"key": "value"}}


# =============================================================================
# invoke_tool – Kafka event emission tests
# =============================================================================

_PATCH_SEND_EVENT = "reinvention_ai_tools.backend.services.admin_service.send_event"

# Minimal MCP result that satisfies _extract_bucket_key without parsing JSON text
_MCP_RESULT = {"bucket": "test-bucket", "key": "tool-output/result.json"}


@pytest.fixture()
def invoke_request():
    return ToolInvokeRequest(
        tool_id="test.tool",
        version="1.0.0",
        payload={"key": "value"},
        tenant_id="tenant-1",
        region="eu-west-1",
    )


@pytest.fixture()
def tool_with_open_schema():
    t = MagicMock()
    t.tool_id = "test.tool"
    t.version = "1.0.0"
    t.input_schema = {"type": "object"}
    return t


@pytest.mark.asyncio
async def test_invoke_tool_emits_invoked_event(admin_service, invoke_request, tool_with_open_schema):
    """tools.tool.invoked is emitted with correct context before tool execution."""
    admin_service.db.get_tool.return_value = tool_with_open_schema

    with patch(_PATCH_SEND_EVENT, new_callable=AsyncMock) as mock_send, \
         patch.object(AdminService, "_invoke_mcp_tool", new_callable=AsyncMock, return_value=_MCP_RESULT), \
         patch.object(AdminService, "_persist_artifact", new_callable=AsyncMock, return_value={"id": "art-1"}):

        await admin_service.invoke_tool(invoke_request)

    invoked = [c for c in mock_send.call_args_list if c.kwargs.get("event_type") == "tools.tool.invoked"]
    assert len(invoked) == 1, "Expected exactly one tools.tool.invoked call"

    ctx = invoked[0].kwargs["context"]
    assert ctx.tool_id == "test.tool"
    assert ctx.tenant_id == "tenant-1"
    assert ctx.region == "eu-west-1"
    assert ctx.actor_type == "system"

    sent_payload = invoked[0].kwargs.get("payload", {})
    assert sent_payload.get("tool_id") == "test.tool"
    assert sent_payload.get("version") == "1.0.0"


@pytest.mark.asyncio
async def test_invoke_tool_emits_completed_event_on_success(admin_service, invoke_request, tool_with_open_schema):
    """tools.tool.completed is emitted with status=success and a non-negative latency_ms."""
    admin_service.db.get_tool.return_value = tool_with_open_schema

    with patch(_PATCH_SEND_EVENT, new_callable=AsyncMock) as mock_send, \
         patch.object(AdminService, "_invoke_mcp_tool", new_callable=AsyncMock, return_value=_MCP_RESULT), \
         patch.object(AdminService, "_persist_artifact", new_callable=AsyncMock, return_value={"id": "art-1"}):

        await admin_service.invoke_tool(invoke_request)

    completed = [c for c in mock_send.call_args_list if c.kwargs.get("event_type") == "tools.tool.completed"]
    assert len(completed) == 1, "Expected exactly one tools.tool.completed call"

    ctx = completed[0].kwargs["context"]
    assert ctx.tool_id == "test.tool"
    assert ctx.tenant_id == "tenant-1"
    assert ctx.status == "success"
    assert ctx.latency_ms >= 0


@pytest.mark.asyncio
async def test_invoke_tool_emits_both_invoked_and_completed_on_success(admin_service, invoke_request, tool_with_open_schema):
    """Both invoked and completed are emitted (and no failed) on the happy path."""
    admin_service.db.get_tool.return_value = tool_with_open_schema

    with patch(_PATCH_SEND_EVENT, new_callable=AsyncMock) as mock_send, \
         patch.object(AdminService, "_invoke_mcp_tool", new_callable=AsyncMock, return_value=_MCP_RESULT), \
         patch.object(AdminService, "_persist_artifact", new_callable=AsyncMock, return_value={"id": "art-1"}):

        await admin_service.invoke_tool(invoke_request)

    event_types = [c.kwargs.get("event_type") for c in mock_send.call_args_list]
    assert "tools.tool.invoked" in event_types
    assert "tools.tool.completed" in event_types
    assert "tools.tool.failed" not in event_types


@pytest.mark.asyncio
async def test_invoke_tool_emits_failed_event_on_execution_error(admin_service, invoke_request, tool_with_open_schema):
    """tools.tool.failed is emitted with status=failure and correct error_code when tool execution raises."""
    admin_service.db.get_tool.return_value = tool_with_open_schema

    with patch(_PATCH_SEND_EVENT, new_callable=AsyncMock) as mock_send, \
         patch.object(AdminService, "_invoke_mcp_tool", new_callable=AsyncMock,
                      side_effect=RuntimeError("MCP timeout")):

        with pytest.raises(RuntimeError, match="MCP timeout"):
            await admin_service.invoke_tool(invoke_request)

    failed = [c for c in mock_send.call_args_list if c.kwargs.get("event_type") == "tools.tool.failed"]
    assert len(failed) == 1, "Expected exactly one tools.tool.failed call"

    ctx = failed[0].kwargs["context"]
    assert ctx.tool_id == "test.tool"
    assert ctx.status == "failure"
    assert ctx.latency_ms >= 0
    assert failed[0].kwargs.get("error_code") == "RuntimeError"


@pytest.mark.asyncio
async def test_invoke_tool_failed_includes_error_message_in_payload(admin_service, invoke_request, tool_with_open_schema):
    """tools.tool.failed payload contains the error_message from the raised exception."""
    admin_service.db.get_tool.return_value = tool_with_open_schema

    with patch(_PATCH_SEND_EVENT, new_callable=AsyncMock) as mock_send, \
         patch.object(AdminService, "_invoke_mcp_tool", new_callable=AsyncMock,
                      side_effect=ValueError("schema mismatch")):

        with pytest.raises(ValueError):
            await admin_service.invoke_tool(invoke_request)

    failed = [c for c in mock_send.call_args_list if c.kwargs.get("event_type") == "tools.tool.failed"]
    assert len(failed) == 1
    assert "schema mismatch" in failed[0].kwargs.get("payload", {}).get("error_message", "")


@pytest.mark.asyncio
async def test_invoke_tool_does_not_emit_completed_on_failure(admin_service, invoke_request, tool_with_open_schema):
    """tools.tool.completed must NOT be emitted when tool execution raises."""
    admin_service.db.get_tool.return_value = tool_with_open_schema

    with patch(_PATCH_SEND_EVENT, new_callable=AsyncMock) as mock_send, \
         patch.object(AdminService, "_invoke_mcp_tool", new_callable=AsyncMock,
                      side_effect=RuntimeError("fail")):

        with pytest.raises(RuntimeError):
            await admin_service.invoke_tool(invoke_request)

    event_types = [c.kwargs.get("event_type") for c in mock_send.call_args_list]
    assert "tools.tool.completed" not in event_types


@pytest.mark.asyncio
async def test_invoke_tool_does_not_emit_invoked_when_tool_not_found(admin_service, invoke_request):
    """No Kafka events are emitted when the tool lookup fails (raised before any send_event)."""
    admin_service.db.get_tool.return_value = None

    with patch(_PATCH_SEND_EVENT, new_callable=AsyncMock) as mock_send:
        with pytest.raises(ValueError, match="not found"):
            await admin_service.invoke_tool(invoke_request)

    mock_send.assert_not_called()


@pytest.mark.asyncio
async def test_invoke_tool_proceeds_when_send_event_raises_on_invoked(admin_service, invoke_request, tool_with_open_schema):
    """If the invoked send_event call raises, the tool still executes and returns a result."""
    admin_service.db.get_tool.return_value = tool_with_open_schema

    with patch(_PATCH_SEND_EVENT, new_callable=AsyncMock, side_effect=Exception("Kafka down")), \
         patch.object(AdminService, "_invoke_mcp_tool", new_callable=AsyncMock, return_value=_MCP_RESULT), \
         patch.object(AdminService, "_persist_artifact", new_callable=AsyncMock, return_value={"id": "art-1"}):

        result = await admin_service.invoke_tool(invoke_request)

    assert result.tool_id == "test.tool"
    assert result.version == "1.0.0"


@pytest.mark.asyncio
async def test_invoke_tool_proceeds_when_send_event_raises_on_completed(admin_service, invoke_request, tool_with_open_schema):
    """If only the completed send_event raises, the main method still returns a result."""
    admin_service.db.get_tool.return_value = tool_with_open_schema

    call_count = 0

    async def send_side_effect(**kwargs):
        nonlocal call_count
        call_count += 1
        if kwargs.get("event_type") == "tools.tool.completed":
            raise Exception("Kafka down on completed")

    with patch(_PATCH_SEND_EVENT, side_effect=send_side_effect), \
         patch.object(AdminService, "_invoke_mcp_tool", new_callable=AsyncMock, return_value=_MCP_RESULT), \
         patch.object(AdminService, "_persist_artifact", new_callable=AsyncMock, return_value={"id": "art-1"}):

        result = await admin_service.invoke_tool(invoke_request)

    assert result.tool_id == "test.tool"
    assert call_count >= 1  # at least invoked was attempted


@pytest.mark.asyncio
async def test_invoke_tool_passes_jwt_token_to_event_context(admin_service, invoke_request, tool_with_open_schema):
    """jwt_token passed to invoke_tool is forwarded to EventContext on all emitted events."""
    admin_service.db.get_tool.return_value = tool_with_open_schema
    _jwt = "test.jwt.token"

    with patch(_PATCH_SEND_EVENT, new_callable=AsyncMock) as mock_send, \
         patch.object(AdminService, "_invoke_mcp_tool", new_callable=AsyncMock, return_value=_MCP_RESULT), \
         patch.object(AdminService, "_persist_artifact", new_callable=AsyncMock, return_value={"id": "art-1"}):

        await admin_service.invoke_tool(invoke_request, jwt_token=_jwt)

    for call in mock_send.call_args_list:
        ctx = call.kwargs.get("context")
        assert ctx is not None
        assert ctx.jwt_token == _jwt, f"Expected jwt_token in context for {call.kwargs.get('event_type')}"
