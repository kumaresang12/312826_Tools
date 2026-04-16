from __future__ import annotations

import json
import os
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
from . import shared as cs
from .evidence import (
    build_evidence_items,
    coerce_document_uploads,
    coerce_document_urls,
    coerce_image_inputs,
    normalize_agent_outputs,
    normalize_chat_history,
)
from .llm import extract_context_with_llm, generate_ppt_with_skills, upload_file_to_foundry
from .llm.calls import CODE_EXECUTION_TOOL

# Load .env (cwd first), then repo root
load_dotenv()
load_dotenv(Path(__file__).resolve().parents[5] / ".env")

logger = structlog.get_logger(__name__)

# ── Evidence prompt limits ───────────────────────────────────────────
_MAX_EVIDENCE_PROMPT_CHARS = 200_000  # ~50K tokens

_INPUT_SCHEMA, _OUTPUT_SCHEMA, _ERROR_SCHEMA = load_schemas_from_folder(
    "tools.rfp.generatePresentationClaudeSkills"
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


def _build_evidence_prompt(
    evidence_items: list[dict[str, Any]],
) -> str:
    """Build a text prompt from evidence items for the context extraction LLM.

    All evidence content is included inline since documents are no longer
    uploaded to Foundry — context is extracted locally first.

    Document sources get a larger raw_text budget (12K) than chat/agent
    sources (6K) because their content density is higher and the context
    extraction LLM can handle the full 200K-char budget.
    """
    parts: list[str] = []

    for item in evidence_items:
        source_id = item.get("source_id", "source")
        source_type = item.get("source_type", "unknown")
        modality = item.get("modality", "text")
        raw_text = str(item.get("raw_text", "") or "")
        structured = item.get("structured_data")

        # Documents get a larger text budget for richer extraction
        is_document = source_type in (
            "document_url", "document_upload",
        )
        text_limit = 12_000 if is_document else 6_000
        structured_limit = 4_000 if is_document else 2_000

        block = [
            f"Source ID: {source_id}",
            f"Type: {source_type} / {modality}",
        ]

        if raw_text:
            block.append("Content:\n" + raw_text[:text_limit])
        if isinstance(structured, dict):
            structured_preview = _safe_json_dumps(
                structured
            )[:structured_limit]
            if structured_preview:
                block.append("Structured data:\n" + structured_preview)

        parts.append("\n".join(block))

    result = "\n\n---\n\n".join(parts)
    if len(result) > _MAX_EVIDENCE_PROMPT_CHARS:
        result = (
            result[:_MAX_EVIDENCE_PROMPT_CHARS]
            + "\n\n[WARNING: Evidence was truncated due to size. "
            "Some source content may be missing. Mark any gaps "
            "with '* ' to indicate inferred information.]"
        )
    return result


def _estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 chars per token)."""
    return len(text) // 4


async def _fetch_url_bytes(url: str) -> tuple[bytes, str, str]:
    """Fetch bytes from URL or MinIO bucket/key. Returns (content, filename, content_type)."""
    minio_path = cs._parse_minio_path(url)
    if minio_path is not None:
        bucket, key = minio_path
        content = get_object_bytes(bucket, key) or b""
        filename = key.split("/")[-1] or "download"
        content_type = cs._content_type_from_filename(filename)
        return content, filename, content_type

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.get(url)
        response.raise_for_status()
    content = response.content or b""
    content_disposition = str(response.headers.get("content-disposition", "")).strip()
    filename = cs._filename_from_content_disposition(content_disposition) or url.split("/")[-1].split("?")[0] or "download"
    content_type = str(response.headers.get("content-type", "")).lower() or cs._content_type_from_filename(filename)
    return content, filename, content_type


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
        description="Ignored. Model is resolved from .env only (ANTHROPIC_FOUNDRY_MODEL/CLAUDE_FOUNDRY_MODEL).",
    )
    temperature: float = Field(
        default=0.4,
        description="LLM sampling temperature.",
    )
    max_tokens: int = Field(
        default=16384,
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

        # Validate params via the Pydantic model for early type/constraint errors
        try:
            validated = ClaudeSkillsPresentationParams(**params)
            params = validated.model_dump()
        except Exception as exc:
            logger.warning("params_validation_failed", error=str(exc))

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

        model_env = os.getenv("ANTHROPIC_FOUNDRY_MODEL") or os.getenv("CLAUDE_FOUNDRY_MODEL") or ""
        temperature = float(params.get("temperature", 0.4))
        max_tokens = int(params.get("max_tokens", 16384))
        custom_skill_id = str(params.get("custom_skill_id") or os.getenv("CLAUDE_CUSTOM_SKILL_ID") or "").strip()
        custom_skill_version = str(params.get("custom_skill_version") or "latest").strip() or "latest"

        ts_suffix = _make_timestamp_suffix()
        path_prefix = f"{self.NAMESPACE}/{tenant_id}/{ts_suffix}"

        logger.info(
            "claude_skills_ppt_run_start",
            tenant_id=tenant_id,
            chat_turns=len(chat_history),
            agent_outputs=len(agent_outputs),
            documents=len(document_urls),
            uploads=len(document_uploads),
            images=len(image_inputs),
        )

        # ── Stage 1: Build evidence ──────────────────────────────────
        evidence_items, source_counts = await build_evidence_items(
            chat_history=chat_history,
            agent_outputs=agent_outputs,
            document_urls=document_urls,
            document_uploads=document_uploads,
            image_inputs=image_inputs,
            artifact_prefix=path_prefix,
            ts_suffix=ts_suffix,
        )

        logger.info(
            "claude_skills_ppt_evidence_built",
            evidence_items=len(evidence_items),
            source_counts=source_counts,
        )

        # ── Stage 2: Upload only template files to Foundry ──────────
        # Documents/images are NOT uploaded to Foundry anymore.
        # Their content is already extracted into evidence_items (Stage 1)
        # and will be summarised into a concise briefing (Stage 3).
        # Only templates need to be uploaded so Claude Skills can use them.
        upload_candidates: list[dict[str, Any]] = []
        uploaded_filenames: list[str] = []
        has_data_files = bool(document_urls or document_uploads or image_inputs)

        template_upload = params.get("template_upload") if isinstance(params.get("template_upload"), dict) else None
        if template_upload:
            tpl_filename = str(template_upload.get("filename") or "template.pptx")
            content_b64 = str(template_upload.get("content_base64") or "")
            content = _decode_base64(content_b64) if content_b64 else None
            if content:
                upload_candidates.append(
                    {
                        "filename": tpl_filename,
                        "content": content,
                        "content_type": str(template_upload.get("content_type") or "")
                        or cs._content_type_from_filename(tpl_filename),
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
            content, tpl_name, content_type = await _fetch_url_bytes(template_url)
            if content:
                upload_candidates.append(
                    {
                        "filename": tpl_name,
                        "content": content,
                        "content_type": content_type,
                        "is_template": True,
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

        # Build evidence prompt from extracted items (for context extraction LLM)
        evidence_prompt = _build_evidence_prompt(evidence_items)

        logger.info(
            "claude_skills_ppt_uploads_done",
            foundry_files=len(container_upload_ids),
            uploaded_filenames=uploaded_filenames,
            evidence_prompt_len=len(evidence_prompt),
        )

        # ── Stage 3: Extract comprehensive context via LLM ────────────
        # Instead of passing raw evidence to Claude Skills (which bloats
        # the prompt with Skills overhead), we first extract a comprehensive
        # executive briefing using a standard LLM call, then pass only
        # that briefing to Claude Skills for PPT generation.
        # Use a generous max_tokens to avoid truncating the briefing.
        extracted_context: str = ""
        try:
            extracted_context = await extract_context_with_llm(
                prompt_text=evidence_prompt,
                model=None,
                temperature=temperature,
                max_tokens=min(max_tokens, 16384),
            )
        except Exception as exc:
            logger.warning("context_extraction_llm_failed", error=str(exc))

        # Fallback: use the raw evidence prompt (truncated) if extraction failed
        if not extracted_context:
            logger.info("using_raw_evidence_as_fallback")
            extracted_context = evidence_prompt[:60_000]

        logger.info(
            "claude_skills_ppt_context_extracted",
            context_len=len(extracted_context),
            estimated_tokens=_estimate_tokens(extracted_context),
        )

        # ── Stage 4: Generate PPT with Claude Skills ─────────────────
        # Only use the pptx skill (always needed). Additional skills are
        # only added when we have a custom skill ID. This avoids loading
        # unnecessary skill definitions that consume tokens.
        skills: list[dict[str, str]] = []
        if custom_skill_id:
            skills.append({"type": "custom", "skill_id": custom_skill_id, "version": custom_skill_version})
        skills.append({"type": "anthropic", "skill_id": "pptx", "version": "latest"})

        # Only include code_execution tool — required by the API whenever
        # skills (pptx) are enabled. This is a mandatory dependency.
        tools: list[dict[str, str]] = [CODE_EXECUTION_TOOL]

        ppt_prompt_parts = [
            "Use the native PowerPoint skill to generate a PPTX file based on the Executive Briefing below.",
            "IMPORTANT: Use ONLY facts and data from the briefing. Do NOT invent or assume any facts, names, numbers, or metrics.",
            "If any statement is already prefixed with '* ' in the briefing, keep that prefix on the slide to mark it as inferred.",
            "If you add any connecting text not directly from the briefing, prefix it with '* '.",
            "On any slide with '* ' prefixed items, add this footnote at the bottom-right: * Indicates information inferred from provided data.",
            "Do NOT truncate or omit any material content from the briefing — all key facts and numbers must appear in the slides.",
        ]
        if any(c.get("is_template") for c in upload_candidates):
            ppt_prompt_parts.append("Use the attached PPTX template for style/layout if possible.")
        ppt_prompt_parts.append("Executive Briefing:\n" + extracted_context)
        ppt_prompt = "\n\n".join(p for p in ppt_prompt_parts if p)

        logger.info(
            "claude_skills_ppt_final_prompt",
            prompt_len=len(ppt_prompt),
            estimated_tokens=_estimate_tokens(ppt_prompt),
            skills=[s.get("skill_id") for s in skills],
            tools_count=len(tools),
            container_uploads_count=len(container_upload_ids),
        )

        try:
            ppt_bytes, output_filename = await generate_ppt_with_skills(
                prompt_text=ppt_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                skills=skills or None,
                container_uploads=container_upload_ids or None,
                tools=tools or None,
            )
        except Exception as exc:
            logger.warning("ppt_generation_failed", error=str(exc))
            raise

        # ── Stage 5: Store artifact ──────────────────────────────────
        base_name = filename.rsplit(".", 1)[0] if "." in filename else filename
        output_name = output_filename or f"{base_name}.pptx"
        base_name = output_name.rsplit(".", 1)[0] if "." in output_name else output_name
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
            "model": str(model_env),
            "custom_skill_id": custom_skill_id,
            "custom_skill_version": custom_skill_version,
        }

        metrics = {
            "location": "minio",
            "processing_status": "success",
            "final_output_type": "pptx",
            "filename": pptx_filename,
            "slides_created": 0,
            "title": "",
            "output_path": ppt_output_path,
            "artifact_storage_prefix": path_prefix,
            "bucket": ppt_upload.get("bucket"),
            "key": ppt_upload.get("key"),
            "source_counts": source_counts,
            "model_policy": policy,
            "coverage_report": coverage_report,
            "template_used": False,
            "resolved_template_path": None,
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
