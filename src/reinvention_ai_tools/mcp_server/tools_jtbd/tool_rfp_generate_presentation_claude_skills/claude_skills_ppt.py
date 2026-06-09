from __future__ import annotations

import json
import os
from io import BytesIO
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
import structlog
from dotenv import load_dotenv
from docx import Document
from pydantic import BaseModel, Field
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.util import Inches

from reinvention_ai_tools.mcp_server.services.llm_usage_events import build_llm_usage_event_context
from reinvention_ai_tools.mcp_server.schemas.schema_loader import load_schemas_from_folder
from reinvention_ai_tools.mcp_server.tools.standard import ExecutionContext, ToolBase, ToolResult
from reinvention_ai_tools.storage.minio_client import build_download_url, delete_temp_artifact, get_object_bytes, upload_bytes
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
from .llm import (
    build_slide_mapping_system_prompt,
    generate_slide_mapping_with_llm,
    parse_slide_mapping_json,
    slide_mapping_json_schema,
)
from .llm.calls import CODE_EXECUTION_TOOL
from .llm.prompts import DOCX_SKILLS_SYSTEM, PPT_SKILLS_SYSTEM

# Load .env (cwd first), then repo root
load_dotenv()
load_dotenv(Path(__file__).resolve().parents[5] / ".env")

logger = structlog.get_logger(__name__)


def _resolve_int_env(name: str, default: int) -> int:
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return default
    try:
        return max(1, int(raw_value))
    except Exception:
        return default


def _resolve_bool_env(name: str, default: bool) -> bool:
    raw_value = os.getenv(name, "").strip().lower()
    if not raw_value:
        return default
    return raw_value in {"1", "true", "yes", "on"}


def _trim_text(text: str, *, max_chars: int, label: str) -> str:
    if not _resolve_bool_env("CLAUDE_PPT_ENABLE_PROMPT_TRIMMING", False):
        return text
    if len(text) <= max_chars:
        return text
    logger.warning(
        "prompt_trimmed",
        label=label,
        original_len=len(text),
        trimmed_len=max_chars,
    )
    return text[:max_chars]


