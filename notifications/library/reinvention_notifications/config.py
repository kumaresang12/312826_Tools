"""Configuration management for notifications."""

from __future__ import annotations

import json

from pydantic import Field
from pydantic import field_validator
from pydantic_settings import BaseSettings


class NotificationConfig(BaseSettings):
    """Configuration for the notification system via environment variables."""

    kafka_brokers: list[str] = Field(default=["localhost:29092"])
    kafka_topic: str = "notifications"
    kafka_dlq_topic: str = "notifications-dlq"
    kafka_security_protocol: str = "PLAINTEXT"
    kafka_sasl_mechanism: str | None = None
    kafka_sasl_username: str | None = None
    kafka_sasl_password: str | None = None
    producer_acks: str = "all"
    producer_retries: int = 3
    producer_retry_backoff_ms: int = 500
    consumer_group_id: str = "notification-service"
    consumer_auto_offset_reset: str = "earliest"

    model_config = {"env_prefix": "REINVENTION_NOTIF_"}

    @field_validator("kafka_brokers", mode="before")
    @classmethod
    def parse_kafka_brokers(cls, value: object) -> list[str] | object:
        """Accept Kafka brokers as JSON arrays or comma-separated strings."""
        if isinstance(value, str):
            normalized = value.strip()
            if not normalized:
                return []
            try:
                parsed_value = json.loads(normalized)
            except json.JSONDecodeError:
                return [item.strip() for item in normalized.split(",") if item.strip()]
            if isinstance(parsed_value, list):
                return [str(item).strip() for item in parsed_value if str(item).strip()]
            return [str(parsed_value).strip()] if str(parsed_value).strip() else []
        if isinstance(value, (list, tuple, set)):
            return [str(item).strip() for item in value if str(item).strip()]
        return value
