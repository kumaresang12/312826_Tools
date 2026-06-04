"""Policy Decision Service client for MCP tool execution.

For every tool execution this module calls
``POST <POLICY_SERVICE_URL>/v1/policies/decide`` with a tool-scoped payload
and enforces the returned decision *before* any tool logic runs.

Skipped entirely when ``POLICY_ENFORCEMENT_ENABLED`` is ``False``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict

import httpx

from reinvention_ai_tools.config import settings
from .auth import get_auth_token

logger = logging.getLogger(__name__)


class PolicyDeniedError(Exception):
    """Raised when the policy decision service denies a tool execution."""

    def __init__(self, status_code: int, error: str, message: str) -> None:
        self.status_code = status_code
        self.error = error
        self.message = message
        super().__init__(message)

    def to_dict(self) -> Dict[str, Any]:
        return {"error": self.error, "message": self.message}


async def check_tool_policy(tool_id: str) -> None:
    """Enforce the policy decision for a tool execution.

    Calls the policy decision service and raises :class:`PolicyDeniedError`
    when access is denied or the service is unavailable.

    Args:
        tool_id: The MCP tool identifier (e.g. ``"my-tool"``).

    Raises:
        PolicyDeniedError: When the decision is not ``"allow"`` or the service
            is unreachable.
    """
    if not settings.POLICY_ENFORCEMENT_ENABLED:
        return

    raw_token = get_auth_token() or ""

    headers: Dict[str, str] = {"Content-Type": "application/json"}
    if raw_token:
        headers["Authorization"] = f"Bearer {raw_token}"

    # Use stable default trace / request IDs when callers don't provide them.
    # In a future iteration these can be plumbed from an ASGI context var set
    # by the request middleware (same pattern as auth token).
    headers["x-trace-id"] = str(uuid.uuid4())
    headers["x-request-id"] = str(uuid.uuid4())

    payload = {
        "data": {
            "tool": {
                "tool_id": tool_id,
                "action": "execute",
            }
        }
    }

    policy_url = f"{settings.POLICY_SERVICE_URL.rstrip('/')}/v1/policies/decide"

    logger.debug(
        "Policy check for tool '%s' at %s",
        tool_id,
        policy_url,
    )

    try:
        async with httpx.AsyncClient(timeout=settings.POLICY_SERVICE_TIMEOUT) as client:
            response = await client.post(policy_url, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        logger.warning(
            "Policy service returned HTTP %s for tool '%s'",
            status_code,
            tool_id,
        )
        if status_code == 429 or 500 <= status_code < 600:
            raise PolicyDeniedError(
                503,
                "service_unavailable",
                f"Policy service returned {status_code}",
            ) from exc
        raise PolicyDeniedError(
            403,
            "forbidden",
            f"Policy service returned {status_code}",
        ) from exc
    except Exception as exc:
        logger.error(
            "Policy service unreachable for tool '%s': [%s] %s",
            tool_id,
            type(exc).__name__,
            exc,
        )
        raise PolicyDeniedError(
            503,
            "service_unavailable",
            "Policy decision service unreachable",
        ) from exc

    decision = data.get("result", {}).get("decision", "deny")
    if decision != "allow":
        logger.info("Policy denied execution of tool '%s'", tool_id)
        raise PolicyDeniedError(
            403,
            "forbidden",
            f"Access denied by policy for tool '{tool_id}'",
        )

    logger.debug("Policy allowed execution of tool '%s'", tool_id)
