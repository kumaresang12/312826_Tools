"""Keycloak OBO token authentication for the MCP server.

Provides:
- JWT decoding with optional JWKS signature verification.
- Audience (``aud``) claim validation.
- Role extraction from ``resource_access.<client_id>.roles``.
- A reusable ``authenticate_request`` helper that can be called from
  tool wrappers or ASGI middleware to enforce auth *before* idempotency.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

import jwt
import requests
import contextvars

from reinvention_ai_tools.config import settings

logger = logging.getLogger(__name__)

# ── Settings-driven configuration ───────────────────────────────────────────

KEYCLOAK_CLIENT_ID: str = settings.KEYCLOAK_CLIENT_ID
EXPECTED_AUDIENCE: str = settings.EXPECTED_AUDIENCE
KEYCLOAK_JWKS_URL: str = (
    settings.KEYCLOAK_JWKS_URL
    or f"{settings.KEYCLOAK_URL}/realms/{settings.REALM}/protocol/openid-connect/certs"
)
VERIFY_TOKEN_SIGNATURE: bool = settings.VERIFY_TOKEN_SIGNATURE
MCP_AUTH_ENABLED: bool = settings.MCP_AUTH_ENABLED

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
        # Surface as an AuthenticationError so middleware can return a structured response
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


def _get_signing_key(token: str) -> jwt.algorithms.RSAAlgorithm:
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
                audience=EXPECTED_AUDIENCE,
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
    except jwt.ExpiredSignatureError:
        raise AuthenticationError(401, "token_expired", "Access token has expired")
    except jwt.InvalidTokenError as exc:
        raise AuthenticationError(401, "unauthorized", f"Invalid token: {exc}")


# ── Audience validation ─────────────────────────────────────────────────────

def validate_audience(payload: Dict[str, Any]) -> None:
    """Ensure the token's ``aud`` claim contains ``EXPECTED_AUDIENCE``.

    Raises ``AuthenticationError`` (403) when the audience does not match.
    """
    aud = payload.get("aud", [])
    if isinstance(aud, str):
        aud = [aud]
    if EXPECTED_AUDIENCE not in aud:
        raise AuthenticationError(
            403,
            "invalid_audience",
            "Token audience does not match expected audience",
            expected=EXPECTED_AUDIENCE,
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


# ── High-level authenticate helper ──────────────────────────────────────────

def is_auth_enabled() -> bool:
    """Return whether MCP authentication is enabled."""
    return MCP_AUTH_ENABLED


def authenticate_request(
    authorization_header: Optional[str],
    required_roles: Sequence[str] = (),
) -> Dict[str, Any]:
    """Full authentication pipeline: extract → decode → audience → roles.

    Returns the decoded token payload on success.
    When ``MCP_AUTH_ENABLED`` is False, returns a placeholder payload without validation.
    Raises ``AuthenticationError`` on any failure (when auth is enabled).
    """
    # If auth is disabled, return a placeholder payload
    if not MCP_AUTH_ENABLED:
        # Still attempt to decode the JWT (without validation) to extract
        # user claims for downstream enrichment (e.g. notifications).
        if authorization_header:
            parts = authorization_header.split()
            if len(parts) == 2 and parts[0].lower() == "bearer":
                try:
                    payload = jwt.decode(
                        parts[1],
                        options={
                            "verify_signature": False,
                            "verify_exp": False,
                            "verify_aud": False,
                        },
                    )
                    payload["auth_disabled"] = True
                    return payload
                except Exception:
                    pass  # Fall through to anonymous placeholder
        return {"sub": "anonymous", "auth_disabled": True}

    if not authorization_header:
        raise AuthenticationError(
            401, "unauthorized", "Missing or invalid Authorization header"
        )

    parts = authorization_header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AuthenticationError(
            401, "unauthorized", "Missing or invalid Authorization header"
        )

    token = parts[1]
    payload = decode_token(token)
    validate_audience(payload)
    validate_roles(payload, required_roles)
    return payload


# ── ASGI context variable for auth user ─────────────────────────────────────
# When auth middleware runs, it stores the decoded payload here so downstream
# tool code can access it via ``get_auth_user()``.


_auth_user_var: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    "auth_user", default=None
)
_auth_token_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "auth_token", default=None
)


def set_auth_context(payload: Dict[str, Any], raw_token: str) -> None:
    _auth_user_var.set(payload)
    _auth_token_var.set(raw_token)


def get_auth_user() -> Optional[Dict[str, Any]]:
    return _auth_user_var.get()


def get_auth_token() -> Optional[str]:
    return _auth_token_var.get()
