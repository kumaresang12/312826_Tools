"""
Authentication service — FastAPI dependency for accessing the authenticated user.

JWT validation is handled by JWTAuthMiddleware in main.py, which runs
on every request and stores the decoded payload in request.state.user.
This module provides a lightweight dependency to access that payload.
"""

from fastapi import Request


async def get_current_user(request: Request) -> dict:
    """Return the authenticated user payload from request.state.

    The JWTAuthMiddleware in main.py guarantees that request.state.user
    is populated before any endpoint runs. This dependency simply reads it.
    """
    return request.state.user


async def get_current_tenant(request: Request) -> str:
    """Extract tenant_id from the authenticated user payload.

    Falls back to 'default' when auth is disabled (anonymous mode).
    """
    user = request.state.user
    return user.get("tenant_id") or user.get("tenantId") or "default"


