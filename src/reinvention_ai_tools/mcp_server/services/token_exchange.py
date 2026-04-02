"""On-Behalf-Of (OBO) token exchange via Keycloak.

Exchanges a caller's access token for a new token scoped to a different
audience using the ``urn:ietf:params:oauth:grant-type:token-exchange`` grant.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import requests

from reinvention_ai_tools.config import settings
from .auth import AuthenticationError

logger = logging.getLogger(__name__)

# ── Settings-driven configuration ───────────────────────────────────────────

_TOKEN_ENDPOINT = (
    f"{settings.KEYCLOAK_URL}/realms/{settings.REALM}/protocol/openid-connect/token"
)


def exchange_token(subject_token: str, target_audience: Optional[str] = None) -> str:
    """Exchange *subject_token* for a new token scoped to *target_audience*.

    Uses the Keycloak **Token Exchange** grant
    (``urn:ietf:params:oauth:grant-type:token-exchange``).

    Returns the new ``access_token`` string.

    Raises ``AuthenticationError`` on failure so callers get a structured error.
    """
    payload: Dict[str, str] = {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "client_id": settings.KEYCLOAK_CLIENT_ID,
        "subject_token": subject_token,
        "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
        "requested_token_type": "urn:ietf:params:oauth:token-type:access_token",
    }
    if settings.KEYCLOAK_CLIENT_SECRET:
        payload["client_secret"] = settings.KEYCLOAK_CLIENT_SECRET

    if target_audience:
        payload["audience"] = target_audience

    try:
        resp = requests.post(_TOKEN_ENDPOINT, data=payload, timeout=15)
    except requests.ConnectionError as exc:
        raise AuthenticationError(
            502, "network_error", f"Cannot reach Keycloak: {exc}"
        )
    except requests.Timeout:
        raise AuthenticationError(
            502, "network_error", "Keycloak token exchange timed out"
        )

    if not resp.ok:
        raise AuthenticationError(
            502,
            "token_exchange_failed",
            "Keycloak returned an error during token exchange",
            keycloak_status_code=resp.status_code,
            response=resp.text,
        )
    try:
        data: Dict[str, Any] = resp.json()
    except ValueError as exc:
        raise AuthenticationError(
            502,
            "token_exchange_failed",
            "Keycloak returned invalid JSON during token exchange",
            keycloak_status_code=resp.status_code,
            response=resp.text,
        ) from exc
    access_token = data.get("access_token")
    if not access_token:
        raise AuthenticationError(
            502,
            "token_exchange_failed",
            "Keycloak response missing access_token",
            keycloak_status_code=resp.status_code,
            response=resp.text,
        )

    logger.info("OBO token exchange succeeded for audience=%s", target_audience)
    return access_token
