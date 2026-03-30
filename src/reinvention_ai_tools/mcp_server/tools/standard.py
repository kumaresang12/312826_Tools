"""Standard tool abstraction for consistent registration and execution."""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol

from pydantic import BaseModel, Field, model_serializer
import structlog

logger = structlog.get_logger(__name__)


def strip_self_from_metrics(obj: Any) -> Any:
    """Recursively remove any key named 'self' from dicts (and nested dicts/lists).
    Pydantic and MCP Inspector treat 'self' as reserved and raise Missing required argument when present."""
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            if k == "self":
                continue
            out[k] = strip_self_from_metrics(v)
        return out
    if isinstance(obj, list):
        return [strip_self_from_metrics(item) for item in obj]
    return obj


@dataclass(frozen=True)
class ArtifactPersistenceResult:
    lineage_record_id: Optional[str] = None
    bucket: Optional[str] = None
    key: Optional[str] = None
    artifact_id: Optional[str] = None
    download_url: Optional[str] = None


class ArtifactPersister(Protocol):
    """
    Optional hook to persist tool output as artifact/lineage via backend APIs.
    When provided, ToolBase.execute() will call this after run() when the result
    has bucket+key (e.g. tool uploaded to MinIO).
    """

    async def create_artifact_from_tool_result(
        self,
        ctx: "ExecutionContext",
        result: "ToolResult",
        tool_namespace: str,
        tool_version: str,
    ) -> Optional[ArtifactPersistenceResult]:
        """
        Create artifact and lineage from tool result. Returns lineage_record_id if created.
        """
        ...


class ExecutionContext(BaseModel):
    tenant_id: str
    region: str
    classification_context: str  # CONFIDENTIAL | RESTRICTED
    idempotency_key: str
    trace_id: Optional[str] = None
    hub_run_id: Optional[str] = None
    auth_claims: Dict[str, Any] = Field(default_factory=dict)
    params: Dict[str, Any]


class ToolResult(BaseModel):
    """
    Standard tool response. Serialized as MCP execute 'result'.
    For FastAPI admin invoke API (POST /v1/admin/tools/invoke): when the tool
    uploads to object storage, set bucket and key so admin can build content_uri.
    """
    tool_id: str
    tool_version: str
    schema_version: str
    artifact_refs: List[str]
    lineage_record_id: str
    metrics: Optional[dict] = None
    bucket: Optional[str] = None
    key: Optional[str] = None
    summarised_text: Optional[str] = None  # Optional; used by cumulative summary tool for chat display

    @model_serializer(mode="wrap")
    def _serialize(self, serializer):
        """Omit summarised_text when None so other tools' output is unchanged."""
        data = serializer(self)
        if data.get("summarised_text") is None:
            data = {k: v for k, v in data.items() if k != "summarised_text"}
        return data

    def dict(self, **kwargs: Any) -> dict:
        """Alias for model_dump for Pydantic v2 compatibility.
        If .dict() is invoked on an already-serialized dict (e.g. by FastMCP), return it as-is."""
        if isinstance(self, dict):
            return self
        return self.model_dump(**kwargs)


