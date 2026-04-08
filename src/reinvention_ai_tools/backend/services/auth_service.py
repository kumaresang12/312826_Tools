"""
Authentication service — FastAPI dependencies for JWT auth.

Uses direct Keycloak JWT validation via keycloak_auth module.
Tenant_id is NOT in the JWT — it comes from request parameters and is
validated against the tenant_settings table by the service layer.
"""

from typing import Optional
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from reinvention_ai_tools.backend.services.keycloak_auth import (
    AuthenticationError,
    decode_token,
    is_auth_enabled,
    validate_audience,
    validate_roles,
)
from reinvention_ai_tools.config import settings

security = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> dict:
    """
    Extract and validate JWT token, return user context.

    Pipeline:
    1. Decode JWT → validate audience → validate roles

    When BACKEND_AUTH_ENABLED is False, returns an anonymous placeholder.
    """
    if not is_auth_enabled():
        return {"sub": "anonymous", "auth_disabled": True}

    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": "unauthorized", "message": "Missing Authorization header"},
        )

    token = credentials.credentials
    try:
        payload = decode_token(token)
        validate_audience(payload)
        validate_roles(payload, settings.BACKEND_REQUIRED_ROLES)
        return payload
    except AuthenticationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.to_dict())


