"""Basic smoke tests for reinvention-ai-kafka."""
import pytest
from unittest.mock import AsyncMock, patch
from event_library import send_event, EventContext


@pytest.mark.asyncio
async def test_send_event_calls_publish():
    with patch(
        "event_library.event_service.KafkaEventService.emit",
        new_callable=AsyncMock,
    ) as mock_emit:
        await send_event(
            event_type="tools.tool.invoked",
            context=EventContext(tenant_id="t-1", user_id="u-1"),
            payload={"tool": "test_tool"},
        )
        mock_emit.assert_called_once()


def test_event_context_defaults():
    ctx = EventContext(tenant_id="t-1", user_id="u-1")
    assert ctx.tenant_id == "t-1"
    assert ctx.user_id == "u-1"
