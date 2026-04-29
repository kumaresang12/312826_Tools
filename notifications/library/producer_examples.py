"""
Producer Examples — Unified Notification Service
=================================================
Covers all 7 phase-1 supported event types defined in the architecture spec.

Event                       Canonical type       Level
------------------------------------------------------------
Task Assigned               task.assigned        Step
Step Requires Input (HITL)  step.input_required  Step
Step Failure                step.failed          Step
Step Moved to Hold          step.hold            Step
Step Resumed from Hold      step.resumed         Step
Journey Blocked             journey.blocked      Journey
Journey Completed           journey.completed    Journey

Usage
-----
Run a single event example:
    python producer_examples.py task_assigned
    python producer_examples.py step_input_required
    python producer_examples.py step_failed
    python producer_examples.py step_hold
    python producer_examples.py step_resumed
    python producer_examples.py journey_blocked
    python producer_examples.py journey_completed

Run all examples sequentially:
    python producer_examples.py all

Environment variables (optional — defaults to localhost):
    REINVENTION_NOTIF_KAFKA_BROKERS=kafka-1:9092,kafka-2:9092
    REINVENTION_NOTIF_KAFKA_TOPIC=notifications
    REINVENTION_NOTIF_KAFKA_SECURITY_PROTOCOL=SASL_SSL
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from reinvention_notifications import (
    Attachment,
    KeyDetail,
    Notification,
    NotificationPublisher,
    Priority,
    SourceProduct,
)


# ---------------------------------------------------------------------------
# Shared context helpers
# ---------------------------------------------------------------------------


def _canvas_publisher() -> NotificationPublisher:
    """Return a publisher configured for Canvas as the source product."""
    return NotificationPublisher(source_product=SourceProduct.CANVAS)


# ---------------------------------------------------------------------------
# 1. Task Assigned  (step level)
# ---------------------------------------------------------------------------


async def publish_task_assigned() -> None:
    """
    Event:   task.assigned
    Level:   Step
    Trigger: Task is created and assigned to a user.
    Recipients: Assigned user.
    """
    notification = Notification(
        title="New task assigned: Review API Integration",
        description="You have been assigned 'Review API Integration' in the Bluewave project.",
        priority=Priority.HIGH,
        type="task.assigned",
        source_product=SourceProduct.CANVAS,
        org_id="org-001",
        org_name="Acme Org",
        recipient_user_id="user-042",
        action_url="/canvas/playground?project_id=proj-1001&journey_id=jour-88&step_id=step-11&task_id=task-1234",
        action_label="Open task",
        actor_name="Sarah Chen",
        actor_id="user-017",
        entity_id="task-1234",
        entity_type="task",
        detail_body=(
            "You have been assigned a task that requires your review.\n\n"
            "Please open the task, review the output, and approve or request changes."
        ),
        key_details=[
            KeyDetail(label="Task", value="Review API Integration"),
            KeyDetail(label="Assigned by", value="Sarah Chen"),
            KeyDetail(label="Project", value="Bluewave Rollout"),
            KeyDetail(label="Journey", value="Q2 API Standards"),
            KeyDetail(label="Step", value="Step 11 — Integration Review"),
        ],
        notes="Complete this review before the release gate on 2026-04-12.",
        tags=["task", "review", "step"],
    )

    async with _canvas_publisher() as publisher:
        await publisher.send(notification)
        print(f"[task.assigned] Published → recipient: {notification.recipient_user_id}")


# ---------------------------------------------------------------------------
# 2. Step Requires Input — HITL  (step level)
# ---------------------------------------------------------------------------

async def publish_step_input_required() -> None:
    """
    Event:   step.input_required
    Level:   Step
    Trigger: Step enters waiting-for-input state (Human-In-The-Loop).
    Recipients: Step Owner, Step Executor.
    """
    # Notify Step Owner
    for recipient_id, role in [
        ("user-010", "Step Owner"),
        ("user-042", "Step Executor"),
    ]:
        notification = Notification(
            title="Human input required: Data Validation Step",
            description=f"Step 'Data Validation' is waiting for your input ({role}).",
            priority=Priority.HIGH,
            type="step.input_required",
            source_product=SourceProduct.CANVAS,
            org_id="org-001",
            org_name="Acme Org",
            recipient_user_id=recipient_id,
            action_url="/canvas/playground?project_id=proj-1001&journey_id=jour-88&step_id=step-15",
            action_label="Provide input",
            entity_id="step-15",
            entity_type="step",
            detail_body=(
                "This step requires manual validation before execution can continue.\n\n"
                "Review the staged data, confirm accuracy, and submit your response."
            ),
            key_details=[
                KeyDetail(label="Step", value="Step 15 — Data Validation"),
                KeyDetail(label="Your role", value=role),
                KeyDetail(label="Waiting since", value="2026-04-10T09:00:00Z"),
                KeyDetail(label="Journey", value="Q2 API Standards"),
            ],
            notes="Execution is paused until input is provided. This may block downstream steps.",
            tags=["hitl", "step", "input-required"],
        )

        async with _canvas_publisher() as publisher:
            await publisher.send(notification)
            print(f"[step.input_required] Published → recipient: {recipient_id} ({role})")


# ---------------------------------------------------------------------------
# 3. Step Failure  (step level)
# ---------------------------------------------------------------------------


async def publish_step_failed() -> None:
    """
    Event:   step.failed
    Level:   Step
    Trigger: Step execution fails.
    Recipients: Step Owner, Step Executor, Journey Orchestrator.
    """
    recipients = [
        ("user-010", "Step Owner"),
        ("user-042", "Step Executor"),
        ("user-099", "Journey Orchestrator"),
    ]

    for recipient_id, role in recipients:
        notification = Notification(
            title="Step failed: API Sync",
            description=f"Step 'API Sync' failed during execution. You are notified as {role}.",
            priority=Priority.HIGH,
            type="step.failed",
            source_product=SourceProduct.CANVAS,
            org_id="org-001",
            org_name="Acme Org",
            recipient_user_id=recipient_id,
            action_url="/canvas/playground?project_id=proj-1001&journey_id=jour-88&step_id=step-11",
            action_label="View failed step",
            entity_id="step-11",
            entity_type="step",
            detail_body=(
                "Step execution failed with an unhandled error.\n\n"
                "**Error:** ConnectionTimeout — upstream API did not respond within 30 seconds.\n\n"
                "Review the step logs and retry or escalate as appropriate."
            ),
            key_details=[
                KeyDetail(label="Step", value="Step 11 — API Sync"),
                KeyDetail(label="Your role", value=role),
                KeyDetail(label="Error code", value="CONNECTION_TIMEOUT"),
                KeyDetail(label="Failed at", value="2026-04-10T09:15:42Z"),
                KeyDetail(label="Attempt", value="3 of 3"),
            ],
            notes="Repeated failures within a 5-minute window are grouped into a single notification.",
            tags=["step", "failure", "execution"],
        )

        async with _canvas_publisher() as publisher:
            await publisher.send(notification)
            print(f"[step.failed] Published → recipient: {recipient_id} ({role})")


# ---------------------------------------------------------------------------
# 4. Step Moved to Hold  (step level)
# ---------------------------------------------------------------------------


async def publish_step_hold() -> None:
    """
    Event:   step.hold
    Level:   Step
    Trigger: Step is paused manually.
    Recipients: Step Owner, Journey Orchestrator.
    """
    recipients = [
        ("user-010", "Step Owner"),
        ("user-099", "Journey Orchestrator"),
    ]

    for recipient_id, role in recipients:
        notification = Notification(
            title="Step on hold: Data Enrichment",
            description=f"Step 'Data Enrichment' has been manually placed on hold. Notified as {role}.",
            priority=Priority.MEDIUM,
            type="step.hold",
            source_product=SourceProduct.CANVAS,
            org_id="org-001",
            org_name="Acme Org",
            recipient_user_id=recipient_id,
            action_url="/canvas/playground?project_id=proj-1001&journey_id=jour-88&step_id=step-09",
            action_label="View step",
            actor_name="James Lee",
            actor_id="user-055",
            entity_id="step-09",
            entity_type="step",
            detail_body=(
                "This step has been manually placed on hold by James Lee.\n\n"
                "No further execution will proceed until the step is resumed."
            ),
            key_details=[
                KeyDetail(label="Step", value="Step 9 — Data Enrichment"),
                KeyDetail(label="Your role", value=role),
                KeyDetail(label="Placed on hold by", value="James Lee"),
                KeyDetail(label="Hold started at", value="2026-04-10T09:30:00Z"),
            ],
            notes="Downstream steps dependent on this step will also be paused.",
            tags=["step", "hold"],
        )

        async with _canvas_publisher() as publisher:
            await publisher.send(notification)
            print(f"[step.hold] Published → recipient: {recipient_id} ({role})")


# ---------------------------------------------------------------------------
# 5. Step Resumed from Hold  (step level)
# ---------------------------------------------------------------------------


async def publish_step_resumed() -> None:
    """
    Event:   step.resumed
    Level:   Step
    Trigger: Step resumes execution from hold state.
    Recipients: Step Owner.
    """
    notification = Notification(
        title="Step resumed: Data Enrichment",
        description="Step 'Data Enrichment' has been resumed and is now executing.",
        priority=Priority.MEDIUM,
        type="step.resumed",
        source_product=SourceProduct.CANVAS,
        org_id="org-001",
        org_name="Acme Org",
        recipient_user_id="user-010",
        action_url="/canvas/playground?project_id=proj-1001&journey_id=jour-88&step_id=step-09",
        action_label="View step",
        actor_name="James Lee",
        actor_id="user-055",
        entity_id="step-09",
        entity_type="step",
        detail_body=(
            "This step has been resumed from hold state.\n\n"
            "Execution has restarted from where it was paused."
        ),
        key_details=[
            KeyDetail(label="Step", value="Step 9 — Data Enrichment"),
            KeyDetail(label="Resumed by", value="James Lee"),
            KeyDetail(label="Resumed at", value="2026-04-10T10:00:00Z"),
            KeyDetail(label="Previous hold duration", value="30 minutes"),
        ],
        tags=["step", "resumed"],
    )

    async with _canvas_publisher() as publisher:
        await publisher.send(notification)
        print(f"[step.resumed] Published → recipient: {notification.recipient_user_id}")


# ---------------------------------------------------------------------------
# 6. Journey Blocked  (journey level)
# ---------------------------------------------------------------------------


async def publish_journey_blocked() -> None:
    """
    Event:   journey.blocked
    Level:   Journey
    Trigger: Journey cannot proceed due to dependency or failure.
    Recipients: Journey Orchestrator, relevant Stage Owner.
    """
    recipients = [
        ("user-099", "Journey Orchestrator"),
        ("user-077", "Stage Owner"),
    ]

    for recipient_id, role in recipients:
        notification = Notification(
            title="Journey blocked: Q2 API Standards",
            description=f"Journey 'Q2 API Standards' is blocked and cannot proceed. Notified as {role}.",
            priority=Priority.HIGH,
            type="journey.blocked",
            source_product=SourceProduct.CANVAS,
            org_id="org-001",
            org_name="Acme Org",
            recipient_user_id=recipient_id,
            action_url="/canvas/playground?project_id=proj-1001&journey_id=jour-88",
            action_label="View journey",
            entity_id="jour-88",
            entity_type="journey",
            detail_body=(
                "The journey has been blocked because a critical dependency could not be resolved.\n\n"
                "**Blocking cause:** Step 11 failed after 3 retries. "
                "All downstream steps are halted until the issue is resolved."
            ),
            key_details=[
                KeyDetail(label="Journey", value="Q2 API Standards"),
                KeyDetail(label="Your role", value=role),
                KeyDetail(label="Blocked by", value="Step 11 — API Sync failure"),
                KeyDetail(label="Blocked at", value="2026-04-10T09:16:00Z"),
                KeyDetail(label="Affected steps", value="Steps 12, 13, 14, 15"),
            ],
            notes="Resolve the blocking step to allow the journey to continue.",
            tags=["journey", "blocked"],
        )

        async with _canvas_publisher() as publisher:
            await publisher.send(notification)
            print(f"[journey.blocked] Published → recipient: {recipient_id} ({role})")


# ---------------------------------------------------------------------------
# 7. Journey Completed  (journey level)
# ---------------------------------------------------------------------------


async def publish_journey_completed() -> None:
    """
    Event:   journey.completed
    Level:   Journey
    Trigger: All steps in the journey are completed successfully.
    Recipients: Project Owner, Journey Orchestrator.
    """
    recipients = [
        ("user-001", "Project Owner"),
        ("user-099", "Journey Orchestrator"),
    ]

    for recipient_id, role in recipients:
        notification = Notification(
            title="Journey completed: Q2 API Standards",
            description=f"All steps in 'Q2 API Standards' have been completed successfully. Notified as {role}.",
            priority=Priority.MEDIUM,
            type="journey.completed",
            source_product=SourceProduct.CANVAS,
            org_id="org-001",
            org_name="Acme Org",
            recipient_user_id=recipient_id,
            action_url="/canvas/playground?project_id=proj-1001&journey_id=jour-88",
            action_label="View journey",
            entity_id="jour-88",
            entity_type="journey",
            detail_body=(
                "All steps in this journey have been completed successfully.\n\n"
                "The journey output is available for review and the project can proceed "
                "to the next phase."
            ),
            key_details=[
                KeyDetail(label="Journey", value="Q2 API Standards"),
                KeyDetail(label="Your role", value=role),
                KeyDetail(label="Total steps", value="15"),
                KeyDetail(label="Completed at", value="2026-04-10T11:45:00Z"),
                KeyDetail(label="Duration", value="2 hours 45 minutes"),
            ],
            attachments=[
                Attachment(
                    filename="journey-completion-summary.pdf",
                    url="https://storage.example.com/reports/jour-88-summary.pdf",
                    size_bytes=1048576,
                    mime_type="application/pdf",
                )
            ],
            tags=["journey", "completed"],
        )

        async with _canvas_publisher() as publisher:
            await publisher.send(notification)
            print(f"[journey.completed] Published → recipient: {recipient_id} ({role})")


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

EXAMPLES: dict[str, Any] = {
    "task_assigned": publish_task_assigned,
    "step_input_required": publish_step_input_required,
    "step_failed": publish_step_failed,
    "step_hold": publish_step_hold,
    "step_resumed": publish_step_resumed,
    "journey_blocked": publish_journey_blocked,
    "journey_completed": publish_journey_completed,
}


async def run_all() -> None:
    """Publish one notification for each supported event type."""
    for name, fn in EXAMPLES.items():
        print(f"\n--- {name} ---")
        await fn()
    print("\nAll phase-1 event examples published successfully.")


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "all"

    if arg == "all":
        asyncio.run(run_all())
    elif arg in EXAMPLES:
        asyncio.run(EXAMPLES[arg]())
    else:
        print(f"Unknown example: {arg}")
        print(f"Available: all, {', '.join(EXAMPLES)}")
        sys.exit(1)
