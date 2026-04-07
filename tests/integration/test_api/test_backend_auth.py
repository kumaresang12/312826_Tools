"""
Integration tests for Backend API JWT authentication.

Run with:
    $env:PYTHONPATH = "src"
    python -m pytest tests/integration/test_api/test_backend_auth.py -v
"""

from __future__ import annotations

import time
from typing import Any, Dict
from unittest.mock import patch, AsyncMock

import jwt
import pytest
from fastapi import status
from fastapi.testclient import TestClient

from reinvention_ai_tools.main import app


# ── Helpers ──────────────────────────────────────────────────────────────────

def _make_token(payload: Dict[str, Any], secret: str = "test-secret") -> str:
    return jwt.encode(payload, secret, algorithm="HS256")


def _valid_payload(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "sub": "user-123",
        "aud": ["tools-backend-api"],
        "exp": int(time.time()) + 3600,
        "tenant_id": "acme",
        "resource_access": {
            "tools-backend-api": {
                "roles": ["tools_executor"],
            }
        },
    }
    base.update(overrides)
    return base


def _auth_header(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    """TestClient with startup event disabled (no real DB needed for auth tests)."""
    with patch("reinvention_ai_tools.main.init_db", new_callable=AsyncMock):
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c


# ── Auth Disabled (default) ─────────────────────────────────────────────────

@patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_AUTH_ENABLED", False)
@patch("reinvention_ai_tools.backend.services.auth_service.is_auth_enabled", return_value=False)
class TestAuthDisabled:
    """When BACKEND_AUTH_ENABLED=False, all endpoints work without tokens."""

    def test_get_artifact_no_token(self, _mock, client):
        """Endpoints return data (or 404/500) but NOT 401."""
        resp = client.get("/v1/artifacts", params={"artifact_id": "test-123"})
        # May be 404 or 500 (no DB) but must NOT be 401/403
        assert resp.status_code not in (401, 403)

    def test_health_always_open(self, _mock, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "healthy"


# ── Auth Enabled ─────────────────────────────────────────────────────────────

@patch("reinvention_ai_tools.backend.services.keycloak_auth.VERIFY_TOKEN_SIGNATURE", False)
@patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_EXPECTED_AUDIENCE", "tools-backend-api")
@patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_AUTH_ENABLED", True)
@patch("reinvention_ai_tools.backend.services.keycloak_auth.KEYCLOAK_CLIENT_ID", "tools-backend-api")
@patch("reinvention_ai_tools.backend.services.keycloak_auth.TENANT_ID_CLAIM", "tenant_id")
@patch("reinvention_ai_tools.backend.services.auth_service.is_auth_enabled", return_value=True)
@patch("reinvention_ai_tools.backend.services.auth_service._validate_tenant_exists", new_callable=AsyncMock)
class TestAuthEnabled:
    """When BACKEND_AUTH_ENABLED=True, endpoints require valid JWT tokens."""

    # ── 401: No token ────────────────────────────────────────────────────

    def test_artifacts_no_token_returns_401(self, _mock_tenant, _mock_auth, client):
        resp = client.get("/v1/artifacts", params={"artifact_id": "test-123"})
        assert resp.status_code == 401

    def test_admin_tools_no_token_returns_401(self, _mock_tenant, _mock_auth, client):
        resp = client.get("/v1/admin/tools")
        assert resp.status_code == 401

    def test_create_artifact_no_token_returns_401(self, _mock_tenant, _mock_auth, client):
        resp = client.post("/v1/artifacts", json={
            "idempotency_key": "test-key",
            "tenant_id": "acme",
            "artifact_type": "document",
            "metadata": {"title": "t", "description": "d", "format": "md",
                         "created_by_tool": "test", "tool_version": "1.0.0"},
            "classification": "Internal",
            "content_uri": "bucket/key",
        })
        assert resp.status_code == 401

    # ── 401: Invalid token ───────────────────────────────────────────────

    def test_garbage_token_returns_401(self, _mock_tenant, _mock_auth, client):
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "test-123"},
            headers=_auth_header("not-a-jwt"),
        )
        assert resp.status_code == 401

    # ── 403: Wrong audience ──────────────────────────────────────────────

    def test_wrong_audience_returns_403(self, _mock_tenant, _mock_auth, client):
        token = _make_token(_valid_payload(aud=["wrong-service"]))
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "test-123"},
            headers=_auth_header(token),
        )
        assert resp.status_code == 403
        detail = resp.json().get("detail", resp.json())
        assert detail["error"] == "invalid_audience"

    # ── 401: Missing tenant_id claim ─────────────────────────────────────

    def test_missing_tenant_id_returns_401(self, _mock_tenant, _mock_auth, client):
        payload = _valid_payload()
        del payload["tenant_id"]
        token = _make_token(payload)
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "test-123"},
            headers=_auth_header(token),
        )
        assert resp.status_code == 401
        assert "missing_tenant" in str(resp.json())

    # ── Valid token passes auth (tenant exists) ──────────────────────────

    def test_valid_token_passes_auth(self, _mock_tenant, _mock_auth, client):
        token = _make_token(_valid_payload())
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "test-123"},
            headers=_auth_header(token),
        )
        # Auth passed → should not be 401/403
        assert resp.status_code not in (401, 403)

    def test_valid_token_admin_list_tools(self, _mock_tenant, _mock_auth, client):
        token = _make_token(_valid_payload())
        resp = client.get("/v1/admin/tools", headers=_auth_header(token))
        assert resp.status_code not in (401, 403)

    # ── Health endpoints are always open ─────────────────────────────────

    def test_health_no_token(self, _mock_tenant, _mock_auth, client):
        resp = client.get("/health")
        assert resp.status_code == 200

    def test_readiness_no_token(self, _mock_tenant, _mock_auth, client):
        resp = client.get("/health/ready")
        assert resp.status_code == 200

    # ── tenant_id extracted from JWT ─────────────────────────────────────

    def test_tenant_id_from_token(self, _mock_tenant, _mock_auth, client):
        """Verify tenant_id is extracted from JWT, not hardcoded."""
        token = _make_token(_valid_payload(tenant_id="contoso"))
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "test-123"},
            headers=_auth_header(token),
        )
        assert resp.status_code not in (401, 403)


