from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reinvention_ai_tools.mcp_server.services.llm_usage_events import LLMUsageEventContext
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_presentation_claude_skills.llm.calls import (
    extract_context_with_llm,
)


class _FakeStreamChunk:
    """Simulates an OpenAI streaming chunk with optional usage."""

    def __init__(self, content: str | None = None, usage=None, chunk_id: str | None = None):
        self.id = chunk_id
        self.usage = usage
        if content is not None:
            delta = SimpleNamespace(content=content)
            self.choices = [SimpleNamespace(delta=delta)]
        else:
            self.choices = []


class _FakeAsyncStream:
    """Async iterator simulating openai streaming response with usage in final chunk."""

    def __init__(self, texts: list[str], usage):
        self._texts = texts
        self._usage = usage

    def __aiter__(self):
        return self._generate()

    async def _generate(self):
        for text in self._texts:
            yield _FakeStreamChunk(content=text, chunk_id="chatcmpl-123")
        # Final chunk with usage
        yield _FakeStreamChunk(usage=self._usage, chunk_id="chatcmpl-123")


@pytest.mark.asyncio
async def test_extract_context_with_llm_emits_litellm_usage_event():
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

    fake_usage = SimpleNamespace(prompt_tokens=7, completion_tokens=8, total_tokens=15)
    fake_stream = _FakeAsyncStream(["Executive ", "briefing"], fake_usage)

    mock_client_instance = MagicMock()
    mock_client_instance.chat.completions.create = AsyncMock(return_value=fake_stream)

    mock_emit = AsyncMock()

    env_vars = {
        "CLAUDE_LITELLM_MODEL": "azure-claude-sonnet-4-6",
        "LLM_API_BASE": "http://localhost:4000",
        "LLM_API_KEY": "test-key",
    }

    with patch.dict(os.environ, env_vars), \
         patch(
             "reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_presentation_claude_skills.llm.calls.AsyncOpenAI",
             return_value=mock_client_instance,
         ), \
         patch(
             "reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_presentation_claude_skills.llm.calls.emit_llm_usage_event",
             mock_emit,
         ):
        result = await extract_context_with_llm(
            prompt_text="Summarize this",
            temperature=0.2,
            max_tokens=256,
            observability_context=context,
        )

    assert result == "Executive briefing"
    mock_emit.assert_awaited_once()
    call_kwargs = mock_emit.await_args.kwargs
    assert call_kwargs["provider"] == "litellm"
    assert call_kwargs["model_name"] == "azure-claude-sonnet-4-6"
    assert call_kwargs["request_id"] == "chatcmpl-123"
    assert call_kwargs["input_tokens"] == 7
    assert call_kwargs["output_tokens"] == 8
    assert call_kwargs["total_tokens"] == 15
    assert call_kwargs["cost_usd"] == "NA"
    assert call_kwargs["cost_status"] == "not_available"
    assert call_kwargs["status"] == "success"