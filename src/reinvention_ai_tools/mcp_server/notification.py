"""Fire-and-forget notification helper for MCP tool completion events.

All public ``fire_*`` functions schedule async work in the background and
return immediately so they never block a tool response.  If the
``reinvention_notifications`` library is not installed, or if
``NOTIFICATION_ENABLED`` is false, every call is a silent no-op.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Internal plumbing
# ---------------------------------------------------------------------------

def _is_enabled() -> bool:
    try:
        from reinvention_ai_tools.config import settings
        return bool(settings.NOTIFICATION_ENABLED)
    except Exception:
        return False


def _get_notifiable_tools() -> set[str]:
    """Return the set of tool namespaces that should fire notifications."""
    try:
        from reinvention_ai_tools.config import settings
        raw = settings.NOTIFICATION_TOOL_NAMESPACES or ""
        return {t.strip() for t in raw.split(",") if t.strip()}
    except Exception:
        return set()


def _should_notify(tool_name: str) -> bool:
    """Return True if the tool should fire a notification."""
    if not _is_enabled():
        return False
    allowed = _get_notifiable_tools()
    if not allowed:
        return False
    return tool_name in allowed


def _extract_user_info(auth_user: Optional[Dict[str, Any]]) -> tuple[str, str]:
    """Extract (user_id, user_name) from the decoded JWT payload.

    Falls back to ``("unknown", "unknown")`` when the payload is missing.
    """
    if not auth_user or not isinstance(auth_user, dict):
        return ("unknown", "unknown")
    user_id = str(auth_user.get("sub", "unknown"))
    # Try common Keycloak JWT claims for a human-readable name
    user_name = (
        auth_user.get("preferred_username")
        or auth_user.get("name")
        or auth_user.get("email")
        or user_id
    )
    return (user_id, str(user_name))


def _extract_org_id(auth_user: Optional[Dict[str, Any]]) -> str:
    """Extract org_id (realm) from the JWT ``iss`` claim.

    The ``iss`` claim has the form
    ``https://<host>/keycloak/realms/<realm>``.
    We return the last path segment (the realm name).
    Falls back to ``"unknown"``.
    """
    if not auth_user or not isinstance(auth_user, dict):
        return "unknown"
    iss = auth_user.get("iss", "")
    if iss:
        # e.g. "https://dev01.riai-le.accenture.com/keycloak/realms/riai-sec"
        parts = iss.rstrip("/").rsplit("/", 1)
        if len(parts) == 2 and parts[1]:
            return parts[1]
    return "unknown"


def _extract_artifact_info(result: Any) -> tuple[Optional[str], Optional[str]]:
    """Extract (artifact_key, bucket_name) from a ToolResult."""
    if result is None:
        return (None, None)
    key = getattr(result, "key", None)
    bucket = getattr(result, "bucket", None)
    return (key, bucket)


async def _publish(notifications: list) -> None:
    """Start a publisher, send *notifications*, then close it."""
    try:
        from reinvention_notifications import NotificationPublisher, SourceProduct
        from reinvention_notifications.config import NotificationConfig
        from reinvention_ai_tools.config import settings

        brokers = [b.strip() for b in settings.NOTIFICATION_KAFKA_BROKERS.split(",") if b.strip()]
        config = NotificationConfig(
            kafka_brokers=brokers,
            kafka_security_protocol=settings.NOTIFICATION_KAFKA_SECURITY_PROTOCOL,
        )
        async with NotificationPublisher(
            source_product=SourceProduct.TOOLS,
            config=config,
        ) as publisher:
            for notif in notifications:
                try:
                    await publisher.send(notif)
                    logger.debug(
                        "Notification sent: type=%s recipient=%s",
                        getattr(notif, "type", "?"),
                        getattr(notif, "recipient_user_id", "?"),
                    )
                except Exception:
                    logger.exception(
                        "Failed to send notification type=%s",
                        getattr(notif, "type", "?"),
                    )
    except ImportError:
        logger.debug("reinvention_notifications not installed; notification skipped")
    except Exception:
        logger.exception("Notification publisher error; notifications skipped")


def _fire(coro) -> None:
    """Schedule *coro* as a background task without awaiting it."""
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(coro)
    except RuntimeError:
        logger.debug("No running event loop; notification skipped")
    except Exception:
        logger.exception("Failed to schedule notification task")


# ---------------------------------------------------------------------------
# Notification builders
# ---------------------------------------------------------------------------

async def _notify_tool_completed(
    *,
    org_id: str,
    tool_name: str,
    user_id: str,
    user_name: str,
    artifact_key: Optional[str],
    bucket_name: Optional[str],
    duration_s: float,
) -> None:
    try:
        from reinvention_notifications import KeyDetail, Notification, Priority, SourceProduct

        key_details = [
            KeyDetail(label="Tool", value=tool_name),
            KeyDetail(label="Triggered by", value=user_name),
        ]
        if artifact_key:
            key_details.append(KeyDetail(label="Artifact", value=artifact_key))
        if bucket_name:
            key_details.append(KeyDetail(label="Bucket", value=bucket_name))

        notif = Notification(
            title="Tool execution completed",
            description=f'Tool "{tool_name}" has completed successfully.',
            priority=Priority.MEDIUM,
            type="tool_completed",
            source_product=SourceProduct.TOOLS,
            org_id=org_id,
            org_name=org_id,
            recipient_user_id=user_id,
            action_url="",
            action_label="",
            detail_body=(
                f'The tool "{tool_name}" finished executing in {duration_s:.1f}s. '
                f"Triggered by {user_name}."
            ),
            key_details=key_details,
            actor_name=SourceProduct.TOOLS,
            actor_id=tool_name,
            entity_id=tool_name,
            entity_type="tool",
            tags=["tool", "completed"],
        )
        await _publish([notif])
    except Exception:
        logger.exception("Error building tool_completed notification")


async def _notify_tool_failed(
    *,
    org_id: str,
    tool_name: str,
    user_id: str,
    user_name: str,
    duration_s: float,
    error: str,
) -> None:
    try:
        from reinvention_notifications import KeyDetail, Notification, Priority, SourceProduct

        notif = Notification(
            title="Tool execution failed",
            description=f'Tool "{tool_name}" has failed.',
            priority=Priority.HIGH,
            type="tool_failed",
            source_product=SourceProduct.TOOLS,
            org_id=org_id,
            org_name=org_id,
            recipient_user_id=user_id,
            action_url="",
            action_label="",
            detail_body=(
                f'The tool "{tool_name}" failed after {duration_s:.1f}s. '
                f"Error: {error}"
            ),
            key_details=[
                KeyDetail(label="Tool", value=tool_name),
                KeyDetail(label="Triggered by", value=user_name),
                KeyDetail(label="Error", value=error[:500]),
            ],
            actor_name=SourceProduct.TOOLS,
            actor_id=tool_name,
            entity_id=tool_name,
            entity_type="tool",
            tags=["tool", "failed"],
        )
        await _publish([notif])
    except Exception:
        logger.exception("Error building tool_failed notification")


# ---------------------------------------------------------------------------
# Public fire-and-forget API
# ---------------------------------------------------------------------------

def fire_tool_completed(
    *,
    tenant_id: str,
    tool_name: str,
    auth_user: Optional[Dict[str, Any]],
    result: Any = None,
    duration_s: float = 0.0,
) -> None:
    """Schedule a tool_completed notification to the invoking user."""
    if not _should_notify(tool_name):
        return
    user_id, user_name = _extract_user_info(auth_user)
    org_id = _extract_org_id(auth_user)
    artifact_key, bucket_name = _extract_artifact_info(result)
    _fire(
        _notify_tool_completed(
            org_id=org_id,
            tool_name=tool_name,
            user_id=user_id,
            user_name=user_name,
            artifact_key=artifact_key,
            bucket_name=bucket_name,
            duration_s=duration_s,
        )
    )


def fire_tool_failed(
    *,
    tenant_id: str,
    tool_name: str,
    auth_user: Optional[Dict[str, Any]],
    duration_s: float = 0.0,
    error: str = "",
) -> None:
    """Schedule a tool_failed notification to the invoking user."""
    if not _should_notify(tool_name):
        return
    user_id, user_name = _extract_user_info(auth_user)
    org_id = _extract_org_id(auth_user)
    _fire(
        _notify_tool_failed(
            org_id=org_id,
            tool_name=tool_name,
            user_id=user_id,
            user_name=user_name,
            duration_s=duration_s,
            error=error,
        )
    )
