from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import structlog
from dotenv import load_dotenv
from pydantic import BaseModel, Field

from reinvention_ai_tools.mcp_server.services.llm_usage_events import build_llm_usage_event_context
from reinvention_ai_tools.mcp_server.schemas.schema_loader import load_schemas_from_folder
from reinvention_ai_tools.mcp_server.tools.standard import ExecutionContext, ToolBase, ToolResult
from reinvention_ai_tools.storage.minio_client import build_download_url, get_object_bytes, upload_bytes
from . import shared as cs
from .evidence import (
    build_evidence_items,
    coerce_document_uploads,
    coerce_document_urls,
    coerce_image_inputs,
    decode_base64,
    normalize_agent_outputs,
    normalize_chat_history,
    safe_json_dumps,
)
from .llm import extract_context_with_llm, generate_file_with_skills, upload_file_to_foundry
from .llm.calls import CODE_EXECUTION_TOOL
from .llm.prompts import DOCX_SKILLS_SYSTEM, PPT_SKILLS_SYSTEM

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
    if metrics_payload.get("final_output_type") not in ("pptx", "docx"):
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
            structured_preview = safe_json_dumps(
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


# Generated by GitHub Copilot
def _normalize_template_filename(filename: str, is_docx: bool) -> str:
    """Normalize template filename for Claude Skills compatibility.

    The PPTX skill can receive a .potx template, but forcing a .pptx filename
    avoids template parsing dead-ends observed in code-execution flows.
    """
    cleaned = str(filename or "").strip() or ("template.docx" if is_docx else "template.pptx")
    if not is_docx and cleaned.lower().endswith(".potx"):
        return f"{cleaned[:-5]}.pptx"
    return cleaned


# Generated by GitHub Copilot
def _discover_default_template(is_docx: bool = False) -> Path | None:
    """Discover a default template in the template folder.

    Returns the first template found matching the output format.
    For PPTX: looks for .pptx or .potx files.
    For DOCX: looks for .docx files.
    Returns None if no template is found.
    """
    template_dir = Path(__file__).resolve().parent / "template"
    if not template_dir.exists():
        return None

    if is_docx:
        # Look for .docx templates
        patterns = ["*.docx"]
    else:
        # Look for .pptx or .potx templates (PowerPoint)
        patterns = ["*.pptx", "*.potx"]

    for pattern in patterns:
        matches = list(template_dir.glob(pattern))
        if matches:
            # Return the first match, sorted by name for consistency
            return sorted(matches)[0]

    return None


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
    theme_template_path: str | None = Field(
        default=None,
        description="Optional explicit theme template path (.pptx/.potx).",
    )
    theme_template_url: str | None = Field(
        default=None,
        description="Optional theme template URL or MinIO path.",
    )
    theme_template_upload: dict[str, Any] | None = Field(
        default=None,
        description="Optional theme template upload as base64.",
    )
    content_template_path: str | None = Field(
        default=None,
        description="Optional explicit content template path (.pptx/.potx).",
    )
    content_template_url: str | None = Field(
        default=None,
        description="Optional content template URL or MinIO path.",
    )
    content_template_upload: dict[str, Any] | None = Field(
        default=None,
        description="Optional content template upload as base64.",
    )
    filename: str = Field(
        default="claude_skills_presentation.pptx",
        description="Output filename. Extension will be adjusted to match the selected skill.",
    )
    skills: str = Field(
        default="pptx",
        description="Output format skill to use: 'pptx' for PowerPoint or 'docx' for Word document.",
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
    """Generate a PPTX or DOCX using Azure Foundry Claude skills from mixed inputs."""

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
            raise ValueError(f"Invalid parameters for Claude Skills presentation: {exc}") from exc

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
        output_skill = str(params.get("skills") or "pptx").strip().lower()
        if output_skill not in ("pptx", "docx"):
            raise ValueError(f"Unsupported skill '{output_skill}'. Must be 'pptx' or 'docx'.")
        is_docx = output_skill == "docx"

        file_ext = "docx" if is_docx else "pptx"
        default_filename = f"claude_skills_document.{file_ext}" if is_docx else f"claude_skills_presentation.{file_ext}"
        filename = str(params.get("filename") or default_filename).strip()
        if not filename.lower().endswith(f".{file_ext}"):
            filename = f"{filename}.{file_ext}"

        model_env = os.getenv("CLAUDE_SKILLS_LLM") or ""
        temperature = float(params.get("temperature", 0.4))
        max_tokens = int(params.get("max_tokens", 16384))
        llm_observability_context = build_llm_usage_event_context(
            execution_context=ctx,
            tool_id=self.NAMESPACE,
            metadata={"tool_namespace": self.NAMESPACE},
        )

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

        def add_template_candidate(
            *,
            role: str,
            filename: str,
            content: bytes | None,
            content_type: str | None = None,
        ) -> None:
            if not content:
                return
            normalized_name = _normalize_template_filename(filename, is_docx)
            upload_candidates.append(
                {
                    "filename": normalized_name,
                    "content": content,
                    "content_type": content_type or cs._content_type_from_filename(normalized_name),
                    "is_template": True,
                    "template_role": role,
                }
            )

        template_upload = params.get("template_upload") if isinstance(params.get("template_upload"), dict) else None
        if template_upload:
            content_b64 = str(template_upload.get("content_base64") or "")
            content = decode_base64(content_b64) if content_b64 else None
            add_template_candidate(
                role="content",
                filename=str(template_upload.get("filename") or ("template.docx" if is_docx else "template.pptx")),
                content=content,
                content_type=str(template_upload.get("content_type") or "") or None,
            )

        theme_template_upload = params.get("theme_template_upload") if isinstance(params.get("theme_template_upload"), dict) else None
        if theme_template_upload:
            content_b64 = str(theme_template_upload.get("content_base64") or "")
            content = decode_base64(content_b64) if content_b64 else None
            add_template_candidate(
                role="theme",
                filename=str(theme_template_upload.get("filename") or ("theme.docx" if is_docx else "theme.pptx")),
                content=content,
                content_type=str(theme_template_upload.get("content_type") or "") or None,
            )

        content_template_upload = params.get("content_template_upload") if isinstance(params.get("content_template_upload"), dict) else None
        if content_template_upload:
            content_b64 = str(content_template_upload.get("content_base64") or "")
            content = decode_base64(content_b64) if content_b64 else None
            add_template_candidate(
                role="content",
                filename=str(content_template_upload.get("filename") or ("content.docx" if is_docx else "content.pptx")),
                content=content,
                content_type=str(content_template_upload.get("content_type") or "") or None,
            )

        template_path = str(params.get("template_path") or "").strip()
        if template_path:
            path = Path(template_path)
            if not path.exists():
                raise ValueError(f"Template path not found: {template_path}")
            add_template_candidate(
                role="content",
                filename=path.name,
                content=path.read_bytes(),
                content_type=cs._content_type_from_filename(_normalize_template_filename(path.name, is_docx)),
            )

        theme_template_path = str(params.get("theme_template_path") or "").strip()
        if theme_template_path:
            path = Path(theme_template_path)
            if not path.exists():
                raise ValueError(f"Theme template path not found: {theme_template_path}")
            add_template_candidate(
                role="theme",
                filename=path.name,
                content=path.read_bytes(),
                content_type=cs._content_type_from_filename(_normalize_template_filename(path.name, is_docx)),
            )

        content_template_path = str(params.get("content_template_path") or "").strip()
        if content_template_path:
            path = Path(content_template_path)
            if not path.exists():
                raise ValueError(f"Content template path not found: {content_template_path}")
            add_template_candidate(
                role="content",
                filename=path.name,
                content=path.read_bytes(),
                content_type=cs._content_type_from_filename(_normalize_template_filename(path.name, is_docx)),
            )

        template_url = str(params.get("template_url") or "").strip()
        if template_url:
            content, tpl_name, content_type = await _fetch_url_bytes(template_url)
            add_template_candidate(
                role="content",
                filename=tpl_name,
                content=content,
                content_type=cs._content_type_from_filename(_normalize_template_filename(tpl_name, is_docx)) if not is_docx else content_type,
            )

        theme_template_url = str(params.get("theme_template_url") or "").strip()
        if theme_template_url:
            content, tpl_name, content_type = await _fetch_url_bytes(theme_template_url)
            add_template_candidate(
                role="theme",
                filename=tpl_name,
                content=content,
                content_type=cs._content_type_from_filename(_normalize_template_filename(tpl_name, is_docx)) if not is_docx else content_type,
            )

        content_template_url = str(params.get("content_template_url") or "").strip()
        if content_template_url:
            content, tpl_name, content_type = await _fetch_url_bytes(content_template_url)
            add_template_candidate(
                role="content",
                filename=tpl_name,
                content=content,
                content_type=cs._content_type_from_filename(_normalize_template_filename(tpl_name, is_docx)) if not is_docx else content_type,
            )

        # Auto-discover default template if none was explicitly provided
        if not upload_candidates:
            discovered_template = _discover_default_template(is_docx=is_docx)
            if discovered_template:
                logger.info(
                    "claude_skills_ppt_discovered_template",
                    template_path=str(discovered_template),
                )
                add_template_candidate(
                    role="content",
                    filename=discovered_template.name,
                    content=discovered_template.read_bytes(),
                    content_type=cs._content_type_from_filename(_normalize_template_filename(discovered_template.name, is_docx)),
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
                max_tokens=min(max_tokens, 12000),
                observability_context=llm_observability_context,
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

        # ── Stage 4: Generate file with Claude Skills ───────────────
        # Pass exactly ONE skill — either pptx or docx — to avoid
        # overhead from loading unnecessary skill definitions.
        skill_entry: dict[str, str] = {"type": "anthropic", "skill_id": output_skill, "version": "latest"}
        skills_list: list[dict[str, str]] = [skill_entry]

        # Only include code_execution tool — required by the API whenever
        # skills are enabled. This is a mandatory dependency.
        tools: list[dict[str, str]] = [CODE_EXECUTION_TOOL]

        if is_docx:
            system_prompt = DOCX_SKILLS_SYSTEM
            continuation_msg = "Please continue and finish generating the Word document output file."
            prompt_parts = [
                "Use the native Word skill to generate a DOCX file based on the Executive Briefing below.",
                "IMPORTANT: Use ONLY facts and data from the briefing. Do NOT invent or assume any facts, names, numbers, or metrics.",
                "If any statement is already prefixed with '* ' in the briefing, keep that prefix to mark it as inferred.",
                "If you add any connecting text not directly from the briefing, prefix it with '* '.",
                "At the end of the document, if any '* ' prefixed statements were used, add: * Indicates information inferred from provided data.",
                "Do NOT truncate or omit any material content from the briefing — all key facts and numbers must appear in the document.",
            ]
            if uploaded_filenames:
                template_lines = ["Attached templates:"]
                for index, candidate in enumerate(upload_candidates, start=1):
                    template_lines.append(f"{index}. {candidate.get('template_role', 'content')} template: {candidate['filename']}")
                prompt_parts.extend(template_lines)
                prompt_parts.append("Use the theme template for overall style and the content template for structure and section flow.")
        else:
            system_prompt = PPT_SKILLS_SYSTEM
            continuation_msg = "Please continue and finish generating the PowerPoint output file."
            prompt_parts = [
                "Generate a PPTX from the Executive Briefing.",
                "Use two template roles: theme for visual system, content for agenda/order/layout.",
                "Use briefing facts only; do not copy content-template wording.",
                "Replace placeholders from the placeholder-bearing template with briefing-grounded values.",
                "Keep section titles contiguous and non-repeating across non-consecutive slides.",
                "Use charts only when they are decision-relevant and have sufficient numeric data; there is no minimum chart count.",
                "If a chart area has relevant surrounding content but the chart itself has no valid data, convert that slide to a general content slide (no chart).",
                "Rebuild any included chart data from briefing values and distribute charts across sections when multiple charts are used.",
                "If data is insufficient for chart/table placeholders, use concise bullets or 'No data available'.",
            ]
            if uploaded_filenames:
                template_lines = ["Attached templates:"]
                for index, candidate in enumerate(upload_candidates, start=1):
                    template_lines.append(f"{index}. {candidate.get('template_role', 'content')} template: {candidate['filename']}")
                prompt_parts.extend(template_lines)
                prompt_parts.append("Use attached templates as guides only; generate all slide text and data from the briefing context.")

        prompt_parts.append("Executive Briefing:\n" + extracted_context)
        generation_prompt = "\n\n".join(p for p in prompt_parts if p)

        logger.info(
            "claude_skills_final_prompt",
            prompt_len=len(generation_prompt),
            estimated_tokens=_estimate_tokens(generation_prompt),
            skills=[output_skill],
            tools_count=len(tools),
            container_uploads_count=len(container_upload_ids),
        )

        try:
            file_bytes, output_filename = await generate_file_with_skills(
                prompt_text=generation_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                system_prompt=system_prompt,
                skills=skills_list,
                container_uploads=container_upload_ids or None,
                tools=tools or None,
                default_filename=default_filename,
                continuation_message=continuation_msg,
                observability_context=llm_observability_context,
            )
        except Exception as exc:
            logger.warning("file_generation_failed", error=str(exc), skill=output_skill)
            raise

        # ── Stage 5: Store artifact ──────────────────────────────────
        base_name = filename.rsplit(".", 1)[0] if "." in filename else filename
        output_name = output_filename or f"{base_name}.{file_ext}"
        base_name = output_name.rsplit(".", 1)[0] if "." in output_name else output_name
        artifact_filename = f"{base_name}_{ts_suffix}.{file_ext}"

        content_type_map = {
            "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }
        artifact_upload = upload_bytes(
            content=file_bytes,
            filename=artifact_filename,
            prefix=path_prefix,
            bucket=os.getenv("MINIO_BUCKET"),
            content_type=content_type_map[file_ext],
        )
        if not artifact_upload.get("stored"):
            raise RuntimeError(artifact_upload.get("error") or f"Failed to upload {file_ext.upper()} artifact")
        artifact_output_path = f"{artifact_upload['bucket']}/{artifact_upload['key']}"
        artifact_ref = build_download_url(artifact_upload["bucket"], artifact_upload["key"]) or artifact_output_path

        coverage_report = {
            "used_sources": list(
                dict.fromkeys([str(item.get("source_type")) for item in evidence_items if item.get("source_type")])
            ),
            "missing_sources": [],
            "low_confidence_topics": [],
        }

        policy = {
            "model": str(model_env),
            "output_skill": output_skill,
        }

        metrics = {
            "location": "minio",
            "processing_status": "success",
            "final_output_type": file_ext,
            "filename": artifact_filename,
            "slides_created": 0,
            "title": "",
            "output_path": artifact_output_path,
            "artifact_storage_prefix": path_prefix,
            "bucket": artifact_upload.get("bucket"),
            "key": artifact_upload.get("key"),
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
            "skills_used": [output_skill],
        }

        try:
            metrics_payload = json.loads(safe_json_dumps(metrics))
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
            artifact_refs=[artifact_ref],
            lineage_record_id=lineage_record_id,
            metrics=metrics_payload,
            bucket=artifact_upload.get("bucket"),
            key=artifact_upload.get("key"),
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
