"""Fire-and-forget notification publisher for tool completion events."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Set

import httpx
import structlog

from reinvention_ai_tools.config import settings

logger = structlog.get_logger(__name__)

_NOTIFICATION_PUBLISH_PATH = "/api/v1/notifications/publish"

# Shared HTTP client — reused across concurrent notifications to avoid
# creating a new connection pool per request. Lazily initialized.
_http_client: Optional[httpx.AsyncClient] = None

# Strong references to background tasks to prevent garbage collection
_background_tasks: Set[asyncio.Task] = set()


def _get_http_client() -> httpx.AsyncClient:
    """Return a shared async HTTP client for notification publishing."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=5),
        )
    return _http_client


def _extract_org_from_issuer(iss: str) -> str:
    """Extract org identifier from JWT issuer (last path segment)."""
    if not iss:
        return ""
    return iss.rstrip("/").rsplit("/", 1)[-1]


def _derive_artifact_uri(key: str) -> str:
    """Derive artifact:// URI from storage key.
    
    Key format: <org>/<type>/<artifact-slug>[/<version>[/<filename>]]
    Artifact URI: artifact://<org>/<type>/<artifact-slug>
    
    Requires at least 4 segments to ensure org/type/slug are distinct
    from trailing path components.
    """
    if not key:
        return ""
    parts = key.split("/")
    # Need at least 4 segments to confirm first 3 are org/type/slug
    if len(parts) >= 4:
        return f"artifact://{'/'.join(parts[:3])}"
    return f"artifact://{key}"


# Extension → (document type label, short type for title)
# Extend this mapping for new file types.
_FILE_TYPE_MAP: Dict[str, tuple] = {
    ".pptx": ("presentation", "PPT"),
    ".ppt": ("presentation", "PPT"),
    ".docx": ("document", "Document"),
    ".doc": ("document", "Document"),
    ".pdf": ("document", "PDF"),
    ".xlsx": ("spreadsheet", "Spreadsheet"),
    ".xls": ("spreadsheet", "Spreadsheet"),
    ".csv": ("data file", "Data file"),
}


def _extract_filename_from_key(key: Optional[str]) -> Optional[str]:
    """Extract the filename (last path segment) from a storage key."""
    if not key:
        return None
    return key.rsplit("/", 1)[-1] or None


def _resolve_file_type(filename: Optional[str]) -> tuple:
    """Return (label, short_type) for a filename based on its extension.
    
    Returns (None, None) if extension is not in the mapping.
    """
    if not filename:
        return (None, None)
    dot_idx = filename.rfind(".")
    if dot_idx == -1:
        return (None, None)
    ext = filename[dot_idx:].lower()
    return _FILE_TYPE_MAP.get(ext, (None, None))


def _build_notification_payload(
    tool_name: str,
    elapsed_seconds: float,
    auth_claims: Dict[str, Any],
    bucket: Optional[str] = None,
    key: Optional[str] = None,
    success: bool = True,
    error_message: Optional[str] = None,
    fallback_used: bool = False,
    fallback_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the notification payload from tool execution context."""
    iss = auth_claims.get("iss", "")
    org_id = _extract_org_from_issuer(iss)
    recipient_user_id = auth_claims.get("sub", "")
    user_name = auth_claims.get("preferred_username") or auth_claims.get("email", "")

    key_details: List[Dict[str, str]] = [
        {"label": "Tool", "value": tool_name},
        {"label": "Triggered by", "value": user_name},
    ]
    if key:
        key_details.append({"label": "Key", "value": key})
        artifact_uri = _derive_artifact_uri(key)
        if artifact_uri:
            key_details.append({"label": "Artifact", "value": artifact_uri})
    if bucket:
        key_details.append({"label": "Bucket", "value": bucket})

    # Always include fallback fields for consistency
    key_details.append({"label": "Fallback", "value": "true" if fallback_used else "false"})
    key_details.append({
        "label": "Fallback reason",
        "value": fallback_reason[:500] if fallback_used and fallback_reason else "None"
    })

    if success:
        filename = _extract_filename_from_key(key)
        label, short_type = _resolve_file_type(filename)
        if filename and label:
            title = f"{short_type} ready for download"
            description = f"{filename} {label} ready for download"
        else:
            title = "Tool execution completed"
            description = f'Tool "{tool_name}" has completed successfully.'
        priority = "medium"
        ntype = "tool_completed"
        tags = ["tool", "completed"]
        detail_body = (
            f'The tool "{tool_name}" finished executing in {elapsed_seconds:.1f}s. '
            f"Triggered by {user_name}."
        )
    else:
        title = "Tool execution failed"
        description = f'Tool execution has failed. Please retry.'
        priority = "high"
        ntype = "tool_failed"
        tags = ["tool", "failed"]
        detail_body = (
            f'The tool "{tool_name}" failed after {elapsed_seconds:.1f}s. '
            f"Triggered by {user_name}."
        )
        if error_message:
            key_details.append({"label": "Error", "value": error_message[:500]})

    return {
        "title": title,
        "description": description,
        "priority": priority,
        "type": ntype,
        "source_product": "tools",
        "org_id": org_id,
        "org_name": org_id,
        "recipient_user_id": recipient_user_id,
        "action_url": "",
        "action_label": "",
        "detail_body": detail_body,
        "key_details": key_details,
        "notes": None,
        "attachments": [],
        "actor_name": "tools",
        "actor_id": tool_name,
        "entity_id": tool_name,
        "entity_type": "tool",
        "tags": tags,
        "expires_at": None,
    }


async def publish_tool_completion_notification(
    tool_name: str,
    elapsed_seconds: float,
    auth_claims: Dict[str, Any],
    raw_token: str,
    bucket: Optional[str] = None,
    key: Optional[str] = None,
    success: bool = True,
    error_message: Optional[str] = None,
    fallback_used: bool = False,
    fallback_reason: Optional[str] = None,
) -> None:
    """Publish a notification for tool completion or failure. Fire-and-forget — errors are logged only."""
    if not raw_token:
        logger.debug("notification_skipped_no_token", tool=tool_name)
        return

    if not settings.NOTIFICATION_SERVICE_URL:
        logger.debug("notification_skipped_no_url", tool=tool_name)
        return

    try:
        url = f"{settings.NOTIFICATION_SERVICE_URL.rstrip('/')}{_NOTIFICATION_PUBLISH_PATH}"
        payload = _build_notification_payload(
            tool_name, elapsed_seconds, auth_claims,
            bucket=bucket, key=key,
            success=success, error_message=error_message,
            fallback_used=fallback_used, fallback_reason=fallback_reason,
        )
        headers = {
            "Authorization": f"Bearer {raw_token}",
            "Content-Type": "application/json",
        }

        client = _get_http_client()
        response = await client.post(url, json=payload, headers=headers)
        response.raise_for_status()

        logger.info(
            "notification_published",
            tool=tool_name,
            success=success,
            notification_id=response.json().get("notification_id"),
            recipient_user_id=auth_claims.get("sub"),
        )
    except Exception:
        logger.warning(
            "notification_publish_failed",
            tool=tool_name,
            success=success,
            exc_info=True,
        )
