from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import base64

import httpx
import structlog
from dotenv import load_dotenv
from pydantic import BaseModel, Field

from reinvention_ai_tools.mcp_server.schemas.schema_loader import load_schemas_from_folder
from reinvention_ai_tools.mcp_server.tools.standard import ExecutionContext, ToolBase, ToolResult
from reinvention_ai_tools.storage.minio_client import build_download_url, get_object_bytes, upload_bytes
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary import correlated_summary as cs
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.ppt.render import (
    build_presentation_bytes,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.excel_analyser import (
    extraction as excel_extraction,
)
from .evidence import (
    build_evidence_items,
    coerce_document_uploads,
    coerce_document_urls,
    coerce_image_inputs,
    normalize_agent_outputs,
    normalize_chat_history,
)
from .llm import build_structured_context_with_llm, generate_ppt_payload_with_skills

# Load only the repo root .env
load_dotenv(Path(__file__).resolve().parents[4] / ".env")

logger = structlog.get_logger(__name__)

_INPUT_SCHEMA, _OUTPUT_SCHEMA, _ERROR_SCHEMA = load_schemas_from_folder(
    "tools.rfp.generatePresentationClaudeSkills"
)

_METRICS_REQUIRED_KEYS = (
    "processing_status",
    "final_output_type",
    "source_counts",
    "model_policy",
    "coverage_report",
)


def _make_timestamp_suffix() -> str:
    return datetime.now(timezone.utc).strftime("%d%m%Y_%H%M%S")


def _safe_json_dumps(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=True, default=str)
    except Exception:
        return json.dumps(str(value), ensure_ascii=True)


def _decode_base64(value: str) -> bytes | None:
    if not value:
        return None
    try:
        return base64.b64decode(value, validate=True)
    except Exception:
        try:
            return base64.b64decode(value)
        except Exception:
            return None


def _strip_self_from_metrics(obj: Any) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "self":
                continue
            out[k] = _strip_self_from_metrics(v)
        return out
    if isinstance(obj, list):
        return [_strip_self_from_metrics(item) for item in obj]
    return obj


def _ensure_metrics_required_keys(
    metrics_payload: dict[str, Any],
    source_counts: dict[str, Any],
    policy: dict[str, Any] | None,
) -> None:
    if not isinstance(metrics_payload, dict):
        return
    if not isinstance(metrics_payload.get("source_counts"), dict):
        metrics_payload["source_counts"] = dict(source_counts) if isinstance(source_counts, dict) else {}
    if not isinstance(metrics_payload.get("model_policy"), dict):
        metrics_payload["model_policy"] = dict(policy) if isinstance(policy, dict) else {}
    if not isinstance(metrics_payload.get("coverage_report"), dict):
        metrics_payload["coverage_report"] = {}
    if metrics_payload.get("processing_status") not in ("success", "partial", "failure"):
        metrics_payload.setdefault("processing_status", "success")
    if metrics_payload.get("final_output_type") != "pptx":
        metrics_payload.setdefault("final_output_type", "pptx")


def _build_evidence_prompt(evidence_items: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for item in evidence_items:
        source_id = item.get("source_id", "source")
        source_type = item.get("source_type", "unknown")
        modality = item.get("modality", "text")
        raw_text = str(item.get("raw_text", "") or "")
        structured = item.get("structured_data")
        structured_preview = ""
        if isinstance(structured, dict):
            structured_preview = _safe_json_dumps(structured)[:3000]
        block = [
            f"Source ID: {source_id}",
            f"Type: {source_type} / {modality}",
        ]
        if raw_text:
            block.append("Raw text:\n" + raw_text[:12000])
        if structured_preview:
            block.append("Structured data:\n" + structured_preview)
        parts.append("\n".join(block))
    return "\n\n---\n\n".join(parts)


def _enforce_citations_on_structured_context(
    structured: dict[str, Any] | None,
    evidence_items: list[dict[str, Any]],
) -> dict[str, Any]:
    if not isinstance(structured, dict):
        return {}
    allowed_ids = {str(item.get("source_id")) for item in evidence_items if item.get("source_id")}

    def sanitize_item(item: dict[str, Any]) -> dict[str, Any]:
        citations = item.get("citations") if isinstance(item.get("citations"), list) else []
        citations = [c for c in citations if c in allowed_ids]
        inferred = bool(item.get("inferred")) or not citations
        item["citations"] = citations
        item["inferred"] = inferred
        return item

    evidence_statements = structured.get("evidence_statements")
    if isinstance(evidence_statements, list):
        structured["evidence_statements"] = [
            sanitize_item(stmt) for stmt in evidence_statements if isinstance(stmt, dict)
        ]

    slide_topics = structured.get("slide_topics")
    if isinstance(slide_topics, list):
        normalized_topics = []
        for topic in slide_topics:
            if not isinstance(topic, dict):
                continue
            bullets = topic.get("bullets")
            if isinstance(bullets, list):
                topic["bullets"] = [sanitize_item(b) for b in bullets if isinstance(b, dict)]
            normalized_topics.append(topic)
        structured["slide_topics"] = normalized_topics
    return structured


def _normalize_ppt_payload(
    payload: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], int]:
    normalized: list[dict[str, Any]] = []
    inferred_count = 0
    for slide in payload or []:
        if not isinstance(slide, dict):
            continue
        slide_type = str(slide.get("type") or "bullet_standard").strip() or "bullet_standard"
        header = cs._sanitize_header(slide.get("header") or "Slide")
        bullets_raw = slide.get("bullets") or []
        bullets: list[str] = []
        for bullet in bullets_raw if isinstance(bullets_raw, list) else [bullets_raw]:
            if isinstance(bullet, dict):
                text = str(bullet.get("text", "")).strip()
                citations = bullet.get("citations") if isinstance(bullet.get("citations"), list) else []
                inferred = bool(bullet.get("inferred")) or not citations
            else:
                text = str(bullet or "").strip()
                inferred = False
            if not text:
                continue
            if inferred and not text.lower().startswith("<inferred>"):
                text = f"<inferred> {text}"
                inferred_count += 1
            bullets.append(text)
        normalized.append(
            {
                "type": slide_type,
                "header": header,
                "bullets": bullets,
            }
        )
    return normalized, inferred_count


def _fallback_ppt_payload(structured_context: dict[str, Any]) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    topics = structured_context.get("slide_topics") if isinstance(structured_context, dict) else None
    if isinstance(topics, list):
        for topic in topics[:12]:
            if not isinstance(topic, dict):
                continue
            title = str(topic.get("title") or "Slide")
            bullets = topic.get("bullets") or []
            bullet_items = []
            for b in bullets[:6]:
                if not isinstance(b, dict):
                    continue
                text = str(b.get("text", "")).strip()
                inferred = bool(b.get("inferred"))
                if inferred and text and not text.lower().startswith("<inferred>"):
                    text = f"<inferred> {text}"
                if text:
                    bullet_items.append(text)
            payload.append({"type": "bullet_standard", "header": title, "bullets": bullet_items})
    return payload


def _resolve_template_from_inputs(
    params: dict[str, Any],
    *,
    temp_dir: Path,
) -> str | None:
    template_path = str(params.get("template_path") or "").strip()
    if template_path:
        if not Path(template_path).exists():
            raise ValueError(f"Template path not found: {template_path}")
        return template_path

    template_url = str(params.get("template_url") or "").strip()
    template_upload = params.get("template_upload") if isinstance(params.get("template_upload"), dict) else None
    if template_upload:
        filename = str(template_upload.get("filename") or "template.pptx")
        content_b64 = str(template_upload.get("content_base64") or "")
        content = _decode_base64(content_b64) if content_b64 else None
        if content:
            path = temp_dir / filename
            path.write_bytes(content)
            return str(path)

    if template_url:
        minio_path = cs._parse_minio_path(template_url)
        content = None
        if minio_path is not None:
            bucket, key = minio_path
            content = get_object_bytes(bucket, key)
            filename = key.split("/")[-1] or "template.pptx"
        else:
            response = httpx.get(template_url, timeout=30.0)
            response.raise_for_status()
            content = response.content
            filename = template_url.split("/")[-1].split("?")[0] or "template.pptx"
        if content:
            path = temp_dir / filename
            path.write_bytes(content)
            return str(path)

    # Fallback to tool-local template folder
    tool_dir = Path(__file__).resolve().parent
    template_dir = tool_dir / "template"
    if template_dir.exists():
        candidates = list(template_dir.glob("*.potx")) + list(template_dir.glob("*.pptx"))
        if candidates:
            return str(candidates[0])
    return None


class ClaudeSkillsPresentationParams(BaseModel):
    chat_history: list[dict[str, Any]] | None = Field(
        default=None,
        description="Chat context as [{role, content}] items.",
    )
    agent_outputs: dict[str, Any] | list[dict[str, Any]] | None = Field(
        default=None,
        description="Agent outputs containing charts, flow/journey structures, and image references.",
    )
    document_urls: list[str] | None = Field(
        default=None,
        description="Document URLs or MinIO bucket/key paths.",
    )
    document_uploads: list[dict[str, Any]] | None = Field(
        default=None,
        description="Uploaded documents as base64.",
    )
    image_inputs: list[dict[str, Any]] | None = Field(
        default=None,
        description="Image inputs by URL or base64.",
    )
    template_path: str | None = Field(
        default=None,
        description="Optional explicit template path (.pptx/.potx).",
    )
    template_url: str | None = Field(
        default=None,
        description="Optional template URL or MinIO path.",
    )
    template_upload: dict[str, Any] | None = Field(
        default=None,
        description="Optional template upload as base64.",
    )
    filename: str = Field(
        default="claude_skills_presentation.pptx",
        description="Output PPTX filename.",
    )
    tenant_id: str | None = Field(
        default=None,
        description="Optional tenant override used in tool logic.",
    )
    model: str | None = Field(
        default=None,
        description="Claude model override for Foundry (default from env).",
    )
    temperature: float = Field(
        default=0.4,
        description="LLM sampling temperature.",
    )
    max_tokens: int = Field(
        default=4096,
        description="Max LLM output tokens.",
    )
    custom_skill_id: str | None = Field(
        default=None,
        description="Custom Claude skill ID override.",
    )
    custom_skill_version: str | None = Field(
        default=None,
        description="Custom Claude skill version override.",
    )


class ClaudeSkillsPresentationExecutionContext(ExecutionContext):
    params: dict[str, Any] = Field(
        ...,
        description="Provide at least one of: chat_history, agent_outputs, document_urls, document_uploads, image_inputs.",
        json_schema_extra={
            "type": "object",
            "additionalProperties": False,
            "properties": ClaudeSkillsPresentationParams.model_json_schema().get("properties", {}),
            "anyOf": [
                {"required": ["chat_history"]},
                {"required": ["agent_outputs"]},
                {"required": ["document_urls"]},
                {"required": ["document_uploads"]},
                {"required": ["image_inputs"]},
            ],
        },
    )


class ClaudeSkillsPresentationTool(ToolBase):
    """Generate a PPTX using Azure Foundry Claude skills from mixed inputs."""

    NAMESPACE: str = "tools.rfp.generatePresentationClaudeSkills"
    VERSION: str = "1.0.0"
    SCHEMA_VERSION: str = "1.0.0"
    INPUT_SCHEMA: dict[str, Any] | None = _INPUT_SCHEMA
    OUTPUT_SCHEMA: dict[str, Any] | None = _OUTPUT_SCHEMA
    ERROR_SCHEMA: dict[str, Any] | None = _ERROR_SCHEMA or {}
    EXECUTION_CONTEXT_MODEL = ClaudeSkillsPresentationExecutionContext

    async def run(self, ctx: ExecutionContext) -> ToolResult:
        params_raw = ctx.params or {}
        if hasattr(params_raw, "model_dump"):
            params = params_raw.model_dump()
        elif isinstance(params_raw, dict):
            params = params_raw
        else:
            params = {}

        chat_history = normalize_chat_history(params.get("chat_history"))
        agent_outputs = normalize_agent_outputs(params.get("agent_outputs"))
        document_urls = coerce_document_urls(params.get("document_urls"))
        document_uploads = coerce_document_uploads(params.get("document_uploads"))
        image_inputs = coerce_image_inputs(params.get("image_inputs"))

        if not (chat_history or agent_outputs or document_urls or document_uploads or image_inputs):
            raise ValueError(
                "At least one input is required: chat_history, agent_outputs, document_urls, document_uploads, or image_inputs."
            )

        tenant_id = str(params.get("tenant_id") or ctx.tenant_id or "acme").strip() or "acme"
        filename = str(params.get("filename") or "claude_skills_presentation.pptx").strip()
        if not filename.lower().endswith(".pptx"):
            filename = f"{filename}.pptx"

        model = params.get("model")
        temperature = float(params.get("temperature", 0.4))
        max_tokens = int(params.get("max_tokens", 4096))
        custom_skill_id = str(params.get("custom_skill_id") or os.getenv("CLAUDE_CUSTOM_SKILL_ID") or "").strip()
        custom_skill_version = str(params.get("custom_skill_version") or "latest").strip() or "latest"

        ts_suffix = _make_timestamp_suffix()
        path_prefix = f"{self.NAMESPACE}/{tenant_id}/{ts_suffix}"

        evidence_items, source_counts = await build_evidence_items(
            chat_history=chat_history,
            agent_outputs=agent_outputs,
            document_urls=document_urls,
            document_uploads=document_uploads,
            image_inputs=image_inputs,
            artifact_prefix=path_prefix,
            ts_suffix=ts_suffix,
        )

        evidence_prompt = _build_evidence_prompt(evidence_items)
        structured_context: dict[str, Any] | None = None
        try:
            structured_context = await build_structured_context_with_llm(
                prompt_text=evidence_prompt,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except Exception as exc:
            logger.warning("structured_context_llm_failed", error=str(exc))
        structured_context = _enforce_citations_on_structured_context(structured_context, evidence_items)

        skills: list[dict[str, str]] = []
        if custom_skill_id:
            skills.append({"type": "custom", "skill_id": custom_skill_id, "version": custom_skill_version})
        if any(item.get("modality") in ("xlsx", "xls", "csv") for item in evidence_items):
            skills.append({"type": "anthropic", "skill_id": "xlsx", "version": "latest"})
        if any(item.get("modality") in ("docx", "doc") for item in evidence_items):
            skills.append({"type": "anthropic", "skill_id": "docx", "version": "latest"})
        if any(item.get("modality") == "pdf" for item in evidence_items):
            skills.append({"type": "anthropic", "skill_id": "pdf", "version": "latest"})

        template_hint = ""
        if params.get("template_path") or params.get("template_url") or params.get("template_upload"):
            template_hint = "Template provided. Align slide styling to the template when possible."
        ppt_prompt_parts = []
        if structured_context:
            ppt_prompt_parts.append("Structured context:\n" + _safe_json_dumps(structured_context))
        else:
            ppt_prompt_parts.append("Evidence context:\n" + evidence_prompt)
        if template_hint:
            ppt_prompt_parts.append(template_hint)
        ppt_prompt = "\n\n".join(p for p in ppt_prompt_parts if p)
        ppt_payload_response: dict[str, Any] | None = None
        try:
            ppt_payload_response = await generate_ppt_payload_with_skills(
                prompt_text=ppt_prompt,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                skills=skills or None,
            )
        except Exception as exc:
            logger.warning("ppt_payload_llm_failed", error=str(exc))

        raw_payload = ppt_payload_response.get("ppt_payload") if isinstance(ppt_payload_response, dict) else None
        if not isinstance(raw_payload, list):
            raw_payload = _fallback_ppt_payload(structured_context)
        ppt_payload, inferred_count = _normalize_ppt_payload(raw_payload)

        synthesis = {
            "deck_title": ppt_payload_response.get("deck_title") if isinstance(ppt_payload_response, dict) else "",
            "client_name": "",
            "ppt_payload": ppt_payload,
            "correlated_summary": {},
        }

        with tempfile.TemporaryDirectory(prefix="claude_skills_template_") as temp_name:
            temp_dir = Path(temp_name)
            resolved_template_path = _resolve_template_from_inputs(params, temp_dir=temp_dir)
            ppt_bytes, total_slides, deck_title = build_presentation_bytes(
                synthesis,
                template_path=resolved_template_path,
                sanitize_text=lambda v, max_len: cs._sanitize_text(v, max_len=max_len),
                sanitize_header=cs._sanitize_header,
                coerce_clean_list=lambda v, max_items, max_len: cs._coerce_clean_list(
                    v, max_items=max_items, max_len=max_len
                ),
                parse_numeric=excel_extraction.parse_numeric,
                max_bullets_per_slide=10,
                max_bullets_per_slide_blueprint=15,
                show_inferred_in_slide_deck=True,
                inferred_footnote="* Inferred from provided inputs; not stated explicitly.",
            )

        base_name = filename.rsplit(".", 1)[0] if "." in filename else filename
        pptx_filename = f"{base_name}_{ts_suffix}.pptx"
        ppt_upload = upload_bytes(
            content=ppt_bytes,
            filename=pptx_filename,
            prefix=path_prefix,
            bucket=os.getenv("MINIO_BUCKET"),
            content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        )
        if not ppt_upload.get("stored"):
            raise RuntimeError(ppt_upload.get("error") or "Failed to upload PPTX artifact")
        ppt_output_path = f"{ppt_upload['bucket']}/{ppt_upload['key']}"
        ppt_ref = build_download_url(ppt_upload["bucket"], ppt_upload["key"]) or ppt_output_path

        coverage_report = {
            "used_sources": list(
                dict.fromkeys([str(item.get("source_type")) for item in evidence_items if item.get("source_type")])
            ),
            "missing_sources": [],
            "low_confidence_topics": [],
        }

        policy = {
            "model": str(model or os.getenv("ANTHROPIC_FOUNDRY_MODEL") or "claude-opus-4-6-sbx"),
            "custom_skill_id": custom_skill_id,
            "custom_skill_version": custom_skill_version,
        }

        metrics = {
            "location": "minio",
            "processing_status": "success",
            "final_output_type": "pptx",
            "filename": pptx_filename,
            "slides_created": total_slides,
            "title": deck_title,
            "output_path": ppt_output_path,
            "artifact_storage_prefix": path_prefix,
            "bucket": ppt_upload.get("bucket"),
            "key": ppt_upload.get("key"),
            "source_counts": source_counts,
            "model_policy": policy,
            "coverage_report": coverage_report,
            "template_used": bool(resolved_template_path),
            "resolved_template_path": resolved_template_path,
            "inference_marking": {
                "enabled": True,
                "inferred_statements": inferred_count,
            },
            "evidence_stats": {
                "evidence_items_count": len(evidence_items),
            },
            "skills_used": [s.get("skill_id") for s in skills if s.get("skill_id")],
        }

        try:
            metrics_payload = json.loads(_safe_json_dumps(metrics))
        except Exception:
            metrics_payload = {}
        if not isinstance(metrics_payload, dict):
            metrics_payload = {"raw_metrics": str(metrics_payload)}
        metrics_payload = _strip_self_from_metrics(metrics_payload)
        if not isinstance(metrics_payload, dict):
            metrics_payload = {}
        _ensure_metrics_required_keys(metrics_payload, source_counts, policy)
        metrics_payload["self"] = {}

        lineage_record_id = f"lineage_{tenant_id}_{ts_suffix}"
        return ToolResult(
            tool_id=self.NAMESPACE,
            tool_version=self.VERSION,
            schema_version=self.SCHEMA_VERSION,
            artifact_refs=[ppt_ref],
            lineage_record_id=lineage_record_id,
            metrics=metrics_payload,
            bucket=ppt_upload.get("bucket"),
            key=ppt_upload.get("key"),
        )


def create_claude_skills_presentation_tool(
    policy=None,
    artifacts=None,
    lineage=None,
    events=None,
    budgets=None,
    redactor=None,
    artifact_persister=None,
) -> ClaudeSkillsPresentationTool:
    return ClaudeSkillsPresentationTool(
        policy=policy,
        artifacts=artifacts,
        lineage=lineage,
        events=events,
        budgets=budgets,
        redactor=redactor,
        artifact_persister=artifact_persister,
    )
