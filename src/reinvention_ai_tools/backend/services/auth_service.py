"""
Authentication service
"""

from typing import Optional
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from reinvention_ai_tools.backend.integration.security_spine.security_spine_client import SecuritySpineClient

security = HTTPBearer()
security_spine_client = SecuritySpineClient()


async def get_current_tenant(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> str:
    """
    Extract and validate JWT token, return tenant_id.
    This is a FastAPI dependency for authentication.
    """
    token = credentials.credentials
    
    try:
        token_data = await security_spine_client.validate_token(token)
        
        if not token_data or not token_data.get("tenant_id"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token"
            )
        
        return token_data["tenant_id"]
    
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Authentication failed: {str(e)}"
        )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> dict:
    """
    Extract and validate JWT token, return full user context.
    """
    token = credentials.credentials
    
    try:
        token_data = await security_spine_client.validate_token(token)
        
        if not token_data:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token"
            )
        
        return token_data
    
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Authentication failed: {str(e)}"
        )

