"""Minimal FastAPI app for triggering remote MCP tools."""

import os
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from mcp_client.auth import (
    AUTH_REQUIRED,
    exchange_token_for_tools_audience,
    extract_bearer_token,
)
from mcp_client.tools_service import ToolsService


DEFAULT_SERVER_NAME = os.getenv("TOOLS_MCP_SERVER_NAME", "reinvention-ai-tools")
DEFAULT_SERVER_URL = os.getenv("TOOLS_MCP_URL", "").strip()

app = FastAPI(title="MCP Client", version="0.1.0")


class InvokeToolRequest(BaseModel):
    """Request body for a direct MCP tool invocation."""

    tool_name: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    mcp_url: str | None = None
    server_name: str = DEFAULT_SERVER_NAME
    headers: dict[str, str] = Field(default_factory=dict)
    skip_token_exchange: bool = False


class InvokeToolResponse(BaseModel):
    """Normalized API response returned after a tool invocation."""

    tool_name: str
    server_name: str
    result: dict[str, Any]


def _resolve_server_url(request: InvokeToolRequest) -> str:
    """Pick the target MCP URL from the request first, then from the environment."""
    server_url = (request.mcp_url or DEFAULT_SERVER_URL).strip()
    if not server_url:
        raise HTTPException(
            status_code=400,
            detail="mcp_url is required when TOOLS_MCP_URL is not set",
        )
    return server_url


@app.get("/health")
async def healthcheck() -> dict[str, str]:
    """Return a basic liveness response for the MCP client service."""
    return {"status": "ok"}


@app.post("/invoke", response_model=InvokeToolResponse)
async def invoke_tool(
    request: InvokeToolRequest,
    authorization: str | None = Header(default=None),
) -> InvokeToolResponse:
    """Invoke a named MCP tool by forwarding payload and auth to the target MCP server."""
    service = ToolsService(
        server_url=_resolve_server_url(request),
        server_name=request.server_name,
    )

    outbound_headers = {k.lower(): v for k, v in (request.headers or {}).items()}
    bearer_token = extract_bearer_token(authorization)

    if bearer_token and not request.skip_token_exchange:
        exchanged_token = await exchange_token_for_tools_audience(bearer_token)
        outbound_headers["authorization"] = f"Bearer {exchanged_token}"
    elif bearer_token:
        outbound_headers["authorization"] = f"Bearer {bearer_token}"
    elif AUTH_REQUIRED and "authorization" not in outbound_headers:
        raise HTTPException(
            status_code=401,
            detail="Authorization header is required",
        )

    result = await service.invoke_tool(
        tool_name=request.tool_name,
        payload=request.payload,
        headers=outbound_headers or None,
    )
    return InvokeToolResponse(
        tool_name=request.tool_name,
        server_name=request.server_name,
        result=result,
    )