"""Serialization utilities for notifications."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from .exceptions import SerializationError

if TYPE_CHECKING:
    from .models import Notification


def serialize(notification: Notification) -> bytes:
    """Serialize a Notification to JSON bytes."""
    try:
        return notification.model_dump_json().encode("utf-8")
    except Exception as exc:
        raise SerializationError(f"Failed to serialize notification: {exc}") from exc


def deserialize(data: bytes) -> dict[str, Any]:
    """Deserialize JSON bytes to a dictionary."""
    try:
        return json.loads(data.decode("utf-8"))
    except Exception as exc:
        raise SerializationError(f"Failed to deserialize notification: {exc}") from exc
