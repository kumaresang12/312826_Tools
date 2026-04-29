"""Notification consumer for Kafka."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from aiokafka import AIOKafkaConsumer

from .config import NotificationConfig
from .exceptions import ConsumerError
from .models import Notification
from .serializers import deserialize

logger = logging.getLogger(__name__)


class NotificationConsumer:
    """Consumes notifications from Kafka.

    Example:
        async with NotificationConsumer() as consumer:
            async for notification in consumer.listen():
                print(f"Received: {notification.title}")
                await consumer.commit()
    """

    def __init__(
        self,
        topics: list[str] | None = None,
        config: NotificationConfig | None = None,
    ) -> None:
        """Initialize the consumer.

        Args:
            topics: List of Kafka topics to consume from. Defaults to ["notifications"].
            config: Optional configuration. Uses env vars if not provided.
        """
        self._config = config or NotificationConfig()
        self._topics = topics or [self._config.kafka_topic]
        self._consumer: AIOKafkaConsumer | None = None

    async def start(self) -> None:
        """Start the Kafka consumer."""
        self._consumer = AIOKafkaConsumer(
            *self._topics,
            bootstrap_servers=",".join(self._config.kafka_brokers),
            group_id=self._config.consumer_group_id,
            auto_offset_reset=self._config.consumer_auto_offset_reset,
            enable_auto_commit=False,
            security_protocol=self._config.kafka_security_protocol,
        )
        await self._consumer.start()
        logger.info("NotificationConsumer started on topics %s", self._topics)

    async def stop(self) -> None:
        """Stop the Kafka consumer."""
        if self._consumer:
            await self._consumer.stop()
            logger.info("NotificationConsumer stopped")

    async def listen(self) -> AsyncIterator[Notification]:
        """Listen for notifications from Kafka.

        Yields:
            Deserialized Notification objects.

        Raises:
            ConsumerError: If consumer is not started.
        """
        if not self._consumer:
            raise ConsumerError("Consumer not started. Call start() first.")

        async for msg in self._consumer:
            try:
                data = deserialize(msg.value)
                notification = Notification.model_validate(data)
                yield notification
            except Exception:
                logger.exception("Failed to process message at offset %s", msg.offset)
                continue

    async def commit(self) -> None:
        """Commit the current offset."""
        if self._consumer:
            await self._consumer.commit()

    async def __aenter__(self) -> NotificationConsumer:
        """Async context manager entry."""
        await self.start()
        return self

    async def __aexit__(self, *args: object) -> None:
        """Async context manager exit."""
        await self.stop()
