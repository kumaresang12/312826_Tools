"""Pydantic models for the notification system."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class Priority(StrEnum):
    """Notification priority levels."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class SourceProduct(StrEnum):
    """Source products that can publish notifications."""

    INTEGRATION_HUB = "integration_hub"
    ENTERPRISE_MEMORY = "enterprise_memory"
    CANVAS = "canvas"
    TOOLS = "tools"
    CONNECTORS = "connectors"


class KeyDetail(BaseModel):
    """Key-value detail for extended notification information."""

    label: str
    value: str


class Attachment(BaseModel):
    """File attachment associated with a notification."""

    filename: str
    url: str
    size_bytes: int
    mime_type: str


class Notification(BaseModel):
    """Complete notification model."""

    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    title: str = Field(..., max_length=500)
    description: str
    priority: Priority
    type: str = Field(..., max_length=100)
    source_product: SourceProduct
    org_id: str
    org_name: str
    recipient_user_id: str
    created_at: datetime = Field(default_factory=datetime.utcnow)

    # Optional action
    action_url: str | None = None
    action_label: str | None = None

    # Extended detail
    detail_body: str | None = None
    key_details: list[KeyDetail] = Field(default_factory=list)
    notes: str | None = None
    attachments: list[Attachment] = Field(default_factory=list)

    # Metadata
    actor_name: str | None = None
    actor_id: str | None = None
    entity_id: str | None = None
    entity_type: str | None = None
    tags: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None

    model_config = {
        "json_schema_extra": {
            "example": {
                "title": "Task Ready for Review",
                "description": "Sarah Chen completed 'API Integration' task and is ready for your review.",
                "priority": "high",
                "type": "task_review",
                "source_product": "integration_hub",
                "org_id": "org-001",
                "org_name": "Acme Org",
                "recipient_user_id": "user-042",
            }
        }
    }
