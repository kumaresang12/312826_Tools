"""Keycloak JWT authentication for the FastAPI backend server.

Provides:
- JWT decoding with optional JWKS signature verification (RS256).
- Audience (``aud``) claim validation.
- Role extraction from ``resource_access.<client_id>.roles``.
- A reusable ``is_auth_enabled`` toggle for FastAPI dependencies.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

import jwt
import requests

from reinvention_ai_tools.config import settings

logger = logging.getLogger(__name__)

# ── Settings-driven configuration ───────────────────────────────────────────

KEYCLOAK_CLIENT_ID: str = settings.KEYCLOAK_CLIENT_ID
BACKEND_EXPECTED_AUDIENCE: str = settings.BACKEND_EXPECTED_AUDIENCE or settings.EXPECTED_AUDIENCE
KEYCLOAK_JWKS_URL: str = (
    settings.KEYCLOAK_JWKS_URL
    or f"{settings.KEYCLOAK_URL}/realms/{settings.REALM}/protocol/openid-connect/certs"
)
VERIFY_TOKEN_SIGNATURE: bool = settings.VERIFY_TOKEN_SIGNATURE
BACKEND_AUTH_ENABLED: bool = settings.BACKEND_AUTH_ENABLED

# ── JWKS key cache ──────────────────────────────────────────────────────────

_jwks_cache: Dict[str, Any] = {}
_jwks_cache_lock = threading.Lock()
_JWKS_CACHE_TTL = 300  # seconds


def _fetch_jwks() -> Dict[str, Any]:
    """Fetch and cache JWKS keys from Keycloak."""
    now = time.monotonic()
    with _jwks_cache_lock:
        if _jwks_cache.get("keys") and now - _jwks_cache.get("fetched_at", 0) < _JWKS_CACHE_TTL:
            return _jwks_cache

    try:
        resp = requests.get(KEYCLOAK_JWKS_URL, timeout=10)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.error("Failed to fetch JWKS from %s: %s", KEYCLOAK_JWKS_URL, exc)
        raise AuthenticationError(502, "network_error", "Unable to fetch JWKS from identity provider") from exc
    try:
        data = resp.json()
    except ValueError as exc:
        logger.error("Failed to decode JWKS JSON from %s: %s", KEYCLOAK_JWKS_URL, exc)
        raise AuthenticationError(502, "network_error", "Invalid JWKS payload from identity provider") from exc

    with _jwks_cache_lock:
        _jwks_cache["keys"] = data.get("keys", [])
        _jwks_cache["fetched_at"] = now
    return _jwks_cache


def _get_signing_key(token: str):
    """Return the RSA public key matching the token's ``kid`` header."""
    header = jwt.get_unverified_header(token)
    kid = header.get("kid")
    jwks = _fetch_jwks()
    for key_data in jwks.get("keys", []):
        if key_data.get("kid") == kid:
            return jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(key_data))
    raise AuthenticationError(401, "unauthorized", "No matching JWKS key for token kid")


# ── Exceptions ──────────────────────────────────────────────────────────────

class AuthenticationError(Exception):
    """Raised when authentication fails."""

    def __init__(self, status_code: int, error: str, message: str, **extra: Any) -> None:
        self.status_code = status_code
        self.error = error
        self.message = message
        self.extra = extra
        super().__init__(message)

    def to_dict(self) -> Dict[str, Any]:
        body: Dict[str, Any] = {"error": self.error, "message": self.message}
        body.update(self.extra)
        return body


# ── Token decoding ──────────────────────────────────────────────────────────

def decode_token(token: str) -> Dict[str, Any]:
    """Decode and optionally verify a JWT access token.

    When ``VERIFY_TOKEN_SIGNATURE`` is ``true``, the token's RS256 signature is
    verified using the JWKS endpoint; otherwise the token is decoded without
    verification (dev/sandbox mode).

    Raises ``AuthenticationError`` on failure.
    """
    try:
        if VERIFY_TOKEN_SIGNATURE:
            key = _get_signing_key(token)
            payload = jwt.decode(
                token,
                key=key,
                algorithms=["RS256"],
                audience=BACKEND_EXPECTED_AUDIENCE,
                options={"verify_exp": True},
            )
        else:
            payload = jwt.decode(
                token,
                options={
                    "verify_signature": False,
                    "verify_exp": False,
                    "verify_aud": False,
                },
            )
        return payload
    except jwt.InvalidAudienceError:
        raise AuthenticationError(
            403,
            "invalid_audience",
            "Token audience does not match expected audience",
        )
    except jwt.ExpiredSignatureError:
        raise AuthenticationError(401, "token_expired", "Access token has expired")
    except jwt.InvalidTokenError as exc:
        raise AuthenticationError(401, "unauthorized", f"Invalid token: {exc}")


# ── Audience validation ─────────────────────────────────────────────────────

def validate_audience(payload: Dict[str, Any]) -> None:
    """Ensure the token's ``aud`` claim contains ``BACKEND_EXPECTED_AUDIENCE``.

    Raises ``AuthenticationError`` (403) when the audience does not match.
    """
    aud = payload.get("aud", [])
    if isinstance(aud, str):
        aud = [aud]
    if BACKEND_EXPECTED_AUDIENCE and BACKEND_EXPECTED_AUDIENCE not in aud:
        raise AuthenticationError(
            403,
            "invalid_audience",
            "Token audience does not match expected audience",
            expected=BACKEND_EXPECTED_AUDIENCE,
            received=aud,
        )


# ── Role extraction / validation ────────────────────────────────────────────

def extract_roles(payload: Dict[str, Any], client_id: Optional[str] = None) -> List[str]:
    """Extract client-level roles from ``resource_access.<client_id>.roles``."""
    cid = client_id or KEYCLOAK_CLIENT_ID
    return (
        payload
        .get("resource_access", {})
        .get(cid, {})
        .get("roles", [])
    )


def validate_roles(payload: Dict[str, Any], required_roles: Sequence[str]) -> None:
    """Ensure the token carries **at least one** of ``required_roles``.

    Raises ``AuthenticationError`` (403) when the check fails.
    """
    if not required_roles:
        return
    user_roles = extract_roles(payload)
    if not any(r in user_roles for r in required_roles):
        raise AuthenticationError(
            403,
            "forbidden",
            "Missing required role",
        )


# ── High-level helpers ───────────────────────────────────────────────────────

def is_auth_enabled() -> bool:
    """Return whether backend authentication is enabled."""
    return BACKEND_AUTH_ENABLED
