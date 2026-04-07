"""
Authentication service — FastAPI dependencies for JWT auth.

Uses direct Keycloak JWT validation via keycloak_auth module.
Tenant existence is validated against the tenant_settings table here
so that every endpoint gets the check automatically — no per-service wiring needed.
"""

from typing import Optional
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinvention_ai_tools.backend.data_models.tenant import TenantSettings
from reinvention_ai_tools.backend.db_operations.database import get_db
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


async def _validate_tenant_exists(tenant_id: str, db: AsyncSession) -> None:
    """Verify that tenant_id exists in the tenant_settings table.

    Raises HTTPException(403) when the tenant is not registered.
    """
    result = await db.execute(
        select(TenantSettings.tenant_id).where(TenantSettings.tenant_id == tenant_id)
    )
    if result.scalars().first() is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "invalid_tenant",
                "message": f"Tenant '{tenant_id}' is not registered",
            },
        )


async def get_current_tenant(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> str:
    """
    Extract and validate JWT token, return tenant_id.

    Pipeline:
    1. Decode JWT → validate audience → validate roles
    2. Extract tenant_id from JWT claim
    3. Validate tenant exists in tenant_settings table

    When BACKEND_AUTH_ENABLED is False, returns a placeholder tenant_id ("acme").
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
        tenant_id = extract_tenant_id(payload)
    except AuthenticationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.to_dict())

    await _validate_tenant_exists(tenant_id, db)
    return tenant_id


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: AsyncSession = Depends(get_db),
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
        tenant_id = extract_tenant_id(payload)
    except AuthenticationError as e:
        raise HTTPException(status_code=e.status_code, detail=e.to_dict())

    await _validate_tenant_exists(tenant_id, db)
    return payload


