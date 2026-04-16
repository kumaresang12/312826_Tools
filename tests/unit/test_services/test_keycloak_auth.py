"""Unit tests for backend Keycloak JWT authentication."""

from __future__ import annotations

import time
from typing import Any, Dict
from unittest.mock import patch

import jwt
import pytest

from reinvention_ai_tools.backend.services.keycloak_auth import (
    AuthenticationError,
    decode_token,
    extract_roles,
    validate_audience,
    validate_roles,
)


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


# ── decode_token ─────────────────────────────────────────────────────────────

@patch("reinvention_ai_tools.backend.services.keycloak_auth.VERIFY_TOKEN_SIGNATURE", False)
class TestDecodeToken:
    def test_valid_token(self) -> None:
        payload = _valid_payload()
        token = _make_token(payload)
        result = decode_token(token)
        assert result["sub"] == "user-123"
        assert result["tenant_id"] == "acme"

    def test_garbage_raises(self) -> None:
        with pytest.raises(AuthenticationError) as exc_info:
            decode_token("not.a.jwt")
        assert exc_info.value.status_code == 401


@patch("reinvention_ai_tools.backend.services.keycloak_auth.VERIFY_TOKEN_SIGNATURE", True)
class TestDecodeTokenWithVerification:
    def test_expired_token_raises(self) -> None:
        payload = _valid_payload(exp=int(time.time()) - 100)
        token = _make_token(payload)
        with patch(
            "reinvention_ai_tools.backend.services.keycloak_auth._get_signing_key",
            return_value="test-secret",
        ):
            with pytest.raises(AuthenticationError) as exc_info:
                decode_token(token)
            assert exc_info.value.status_code == 401


# ── validate_audience ────────────────────────────────────────────────────────

class TestValidateAudience:
    @patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_EXPECTED_AUDIENCE", "tools-backend-api")
    def test_valid_audience(self) -> None:
        validate_audience({"aud": ["tools-backend-api"]})

    @patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_EXPECTED_AUDIENCE", "tools-backend-api")
    def test_string_audience(self) -> None:
        validate_audience({"aud": "tools-backend-api"})

    @patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_EXPECTED_AUDIENCE", "tools-backend-api")
    def test_wrong_audience_raises(self) -> None:
        with pytest.raises(AuthenticationError) as exc_info:
            validate_audience({"aud": ["other-client"]})
        assert exc_info.value.error == "invalid_audience"
        assert exc_info.value.status_code == 403

    @patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_EXPECTED_AUDIENCE", "tools-backend-api")
    def test_missing_audience_raises(self) -> None:
        with pytest.raises(AuthenticationError) as exc_info:
            validate_audience({})
        assert exc_info.value.error == "invalid_audience"

    @patch("reinvention_ai_tools.backend.services.keycloak_auth.BACKEND_EXPECTED_AUDIENCE", "")
    def test_empty_expected_audience_skips_validation(self) -> None:
        # When no audience is configured, validation should pass
        validate_audience({"aud": ["anything"]})
        validate_audience({})


# ── extract_roles / validate_roles ───────────────────────────────────────────

class TestRoles:
    @patch("reinvention_ai_tools.backend.services.keycloak_auth.KEYCLOAK_CLIENT_ID", "tools-backend-api")
    def test_extract_roles(self) -> None:
        payload = _valid_payload()
        roles = extract_roles(payload, client_id="tools-backend-api")
        assert "tools_executor" in roles

    def test_extract_roles_missing_client(self) -> None:
        assert extract_roles({}, client_id="tools-backend-api") == []

    @patch("reinvention_ai_tools.backend.services.keycloak_auth.KEYCLOAK_CLIENT_ID", "tools-backend-api")
    def test_validate_roles_passes(self) -> None:
        payload = _valid_payload()
        validate_roles(payload, ["tools_executor"])

    @patch("reinvention_ai_tools.backend.services.keycloak_auth.KEYCLOAK_CLIENT_ID", "tools-backend-api")
    def test_validate_roles_admin_via_any(self) -> None:
        payload = _valid_payload()
        payload["resource_access"]["tools-backend-api"]["roles"] = ["tools_admin"]
        validate_roles(payload, ["tools_executor", "tools_admin"])

    @patch("reinvention_ai_tools.backend.services.keycloak_auth.KEYCLOAK_CLIENT_ID", "tools-backend-api")
    def test_validate_roles_fails(self) -> None:
        payload = _valid_payload()
        with pytest.raises(AuthenticationError) as exc_info:
            validate_roles(payload, ["tools_admin"])
        assert exc_info.value.error == "forbidden"
        assert exc_info.value.status_code == 403

    def test_validate_roles_empty_required_passes(self) -> None:
        validate_roles({}, [])


# ── AuthenticationError ─────────────────────────────────────────────────────

class TestAuthenticationError:
    def test_to_dict_basic(self) -> None:
        err = AuthenticationError(401, "unauthorized", "bad token")
        d = err.to_dict()
        assert d == {"error": "unauthorized", "message": "bad token"}

    def test_to_dict_extra(self) -> None:
        err = AuthenticationError(
            403, "invalid_audience", "bad aud", expected="x", received=["y"]
        )
        d = err.to_dict()
        assert d["expected"] == "x"
        assert d["received"] == ["y"]

    def test_str(self) -> None:
        err = AuthenticationError(401, "unauthorized", "bad token")
        assert str(err) == "bad token"