# ── Tenant validation against DB ────────────────────────────────────────────

@patch("reinvention_ai_tools.backend.services.keycloak_auth.VERIFY_TOKEN_SIGNATURE", False)
@patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_EXPECTED_AUDIENCE", "tools-backend-api")
@patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_AUTH_ENABLED", True)
@patch("reinvention_ai_tools.backend.services.keycloak_auth.KEYCLOAK_CLIENT_ID", "tools-backend-api")
@patch("reinvention_ai_tools.backend.services.keycloak_auth.TENANT_ID_CLAIM", "tenant_id")
@patch("reinvention_ai_tools.backend.services.auth_service.is_auth_enabled", return_value=True)
class TestTenantValidation:
    """Tenant ID from JWT is validated against tenant_settings table."""

    def test_unregistered_tenant_returns_403(self, _mock_auth, client):
        """A valid JWT with a tenant_id not in tenant_settings → 403."""
        async def _reject_tenant(tenant_id, db):
            from fastapi import HTTPException
            raise HTTPException(
                status_code=403,
                detail={"error": "invalid_tenant", "message": f"Tenant '{tenant_id}' is not registered"},
            )

        with patch(
            "reinvention_ai_tools.backend.services.auth_service._validate_tenant_exists",
            side_effect=_reject_tenant,
        ):
            token = _make_token(_valid_payload(tenant_id="unknown-corp"))
            resp = client.get(
                "/v1/artifacts",
                params={"artifact_id": "test-123"},
                headers=_auth_header(token),
            )
            assert resp.status_code == 403
            detail = resp.json().get("detail", resp.json())
            assert detail["error"] == "invalid_tenant"

    def test_registered_tenant_passes(self, _mock_auth, client):
        """A valid JWT with a tenant_id present in tenant_settings → passes."""
        with patch(
            "reinvention_ai_tools.backend.services.auth_service._validate_tenant_exists",
            new_callable=AsyncMock,
        ):
            token = _make_token(_valid_payload(tenant_id="acme"))
            resp = client.get(
                "/v1/artifacts",
                params={"artifact_id": "test-123"},
                headers=_auth_header(token),
            )
            assert resp.status_code not in (401, 403)


# ── Error response format ───────────────────────────────────────────────────

@patch("reinvention_ai_tools.backend.services.keycloak_auth.VERIFY_TOKEN_SIGNATURE", False)
@patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_EXPECTED_AUDIENCE", "tools-backend-api")
@patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_AUTH_ENABLED", True)
@patch("reinvention_ai_tools.backend.services.auth_service.is_auth_enabled", return_value=True)
@patch("reinvention_ai_tools.backend.services.auth_service._validate_tenant_exists", new_callable=AsyncMock)
class TestErrorResponseFormat:
    """Auth errors return structured JSON responses."""

    def test_401_has_error_field(self, _mock_tenant, _mock_auth, client):
        resp = client.get("/v1/artifacts", params={"artifact_id": "x"})
        body = resp.json()
        assert "error" in body.get("detail", body)

    def test_403_has_expected_and_received(self, _mock_tenant, _mock_auth, client):
        token = _make_token(_valid_payload(aud=["wrong"]))
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "x"},
            headers=_auth_header(token),
        )
        body = resp.json()
        detail = body.get("detail", body)
        assert detail["error"] == "invalid_audience"
        assert "expected" in detail
        assert "received" in detail
