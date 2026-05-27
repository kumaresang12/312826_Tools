"""
Kafka service - Generic async event publishing.
"""

import logging
import json
import asyncio
from threading import Lock
from typing import Dict, Any, List, Optional, Tuple
from kafka import KafkaProducer
from kafka.errors import KafkaError

logger = logging.getLogger(__name__)


# Known module categories — must match EventCategory in control-tower
_KNOWN_CATEGORIES = {"hub", "tools", "connectors", "memory", "canvas", "marketplace"}


def _default_bootstrap_servers() -> str:
    """Lazy-load connectors settings so other packages are never forced to import them."""
    try:
        from event_library.config import settings  # noqa: PLC0415
        return settings.KAFKA_BOOTSTRAP_SERVERS
    except Exception:
        return "localhost:9092"


def _default_topic_prefix() -> str:
    try:
        from event_library.config import settings  # noqa: PLC0415
        return settings.KAFKA_TOPIC_PREFIX
    except Exception:
        return "events"


def _topic_from_event_type(event_type: str, fallback_prefix: str) -> str:
    """
    Derive the Kafka topic name from an event_type string.
    """
    parts = event_type.split(".", 1)

    if len(parts) >= 2:
        category = parts[0].lower()
        if category in _KNOWN_CATEGORIES:
            return category
        else:
            topic = f"{fallback_prefix}.{event_type}"
            logger.warning(
                "event_type '%s' has unrecognised category '%s' "
                "(expected one of %s). Publishing to fallback topic '%s'. "
                "Update the event_type prefix to match a known module category.",
                event_type, category, sorted(_KNOWN_CATEGORIES), topic,
            )
            return topic
    else:
        topic = f"{fallback_prefix}.{event_type}"
        logger.warning(
            "event_type '%s' is not namespaced (expected 'category.entity.action'). "
            "Publishing to fallback topic '%s'.",
            event_type, topic,
        )
        return topic


def _sub_topic_from_event_type(event_type: str) -> str:
    """
    Extract the sub-topic from an event_type string.
    """
    parts = event_type.split(".", 1)
    return parts[1] if len(parts) == 2 else ""


class KafkaPublishService:
    """
    Infrastructure-level Kafka producer service.
    """

    _producer: Optional[KafkaProducer] = None
    _producer_lock: Lock = Lock()

    def __init__(
        self,
        bootstrap_servers: Optional[str] = None,
        topic_prefix: Optional[str] = None,
    ) -> None:
        self.bootstrap_servers = bootstrap_servers or _default_bootstrap_servers()
        self.topic_prefix = topic_prefix or _default_topic_prefix()

    def _create_producer(self) -> KafkaProducer:
        try:
            producer = KafkaProducer(
                bootstrap_servers=self.bootstrap_servers,
                value_serializer=lambda v: json.dumps(v).encode("utf-8"),
                key_serializer=lambda k: str(k).encode("utf-8") if k else None,
                retries=5,
                acks="all",
                linger_ms=5,
            )
            logger.info(f"Connected to Kafka at {self.bootstrap_servers}")
            return producer
        except KafkaError:
            logger.exception("Failed to create Kafka producer")
            raise

    def _get_producer(self) -> KafkaProducer:
        if KafkaPublishService._producer:
            return KafkaPublishService._producer

        with KafkaPublishService._producer_lock:
            if not KafkaPublishService._producer:
                KafkaPublishService._producer = self._create_producer()
            return KafkaPublishService._producer


    @staticmethod
    def _encode_headers(
        headers: Optional[Dict[str, "str | bytes"]],
    ) -> Optional[List[Tuple[str, bytes]]]:
        if not headers:
            return None
        encoded: List[Tuple[str, bytes]] = []
        for k, v in headers.items():
            if v is None:
                continue
            if isinstance(v, bytes):
                encoded.append((k, v))
            elif isinstance(v, str):
                encoded.append((k, v.encode("utf-8")))
            else:
                encoded.append((k, str(v).encode("utf-8")))
        return encoded or None

    async def publish(
        self,
        event_type: str,
        event: Dict[str, Any],
        key: Optional[str] = None,
        headers: Optional[Dict[str, "str | bytes"]] = None,
    ) -> None:
        """
        Publish event asynchronously to Kafka.
        """

        topic_name = _topic_from_event_type(event_type, self.topic_prefix)
        sub_topic  = _sub_topic_from_event_type(event_type)

        # Inject sub_topic into headers so consumers can filter without
        # parsing the full event_type from the message body.
        if headers is None:
            headers = {}
        if sub_topic:
            headers = {**headers, "sub_topic": sub_topic}

        encoded_headers = self._encode_headers(headers)

        logger.debug(
            "Publishing event | event_type=%s topic=%s headers=%s",
            event_type, topic_name, list(headers.keys()) if headers else [],
        )

        producer = self._get_producer()

        try:
            loop = asyncio.get_running_loop()

            future = producer.send(
                topic=topic_name,
                key=key,
                value=event,
                headers=encoded_headers,
            )

            record_metadata = await loop.run_in_executor(
                None,
                lambda: future.get(timeout=10),
            )

            logger.info(
                f"Published event | "
                f"topic={record_metadata.topic} "
                f"partition={record_metadata.partition} "
                f"offset={record_metadata.offset}"
            )

        except KafkaError:
            logger.exception(
                "Failed to publish event | event_type=%s topic=%s", event_type, topic_name
            )
            raise

    async def close(self) -> None:
        producer = KafkaPublishService._producer
        if not producer:
            return

        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, producer.flush)
            await loop.run_in_executor(None, producer.close)
            logger.info("Kafka producer closed")
        except Exception:
            logger.exception("Failed to close Kafka producer cleanly")
        finally:
            with KafkaPublishService._producer_lock:
                if KafkaPublishService._producer is producer:
                    KafkaPublishService._producer = None