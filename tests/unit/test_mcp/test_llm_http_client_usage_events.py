from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from reinvention_ai_tools.mcp_server.services.llm_usage_events import LLMUsageEventContext
from reinvention_ai_tools.mcp_server.tools_jtbd.llm_http_client import async_chat_completion


class _FakeResponse:
    def __init__(self, payload, headers=None, status_code=200):
        self._payload = payload
        self.headers = headers or {}
        self.status_code = status_code
        self.request = httpx.Request("POST", "https://example.test/v1/chat/completions")

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("boom", request=self.request, response=self)


class _FakeAsyncClient:
    def __init__(self, *, response):
        self._response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, *args, **kwargs):
        return self._response


@pytest.mark.asyncio
async def test_async_chat_completion_emits_usage_event_on_success():
    context = LLMUsageEventContext(
        tenant_id="tenant-1",
        module_name="tools",
        operation_name="test_operation",
        tool_id="tools.test",
        trace_id="11111111-1111-1111-1111-111111111111",
        run_id="22222222-2222-2222-2222-222222222222",
        source_event_id="idem-1",
        idempotency_key="idem-1",
        user_id="user-1",
    )
    payload = {
        "id": "req_123",
        "model": "gpt-4.1-mini",
        "choices": [{"message": {"content": "hello", "role": "assistant"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
        "response_cost": 0.0123,
    }
    mock_send_event = AsyncMock()
    fake_event_library = SimpleNamespace(EventContext=lambda **kwargs: SimpleNamespace(**kwargs), send_event=mock_send_event)

    with patch(
        "reinvention_ai_tools.mcp_server.tools_jtbd.llm_http_client.httpx.AsyncClient",
        side_effect=lambda *args, **kwargs: _FakeAsyncClient(response=_FakeResponse(payload, headers={"x-request-id": "req_123"})),
    ), patch.dict(sys.modules, {"event_library": fake_event_library}):
        response = await async_chat_completion(
            model="azure/gpt-4.1-mini",
            messages=[{"role": "user", "content": "hi"}],
            api_base="https://example.test",
            observability_context=context,
        )

    assert response.choices[0].message.content == "hello"
    mock_send_event.assert_awaited_once()
    payload_sent = mock_send_event.await_args.kwargs["payload"]
    assert payload_sent["provider"] == "litellm"
    assert payload_sent["request_id"] == "req_123"
    assert payload_sent["model_name"] == "gpt-4.1-mini"
    assert payload_sent["input_tokens"] == 10
    assert payload_sent["output_tokens"] == 20
    assert payload_sent["total_tokens"] == 30
    assert payload_sent["cost_usd"] == 0.0123
    assert payload_sent["status"] == "success"
    assert payload_sent["user_id_hash"]


@pytest.mark.asyncio
async def test_async_chat_completion_emits_failure_event_on_http_error():
    context = LLMUsageEventContext(
        tenant_id="tenant-1",
        module_name="tools",
        operation_name="test_operation",
        tool_id="tools.test",
        trace_id="11111111-1111-1111-1111-111111111111",
        run_id="22222222-2222-2222-2222-222222222222",
        source_event_id="idem-1",
        idempotency_key="idem-1",
    )
    mock_send_event = AsyncMock()
    fake_event_library = SimpleNamespace(EventContext=lambda **kwargs: SimpleNamespace(**kwargs), send_event=mock_send_event)

    with patch(
        "reinvention_ai_tools.mcp_server.tools_jtbd.llm_http_client.httpx.AsyncClient",
        side_effect=lambda *args, **kwargs: _FakeAsyncClient(response=_FakeResponse({"error": "bad"}, status_code=500)),
    ), patch.dict(sys.modules, {"event_library": fake_event_library}):
        with pytest.raises(httpx.HTTPStatusError):
            await async_chat_completion(
                model="azure/gpt-4.1-mini",
                messages=[{"role": "user", "content": "hi"}],
                api_base="https://example.test",
                observability_context=context,
            )

    mock_send_event.assert_awaited_once()
    payload_sent = mock_send_event.await_args.kwargs["payload"]
    assert payload_sent["provider"] == "litellm"
    assert payload_sent["status"] == "failure"
    assert payload_sent["error_type"] == "HTTPStatusError"


@pytest.mark.asyncio
async def test_async_chat_completion_extracts_cost_from_header():
    """LiteLLM returns cost in x-litellm-response-cost header, not in body."""
    context = LLMUsageEventContext(
        tenant_id="tenant-1",
        module_name="tools",
        operation_name="test_header_cost",
        tool_id="tools.test",
        trace_id="11111111-1111-1111-1111-111111111111",
    )
    payload = {
        "id": "chatcmpl-abc",
        "model": "gpt-5.1-chat",
        "choices": [{"message": {"content": "4", "role": "assistant"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
    }
    mock_send_event = AsyncMock()
    fake_event_library = SimpleNamespace(
        EventContext=lambda **kwargs: SimpleNamespace(**kwargs),
        send_event=mock_send_event,
    )

    with patch(
        "reinvention_ai_tools.mcp_server.tools_jtbd.llm_http_client.httpx.AsyncClient",
        side_effect=lambda *args, **kwargs: _FakeAsyncClient(
            response=_FakeResponse(
                payload,
                headers={"x-litellm-response-cost": "0.00042", "x-request-id": "chatcmpl-abc"},
            )
        ),
    ), patch.dict(sys.modules, {"event_library": fake_event_library}):
        await async_chat_completion(
            model="azure/gpt-5.1-chat",
            messages=[{"role": "user", "content": "2+2"}],
            api_base="https://example.test",
            observability_context=context,
        )

    payload_sent = mock_send_event.await_args.kwargs["payload"]
    assert payload_sent["cost_usd"] == 0.00042
    assert payload_sent["cost_status"] == "available"


@pytest.mark.asyncio
async def test_async_chat_completion_emits_failure_event_on_json_parse_error():
    """If response.json() raises, a failure usage event must still be emitted."""
    context = LLMUsageEventContext(
        tenant_id="tenant-1",
        module_name="tools",
        operation_name="test_json_error",
        tool_id="tools.test",
        trace_id="11111111-1111-1111-1111-111111111111",
        run_id="22222222-2222-2222-2222-222222222222",
        source_event_id="idem-1",
        idempotency_key="idem-1",
    )

    class _BadJsonResponse(_FakeResponse):
        def json(self):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    mock_send_event = AsyncMock()
    fake_event_library = SimpleNamespace(
        EventContext=lambda **kwargs: SimpleNamespace(**kwargs),
        send_event=mock_send_event,
    )

    with patch(
        "reinvention_ai_tools.mcp_server.tools_jtbd.llm_http_client.httpx.AsyncClient",
        side_effect=lambda *args, **kwargs: _FakeAsyncClient(
            response=_BadJsonResponse({}, headers={"x-request-id": "req-456"})
        ),
    ), patch.dict(sys.modules, {"event_library": fake_event_library}):
        with pytest.raises(ValueError, match="Expecting value"):
            await async_chat_completion(
                model="azure/gpt-4.1-mini",
                messages=[{"role": "user", "content": "hi"}],
                api_base="https://example.test",
                observability_context=context,
            )

    mock_send_event.assert_awaited_once()
    payload_sent = mock_send_event.await_args.kwargs["payload"]
    assert payload_sent["status"] == "failure"
    assert payload_sent["error_type"] == "ValueError"
    assert payload_sent["request_id"] == "req-456"
    assert payload_sent["model_name"] == "gpt-4.1-mini"