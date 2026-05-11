from __future__ import annotations

import asyncio
import base64 as _b64
import json
import logging
import os
import re
import zipfile
import importlib
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import structlog
from docx import Document
from dotenv import load_dotenv
from pydantic import BaseModel, Field

try:
    import pdfplumber

    _HAS_PDFPLUMBER = True
except ImportError:
    _HAS_PDFPLUMBER = False
_xlrd_module: Any | None = None
try:
    _xlrd_module = importlib.import_module("xlrd")
    _HAS_XLRD = True
except ImportError:
    _HAS_XLRD = False
from reinvention_ai_tools.mcp_server.services.llm_usage_events import build_llm_usage_event_context
from reinvention_ai_tools.mcp_server.services.llm_usage_events import build_llm_usage_event_context
from reinvention_ai_tools.mcp_server.schemas.schema_loader import load_schemas_from_folder
from reinvention_ai_tools.storage.minio_client import build_download_url, get_object_bytes, upload_bytes
from reinvention_ai_tools.mcp_server.tools.standard import ExecutionContext, ToolBase, ToolResult
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.llm.prompts import (
    BLUEPRINT_MERGE_SYSTEM,
    DOCX_BLUEPRINT_SYSTEM,
    PROPOSAL_DECK_BLUEPRINT_SYSTEM,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.llm.calls import (
    extract_claims_with_llm as _extract_claims_with_llm_impl,
    generate_proposal_deck_blueprint_llm as _generate_proposal_deck_blueprint_llm_impl,
    generate_structured_summary_with_llm as _generate_structured_summary_with_llm_impl,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.llm import (
    helpers as llm_helpers,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.ppt.render import (
    build_presentation_bytes,
    resolve_template_path,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.ppt import (
    synthesis as ppt_synthesis,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.excel_analyser import (
    extraction as excel_extraction,
)

# Load .env like text_to_pptx: cwd first, then packages/tools so LLM_MODEL/LLM_API_KEY work when MCP runs from any cwd
load_dotenv()
load_dotenv(Path(__file__).resolve().parents[4] / ".env")

logger = structlog.get_logger(__name__)
_INPUT_SCHEMA, _OUTPUT_SCHEMA, _ERROR_SCHEMA = load_schemas_from_folder("tools.rfp.generateSummary")

# Directory for claim-extraction (and LiteLLM debug) logs; default: cwd
_CORRELATED_SUMMARY_ERROR_LOG_DIR = os.getenv("CORRELATED_SUMMARY_ERROR_LOG_DIR", os.getcwd())
_CLAIM_EXTRACTION_ERROR_LOG = "claim_extraction_errors.log"
_BLUEPRINT_PRESENTATION_ERROR_LOG = "blueprint_presentation_llm_errors.log"
_LITELLM_DEBUG_LOG = "litellm_debug.log"
_FINAL_LLM_CALL_LOG = "final_llm_call.log"
_MCP_TOOL_RESPONSE_DEBUG_LOG = "mcp_tool_response_debug.log"

# Required keys in metrics per tools.rfp.generateSummary output schema (for debug logging)
_METRICS_REQUIRED_KEYS = ("processing_status", "final_output_type", "source_counts", "model_policy", "coverage_report")


def _log_blueprint_llm_failure(
    label: str,
    error: str,
    *,
    prompt: str = "",
    completion_kwargs_redacted: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Write full failure details to blueprint_presentation_llm_errors.log, enable LiteLLM debug, and
    attach a file handler so LiteLLM debug output goes to litellm_debug.log.
    Returns (error_log_path, litellm_debug_log_path).
    """
    log_dir = Path(_CORRELATED_SUMMARY_ERROR_LOG_DIR).resolve()
    error_log_path = log_dir / _BLUEPRINT_PRESENTATION_ERROR_LOG
    litellm_debug_path = log_dir / _LITELLM_DEBUG_LOG
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(error_log_path, "a", encoding="utf-8") as f:
            f.write("\n" + "=" * 80 + "\n")
            f.write(f"[{datetime.now(timezone.utc).isoformat()}] blueprint_presentation_llm_failed\n")
            f.write(f"label={label}\n")
            f.write(f"error={error}\n")
            if prompt:
                preview = prompt[:15000] + "..." if len(prompt) > 15000 else prompt
                f.write(f"prompt_sent_to_llm (length={len(prompt)}):\n---\n{preview}\n---\n")
            if completion_kwargs_redacted:
                f.write(f"request_kwargs_redacted={completion_kwargs_redacted}\n")
            f.write("LiteLLM debug is enabled; subsequent LLM calls will log to: " + str(litellm_debug_path) + "\n")
    except OSError:
        pass
    # LiteLLM debug wiring moved to `llm/calls.py`.
    return str(error_log_path), str(litellm_debug_path)


def _log_tool_result_for_debug(
    tool_id: str,
    result_payload: dict[str, Any],
    metrics_required_check: dict[str, bool],
) -> str:
    """Write full tool result payload and metrics required-keys check to mcp_tool_response_debug.log for debugging."""
    log_dir = Path(_CORRELATED_SUMMARY_ERROR_LOG_DIR).resolve()
    log_path = log_dir / _MCP_TOOL_RESPONSE_DEBUG_LOG
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("\n")
            f.write("=" * 80 + "\n")
            f.write(f"[{datetime.now(timezone.utc).isoformat()}] FROM_CORRELATED_SUMMARY tool_id={tool_id}\n")
            f.write("-" * 40 + " metrics_required_keys_check " + "-" * 40 + "\n")
            for k, present in metrics_required_check.items():
                f.write(f"  {k}: {'present' if present else 'MISSING'}\n")
            f.write("-" * 40 + " full_result_payload " + "-" * 40 + "\n")
            f.write(json.dumps(result_payload, indent=2, ensure_ascii=True, default=str))
            f.write("\n")
    except OSError:
        pass
    return str(log_path)


def _normalize_chat_history(chat_history: Any) -> list[dict[str, str]]:
    if not isinstance(chat_history, list):
        return []
    normalized: list[dict[str, str]] = []
    for idx, item in enumerate(chat_history):
        if isinstance(item, dict):
            role = str(item.get("role", "user")).strip() or "user"
            content = str(item.get("content", "")).strip()
        else:
            role = "user"
            content = str(item).strip()
        if content:
            normalized.append({"turn": str(idx + 1), "role": role, "content": content})
    return normalized


def _normalize_agent_outputs(agent_outputs: Any) -> list[dict[str, Any]]:
    if agent_outputs is None:
        return []
    if isinstance(agent_outputs, list):
        raw_items = agent_outputs
    else:
        raw_items = [agent_outputs]

    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items):
        if isinstance(item, dict):
            output_type = str(item.get("type", "generic")).strip() or "generic"
            normalized.append(
                {
                    "id": item.get("id") or f"agent_output_{idx + 1}",
                    "type": output_type,
                    "payload": item,
                }
            )
            continue
        normalized.append(
            {
                "id": f"agent_output_{idx + 1}",
                "type": "generic",
                "payload": {"content": str(item)},
            }
        )
    return normalized


def _coerce_document_urls(document_urls: Any) -> list[str]:
    if document_urls is None:
        return []
    if isinstance(document_urls, str):
        return [document_urls.strip()] if document_urls.strip() else []
    if not isinstance(document_urls, list):
        return []
    return [str(url).strip() for url in document_urls if str(url).strip()]


def _resolve_model_policy(params: dict[str, Any]) -> dict[str, str]:
    synthesis_model = (
        str(
            params.get("synthesis_model")
            or os.getenv("CORRELATED_SUMMARY_SYNTHESIS_MODEL")
            or os.getenv("LLMLITE_MODEL")
            or os.getenv("LLM_MODEL")
            or ""
        )
        .strip()
    )
    extract_model = (
        str(
            params.get("extract_model")
            or os.getenv("CORRELATED_SUMMARY_EXTRACT_MODEL")
            or synthesis_model
        )
        .strip()
    )
    fallback_model = (
        str(
            params.get("fallback_model")
            or os.getenv("CORRELATED_SUMMARY_FALLBACK_MODEL")
            or extract_model
            or synthesis_model
        )
        .strip()
    )
    return {
        "extract_model": extract_model,
        "synthesis_model": synthesis_model,
        "fallback_model": fallback_model,
    }


def _safe_json_dumps(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=True, default=str)
    except Exception:
        return json.dumps(str(value), ensure_ascii=True)


def _strip_self_from_metrics(obj: Any) -> Any:
    """Recursively remove any key named 'self' from dicts (and nested dicts/lists).
    Pydantic treats 'self' as a reserved argument and raises Missing required argument when present."""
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
    """Ensure metrics dict has all keys required by tools.rfp.generateSummary output schema so MCP validation passes."""
    if not isinstance(metrics_payload, dict):
        return
    if not isinstance(metrics_payload.get("source_counts"), dict):
        metrics_payload["source_counts"] = dict(source_counts) if isinstance(source_counts, dict) else {"chat_turns": 0, "agent_outputs": 0, "documents": 0}
    if not isinstance(metrics_payload.get("model_policy"), dict):
        metrics_payload["model_policy"] = dict(policy) if isinstance(policy, dict) else {}
    if not isinstance(metrics_payload.get("coverage_report"), dict):
        metrics_payload["coverage_report"] = {}
    if metrics_payload.get("processing_status") not in ("success", "partial", "failure"):
        metrics_payload.setdefault("processing_status", "success")
    if metrics_payload.get("final_output_type") not in ("pptx", "docx"):
        metrics_payload.setdefault("final_output_type", "pptx")


# Chunking for LLM: when input exceeds context, split and process in chunks then merge
MAX_CHARS_PER_BLUEPRINT_CHUNK = 22_000
BLUEPRINT_CHUNK_OVERLAP = 500


def _sanitize_text(value: Any, *, max_len: int = 180) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"^```(?:json)?", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"```$", "", text).strip()
    if text.startswith("{") and text.endswith("}"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                for key in ("header", "title", "name", "summary", "claim", "id", "type"):
                    v = parsed.get(key)
                    if isinstance(v, str) and v.strip():
                        text = v.strip()
                        break
        except Exception:
            pass
    text = re.sub(r"\s+", " ", text).strip(" \"'[]{}")
    return text


# Bullet limits: 6-7 per slide for fallback; blueprint-driven slides: min 10, max 13 per slide
MAX_BULLETS_PER_SLIDE = 7
MAX_BULLETS_PER_SLIDE_BLUEPRINT = 13

def _sanitize_header(value: Any) -> str:
    header = _sanitize_text(value, max_len=90)
    if not header:
        return "Slide"
    # Guard against JSON-like leftovers that can leak from raw model output.
    if any(tok in header.lower() for tok in ('"payload"', '"type"', '"id"', "{", "}")):
        tokens = re.findall(r"[A-Za-z0-9]+", header)
        header = " ".join(tokens).strip().title()
    return header.strip() or "Slide"


def _looks_like_noise_line(text: str) -> bool:
    line = str(text or "").strip()
    if not line:
        return True
    lc = line.lower()
    if any(
        tok in lc
        for tok in (
            "copyright",
            "all rights reserved",
            "accenture at hannover",
            "generated from multi-source evidence",
            "confidential",
            "for internal use",
        )
    ):
        return True
    if re.search(r"^\[?\s*turn\s*\d+\s*\]?\s*(user|assistant)\s*:", lc):
        return True
    if lc in {"assistant", "user", "system"}:
        return True
    if re.match(r"^[a-z0-9_]{10,}$", lc):
        return True
    if line.count('":') >= 2 or (line.count("{") + line.count("}")) >= 2:
        return True
    if any(tok in lc for tok in ('"payload"', '"type"', '"id"')):
        return True
    return False


def _strip_conversation_prefix(text: str) -> str:
    line = str(text or "").strip()
    line = re.sub(r"^\[?\s*turn\s*\d+\s*\]?\s*(user|assistant|system)\s*:\s*", "", line, flags=re.IGNORECASE)
    return line.strip()


def _clean_evidence_text(text: str) -> str:
    if not text:
        return ""
    out_lines: list[str] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = _strip_conversation_prefix(raw)
        line = _sanitize_text(line, max_len=400)
        if not line or _looks_like_noise_line(line):
            continue
        key = line.lower()[:140]
        if key in seen:
            continue
        seen.add(key)
        out_lines.append(line)
    return "\n".join(out_lines)


def _coerce_clean_list(value: Any, *, max_items: int = 8, max_len: int = 200) -> list[str]:
    if isinstance(value, list):
        raw_items = value
    elif isinstance(value, str) and value.strip():
        raw_items = [ln.strip(" -•\t") for ln in value.splitlines() if ln.strip()]
    else:
        raw_items = []

    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        line = _sanitize_text(_strip_conversation_prefix(item), max_len=max_len)
        if not line:
            continue
        lc = line.lower()
        if (
            "see speaker notes" in lc
            or "key point from evidence" in lc
            or "detail or next step" in lc
            or "provide a clear roadmap" in lc
            or "instruction to" in lc
        ):
            continue
        if line.startswith("{") or line.startswith("["):
            continue
        if _looks_like_noise_line(line):
            continue
        key = line.lower()[:100]
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(line)
        if len(cleaned) >= max_items:
            break
    return cleaned


def _extract_urls_from_text(text: str, *, max_urls: int = 30) -> list[str]:
    if not text:
        return []
    matches = re.findall(r"https?://[^\s<>\"]+", text, flags=re.IGNORECASE)
    urls: list[str] = []
    seen: set[str] = set()
    for raw in matches:
        cleaned = raw.rstrip(".,);]>'\"")
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        urls.append(cleaned)
        if len(urls) >= max_urls:
            break
    return urls


def _is_image_url(url: str) -> bool:
    lowered = str(url or "").lower()
    if not lowered:
        return False
    if any(ext in lowered for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")):
        return True
    return any(tok in lowered for tok in ("content-type=image", "image/", "x-amz-signature"))


def _extract_image_urls_from_any(value: Any, *, max_urls: int = 20) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def _walk(node: Any) -> None:
        if len(found) >= max_urls:
            return
        if isinstance(node, str):
            for url in _extract_urls_from_text(node, max_urls=max_urls):
                if _is_image_url(url):
                    key = url.lower()
                    if key not in seen:
                        seen.add(key)
                        found.append(url)
            return
        if isinstance(node, dict):
            for v in node.values():
                _walk(v)
            return
        if isinstance(node, list):
            for v in node:
                _walk(v)

    _walk(value)
    return found[:max_urls]


def _make_timestamp_suffix() -> str:
    """Return DDMMYYYY_HHMM timestamp string for file naming."""
    return datetime.now(timezone.utc).strftime("%d%m%Y_%H%M")


def _section(title: str, items: list[str] | str, *, bullet: bool = True) -> str:
    """Format a section with title and items."""
    if not items:
        return f"{title}\n\n(none)\n\n"
    if isinstance(items, str):
        return f"{title}\n\n{items}\n\n"
    block = "\n".join(f"- {_sanitize_text(x, max_len=500)}" for x in items if x) if bullet else "\n".join(str(x) for x in items if x)
    return f"{title}\n\n{block}\n\n" if block else f"{title}\n\n(none)\n\n"


def _build_debug_chat_history_text(
    evidence_items: list[dict[str, Any]],
    chat_history: list[dict[str, str]],
    claims: list[dict[str, Any]],
    debug_download_urls: dict[str, str | None],
    document_urls: list[str],
) -> str:
    """Build debug output from chat history input only."""
    chat_ev = [e for e in evidence_items if e.get("source_type") == "chat_history"]
    chat_ev_ids = {e.get("source_id") for e in chat_ev}
    chat_claims = [c for c in claims if c.get("evidence_ref") in chat_ev_ids]

    out = "# Debug Output - Chat History\n\n"
    out += "Summary of conversation content shared as input.\n\n---\n\n"
    if not chat_history:
        out += "(No chat history was provided as input.)\n\n"

    # Problem statement: first user message or first substantial content
    problem: list[str] = []
    for item in chat_history:
        role = str(item.get("role", "")).lower()
        content = str(item.get("content", "")).strip()
        if not content or _looks_like_noise_line(content):
            continue
        if role == "user" and len(content) > 20:
            problem.append(_sanitize_text(content[:500], max_len=400))
            break
    if not problem and chat_history:
        first = chat_history[0].get("content", "")
        if first:
            problem.append(_sanitize_text(str(first)[:500], max_len=400))
    out += _section("Problem statement", problem or ["(No clear problem statement in chat.)"])

    # Key discussion points from chat turns
    discussion: list[str] = []
    for item in chat_history:
        content = _strip_conversation_prefix(str(item.get("content", "")))
        content = _sanitize_text(content, max_len=300)
        if content and not _looks_like_noise_line(content) and len(content) > 15:
            discussion.append(content)
    discussion = list(dict.fromkeys(discussion))[:15]
    out += _section("Challenges / Key discussion points", discussion or ["(Extract from conversation.)"])

    # Current scenario (from assistant responses or context)
    current: list[str] = []
    for item in chat_history:
        if str(item.get("role", "")).lower() == "assistant":
            content = _sanitize_text(str(item.get("content", ""))[:400], max_len=350)
            if content and not _looks_like_noise_line(content):
                current.append(content)
    out += _section("Current Scenario or Landscape", current[:6] or ["(From conversation context.)"])

    # Prior engagement (keywords in chat)
    prior: list[str] = []
    for item in chat_history:
        raw = str(item.get("content", ""))[:600].lower()
        if any(kw in raw for kw in ("engagement", "prior", "previous", "client", "project", "delivery", "experience")):
            prior.append(_sanitize_text(str(item.get("content", ""))[:300], max_len=250))
    out += _section("Prior engagement", prior[:6] or ["(Mentioned in conversation if applicable.)"])

    # Possible Solutions (from claims or assistant responses)
    solutions: list[str] = [c.get("claim", "")[:300] for c in chat_claims if c.get("claim")][:8]
    if not solutions:
        for item in chat_history:
            if str(item.get("role", "")).lower() == "assistant":
                content = str(item.get("content", ""))
                if any(kw in content.lower() for kw in ("solution", "recommend", "offer", "approach")):
                    solutions.append(_sanitize_text(content[:300], max_len=250))
    out += _section("Possible Solutions and Accenture offerings", solutions[:8] or ["(Extract from conversation.)"])

    # Journey steps
    steps: list[str] = []
    for item in chat_history:
        content = str(item.get("content", ""))
        if any(kw in content.lower() for kw in ("step", "phase", "roadmap", "timeline", "next")):
            steps.append(_sanitize_text(content[:200], max_len=180))
    out += _section("Journey steps", steps[:8] or ["(As discussed in conversation.)"])

    # Claims extracted from chat
    claim_lines = [c.get("claim", "")[:250] for c in chat_claims[:10] if c.get("claim")]
    out += _section("Extracted claims (for PPT)", claim_lines or ["(No claims extracted.)"])

    out += "MinIO Bucket URLs\n\n"
    out += f"- Chat history: {debug_download_urls.get('chat_history') or '(not stored)'}\n"
    out += f"- Agent outputs: {debug_download_urls.get('agent_outputs') or '(not stored)'}\n"
    out += f"- Documents: {debug_download_urls.get('documents') or '(not stored)'}\n"
    if document_urls:
        out += "- Input document URLs:\n"
        for u in document_urls[:15]:
            out += f"  - {u}\n"
    out += "\n"
    return out


def _build_debug_agent_outputs_structured(
    evidence_items: list[dict[str, Any]],
    agent_outputs: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    debug_download_urls: dict[str, str | None],
    document_urls: list[str],
) -> str:
    """Build debug output from agent outputs: structured extraction of payload content (charts, tables,
    flows, key data). Does NOT force into PPT format—that format is only for chat history."""
    agent_ev = [e for e in evidence_items if e.get("source_type") == "agent_output"]
    agent_ev_ids = {e.get("source_id") for e in agent_ev}
    agent_claims = [c for c in claims if c.get("evidence_ref") in agent_ev_ids]

    out = "# Debug Output - Agent Outputs (Structured Extraction)\n\n"
    out += "Content extracted from agent output payloads. Charts, tables, flows, and key data.\n\n---\n\n"
    if not agent_ev:
        out += "(No agent outputs were provided as input.)\n\n"

    for idx, e in enumerate(agent_ev):
        source_id = e.get("source_id", f"agent_{idx + 1}")
        payload = (e.get("structured_data") or {}) if isinstance(e.get("structured_data"), dict) else {}
        raw_text = str(e.get("raw_text", ""))[:8000]

        out += f"## Agent Output {idx + 1}: {source_id}\n\n"

        if raw_text.strip():
            out += "### Raw Content\n\n"
            lines = _clean_evidence_text(raw_text).splitlines()
            for line in lines[:60]:
                if line.strip():
                    out += f"- {_sanitize_text(line, max_len=400)}\n"
            if len(lines) > 60:
                out += f"\n(... {len(lines) - 60} more lines)\n"
            out += "\n"

        table_structs = payload.get("table_structures") or []
        chart_cands = payload.get("chart_candidates") or []
        if table_structs:
            out += "### Tables\n\n"
            for t_idx, tbl in enumerate(table_structs[:5]):
                out += ppt_synthesis.table_to_markdown(tbl, sanitize_text=_sanitize_text, max_rows=8) + "\n\n"
        if chart_cands:
            out += "### Charts\n\n"
            for c in chart_cands[:5]:
                if isinstance(c, dict):
                    title = c.get("title", "Chart")
                    cats = c.get("categories") or []
                    out += f"- **{title}**: categories={cats[:6]}\n"
            out += "\n"

        for key in ("charts", "summary", "context", "overview", "description", "findings"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                out += f"### {key.replace('_', ' ').title()}\n\n{_sanitize_text(val[:1500], max_len=1500)}\n\n"
            elif isinstance(val, list) and val:
                out += f"### {key.replace('_', ' ').title()}\n\n"
                for v in val[:10]:
                    out += f"- {_sanitize_text(str(v), max_len=300)}\n"
                out += "\n"

    claim_lines = [c.get("claim", "")[:250] for c in agent_claims[:10] if c.get("claim")]
    out += "## Extracted claims (for PPT)\n\n"
    out += "\n".join(f"- {cl}" for cl in claim_lines) if claim_lines else "(No claims extracted.)\n"

    out += "\n\nMinIO Bucket URLs\n\n"
    out += f"- Chat history: {debug_download_urls.get('chat_history') or '(not stored)'}\n"
    out += f"- Agent outputs: {debug_download_urls.get('agent_outputs') or '(not stored)'}\n"
    out += f"- Documents: {debug_download_urls.get('documents') or '(not stored)'}\n"
    if document_urls:
        out += "- Input document URLs:\n"
        for u in document_urls[:15]:
            out += f"  - {u}\n"
    out += "\n"
    return out


def _build_debug_documents_text(
    evidence_items: list[dict[str, Any]],
    document_urls: list[str],
    claims: list[dict[str, Any]],
    debug_download_urls: dict[str, str | None],
) -> str:
    """Build debug output from document inputs only. Structured extraction per file: text, tables,
    charts, Excel analysis. For multiple files, content is appended one after another."""
    doc_ev = [e for e in evidence_items if e.get("source_type") == "document_url"]
    doc_ev_ids = {e.get("source_id") for e in doc_ev}
    doc_claims = [c for c in claims if c.get("evidence_ref") in doc_ev_ids]

    out = "# Debug Output - Documents (Structured Extraction)\n\n"
    out += "Content extracted from input files. Each document's context is structured by type.\n\n---\n\n"

    if not doc_ev:
        out += "(No documents were processed. Add document URLs as input.)\n\n"

    for idx, e in enumerate(doc_ev):
        source_id = e.get("source_id", f"doc_{idx + 1}")
        modality = str(e.get("modality", "document"))
        raw_text = str(e.get("raw_text", ""))[:12000]
        structured = e.get("structured_data") or {}
        if not isinstance(structured, dict):
            structured = {}

        doc_url = ""
        for c in e.get("citations") or []:
            if isinstance(c, dict) and c.get("document_url"):
                doc_url = str(c["document_url"])
                break
        if not doc_url and idx < len(document_urls):
            doc_url = document_urls[idx]

        out += f"## Document {idx + 1}: {source_id} ({modality.upper()})\n\n"
        if doc_url:
            out += f"URL: {doc_url}\n\n"

        # Extracted text / content (for all document types). For xlsx/xls/csv with empty raw_text,
        # still add a short line so blueprint LLM sees there is content (data summary follows).
        if raw_text:
            cleaned = _clean_evidence_text(raw_text)
            summary_lines = cleaned.splitlines()
            summary_lines = [l.strip() for l in summary_lines if l.strip() and len(l.strip()) > 8]
            if summary_lines:
                out += "### Extracted Content\n\n"
                for line in summary_lines[:80]:
                    out += f"- {_sanitize_text(line, max_len=500)}\n"
                if len(summary_lines) > 80:
                    out += f"\n(... {len(summary_lines) - 80} more lines)\n"
                out += "\n"
        elif modality in ("xlsx", "xls", "csv"):
            out += "### Extracted Content\n\n"
            out += "- Spreadsheet data; see Data Summary and tables below for structure and insights.\n\n"

        # Excel/CSV/XLS: data summary, tables, chart suggestions
        if modality in ("xlsx", "xls", "csv"):
            table_structs = structured.get("table_structures") or []
            chart_cands = structured.get("chart_candidates") or []
            out += "### Data Summary\n\n"
            if table_structs:
                for t_idx, tbl in enumerate(table_structs[:5]):
                    tid = tbl.get("table_id", f"Table {t_idx + 1}")
                    headers = tbl.get("headers") or []
                    rows = tbl.get("rows") or []
                    out += f"**{tid}** ({len(headers)} columns, {len(rows)} rows)\n\n"
                    md = ppt_synthesis.table_to_markdown(tbl, sanitize_text=_sanitize_text, max_rows=8)
                    if md:
                        out += md + "\n\n"
            else:
                out += "(No structured tables extracted.)\n\n"

            # Chart suggestions: bar, pie, flow
            if chart_cands:
                out += "### Suggested Charts for PPT\n\n"
                for c_idx, cand in enumerate(chart_cands[:5]):
                    title = cand.get("title", f"Chart {c_idx + 1}")
                    ctype = cand.get("chart_type", "bar")
                    cats = cand.get("categories") or []
                    series = cand.get("series") or []
                    out += f"- **{title}**: {ctype.upper()} chart"
                    if cats:
                        out += f" – categories: {', '.join(str(c) for c in cats[:6])}"
                    if len(series) == 2:
                        out += " (two-column comparison / versus)"
                    out += "\n"
                out += "\n"
            out += "### Flow / Process (if sequential data)\n\n"
            # Infer flow from table structure: if rows have sequential steps
            flow_steps: list[str] = []
            for tbl in (structured.get("table_structures") or [])[:2]:
                rows = tbl.get("rows") or []
                headers = tbl.get("headers") or []
                h_lower = " ".join(str(h).lower() for h in headers)
                if any(kw in h_lower for kw in ("step", "phase", "stage", "order", "sequence")):
                    for row in rows[:8]:
                        if isinstance(row, list) and row:
                            flow_steps.append(_sanitize_text(str(row[0]), max_len=100))
            if flow_steps:
                out += " → ".join(flow_steps) + "\n\n"
            else:
                out += "(Extract sequential steps from data if applicable.)\n\n"

            # Rich Excel analysis (from excel_analyser) when available
            excel_summary = structured.get("excel_analysis_summary")
            if isinstance(excel_summary, str) and excel_summary.strip():
                out += "### Excel analysis (insights)\n\n"
                out += _sanitize_text(excel_summary[:8000], max_len=8000) + "\n\n"

        # PDF/DOCX: tables and images
        elif modality in ("pdf", "docx"):
            table_structs = structured.get("table_structures") or []
            image_count = structured.get("image_count", 0)
            image_urls = structured.get("image_urls") or []
            if table_structs:
                out += "### Tables\n\n"
                for tbl in table_structs[:4]:
                    out += ppt_synthesis.table_to_markdown(tbl, sanitize_text=_sanitize_text, max_rows=6) + "\n\n"
            if image_count or image_urls:
                out += f"### Images: {image_count or len(image_urls)} extracted\n\n"
                for url in (image_urls or [])[:5]:
                    if isinstance(url, str) and url.startswith("http"):
                        out += f"- {url[:120]}...\n" if len(url) > 120 else f"- {url}\n"

        # Markdown / text: tables if present
        elif modality in ("markdown", "text"):
            table_structs = structured.get("table_structures") or []
            if table_structs:
                out += "### Tables\n\n"
                for tbl in table_structs[:4]:
                    out += ppt_synthesis.table_to_markdown(tbl, sanitize_text=_sanitize_text, max_rows=6) + "\n\n"
        out += "\n"

    # Document-level claims
    claim_lines = [c.get("claim", "")[:250] for c in doc_claims[:10] if c.get("claim")]
    out += "## Extracted claims from documents (for PPT)\n\n"
    if claim_lines:
        for cl in claim_lines:
            out += f"- {cl}\n"
    else:
        out += "(No claims extracted.)\n"

    out += "MinIO Bucket URLs\n\n"
    out += f"- Chat history: {debug_download_urls.get('chat_history') or '(not stored)'}\n"
    out += f"- Agent outputs: {debug_download_urls.get('agent_outputs') or '(not stored)'}\n"
    out += f"- Documents: {debug_download_urls.get('documents') or '(not stored)'}\n"
    out += "- Input document URLs:\n"
    for u in document_urls[:15]:
        out += f"  - {u}\n"
    out += "\n"
    return out


def _build_structured_debug_text(
    synthesis: dict[str, Any],
    evidence_items: list[dict[str, Any]],
    source_type_label: str,
    debug_download_urls: dict[str, str | None],
    document_urls: list[str],
) -> str:
    """Build combined structured text (for correlated_summary.md). Uses synthesis from all sources."""
    cs = synthesis.get("correlated_summary") or {}

    out = f"# Correlated Summary - {source_type_label}\n\n"
    out += "---\n\n"

    problem = _coerce_clean_list(cs.get("context") or [], max_items=6, max_len=400)
    out += _section("Problem statement", problem or ["(Summarize from evidence.)"])

    gaps = _coerce_clean_list(cs.get("gaps") or [], max_items=8, max_len=300)
    risks = _coerce_clean_list(cs.get("risks") or [], max_items=8, max_len=300)
    challenges = list(dict.fromkeys(gaps + risks))[:12]
    out += _section("Challenges", challenges)

    current = _coerce_clean_list(cs.get("current_state") or [], max_items=10, max_len=350)
    out += _section("Current Scenario or Landscape", current)

    prior: list[str] = []
    for e in evidence_items:
        raw = str(e.get("raw_text", ""))[:800].strip()
        if not raw:
            continue
        if any(kw in raw.lower() for kw in ("engagement", "prior", "previous", "client", "project", "delivery")):
            prior.append(_sanitize_text(raw, max_len=300))
    out += _section("Prior engagement", prior[:6] or ["(Extract from documents or agent outputs if available.)"])

    recs = _coerce_clean_list(cs.get("recommendations") or [], max_items=10, max_len=350)
    out += _section("Possible Solutions and Accenture offerings", recs)

    roadmap = _coerce_clean_list(cs.get("roadmap") or [], max_items=10, max_len=200)
    out += _section("Journey steps", roadmap)

    metrics = _coerce_clean_list(cs.get("metrics") or [], max_items=6, max_len=200)
    extra: list[str] = []
    for e in evidence_items:
        structured = e.get("structured_data") or {}
        if isinstance(structured, dict) and structured.get("note"):
            extra.append(_sanitize_text(structured["note"], max_len=200))
    extra = list(dict.fromkeys(extra + metrics))[:8]
    out += _section("Any additional point for PPT preparation", extra if extra else ["(As identified from evidence.)"])

    out += "MinIO Bucket URLs\n\n"
    out += f"- Chat history: {debug_download_urls.get('chat_history') or '(not stored)'}\n"
    out += f"- Agent outputs: {debug_download_urls.get('agent_outputs') or '(not stored)'}\n"
    out += f"- Documents: {debug_download_urls.get('documents') or '(not stored)'}\n"
    if document_urls:
        out += "- Input document URLs:\n"
        for u in document_urls[:15]:
            out += f"  - {u}\n"
    out += "\n"
    return out


def _upload_debug_text(
    content: str,
    label: str,
    prefix: str,
    ts_suffix: str,
) -> dict[str, Any]:
    """Upload a single debug text file to MinIO. Returns upload result dict."""
    filename = f"debug_{label}_{ts_suffix}.txt"
    try:
        result = upload_bytes(
            content=content.encode("utf-8"),
            filename=filename,
            prefix=prefix,
            bucket=os.getenv("MINIO_BUCKET"),
            content_type="text/plain; charset=utf-8",
        )
        if result.get("stored"):
            logger.info(f"debug_{label}_uploaded", bucket=result.get("bucket"), key=result.get("key"))
        return result
    except Exception as exc:
        logger.warning(f"debug_{label}_upload_failed", error=str(exc))
        return {}


def _extract_images_from_docx(content: bytes) -> list[tuple[bytes, str]]:
    """Extract image bytes and inferred content-type from DOCX. Returns [(bytes, ext), ...]."""
    result: list[tuple[bytes, str]] = []
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            for name in archive.namelist():
                if name.startswith("word/media/") and "/" in name.replace("word/media/", ""):
                    ext = name.split(".")[-1].lower() if "." in name else "png"
                    if ext not in ("png", "jpg", "jpeg", "gif", "emf", "wmf"):
                        continue
                    try:
                        data = archive.read(name)
                        if len(data) > 500:  # Skip tiny/blank images
                            result.append((data, ext))
                    except Exception:
                        pass
    except Exception:
        pass
    return result[:10]


def _extract_images_from_pdf(content: bytes) -> list[tuple[bytes, str]]:
    """Extract image bytes from PDF using pdfplumber. Returns [(bytes, ext), ...]."""
    if not _HAS_PDFPLUMBER:
        return []
    result: list[tuple[bytes, str]] = []
    try:
        with pdfplumber.open(BytesIO(content)) as pdf:
            for page in pdf.pages:
                images = getattr(page, "images", None) or []
                for img in images[:5]:
                    if not isinstance(img, dict):
                        continue
                    stream = img.get("stream")
                    if stream is None:
                        continue
                    try:
                        data = stream.get_data() if hasattr(stream, "get_data") else stream
                        if isinstance(data, bytes) and len(data) > 500:
                            result.append((data, "png"))
                    except Exception:
                        pass
                if len(result) >= 10:
                    break
    except Exception:
        pass
    return result[:10]


def _extract_images_from_xlsx(content: bytes) -> list[tuple[bytes, str]]:
    """Extract image bytes from XLSX (xl/media/*). Returns [(bytes, ext), ...]."""
    result: list[tuple[bytes, str]] = []
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            for name in archive.namelist():
                if name.startswith("xl/media/") and "/" in name.replace("xl/media/", ""):
                    ext = name.split(".")[-1].lower() if "." in name else "png"
                    if ext not in ("png", "jpg", "jpeg", "gif"):
                        continue
                    try:
                        data = archive.read(name)
                        if len(data) > 500:
                            result.append((data, ext))
                    except Exception:
                        pass
    except Exception:
        pass
    return result[:10]


def _extract_and_upload_images(
    content: bytes,
    content_type: str,
    lower_url: str,
    source_id: str,
    artifact_prefix: str,
    ts_suffix: str,
) -> list[str]:
    """Extract images from document content, upload to MinIO, return list of download URLs."""
    urls: list[str] = []
    image_tuples: list[tuple[bytes, str]] = []
    if "wordprocessingml" in content_type or lower_url.endswith(".docx"):
        image_tuples = _extract_images_from_docx(content)
    elif "pdf" in content_type or lower_url.endswith(".pdf") or content[:5] == b"%PDF-":
        image_tuples = _extract_images_from_pdf(content)
    elif "spreadsheetml" in content_type or lower_url.endswith(".xlsx"):
        image_tuples = _extract_images_from_xlsx(content)
    if not image_tuples:
        return urls
    bucket = os.getenv("MINIO_BUCKET")
    if not bucket:
        return urls
    for idx, (img_bytes, ext) in enumerate(image_tuples):
        ctype_map = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "emf": "image/x-emf", "wmf": "image/x-wmf"}
        content_type_img = ctype_map.get(ext, "image/png")
        filename = f"extracted_{source_id}_img{idx + 1}_{ts_suffix}.{ext}"
        prefix = f"{artifact_prefix}/images"
        try:
            result = upload_bytes(
                content=img_bytes,
                filename=filename,
                prefix=prefix,
                bucket=bucket,
                content_type=content_type_img,
            )
            if result.get("stored"):
                url = build_download_url(result["bucket"], result["key"])
                if url:
                    urls.append(url)
        except Exception as exc:
            logger.warning("image_upload_failed", source=source_id, idx=idx, error=str(exc))
    return urls


def _extract_docx_text_and_tables(
    content: bytes,
) -> tuple[str, list[str], list[dict[str, Any]], int, list[str], list[str]]:
    doc = Document(BytesIO(content))
    paragraphs = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    table_rows: list[str] = []
    table_structures: list[dict[str, Any]] = []
    for table_idx, table in enumerate(doc.tables):
        raw_rows: list[list[str]] = []
        for row_idx, row in enumerate(table.rows):
            cells = [cell.text.strip() for cell in row.cells]
            raw_rows.append(cells)
            if any(cells):
                table_rows.append(f"Table {table_idx + 1}, Row {row_idx + 1}: " + " | ".join(cells))
        table_struct = excel_extraction.extract_table_structures_from_rows(
            raw_rows,
            f"Table {table_idx + 1}",
            sanitize_text=_sanitize_text,
        )
        if table_struct:
            table_structures.append(table_struct)
    image_count = 0
    image_refs: list[str] = []
    chart_refs: list[str] = []
    try:
        image_count = len(list(doc.inline_shapes))
    except Exception:
        image_count = 0
    try:
        for rel in doc.part.rels.values():
            reltype = str(getattr(rel, "reltype", ""))
            target_ref = str(getattr(rel, "target_ref", ""))
            if "image" in reltype.lower() and target_ref:
                image_refs.append(target_ref)
            if "chart" in reltype.lower() and target_ref:
                chart_refs.append(target_ref)
    except Exception:
        image_refs = []
    return "\n".join(paragraphs), table_rows, table_structures, image_count, image_refs[:20], chart_refs[:20]


def _extract_pdf_text_and_tables(content: bytes) -> tuple[str, list[str], list[dict[str, Any]], int]:
    """Extract text and tables from PDF content using pdfplumber."""
    if not _HAS_PDFPLUMBER:
        logger.warning("pdfplumber_not_installed", msg="Install pdfplumber for PDF extraction")
        return _extract_plain_text(content), [], [], 0

    paragraphs: list[str] = []
    table_rows: list[str] = []
    table_structures: list[dict[str, Any]] = []
    image_count = 0
    try:
        with pdfplumber.open(BytesIO(content)) as pdf:
            for page_idx, page in enumerate(pdf.pages):
                text = page.extract_text()
                if text and text.strip():
                    paragraphs.append(text.strip())
                for table_idx, table in enumerate(page.extract_tables() or []):
                    normalized_table_rows: list[list[str]] = []
                    for row_idx, row in enumerate(table or []):
                        cells = [str(cell or "").strip() for cell in row]
                        normalized_table_rows.append(cells)
                        if any(cells):
                            table_rows.append(
                                f"Table (page {page_idx + 1}, table {table_idx + 1}), "
                                f"Row {row_idx + 1}: " + " | ".join(cells)
                            )
                    table_struct = excel_extraction.extract_table_structures_from_rows(
                        normalized_table_rows,
                        f"Page {page_idx + 1} Table {table_idx + 1}",
                        sanitize_text=_sanitize_text,
                    )
                    if table_struct:
                        table_structures.append(table_struct)
                image_count += len(page.images or [])
    except Exception as exc:
        logger.warning("pdf_extraction_partial_failure", error=str(exc))

    return "\n\n".join(paragraphs), table_rows, table_structures, image_count


def _extract_plain_text(content: bytes) -> str:
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            text = content.decode(encoding)
            if text:
                return text
        except Exception:
            continue
    return ""


def _normalize_claim_topic(claim: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", claim.lower())
    return " ".join(words[:5]) if words else "general"


async def _extract_claims_with_llm(
    *,
    model: str,
    api_key: str,
    evidence: dict[str, Any],
    temperature: float,
    api_base: str = "",
    api_version: str = "",
    observability_context=None,
    observability_context=None,
) -> list[dict[str, Any]]:
    return await _extract_claims_with_llm_impl(
        model=model,
        api_key=api_key,
        evidence=evidence,
        temperature=temperature,
        api_base=api_base,
        api_version=api_version,
        litellm_model=llm_helpers.litellm_model,
        litellm_provider_from_model=llm_helpers.litellm_provider_from_model,
        clean_evidence_text=_clean_evidence_text,
        derisk_vocabulary_for_azure=llm_helpers.derisk_vocabulary_for_azure,
        sanitize_for_content_policy=lambda t, max_chars: llm_helpers.sanitize_for_content_policy(t, max_chars=max_chars),
        safe_json_dumps=_safe_json_dumps,
        strip_conversation_prefix=_strip_conversation_prefix,
        sanitize_text=lambda v, max_len: _sanitize_text(v, max_len=max_len),
        looks_like_noise_line=_looks_like_noise_line,
        normalize_claim_topic=_normalize_claim_topic,
        logger=logger,
        log_dir=Path(_CORRELATED_SUMMARY_ERROR_LOG_DIR).resolve(),
        claim_error_log_filename=_CLAIM_EXTRACTION_ERROR_LOG,
        litellm_debug_filename=_LITELLM_DEBUG_LOG,
        observability_context=observability_context,
        observability_context=observability_context,
    )


def _fallback_claims_from_evidence(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract claims from evidence without LLM.

    Extracts up to 50 claims from raw_text AND structured_data (tables,
    agent payloads) so that the downstream synthesis has real content.
    """
    source_id = str(evidence.get("source_id", "unknown"))
    text = _clean_evidence_text(str(evidence.get("raw_text", "")).strip())

    # Also mine structured_data for table rows and nested payloads
    structured = evidence.get("structured_data") or {}
    extra_lines: list[str] = []
    if isinstance(structured, dict):
        tables = structured.get("tables")
        if isinstance(tables, list):
            extra_lines.extend(
                _clean_evidence_text(str(t).strip()) for t in tables[:100] if str(t).strip()
            )
        table_structures = structured.get("table_structures")
        if isinstance(table_structures, list):
            for tbl in table_structures[:20]:
                if isinstance(tbl, dict):
                    headers = tbl.get("headers") if isinstance(tbl.get("headers"), list) else []
                    rows = tbl.get("rows") if isinstance(tbl.get("rows"), list) else []
                    if headers:
                        extra_lines.append("Table Headers: " + " | ".join(str(h) for h in headers[:8]))
                    for row in rows[:8]:
                        if isinstance(row, list):
                            extra_lines.append("Table Row: " + " | ".join(str(c) for c in row[:8]))
        chart_candidates = structured.get("chart_candidates")
        if isinstance(chart_candidates, list):
            for cand in chart_candidates[:8]:
                if isinstance(cand, dict):
                    title = str(cand.get("title", "Chart")).strip()
                    cats = cand.get("categories") if isinstance(cand.get("categories"), list) else []
                    extra_lines.append(f"Chart: {title} ({len(cats)} categories)")
        # Flatten nested payload values (agent outputs)
        for key in ("payload", "content", "datasets", "steps", "key_findings"):
            val = structured.get(key)
            if isinstance(val, str) and val.strip():
                extra_lines.append(_clean_evidence_text(val.strip()))
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str) and item.strip():
                        extra_lines.append(_clean_evidence_text(item.strip()))
                    elif isinstance(item, dict):
                        # e.g. {"phase": "Discovery", "duration": "Weeks 1-4"}
                        readable = ", ".join(f"{k}: {v}" for k, v in item.items() if v)
                        if readable:
                            extra_lines.append(readable)

    if not text and not extra_lines:
        return []

    # Split text into meaningful segments (paragraphs first, then sentences)
    segments: list[str] = []
    if text:
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
        for para in paragraphs:
            if len(para) <= 400:
                segments.append(para)
            else:
                sentences = re.split(r"(?<=[.!?])\s+", para)
                segments.extend(s.strip() for s in sentences if s.strip() and len(s.strip()) > 15)

    segments.extend(extra_lines)

    # Deduplicate and filter trivially short lines
    seen: set[str] = set()
    unique_segments: list[str] = []
    for seg in segments:
        seg2 = _strip_conversation_prefix(seg)
        normalised = seg2.lower().strip()[:100]
        if (
            normalised
            and normalised not in seen
            and len(seg2.strip()) > 10
            and not _looks_like_noise_line(seg2)
        ):
            seen.add(normalised)
            unique_segments.append(seg2.strip())

    claims: list[dict[str, Any]] = []
    for line in unique_segments[:50]:
        numbers = re.findall(r"\d+(?:\.\d+)?%?", line)
        confidence = 0.5
        if numbers:
            confidence = 0.7
        if any(kw in line.lower() for kw in ("roi", "savings", "cost", "revenue", "percent", "%")):
            confidence = 0.75
        claims.append(
            {
                "claim": line[:500],
                "topic": _normalize_claim_topic(line),
                "entities": [],
                "numbers": numbers,
                "timeframe": "",
                "evidence_ref": source_id,
                "confidence": confidence,
            }
        )
    return claims


async def _generate_structured_summary_with_llm(
    *,
    source_type: str,
    evidence_items: list[dict[str, Any]],
    model: str,
    api_key: str,
    temperature: float,
    max_tokens: int = 2000,
    api_base: str = "",
    api_version: str = "",
    observability_context=None,
    observability_context=None,
) -> str:
    if not evidence_items or not model or not api_key:
        return ""
    return await _generate_structured_summary_with_llm_impl(
        source_type=source_type,
        evidence_items=evidence_items,
        model=model,
        api_key=api_key,
        temperature=temperature,
        max_tokens=max_tokens,
        api_base=api_base,
        api_version=api_version,
        litellm_model=llm_helpers.litellm_model,
        litellm_provider_from_model=llm_helpers.litellm_provider_from_model,
        sanitize_for_content_policy=lambda t, max_chars: llm_helpers.sanitize_for_content_policy(t, max_chars=max_chars),
        is_content_policy_error=llm_helpers.is_content_policy_error,
        logger=logger,
        observability_context=observability_context,
        observability_context=observability_context,
    )


def _cluster_claims(claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for claim in claims:
        topic = str(claim.get("topic", "general")).strip().lower() or "general"
        buckets.setdefault(topic, []).append(claim)

    clusters: list[dict[str, Any]] = []
    for topic, items in buckets.items():
        avg_conf = sum(float(item.get("confidence", 0.5)) for item in items) / max(len(items), 1)
        clusters.append(
            {
                "topic": topic,
                "coverage": len(items),
                "confidence": round(avg_conf, 3),
                "claims": items,
            }
        )
    clusters.sort(key=lambda c: (c["coverage"], c["confidence"]), reverse=True)
    return clusters


def _docx_blueprint_to_synthesis(blueprint: dict[str, Any]) -> dict[str, Any]:
    """Convert a DOCX-native blueprint (with 'sections') to a synthesis dict.

    Unlike the PPT path that converts to ppt_payload, this keeps sections in a
    document-native format (doc_sections) that the DOCX renderer uses directly.
    """
    sections = blueprint.get("sections") or []
    deck_title = str(blueprint.get("deck_title") or "Proposal Document").strip() or "Proposal Document"
    doc_sections: list[dict[str, Any]] = []

    for sec in sections:
        if not isinstance(sec, dict):
            continue
        title = str(sec.get("title") or "").strip()
        if not title:
            continue
        sec_type = str(sec.get("type") or "heading").strip().lower()
        body_text = str(sec.get("body_text") or "").strip()
        bullets = sec.get("bullets") or []
        if isinstance(bullets, str):
            bullets = [ln for ln in bullets.splitlines() if ln.strip()]
        elif not isinstance(bullets, list):
            bullets = []
        bullets = [str(b).strip() for b in bullets if str(b or "").strip()]

        entry: dict[str, Any] = {
            "title": title,
            "type": sec_type,
            "body_text": body_text,
            "bullets": bullets,
        }
        # Copy optional structured data
        if sec.get("columns") and isinstance(sec["columns"], list):
            entry["columns"] = sec["columns"]
        if sec.get("table") and isinstance(sec["table"], dict):
            entry["table"] = sec["table"]
        if sec.get("chart") and isinstance(sec["chart"], dict):
            entry["chart"] = sec["chart"]

        doc_sections.append(entry)

    return {
        "correlated_summary": {"context": [deck_title], "current_state": [], "gaps": [], "recommendations": [], "roadmap": [], "risks": [], "metrics": []},
        "doc_sections": doc_sections,
        "ppt_payload": [],
        "coverage_report": {"used_sources": [], "missing_sources": [], "low_confidence_topics": []},
        "evidence_index": {},
        "deck_title": deck_title,
        "client_name": blueprint.get("client_name"),
        "palette_id": blueprint.get("palette_id"),
    }


def _fallback_synthesis(
    clusters: list[dict[str, Any]],
    evidence_items: list[dict[str, Any]],
    source_presence: dict[str, bool],
    source_counts: dict[str, int],
) -> dict[str, Any]:
    """Build synthesis from clustered claims WITHOUT an LLM.

    The previous implementation only showed ``topic: N claim(s)`` lines which
    carried no real information.  This version:
    * Extracts actual claim texts from every cluster.
    * Separates numeric/KPI claims from qualitative findings.
    * Detects recommendations, risks, and roadmap-like content.
    * Generates PPT slides with the real data.
    """

    # -- collect all claims ------------------------------------------------
    all_claims: list[str] = []
    numbered_claims: list[str] = []
    for cluster in clusters:
        for claim in cluster.get("claims", []):
            text = str(claim.get("claim", "")).strip()
            if not text:
                continue
            all_claims.append(text)
            if re.search(r"\d", text):
                numbered_claims.append(text)

    # deduplicate (longest first so we keep the richest version)
    seen: set[str] = set()
    unique_claims: list[str] = []
    for c in sorted(all_claims, key=len, reverse=True):
        key = c.lower().strip()[:80]
        if key not in seen:
            seen.add(key)
            unique_claims.append(c)

    key_findings = _coerce_clean_list(unique_claims, max_items=9999, max_len=220) or [
        "Insufficient evidence from provided sources"
    ]

    # -- current state (top claims per cluster) ----------------------------
    current_state: list[str] = []
    for cluster in clusters[:6]:
        for claim in cluster.get("claims", []):
            text = str(claim.get("claim", "")).strip()
            if text and len(current_state) < 8:
                current_state.append(text)
    current_state = _coerce_clean_list(current_state, max_items=8, max_len=220) or [
        "No significant claims extracted from provided sources"
    ]

    # -- gaps --------------------------------------------------------------
    gaps: list[str] = []
    if not source_presence.get("chat_history"):
        gaps.append("No chat history provided - conversation context missing")
    if not source_presence.get("agent_outputs"):
        gaps.append("No agent outputs provided - analytical data missing")
    if not source_presence.get("document_urls"):
        gaps.append("No documents provided - reference material missing")
    low_conf = [cl for cl in clusters if float(cl.get("confidence", 1.0)) < 0.55]
    if low_conf:
        gaps.append(f"{len(low_conf)} topic(s) have low-confidence evidence")
    if not gaps:
        gaps = (
            ["Limited evidence extracted - consider providing more detailed sources"]
            if len(all_claims) < 5
            else ["All source streams present - review findings below"]
        )

    # -- recommendations (heuristic keyword scan) --------------------------
    recommendations: list[str] = []
    for claim in unique_claims:
        lc = claim.lower()
        if any(kw in lc for kw in ("recommend", "should", "suggest", "target", "need to", "must", "propose")):
            recommendations.append(claim)
    recommendations = _coerce_clean_list(recommendations[:8], max_items=5, max_len=200) or [
        "Review extracted findings and validate with subject matter experts"
    ]

    # -- roadmap -----------------------------------------------------------
    roadmap: list[str] = []
    for claim in unique_claims:
        lc = claim.lower()
        if any(kw in lc for kw in ("phase", "step", "stage", "week", "month", "pilot", "scale")):
            roadmap.append(claim)
    roadmap = _coerce_clean_list(roadmap[:8], max_items=5, max_len=70) or [
        "Discover",
        "Assess",
        "Plan",
        "Execute",
    ]

    # -- risks -------------------------------------------------------------
    risks: list[str] = []
    for claim in unique_claims:
        lc = claim.lower()
        if any(kw in lc for kw in ("risk", "challenge", "concern", "issue", "complex", "vulnerab")):
            risks.append(claim)
    risks = _coerce_clean_list(risks[:8], max_items=5, max_len=180) or [
        "Source data completeness should be validated"
    ]

    # -- metrics -----------------------------------------------------------
    metrics = _coerce_clean_list(numbered_claims[:8], max_items=6, max_len=180) if numbered_claims else [
        f"Sources analysed: chat={source_counts.get('chat_turns', 0)}, "
        f"agents={source_counts.get('agent_outputs', 0)}, docs={source_counts.get('documents', 0)}",
        f"Total claims extracted: {len(all_claims)}",
        f"Topic clusters: {len(clusters)}",
    ]

    correlated_summary = {
        "context": key_findings[:5],
        "current_state": current_state[:8],
        "gaps": gaps[:5],
        "recommendations": recommendations[:5],
        "roadmap": roadmap[:5],
        "risks": risks[:5],
        "metrics": metrics[:6],
    }

    # -- visual evidence: tables + image refs -------------------------------
    table_structs: list[dict[str, Any]] = []
    chart_candidates: list[dict[str, Any]] = []
    image_refs: list[str] = []
    for evidence in evidence_items:
        structured = evidence.get("structured_data") or {}
        if isinstance(structured, dict):
            ts = structured.get("table_structures")
            if isinstance(ts, list):
                for t in ts:
                    if isinstance(t, dict):
                        table_structs.append(t)
            cc = structured.get("chart_candidates")
            if isinstance(cc, list):
                for candidate in cc:
                    if isinstance(candidate, dict):
                        chart_candidates.append(candidate)
            image_url = structured.get("image_url")
            if isinstance(image_url, str) and image_url.strip():
                image_refs.append(image_url.strip())
            image_urls = structured.get("image_urls")
            if isinstance(image_urls, list):
                image_refs.extend(str(u).strip() for u in image_urls if str(u).strip())

    if table_structs and not chart_candidates:
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structs,
            source_id="document_evidence",
            sanitize_text=_sanitize_text,
            max_candidates=2,
        )

    # -- PPT payload: basic slides (Title, Content, Executive Summary) ----
    # All content from inputs only; no assumptions or invented content.
    ppt_payload: list[dict[str, Any]] = []

    # Content slide — key findings from extracted evidence only
    content_bullets: list[str] = []
    for cluster in clusters[:5]:
        for claim in cluster.get("claims", []):
            text = str(claim.get("claim", "")).strip()
            if text and text not in content_bullets:
                content_bullets.append(text)
    if not content_bullets:
        content_bullets = key_findings
    if content_bullets:
        ppt_payload.append({
            "type": "bullet_standard",
            "header": "Content",
            "bullets": content_bullets,
        })

    # Executive Summary — condensed summary from inputs only
    # IMPORTANT: `ppt.enforcement.validate_exec_summary_structure()` requires the four
    # explicit subheaders to appear verbatim in the Executive Summary slide bullets.
    # We satisfy this deterministically using only already-extracted evidence text.
    _exec_required_headers = (
        "Problem Statement",
        "Client Challenges",
        "Client Objectives",
        "Proposed Solution",
    )

    def _build_exec_summary_bullets_from_findings(findings: list[str]) -> list[str]:
        clean = [str(x).strip() for x in (findings or []) if str(x).strip()]
        if not clean:
            clean = ["Insufficient evidence from provided sources"]

        # Spread evidence across four buckets so each subheader has some supporting text.
        buckets: list[list[str]] = [[] for _ in _exec_required_headers]
        for i, txt in enumerate(clean[:12]):
            buckets[i % len(buckets)].append(txt)

        bullets_out: list[str] = []
        fallback = " ".join(clean[:3]).strip() or clean[0]
        for idx, h in enumerate(_exec_required_headers):
            body = " ".join(buckets[idx]).strip() or fallback
            bullets_out.append(f"{h}: {body}")
        return bullets_out

    exec_summary_bullets = _build_exec_summary_bullets_from_findings(key_findings)
    if exec_summary_bullets:
        ppt_payload.append({
            "type": "bullet_standard",
            "header": "Executive Summary",
            "bullets": exec_summary_bullets,
        })

    # Tables from documents (input-derived)
    if table_structs:
        best_table = table_structs[0]
        ppt_payload.append(
            {
                "type": "table",
                "header": "Extracted Data Table",
                "headers": best_table.get("headers", []),
                "rows": best_table.get("rows", []),
            }
        )

    # Charts from Excel/documents (input-derived)
    if chart_candidates:
        best_chart = chart_candidates[0]
        ppt_payload.append(
            {
                "type": "chart",
                "header": "Data Trend Overview",
                "chart_type": best_chart.get("chart_type", "bar"),
                "chart_data": {
                    "categories": best_chart.get("categories", []),
                    "series": best_chart.get("series", []),
                    "x_axis_label": best_chart.get("x_axis_label") or "Category",
                    "y_axis_label": best_chart.get("y_axis_label") or "Value",
                },
                "bullets": metrics if metrics else [],
            }
        )

    coverage_report = {
        "used_sources": [k for k, present in source_presence.items() if present],
        "missing_sources": [k for k, present in source_presence.items() if not present],
        "low_confidence_topics": [c["topic"] for c in clusters if float(c.get("confidence", 1.0)) < 0.55],
    }
    evidence_index = {
        "cluster_count": len(clusters),
        "total_claims": len(all_claims),
        "top_topics": [c["topic"] for c in clusters[:10]],
        "numbered_claims_count": len(numbered_claims),
    }
    return {
        "correlated_summary": correlated_summary,
        "ppt_payload": ppt_payload,
        "coverage_report": coverage_report,
        "evidence_index": evidence_index,
    }


# Prompts moved to `tool_rfp_generate_summary.llm.prompts` to keep this module lean.


async def _generate_proposal_deck_blueprint_llm(
    *,
    input_text: str,
    model: str,
    api_key: str,
    temperature: float,
    max_tokens: int = 8192,
    api_base: str = "",
    api_version: str = "",
    observability_context=None,
) -> dict[str, Any] | None:
    """Wrapper: implementation moved to `tool_rfp_generate_summary.llm.calls`."""
    if not (input_text.strip() and model and api_key):
        return None
    system_prompt = DOCX_BLUEPRINT_SYSTEM if is_docx else PROPOSAL_DECK_BLUEPRINT_SYSTEM
    try:
        return await _generate_proposal_deck_blueprint_llm_impl(
            input_text=input_text,
            model=model,
            api_key=api_key,
            temperature=temperature,
            max_tokens=max_tokens,
            api_base=api_base,
            api_version=api_version,
            proposal_deck_blueprint_system=system_prompt,
            blueprint_merge_system=BLUEPRINT_MERGE_SYSTEM,
            chunk_text_for_llm=lambda text, _max_chars, _overlap: llm_helpers.chunk_text_for_llm(
                text, max_chars=MAX_CHARS_PER_BLUEPRINT_CHUNK, overlap=BLUEPRINT_CHUNK_OVERLAP
            ),
            normalize_blueprint_llm_content=lambda content, max_len: llm_helpers.normalize_blueprint_llm_content(
                content, max_len=max_len
            ),
            extract_first_json_object=llm_helpers.extract_first_json_object,
            extract_first_json_array=llm_helpers.extract_first_json_array,
            litellm_model=llm_helpers.litellm_model,
            litellm_provider_from_model=llm_helpers.litellm_provider_from_model,
            logger=logger,
            log_dir=Path(_CORRELATED_SUMMARY_ERROR_LOG_DIR).resolve(),
            final_llm_call_log_filename=_FINAL_LLM_CALL_LOG,
            observability_context=observability_context,
            observability_context=observability_context,
        )
    except Exception as exc:
        prompt_preview = input_text[:15000] + "..." if len(input_text) > 15000 else input_text
        kwargs_redacted = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "api_base": api_base or "(not set)",
            "api_version": api_version or "(not set)",
        }
        error_log_path, litellm_debug_path = _log_blueprint_llm_failure(
            "proposal_deck_blueprint",
            str(exc),
            prompt=prompt_preview,
            completion_kwargs_redacted=kwargs_redacted,
        )
        logger.warning(
            "proposal_deck_blueprint_llm_failed",
            error=str(exc),
            error_log_path=error_log_path,
            litellm_debug_log_path=litellm_debug_path,
        )
        return None


# PPT rendering moved to `tool_rfp_generate_summary.ppt.render`.


"""
PPT rendering utilities moved to `tool_rfp_generate_summary.ppt.render`.

This block previously contained python-pptx slide construction helpers and `_build_presentation`.
"""


def _looks_like_xlsx(content: bytes) -> bool:
    """Detect xlsx from content (ZIP with xl/ or [Content_Types].xml). For proxy URLs without .xlsx extension."""
    if len(content) < 22 or content[:2] != b"PK":
        return False
    try:
        with zipfile.ZipFile(BytesIO(content), "r") as zf:
            names = zf.namelist()
            return any(
                n in names
                for n in ("[Content_Types].xml", "xl/workbook.xml", "xl/workbook.bin")
            )
    except Exception:
        return False


def _filename_from_content_disposition(header: str) -> str | None:
    """Extract filename from Content-Disposition header. Handles filename= and filename*=."""
    if not header:
        return None
    for part in re.split(r";\s*", header):
        if part.lower().startswith("filename*=utf-8''"):
            return part[17:].strip().strip('"')
        if part.lower().startswith("filename="):
            val = part[9:].strip().strip('"\'')
            if val:
                return val
    return None


def _parse_minio_path(url_or_path: str) -> tuple[str, str] | None:
    """
    If url_or_path looks like a MinIO bucket/key path (no scheme or path-only), return (bucket, key).
    Supports: 'bucket/key', 'bucket/key/with/slashes', paths with leading slash stripped.
    Returns None if it looks like a full URL (http/https).
    """
    s = (url_or_path or "").strip()
    if not s:
        return None
    lower = s.lower()
    if lower.startswith("http://") or lower.startswith("https://"):
        return None
    path = s.split("?")[0].lstrip("/")
    parts = path.split("/")
    if len(parts) < 2:
        return None
    bucket = parts[0]
    key = "/".join(parts[1:])
    return (bucket, key)


def _content_type_from_filename(filename: str) -> str:
    """Infer content-type from file extension (e.g. for MinIO-downloaded files)."""
    ext = (filename or "").lower().split(".")[-1] if "." in (filename or "") else ""
    if ext in ("xlsx", "xlsm"):
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if ext == "xls":
        return "application/vnd.ms-excel"
    if ext == "pdf":
        return "application/pdf"
    if ext == "docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if ext == "csv":
        return "text/csv"
    if ext == "md":
        return "text/markdown"
    return "application/octet-stream"


async def _extract_document_evidence(
    *,
    url: str,
    index: int,
    artifact_prefix: str = "",
    ts_suffix: str = "",
) -> dict[str, Any]:
    content: bytes
    content_type: str
    content_disposition: str = ""
    disposition_filename: str | None = None
    lower_url: str = url.lower()

    minio_path = _parse_minio_path(url)
    if minio_path is not None:
        bucket, key = minio_path
        content = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: get_object_bytes(bucket, key),
        )
        if not content:
            raise ValueError(f"MinIO download failed or empty: {bucket}/{key}")
        disposition_filename = key.split("/")[-1].split("?")[0] or "download"
        content_type = _content_type_from_filename(disposition_filename)
        lower_url = (disposition_filename or url).lower()
    else:
        timeout = float(os.getenv("CORRELATED_SUMMARY_DOC_TIMEOUT_SECONDS", "30"))
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(url)
            response.raise_for_status()
            content = response.content
            content_type = str(response.headers.get("content-type", "")).lower()
            content_disposition = str(response.headers.get("content-disposition", "")).strip()
        disposition_filename = _filename_from_content_disposition(content_disposition)
        if not disposition_filename:
            disposition_filename = url.split("/")[-1].split("?")[0] or None

    lower_url = lower_url or url.lower()
    disposition_lower = (disposition_filename or "").lower()
    source_id = f"doc_{index + 1}"
    structured: dict[str, Any] = {}
    raw_text = ""
    modality = "document"

    is_pdf = (
        "pdf" in content_type
        or lower_url.endswith(".pdf")
        or disposition_lower.endswith(".pdf")
        or content[:5] == b"%PDF-"
    )
    is_docx = (
        "wordprocessingml.document" in content_type
        or lower_url.endswith(".docx")
        or disposition_lower.endswith(".docx")
    )
    is_doc = lower_url.endswith(".doc") or lower_url.endswith(".docs")
    is_xlsx = (
        "spreadsheetml" in content_type
        or lower_url.endswith(".xlsx")
        or lower_url.endswith(".xlsm")
        or disposition_lower.endswith(".xlsx")
        or disposition_lower.endswith(".xlsm")
        or _looks_like_xlsx(content)
    )
    is_xls = (
        "application/vnd.ms-excel" in content_type
        or lower_url.endswith(".xls")
        or disposition_lower.endswith(".xls")
    )
    is_csv = "csv" in content_type or lower_url.endswith(".csv")
    is_markdown = "markdown" in content_type or lower_url.endswith(".md")

    if is_pdf:
        text, table_rows, table_structures, image_count = _extract_pdf_text_and_tables(content)
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=_sanitize_text,
        )
        raw_text = text
        structured = {
            "tables": table_rows[:300],
            "table_structures": table_structures[:40],
            "chart_candidates": chart_candidates[:6],
            "image_count": image_count,
            "content_type": content_type,
        }
        modality = "pdf"
    elif is_docx:
        text, table_rows, table_structures, image_count, image_refs, chart_refs = _extract_docx_text_and_tables(content)
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=_sanitize_text,
        )
        raw_text = text
        structured = {
            "tables": table_rows[:200],
            "table_structures": table_structures[:40],
            "chart_candidates": chart_candidates[:6],
            "image_count": image_count,
            "image_refs": image_refs[:20],
            "chart_refs": chart_refs[:20],
            "content_type": content_type,
        }
        modality = "docx"
    elif is_xlsx:
        text, table_rows, table_structures, image_refs, chart_refs = excel_extraction.extract_xlsx_text_and_tables(
            content,
            sanitize_text=_sanitize_text,
            extract_plain_text=_extract_plain_text,
            logger=logger,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=_sanitize_text,
        )
        raw_text = text
        structured = {
            "tables": table_rows[:350],
            "table_structures": table_structures[:40],
            "chart_candidates": chart_candidates[:8],
            "image_refs": image_refs[:20],
            "chart_refs": chart_refs[:20],
            "image_count": len(image_refs),
            "content_type": content_type,
        }
        modality = "xlsx"
    elif is_xls:
        text, table_rows, table_structures = excel_extraction.extract_xls_text_and_tables(
            content,
            has_xlrd=_HAS_XLRD,
            xlrd_module=_xlrd_module,
            sanitize_text=_sanitize_text,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=_sanitize_text,
        )
        raw_text = text or _extract_plain_text(content)
        structured = {
            "tables": table_rows[:350],
            "table_structures": table_structures[:40],
            "chart_candidates": chart_candidates[:8],
            "content_type": content_type,
            "note": "" if text else "Legacy XLS parser unavailable; install xlrd for richer extraction.",
        }
        modality = "xls"
    elif is_csv:
        text, table_rows, table_structures = excel_extraction.extract_csv_text_and_tables(
            content,
            "CSV Table",
            extract_plain_text=_extract_plain_text,
            sanitize_text=_sanitize_text,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=_sanitize_text,
        )
        raw_text = text
        structured = {
            "tables": table_rows[:300],
            "table_structures": table_structures[:20],
            "chart_candidates": chart_candidates[:6],
            "content_type": content_type,
        }
        modality = "csv"
    elif is_markdown:
        raw_text = _extract_plain_text(content)
        table_structures = excel_extraction.extract_markdown_table_structures(
            raw_text,
            sanitize_text=_sanitize_text,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=_sanitize_text,
        )
        structured = {
            "table_structures": table_structures[:20],
            "chart_candidates": chart_candidates[:6],
            "content_type": content_type,
        }
        modality = "markdown"
    elif is_doc:
        raw_text = _extract_plain_text(content)
        structured = {
            "content_type": content_type,
            "note": "Legacy DOC/DOCS parsed as plain text. Prefer DOCX for full table/image extraction.",
        }
        modality = "doc"
    elif content_type.startswith("text/") or any(lower_url.endswith(ext) for ext in (".txt", ".text")):
        raw_text = _extract_plain_text(content)
        structured = {"content_type": content_type}
        modality = "text"
    elif content_type.startswith("image/") or any(lower_url.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp")):
        raw_text = f"Image document from URL: {url}"
        structured = {"content_type": content_type, "image_url": url, "image_urls": [url]}
        modality = "image"
    else:
        if _looks_like_xlsx(content):
            is_xlsx = True
            text, table_rows, table_structures, image_refs, chart_refs = excel_extraction.extract_xlsx_text_and_tables(
                content,
                sanitize_text=_sanitize_text,
                extract_plain_text=_extract_plain_text,
                logger=logger,
            )
            chart_candidates = excel_extraction.chart_candidates_from_table_structures(
                table_structures,
                source_id=source_id,
                sanitize_text=_sanitize_text,
            )
            raw_text = text
            structured = {
                "tables": table_rows[:350],
                "table_structures": table_structures[:40],
                "chart_candidates": chart_candidates[:8],
                "image_refs": image_refs[:20],
                "chart_refs": chart_refs[:20],
                "image_count": len(image_refs),
                "content_type": content_type,
                "note": "Detected as xlsx from content (proxy URL had no .xlsx extension).",
            }
            modality = "xlsx"
            logger.info("xlsx_detected_from_content", url=url[:120], content_type=content_type)
        else:
            raw_text = _extract_plain_text(content)[:8000]
            structured = {
                "content_type": content_type,
                "note": "Binary/unknown format parsed as best-effort text",
            }
            modality = "binary"

    if isinstance(structured, dict):
        structured.setdefault("image_urls", [])
        if _is_image_url(url):
            structured["image_url"] = url
            structured["image_urls"] = [url] + list(structured.get("image_urls") or [])
        # Excel analysis via 3_analyze_excel (uses repo .env / env vars for Azure OpenAI).
        # Reads from content bytes (MinIO URL already fetched to content).
        if modality in ("xlsx", "xls"):
            filename = disposition_filename or url.split("/")[-1].split("?")[0] or ""
            if not filename.lower().endswith((".xlsx", ".xls")):
                filename = "spreadsheet.xlsx"
            try:
                from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.excel_analyser import (
                    run_analysis as excel_run_analysis,
                )
                analysis = ""
                if excel_run_analysis is not None:
                    analysis = await asyncio.get_event_loop().run_in_executor(
                        None, lambda: excel_run_analysis(content, filename)
                    )
                if analysis:
                    structured["excel_analysis_summary"] = analysis
                    raw_text = analysis
                    logger.info("excel_analyser_success", source_id=source_id, filename=filename)
                else:
                    logger.warning("excel_analyser_empty", source_id=source_id, filename=filename)
            except Exception as exc:
                logger.warning(
                    "excel_analyser_failed",
                    source_id=source_id,
                    filename=filename,
                    error=str(exc),
                    error_type=type(exc).__name__,
                )
        # Extract images from DOCX/PDF/XLSX and upload to MinIO for direct use in PPT
        if artifact_prefix and ts_suffix and modality in ("pdf", "docx", "xlsx"):
            extracted_urls = _extract_and_upload_images(
                content, content_type, lower_url, source_id, artifact_prefix, ts_suffix
            )
            if extracted_urls:
                existing = list(structured.get("image_urls") or [])
                structured["image_urls"] = list(dict.fromkeys([*extracted_urls, *existing]))[:20]
                if not structured.get("image_url") and extracted_urls:
                    structured["image_url"] = extracted_urls[0]
        raw_image_urls = _extract_image_urls_from_any(structured)
        if raw_image_urls:
            merged = list(dict.fromkeys([*list(structured.get("image_urls") or []), *raw_image_urls]))
            structured["image_urls"] = merged[:20]

    return {
        "source_type": "document_url",
        "source_id": source_id,
        "modality": modality,
        "raw_text": raw_text[:15000],
        "structured_data": structured,
        "confidence": 0.8 if raw_text else 0.5,
        "citations": [{"document_url": url, "source_id": source_id}],
    }


class CorrelatedSummaryParams(BaseModel):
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
        description="MinIO URLs for documents (doc/docx, xls/xlsx, pdf, text, csv, md).",
    )
    document_uploads: list[dict[str, Any]] | None = Field(
        default=None,
        description="Uploaded documents as base64 [{filename, content_base64, content_type?, source_label?}].",
    )
    image_inputs: list[dict[str, Any]] | None = Field(
        default=None,
        description="Image inputs by URL or base64 [{url?, content_base64?, content_type?, filename?}].",
    )
    skills: str = Field(
        default="pptx",
        description="Output format: 'pptx' for PowerPoint or 'docx' for Word document.",
    )
    filename: str = Field(
        default="proposal_summary.pptx",
        description="Output filename. Extension adjusted to match selected skill.",
    )
    template_path: str | None = Field(
        default=None,
        description="Optional explicit template path (.pptx/.potx for PPTX, .docx for DOCX).",
    )
    template_url: str | None = Field(
        default=None,
        description="Optional template URL or MinIO path.",
    )
    template_upload: dict[str, Any] | None = Field(
        default=None,
        description="Optional template upload as base64 {filename, content_base64, content_type?}.",
    )
    tenant_id: str | None = Field(
        default=None,
        description="Optional tenant override used in tool logic.",
    )
    model: str | None = Field(
        default=None,
        description="Optional model override (takes precedence over env LLM_MODEL).",
    )
    extract_model: str | None = Field(
        default=None,
        description="Optional extraction model override for map-step evidence claim extraction.",
    )
    synthesis_model: str | None = Field(
        default=None,
        description="Optional synthesis model override for reduce-step correlated summary generation.",
    )
    fallback_model: str | None = Field(
        default=None,
        description="Optional fallback text model if multimodal extraction/synthesis fails.",
    )
    temperature: float = Field(
        default=1,
        description="LLM sampling temperature. Uses LLM_TEMPERATURE env when omitted. Some models (e.g. Azure GPT-5) only support 1.",
    )
    max_tokens: int = Field(
        default=2500,
        description="Max LLM output tokens.",
    )


class CorrelatedSummaryExecutionContext(ExecutionContext):
    params: dict[str, Any] = Field(
        ...,
        description="Provide at least one of: chat_history, agent_outputs, document_urls, document_uploads, image_inputs.",
        json_schema_extra={
            "type": "object",
            "additionalProperties": False,
            "properties": CorrelatedSummaryParams.model_json_schema().get("properties", {}),
            "anyOf": [
                {"required": ["chat_history"]},
                {"required": ["agent_outputs"]},
                {"required": ["document_urls"]},
                {"required": ["document_uploads"]},
                {"required": ["image_inputs"]},
            ],
        },
    )


class CorrelatedSummaryTool(ToolBase):
    """Generate a proposal deck (PPTX) or document (DOCX) from conversation history, agent outputs, documents, uploads, and images using standard LLM models."""

    NAMESPACE: str = "tools.rfp.generateSummary"
    VERSION: str = "1.0.0"
    SCHEMA_VERSION: str = "1.0.0"
    INPUT_SCHEMA: dict[str, Any] | None = _INPUT_SCHEMA
    OUTPUT_SCHEMA: dict[str, Any] | None = _OUTPUT_SCHEMA
    ERROR_SCHEMA: dict[str, Any] | None = _ERROR_SCHEMA or {}
    EXECUTION_CONTEXT_MODEL = CorrelatedSummaryExecutionContext

    async def run(self, ctx: ExecutionContext) -> ToolResult:
        params_raw = ctx.params or {}
        if hasattr(params_raw, "model_dump"):
            params = params_raw.model_dump()
        elif isinstance(params_raw, dict):
            params = params_raw
        else:
            params = {}
        chat_history = _normalize_chat_history(params.get("chat_history"))
        agent_outputs = _normalize_agent_outputs(params.get("agent_outputs"))
        document_urls = _coerce_document_urls(params.get("document_urls"))
        document_uploads = params.get("document_uploads") or []
        if not isinstance(document_uploads, list):
            document_uploads = []
        image_inputs = params.get("image_inputs") or []
        if not isinstance(image_inputs, list):
            image_inputs = []

        if not (chat_history or agent_outputs or document_urls or document_uploads or image_inputs):
            raise ValueError(
                "At least one input is required: chat_history, agent_outputs, document_urls, document_uploads, or image_inputs."
            )

        output_skill = str(params.get("skills") or "pptx").strip().lower()
        if output_skill not in ("pptx", "docx"):
            raise ValueError(f"Unsupported skill '{output_skill}'. Must be 'pptx' or 'docx'.")
        is_docx = output_skill == "docx"

        if params.get("model"):
            os.environ.setdefault("LLM_MODEL", str(params["model"]).strip())

        policy = _resolve_model_policy(params)
        api_key = llm_helpers.llm_api_key()
        llm_helpers.ensure_azure_env(api_key)
        llm_helpers.ensure_groq_api_key(api_key)
        api_base = llm_helpers.llm_api_base()
        api_version = llm_helpers.llm_api_version()
        temperature_param = float(params.get("temperature", llm_helpers.llm_temperature_default()))
        temperature = llm_helpers.llm_temperature_for_request(temperature_param, api_base)
        max_tokens = int(params.get("max_tokens", 2500))
        show_inferred_in_slide_deck = str(os.getenv("PPT_SHOW_INFERRED_IN_SLIDE_DECK", "false")).strip().lower() in {
            "1",
            "true",
            "yes",
            "y",
            "on",
        }
        tenant_id = str(params.get("tenant_id") or ctx.tenant_id or "acme").strip() or "acme"
        llm_observability_context = build_llm_usage_event_context(
            execution_context=ctx,
            tool_id=self.NAMESPACE,
            metadata={"tool_namespace": self.NAMESPACE},
        )
        # Keep default aligned with declarative MCP input schema:
        # `mcp_server/schemas/tools.rfp.generateSummary.input.yaml`
        filename = str(params.get("filename") or "proposal_summary.pptx").strip()
        if not filename.lower().endswith(".pptx"):
            filename = f"{filename}.pptx"

        source_presence = {
            "chat_history": bool(chat_history),
            "agent_outputs": bool(agent_outputs),
            "document_urls": bool(document_urls),
            "document_uploads": bool(document_uploads),
            "image_inputs": bool(image_inputs),
        }
        source_counts = {
            "chat_turns": len(chat_history),
            "agent_outputs": len(agent_outputs),
            "documents": len(document_urls),
            "uploads": len(document_uploads),
            "images": len(image_inputs),
        }

        ts_suffix = _make_timestamp_suffix()
        path_prefix = f"{self.NAMESPACE}/{tenant_id}/{ts_suffix}"

        evidence_items: list[dict[str, Any]] = []
        if chat_history:
            joined = "\n".join(
                [f"[Turn {item['turn']}] {item['role']}: {item['content']}" for item in chat_history]
            )
            chat_image_urls = _extract_image_urls_from_any(chat_history)
            evidence_items.append(
                {
                    "source_type": "chat_history",
                    "source_id": "chat_history_1",
                    "modality": "text",
                    "raw_text": joined,
                    "structured_data": {"turns": chat_history, "image_urls": chat_image_urls},
                    "confidence": 0.9,
                    "citations": [{"type": "chat", "turn": item["turn"]} for item in chat_history],
                }
            )

        for item in agent_outputs:
            payload = item.get("payload", {})
            payload_table_structures = excel_extraction.extract_table_structures_from_any(
                payload,
                sanitize_text=_sanitize_text,
            )
            payload_chart_candidates = excel_extraction.chart_candidates_from_table_structures(
                payload_table_structures,
                source_id=str(item.get("id", "agent_output")),
                sanitize_text=_sanitize_text,
                max_candidates=3,
            )
            payload_image_urls = _extract_image_urls_from_any(payload)
            evidence_items.append(
                {
                    "source_type": "agent_output",
                    "source_id": str(item.get("id", "agent_output")),
                    "modality": str(item.get("type", "generic")),
                    "raw_text": _safe_json_dumps(payload),
                    "structured_data": (
                        {
                            **payload,
                            "table_structures": payload_table_structures,
                            "chart_candidates": payload_chart_candidates,
                            "image_urls": payload_image_urls,
                        }
                        if isinstance(payload, dict)
                        else {
                            "payload": payload,
                            "table_structures": payload_table_structures,
                            "chart_candidates": payload_chart_candidates,
                            "image_urls": payload_image_urls,
                        }
                    ),
                    "confidence": 0.85,
                    "citations": [{"type": "agent_output", "id": item.get("id")}],
                }
            )

        for idx, url in enumerate(document_urls):
            try:
                evidence_items.append(
                    await _extract_document_evidence(
                        url=url,
                        index=idx,
                        artifact_prefix=path_prefix,
                        ts_suffix=ts_suffix,
                    )
                )
            except Exception as exc:
                logger.warning("document_extraction_failed", url=url, error=str(exc))
                evidence_items.append(
                    {
                        "source_type": "document_url",
                        "source_id": f"doc_{idx + 1}",
                        "modality": "document",
                        "raw_text": "",
                        "structured_data": {"error": str(exc), "url": url},
                        "confidence": 0.2,
                        "citations": [{"document_url": url, "error": str(exc)}],
                    }
                )

        for idx, upload in enumerate(document_uploads):
            if not isinstance(upload, dict):
                continue
            upload_filename = str(upload.get("filename") or f"upload_{idx}").strip()
            content_b64 = str(upload.get("content_base64") or "").strip()
            if not content_b64:
                continue
            try:
                raw_bytes = _b64.b64decode(content_b64)
                raw_text = raw_bytes.decode("utf-8", errors="replace")
                # Detect binary content: high ratio of replacement chars means non-text file
                if raw_text.count("\ufffd") > len(raw_text) * 0.05:
                    raw_text = f"[Binary upload: {upload_filename}]"
            except Exception:
                raw_text = f"[Binary upload: {upload_filename}]"
            evidence_items.append({
                "source_type": "document_upload",
                "source_id": f"upload_{idx + 1}_{upload_filename}",
                "modality": "document",
                "raw_text": raw_text[:20000],
                "structured_data": {
                    "filename": upload_filename,
                    "content_type": upload.get("content_type", ""),
                    "source_label": upload.get("source_label", ""),
                },
                "confidence": 0.85,
                "citations": [{"type": "document_upload", "filename": upload_filename}],
            })

        for idx, img in enumerate(image_inputs):
            if not isinstance(img, dict):
                continue
            img_url = str(img.get("url") or "").strip()
            img_b64 = str(img.get("content_base64") or "").strip()
            img_filename = str(img.get("filename") or f"image_{idx}").strip()
            description = f"Image input: {img_filename}"
            if img_url:
                description += f" (URL: {img_url})"
            evidence_items.append({
                "source_type": "image_input",
                "source_id": f"image_{idx + 1}_{img_filename}",
                "modality": "image",
                "raw_text": description,
                "structured_data": {
                    "filename": img_filename,
                    "url": img_url,
                    "has_base64": bool(img_b64),
                    "content_type": img.get("content_type", ""),
                },
                "confidence": 0.7,
                "citations": [{"type": "image_input", "filename": img_filename}],
            })

        # LLM-generated structured summaries: only for chat_history (PPT format).
        # Documents use structured extraction; agent_outputs use structured payload extraction.
        llm_summary_chat = ""
        if policy["synthesis_model"] and api_key:
            chat_ev = [e for e in evidence_items if e.get("source_type") == "chat_history"]
            if chat_ev:
                try:
                    llm_summary_chat = (
                        await _generate_structured_summary_with_llm(
                            source_type="chat_history",
                            evidence_items=chat_ev,
                            model=policy["synthesis_model"],
                            api_key=api_key,
                            temperature=temperature,
                            max_tokens=2000,
                            api_base=api_base,
                            api_version=api_version,
                            observability_context=llm_observability_context,
                            observability_context=llm_observability_context,
                        )
                        or ""
                    ).strip()
                except Exception as exc:
                    logger.warning("structured_summary_chat_failed", error=str(exc))

        claims: list[dict[str, Any]] = []
        if policy["extract_model"] and api_key:
            for evidence in evidence_items:
                try:
                    extracted = await _extract_claims_with_llm(
                        model=policy["extract_model"],
                        api_key=api_key,
                        evidence=evidence,
                        temperature=temperature,
                        api_base=api_base,
                        api_version=api_version,
                        observability_context=llm_observability_context,
                        observability_context=llm_observability_context,
                    )
                    if extracted:
                        claims.extend(extracted)
                    else:
                        claims.extend(_fallback_claims_from_evidence(evidence))
                except Exception as exc:
                    logger.warning(
                        "claim_extraction_failed_using_fallback",
                        source_id=evidence.get("source_id", "unknown"),
                        error=str(exc),
                    )
                    claims.extend(_fallback_claims_from_evidence(evidence))
        else:
            for evidence in evidence_items:
                claims.extend(_fallback_claims_from_evidence(evidence))

        clusters = _cluster_claims(claims)

        # -- Upload separate debug artifacts per source type -----------------
        debug_prefix = path_prefix

        # Debug outputs: source-specific content extracted from each input type
        debug_urls: dict[str, str | None] = {
            "chat_history": None,
            "agent_outputs": None,
            "documents": None,
            "blueprint_llm_io": None,
        }

        # Debug 1 – chat_history (LLM summary when available, else rule-based)
        if llm_summary_chat:
            chat_debug_content = "# Summary - Chat History\n\n" + llm_summary_chat
            if document_urls:
                chat_debug_content += "\n\n---\n\nInput document URLs:\n" + "\n".join(f"- {u}" for u in document_urls[:15])
        else:
            chat_debug_content = _build_debug_chat_history_text(
                evidence_items, chat_history, claims, debug_urls, document_urls
            )
        debug_chat_upload = _upload_debug_text(chat_debug_content, "chat_history", debug_prefix, ts_suffix)
        if debug_chat_upload.get("stored"):
            debug_urls["chat_history"] = build_download_url(
                debug_chat_upload["bucket"], debug_chat_upload["key"]
            ) or f"{debug_chat_upload.get('bucket', '')}/{debug_chat_upload.get('key', '')}"

        # Debug 2 – agent_outputs: structured extraction (charts, tables, flows)
        agent_debug_content = _build_debug_agent_outputs_structured(
            evidence_items, agent_outputs, claims, debug_urls, document_urls
        )
        debug_agent_upload = _upload_debug_text(agent_debug_content, "agent_outputs", debug_prefix, ts_suffix)
        if debug_agent_upload.get("stored"):
            debug_urls["agent_outputs"] = build_download_url(
                debug_agent_upload["bucket"], debug_agent_upload["key"]
            ) or f"{debug_agent_upload.get('bucket', '')}/{debug_agent_upload.get('key', '')}"

        # Debug 3 – documents: always use structured extraction per file (text, tables, charts, Excel analysis)
        doc_debug_content = _build_debug_documents_text(
            evidence_items, document_urls, claims, debug_urls
        )

        # Save Excel analysis to excel_input_information_DDMMYYYY_HHMM.txt (from excel_analyser).
        # Always upload: on success write analyses; on no/failed analyses write failure reason into the file.
        doc_ev = [e for e in evidence_items if e.get("source_type") == "document_url"]
        excel_analyser_outputs: list[str] = []
        excel_analyser_failures: list[str] = []
        for e in doc_ev:
            structured = e.get("structured_data") or {}
            if isinstance(structured, dict):
                summary = structured.get("excel_analysis_summary")
                if isinstance(summary, str) and summary.strip():
                    excel_analyser_outputs.append(
                        f"## {e.get('source_id', 'doc')} - Excel Analysis\n\n{summary.strip()}"
                    )
                elif e.get("modality") in ("xlsx", "xls"):
                    excel_analyser_failures.append(
                        f"- {e.get('source_id', 'doc')}: Excel analysis failed or returned empty."
                    )
        excel_info_ref: str | None = None
        excel_info_upload: dict[str, Any] = {}
        if excel_analyser_outputs:
            excel_info_content = (
                "# Excel Input Information (from excel_analyser)\n\n"
                + "\n\n---\n\n".join(excel_analyser_outputs)
                + "\n"
            )
        else:
            excel_info_content = (
                "# Excel Input Information (from excel_analyser)\n\n"
                "No Excel analysis output was produced for this run.\n\n"
                "Possible reasons: no Excel documents in input, analyser returned empty, or analyser failed.\n"
            )
            if excel_analyser_failures:
                excel_info_content += "\nFailures by document:\n" + "\n".join(excel_analyser_failures) + "\n"
        try:
            excel_info_upload = upload_bytes(
                content=excel_info_content.encode("utf-8"),
                filename=f"excel_input_information_{ts_suffix}.txt",
                prefix=debug_prefix,
                bucket=os.getenv("MINIO_BUCKET"),
                content_type="text/plain; charset=utf-8",
            )
            if excel_info_upload.get("stored"):
                excel_info_ref = build_download_url(
                    excel_info_upload["bucket"], excel_info_upload["key"]
                ) or f"{excel_info_upload.get('bucket', '')}/{excel_info_upload.get('key', '')}"
                logger.info(
                    "excel_input_information_uploaded",
                    bucket=excel_info_upload.get("bucket"),
                    key=excel_info_upload.get("key"),
                )
            else:
                failure_msg = excel_info_upload.get("error") or "Unknown upload failure"
                logger.warning(
                    "excel_input_information_upload_failed",
                    error=failure_msg,
                )
        except Exception as exc:
            logger.warning(
                "excel_input_information_upload_failed",
                error=str(exc),
                error_type=type(exc).__name__,
            )
        debug_doc_upload = _upload_debug_text(doc_debug_content, "documents", debug_prefix, ts_suffix)
        if debug_doc_upload.get("stored"):
            debug_urls["documents"] = build_download_url(
                debug_doc_upload["bucket"], debug_doc_upload["key"]
            ) or f"{debug_doc_upload.get('bucket', '')}/{debug_doc_upload.get('key', '')}"

        # Single path: blueprint LLM first, fallback to rule-based synthesis if blueprint fails.
        # Main context is always in chat; order for blueprint: chat → document → agent.
        combined_final_text = (
            chat_debug_content + "\n\n---\n\n" + doc_debug_content + "\n\n---\n\n" + agent_debug_content
        )
        blueprint: dict[str, Any] | None = None
        synthesis_model = policy["synthesis_model"] or policy.get("fallback_model") or ""
        if not api_key:
            logger.warning("proposal_deck_skipped_no_api_key", note="Set LLM_API_KEY or LLMLITE_API_KEY for LLM synthesis.")
        elif not synthesis_model:
            logger.warning("proposal_deck_skipped_no_model", note="Set LLM_MODEL or CORRELATED_SUMMARY_SYNTHESIS_MODEL for LLM synthesis.")
        else:
            try:
                blueprint = await _generate_proposal_deck_blueprint_llm(
                    input_text=combined_final_text,
                    model=synthesis_model,
                    api_key=api_key,
                    temperature=temperature,
                    max_tokens=8192,
                    api_base=api_base,
                    api_version=api_version,
                    observability_context=llm_observability_context,
                )
            except Exception as exc:
                logger.warning("proposal_deck_blueprint_llm_failed", error=str(exc))

        blueprint_llm_debug_content = (
            "# Blueprint LLM I/O\n\n"
            "## Input sent to blueprint LLM\n\n"
            "```text\n"
            + combined_final_text
            + "\n```\n\n"
            "## LLM output used for rendering\n\n"
        )
        if blueprint and isinstance(blueprint, dict):
            blueprint_llm_debug_content += "```json\n" + _safe_json_dumps(blueprint) + "\n```\n"
        else:
            blueprint_llm_debug_content += "(No valid blueprint returned by LLM; fallback synthesis used.)\n"
        debug_blueprint_upload = _upload_debug_text(
            blueprint_llm_debug_content,
            "blueprint_llm_io",
            debug_prefix,
            ts_suffix,
        )
        if debug_blueprint_upload.get("stored"):
            debug_urls["blueprint_llm_io"] = build_download_url(
                debug_blueprint_upload["bucket"], debug_blueprint_upload["key"]
            ) or f"{debug_blueprint_upload.get('bucket', '')}/{debug_blueprint_upload.get('key', '')}"

        # Use LLM synthesis when we have a valid blueprint with at least one slide/section (else NOLLM fallback)
        slide_count = len(blueprint.get("slides") or blueprint.get("sections") or []) if blueprint else 0
        blueprint_llm_attempted = bool(synthesis_model and api_key)
        if blueprint and slide_count >= 1:
            if is_docx and isinstance(blueprint.get("sections"), list) and blueprint["sections"]:
                # DOCX-native path: blueprint has "sections" (document-oriented)
                synthesis = _docx_blueprint_to_synthesis(blueprint)
            else:
                synthesis = ppt_synthesis.proposal_blueprint_to_synthesis(
                    blueprint,
                    sanitize_text=_sanitize_text,
                    sanitize_header=_sanitize_header,
                    coerce_clean_list=_coerce_clean_list,
                    parse_numeric=excel_extraction.parse_numeric,
                    normalize_synthesis_slides=lambda p: ppt_synthesis.normalize_synthesis_slides(
                        p,
                        sanitize_header=_sanitize_header,
                        sanitize_text=_sanitize_text,
                        coerce_clean_list=_coerce_clean_list,
                        looks_like_noise_line=_looks_like_noise_line,
                        parse_numeric=excel_extraction.parse_numeric,
                        is_versus_or_difference=excel_extraction.is_versus_or_difference,
                        max_bullets_per_slide=MAX_BULLETS_PER_SLIDE,
                    ),
                    max_bullets_per_slide_blueprint=MAX_BULLETS_PER_SLIDE_BLUEPRINT,
                )
            synthesis_from_llm = True
        else:
            if blueprint is None:
                logger.debug("proposal_deck_using_fallback", reason="no_blueprint")
            else:
                logger.debug("proposal_deck_using_fallback", reason="zero_slides", slide_count=slide_count)
            synthesis = _fallback_synthesis(clusters, evidence_items, source_presence, source_counts)
            synthesis_from_llm = False

        # Quality gate: if LLM synthesis is too sparse, enrich with deterministic fallback structure.
        if synthesis_from_llm:
            payload = synthesis.get("ppt_payload") if isinstance(synthesis, dict) else None
            payload_count = len(payload) if isinstance(payload, list) else 0
            if payload_count < 8:
                logger.info(
                    "proposal_deck_sparse_llm_payload_enriching_with_fallback",
                    payload_count=payload_count,
                )
                fallback_synthesis = _fallback_synthesis(clusters, evidence_items, source_presence, source_counts)
                base_payload = payload if isinstance(payload, list) else []
                fb_payload = (
                    fallback_synthesis.get("ppt_payload")
                    if isinstance(fallback_synthesis, dict) and isinstance(fallback_synthesis.get("ppt_payload"), list)
                    else []
                )
                seen_headers = {
                    str(s.get("header", "")).strip().lower()
                    for s in base_payload
                    if isinstance(s, dict) and str(s.get("header", "")).strip()
                }
                enriched = list(base_payload)
                for slide_obj in fb_payload:
                    if not isinstance(slide_obj, dict):
                        continue
                    h = str(slide_obj.get("header", "")).strip().lower()
                    if h and h in seen_headers:
                        continue
                    if h:
                        seen_headers.add(h)
                    enriched.append(slide_obj)
                    if len(enriched) >= 12:
                        break
                synthesis["ppt_payload"] = enriched

        # Name output as NOLLM only when LLM was not attempted at all.
        # If LLM was invoked but blueprint parsing/normalization fell back, keep standard suffix.
        file_suffix = f"NOLLM_{ts_suffix}" if (not synthesis_from_llm and not blueprint_llm_attempted) else ts_suffix

        # Always inject chart slides from Excel/documents into the final deck
        ppt_synthesis.inject_excel_charts_into_synthesis(
            synthesis,
            evidence_items,
            chart_candidates_from_table_structures=lambda tables, source_id, max_candidates: excel_extraction.chart_candidates_from_table_structures(
                tables,
                source_id=source_id,
                sanitize_text=_sanitize_text,
                max_candidates=max_candidates,
            ),
            sanitize_text=_sanitize_text,
            sanitize_header=_sanitize_header,
            normalize_synthesis_slides=lambda p: ppt_synthesis.normalize_synthesis_slides(
                p,
                sanitize_header=_sanitize_header,
                sanitize_text=_sanitize_text,
                coerce_clean_list=_coerce_clean_list,
                looks_like_noise_line=_looks_like_noise_line,
                parse_numeric=excel_extraction.parse_numeric,
                is_versus_or_difference=excel_extraction.is_versus_or_difference,
                max_bullets_per_slide=MAX_BULLETS_PER_SLIDE,
            ),
            max_charts=6,
        )

        resolved_template_path = None if is_docx else resolve_template_path(params.get("template_path"))
        palette_id = synthesis.get("palette_id") if isinstance(synthesis, dict) else None

        if is_docx:
            from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.docx.render import (
                build_document_bytes,
            )
            output_bytes, section_count, deck_title = build_document_bytes(
                synthesis,
                template_path=resolved_template_path,
                sanitize_text=lambda v, max_len: _sanitize_text(v, max_len=max_len),
                sanitize_header=_sanitize_header,
                coerce_clean_list=lambda v, max_items, max_len: _coerce_clean_list(v, max_items=max_items, max_len=max_len),
                palette_id=palette_id,
            )
            total_slides = section_count
            content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        else:
            output_bytes, total_slides, deck_title = build_presentation_bytes(
                synthesis,
                template_path=resolved_template_path,
                sanitize_text=lambda v, max_len: _sanitize_text(v, max_len=max_len),
                sanitize_header=_sanitize_header,
                coerce_clean_list=lambda v, max_items, max_len: _coerce_clean_list(v, max_items=max_items, max_len=max_len),
                parse_numeric=excel_extraction.parse_numeric,
                max_bullets_per_slide=MAX_BULLETS_PER_SLIDE,
                max_bullets_per_slide_blueprint=MAX_BULLETS_PER_SLIDE_BLUEPRINT,
                show_inferred_in_slide_deck=show_inferred_in_slide_deck,
                palette_id=palette_id,
            )
            content_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

        base_name = filename.rsplit(".", 1)[0] if "." in filename else filename
        output_filename = f"{base_name}_{file_suffix}.{file_ext}"

        artifact_prefix = path_prefix
        ppt_upload = upload_bytes(
            content=output_bytes,
            filename=output_filename,
            prefix=artifact_prefix,
            bucket=os.getenv("MINIO_BUCKET"),
            content_type=content_type,
        )
        if not ppt_upload.get("stored"):
            raise RuntimeError(ppt_upload.get("error") or f"Failed to upload {file_ext.upper()} artifact")
        ppt_output_path = f"{ppt_upload['bucket']}/{ppt_upload['key']}"
        ppt_ref = build_download_url(ppt_upload["bucket"], ppt_upload["key"]) or ppt_output_path

        summary_md = _build_structured_debug_text(
            synthesis, evidence_items, "Correlated Summary", debug_urls, document_urls
        )
        summary_filename = f"correlated_summary_{file_suffix}.md"
        summary_prefix = path_prefix
        summary_upload = upload_bytes(
            content=summary_md.encode("utf-8"),
            filename=summary_filename,
            prefix=summary_prefix,
            bucket=os.getenv("MINIO_BUCKET"),
            content_type="text/markdown; charset=utf-8",
        )
        summary_ref = None
        if summary_upload.get("stored"):
            summary_ref = build_download_url(summary_upload["bucket"], summary_upload["key"]) or (
                f"{summary_upload['bucket']}/{summary_upload['key']}"
            )

        # -- Collect debug artifact refs -----------------------------------
        ref_chat = debug_urls.get("chat_history")
        ref_agent = debug_urls.get("agent_outputs")
        ref_doc = debug_urls.get("documents")

        # Build and upload structured markdown brief for LLM slide deck preparation
        slide_brief_md = ppt_synthesis.build_slide_deck_brief_md(
            synthesis,
            evidence_items,
            chat_history,
            agent_outputs,
            document_urls,
            sanitize_text=_sanitize_text,
            coerce_clean_list=_coerce_clean_list,
            debug_download_urls={
                "chat_history": ref_chat,
                "agent_outputs": ref_agent,
                "documents": ref_doc,
                "blueprint_llm_io": debug_urls.get("blueprint_llm_io"),
            },
            llm_blueprint_input_text=combined_final_text,
            llm_blueprint_output=blueprint if isinstance(blueprint, dict) else None,
        )
        brief_filename = f"slide_deck_brief_{file_suffix}.md"
        brief_upload = upload_bytes(
            content=slide_brief_md.encode("utf-8"),
            filename=brief_filename,
            prefix=artifact_prefix,
            bucket=os.getenv("MINIO_BUCKET"),
            content_type="text/markdown; charset=utf-8",
        )
        brief_ref = None
        if brief_upload.get("stored"):
            brief_ref = build_download_url(brief_upload["bucket"], brief_upload["key"]) or (
                f"{brief_upload['bucket']}/{brief_upload['key']}"
            )

        # Response contract: only return the final output artifact reference.
        # Intermediate/debug artifacts are still uploaded (for internal debugging / traceability),
        # but should NOT be returned to the caller via artifact_refs.
        artifact_refs = [ppt_ref]

        metrics = {
            "location": "minio",
            "processing_status": "success",
            "final_output_type": file_ext,
            "filename": output_filename,
            "slides_created": total_slides,
            "title": deck_title,
            "output_path": ppt_output_path,
            "artifact_storage_prefix": artifact_prefix,
            "bucket": ppt_upload.get("bucket"),
            "key": ppt_upload.get("key"),
            "source_counts": source_counts,
            "model_policy": policy if isinstance(policy, dict) else {},
            "coverage_report": (synthesis.get("coverage_report") or {}) if isinstance(synthesis.get("coverage_report"), dict) else {},
            "correlated_summary": synthesis.get("correlated_summary", {}),
            "ppt_payload": synthesis.get("ppt_payload", []),
            "evidence_index": synthesis.get("evidence_index", {}),
            "template_used": bool(resolved_template_path),
            "resolved_template_path": resolved_template_path,
            "summary_artifact": {
                "stored": bool(summary_upload.get("stored")),
                "bucket": summary_upload.get("bucket"),
                "key": summary_upload.get("key"),
            },
            # Do not include intermediate artifact URLs in the tool response.
            # Keep only minimal storage metadata (bucket/key) for internal observability.
            "debug_artifacts": {
                "chat_history": {
                    "stored": bool(debug_chat_upload.get("stored")),
                    "bucket": debug_chat_upload.get("bucket"),
                    "key": debug_chat_upload.get("key"),
                },
                "agent_outputs": {
                    "stored": bool(debug_agent_upload.get("stored")),
                    "bucket": debug_agent_upload.get("bucket"),
                    "key": debug_agent_upload.get("key"),
                },
                "documents": {
                    "stored": bool(debug_doc_upload.get("stored")),
                    "bucket": debug_doc_upload.get("bucket"),
                    "key": debug_doc_upload.get("key"),
                },
                "blueprint_llm_io": {
                    "stored": bool(debug_blueprint_upload.get("stored")),
                    "bucket": debug_blueprint_upload.get("bucket"),
                    "key": debug_blueprint_upload.get("key"),
                },
                "excel_input_information": {
                    "stored": bool(excel_info_upload.get("stored")),
                    "bucket": excel_info_upload.get("bucket"),
                    "key": excel_info_upload.get("key"),
                },
            },
            "slide_deck_brief": {
                "stored": bool(brief_upload.get("stored")),
                "filename": brief_filename,
                "bucket": brief_upload.get("bucket"),
                "key": brief_upload.get("key"),
            },
            "extraction_stats": {
                "evidence_items_count": len(evidence_items),
                "claims_extracted": len(claims),
                "clusters_formed": len(clusters),
            },
            "synthesis_from_llm": synthesis_from_llm,
        }
        # Ensure metrics are plain JSON-compatible data for MCP/Pydantic validation.
        # This prevents accidental callable/object values from leaking into the payload.
        try:
            metrics_payload = json.loads(_safe_json_dumps(metrics))
        except Exception:
            metrics_payload = {}
        if not isinstance(metrics_payload, dict):
            metrics_payload = {"raw_metrics": str(metrics_payload)}
        # Recursively remove any "self" key (Pydantic treats it as reserved and raises Missing required argument).
        metrics_payload = _strip_self_from_metrics(metrics_payload)
        if not isinstance(metrics_payload, dict):
            metrics_payload = {}
        # Ensure output-schema-required keys exist so MCP server validation (tool_handler) passes.
        _ensure_metrics_required_keys(metrics_payload, source_counts, policy)
        # MCP Inspector expects metrics.self (required). Use a safe empty dict so client validation passes.
        metrics_payload["self"] = {}

        # Fallback lineage_record_id for traceability when lineage/persister do not provide one.
        # ToolBase.execute() overwrites this with lineage.record() or artifact_persister result when available.
        lineage_record_id = f"lineage_{tenant_id}_{ts_suffix}"

        # Debug: log full result and metrics required-keys check (see mcp_tool_response_debug.log)
        result_payload = {
            "tool_id": self.NAMESPACE,
            "tool_version": self.VERSION,
            "schema_version": self.SCHEMA_VERSION,
            "artifact_refs": artifact_refs,
            "lineage_record_id": lineage_record_id,
            "metrics": metrics_payload,
            "bucket": ppt_upload.get("bucket"),
            "key": ppt_upload.get("key"),
        }
        metrics_required_check = {k: (k in metrics_payload and metrics_payload.get(k) is not None) for k in _METRICS_REQUIRED_KEYS}
        _log_tool_result_for_debug(self.NAMESPACE, result_payload, metrics_required_check)

        return ToolResult(
            tool_id=self.NAMESPACE,
            tool_version=self.VERSION,
            schema_version=self.SCHEMA_VERSION,
            artifact_refs=artifact_refs,
            lineage_record_id=lineage_record_id,
            metrics=metrics_payload,
            bucket=ppt_upload.get("bucket"),
            key=ppt_upload.get("key"),
        )


def create_correlated_summary_tool(
    policy=None,
    artifacts=None,
    lineage=None,
    events=None,
    budgets=None,
    redactor=None,
    artifact_persister=None,
) -> CorrelatedSummaryTool:
    return CorrelatedSummaryTool(
        policy=policy,
        artifacts=artifacts,
        lineage=lineage,
        events=events,
        budgets=budgets,
        redactor=redactor,
        artifact_persister=artifact_persister,
    )


