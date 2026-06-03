"""Basic smoke tests for reinvention-ai-kafka."""
import base64
import json
import uuid
import pytest
from unittest.mock import AsyncMock, patch
from event_library import send_event, EventContext
from event_library import event_service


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


@pytest.mark.asyncio
async def test_send_event_preserves_explicit_null_fields_in_kafka_event():
    with patch(
        "event_library.event_service.KafkaPublishService.publish",
        new_callable=AsyncMock,
    ) as mock_publish:
        await send_event(
            event_type="tools.tool.invoked",
            context=EventContext(
                tenant_id=None,
                user_id="u-1",
                trace_id=None,
                run_id=None,
                region=None,
                schema_version=None,
                status=None,
            ),
            payload={},
        )

    _, kwargs = mock_publish.call_args
    assert kwargs["event"]["tenant_id"] is None
    assert kwargs["event"]["trace_id"] is None
    assert str(uuid.UUID(kwargs["event"]["run_id"])) == kwargs["event"]["run_id"]
    assert kwargs["event"]["region"] is None
    assert kwargs["event"]["schema_version"] == "1.0.0"
    assert kwargs["event"]["status"] is None


@pytest.mark.asyncio
async def test_send_event_enriches_tenant_and_region_from_jwt():
    claims = {
        "iss": "https://dev01.riai-le.accenture.com/keycloak/realms/riai-sec",
        "region": "us-east-1",
        "user_id": "user-1",
    }
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8")).decode("ascii").rstrip("=")
    token = f"header.{payload}.signature"

    with patch(
        "event_library.event_service.KafkaPublishService.publish",
        new_callable=AsyncMock,
    ) as mock_publish:
        await send_event(
            event_type="tools.tool.invoked",
            context=EventContext(
                jwt_token=token,
                tenant_id="unknown-tenant",
                region="unknown-region",
            ),
            payload={"tool": "test_tool"},
        )

    _, kwargs = mock_publish.call_args
    assert kwargs["event"]["tenant_id"] == "riai-sec"
    assert kwargs["event"]["region"] == "us-east-1"
    assert kwargs["event"]["user_id"] == "user-1"


def test_event_context_from_jwt_does_not_fill_trace_or_run_id():
    claims = {
        "iss": "https://dev01.riai-le.accenture.com/keycloak/realms/riai-sec",
        "region": "us-east-1",
        "user_id": "user-1",
        "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
        "run_id": "hub-run-123",
    }
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8")).decode("ascii").rstrip("=")
    token = f"header.{payload}.signature"

    ctx = event_service.event_context_from_jwt(token)

    assert ctx.tenant_id is None
    assert ctx.region == "us-east-1"
    assert ctx.user_id == "user-1"
    assert ctx.trace_id is None
    assert ctx.run_id is None


def test_tenant_id_from_jwt_uses_issuer_realm_when_claim_missing():
    claims = {
        "iss": "https://dev01.riai-le.accenture.com/keycloak/realms/riai-sec",
    }

    assert event_service._tenant_id_from_jwt(claims) == "riai-sec"


@pytest.mark.asyncio
async def test_send_event_preserves_trace_and_run_id_without_rewriting():
    body_trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    body_run_id = "hub-run-123"

    with patch(
        "event_library.event_service.KafkaPublishService.publish",
        new_callable=AsyncMock,
    ) as mock_publish:
        await send_event(
            event_type="tools.tool.invoked",
            context=EventContext(
                tenant_id="t-1",
                user_id="u-1",
                trace_id=body_trace_id,
                run_id=body_run_id,
            ),
            payload={"tool": "test_tool"},
        )

    _, kwargs = mock_publish.call_args
    assert kwargs["event"]["trace_id"] == body_trace_id
    assert kwargs["event"]["run_id"] == body_run_id
    assert "traceparent" not in kwargs["headers"]
    assert "trace_id" not in kwargs["headers"]


@pytest.mark.asyncio
async def test_send_event_preserves_active_status():
    with patch(
        "event_library.event_service.KafkaPublishService.publish",
        new_callable=AsyncMock,
    ) as mock_publish:
        await send_event(
            event_type="tools.tool.registered",
            context=EventContext(
                tenant_id="t-1",
                user_id="u-1",
                status="active",
            ),
            payload={"tool_id": "test-tool"},
        )

    _, kwargs = mock_publish.call_args
    assert kwargs["event"]["status"] == "active"


def test_sanitise_context_prefers_otel_trace_id_over_body_trace_id():
    otel_trace_id = int("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", 16)

    class _SpanContext:
        is_valid = True
        trace_id = otel_trace_id

    class _Span:
        @staticmethod
        def get_span_context():
            return _SpanContext()

    with patch(
        "event_library.event_service._otel_trace.get_current_span",
        return_value=_Span(),
    ):
        safe_ctx = event_service._sanitise_context(
            EventContext(
                tenant_id="t-1",
                user_id="u-1",
                trace_id="4bf92f3577b34da6a3ce929d0e0e4736",
            )
        )

    assert safe_ctx.trace_id == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


def test_sanitise_context_uses_body_trace_id_when_otel_trace_missing():
    safe_ctx = event_service._sanitise_context(
        EventContext(
            tenant_id="t-1",
            user_id="u-1",
            trace_id="4bf92f3577b34da6a3ce929d0e0e4736",
        )
    )

    assert safe_ctx.trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"


def test_sanitise_context_leaves_trace_id_null_when_not_provided_anywhere():
    safe_ctx = event_service._sanitise_context(
        EventContext(
            tenant_id="t-1",
            user_id="u-1",
        )
    )

    assert safe_ctx.trace_id is None
