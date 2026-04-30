"""Authentication helpers for MCP client token forwarding and exchange."""

import os
from pathlib import Path

import httpx
from fastapi import HTTPException, status
from dotenv import load_dotenv


_ENV_PATH = Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=_ENV_PATH)


KEYCLOAK_URL = os.getenv("KEYCLOAK_URL", "").strip()
KEYCLOAK_REALM = os.getenv("REALM", "").strip()
KEYCLOAK_CLIENT_ID = os.getenv("KEYCLOAK_CLIENT_ID", "").strip()
KEYCLOAK_CLIENT_SECRET = os.getenv("KEYCLOAK_CLIENT_SECRET", "").strip()
TOOLS_AUDIENCE = os.getenv("TOOLS_AUDIENCE", "").strip()
TOKEN_EXCHANGE_TIMEOUT_SECONDS = float(os.getenv("TOKEN_EXCHANGE_TIMEOUT_SECONDS", "15").strip() or "15")
AUTH_REQUIRED = os.getenv("MCP_CLIENT_AUTH_REQUIRED", "false").strip().lower() in {
    "1",
    "true",
    "yes",
    "y",
    "on",
}


def extract_bearer_token(authorization_header: str | None) -> str | None:
    """Extract a bearer token from the Authorization header value."""
    if not authorization_header:
        return None
    value = authorization_header.strip()
    if not value:
        return None
    prefix = "bearer "
    if value.lower().startswith(prefix):
        token = value[len(prefix):].strip()
        return token or None
    return None


def _token_endpoint() -> str:
    """Build the Keycloak token endpoint URL from environment configuration."""
    if not KEYCLOAK_URL or not KEYCLOAK_REALM:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="KEYCLOAK_URL and REALM must be configured for token exchange",
        )
    return f"{KEYCLOAK_URL.rstrip('/')}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token"


async def exchange_token_for_tools_audience(subject_token: str) -> str:
    """Exchange an incoming token for a tools-audience token via Keycloak OBO flow."""
    if not subject_token or not subject_token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization bearer token is required",
        )
    if not KEYCLOAK_CLIENT_ID:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="KEYCLOAK_CLIENT_ID is not configured",
        )

    payload: dict[str, str] = {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "client_id": KEYCLOAK_CLIENT_ID,
        "subject_token": subject_token,
        "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
        "requested_token_type": "urn:ietf:params:oauth:token-type:access_token",
    }
    if KEYCLOAK_CLIENT_SECRET:
        payload["client_secret"] = KEYCLOAK_CLIENT_SECRET
    if TOOLS_AUDIENCE:
        payload["audience"] = TOOLS_AUDIENCE

    try:
        async with httpx.AsyncClient(timeout=TOKEN_EXCHANGE_TIMEOUT_SECONDS) as client:
            response = await client.post(_token_endpoint(), data=payload)
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Keycloak token exchange timed out",
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Keycloak token exchange failed: {exc}",
        ) from exc

    if not response.is_success:
        detail = f"Keycloak token exchange returned {response.status_code}"
        try:
            error_data = response.json()
            error_name = str(error_data.get("error") or "").strip()
            error_description = str(error_data.get("error_description") or "").strip()
            if error_name and error_description:
                detail = f"Keycloak token exchange failed: {error_name}: {error_description}"
            elif error_name:
                detail = f"Keycloak token exchange failed: {error_name}"
            elif error_description:
                detail = f"Keycloak token exchange failed: {error_description}"
        except ValueError:
            body = (response.text or "").strip()
            if body:
                detail = f"{detail}: {body[:300]}"

        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=detail,
        )

    data = response.json()
    exchanged_token = data.get("access_token")
    if not exchanged_token:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Keycloak token exchange response missing access_token",
        )
    return str(exchanged_token)