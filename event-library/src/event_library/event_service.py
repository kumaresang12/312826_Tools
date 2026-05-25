"""
Kafka event service — schema + emission.

Core classes (EventContext, KafkaEvent, KafkaEventService) are
schema-agnostic and can be used by any module.
"""

import base64
import json
import uuid
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from pydantic import UUID4, BaseModel, Field
from event_library.publish_service import KafkaPublishService

# Soft import: when opentelemetry isn't installed we just log "<otel-not-installed>".
try:
    from opentelemetry import trace as _otel_trace
except Exception:  # pragma: no cover
    _otel_trace = None


def _current_otel_trace_id_hex() -> str:
    """Return the active OTel span's trace_id as 32-char hex, or a marker string."""
    if _otel_trace is None:
        return "<otel-not-installed>"
    try:
        ctx = _otel_trace.get_current_span().get_span_context()
    except Exception:
        return "<no-span>"
    if not ctx or not ctx.is_valid:
        return "<no-span>"
    return format(ctx.trace_id, "032x")


logger = logging.getLogger(__name__)

_VALID_ACTOR_TYPES = {"user", "system", "agent"}
_VALID_STATUSES    = {"success", "failure", "denied", "pending"}


# ── Models ────────────────────────────────────────────────────────────────────

class EventContext(BaseModel):
    """
    Pass whatever your module has. Missing required fields are filled with
    safe defaults before the event is emitted.

    If ``jwt_token`` is provided, tenant_id / region / user_id / trace_id /
    run_id are extracted from it to fill any fields that are still None.
    """

    model_config = {"str_strip_whitespace": True}

    schema_version: Optional[str] = None
    tenant_id:      Optional[str] = None
    region:         Optional[str] = None
    trace_id:       Optional[str] = None
    user_id:        Optional[str] = None
    run_id:         Optional[str] = None
    step_id:        Optional[str] = None
    actor_type:     Optional[str] = None
    workflow_id:    Optional[str] = None
    connector_id:   Optional[str] = Field(None, max_length=128)
    tool_id:        Optional[str] = Field(None, max_length=128)
    artifact_id:    Optional[str] = None
    memory_id:      Optional[str] = None
    asset_id:       Optional[str] = None
    document_id:    Optional[str] = None
    status:         Optional[str] = None
    latency_ms:     Optional[int] = Field(None, ge=0)
    token_count:    Optional[int] = Field(None, ge=0)
    source:         Optional[str] = None  # informational, not forwarded to wire
    jwt_token:      Optional[str] = None  # decoded at emit time, never forwarded to wire


class KafkaEvent(BaseModel):
    """Exact message that lands on the Kafka topic."""

    event_id:       UUID4    = Field(default_factory=uuid.uuid4)
    event_type:     str
    event_category: str
    sub_topic:      str      = ""   # everything after the first dot, e.g. "tool.invoked"
    event_time:     datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    schema_version: str
    tenant_id:      str
    region:         str
    trace_id:       str
    run_id:         str
    user_id:        str
    actor_type:     Optional[str] = None
    step_id:        Optional[str] = None
    workflow_id:    Optional[str] = None
    connector_id:   Optional[str] = None
    tool_id:        Optional[str] = None
    artifact_id:    Optional[str] = None
    memory_id:      Optional[str] = None
    asset_id:       Optional[str] = None
    document_id:    Optional[str] = None
    status:         Optional[str] = None
    error_code:     Optional[str] = None
    latency_ms:     Optional[int] = None
    token_count:    Optional[int] = None
    payload:        Optional[Dict[str, Any]] = None


# ── Internal helpers ──────────────────────────────────────────────────────────

