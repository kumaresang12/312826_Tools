"""Notification publisher for Kafka."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiokafka import AIOKafkaProducer

from .config import NotificationConfig
from .exceptions import PublishError
from .retry import with_retry
from .serializers import serialize

if TYPE_CHECKING:
    from .models import Notification

logger = logging.getLogger(__name__)


class NotificationPublisher:
    """Publishes notifications to Kafka.

    Example:
        async with NotificationPublisher(source_product="integration_hub") as pub:
            notification = Notification(
                title="Task Ready",
                description="Your task is ready",
                priority=Priority.HIGH,
                type="task_review",
                source_product=SourceProduct.INTEGRATION_HUB,
                org_id="org-001",
                org_name="Acme",
                recipient_user_id="user-042",
            )
            await pub.send(notification)
    """

    def __init__(
        self,
        source_product: str,
        config: NotificationConfig | None = None,
    ) -> None:
        """Initialize the publisher.

        Args:
            source_product: The product publishing notifications.
            config: Optional configuration. Uses env vars if not provided.
        """
        self._config = config or NotificationConfig()
        self._source_product = source_product
        self._producer: AIOKafkaProducer | None = None

    async def start(self) -> None:
        """Start the Kafka producer."""
        self._producer = AIOKafkaProducer(
            bootstrap_servers=",".join(self._config.kafka_brokers),
            acks=self._config.producer_acks,
            security_protocol=self._config.kafka_security_protocol,
        )
        await self._producer.start()
        logger.info("NotificationPublisher started for %s", self._source_product)

    async def stop(self) -> None:
        """Stop the Kafka producer."""
        if self._producer:
            await self._producer.stop()
            logger.info("NotificationPublisher stopped")

    async def send(self, notification: Notification) -> None:
        """Publish a notification to Kafka.

        Args:
            notification: The notification to publish.

        Raises:
            PublishError: If publishing fails after all retries.
        """
        if not self._producer:
            raise PublishError("Publisher not started. Call start() first.")

        payload = serialize(notification)
        key = notification.org_id.encode("utf-8")

        async def _do_send() -> None:
            await self._producer.send_and_wait(  # type: ignore[union-attr]
                topic=self._config.kafka_topic,
                value=payload,
                key=key,
            )

        try:
            await with_retry(
                _do_send,
                retries=self._config.producer_retries,
                backoff_ms=self._config.producer_retry_backoff_ms,
            )
            logger.info(
                "Published notification %s to topic %s",
                notification.id,
                self._config.kafka_topic,
            )
        except Exception as exc:
            raise PublishError(
                f"Failed to publish notification {notification.id}: {exc}"
            ) from exc

    async def __aenter__(self) -> NotificationPublisher:
        """Async context manager entry."""
        await self.start()
        return self

    async def __aexit__(self, *args: object) -> None:
        """Async context manager exit."""
        await self.stop()
