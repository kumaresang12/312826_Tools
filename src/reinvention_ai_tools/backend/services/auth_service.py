"""
Authentication service — FastAPI dependencies for JWT auth.

Uses direct Keycloak JWT validation via keycloak_auth module.
SecuritySpineClient interface preserved for future Security Spine migration.
"""

from typing import Optional
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from reinvention_ai_tools.backend.services.keycloak_auth import (
    AuthenticationError,
    authenticate_request,
    decode_token,
    extract_tenant_id,
    is_auth_enabled,
    validate_audience,
    validate_roles,
)
from reinvention_ai_tools.config import settings

security = HTTPBearer(auto_error=False)


async def get_current_tenant(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> str:
    """
    Extract and validate JWT token, return tenant_id.
    This is a FastAPI dependency for authentication.

    When BACKEND_AUTH_ENABLED is False, returns a placeholder tenant_id ("acme").
    Per ADR-005, tenant_id is ALWAYS extracted from the JWT — never from query params.
    """
    if not is_auth_enabled():
        return "acme"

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
        return extract_tenant_id(payload)
    except AuthenticationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.to_dict())


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> dict:
    """
    Extract and validate JWT token, return full user context.

    When BACKEND_AUTH_ENABLED is False, returns an anonymous placeholder.
    """
    if not is_auth_enabled():
        return {"sub": "anonymous", "tenant_id": "acme", "auth_disabled": True}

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


