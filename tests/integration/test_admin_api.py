import pytest
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock, MagicMock
from reinvention_ai_tools.main import app
from reinvention_ai_tools.backend.api_endpoints.admin.admin import get_admin_service
from reinvention_ai_tools.backend.schemas.admin_schemas import ToolRegistrationResponse, ToolStatus, ToolListResponse, ToolSummary, UsageHistoryResponse, TenantSettingsResponse
from datetime import datetime, timezone

client = TestClient(app)

@pytest.fixture
def mock_admin_service():
    mock = MagicMock()
    # Configure common methods as AsyncMocks
    mock.register_tool = AsyncMock()
    mock.list_tools = AsyncMock()
    mock.get_tool_registration = AsyncMock()
    mock.deprecate_tool = AsyncMock()
    mock.retire_tool = AsyncMock()
    mock.get_tenant_settings = AsyncMock()
    mock.update_tenant_settings = AsyncMock()
    mock.update_kill_switch = AsyncMock()
    mock.get_tenant_usage = AsyncMock()
    mock.get_tenant_usage_history = AsyncMock()
    mock.generate_diagnostic_bundle = AsyncMock()
    mock.download_diagnostic_bundle = AsyncMock()
    
    # Override the dependency
    app.dependency_overrides[get_admin_service] = lambda: mock
    yield mock
    # Clean up
    app.dependency_overrides.clear()

def test_register_tool_api_success(mock_admin_service):
    # Setup
    now = datetime.now(timezone.utc)
    # Return a real response model to pass validation
    mock_admin_service.register_tool.return_value = ToolRegistrationResponse(
        tool_id="tools.test.action",
        version="1.0.0",
        metadata=None,
        input_schema={},
        output_schema={},
        error_schema={},
        policy_annotations=None,
        registered_at=now,
        registered_by="admin",
        status=ToolStatus.ACTIVE,
        schema_uri="http://schema"
    )
    
    payload = {
        "tool_id": "tools.test.action",
        "version": "1.0.0",
        "input_schema": {},
        "output_schema": {},
        "error_schema": {}
    }
    
    # Execute
    response = client.post("/v1/admin/tools", json=payload)
    
    # Assert
    assert response.status_code == 201
    assert response.json()["tool_id"] == "tools.test.action"

def test_register_tool_api_invalid_id(mock_admin_service):
    # Setup
    payload = {
        "tool_id": "invalid-id",
        "version": "1.0.0",
        "input_schema": {},
        "output_schema": {},
        "error_schema": {}
    }
    
    # Execute
    response = client.post("/v1/admin/tools", json=payload)
    
    # Assert
    assert response.status_code == 422

def test_register_tool_api_duplicate(mock_admin_service):
    # Setup
    mock_admin_service.register_tool.side_effect = ValueError("Tool already registered")
    
    payload = {
        "tool_id": "tools.test.action",
        "version": "1.0.0",
        "input_schema": {},
        "output_schema": {},
        "error_schema": {}
    }
    
    # Execute
    response = client.post("/v1/admin/tools", json=payload)
    
    # Assert
    assert response.status_code == 400
    assert "already registered" in response.json()["detail"]

def test_get_tool_not_found(mock_admin_service):
    # Setup
    mock_admin_service.get_tool_registration.return_value = None
    
    # Execute
    response = client.get("/v1/admin/tools/tools.test.none/versions/1.0.0")
    
    # Assert
    assert response.status_code == 404

def test_list_tools_api_success(mock_admin_service):
    # Setup
    now = datetime.now(timezone.utc)
    mock_admin_service.list_tools.return_value = ToolListResponse(
        tools=[
            ToolSummary(
                tool_id="tools.test.action",
                latest_version="1.0.0",
                all_versions=["1.0.0"],
                status=ToolStatus.ACTIVE,
                registered_at=now
            )
        ],
        total_count=1
    )
    
    # Execute
    response = client.get("/v1/admin/tools")
    
    # Assert
    assert response.status_code == 200
    assert response.json()["total_count"] == 1

def test_deprecate_tool_success(mock_admin_service):
    # Setup
    now = datetime.now(timezone.utc)
    mock_admin_service.deprecate_tool.return_value = {
        "tool_id": "tools.test.action",
        "version": "1.0.0",
        "status": "deprecated",
        "deprecated_at": now,
        "support_ends_at": None
    }
    
    payload = {"deprecation_reason": "security"}
    
    # Execute
    response = client.post("/v1/admin/tools/tools.test.action/versions/1.0.0:deprecate", json=payload)
    
    # Assert
    assert response.status_code == 200
    assert response.json()["status"] == "deprecated"

def test_get_tenant_usage_history(mock_admin_service):
    # Setup
    mock_admin_service.get_tenant_usage_history.return_value = UsageHistoryResponse(
        tenant_id="acme",
        metric="invocations",
        granularity="daily",
        data_points=[]
    )
    
    # Execute
    response = client.get("/v1/admin/tenants/acme/toolsUsage/history?metric=invocations&start_date=2024-01-01T00:00:00&end_date=2024-01-02T00:00:00")
    
    # Assert
    assert response.status_code == 200
    assert response.json()["tenant_id"] == "acme"

def test_get_tenant_settings_success(mock_admin_service):
    # Setup
    now = datetime.now(timezone.utc)
    mock_admin_service.get_tenant_settings.return_value = TenantSettingsResponse(
        tenant_id="acme",
        tool_allowlist=[],
        tool_budgets=None,
        export_settings=None,
        kill_switch_enabled=False,
        updated_at=now
    )
    
    # Execute
    response = client.get("/v1/admin/tenants/acme/toolsSettings")
    
    # Assert
    assert response.status_code == 200
    assert response.json()["tenant_id"] == "acme"
