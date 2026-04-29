"""Unified notification system for REINVENTION.AI platform."""

from .config import NotificationConfig
from .consumer import NotificationConsumer
from .exceptions import (
    ConsumerError,
    NotificationError,
    PublishError,
    SerializationError,
)
from .models import Attachment, KeyDetail, Notification, Priority, SourceProduct
from .publisher import NotificationPublisher

__all__ = [
    "Attachment",
    "ConsumerError",
    "KeyDetail",
    "Notification",
    "NotificationConfig",
    "NotificationConsumer",
    "NotificationError",
    "NotificationPublisher",
    "Priority",
    "PublishError",
    "SerializationError",
    "SourceProduct",
]

__version__ = "1.0.0"