def _decode_jwt_claims(token: str) -> dict:
    """Decode a JWT payload without signature verification. Returns {} on any error."""
    try:
        parts = token.strip().split(".")
        if len(parts) != 3:
            logger.warning("JWT decode skipped: token does not have 3 parts")
            return {}
        payload_b64 = parts[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
        return claims if isinstance(claims, dict) else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("JWT decode failed: %s", exc)
        return {}


def _pick_claim(claims: dict, *keys: str) -> Optional[str]:
    """Return the first non-empty string value found under any of the given claim keys."""
    for k in keys:
        v = claims.get(k)
        if v and isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _extract_realm_from_iss(claims: dict) -> Optional[str]:
    """Extract realm name from the iss claim URL as a tenant_id fallback.
    e.g. 'http://keycloak:8080/realms/riai-sec' → 'riai-sec'
    """
    iss = claims.get("iss", "")
    if not iss or not isinstance(iss, str):
        return None
    parts = iss.split("/realms/")
    if len(parts) == 2 and parts[1].strip():
        return parts[1].strip().split("/")[0]
    return None


def _enrich_from_jwt(ctx: EventContext) -> EventContext:
    """Back-fill any None context fields from the jwt_token claims."""
    if not ctx.jwt_token:
        logger.debug("JWT not found in context — skipping JWT enrichment")
        return ctx

    logger.debug("JWT found — enriching context fields from token claims")
    claims = _decode_jwt_claims(ctx.jwt_token)
    if not claims:
        logger.warning("JWT found but claims are empty — context will not be enriched from JWT")
        return ctx
    patch = {k: v for k, v in {
        "tenant_id": ctx.tenant_id is None and (_pick_claim(claims, "tenant_id") or _extract_realm_from_iss(claims)),
        "region":    ctx.region    is None and _pick_claim(claims, "region", "rgn"),
        "user_id":   ctx.user_id   is None and _pick_claim(claims, "user_id", "sub", "uid", "upn", "preferred_username"),
        "trace_id":  ctx.trace_id  is None and _pick_claim(claims, "trace_id", "x_trace_id"),
        "run_id":    ctx.run_id    is None and _pick_claim(claims, "run_id", "jti"),
    }.items() if v}
    return ctx.model_copy(update=patch) if patch else ctx


def _is_valid_uuid(value: Optional[str]) -> bool:
    """Return True if value is a well-formed UUID string."""
    if not value:
        return False
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


def _sanitise_context(ctx: EventContext) -> EventContext:
    """Replace any missing or invalid required fields with safe defaults."""
    data = ctx.model_dump()

    if not _is_valid_uuid(data.get("run_id")):
        original = data.get("run_id")
        data["run_id"] = str(uuid.uuid4())
        if original:
            logger.warning("run_id '%s' is not a valid UUID — replaced with generated UUID %s", original, data["run_id"])
        else:
            logger.debug("run_id not set — generated fallback run_id=%s", data["run_id"])

    if not _is_valid_uuid(data.get("trace_id")):
        original = data.get("trace_id")
        data["trace_id"] = str(uuid.uuid4())
        if original:
            logger.warning("trace_id '%s' is not a valid UUID — replaced with generated UUID %s", original, data["trace_id"])
        else:
            logger.debug("trace_id not set — generated fallback trace_id=%s", data["trace_id"])

    if data.get("artifact_id") and not _is_valid_uuid(data.get("artifact_id")):
        original = data["artifact_id"]
        data["artifact_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, original))
        logger.warning("artifact_id '%s' is not a valid UUID — converted to deterministic UUID %s", original, data["artifact_id"])

    data["user_id"]        = data.get("user_id")        or "unknown"
    data["schema_version"] = data.get("schema_version") or "1.0.0"
    data["tenant_id"]      = data.get("tenant_id")      or "unknown-tenant"
    region = (data.get("region") or "").lower().strip().replace(" ", "-")
    data["region"]         = region or "unknown-region"
    if data.get("actor_type") not in _VALID_ACTOR_TYPES:
        data["actor_type"] = "system"
    if data.get("status") not in _VALID_STATUSES:
        data["status"] = None
    return EventContext.model_construct(**data)


# ── Service ───────────────────────────────────────────────────────────────────

class KafkaEventService:

    _kafka_service: Optional[KafkaPublishService] = None

    def __init__(self, bootstrap_servers: Optional[str] = None, topic_prefix: Optional[str] = None):
        if not KafkaEventService._kafka_service:
            KafkaEventService._kafka_service = KafkaPublishService(
                bootstrap_servers=bootstrap_servers,
                topic_prefix=topic_prefix,
            )
        self.kafka_service = KafkaEventService._kafka_service

    @staticmethod
    def _build_headers(context: EventContext, event_id: str, event_type: str) -> Dict[str, str]:
        """Build Kafka message headers for routing/correlation without deserialising the payload."""
        trace_hex = (context.trace_id or "").replace("-", "").lower().zfill(32)[:32]
        span_hex  = event_id.replace("-", "").lower()[-16:]
        parts     = event_type.split(".", 1)
        event_cat = parts[0] if parts else event_type
        sub_topic = parts[1] if len(parts) == 2 else ""
        return {
            # PoC RIAI-4579: disabled so opentelemetry-instrumentation-kafka-python
            # can inject the live OTel traceparent into the Kafka producer headers.
            # "traceparent":    f"00-{trace_hex}-{span_hex}-01",
            "event_id":       event_id,
            "event_type":     event_type,
            "sub_topic":      sub_topic,
            "trace_id":       context.trace_id      or "",
            "run_id":         context.run_id         or "",
            "tenant_id":      context.tenant_id      or "",
            "user_id":        context.user_id        or "",
            "region":         context.region         or "",
            "schema_version": context.schema_version or "",
            "ce_specversion": "1.0",
            "ce_type":        event_type,
            "ce_source":      context.source or "unknown",
            "ce_subject":     event_cat,
        }

    async def emit(
        self,
        *,
        event_type: str,
        context: EventContext,
        payload: Optional[Dict[str, Any]] = None,
        key: Optional[str] = None,
        error_code: Optional[str] = None,
    ) -> None:
        """Enrich context from JWT (if present), sanitise, build envelope, and publish."""
        logger.debug("emit: jwt_token %s for event_type=%s", "present" if context.jwt_token else "not present", event_type)
        # PoC diagnostic: log the OTel current span's trace_id BEFORE sanitisation
        # so we can cross-check against (a) the consumer's TRACE-DEBUG line and
        # (b) the trace_id that ends up in the Kafka header / payload.
        logger.info(
            "PRODUCE-TRACE pre-sanitise | event_type=%s | otel_current_trace_id=%s | incoming_context_trace_id=%s",
            event_type,
            _current_otel_trace_id_hex(),
            context.trace_id or "<none>",
        )
        _enriched = _enrich_from_jwt(context)
        if not _enriched.trace_id:
            _otel_hex = _current_otel_trace_id_hex()
            if len(_otel_hex) == 32:  # no caller trace_id → fall back to active OTel span
                _enriched = _enriched.model_copy(update={"trace_id": str(uuid.UUID(_otel_hex))})
        safe_ctx  = _sanitise_context(_enriched)
        parts     = event_type.split(".", 1)
        event_cat = parts[0]
        sub_topic = parts[1] if len(parts) == 2 else ""

        # Spread all context fields directly; add event-specific extras separately
        event = KafkaEvent(
            event_type=event_type,
            event_category=event_cat,
            sub_topic=sub_topic,
            error_code=error_code,
            payload=payload,
            **safe_ctx.model_dump(exclude={"source", "jwt_token"}),
        )

        event_dict = event.model_dump(mode="json")
        logger.info(
            "KafkaEvent dispatching | type=%s | event=%s",
            event_type,
            json.dumps(event_dict, default=str),
        )

        _headers_for_kafka = self._build_headers(safe_ctx, str(event.event_id), event_type)
        # PoC diagnostic: final values that go on the wire. Cross-check on the
        # consumer side against TRACE-DEBUG (header_traceparent_trace_id should
        # equal whatever is in traceparent here once dashes are stripped;
        # payload_trace_id should equal final_payload_trace_id below).
        logger.info(
            "PRODUCE-TRACE on-wire | event_type=%s | event_id=%s | "
            "otel_current_trace_id=%s | final_payload_trace_id=%s | "
            "kafka_header_traceparent=%s",
            event_type,
            str(event.event_id),
            _current_otel_trace_id_hex(),
            event_dict.get("trace_id", "<none>"),
            _headers_for_kafka.get("traceparent", "<none>"),
        )
        await self.kafka_service.publish(
            event_type=event_type,
            event=event_dict,
            key=key or safe_ctx.run_id,
            headers=_headers_for_kafka,
        )
        logger.info("KafkaEvent published: %s | type=%s", event.event_id, event_type)


# ── Public helpers ────────────────────────────────────────────────────────────

def event_context_from_jwt(token: str, **overrides: Any) -> EventContext:
    """
    Build an EventContext from a raw JWT Bearer token.
    Claims are extracted first; keyword overrides take precedence.

    Usage::

        ctx = event_context_from_jwt(
            request.headers["Authorization"].removeprefix("Bearer "),
            tool_id="my_tool",
            actor_type="user",
        )
        await send_event(event_type="tools.tool.invoked", context=ctx, payload={...})
    """
    claims = _decode_jwt_claims(token)
    fields: Dict[str, Any] = {
        "tenant_id": _pick_claim(claims, "tenant_id"),
        "region":    _pick_claim(claims, "region", "rgn"),
        "user_id":   _pick_claim(claims, "user_id", "sub", "uid", "upn", "preferred_username"),
        "trace_id":  _pick_claim(claims, "trace_id", "x_trace_id"),
        "run_id":    _pick_claim(claims, "run_id", "jti"),
    }
    # Drop None JWT values, then apply overrides (skip None overrides)
    fields = {k: v for k, v in fields.items() if v is not None}
    fields.update({k: v for k, v in overrides.items() if v is not None})
    return EventContext(**fields)
