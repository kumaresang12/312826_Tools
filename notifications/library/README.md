# Unified Notification System - Library

This is the `reinvention-notifications` pip-installable library that provides a simple API for publishing and consuming notifications across the REINVENTION.AI platform.

## Installation

```bash
pip install reinvention-notifications
```


## Kafka Usage & Configuration

By default, the library connects to Kafka at `localhost:29092`. If you are running in Docker Compose, set your brokers to `kafka:9092` (the service name in Compose). Example:

```python
publisher = NotificationPublisher(
    source_product=SourceProduct.INTEGRATION_HUB,
    config=NotificationConfig(kafka_brokers=["kafka:9092"])
)
```

Or set the environment variable:

```
export REINVENTION_NOTIF_KAFKA_BROKERS=kafka:9092
```

This ensures compatibility with the platform's KRaft/PLAINTEXT Kafka setup.

---

## Quick Start

### Publishing Notifications

```python
from reinvention_notifications import (
    NotificationPublisher,
    Notification,
    Priority,
    SourceProduct,
)

async def main():
    async with NotificationPublisher(
        source_product=SourceProduct.INTEGRATION_HUB
    ) as publisher:
        notification = Notification(
            title="Task Ready for Review",
            description="Sarah Chen completed 'API Integration' task and is ready for your review.",
            priority=Priority.HIGH,
            type="task_review",
            source_product=SourceProduct.INTEGRATION_HUB,
            org_id="org-001",
            org_name="Acme Org",
            recipient_user_id="user-042",
            action_url="/tasks/task-1234/review",
            action_label="View Task",
            actor_name="Sarah Chen",
            actor_id="user-017",
            entity_id="task-1234",
            entity_type="task",
            detail_body="The API Integration task has been successfully completed...",
            key_details=[
                {"label": "Task Owner", "value": "Sarah Chen"},
                {"label": "Completion Status", "value": "Marked complete and submitted for review"},
            ],
        )
        await publisher.send(notification)
```

### Consuming Notifications

```python
from reinvention_notifications import NotificationConsumer

async def main():
    async with NotificationConsumer() as consumer:
        async for notification in consumer.listen():
            print(f"Received: {notification.title} [{notification.priority}]")
            # Process the notification
            await consumer.commit()
```

## Configuration

Configuration is managed via environment variables with the prefix `REINVENTION_NOTIF_`:

- `REINVENTION_NOTIF_KAFKA_BROKERS` - Comma-separated list of Kafka brokers (default: `localhost:29092`)
- `REINVENTION_NOTIF_KAFKA_TOPIC` - Kafka topic name (default: `notifications`)
- `REINVENTION_NOTIF_CONSUMER_GROUP_ID` - Kafka consumer group (default: `notification-service`)

## Data Model

### Notification

All notifications must conform to the `Notification` schema:

- **title** (str): Short headline
- **description** (str): One-line summary
- **priority** (Priority enum): HIGH, MEDIUM, or LOW
- **type** (str): Category (e.g., `task_review`, `resource_conflict`)
- **source_product** (SourceProduct enum): Originating product
- **org_id** (str): Organisation/tenant identifier
- **org_name** (str): Human-readable organisation name
- **recipient_user_id** (str): Target user
- **action_url** (str, optional): Deep-link URL
- **action_label** (str, optional): Display text for action link
- **detail_body** (str, optional): Rich-text body (markdown)
- **key_details** (list[KeyDetail], optional): Structured key-value pairs
- **notes** (str, optional): Additional notes
- **attachments** (list[Attachment], optional): File attachments
- **actor_name** (str, optional): Name of person who triggered notification
- **actor_id** (str, optional): User ID of the actor
- **entity_id** (str, optional): ID of the entity notification is about
- **entity_type** (str, optional): Type of entity
- **tags** (list[str], optional): Arbitrary tags for filtering

## License

Copyright © Accenture
