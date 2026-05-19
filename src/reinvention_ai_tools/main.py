"""
FastAPI application entry point
"""

import asyncio
import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from reinvention_ai_tools.backend.api_endpoints import artifacts, lineage, admin, events
from reinvention_ai_tools.backend.services.keycloak_auth import (
    AuthenticationError,
    decode_token,
    is_auth_enabled,
    validate_audience,
    validate_roles,
)
from reinvention_ai_tools.config import settings
from reinvention_ai_tools.backend.db_operations.database import engine, Base
from reinvention_ai_tools.backend.data_models.artifact import Artifact, ArtifactVersion
from reinvention_ai_tools.backend.data_models.lineage import (
    LineageRecord,
    LineageGraphEdge,
    LineageIntegrityCheck,
)
from reinvention_ai_tools.backend.data_models.tenant import TenantSettings
from reinvention_ai_tools.backend.data_models.admin import ToolsRegistry

# Paths that bypass JWT authentication
_PUBLIC_PATHS = {"/health", "/health/ready", "/docs", "/redoc", "/openapi.json"}


async def init_db():
    try:
        print(f"Attempting to connect to database: {settings.DATABASE_URL.split('@')[-1]}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        print("Database connection successful and tables created/verified.")
    except Exception as e:
        print(f"Database connection failed: {str(e)}")
        raise


class JWTAuthMiddleware(BaseHTTPMiddleware):
    """Middleware that authenticates every request via Keycloak JWT.

    Skips authentication for public paths (health, docs) and OPTIONS requests.
    When BACKEND_AUTH_ENABLED is False, sets an anonymous placeholder.
    On success, stores the decoded payload in request.state.user.
    """

    async def dispatch(self, request: Request, call_next):
        # Skip CORS preflight
        if request.method == "OPTIONS":
            return await call_next(request)

        # Skip public/health endpoints
        if request.url.path in _PUBLIC_PATHS:
            return await call_next(request)

        # Auth disabled → anonymous placeholder
        if not is_auth_enabled():
            request.state.user = {"sub": "anonymous", "auth_disabled": True}
            return await call_next(request)

        # Extract Bearer token — accept any casing of the scheme (RFC 7235 is case-insensitive)
        auth_header = request.headers.get("authorization", "")
        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return JSONResponse(
                status_code=401,
                content={"error": "unauthorized", "message": "Missing or invalid Authorization header"},
            )

        token = parts[1]
        try:
            payload = await asyncio.to_thread(decode_token, token)
            validate_audience(payload)
            validate_roles(payload, settings.BACKEND_REQUIRED_ROLES)
        except AuthenticationError as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

        request.state.user = payload
        return await call_next(request)


app = FastAPI(
    title="Tools API",
    version="1.0.0",
    description="Multi-tenant MCP Tool Execution Platform",
    docs_url="/docs",
    redoc_url="/redoc",
    root_path=os.getenv("ROOT_PATH", ""),
    swagger_ui_init_oauth={},
    openapi_tags=None,
)

from fastapi.openapi.utils import get_openapi

def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    openapi_schema["components"]["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        }
    }
    openapi_schema["security"] = [{"BearerAuth": []}]
    for path, path_item in openapi_schema.get("paths", {}).items():
        if path in _PUBLIC_PATHS:
            for operation in path_item.values():
                if isinstance(operation, dict):
                    operation["security"] = []
    app.openapi_schema = openapi_schema
    return openapi_schema

app.openapi = custom_openapi

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# JWT auth middleware — runs on every request (except public paths)
app.add_middleware(JWTAuthMiddleware)


# Include routers
app.include_router(artifacts.router, prefix="/v1/artifacts", tags=["Artifacts"])
app.include_router(lineage.router, prefix="/v1/lineage", tags=["Lineage"])
app.include_router(admin.router, prefix="/v1/admin", tags=["Admin"])
# app.include_router(mcp.router, prefix="/v1/mcp", tags=["MCP"])
# app.include_router(events.router, prefix="/v1/events", tags=["Events"])


@app.on_event("startup")
async def on_startup():
    await init_db()

@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {"status": "healthy", "region": settings.REGION}


@app.get("/health/ready")
async def readiness_check():
    """Readiness check endpoint"""
    return {
        "status": "ready",
        "dependencies": {
            "database": True,
            "redis": True,
            "s3": True,
            "opa": True,
            "vault": True,
            "kafka": True,
        },
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)

