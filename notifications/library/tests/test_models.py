"""Tests for Pydantic models."""

from reinvention_notifications import (
    Attachment,
    KeyDetail,
    Notification,
    Priority,
    SourceProduct,
)


def test_notification_create():
    """Test creating a notification."""
    notif = Notification(
        title="Test Notification",
        description="A test notification",
        priority=Priority.HIGH,
        type="test_type",
        source_product=SourceProduct.INTEGRATION_HUB,
        org_id="org-001",
        org_name="Test Org",
        recipient_user_id="user-001",
    )

    assert notif.title == "Test Notification"
    assert notif.priority == Priority.HIGH
    assert notif.org_id == "org-001"
    assert notif.id is not None


def test_notification_with_details():
    """Test notification with extended details."""
    notif = Notification(
        title="Task Ready",
        description="Task is ready for review",
        priority=Priority.MEDIUM,
        type="task_review",
        source_product=SourceProduct.CANVAS,
        org_id="org-002",
        org_name="Another Org",
        recipient_user_id="user-002",
        detail_body="Detailed information about the task",
        key_details=[
            KeyDetail(label="Owner", value="John Doe"),
            KeyDetail(label="Status", value="Pending Review"),
        ],
        attachments=[
            Attachment(
                filename="document.pdf",
                url="https://example.com/doc.pdf",
                size_bytes=12345,
                mime_type="application/pdf",
            )
        ],
    )

    assert len(notif.key_details) == 2
    assert len(notif.attachments) == 1
    assert notif.key_details[0].label == "Owner"
