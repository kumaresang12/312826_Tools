"""Custom exceptions for the notification library."""


class NotificationError(Exception):
    """Base exception for the notification library."""


class PublishError(NotificationError):
    """Raised when publishing a notification to Kafka fails after all retries."""


class SerializationError(NotificationError):
    """Raised when a notification cannot be serialized."""


class ConsumerError(NotificationError):
    """Raised when the Kafka consumer encounters an unrecoverable error."""
