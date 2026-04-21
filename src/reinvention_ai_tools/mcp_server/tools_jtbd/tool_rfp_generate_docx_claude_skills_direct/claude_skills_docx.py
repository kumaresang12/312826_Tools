from __future__ import annotations

import base64
import json
import mimetypes
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import structlog
from dotenv import load_dotenv
from pydantic import BaseModel, Field

from reinvention_ai_tools.mcp_server.schemas.schema_loader import load_schemas_from_folder
from reinvention_ai_tools.mcp_server.tools.standard import ExecutionContext, ToolBase, ToolResult
from reinvention_ai_tools.storage.minio_client import build_download_url, get_object_bytes, upload_bytes

from . import shared as cs
from .evidence import (
    build_evidence_items,
    coerce_document_uploads,
    coerce_document_urls,
    coerce_image_inputs,
    normalize_agent_outputs,
    normalize_chat_history,
)
from .llm import (
    build_structured_context_with_llm,
    generate_docx_with_skills,
    upload_file_to_foundry,
)

# Load .env (cwd first), then repo root
load_dotenv()
load_dotenv(Path(__file__).resolve().parents[5] / ".env")

logger = structlog.get_logger(__name__)

DOCX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_INPUT_SCHEMA, _OUTPUT_SCHEMA, _ERROR_SCHEMA = load_schemas_from_folder(
    "tools.rfp.generateDocxClaudeSkillsDirect"
)


def _make_timestamp_suffix() -> str:
    """Return a stable UTC timestamp suffix for artifact naming."""
    return datetime.now(timezone.utc).strftime("%d%m%Y_%H%M%S")


def _safe_json_dumps(value: Any) -> str:
    """Serialize arbitrary values to JSON for prompts and metrics."""
    try:
        return json.dumps(value, ensure_ascii=True, default=str)
    except Exception:
        return json.dumps(str(value), ensure_ascii=True)


def _decode_base64(value: str) -> bytes | None:
    """Decode base64 content defensively."""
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
    """Remove recursive self payloads from metrics before returning ToolResult."""
    if isinstance(obj, dict):
        return {k: _strip_self_from_metrics(v) for k, v in obj.items() if k != "self"}
    if isinstance(obj, list):
        return [_strip_self_from_metrics(item) for item in obj]
    return obj


def _ensure_metrics_required_keys(
    metrics_payload: dict[str, Any],
    source_counts: dict[str, Any],
    policy: dict[str, Any] | None,
) -> None:
    """Backfill metrics required by the tool output schema."""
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
    if metrics_payload.get("final_output_type") != "docx":
        metrics_payload["final_output_type"] = "docx"


def _build_evidence_prompt(evidence_items: list[dict[str, Any]]) -> str:
    """Assemble a compact evidence prompt for the LLM."""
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
        block = [f"Source ID: {source_id}", f"Type: {source_type} / {modality}"]
        if raw_text:
            block.append("Raw text:\n" + raw_text[:12000])
        if structured_preview:
            block.append("Structured data:\n" + structured_preview)
        parts.append("\n".join(block))
    return "\n\n---\n\n".join(parts)


def _sanitize_cited_item(item: Any, allowed_ids: set[str]) -> dict[str, Any] | None:
    """Normalize a cited text block so renderer and metrics can trust its shape."""
    if isinstance(item, dict):
        text = str(item.get("text") or "").strip()
        citations_raw = item.get("citations") if isinstance(item.get("citations"), list) else []
        citations = [str(c) for c in citations_raw if str(c) in allowed_ids]
        inferred = bool(item.get("inferred")) or not citations
    else:
        text = str(item or "").strip()
        citations = []
        inferred = bool(text)
    if not text:
        return None
    return {"text": text, "citations": citations, "inferred": inferred}


def _sanitize_table(table: Any, allowed_ids: set[str]) -> dict[str, Any] | None:
    """Normalize an LLM-produced table structure for DOCX rendering."""
    if not isinstance(table, dict):
        return None
    headers = table.get("headers") if isinstance(table.get("headers"), list) else []
    rows = table.get("rows") if isinstance(table.get("rows"), list) else []
    if not headers or not rows:
        return None
    citations_raw = table.get("citations") if isinstance(table.get("citations"), list) else []
    citations = [str(c) for c in citations_raw if str(c) in allowed_ids]
    return {
        "title": str(table.get("title") or "").strip(),
        "headers": [str(header or "").strip() for header in headers[:8]],
        "rows": [
            [str(value or "").strip() for value in row[:8]]
            for row in rows[:20]
            if isinstance(row, list) and any(str(value or "").strip() for value in row)
        ],
        "citations": citations,
        "inferred": bool(table.get("inferred")) or not citations,
    }


