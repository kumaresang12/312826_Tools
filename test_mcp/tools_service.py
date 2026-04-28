"""Thin MCP client service for invoking tools over streamable HTTP."""

import json
import logging
from typing import Any

from fastapi import HTTPException, status
from langchain_mcp_adapters.client import MultiServerMCPClient


logger = logging.getLogger(__name__)


class ToolsService:
    """Invoke tools on a remote MCP server."""

    def __init__(
        self,
        server_url: str,
        server_name: str = "reinvention-ai-tools",
    ) -> None:
        """Store MCP server connection settings for later tool invocations."""
        self.server_url = server_url.rstrip("/")
        self.server_name = server_name

    def _build_client(
        self,
        headers: dict[str, str] | None = None,
    ) -> MultiServerMCPClient:
        """Create an MCP client configured for the target tools server."""
        client_config: dict[str, dict[str, Any]] = {
            self.server_name: {
                "transport": "streamable_http",
                "url": self.server_url,
            }
        }
        if headers:
            client_config[self.server_name]["headers"] = headers
        return MultiServerMCPClient(client_config)

    async def invoke_tool(
        self,
        tool_name: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Resolve a tool from the remote MCP server and invoke it with the provided payload."""
        try:
            mcp_client = self._build_client(headers=headers)
            tools = await mcp_client.get_tools(server_name=self.server_name)
            target_tool = next((tool for tool in tools if tool.name == tool_name), None)

            if target_tool is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Tool '{tool_name}' not found in MCP server '{self.server_name}'",
                )

            result = await target_tool.ainvoke(payload)
            return self._normalize_result(result)
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("MCP tool invocation failed")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to invoke MCP tool '{tool_name}': {exc}",
            ) from exc

    def _normalize_result(self, result: Any) -> dict[str, Any]:
        """Convert heterogeneous MCP tool responses into a JSON-serializable dictionary."""
        if isinstance(result, dict):
            return result
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
            except json.JSONDecodeError:
                return {"raw_response": result}
            return parsed if isinstance(parsed, dict) else {"raw_response": parsed}
        return {"raw_response": result}