class ToolBase(ABC):
    """Base class for tools using a standardized execution context."""

    NAMESPACE: str = ""
    VERSION: str = "1.0.0"
    SCHEMA_VERSION: str = "1.0.0"
    INPUT_SCHEMA: Optional[dict] = None
    OUTPUT_SCHEMA: Optional[dict] = None
    ERROR_SCHEMA: Optional[dict] = None
    POLICY_ANNOTATIONS: Optional[dict] = None

    def __init__(
        self,
        policy=None,
        artifacts=None,
        lineage=None,
        events=None,
        budgets=None,
        redactor=None,
        artifact_persister: Optional[ArtifactPersister] = None,
    ):
        self.policy = policy
        self.artifacts = artifacts
        self.lineage = lineage
        self.events = events
        self.budgets = budgets
        self.redactor = redactor
        self.artifact_persister = artifact_persister

    @abstractmethod
    def run(self, ctx: ExecutionContext) -> ToolResult:
        """Implement tool logic and return a ToolResult."""

    async def execute(self, ctx: ExecutionContext) -> ToolResult:
        """Execute tool with governance hooks and lineage tracking."""
        if not ctx.tenant_id or not ctx.region:
            raise ValueError("ExecutionContext must include tenant_id and region.")
        if self.events:
            self.events.emit(
                "tool.invoked",
                {"namespace": self.NAMESPACE, "version": self.VERSION, "trace_id": ctx.trace_id},
            )
        if self.policy:
            self.policy.assert_model_allowed(ctx.classification_context, ctx.region)
        if self.budgets:
            self.budgets.start(ctx)

        result = self.run(ctx)
        if inspect.isawaitable(result):
            result = await result

        payload = result.model_dump() if hasattr(result, "model_dump") else result.dict()
        if self.redactor:
            payload = self.redactor.apply(payload, ctx.classification_context)

        lineage_id: str | None = None
        if self.lineage:
            lineage_id = self.lineage.record(
                tool_id=self.NAMESPACE,
                tool_version=self.VERSION,
                hub_run_id=ctx.hub_run_id,
                inputs=ctx.params,
                policy_decision_ids=self.policy.recent_decisions() if self.policy else [],
            )
        if lineage_id is not None:
            payload["lineage_record_id"] = lineage_id

        # When tool produced an artifact (bucket+key), optionally persist to Postgres (artifact + lineage)
        if self.artifact_persister and result.bucket and result.key:
            try:
                persisted = await self.artifact_persister.create_artifact_from_tool_result(
                    ctx, result, self.NAMESPACE, self.VERSION
                )
                if persisted:
                    if persisted.lineage_record_id:
                        payload["lineage_record_id"] = persisted.lineage_record_id
                    if persisted.bucket and persisted.key:
                        output_path = f"{persisted.bucket}/{persisted.key}"
                        payload["bucket"] = persisted.bucket
                        payload["key"] = persisted.key
                        metrics = payload.get("metrics")
                        if not isinstance(metrics, dict):
                            metrics = {}
                        metrics["bucket"] = persisted.bucket
                        metrics["key"] = persisted.key
                        metrics["output_path"] = output_path
                        payload["metrics"] = metrics

                        new_ref = persisted.download_url or output_path
                        artifact_refs = payload.get("artifact_refs")
                        if isinstance(artifact_refs, list):
                            if artifact_refs:
                                old_path = None
                                if result.bucket and result.key:
                                    old_path = f"{result.bucket}/{result.key}"
                                updated_refs: list[str] = []
                                replaced = False
                                for ref in artifact_refs:
                                    if old_path and isinstance(ref, str) and old_path in ref:
                                        if not replaced:
                                            updated_refs.append(new_ref)
                                            replaced = True
                                        continue
                                    updated_refs.append(ref)
                                if not replaced:
                                    updated_refs.insert(0, new_ref)
                                payload["artifact_refs"] = updated_refs
                            else:
                                payload["artifact_refs"] = [new_ref]
                        else:
                            payload["artifact_refs"] = [new_ref]
            except Exception as exc:
                logger.exception(
                    "artifact_persistence_failed",
                    tool=self.NAMESPACE,
                    tool_version=self.VERSION,
                    tenant_id=ctx.tenant_id,
                    region=ctx.region,
                    bucket=result.bucket,
                    key=result.key,
                    idempotency_key=ctx.idempotency_key,
                    trace_id=ctx.trace_id,
                )
                metrics = payload.get("metrics")
                if not isinstance(metrics, dict):
                    metrics = {}
                metrics.setdefault("artifact_persistence", {})
                if isinstance(metrics.get("artifact_persistence"), dict):
                    metrics["artifact_persistence"].update(
                        {"status": "failed", "error": str(exc)}
                    )
                payload["metrics"] = metrics

        if self.events:
            self.events.emit("tool.completed", {"namespace": self.NAMESPACE, "version": self.VERSION})

        # Strip nested "self" keys from metrics (LLM can emit them); then ensure top-level metrics.self
        # is present so MCP Inspector's required field metrics.self is satisfied.
        if isinstance(payload.get("metrics"), dict):
            payload["metrics"] = strip_self_from_metrics(payload["metrics"])
            payload["metrics"]["self"] = {}

        return ToolResult(**payload)