def _sanitize_sections(value: Any, allowed_ids: set[str]) -> list[dict[str, Any]]:
    """Normalize section-like payloads from the LLM or fallback builder."""
    if not isinstance(value, list):
        return []
    sections: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        heading = str(item.get("heading") or item.get("title") or "Section").strip() or "Section"
        paragraphs = [
            block for block in (
                _sanitize_cited_item(paragraph, allowed_ids)
                for paragraph in (item.get("paragraphs") if isinstance(item.get("paragraphs"), list) else [])
            )
            if block
        ]
        bullets_source = item.get("bullets") if isinstance(item.get("bullets"), list) else []
        bullets = [
            block for block in (
                _sanitize_cited_item(bullet, allowed_ids) for bullet in bullets_source
            )
            if block
        ]
        if not paragraphs:
            paragraphs = [
                block for block in (
                    _sanitize_cited_item(paragraph, allowed_ids)
                    for paragraph in (item.get("key_points") if isinstance(item.get("key_points"), list) else [])
                )
                if block
            ]
        tables = [
            normalized for normalized in (
                _sanitize_table(table, allowed_ids)
                for table in (item.get("tables") if isinstance(item.get("tables"), list) else [])
            )
            if normalized
        ]
        image_refs = [
            str(ref).strip()
            for ref in (item.get("image_refs") if isinstance(item.get("image_refs"), list) else [])
            if str(ref).strip()
        ]
        if not (paragraphs or bullets or tables or image_refs):
            continue
        sections.append(
            {
                "heading": heading,
                "paragraphs": paragraphs,
                "bullets": bullets,
                "tables": tables,
                "image_refs": image_refs,
            }
        )
    return sections


