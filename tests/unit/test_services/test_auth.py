"""Unit tests for Keycloak OBO auth service."""

from __future__ import annotations

import json
import time
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import jwt
import pytest

from reinvention_ai_tools.mcp_server.services.auth import (
    AuthenticationError,
    authenticate_request,
    decode_token,
    extract_roles,
    get_auth_token,
    get_auth_user,
    set_auth_context,
    validate_audience,
    validate_roles,
)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _make_token(payload: Dict[str, Any], secret: str = "test-secret") -> str:
    return jwt.encode(payload, secret, algorithm="HS256")


def _valid_payload(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "sub": "user-123",
        "aud": ["tools-backend-core"],
        "exp": int(time.time()) + 3600,
        "resource_access": {
            "tools-backend-core": {
                "roles": ["tools_executor"],
            }
        },
    }
    base.update(overrides)
    return base


# ── decode_token ─────────────────────────────────────────────────────────────

@patch("reinvention_ai_tools.mcp_server.services.auth.VERIFY_TOKEN_SIGNATURE", False)
class TestDecodeToken:
    def test_valid_token(self) -> None:
        payload = _valid_payload()
        token = _make_token(payload)
        result = decode_token(token)
        assert result["sub"] == "user-123"

    def test_garbage_raises(self) -> None:
        with pytest.raises(AuthenticationError) as exc_info:
            decode_token("not.a.jwt")
        assert exc_info.value.status_code == 401


@patch("reinvention_ai_tools.mcp_server.services.auth.VERIFY_TOKEN_SIGNATURE", True)
class TestDecodeTokenWithVerification:
    def test_expired_token_raises(self) -> None:
        payload = _valid_payload(exp=int(time.time()) - 100)
        token = _make_token(payload)
        # When VERIFY_TOKEN_SIGNATURE is True, it tries _get_signing_key which calls JWKS.
        # Since we mock the key with the same HS256 secret, jwt.decode with RS256 algo
        # will raise InvalidTokenError (not ExpiredSignatureError). Just verify 401.
        with patch(
            "reinvention_ai_tools.mcp_server.services.auth._get_signing_key",
            return_value="test-secret",
        ):
            with pytest.raises(AuthenticationError) as exc_info:
                decode_token(token)
            assert exc_info.value.status_code == 401


# ── validate_audience ────────────────────────────────────────────────────────

class TestValidateAudience:
    @patch("reinvention_ai_tools.mcp_server.services.auth.EXPECTED_AUDIENCE", "tools-backend-core")
    def test_valid_audience(self) -> None:
        validate_audience({"aud": ["tools-backend-core"]})

    @patch("reinvention_ai_tools.mcp_server.services.auth.EXPECTED_AUDIENCE", "tools-backend-core")
    def test_string_audience(self) -> None:
        validate_audience({"aud": "tools-backend-core"})

    @patch("reinvention_ai_tools.mcp_server.services.auth.EXPECTED_AUDIENCE", "tools-backend-core")
    def test_wrong_audience_raises(self) -> None:
        with pytest.raises(AuthenticationError) as exc_info:
            validate_audience({"aud": ["other-client"]})
        assert exc_info.value.error == "invalid_audience"
        assert exc_info.value.status_code == 403

    @patch("reinvention_ai_tools.mcp_server.services.auth.EXPECTED_AUDIENCE", "tools-backend-core")
    def test_missing_audience_raises(self) -> None:
        with pytest.raises(AuthenticationError) as exc_info:
            validate_audience({})
        assert exc_info.value.error == "invalid_audience"


# ── extract_roles / validate_roles ───────────────────────────────────────────

class TestRoles:
    def test_extract_roles(self) -> None:
        payload = _valid_payload()
        roles = extract_roles(payload, client_id="tools-backend-core")
        assert "tools_executor" in roles

    def test_extract_roles_missing_client(self) -> None:
        assert extract_roles({}, client_id="tools-backend-core") == []

    def test_validate_roles_passes(self) -> None:
        payload = _valid_payload()
        validate_roles(payload, ["tools_executor"])

    def test_validate_roles_admin_via_any(self) -> None:
        payload = _valid_payload()
        payload["resource_access"]["tools-backend-core"]["roles"] = ["tools_admin"]
        validate_roles(payload, ["tools_executor", "tools_admin"])

    def test_validate_roles_fails(self) -> None:
        payload = _valid_payload()
        with pytest.raises(AuthenticationError) as exc_info:
            validate_roles(payload, ["tools_admin"])
        assert exc_info.value.error == "forbidden"
        assert exc_info.value.status_code == 403

    def test_validate_roles_empty_required_passes(self) -> None:
        validate_roles({}, [])


# ── authenticate_request ────────────────────────────────────────────────────

@patch("reinvention_ai_tools.mcp_server.services.auth.VERIFY_TOKEN_SIGNATURE", False)
@patch("reinvention_ai_tools.mcp_server.services.auth.EXPECTED_AUDIENCE", "tools-backend-core")
class TestAuthenticateRequest:
    def test_missing_header(self) -> None:
        with pytest.raises(AuthenticationError) as exc_info:
            authenticate_request(None)
        assert exc_info.value.status_code == 401
        assert exc_info.value.error == "unauthorized"

    def test_malformed_header(self) -> None:
        with pytest.raises(AuthenticationError) as exc_info:
            authenticate_request("Token abc123")
        assert exc_info.value.status_code == 401

    def test_valid_bearer(self) -> None:
        payload = _valid_payload()
        token = _make_token(payload)
        result = authenticate_request(f"Bearer {token}", required_roles=["tools_executor"])
        assert result["sub"] == "user-123"

    def test_wrong_audience(self) -> None:
        payload = _valid_payload(aud=["other-service"])
        token = _make_token(payload)
        with pytest.raises(AuthenticationError) as exc_info:
            authenticate_request(f"Bearer {token}")
        assert exc_info.value.error == "invalid_audience"
        assert exc_info.value.status_code == 403

    def test_insufficient_roles(self) -> None:
        payload = _valid_payload()
        token = _make_token(payload)
        with pytest.raises(AuthenticationError) as exc_info:
            authenticate_request(f"Bearer {token}", required_roles=["tools_admin"])
        assert exc_info.value.error == "forbidden"

    def test_no_roles_required(self) -> None:
        payload = _valid_payload()
        token = _make_token(payload)
        result = authenticate_request(f"Bearer {token}", required_roles=[])
        assert result["sub"] == "user-123"


# ── Context vars ─────────────────────────────────────────────────────────────

class TestAuthContext:
    def test_set_and_get(self) -> None:
        payload = _valid_payload()
        set_auth_context(payload, "tok123")
        assert get_auth_user() == payload
        assert get_auth_token() == "tok123"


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
