"""
Integration tests for Backend API JWT authentication (middleware-based).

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


# Patches that target the middleware's imported references in main.py
_MW_AUTH_PATCHES = {
    "verify_sig": patch("reinvention_ai_tools.backend.services.keycloak_auth.VERIFY_TOKEN_SIGNATURE", False),
    "audience": patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_EXPECTED_AUDIENCE", "tools-backend-api"),
    "auth_on": patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_AUTH_ENABLED", True),
    "client_id": patch("reinvention_ai_tools.backend.services.keycloak_auth.KEYCLOAK_CLIENT_ID", "tools-backend-api"),
    "is_auth": patch("reinvention_ai_tools.main.is_auth_enabled", return_value=True),
}


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    """TestClient with startup event disabled (no real DB needed for auth tests)."""
    with patch("reinvention_ai_tools.main.init_db", new_callable=AsyncMock):
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c


# ── Auth Disabled (default) ─────────────────────────────────────────────────

@patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_AUTH_ENABLED", False)
@patch("reinvention_ai_tools.main.is_auth_enabled", return_value=False)
class TestAuthDisabled:
    """When BACKEND_AUTH_ENABLED=False, all endpoints work without tokens."""

    def test_get_artifact_no_token(self, _mock, client):
        """Endpoints return data (or 404/500) but NOT 401."""
        resp = client.get("/v1/artifacts", params={"artifact_id": "test-123", "tenant_id": "acme"})
        assert resp.status_code not in (401, 403)

    def test_admin_register_tool_no_token(self, _mock, client):
        """Admin endpoints also bypass auth when disabled."""
        resp = client.get("/v1/admin/tools")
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
@patch("reinvention_ai_tools.main.is_auth_enabled", return_value=True)
class TestAuthEnabled:
    """When BACKEND_AUTH_ENABLED=True, middleware rejects unauthenticated requests."""

    # ── 401: No token ────────────────────────────────────────────────────

    def test_artifacts_no_token_returns_401(self, _mock_auth, client):
        resp = client.get("/v1/artifacts", params={"artifact_id": "test-123", "tenant_id": "acme"})
        assert resp.status_code == 401

    def test_admin_tools_no_token_returns_401(self, _mock_auth, client):
        resp = client.get("/v1/admin/tools")
        assert resp.status_code == 401

    def test_admin_register_no_token_returns_401(self, _mock_auth, client):
        """Previously unprotected endpoint now returns 401."""
        resp = client.post("/v1/admin/tools", json={
            "tool_id": "tools.rfp.parseProposal",
            "version": "1.0.0",
            "registration_type": "standard",
            "registered_by": "test",
        })
        assert resp.status_code == 401

    def test_create_artifact_no_token_returns_401(self, _mock_auth, client):
        resp = client.post("/v1/artifacts", params={"tenant_id": "acme"}, json={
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

    def test_garbage_token_returns_401(self, _mock_auth, client):
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "test-123", "tenant_id": "acme"},
            headers=_auth_header("not-a-jwt"),
        )
        assert resp.status_code == 401

    # ── 403: Wrong audience ──────────────────────────────────────────────

    def test_wrong_audience_returns_403(self, _mock_auth, client):
        token = _make_token(_valid_payload(aud=["wrong-service"]))
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "test-123", "tenant_id": "acme"},
            headers=_auth_header(token),
        )
        assert resp.status_code == 403
        body = resp.json()
        assert body["error"] == "invalid_audience"

    # ── Valid token passes auth ──────────────────────────────────────────

    def test_valid_token_passes_auth(self, _mock_auth, client):
        token = _make_token(_valid_payload())
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "test-123", "tenant_id": "acme"},
            headers=_auth_header(token),
        )
        assert resp.status_code not in (401, 403)

    def test_valid_token_admin_list_tools(self, _mock_auth, client):
        token = _make_token(_valid_payload())
        resp = client.get("/v1/admin/tools", headers=_auth_header(token))
        assert resp.status_code not in (401, 403)

    def test_valid_token_admin_register_tool(self, _mock_auth, client):
        """Previously unprotected endpoint now works with valid token."""
        token = _make_token(_valid_payload())
        resp = client.post("/v1/admin/tools", headers=_auth_header(token), json={
            "tool_id": "tools.rfp.parseProposal",
            "version": "1.0.0",
            "registration_type": "standard",
            "registered_by": "test",
        })
        assert resp.status_code not in (401, 403)

    # ── 422: Missing tenant_id query param ───────────────────────────────

    def test_missing_tenant_id_param_returns_422(self, _mock_auth, client):
        """tenant_id is a required query param; omitting it → 422."""
        token = _make_token(_valid_payload())
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "test-123"},
            headers=_auth_header(token),
        )
        assert resp.status_code == 422

    # ── Health endpoints are always open ─────────────────────────────────

    def test_health_no_token(self, _mock_auth, client):
        resp = client.get("/health")
        assert resp.status_code == 200

    def test_readiness_no_token(self, _mock_auth, client):
        resp = client.get("/health/ready")
        assert resp.status_code == 200


# ── Error response format ───────────────────────────────────────────────────

@patch("reinvention_ai_tools.backend.services.keycloak_auth.VERIFY_TOKEN_SIGNATURE", False)
@patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_EXPECTED_AUDIENCE", "tools-backend-api")
@patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_AUTH_ENABLED", True)
@patch("reinvention_ai_tools.main.is_auth_enabled", return_value=True)
class TestErrorResponseFormat:
    """Middleware auth errors return structured JSON (not HTML)."""

    def test_401_has_error_field(self, _mock_auth, client):
        resp = client.get("/v1/artifacts", params={"artifact_id": "x", "tenant_id": "acme"})
        body = resp.json()
        assert body["error"] == "unauthorized"

    def test_403_has_expected_and_received(self, _mock_auth, client):
        token = _make_token(_valid_payload(aud=["wrong"]))
        resp = client.get(
            "/v1/artifacts",
            params={"artifact_id": "x", "tenant_id": "acme"},
            headers=_auth_header(token),
        )
        body = resp.json()
        assert body["error"] == "invalid_audience"
        assert "expected" in body
        assert "received" in body