def _sanitize_document_payload(
    payload: dict[str, Any] | None,
    evidence_items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Enforce citation integrity and renderer-friendly structure on LLM output."""
    if not isinstance(payload, dict):
        return {}
    allowed_ids = {str(item.get("source_id")) for item in evidence_items if item.get("source_id")}
    evidence_statements = payload.get("evidence_statements") if isinstance(payload.get("evidence_statements"), list) else []
    payload["evidence_statements"] = [
        block for block in (
            _sanitize_cited_item(statement, allowed_ids) for statement in evidence_statements
        )
        if block
    ]
    payload["sections"] = _sanitize_sections(payload.get("sections"), allowed_ids)
    payload["appendices"] = _sanitize_sections(payload.get("appendices"), allowed_ids)
    return payload


def _fallback_document_payload(structured_context: dict[str, Any]) -> dict[str, Any]:
    """Build a conservative document payload when the final LLM draft is unavailable."""
    summary = structured_context.get("summary") if isinstance(structured_context.get("summary"), dict) else {}
    title = str(summary.get("business_objective") or "Generated Document").strip() or "Generated Document"
    executive_summary = []
    for statement in structured_context.get("evidence_statements") if isinstance(structured_context.get("evidence_statements"), list) else []:
        if not isinstance(statement, dict):
            continue
        executive_summary.append(
            {
                "text": str(statement.get("text") or "").strip(),
                "citations": statement.get("citations") if isinstance(statement.get("citations"), list) else [],
                "inferred": bool(statement.get("inferred")),
            }
        )
        if len(executive_summary) >= 5:
            break

    sections = []
    for section in structured_context.get("sections") if isinstance(structured_context.get("sections"), list) else []:
        if not isinstance(section, dict):
            continue
        sections.append(
            {
                "heading": str(section.get("heading") or section.get("title") or "Section").strip() or "Section",
                "paragraphs": section.get("paragraphs") if isinstance(section.get("paragraphs"), list) else [],
                "bullets": section.get("bullets") if isinstance(section.get("bullets"), list) else [],
                "tables": section.get("tables") if isinstance(section.get("tables"), list) else [],
                "image_refs": section.get("image_refs") if isinstance(section.get("image_refs"), list) else [],
            }
        )

    if not sections:
        key_themes = summary.get("key_themes") if isinstance(summary.get("key_themes"), list) else []
        if key_themes:
            sections.append(
                {
                    "heading": "Key Themes",
                    "paragraphs": [],
                    "bullets": [{"text": str(theme), "citations": [], "inferred": True} for theme in key_themes[:8]],
                    "tables": [],
                    "image_refs": [],
                }
            )

    return {
        "document_title": title,
        "executive_summary": executive_summary,
        "sections": sections,
        "appendices": [],
    }


async def _fetch_url_bytes(url: str) -> tuple[bytes, str, str]:
    """Fetch bytes from URL or MinIO bucket/key. Returns content, filename, and content type."""
    minio_path = cs._parse_minio_path(url)
    if minio_path is not None:
        bucket, key = minio_path
        content = get_object_bytes(bucket, key) or b""
        filename = key.split("/")[-1] or "download"
        content_type = cs._content_type_from_filename(filename)
        return content, filename, content_type

    response = httpx.get(url, timeout=30.0)
    response.raise_for_status()
    content = response.content or b""
    content_disposition = str(response.headers.get("content-disposition", "")).strip()
    filename = cs._filename_from_content_disposition(content_disposition) or url.split("/")[-1].split("?")[0] or "download"
    content_type = str(response.headers.get("content-type", "")).lower() or cs._content_type_from_filename(filename)
    return content, filename, content_type


def _select_skill_ids_from_filenames(filenames: list[str]) -> list[str]:
    exts = {Path(name).suffix.lower() for name in filenames if name}
    skill_ids: set[str] = {"docx"}
    if exts.intersection({".xls", ".xlsx", ".csv"}):
        skill_ids.add("xlsx")
    if exts.intersection({".pdf"}):
        skill_ids.add("pdf")
    return sorted(skill_ids)


class ClaudeSkillsDocxParams(BaseModel):
    chat_history: list[dict[str, Any]] | None = Field(default=None, description="Chat context as [{role, content}] items.")
    agent_outputs: dict[str, Any] | list[dict[str, Any]] | None = Field(
        default=None,
        description="Agent outputs containing charts, flow structures, and evidence-rich payloads.",
    )
    document_urls: list[str] | None = Field(default=None, description="Document URLs or MinIO bucket/key paths.")
    document_uploads: list[dict[str, Any]] | None = Field(default=None, description="Uploaded documents as base64.")
    image_inputs: list[dict[str, Any]] | None = Field(default=None, description="Image inputs by URL or base64.")
    template_path: str | None = Field(default=None, description="Optional explicit template path (.docx/.dotx).")
    template_url: str | None = Field(default=None, description="Optional template URL or MinIO path.")
    template_upload: dict[str, Any] | None = Field(default=None, description="Optional template upload as base64.")
    filename: str = Field(default="claude_skills_document.docx", description="Output DOCX filename.")
    tenant_id: str | None = Field(default=None, description="Optional tenant override used in tool logic.")
    model: str | None = Field(
        default=None,
        description="Ignored. Model is resolved from .env only (ANTHROPIC_FOUNDRY_MODEL/CLAUDE_FOUNDRY_MODEL).",
    )
    temperature: float = Field(default=0.4, description="LLM sampling temperature.")
    max_tokens: int = Field(default=4096, description="Max LLM output tokens.")
    generation_mode: str = Field(
        default="direct",
        description="Deprecated. Direct Claude skills DOCX generation is always used.",
    )
    custom_skill_id: str | None = Field(default=None, description="Reserved for future custom skill support.")
    custom_skill_version: str | None = Field(default=None, description="Reserved for future custom skill support.")


class ClaudeSkillsDocxExecutionContext(ExecutionContext):
    params: dict[str, Any] = Field(
        ...,
        description="Provide at least one of: chat_history, agent_outputs, document_urls, document_uploads, image_inputs.",
        json_schema_extra={
            "type": "object",
            "additionalProperties": False,
            "properties": ClaudeSkillsDocxParams.model_json_schema().get("properties", {}),
            "anyOf": [
                {"required": ["chat_history"]},
                {"required": ["agent_outputs"]},
                {"required": ["document_urls"]},
                {"required": ["document_uploads"]},
                {"required": ["image_inputs"]},
            ],
        },
    )


class ClaudeSkillsDocxDirectTool(ToolBase):
    """Generate a DOCX directly via Azure Foundry Claude skills from mixed inputs."""

    NAMESPACE: str = "tools.rfp.generateDocxClaudeSkillsDirect"
    VERSION: str = "1.0.0"
    SCHEMA_VERSION: str = "1.0.0"
    INPUT_SCHEMA: dict[str, Any] | None = _INPUT_SCHEMA
    OUTPUT_SCHEMA: dict[str, Any] | None = _OUTPUT_SCHEMA
    ERROR_SCHEMA: dict[str, Any] | None = _ERROR_SCHEMA or {}
    EXECUTION_CONTEXT_MODEL = ClaudeSkillsDocxExecutionContext

    async def run(self, ctx: ExecutionContext) -> ToolResult:
        """Execute the direct DOCX tool end-to-end from evidence extraction to artifact upload."""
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
        filename = str(params.get("filename") or "claude_skills_document.docx").strip()
        if not filename.lower().endswith(".docx"):
            filename = f"{filename}.docx"

        model_env = os.getenv("ANTHROPIC_FOUNDRY_MODEL") or os.getenv("CLAUDE_FOUNDRY_MODEL") or ""
        temperature = float(params.get("temperature", 0.4))
        max_tokens = int(params.get("max_tokens", 4096))
        generation_mode = "direct"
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
        structured_context: dict[str, Any] = {}
        try:
            structured_context = await build_structured_context_with_llm(
                prompt_text=evidence_prompt,
                model=None,
                temperature=temperature,
                max_tokens=max_tokens,
            ) or {}
        except Exception as exc:
            logger.warning("structured_context_llm_failed", error=str(exc))
        structured_context = _sanitize_document_payload(structured_context, evidence_items)

        upload_candidates: list[dict[str, Any]] = []
        uploaded_filenames: list[str] = []

        template_upload = params.get("template_upload") if isinstance(params.get("template_upload"), dict) else None
        if template_upload:
            template_name = str(template_upload.get("filename") or "template.docx").strip() or "template.docx"
            content_b64 = str(template_upload.get("content_base64") or "")
            content = _decode_base64(content_b64) if content_b64 else None
            if content:
                upload_candidates.append(
                    {
                        "filename": template_name,
                        "content": content,
                        "content_type": str(template_upload.get("content_type") or "") or cs._content_type_from_filename(template_name),
                        "is_template": True,
                    }
                )

        template_path = str(params.get("template_path") or "").strip()
        if template_path:
            path = Path(template_path)
            if not path.exists():
                raise ValueError(f"Template path not found: {template_path}")
            upload_candidates.append(
                {
                    "filename": path.name,
                    "content": path.read_bytes(),
                    "content_type": cs._content_type_from_filename(path.name),
                    "is_template": True,
                }
            )

        template_url = str(params.get("template_url") or "").strip()
        if template_url:
            content, resolved_name, _ = await _fetch_url_bytes(template_url)
            if content:
                upload_candidates.append(
                    {
                        "filename": resolved_name,
                        "content": content,
                        "content_type": cs._content_type_from_filename(resolved_name),
                        "is_template": True,
                    }
                )

        for upload in document_uploads:
            content = upload.get("content") or b""
            if not content:
                continue
            filename_value = str(upload.get("filename") or "upload.bin")
            upload_candidates.append(
                {
                    "filename": filename_value,
                    "content": content,
                    "content_type": upload.get("content_type") or cs._content_type_from_filename(filename_value),
                    "is_template": False,
                }
            )

        for url in document_urls:
            try:
                content, resolved_name, content_type = await _fetch_url_bytes(url)
            except Exception as exc:
                logger.warning("document_url_fetch_failed", url=url, error=str(exc))
                continue
            if content:
                upload_candidates.append(
                    {
                        "filename": resolved_name,
                        "content": content,
                        "content_type": content_type,
                        "is_template": False,
                    }
                )

        for image in image_inputs:
            url = image.get("url")
            content = image.get("content")
            if url:
                try:
                    content_bytes, resolved_name, content_type = await _fetch_url_bytes(url)
                except Exception as exc:
                    logger.warning("image_url_fetch_failed", url=url, error=str(exc))
                    continue
                if content_bytes:
                    upload_candidates.append(
                        {
                            "filename": resolved_name,
                            "content": content_bytes,
                            "content_type": content_type,
                            "is_template": False,
                        }
                    )
                continue
            if content:
                image_name = str(image.get("filename") or "image.png")
                guessed = mimetypes.guess_type(image_name)[0] or "image/png"
                upload_candidates.append(
                    {
                        "filename": image_name,
                        "content": content,
                        "content_type": str(image.get("content_type") or guessed),
                        "is_template": False,
                    }
                )

        container_upload_ids: list[str] = []
        for candidate in upload_candidates:
            file_id = await upload_file_to_foundry(
                filename=candidate["filename"],
                content=candidate["content"],
                content_type=candidate.get("content_type"),
            )
            container_upload_ids.append(file_id)
            uploaded_filenames.append(candidate["filename"])

        skill_ids = _select_skill_ids_from_filenames(uploaded_filenames)
        skills: list[dict[str, str]] = []
        if custom_skill_id:
            skills.append({"type": "custom", "skill_id": custom_skill_id, "version": custom_skill_version})
        for skill_id in skill_ids:
            skills.append({"type": "anthropic", "skill_id": skill_id, "version": "latest"})

        document_prompt_parts = [
            "Generate a professionally formatted DOCX report artifact.",
            "Use only the provided evidence; do not add facts, names, metrics, or dates.",
            "Use executive structure: title, executive summary, main sections, and appendices when applicable.",
            (
                "This is NOT a generic capability demo. Do NOT produce placeholder/sample content such as "
                "'Document Generation Capability Report', 'Lorem Ipsum', 'docx-js', 'Node.js', or generic throughput examples."
            ),
            (
                "Ground the document in the provided business context and evidence. Include concrete, evidence-backed "
                "facts (numbers, timelines, costs, objectives) and avoid synthetic examples."
            ),
        ]
        if any(c.get("is_template") for c in upload_candidates):
            document_prompt_parts.append("Use the attached Word template for style/layout if possible.")
        if structured_context:
            document_prompt_parts.append("Structured context:\n" + _safe_json_dumps(structured_context))
        else:
            document_prompt_parts.append("Evidence context:\n" + evidence_prompt)
        document_prompt = "\n\n".join(part for part in document_prompt_parts if part)

        try:
            docx_bytes, generated_filename = await generate_docx_with_skills(
                prompt_text=document_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                skills=skills or None,
                container_uploads=container_upload_ids or None,
            )
        except Exception as exc:
            logger.warning("direct_docx_generation_failed", error=str(exc))
            raise

        base_name = filename.rsplit(".", 1)[0] if "." in filename else filename
        output_name = generated_filename or f"{base_name}.docx"
        base_name = output_name.rsplit(".", 1)[0] if "." in output_name else output_name
        docx_filename = f"{base_name}_{ts_suffix}.docx"
        doc_upload = upload_bytes(
            content=docx_bytes,
            filename=docx_filename,
            prefix=path_prefix,
            bucket=os.getenv("MINIO_BUCKET"),
            content_type=DOCX_MIME_TYPE,
        )
        if not doc_upload.get("stored"):
            raise RuntimeError(doc_upload.get("error") or "Failed to upload DOCX artifact")

        doc_output_path = f"{doc_upload['bucket']}/{doc_upload['key']}"
        doc_ref = build_download_url(doc_upload["bucket"], doc_upload["key"]) or doc_output_path

        coverage_report = {
            "used_sources": list(
                dict.fromkeys([str(item.get("source_type")) for item in evidence_items if item.get("source_type")])
            ),
            "missing_sources": [],
            "low_confidence_topics": [],
        }
        policy = {
            "model": str(model_env),
            "custom_skill_id": custom_skill_id,
            "custom_skill_version": custom_skill_version,
        }

        metrics = {
            "location": "minio",
            "processing_status": "success",
            "final_output_type": "docx",
            "filename": docx_filename,
            "title": "",
            "output_path": doc_output_path,
            "artifact_storage_prefix": path_prefix,
            "bucket": doc_upload.get("bucket"),
            "key": doc_upload.get("key"),
            "source_counts": source_counts,
            "model_policy": policy,
            "coverage_report": coverage_report,
            "template_used": any(c.get("is_template") for c in upload_candidates),
            "resolved_template_path": None,
            "generation_mode": generation_mode,
            "inference_marking": {
                "enabled": True,
                "inferred_statements": 0,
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
            artifact_refs=[doc_ref],
            lineage_record_id=lineage_record_id,
            metrics=metrics_payload,
            bucket=doc_upload.get("bucket"),
            key=doc_upload.get("key"),
        )


def create_claude_skills_docx_direct_tool(
    policy=None,
    artifacts=None,
    lineage=None,
    events=None,
    budgets=None,
    redactor=None,
    artifact_persister=None,
) -> ClaudeSkillsDocxDirectTool:
    """Factory for ToolBase registration."""
    return ClaudeSkillsDocxDirectTool(
        policy=policy,
        artifacts=artifacts,
        lineage=lineage,
        events=events,
        budgets=budgets,
        redactor=redactor,
        artifact_persister=artifact_persister,
    )