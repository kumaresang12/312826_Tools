"""Example script showing how to use the NotificationPublisher."""

import asyncio

from reinvention_notifications import (
    Attachment,
    KeyDetail,
    Notification,
    NotificationPublisher,
    Priority,
    SourceProduct,
)


async def main() -> None:
    """Demonstrate publishing a notification."""
    # Define the notification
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
        detail_body="The API Integration task has been successfully completed and is ready for review.",
        key_details=[
            KeyDetail(label="Task Owner", value="Sarah Chen"),
            KeyDetail(label="Completion Status", value="Marked complete and submitted for review"),
            KeyDetail(label="Impact", value="Enhances interoperability, reduces manual processes"),
            KeyDetail(label="Next Step", value="Review and validation by the assigned reviewer(s)"),
        ],
        notes="This task is part of the broader Bluewave initiative for API standardization.",
        attachments=[
            Attachment(
                filename="Project_description.pdf",
                url="https://storage.reinvention.ai/files/proj-desc.pdf",
                size_bytes=5557248,
                mime_type="application/pdf",
            )
        ],
    )

    # Create and use the publisher
    async with NotificationPublisher(source_product=SourceProduct.INTEGRATION_HUB) as publisher:
        await publisher.send(notification)
        print(f"✓ Published notification: {notification.title}")


if __name__ == "__main__":
    asyncio.run(main())