def _coerce_short_text(value: Any, *, max_chars: int = 200) -> str:
    """Convert unknown metadata values into bounded printable text."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = str(value)
    text = text.strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3] + "..."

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


def _validate_template_candidate(
    *,
    filename: str,
    content: bytes,
    is_docx: bool,
) -> None:
    """Validate template extension and parseability before upload to Foundry."""
    name = str(filename or "").strip()
    lower_name = name.lower()

    if is_docx:
        if not lower_name.endswith(".docx"):
            raise ValueError("TEMPLATE_INVALID: DOCX generation requires a .docx template.")
        try:
            Document(BytesIO(content))
        except Exception as exc:
            raise ValueError("TEMPLATE_INVALID: Could not parse DOCX template.") from exc
        return

    if not (lower_name.endswith(".pptx") or lower_name.endswith(".potx")):
        raise ValueError("TEMPLATE_INVALID: PPT generation requires a .pptx or .potx template.")
    try:
        Presentation(BytesIO(content))
    except Exception as exc:
        raise ValueError("TEMPLATE_INVALID: Could not parse PPT template.") from exc


def _placeholder_role_from_shape(name: str, placeholder_type: str) -> str:
    # Template metadata can be malformed; keep it short and safe for prompts.
    name_str = _coerce_short_text(name, max_chars=120)
    type_str = _coerce_short_text(placeholder_type, max_chars=80)
    marker = f"{name_str} {type_str}".lower()
    if "title" in marker:
        return "title"
    if "body" in marker or "content" in marker:
        return "body"
    return "other"


def _parse_ppt_template_structure(*, content: bytes, filename: str) -> dict[str, Any]:
    """Extract slide/layout/placeholder structure from a PPTX template."""
    try:
        presentation = Presentation(BytesIO(content))
    except Exception as exc:
        raise ValueError("TEMPLATE_INVALID: Could not parse PPT template for structure extraction.") from exc

    slides_meta: list[dict[str, Any]] = []
    total_placeholders = 0
    total_title_placeholders = 0
    total_body_placeholders = 0

    for slide_index, slide in enumerate(presentation.slides, start=1):
        layout_name_raw = getattr(getattr(slide, "slide_layout", None), "name", "") or ""
        layout_name = _coerce_short_text(layout_name_raw, max_chars=120)
        placeholders: list[dict[str, Any]] = []
        title_count = 0
        body_count = 0

        for shape in slide.shapes:
            if not bool(getattr(shape, "is_placeholder", False)):
                continue
            pf = getattr(shape, "placeholder_format", None)
            placeholder_idx = int(getattr(pf, "idx", 0) or 0)
            placeholder_type_raw = getattr(pf, "type", "unknown") or "unknown"
            placeholder_type = _coerce_short_text(placeholder_type_raw, max_chars=80)
            shape_name_raw = getattr(shape, "name", "") or ""
            shape_name = _coerce_short_text(shape_name_raw, max_chars=120)
            role = _placeholder_role_from_shape(shape_name, placeholder_type)
            if role == "title":
                title_count += 1
            elif role == "body":
                body_count += 1

            placeholders.append(
                {
                    "idx": placeholder_idx,
                    "name": shape_name,
                    "placeholder_type": placeholder_type,
                    "role": role,
                    "has_text_frame": bool(getattr(shape, "has_text_frame", False)),
                }
            )

        total_placeholders += len(placeholders)
        total_title_placeholders += title_count
        total_body_placeholders += body_count

        slide_kind = "content"
        if title_count > 0 and body_count == 0:
            slide_kind = "title"
        elif title_count > 0 and body_count > 0:
            slide_kind = "title_and_content"
        elif title_count == 0 and body_count > 0:
            slide_kind = "body_only"

        slides_meta.append(
            {
                "slide_index": slide_index,
                "layout_name": layout_name,
                "slide_kind": slide_kind,
                "title_placeholder_count": title_count,
                "body_placeholder_count": body_count,
                "placeholders": placeholders,
            }
        )

    if not slides_meta:
        raise ValueError("TEMPLATE_UNSUPPORTED: Template contains no slides.")

    return {
        "template_filename": filename,
        "slide_count": len(slides_meta),
        "total_placeholders": total_placeholders,
        "total_title_placeholders": total_title_placeholders,
        "total_body_placeholders": total_body_placeholders,
        "slides": slides_meta,
    }


def _ensure_supported_ppt_template(structure: dict[str, Any]) -> None:
    """Fail fast when template cannot be safely populated with text content."""
    slide_count = int(structure.get("slide_count", 0) or 0)
    title_count = int(structure.get("total_title_placeholders", 0) or 0)
    body_count = int(structure.get("total_body_placeholders", 0) or 0)
    if slide_count <= 0:
        raise ValueError("TEMPLATE_UNSUPPORTED: Template has no slides.")
    if (title_count + body_count) <= 0:
        raise ValueError(
            "TEMPLATE_UNSUPPORTED: No writable title/body placeholders found in template slides."
        )


def _map_to_user_error(exc: Exception) -> ValueError:
    """Normalize internal exceptions into user-facing coded errors."""
    msg = str(exc or "").strip() or "Unexpected processing error"
    # Preserve known coded errors
    prefixes = (
        "TEMPLATE_UNSUPPORTED:",
        "TEMPLATE_INVALID:",
        "TEMPLATE_MAPPING_FAILED:",
        "INPUT_INVALID:",
        "MODEL_CALL_FAILED:",
        "MODEL_OUTPUT_INVALID:",
        "POPULATION_FAILED:",
        "ARTIFACT_WRITE_FAILED:",
    )
    if msg.startswith(prefixes):
        return ValueError(msg)

    lowered = msg.lower()
    if "template" in lowered and ("not found" in lowered or "missing" in lowered):
        return ValueError(f"TEMPLATE_INVALID: {msg}")
    if "json" in lowered or "schema" in lowered:
        return ValueError(f"MODEL_OUTPUT_INVALID: {msg}")
    if "mapping" in lowered and "template" in lowered:
        return ValueError(f"TEMPLATE_MAPPING_FAILED: {msg}")
    if "upload" in lowered or "litellm" in lowered or "anthropic" in lowered:
        return ValueError(f"MODEL_CALL_FAILED: {msg}")
    if "minio" in lowered or "artifact" in lowered:
        return ValueError(f"ARTIFACT_WRITE_FAILED: {msg}")
    return ValueError(f"PROCESSING_FAILED: {msg}")


def _set_bullets_in_text_frame(text_frame: Any, bullets: list[str]) -> bool:
    if text_frame is None:
        return False
    text_frame.clear()
    if not bullets:
        return False
    first = text_frame.paragraphs[0]
    first.text = str(bullets[0])
    first.level = 0
    for bullet in bullets[1:]:
        p = text_frame.add_paragraph()
        p.text = str(bullet)
        p.level = 0
    return True


def _resolve_title_shape(slide: Any) -> Any | None:
    for shape in slide.shapes:
        if not bool(getattr(shape, "has_text_frame", False)):
            continue
        name = str(getattr(shape, "name", "") or "").lower()
        if "map_title" in name:
            return shape

    title_shape = getattr(slide.shapes, "title", None)
    if title_shape is not None and bool(getattr(title_shape, "has_text_frame", False)):
        return title_shape
    for shape in slide.shapes:
        if not bool(getattr(shape, "has_text_frame", False)):
            continue
        pf = getattr(shape, "placeholder_format", None)
        marker = f"{getattr(shape, 'name', '')} {getattr(pf, 'type', '')}".lower()
        if "title" in marker:
            return shape
    return None


def _resolve_body_shape(slide: Any, title_shape: Any | None) -> Any | None:
    for shape in slide.shapes:
        if shape is title_shape:
            continue
        if not bool(getattr(shape, "has_text_frame", False)):
            continue
        name = str(getattr(shape, "name", "") or "").lower()
        if "map_body" in name:
            return shape

    preferred: list[Any] = []
    fallback: list[Any] = []
    for shape in slide.shapes:
        if shape is title_shape:
            continue
        if not bool(getattr(shape, "has_text_frame", False)):
            continue
        pf = getattr(shape, "placeholder_format", None)
        marker = f"{getattr(shape, 'name', '')} {getattr(pf, 'type', '')}".lower()
        if "body" in marker or "content" in marker:
            preferred.append(shape)
        else:
            fallback.append(shape)
    if preferred:
        return preferred[0]
    return fallback[0] if fallback else None


def _populate_template_with_slide_mapping(
    *,
    template_bytes: bytes,
    mapping_payload: dict[str, Any],
) -> tuple[bytes, dict[str, int]]:
    """Populate template placeholders and speaker notes from validated slide mapping."""
    presentation = Presentation(BytesIO(template_bytes))
    slides = list(presentation.slides)
    entries = list(mapping_payload.get("slides") or [])

    stats = {
        "mapped_slides": 0,
        "titles_written": 0,
        "bodies_written": 0,
        "notes_written": 0,
    }

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            slide_index = int(entry.get("slide_index", 0))
        except Exception:
            continue
        if slide_index <= 0 or slide_index > len(slides):
            continue

        slide = slides[slide_index - 1]
        title_text = str(entry.get("title") or "").strip()
        body_bullets = [str(x).strip() for x in list(entry.get("body_bullets") or []) if str(x).strip()]
        notes_lines = [str(x).strip() for x in list(entry.get("speaker_notes") or []) if str(x).strip()]

        title_shape = _resolve_title_shape(slide)
        if title_shape is not None and title_text:
            title_shape.text = title_text
            stats["titles_written"] += 1

        body_shape = _resolve_body_shape(slide, title_shape)
        if body_shape is not None and body_bullets:
            if _set_bullets_in_text_frame(getattr(body_shape, "text_frame", None), body_bullets):
                stats["bodies_written"] += 1

        if notes_lines:
            notes_slide = slide.notes_slide
            notes_frame = notes_slide.notes_text_frame
            if _set_bullets_in_text_frame(notes_frame, notes_lines):
                stats["notes_written"] += 1

        stats["mapped_slides"] += 1

    output = BytesIO()
    presentation.save(output)
    return output.getvalue(), stats


def _sanitize_ppt_template_for_mapping(*, template_bytes: bytes) -> bytes:
    """Create an in-memory sanitized working template for mapping/population.

    Keeps visual layout/theme/chart/table objects but clears existing content and
    introduces deterministic writable title/body slots on each slide.
    """
    presentation = Presentation(BytesIO(template_bytes))

    for slide_index, slide in enumerate(presentation.slides, start=1):
        # Clear all slide text content while preserving shape/layout.
        for shape in slide.shapes:
            if bool(getattr(shape, "has_text_frame", False)):
                try:
                    shape.text_frame.clear()
                except Exception:
                    pass

        # Clear table cell text while preserving table structure and styling.
        for shape in slide.shapes:
            if not bool(getattr(shape, "has_table", False)):
                continue
            try:
                table = shape.table
                for row in table.rows:
                    for cell in row.cells:
                        if getattr(cell, "text_frame", None) is not None:
                            cell.text_frame.clear()
            except Exception:
                pass

        # Neutralize chart data to avoid carrying old values from prior decks.
        for shape in slide.shapes:
            if not bool(getattr(shape, "has_chart", False)):
                continue
            try:
                chart = shape.chart
                chart_data = CategoryChartData()

                point_count = 4
                try:
                    series0 = chart.series[0]
                    values0 = list(series0.values)
                    if values0:
                        point_count = len(values0)
                except Exception:
                    pass

                chart_data.categories = [f"Category {i + 1}" for i in range(point_count)]

                series_count = 1
                try:
                    series_count = max(1, len(chart.series))
                except Exception:
                    pass

                for s_idx in range(series_count):
                    chart_data.add_series(f"Series {s_idx + 1}", [0] * point_count)

                chart.replace_data(chart_data)
            except Exception:
                # Some chart types may not support CategoryChartData replace; preserve as-is.
                pass

        # Clear notes.
        try:
            notes_frame = slide.notes_slide.notes_text_frame
            if notes_frame is not None:
                notes_frame.clear()
        except Exception:
            pass

        # Add deterministic writable slots for mapper/populator.
        title_slot = slide.shapes.add_textbox(Inches(0.7), Inches(0.35), Inches(8.6), Inches(0.8))
        title_slot.text_frame.clear()
        body_slot = slide.shapes.add_textbox(Inches(0.9), Inches(1.6), Inches(8.2), Inches(4.8))
        body_slot.text_frame.clear()
        try:
            title_slot.name = f"MAP_TITLE_{slide_index}"
            body_slot.name = f"MAP_BODY_{slide_index}"
        except Exception:
            pass

    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


def _extract_minio_bucket_key_from_signed_url(url: str) -> tuple[str, str] | None:
    """Best-effort extraction of bucket/key from a MinIO presigned URL."""
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        return None

    # Only treat URL as MinIO-like when host matches configured MinIO endpoints.
    netloc = (parsed.netloc or "").lower()
    configured = [
        str(os.getenv("MINIO_PUBLIC_ENDPOINT") or "").lower(),
        str(os.getenv("MINIO_ENDPOINT") or "").lower(),
    ]
    configured = [c for c in configured if c]
    if configured and not any(c in netloc for c in configured):
        return None

    path = unquote((parsed.path or "").lstrip("/"))
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2:
        return None
    bucket = parts[0]
    key = "/".join(parts[1:])
    return (bucket, key)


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
    content: str | None = Field(
        default=None,
        description="Canonical free-form content input (topic, bullets, or full text).",
    )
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
        description="Optional template URL (prefer MinIO presigned URL). Also supports MinIO bucket/key paths.",
    )
    template_upload: dict[str, Any] | None = Field(
        default=None,
        description="Optional template upload as base64.",
    )
    delete_template_after_fetch: bool = Field(
        default=True,
        description="When true and template_url points to MinIO bucket/key, delete the source object after successful read.",
    )
    enable_slide_mapping: bool = Field(
        default=True,
        description="PPTX uses JSON slide mapping + local template population by default and as primary path.",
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
        description="Provide at least one of: content, chat_history, agent_outputs, document_urls, document_uploads, image_inputs.",
        json_schema_extra={
            "type": "object",
            "additionalProperties": False,
            "properties": ClaudeSkillsPresentationParams.model_json_schema().get("properties", {}),
            "anyOf": [
                {"required": ["content"]},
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
        try:
            params_raw = ctx.params or {}
            if hasattr(params_raw, "model_dump"):
                params = params_raw.model_dump()
            elif isinstance(params_raw, dict):
                params = params_raw
            else:
                params = {}

            # Validate params via the Pydantic model for early type/constraint errors
            validated = ClaudeSkillsPresentationParams(**params)
            params = validated.model_dump()
        except Exception as exc:
            raise _map_to_user_error(exc) from exc

        content = str(params.get("content") or "").strip()
        chat_history = normalize_chat_history(params.get("chat_history"))
        agent_outputs = normalize_agent_outputs(params.get("agent_outputs"))
        document_urls = coerce_document_urls(params.get("document_urls"))
        document_uploads = coerce_document_uploads(params.get("document_uploads"))
        image_inputs = coerce_image_inputs(params.get("image_inputs"))

        if not (content or chat_history or agent_outputs or document_urls or document_uploads or image_inputs):
            raise ValueError(
                "INPUT_INVALID: At least one input is required: content, chat_history, agent_outputs, document_urls, document_uploads, or image_inputs."
            )

        tenant_id = str(params.get("tenant_id") or ctx.tenant_id or "acme").strip() or "acme"
        output_skill = str(params.get("skills") or "pptx").strip().lower()
        if output_skill not in ("pptx", "docx"):
            raise ValueError(f"INPUT_INVALID: Unsupported skill '{output_skill}'. Must be 'pptx' or 'docx'.")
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
            content_chars=len(content),
            chat_turns=len(chat_history),
            agent_outputs=len(agent_outputs),
            documents=len(document_urls),
            uploads=len(document_uploads),
            images=len(image_inputs),
        )

        # ── Stage 1: Build evidence ──────────────────────────────────
        evidence_items, source_counts = await build_evidence_items(
            free_form_content=content,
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
        template_source = "none"
        delete_template_after_fetch = bool(params.get("delete_template_after_fetch"))
        requested_enable_slide_mapping = bool(params.get("enable_slide_mapping"))
        # PPTX now uses local population as the primary/only generation path.
        enable_slide_mapping = (not is_docx)
        if not is_docx and not requested_enable_slide_mapping:
            logger.info("slide_mapping_forced_enabled", reason="pptx_local_population_primary")
        template_structure: dict[str, Any] | None = None

        def add_template_candidate(
            *,
            filename: str,
            content: bytes | None,
            content_type: str | None = None,
        ) -> None:
            if not content:
                return
            _validate_template_candidate(
                filename=filename,
                content=content,
                is_docx=is_docx,
            )
            normalized_name = _normalize_template_filename(filename, is_docx)
            upload_candidates.append(
                {
                    "filename": normalized_name,
                    "content": content,
                    "content_type": content_type or cs._content_type_from_filename(normalized_name),
                    "is_template": True,
                }
            )

        template_url = str(params.get("template_url") or "").strip()
        if not is_docx and not template_url:
            raise ValueError(
                "TEMPLATE_INVALID: For PPTX local population, provide template_url as a MinIO bucket/key path or presigned URL."
            )

        if template_url:
            template_source = "template_url"
            minio_ref = cs._parse_minio_path(template_url) or _extract_minio_bucket_key_from_signed_url(template_url)
            template_content, tpl_name, content_type = await _fetch_url_bytes(template_url)
            add_template_candidate(
                filename=tpl_name,
                content=template_content,
                content_type=cs._content_type_from_filename(_normalize_template_filename(tpl_name, is_docx)) if not is_docx else content_type,
            )
            if minio_ref and delete_template_after_fetch:
                bucket, key = minio_ref
                try:
                    delete_temp_artifact(f"{bucket}/{key}")
                    logger.info("template_source_deleted", bucket=bucket, key=key)
                except Exception as exc:
                    logger.warning(
                        "template_source_delete_failed",
                        bucket=bucket,
                        key=key,
                        error=str(exc),
                    )
        else:
            template_upload = params.get("template_upload") if isinstance(params.get("template_upload"), dict) else None
            if template_upload:
                template_source = "template_upload"
                content_b64 = str(template_upload.get("content_base64") or "")
                template_content = decode_base64(content_b64) if content_b64 else None
                if not template_content:
                    raise ValueError("TEMPLATE_INVALID: template_upload.content_base64 is missing or invalid base64.")
                add_template_candidate(
                    filename=str(template_upload.get("filename") or ("template.docx" if is_docx else "template.pptx")),
                    content=template_content,
                    content_type=str(template_upload.get("content_type") or "") or None,
                )
            else:
                template_path = str(params.get("template_path") or "").strip()
                if template_path:
                    template_source = "template_path"
                    path = Path(template_path)
                    if not path.exists():
                        raise ValueError(f"TEMPLATE_INVALID: Template path not found: {template_path}")
                    add_template_candidate(
                        filename=path.name,
                        content=path.read_bytes(),
                        content_type=cs._content_type_from_filename(_normalize_template_filename(path.name, is_docx)),
                    )

        # Auto-discover default template only for DOCX path.
        if is_docx and not upload_candidates:
            discovered_template = _discover_default_template(is_docx=is_docx)
            if discovered_template:
                template_source = "auto_discovered"
                logger.info(
                    "claude_skills_ppt_discovered_template",
                    template_path=str(discovered_template),
                )
                add_template_candidate(
                    filename=discovered_template.name,
                    content=discovered_template.read_bytes(),
                    content_type=cs._content_type_from_filename(_normalize_template_filename(discovered_template.name, is_docx)),
                )

        container_upload_ids: list[str] = []
        if is_docx:
            for candidate in upload_candidates:
                file_id = await upload_file_to_foundry(
                    filename=candidate["filename"],
                    content=candidate["content"],
                    content_type=candidate.get("content_type"),
                )
                container_upload_ids.append(file_id)
                uploaded_filenames.append(candidate["filename"])
        else:
            uploaded_filenames = [str(c.get("filename") or "") for c in upload_candidates if c.get("filename")]

        if upload_candidates and not is_docx:
            # Sanitize user-provided template content into a mapping-safe working copy.
            try:
                upload_candidates[0]["content"] = _sanitize_ppt_template_for_mapping(
                    template_bytes=upload_candidates[0]["content"],
                )
            except Exception as exc:
                raise ValueError(f"TEMPLATE_INVALID: Could not sanitize PPT template for mapping: {exc}") from exc

            # Parse structure from the first resolved template before LLM generation.
            primary_template = upload_candidates[0]
            template_structure = _parse_ppt_template_structure(
                content=primary_template["content"],
                filename=str(primary_template["filename"]),
            )
            _ensure_supported_ppt_template(template_structure)
            logger.info(
                "template_structure_parsed",
                template_filename=template_structure.get("template_filename"),
                slide_count=template_structure.get("slide_count"),
                total_placeholders=template_structure.get("total_placeholders"),
                title_placeholders=template_structure.get("total_title_placeholders"),
                body_placeholders=template_structure.get("total_body_placeholders"),
            )

        # Build evidence prompt from extracted items (for context extraction LLM)
        evidence_prompt = _build_evidence_prompt(evidence_items)
        evidence_prompt = _trim_text(
            evidence_prompt,
            max_chars=_resolve_int_env("CLAUDE_PPT_MAX_EVIDENCE_PROMPT_CHARS", 8_000),
            label="evidence_prompt",
        )

        logger.info(
            "claude_skills_ppt_uploads_done",
            foundry_files=len(container_upload_ids),
            uploaded_filenames=uploaded_filenames,
            template_source=template_source,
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
                max_tokens=min(max_tokens, _resolve_int_env("CLAUDE_PPT_MAX_CONTEXT_EXTRACT_TOKENS", 2_048)),
                observability_context=llm_observability_context,
            )
        except Exception as exc:
            logger.warning("context_extraction_llm_failed", error=str(exc))

        # Fallback: use the raw evidence prompt (truncated) if extraction failed
        if not extracted_context:
            logger.info("using_raw_evidence_as_fallback")
            extracted_context = evidence_prompt[:60_000]

        extracted_context = _trim_text(
            extracted_context,
            max_chars=_resolve_int_env("CLAUDE_PPT_MAX_EXTRACTED_CONTEXT_CHARS", 6_000),
            label="extracted_context",
        )

        logger.info(
            "claude_skills_ppt_context_extracted",
            context_len=len(extracted_context),
            estimated_tokens=_estimate_tokens(extracted_context),
        )

        # ── Stage 3.5: Build slide mapping via streamed Sonnet call ─
        slide_mapping_raw = ""
        slide_mapping_valid = False
        slide_mapping_error = ""
        slide_mapping_slides_count = 0
        slide_mapping_payload: dict[str, Any] | None = None
        if not is_docx and isinstance(template_structure, dict):
            try:
                mapping_system_prompt = build_slide_mapping_system_prompt(
                    template_structure=template_structure,
                    slide_mapping_schema=slide_mapping_json_schema(),
                    tone="executive",
                )
                # Ensure content and extracted_context are strings before concatenation
                content_str = (
                    content.decode("utf-8", errors="replace")
                    if isinstance(content, bytes)
                    else str(content or "")
                )
                context_str = (
                    extracted_context.decode("utf-8", errors="replace")
                    if isinstance(extracted_context, bytes)
                    else str(extracted_context or "")
                )
                context_str = _trim_text(
                    context_str,
                    max_chars=_resolve_int_env("CLAUDE_PPT_MAX_MAPPING_CONTEXT_CHARS", 6_000),
                    label="mapping_context",
                )
                mapping_user_prompt = "\n\n".join(
                    [
                        "Map the content to template slides using the provided structure and schema.",
                        "User content:\n" + (content_str or "(No explicit content provided)"),
                        "Executive Briefing:\n" + context_str,
                    ]
                )
                mapping_user_prompt = _trim_text(
                    mapping_user_prompt,
                    max_chars=_resolve_int_env("CLAUDE_PPT_MAX_MAPPING_PROMPT_CHARS", 12_000),
                    label="mapping_user_prompt",
                )
                logger.info(
                    "slide_mapping_prompt_sizes",
                    content_len=len(content_str),
                    context_len=len(context_str),
                    user_prompt_len=len(mapping_user_prompt),
                    system_prompt_len=len(mapping_system_prompt),
                    slide_count=int(template_structure.get("slide_count", 0) or 0),
                )
                slide_mapping_raw = await generate_slide_mapping_with_llm(
                    prompt_text=mapping_user_prompt,
                    system_prompt=mapping_system_prompt,
                    temperature=min(temperature, 0.4),
                    max_tokens=min(max_tokens, _resolve_int_env("CLAUDE_PPT_MAX_MAPPING_OUTPUT_TOKENS", 3_072)),
                    observability_context=llm_observability_context,
                )
            except Exception as exc:
                slide_mapping_error = str(exc)
                logger.warning(
                    "slide_mapping_generation_failed",
                    error=str(exc),
                    error_type=type(exc).__name__,
                )

            if slide_mapping_raw:
                try:
                    parsed_mapping = parse_slide_mapping_json(slide_mapping_raw)
                    slide_mapping_valid = True
                    slide_mapping_slides_count = len(parsed_mapping.slides)
                    slide_mapping_payload = parsed_mapping.model_dump()
                except Exception as exc:
                    slide_mapping_error = str(exc)
                    logger.warning("slide_mapping_validation_failed", error=slide_mapping_error)

            logger.info(
                "slide_mapping_generation_done",
                response_len=len(slide_mapping_raw),
                valid=slide_mapping_valid,
            )

            if not slide_mapping_raw:
                detail = slide_mapping_error or "Slide mapping returned empty output."
                raise ValueError(f"TEMPLATE_MAPPING_FAILED: {detail}")

            if not slide_mapping_valid:
                detail = slide_mapping_error or "Slide mapping JSON failed validation."
                raise ValueError(f"TEMPLATE_MAPPING_FAILED: {detail}")
        elif not is_docx and not isinstance(template_structure, dict):
            raise ValueError("TEMPLATE_INVALID: PPTX local population requires a valid template structure.")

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
                prompt_parts.append("Use the attached DOCX template for style and structure.")
        else:
            system_prompt = PPT_SKILLS_SYSTEM
            continuation_msg = "Please continue and finish generating the PowerPoint output file."
            prompt_parts = [
                "Generate a PPTX from the Executive Briefing.",
                "Use the attached template for visual system, agenda, order, and layout.",
                "Use briefing facts only; do not copy content-template wording.",
                "Replace placeholders in the template with briefing-grounded values.",
                "Keep section titles contiguous and non-repeating across non-consecutive slides.",
                "Use charts only when they are decision-relevant and have sufficient numeric data.",
                "If a chart has no valid data, convert the slide to a general content slide.",
                "Rebuild any included chart data from briefing values and distribute charts across sections when multiple charts are used.",
                "If data is insufficient for chart/table placeholders, use concise bullets or 'No data available'.",
            ]
            if uploaded_filenames:
                prompt_parts.append("Use the attached template as the guide; generate all slide text and data from the briefing context.")

        prompt_parts.append("Executive Briefing:\n" + extracted_context)
        generation_prompt = "\n\n".join(p for p in prompt_parts if p)
        generation_prompt = _trim_text(
            generation_prompt,
            max_chars=_resolve_int_env("CLAUDE_PPT_MAX_SKILLS_PROMPT_CHARS", 12_000),
            label="skills_generation_prompt",
        )

        logger.info(
            "claude_skills_final_prompt",
            prompt_len=len(generation_prompt),
            estimated_tokens=_estimate_tokens(generation_prompt),
            skills=[output_skill],
            tools_count=len(tools),
            container_uploads_count=len(container_upload_ids),
        )

        # Prefer deterministic template population when mapping JSON is valid.
        used_local_template_populator = False
        population_stats = {
            "mapped_slides": 0,
            "titles_written": 0,
            "bodies_written": 0,
            "notes_written": 0,
        }
        if not is_docx:
            if not bool(upload_candidates):
                raise ValueError("TEMPLATE_INVALID: PPTX local population requires a template input.")
            if not slide_mapping_valid or not isinstance(slide_mapping_payload, dict):
                detail = slide_mapping_error or "Slide mapping unavailable for local population."
                raise ValueError(f"TEMPLATE_MAPPING_FAILED: {detail}")
            try:
                file_bytes, population_stats = _populate_template_with_slide_mapping(
                    template_bytes=upload_candidates[0]["content"],
                    mapping_payload=slide_mapping_payload,
                )
                output_filename = default_filename
                used_local_template_populator = True
            except Exception as exc:
                logger.warning("template_population_failed", error=str(exc))
                raise ValueError(f"TEMPLATE_MAPPING_FAILED: {exc}") from exc
        else:
            try:
                file_bytes, output_filename = await generate_file_with_skills(
                    prompt_text=generation_prompt,
                    temperature=temperature,
                    max_tokens=min(max_tokens, _resolve_int_env("CLAUDE_PPT_MAX_SKILLS_OUTPUT_TOKENS", 4_096)),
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
                    raise ValueError(f"MODEL_CALL_FAILED: {exc}") from exc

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
            raise ValueError(
                f"ARTIFACT_WRITE_FAILED: {artifact_upload.get('error') or f'Failed to upload {file_ext.upper()} artifact'}"
            )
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
            "template_used": bool(upload_candidates),
            "resolved_template_path": uploaded_filenames[0] if uploaded_filenames else None,
            "template_structure": {
                "slide_count": int(template_structure.get("slide_count", 0)) if isinstance(template_structure, dict) else 0,
                "total_placeholders": int(template_structure.get("total_placeholders", 0)) if isinstance(template_structure, dict) else 0,
                "title_placeholders": int(template_structure.get("total_title_placeholders", 0)) if isinstance(template_structure, dict) else 0,
                "body_placeholders": int(template_structure.get("total_body_placeholders", 0)) if isinstance(template_structure, dict) else 0,
            },
            "slide_mapping": {
                "requested": bool(not is_docx and isinstance(template_structure, dict)),
                "response_chars": len(slide_mapping_raw),
                "valid": slide_mapping_valid,
                "mapped_slides": slide_mapping_slides_count,
                "validation_error": slide_mapping_error,
            },
            "template_population": {
                "mode": "python_pptx" if used_local_template_populator else "skills",
                "mapped_slides": int(population_stats.get("mapped_slides", 0)),
                "titles_written": int(population_stats.get("titles_written", 0)),
                "bodies_written": int(population_stats.get("bodies_written", 0)),
                "notes_written": int(population_stats.get("notes_written", 0)),
            },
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
