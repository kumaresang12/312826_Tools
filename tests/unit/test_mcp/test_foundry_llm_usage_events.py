from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from reinvention_ai_tools.mcp_server.services.llm_usage_events import LLMUsageEventContext
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_presentation_claude_skills.llm.calls import (
    extract_context_with_llm,
)


class _FakeFoundryResponse:
    def __init__(self):
        self.id = "msg_123"
        self.model = "claude-3-5-sonnet"
        self.usage = SimpleNamespace(input_tokens=7, output_tokens=8, total_tokens=15)

    def model_dump(self, mode="json"):
        return {
            "id": self.id,
            "model": self.model,
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "total_tokens": self.usage.total_tokens,
            },
        }


class _FakeFoundryStream:
    def __init__(self, texts, response):
        self._texts = texts
        self._response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    @property
    def text_stream(self):
        async def _generator():
            for text in self._texts:
                yield text

        return _generator()

    async def get_final_message(self):
        return self._response


class _FakeMessagesClient:
    def __init__(self, response):
        self._response = response

    def stream(self, **kwargs):
        return _FakeFoundryStream(["Executive ", "briefing"], self._response)


class _FakeFoundryClient:
    def __init__(self, response):
        self.messages = _FakeMessagesClient(response)


@pytest.mark.asyncio
async def test_extract_context_with_llm_emits_foundry_usage_event():
    context = LLMUsageEventContext(
        tenant_id="tenant-1",
        module_name="tools",
        operation_name="extract_context_with_llm",
        tool_id="tools.rfp.generatePresentationClaudeSkills",
        trace_id="11111111-1111-1111-1111-111111111111",
        run_id="22222222-2222-2222-2222-222222222222",
        source_event_id="idem-1",
        idempotency_key="idem-1",
        user_id="user-1",
    )
    mock_send_event = AsyncMock()
    fake_event_library = SimpleNamespace(EventContext=lambda **kwargs: SimpleNamespace(**kwargs), send_event=mock_send_event)

    with patch(
        "reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_presentation_claude_skills.llm.calls._foundry_client",
        new=AsyncMock(return_value=_FakeFoundryClient(_FakeFoundryResponse())),
    ), patch.dict(sys.modules, {"event_library": fake_event_library}):
        result = await extract_context_with_llm(
            prompt_text="Summarize this",
            model=None,
            temperature=0.2,
            max_tokens=256,
            observability_context=context,
        )

    assert result == "Executive briefing"
    mock_send_event.assert_awaited_once()
    payload_sent = mock_send_event.await_args.kwargs["payload"]
    assert payload_sent["provider"] == "ms_foundry"
    assert payload_sent["model_name"] == "claude-3-5-sonnet"
    assert payload_sent["request_id"] == "msg_123"
    assert payload_sent["input_tokens"] == 7
    assert payload_sent["output_tokens"] == 8
    assert payload_sent["total_tokens"] == 15
    assert payload_sent["cost_usd"] == "NA"
    assert payload_sent["cost_status"] == "not_available"
    assert payload_sent["status"] == "success"