"""
Integration tests for PolicyDecisionMiddleware.

These tests verify allow / deny / unreachable behavior of the policy
decision middleware without making real network calls.  Every test that
exercises the middleware patches:

  1.  ``reinvention_ai_tools.main.settings.POLICY_ENFORCEMENT_ENABLED``
      to ``True`` so the middleware actually runs the external check.
  2.  ``reinvention_ai_tools.main.httpx.AsyncClient`` so that POST
      requests to the policy service never leave the process.
  3.  ``reinvention_ai_tools.main.is_auth_enabled`` to ``False`` so the
      JWT middleware doesn't interfere with policy-specific assertions.
  4.  ``reinvention_ai_tools.main.init_db`` to skip the real DB startup.

Run with:
    $env:PYTHONPATH = "src"
    python -m pytest tests/integration/test_api/test_policy_middleware.py -v
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from reinvention_ai_tools.main import app, _PUBLIC_PATHS


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_policy_response(decision: str, status_code: int = 200) -> MagicMock:
    """Build a mock httpx.Response that the policy service would return."""
    mock_response = MagicMock(spec=httpx.Response)
    mock_response.status_code = status_code
    mock_response.json.return_value = {"result": {"decision": decision}}
    # raise_for_status() should be a no-op for 2xx
    mock_response.raise_for_status = MagicMock()
    return mock_response


def _make_http_status_error(status_code: int) -> httpx.HTTPStatusError:
    """Build an httpx.HTTPStatusError with the given upstream status code."""
    mock_response = MagicMock(spec=httpx.Response)
    mock_response.status_code = status_code
    return httpx.HTTPStatusError(
        message=f"upstream {status_code}",
        request=MagicMock(spec=httpx.Request),
        response=mock_response,
    )


def _patch_policy_http(mock_response: Any):
    """
    Return a context manager that replaces ``httpx.AsyncClient`` so that any
    ``POST`` call returns *mock_response* without a real network call.
    """
    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_response)

    mock_async_client_cls = MagicMock()
    # Support ``async with httpx.AsyncClient(...) as client:``
    mock_async_client_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
    mock_async_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

    return patch("reinvention_ai_tools.main.httpx.AsyncClient", mock_async_client_cls)


def _patch_policy_exception(exc: Exception):
    """Return a context manager that makes ``client.post`` raise *exc*."""
    mock_client = AsyncMock()
    mock_client.post = AsyncMock(side_effect=exc)

    mock_async_client_cls = MagicMock()
    mock_async_client_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
    mock_async_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

    return patch("reinvention_ai_tools.main.httpx.AsyncClient", mock_async_client_cls)


# ---------------------------------------------------------------------------
# Shared patches applied to every test in this module
# ---------------------------------------------------------------------------

# Disable JWT middleware so we can isolate policy behavior
_PATCH_AUTH_DISABLED = patch("reinvention_ai_tools.main.is_auth_enabled", return_value=False)
# Disable real DB startup
_PATCH_INIT_DB = patch("reinvention_ai_tools.main.init_db", new_callable=AsyncMock)
# Enable policy enforcement
_PATCH_ENFORCEMENT_ON = patch("reinvention_ai_tools.main.settings.POLICY_ENFORCEMENT_ENABLED", True)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def client_enforcement_on():
    """
    TestClient with policy enforcement enabled but JWT auth disabled.
    The caller is responsible for patching ``httpx.AsyncClient``.
    """
    with _PATCH_AUTH_DISABLED, _PATCH_INIT_DB, _PATCH_ENFORCEMENT_ON:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c


# ---------------------------------------------------------------------------
# Public paths bypass the policy check entirely
# ---------------------------------------------------------------------------

class TestPublicPathsBypass:
    """Public paths must never reach the policy service."""

    def test_health_not_blocked_when_enforcement_on(self):
        """GET /health passes even when enforcement is on — no policy call needed."""
        # No httpx patch needed: if a real call were made it would fail
        with _PATCH_AUTH_DISABLED, _PATCH_INIT_DB, _PATCH_ENFORCEMENT_ON:
            with TestClient(app, raise_server_exceptions=False) as c:
                resp = c.get("/health")
        assert resp.status_code == 200

    def test_docs_not_blocked_when_enforcement_on(self):
        """GET /docs passes without a policy call."""
        with _PATCH_AUTH_DISABLED, _PATCH_INIT_DB, _PATCH_ENFORCEMENT_ON:
            with TestClient(app, raise_server_exceptions=False) as c:
                resp = c.get("/docs")
        assert resp.status_code == 200

    def test_openapi_json_not_blocked(self):
        with _PATCH_AUTH_DISABLED, _PATCH_INIT_DB, _PATCH_ENFORCEMENT_ON:
            with TestClient(app, raise_server_exceptions=False) as c:
                resp = c.get("/openapi.json")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Enforcement disabled → policy service is never called
# ---------------------------------------------------------------------------

class TestEnforcementDisabled:
    """When POLICY_ENFORCEMENT_ENABLED=False the service must not be called."""

    def test_non_public_request_passes_through(self):
        # No httpx patch; a real HTTP call would fail immediately
        with _PATCH_AUTH_DISABLED, _PATCH_INIT_DB:
            with patch("reinvention_ai_tools.main.settings.POLICY_ENFORCEMENT_ENABLED", False):
                with TestClient(app, raise_server_exceptions=False) as c:
                    resp = c.get("/v1/admin/tools")
        # Should reach the route layer (404/422/500 acceptable, NOT 403/503)
        assert resp.status_code not in (403, 503)


# ---------------------------------------------------------------------------
# Allow decision
# ---------------------------------------------------------------------------

class TestPolicyAllow:
    """Policy service returns decision==allow → request is forwarded."""

    def test_get_admin_tools_allowed(self, client_enforcement_on):
        allow_response = _make_policy_response("allow")
        with _patch_policy_http(allow_response):
            resp = client_enforcement_on.get("/v1/admin/tools")
        # Middleware passed through; route layer may return any code except 403/503
        assert resp.status_code not in (403, 503)

    def test_post_admin_tools_allowed(self, client_enforcement_on):
        allow_response = _make_policy_response("allow")
        with _patch_policy_http(allow_response):
            resp = client_enforcement_on.post(
                "/v1/admin/tools",
                json={
                    "tool_id": "tools.test.action",
                    "version": "1.0.0",
                    "input_schema": {},
                    "output_schema": {},
                    "error_schema": {},
                },
            )
        assert resp.status_code not in (403, 503)

    def test_policy_checked_once_per_request(self, client_enforcement_on):
        """Exactly one POST to the policy endpoint per inbound request."""
        allow_response = _make_policy_response("allow")

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=allow_response)
        mock_cls = MagicMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch("reinvention_ai_tools.main.httpx.AsyncClient", mock_cls):
            client_enforcement_on.get("/v1/admin/tools")

        mock_client.post.assert_called_once()

    def test_policy_request_contains_uri_and_verb(self, client_enforcement_on):
        """The payload sent to the policy service must include uri and verb."""
        allow_response = _make_policy_response("allow")

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=allow_response)
        mock_cls = MagicMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch("reinvention_ai_tools.main.httpx.AsyncClient", mock_cls):
            client_enforcement_on.get("/v1/admin/tools")

        call_kwargs = mock_client.post.call_args
        sent_payload = call_kwargs.kwargs.get("json") or call_kwargs.args[1]
        assert sent_payload["data"]["api"]["uri"] == "/v1/admin/tools"
        assert sent_payload["data"]["api"]["verb"] == "GET"


# ---------------------------------------------------------------------------
# Deny decision
# ---------------------------------------------------------------------------

class TestPolicyDeny:
    """Policy service returns decision!=allow → 403 Forbidden."""

    @pytest.mark.parametrize("decision", ["deny", "DENY", "unknown", ""])
    def test_non_allow_decision_returns_403(self, decision, client_enforcement_on):
        deny_response = _make_policy_response(decision)
        with _patch_policy_http(deny_response):
            resp = client_enforcement_on.get("/v1/admin/tools")
        assert resp.status_code == 403
        body = resp.json()
        assert body["error"] == "forbidden"
        assert "denied" in body["message"].lower() or "policy" in body["message"].lower()

    def test_deny_response_body_structure(self, client_enforcement_on):
        with _patch_policy_http(_make_policy_response("deny")):
            resp = client_enforcement_on.get("/v1/admin/tools")
        assert resp.status_code == 403
        body = resp.json()
        assert set(body.keys()) >= {"error", "message"}

    def test_deny_applies_to_post_requests(self, client_enforcement_on):
        with _patch_policy_http(_make_policy_response("deny")):
            resp = client_enforcement_on.post(
                "/v1/admin/tools",
                json={"tool_id": "tools.x.y", "version": "1.0.0",
                      "input_schema": {}, "output_schema": {}, "error_schema": {}},
            )
        assert resp.status_code == 403

    def test_missing_result_key_defaults_to_deny(self, client_enforcement_on):
        """If the policy response omits 'result', default is deny → 403."""
        mock_response = MagicMock(spec=httpx.Response)
        mock_response.status_code = 200
        mock_response.json.return_value = {}  # no 'result' key
        mock_response.raise_for_status = MagicMock()
        with _patch_policy_http(mock_response):
            resp = client_enforcement_on.get("/v1/admin/tools")
        assert resp.status_code == 403

    def test_missing_decision_key_defaults_to_deny(self, client_enforcement_on):
        """If 'result' exists but has no 'decision', default is deny → 403."""
        mock_response = MagicMock(spec=httpx.Response)
        mock_response.status_code = 200
        mock_response.json.return_value = {"result": {}}
        mock_response.raise_for_status = MagicMock()
        with _patch_policy_http(mock_response):
            resp = client_enforcement_on.get("/v1/admin/tools")
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Service unreachable / network errors → 503
# ---------------------------------------------------------------------------

class TestPolicyUnreachable:
    """When the policy service cannot be reached the API returns 503."""

    def test_connection_error_returns_503(self, client_enforcement_on):
        exc = httpx.ConnectError("Connection refused")
        with _patch_policy_exception(exc):
            resp = client_enforcement_on.get("/v1/admin/tools")
        assert resp.status_code == 503
        body = resp.json()
        assert body["error"] == "service_unavailable"

    def test_timeout_returns_503(self, client_enforcement_on):
        exc = httpx.ReadTimeout("timed out")
        with _patch_policy_exception(exc):
            resp = client_enforcement_on.get("/v1/admin/tools")
        assert resp.status_code == 503

    def test_generic_exception_returns_503(self, client_enforcement_on):
        with _patch_policy_exception(RuntimeError("unexpected")):
            resp = client_enforcement_on.get("/v1/admin/tools")
        assert resp.status_code == 503

    def test_unreachable_response_body_structure(self, client_enforcement_on):
        exc = httpx.ConnectError("down")
        with _patch_policy_exception(exc):
            resp = client_enforcement_on.get("/v1/admin/tools")
        body = resp.json()
        assert set(body.keys()) >= {"error", "message"}
        assert body["error"] == "service_unavailable"


# ---------------------------------------------------------------------------
# HTTP error responses from the policy service
# ---------------------------------------------------------------------------

class TestPolicyHTTPErrors:
    """Non-2xx responses from the policy service are mapped correctly."""

    @pytest.mark.parametrize("upstream_code", [500, 502, 503, 504])
    def test_5xx_upstream_returns_503(self, upstream_code, client_enforcement_on):
        exc = _make_http_status_error(upstream_code)
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(side_effect=exc)
        mock_cls = MagicMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        with patch("reinvention_ai_tools.main.httpx.AsyncClient", mock_cls):
            resp = client_enforcement_on.get("/v1/admin/tools")
        assert resp.status_code == 503
        assert resp.json()["error"] == "service_unavailable"

    def test_429_upstream_returns_503(self, client_enforcement_on):
        """Rate-limiting from the policy service → 503 (not 429)."""
        exc = _make_http_status_error(429)
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(side_effect=exc)
        mock_cls = MagicMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        with patch("reinvention_ai_tools.main.httpx.AsyncClient", mock_cls):
            resp = client_enforcement_on.get("/v1/admin/tools")
        assert resp.status_code == 503

    @pytest.mark.parametrize("upstream_code", [400, 401, 404])
    def test_4xx_non_429_propagates_status(self, upstream_code, client_enforcement_on):
        """4xx errors (except 429) are forwarded with the upstream status code."""
        exc = _make_http_status_error(upstream_code)
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(side_effect=exc)
        mock_cls = MagicMock()
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        with patch("reinvention_ai_tools.main.httpx.AsyncClient", mock_cls):
            resp = client_enforcement_on.get("/v1/admin/tools")
        assert resp.status_code == upstream_code
        assert resp.json()["error"] == "policy_service_error"


# ---------------------------------------------------------------------------
# OPTIONS pre-flight bypass
# ---------------------------------------------------------------------------

class TestOptionsRequestBypass:
    """CORS pre-flight OPTIONS requests bypass the policy check."""

    def test_options_not_blocked(self):
        # No httpx patch; a real call would fail if the middleware ran
        with _PATCH_AUTH_DISABLED, _PATCH_INIT_DB, _PATCH_ENFORCEMENT_ON:
            with TestClient(app, raise_server_exceptions=False) as c:
                resp = c.options("/v1/admin/tools")
        # OPTIONS may return 200 or 405 depending on CORS config, but never 403/503
        assert resp.status_code not in (403, 503)
