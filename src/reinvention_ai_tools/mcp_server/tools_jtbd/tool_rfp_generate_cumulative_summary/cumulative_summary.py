from __future__ import annotations

import asyncio
import copy
import io
import ipaddress
import json
import os
import re
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import structlog
from dotenv import load_dotenv
import httpx
from reinvention_ai_tools.mcp_server.services.llm_usage_events import (
    LLMUsageEventContext,
    build_llm_usage_event_context,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.llm_http_client import async_chat_completion as acompletion

from reinvention_ai_tools.mcp_server.schemas.schema_loader import load_schemas_from_folder
from reinvention_ai_tools.mcp_server.tools.standard import ExecutionContext, ToolBase, ToolResult
from reinvention_ai_tools.storage.minio_client import get_object_bytes, upload_bytes

# Load .env like other tools: cwd first, then repo root.
load_dotenv()

logger = structlog.get_logger(__name__)

_INPUT_SCHEMA, _OUTPUT_SCHEMA, _ERROR_SCHEMA = load_schemas_from_folder(
    "tools.rfp.generateCumulativeSummary"
)

def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


_MAX_DOWNLOAD_BYTES = _env_int("CUMULATIVE_SUMMARY_MAX_DOWNLOAD_BYTES", 50_000_000)
_MAX_DOCUMENT_CHARS = _env_int("CUMULATIVE_SUMMARY_MAX_DOCUMENT_CHARS", 1_000_000)
_MAX_PDF_PAGES = _env_int("CUMULATIVE_SUMMARY_MAX_PDF_PAGES", 200)
_URL_FETCH_CONCURRENCY = max(1, _env_int("CUMULATIVE_SUMMARY_URL_CONCURRENCY", 4))
_MAX_CONTEXT_TOKENS = _env_int("CUMULATIVE_SUMMARY_MAX_CONTEXT_TOKENS", 200_000)
_PROMPT_TOKEN_BUFFER = _env_int("CUMULATIVE_SUMMARY_PROMPT_TOKEN_BUFFER", 3_000)
_COMPRESS_CHUNK_TOKENS = _env_int("CUMULATIVE_SUMMARY_COMPRESS_CHUNK_TOKENS", 40_000)
_MAX_OUTPUT_TOKENS_PER_CALL = _env_int("CUMULATIVE_SUMMARY_MAX_OUTPUT_TOKENS_PER_CALL", 32_000)
_METADATA_HOSTNAMES = {
    "metadata",
    "metadata.google.internal",
    "instance-data",
}
_METADATA_IPS = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("169.254.170.2"),
    ipaddress.ip_address("100.100.100.200"),
}


def _make_timestamp_suffix() -> str:
    return datetime.now(timezone.utc).strftime("%d%m%Y_%H%M%S")


def _safe_json_dumps(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=True, default=str)
    except Exception:
        return json.dumps(str(value), ensure_ascii=True)


def _normalize_chat_history(chat_history: Any) -> list[dict[str, str]]:
    if not isinstance(chat_history, list):
        return []
    normalized: list[dict[str, str]] = []
    for item in chat_history:
        if isinstance(item, dict):
            role = str(item.get("role", "user")).strip() or "user"
            content = str(item.get("content", "")).strip()
        else:
            role = "user"
            content = str(item).strip()
        if content:
            normalized.append({"role": role, "content": content})
    return normalized


def _coerce_document_urls(document_urls: Any) -> list[str]:
    if document_urls is None:
        return []
    if isinstance(document_urls, str):
        return [document_urls.strip()] if document_urls.strip() else []
    if not isinstance(document_urls, list):
        return []
    return [str(url).strip() for url in document_urls if str(url).strip()]


def _parse_minio_path(value: str) -> tuple[str, str] | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if "://" in raw:
        parsed = urlparse(raw)
        if parsed.scheme in {"s3", "minio"} and parsed.netloc:
            key = parsed.path.lstrip("/")
            return (parsed.netloc, key) if key else None
        return None
    if "/" not in raw:
        return None
    bucket, key = raw.split("/", 1)
    bucket = bucket.strip()
    key = key.strip()
    if not bucket or not key:
        return None
    return bucket, key


def _infer_filename_from_url(url: str) -> str | None:
    raw = str(url or "").strip()
    if not raw:
        return None
    minio_path = _parse_minio_path(raw)
    if minio_path:
        _, key = minio_path
        name = key.split("/")[-1]
        return name or None
    parsed = urlparse(raw)
    if parsed.scheme in {"http", "https"}:
        name = parsed.path.split("/")[-1]
        return name or None
    return None


def _allowed_http_hosts() -> list[str]:
    raw = str(os.getenv("CUMULATIVE_SUMMARY_ALLOWED_HTTP_HOSTS", "") or "").strip()
    if not raw:
        return []
    return [part.strip().lower() for part in raw.split(",") if part.strip()]


def _host_matches_allowed(host: str, allowed: list[str]) -> bool:
    host_l = host.lower()
    for entry in allowed:
        if host_l == entry or host_l.endswith(f".{entry}"):
            return True
    return False


def _is_disallowed_ip(ip: ipaddress._BaseAddress) -> bool:
    if ip in _METADATA_IPS:
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def _validate_http_url_for_fetch(url: str) -> tuple[bool, str | None]:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return False, "unsupported_scheme"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "missing_host"
    if host == "localhost" or host in _METADATA_HOSTNAMES:
        return False, "disallowed_host"
    allowed_hosts = _allowed_http_hosts()
    if allowed_hosts and not _host_matches_allowed(host, allowed_hosts):
        return False, "host_not_in_allowlist"
    try:
        ip = ipaddress.ip_address(host)
        if _is_disallowed_ip(ip):
            return False, "disallowed_ip"
        return True, None
    except ValueError:
        pass
    default_port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, host, default_port, type=socket.SOCK_STREAM
        )
    except Exception:
        return False, "dns_resolution_failed"
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
        except Exception:
            continue
        if _is_disallowed_ip(resolved):
            return False, "disallowed_resolved_ip"
    return True, None


async def _fetch_document_bytes(url: str) -> tuple[bytes | None, str | None, bool]:
    url = str(url or "").strip()
    if not url:
        return None, None, False
    minio_path = _parse_minio_path(url)
    if minio_path:
        bucket, key = minio_path
        return get_object_bytes(bucket, key), None, False
    parsed = urlparse(url)
    if parsed.scheme in {"http", "https"}:
        is_safe, reason = await _validate_http_url_for_fetch(url)
        if not is_safe:
            logger.warning("document_url_rejected", url=url, reason=reason)
            return None, None, False
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                async with client.stream("GET", url) as response:
                    response.raise_for_status()
                    content_type = response.headers.get("content-type")
                    chunks: list[bytes] = []
                    total = 0
                    truncated = False
                    async for chunk in response.aiter_bytes():
                        if not chunk:
                            continue
                        if total + len(chunk) > _MAX_DOWNLOAD_BYTES:
                            remaining = _MAX_DOWNLOAD_BYTES - total
                            if remaining > 0:
                                chunks.append(chunk[:remaining])
                                total += remaining
                            truncated = True
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                    return b"".join(chunks), content_type, truncated
        except Exception as exc:
            logger.warning("document_fetch_failed", url=url, error=str(exc))
            return None, None, False
    return None, None, False


def _bytes_to_text(content: bytes | None, *, max_chars: int | None = _MAX_DOCUMENT_CHARS) -> str:
    if not content:
        return ""
    text = ""
    try:
        text = content.decode("utf-8")
    except Exception:
        try:
            text = content.decode("latin-1")
        except Exception:
            text = content.decode("utf-8", errors="ignore")
    out = text.strip()
    if max_chars is None or max_chars <= 0:
        return out
    return out[:max_chars]


def _detect_file_kind(
    *,
    filename: str | None,
    content_type: str | None,
    content: bytes | None,
) -> str:
    name = (filename or "").lower()
    ct = (content_type or "").lower()
    if content and content[:5] == b"%PDF-":
        return "pdf"
    if "pdf" in ct or name.endswith(".pdf"):
        return "pdf"
    if "wordprocessingml" in ct or name.endswith(".docx"):
        return "docx"
    if name.endswith(".doc"):
        return "doc"
    if "presentationml" in ct or name.endswith(".pptx"):
        return "pptx"
    if "text/" in ct or name.endswith((".txt", ".md", ".markdown", ".csv", ".log", ".json", ".yaml", ".yml")):
        return "text"
    return "binary"


def _append_with_limit(parts: list[str], text: str, *, max_chars: int | None) -> bool:
    if not text:
        return False
    if max_chars is None or max_chars <= 0:
        parts.append(text)
        return False
    current = sum(len(p) for p in parts)
    remaining = max_chars - current
    if remaining <= 0:
        return True
    if len(text) > remaining:
        parts.append(text[:remaining])
        return True
    parts.append(text)
    return False


def _extract_text_from_pdf(content: bytes, *, max_chars: int | None, max_pages: int) -> tuple[str, str, str | None]:
    try:
        import pdfplumber  # type: ignore

        parts: list[str] = []
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            for idx, page in enumerate(pdf.pages):
                if max_pages > 0 and idx >= max_pages:
                    break
                page_text = page.extract_text() or ""
                if _append_with_limit(parts, page_text + "\n", max_chars=max_chars):
                    break
        return "".join(parts).strip(), "pdfplumber", None
    except Exception:
        pass
    try:
        from PyPDF2 import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(content))
        parts = []
        for idx, page in enumerate(reader.pages):
            if max_pages > 0 and idx >= max_pages:
                break
            page_text = page.extract_text() or ""
            if _append_with_limit(parts, page_text + "\n", max_chars=max_chars):
                break
        return "".join(parts).strip(), "pypdf2", None
    except Exception as exc:
        return "", "pypdf2", str(exc)


def _extract_text_from_docx(content: bytes, *, max_chars: int | None) -> tuple[str, str, str | None]:
    try:
        from docx import Document  # type: ignore

        doc = Document(io.BytesIO(content))
        parts: list[str] = []
        for para in doc.paragraphs:
            if _append_with_limit(parts, (para.text or "") + "\n", max_chars=max_chars):
                return "".join(parts).strip(), "python-docx", None
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text for cell in row.cells if cell.text)
                if _append_with_limit(parts, row_text + "\n", max_chars=max_chars):
                    return "".join(parts).strip(), "python-docx", None
        return "".join(parts).strip(), "python-docx", None
    except Exception as exc:
        return "", "python-docx", str(exc)


def _extract_text_from_pptx(content: bytes, *, max_chars: int | None) -> tuple[str, str, str | None]:
    try:
        from pptx import Presentation  # type: ignore

        pres = Presentation(io.BytesIO(content))
        parts: list[str] = []
        for slide in pres.slides:
            for shape in slide.shapes:
                text = str(getattr(shape, "text", "") or "").strip()
                if _append_with_limit(parts, text + "\n", max_chars=max_chars):
                    return "".join(parts).strip(), "python-pptx", None
        return "".join(parts).strip(), "python-pptx", None
    except Exception as exc:
        return "", "python-pptx", str(exc)


def _extract_document_text(
    *,
    content: bytes | None,
    filename: str | None,
    content_type: str | None,
    max_chars: int | None,
) -> tuple[str, dict[str, Any]]:
    file_kind = _detect_file_kind(filename=filename, content_type=content_type, content=content)
    if not content:
        return "", {"file_kind": file_kind, "parser": "none", "error": "empty content"}

    parser = "bytes"
    error: str | None = None
    text = ""
    if file_kind == "pdf":
        text, parser, error = _extract_text_from_pdf(
            content, max_chars=max_chars, max_pages=_MAX_PDF_PAGES
        )
    elif file_kind == "docx":
        text, parser, error = _extract_text_from_docx(content, max_chars=max_chars)
    elif file_kind == "pptx":
        text, parser, error = _extract_text_from_pptx(content, max_chars=max_chars)
    elif file_kind == "text":
        text = _bytes_to_text(content, max_chars=max_chars)
    else:
        text = _bytes_to_text(content, max_chars=max_chars)

    truncated = False if max_chars is None or max_chars <= 0 else len(text) >= max_chars
    meta = {
        "file_kind": file_kind,
        "parser": parser,
        "truncated": truncated,
    }
    if error:
        meta["error"] = error
    return text, meta


async def _build_evidence_items(
    *,
    chat_history: list[dict[str, str]],
    document_urls: list[str],
    artifact_prefix: str,
    ts_suffix: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    evidence_items: list[dict[str, Any]] = []
    async def _build_url_item(idx: int, url: str) -> tuple[int, dict[str, Any]]:
        content, content_type, truncated = await _fetch_document_bytes(url)
        filename = _infer_filename_from_url(url)
        raw_text, parse_meta = _extract_document_text(
            content=content,
            filename=filename,
            content_type=content_type,
            max_chars=_MAX_DOCUMENT_CHARS,
        )
        item = {
            "source_type": "document_url",
            "source_id": f"document_url_{idx + 1}",
            "raw_text": raw_text,
            "structured_data": {
                "url": url,
                "filename": filename,
                "content_type": content_type,
                "content_length": len(content or b""),
                "download_truncated": truncated,
                "artifact_prefix": artifact_prefix,
                "ts_suffix": ts_suffix,
                "extraction": parse_meta,
            },
        }
        return idx, item

    async def _gather_with_limit(urls: list[str]) -> list[dict[str, Any]]:
        if not urls:
            return []
        sem = asyncio.Semaphore(_URL_FETCH_CONCURRENCY)

        async def _runner(idx: int, url: str) -> tuple[int, dict[str, Any]]:
            async with sem:
                return await _build_url_item(idx, url)

        results = await asyncio.gather(
            *[_runner(idx, url) for idx, url in enumerate(urls)],
            return_exceptions=True,
        )
        items: list[tuple[int, dict[str, Any]]] = []
        for r in results:
            if isinstance(r, Exception):
                logger.warning("document_fetch_or_parse_failed", error=str(r))
                continue
            idx, item = r
            items.append((idx, item))
        return [item for _, item in sorted(items, key=lambda v: v[0])]

    if document_urls:
        evidence_items.extend(await _gather_with_limit(document_urls))
    source_counts = {
        "chat_turns": len(chat_history),
        "documents": len(document_urls),
        "uploads": 0,
    }
    return evidence_items, source_counts


def _llm_api_key() -> str:
    return str(os.getenv("LLMLITE_API_KEY") or os.getenv("LLM_API_KEY") or "").strip()


def _llm_api_base() -> str:
    return str(os.getenv("LLM_API_BASE") or "").strip()


def _llm_api_version() -> str:
    return str(os.getenv("LLM_API_VERSION") or "").strip()


def _llm_deployment() -> str:
    return str(os.getenv("LLM_MODEL") or os.getenv("LLM_DEPLOYMENT") or "").strip()


def _llm_temperature_default() -> float:
    try:
        return float(os.getenv("LLM_TEMPERATURE", "0.2").strip() or "0.2")
    except (ValueError, TypeError):
        return 0.2


def _llm_temperature_for_request(temperature: float, api_base: str) -> float:
    if (api_base or "").strip():
        return 1.0
    return temperature


def _ensure_azure_env(api_key: str) -> None:
    base = _llm_api_base()
    if not base:
        return
    os.environ["AZURE_API_BASE"] = base
    if api_key:
        os.environ["AZURE_API_KEY"] = api_key
    version = _llm_api_version()
    if version:
        os.environ["AZURE_API_VERSION"] = version


def _ensure_groq_api_key(api_key: str) -> None:
    if not api_key or not api_key.strip().startswith("gsk_"):
        return
    if os.getenv("GROQ_API_KEY"):
        return
    os.environ["GROQ_API_KEY"] = api_key.strip()


def _is_openai_style_model(model: str) -> bool:
    m = str(model or "").strip().lower()
    return m.startswith("gpt-") or m.startswith("gpt4") or m.startswith("o1-") or m == "gpt-4o"


def _litellm_model(model: str, api_key: str, api_base: str | None = None) -> str:
    model = str(model or "").strip()
    if not model:
        model = str(os.getenv("LLM_MODEL") or "").strip()

    base = (
        (api_base or "").strip()
        or _llm_api_base()
        or str(os.getenv("AZURE_API_BASE") or "").strip()
        or str(os.getenv("OPENAI_API_BASE") or "").strip()
    ).strip()
    if base:
        deployment = _llm_deployment() or model or "gpt-5.2-chat"
        return f"azure/{deployment}"
    if not model:
        return model
    if "/" in model:
        return model

    api_key = (api_key or "").strip()
    if api_key.startswith("gsk_") and _is_openai_style_model(model):
        env_model = str(os.getenv("LLMLITE_MODEL") or os.getenv("LLM_MODEL") or "").strip()
        if env_model:
            model = env_model
            if "/" in model:
                return model
            return f"groq/{model}"
    if api_key.startswith("gsk_"):
        return f"groq/{model}"
    return model


def _litellm_provider_from_model(litellm_model_name: str) -> str | None:
    if not litellm_model_name or "/" not in litellm_model_name:
        return None
    return litellm_model_name.split("/", 1)[0].strip() or None


def _sanitize_for_content_policy(text: str, max_chars: int | None = 6000) -> str:
    if not text:
        return ""
    out = str(text).strip()
    if max_chars is not None and max_chars > 0:
        out = out[:max_chars]
    out = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b", "[email]", out)
    out = re.sub(r"\b\d{10,}\b", "[number]", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    out = re.sub(r" {3,}", "  ", out)
    return out.strip()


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
    output_format: str,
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
    if metrics_payload.get("final_output_type") != "txt":
        metrics_payload.setdefault("final_output_type", output_format)


def _normalize_output_format(value: Any) -> str:
    return "txt"


def _normalize_filename(filename: Any, output_format: str, *, ts_suffix: str | None = None) -> str:
    ext = "txt"
    default_base = "cumulative_summary"
    if ts_suffix:
        default_name = f"{default_base}_{ts_suffix}.{ext}"
    else:
        default_name = f"{default_base}.{ext}"
    if not filename:
        return default_name
    name = os.path.basename(str(filename).strip())
    if not name:
        return default_name
    lower = name.lower()
    if lower.endswith(".doc") or lower.endswith(".docx"):
        name = name.rsplit(".", 1)[0] + ".txt"
    if not name.lower().endswith(f".{ext}"):
        name = f"{name}.{ext}"
    if ts_suffix and ts_suffix not in name:
        base_without_ext = name[: -len(ext) - 1] if name.lower().endswith(f".{ext}") else name
        name = f"{base_without_ext}_{ts_suffix}.{ext}"
    return name


def _build_chat_transcript(chat_history: list[dict[str, str]], *, max_chars: int) -> str:
    lines: list[str] = []
    for item in chat_history:
        role = str(item.get("role", "user")).strip() or "user"
        content = str(item.get("content", "")).strip()
        if not content:
            continue
        lines.append(f"{role}: {content}")
    text = "\n".join(lines)
    return text[:max_chars]


def _build_document_digest(
    evidence_items: list[dict[str, Any]], *, max_chars: int | None
) -> str:
    parts: list[str] = []
    for item in evidence_items:
        source_type = str(item.get("source_type", "")).strip()
        if source_type != "document_url":
            continue
        source_id = str(item.get("source_id", "document")).strip()
        raw_text = str(item.get("raw_text") or "").strip()
        structured = item.get("structured_data") if isinstance(item.get("structured_data"), dict) else {}
        extraction_meta = structured.get("extraction") if isinstance(structured.get("extraction"), dict) else {}
        is_download_truncated = bool(structured.get("download_truncated"))
        is_extraction_truncated = bool(extraction_meta.get("truncated"))
        truncation_tag = " (truncated)" if (is_download_truncated or is_extraction_truncated) else ""
        if raw_text:
            snippet = raw_text
        else:
            snippet = _safe_json_dumps(structured) if structured else ""
        if snippet:
            parts.append(f"[{source_id}{truncation_tag}]\n{snippet}")
    combined = "\n\n".join(parts)
    if max_chars is None or max_chars <= 0:
        return combined
    return combined[:max_chars]


def _collect_truncation_info(evidence_items: list[dict[str, Any]]) -> dict[str, Any]:
    truncated_sources: list[str] = []
    download_truncated_sources: list[str] = []
    extraction_truncated_sources: list[str] = []
    for item in evidence_items:
        if str(item.get("source_type", "")).strip() != "document_url":
            continue
        source_id = str(item.get("source_id", "document")).strip()
        structured = item.get("structured_data") if isinstance(item.get("structured_data"), dict) else {}
        extraction_meta = structured.get("extraction") if isinstance(structured.get("extraction"), dict) else {}
        download_truncated = bool(structured.get("download_truncated"))
        extraction_truncated = bool(extraction_meta.get("truncated"))
        if download_truncated or extraction_truncated:
            truncated_sources.append(source_id)
        if download_truncated:
            download_truncated_sources.append(source_id)
        if extraction_truncated:
            extraction_truncated_sources.append(source_id)
    return {
        "truncated_sources": sorted(set(truncated_sources)),
        "download_truncated_sources": sorted(set(download_truncated_sources)),
        "extraction_truncated_sources": sorted(set(extraction_truncated_sources)),
    }


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


def _chunk_text_by_tokens(text: str, *, max_tokens: int) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    if max_tokens <= 0:
        return [text]
    max_chars = max_tokens * 4
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        segment = text[start:end]
        if end < len(text):
            last_break = max(segment.rfind("\n\n"), segment.rfind("\n"), segment.rfind(". "))
            if last_break > max_chars // 2:
                end = start + last_break + 1
                segment = text[start:end]
        chunks.append(segment)
        start = end
    return chunks


async def _summarize_text_to_budget(
    *,
    text: str,
    target_tokens: int,
    model: str,
    api_key: str,
    api_base: str,
    api_version: str,
    temperature: float,
    observability_context: LLMUsageEventContext | None = None,
) -> tuple[str, dict[str, Any]]:
    if target_tokens <= 0:
        return "", {"compressed": bool((text or "").strip()), "passes": 0, "reason": "non_positive_target"}
    if _estimate_tokens(text) <= target_tokens:
        return text, {"compressed": False, "passes": 0}
    if not model or not api_key:
        raise ValueError("Input exceeds context window and no LLM is available to compress it.")

    chunk_tokens = max(1000, _COMPRESS_CHUNK_TOKENS)
    chunks = _chunk_text_by_tokens(text, max_tokens=chunk_tokens)
    summaries: list[str] = []
    max_tokens_per_chunk = max(400, min(_MAX_OUTPUT_TOKENS_PER_CALL, target_tokens // max(1, len(chunks))))

    for idx, chunk in enumerate(chunks):
        system_msg = (
            "You are a summarization engine. Summarize the input in plain-text sentences. "
            "Use only the provided content; do not infer or add information."
        )
        prompt = (
            f"Summarize chunk {idx + 1} of {len(chunks)} in complete sentences. "
            "Keep it concise and factual.\n\n"
            f"{chunk}\n\n"
            "Return only the summary."
        )
        litellm_model_name = _litellm_model(model, api_key, api_base or None)
        completion_kwargs: dict[str, Any] = {
            "model": litellm_model_name,
            "api_key": api_key,
            "messages": [{"role": "system", "content": system_msg}, {"role": "user", "content": prompt}],
            "temperature": float(temperature),
            "max_tokens": int(max_tokens_per_chunk),
        }
        provider = _litellm_provider_from_model(litellm_model_name)
        if provider:
            completion_kwargs["custom_llm_provider"] = provider
        if api_base:
            completion_kwargs["api_base"] = api_base
        if api_version:
            completion_kwargs["api_version"] = api_version
        if observability_context:
            completion_kwargs["observability_context"] = observability_context.with_updates(
                operation_name="summarize_text_to_budget",
                metadata={"phase": "chunk", "chunk_index": idx + 1, "chunk_count": len(chunks)},
            )
        try:
            response = await acompletion(**completion_kwargs)
        except Exception as exc:
            logger.warning("compression_llm_failed", error=str(exc), model=litellm_model_name)
            raise ValueError("Tool call failed to create a summary. Please try again.") from exc
        summaries.append(str(response.choices[0].message.content or "").strip())

    combined = "\n".join(summaries).strip()
    if _estimate_tokens(combined) <= target_tokens or len(chunks) == 1:
        return combined, {"compressed": True, "passes": 1, "chunks": len(chunks)}

    system_msg = (
        "You are a summarization engine. Condense the input while preserving all factual details. "
        "Do not infer or add information."
    )
    reduce_prompt = (
        "Condense the following summaries into a single plain-text summary. "
        "Use complete sentences and short paragraphs.\n\n"
        f"{combined}\n\n"
        "Return only the condensed summary."
    )
    litellm_model_name = _litellm_model(model, api_key, api_base or None)
    completion_kwargs = {
        "model": litellm_model_name,
        "api_key": api_key,
        "messages": [{"role": "system", "content": system_msg}, {"role": "user", "content": reduce_prompt}],
        "temperature": float(temperature),
        "max_tokens": int(min(_MAX_OUTPUT_TOKENS_PER_CALL, max(400, target_tokens))),
    }
    provider = _litellm_provider_from_model(litellm_model_name)
    if provider:
        completion_kwargs["custom_llm_provider"] = provider
    if api_base:
        completion_kwargs["api_base"] = api_base
    if api_version:
        completion_kwargs["api_version"] = api_version
    if observability_context:
        completion_kwargs["observability_context"] = observability_context.with_updates(
            operation_name="summarize_text_to_budget",
            metadata={"phase": "reduce", "chunk_count": len(chunks)},
        )
    try:
        response = await acompletion(**completion_kwargs)
    except Exception as exc:
        logger.warning("compression_reduce_failed", error=str(exc), model=litellm_model_name)
        raise ValueError("Tool call failed to create a summary. Please try again.") from exc
    reduced = str(response.choices[0].message.content or "").strip()
    return reduced, {"compressed": True, "passes": 2, "chunks": len(chunks)}


def _resolve_model_policy(params: dict[str, Any]) -> dict[str, str]:
    summary_model = (
        str(
            params.get("summary_model")
            or os.getenv("CUMULATIVE_SUMMARY_MODEL")
            or os.getenv("LLMLITE_MODEL")
            or os.getenv("LLM_MODEL")
            or ""
        ).strip()
    )
    fallback_model = (
        str(
            params.get("fallback_model")
            or os.getenv("CUMULATIVE_SUMMARY_FALLBACK_MODEL")
            or summary_model
        ).strip()
    )
    return {"summary_model": summary_model, "fallback_model": fallback_model}


async def _generate_summary_with_llm(
    *,
    model: str,
    api_key: str,
    api_base: str,
    api_version: str,
    temperature: float,
    max_tokens: int,
    last_summary: str,
    conversation_text: str,
    documents_text: str,
    formatting_instructions: str,
    truncation_note: str,
    observability_context: LLMUsageEventContext | None = None,
) -> str:
    if not model or not api_key:
        return ""
    system_msg = (
        "You are a summarization engine. Produce a plain-text summary in complete sentences and short paragraphs. "
        "Use ONLY the provided inputs. Do not infer, assume, or add information beyond the inputs. "
        "Never invent or assume facts not explicitly stated in the inputs."
    )
    instructions = (
        formatting_instructions.strip()
        if formatting_instructions
        else "Write short paragraphs in complete sentences. Do not use bullets or lists."
    )
    prompt_parts = [
        "Update the cumulative summary using the inputs below. Preserve important context from the previous "
        "summary, and add new details from the conversation and documents. Do not invent facts. "
        "Never assume or infer information not explicitly present. If the inputs do not mention something, omit it.\n\n",
        f"Formatting instructions: {instructions}\n\n",
        "Previous summary:\n",
        f"{last_summary}\n\n",
        "Conversation history:\n",
        f"{conversation_text or 'N/A'}\n\n",
        "Supporting documents:\n",
        f"{documents_text or 'N/A'}\n\n",
    ]
    if truncation_note:
        prompt_parts.append(f"{truncation_note}\n\n")
    prompt_parts.append("Return only the updated summary in plain text.")
    prompt = "".join(prompt_parts)
    litellm_model_name = _litellm_model(model, api_key, api_base or None)
    completion_kwargs: dict[str, Any] = {
        "model": litellm_model_name,
        "api_key": api_key,
        "messages": [{"role": "system", "content": system_msg}, {"role": "user", "content": prompt}],
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
    }
    provider = _litellm_provider_from_model(litellm_model_name)
    if provider:
        completion_kwargs["custom_llm_provider"] = provider
    if api_base:
        completion_kwargs["api_base"] = api_base
    if api_version:
        completion_kwargs["api_version"] = api_version
    if observability_context:
        completion_kwargs["observability_context"] = observability_context.with_updates(
            operation_name="generate_summary_with_llm",
        )
    try:
        response = await acompletion(**completion_kwargs)
    except Exception as exc:
        logger.warning("cumulative_summary_llm_failed", error=str(exc), model=litellm_model_name)
        return ""
    return str(response.choices[0].message.content or "").strip()


class CumulativeSummaryTool(ToolBase):
    """Generate a cumulative summary from a previous summary, chat history, and supporting documents."""

    NAMESPACE: str = "tools.rfp.generateCumulativeSummary"
    VERSION: str = "1.0.0"
    SCHEMA_VERSION: str = "1.0.0"
    INPUT_SCHEMA: dict[str, Any] | None = _INPUT_SCHEMA
    OUTPUT_SCHEMA: dict[str, Any] | None = _OUTPUT_SCHEMA
    ERROR_SCHEMA: dict[str, Any] | None = _ERROR_SCHEMA or {}
    EXECUTION_CONTEXT_MODEL = ExecutionContext  # Use base so ctx.params is Dict; artifact_persister expects .get()

    async def run(self, ctx: ExecutionContext) -> ToolResult:
        params_raw = ctx.params or {}
        if hasattr(params_raw, "model_dump"):
            params = params_raw.model_dump()
        elif isinstance(params_raw, dict):
            params = params_raw
        else:
            params = {}

        last_summary = str(params.get("last_summary") or "").strip()
        chat_history = _normalize_chat_history(params.get("chat_history"))
        if not last_summary or not chat_history:
            raise ValueError("Both last_summary and chat_history are required.")

        document_urls = _coerce_document_urls(params.get("document_urls"))
        formatting_instructions = str(params.get("formatting_instructions") or "").strip()
        output_format = _normalize_output_format(params.get("output_format"))

        ts_suffix = _make_timestamp_suffix()
        tenant_id = ctx.tenant_id
        llm_observability_context = build_llm_usage_event_context(
            execution_context=ctx,
            tool_id=self.NAMESPACE,
            metadata={"tool_namespace": self.NAMESPACE},
        )
        filename = _normalize_filename(params.get("filename"), output_format, ts_suffix=ts_suffix)
        artifact_prefix = f"{self.NAMESPACE}/{tenant_id}/{ts_suffix}"

        evidence_items: list[dict[str, Any]] = []
        source_counts: dict[str, Any] = {
            "chat_turns": len(chat_history),
            "documents": len(document_urls),
            "uploads": 0,
        }
        try:
            evidence_items, raw_counts = await _build_evidence_items(
                chat_history=chat_history,
                document_urls=document_urls,
                artifact_prefix=artifact_prefix,
                ts_suffix=ts_suffix,
            )
            source_counts = {
                "chat_turns": int(raw_counts.get("chat_turns", len(chat_history))),
                "documents": int(raw_counts.get("documents", len(document_urls))),
                "uploads": int(raw_counts.get("uploads", 0)),
            }
        except Exception as exc:
            logger.warning("evidence_build_failed", error=str(exc))

        conversation_text = _build_chat_transcript(chat_history, max_chars=_MAX_DOCUMENT_CHARS)
        documents_text_full = _build_document_digest(evidence_items, max_chars=None)
        truncation_info = _collect_truncation_info(evidence_items)
        truncation_sources = truncation_info.get("truncated_sources") or []
        if truncation_sources:
            truncation_note = (
                "Truncation notice: Some documents were truncated due to size or page limits "
                f"({', '.join(truncation_sources)}). Summarize only the visible content; do not infer missing details."
            )
        else:
            truncation_note = ""

        # Sanitize prompt inputs to avoid policy issues and oversize requests.
        last_summary_safe = _sanitize_for_content_policy(last_summary, 6000)
        conversation_safe = _sanitize_for_content_policy(conversation_text, None)

        policy = _resolve_model_policy(params)
        api_key = _llm_api_key()
        _ensure_azure_env(api_key)
        _ensure_groq_api_key(api_key)
        api_base = _llm_api_base()
        api_version = _llm_api_version()
        temperature_param = float(params.get("temperature", _llm_temperature_default()))
        temperature = _llm_temperature_for_request(temperature_param, api_base)
        requested_max_tokens = int(params.get("max_tokens", 16000))
        max_tokens = max(1, min(_MAX_OUTPUT_TOKENS_PER_CALL, requested_max_tokens))

        summary_model = str(policy.get("summary_model") or "").strip()
        fallback_model = str(policy.get("fallback_model") or "").strip()

        context_budget = max(0, _MAX_CONTEXT_TOKENS - _PROMPT_TOKEN_BUFFER)
        min_docs_budget = 0
        if document_urls:
            min_docs_budget = min(10_000, max(2_000, context_budget // 5))
        target_for_base = max(0, context_budget - min_docs_budget)

        base_tokens = _estimate_tokens(last_summary_safe) + _estimate_tokens(conversation_safe)
        compression_meta: dict[str, Any] = {}
        if base_tokens > target_for_base:
            if not (summary_model or fallback_model) or not api_key:
                raise ValueError(
                    "Input exceeds the context window and no LLM is available to compress it. "
                    "Reduce chat_history/last_summary, or increase CUMULATIVE_SUMMARY_MAX_CONTEXT_TOKENS."
                )
            if target_for_base <= 0:
                raise ValueError(
                    "Input exceeds the context window. Increase CUMULATIVE_SUMMARY_MAX_CONTEXT_TOKENS."
                )
            total_tokens = max(1, base_tokens)
            summary_tokens = _estimate_tokens(last_summary_safe)
            convo_tokens = _estimate_tokens(conversation_safe)
            raw_summary_target = int(target_for_base * (summary_tokens / total_tokens))
            raw_convo_target = target_for_base - raw_summary_target
            min_target = 200
            if target_for_base >= min_target * 2:
                summary_target = max(min_target, raw_summary_target)
                convo_target = max(min_target, raw_convo_target)
                if summary_target + convo_target > target_for_base:
                    convo_target = max(min_target, target_for_base - summary_target)
            else:
                summary_target = max(0, target_for_base // 2)
                convo_target = max(0, target_for_base - summary_target)

            last_summary_safe, summary_meta = await _summarize_text_to_budget(
                text=last_summary_safe,
                target_tokens=summary_target,
                model=summary_model or fallback_model,
                api_key=api_key,
                api_base=api_base,
                api_version=api_version,
                temperature=temperature,
                observability_context=llm_observability_context,
            )
            conversation_safe, convo_meta = await _summarize_text_to_budget(
                text=conversation_safe,
                target_tokens=convo_target,
                model=summary_model or fallback_model,
                api_key=api_key,
                api_base=api_base,
                api_version=api_version,
                temperature=temperature,
                observability_context=llm_observability_context,
            )
            compression_meta["last_summary"] = summary_meta
            compression_meta["conversation"] = convo_meta
            base_tokens = _estimate_tokens(last_summary_safe) + _estimate_tokens(conversation_safe)
        available_for_docs = max(0, context_budget - base_tokens)
        documents_text, documents_compression = await _summarize_text_to_budget(
            text=documents_text_full,
            target_tokens=available_for_docs,
            model=summary_model or fallback_model,
            api_key=api_key,
            api_base=api_base,
            api_version=api_version,
            temperature=temperature,
            observability_context=llm_observability_context,
        )
        if documents_compression:
            compression_meta["documents"] = documents_compression
        documents_safe = _sanitize_for_content_policy(documents_text, None)

        summary_text = ""
        model_used = ""
        if summary_model and api_key:
            summary_text = await _generate_summary_with_llm(
                model=summary_model,
                api_key=api_key,
                api_base=api_base,
                api_version=api_version,
                temperature=temperature,
                max_tokens=max_tokens,
                last_summary=last_summary_safe,
                conversation_text=conversation_safe,
                documents_text=documents_safe,
                formatting_instructions=formatting_instructions,
                truncation_note=truncation_note,
                observability_context=llm_observability_context,
            )
            if summary_text:
                model_used = summary_model
        if not summary_text and fallback_model and fallback_model != summary_model and api_key:
            summary_text = await _generate_summary_with_llm(
                model=fallback_model,
                api_key=api_key,
                api_base=api_base,
                api_version=api_version,
                temperature=temperature,
                max_tokens=max_tokens,
                last_summary=last_summary_safe,
                conversation_text=conversation_safe,
                documents_text=documents_safe,
                formatting_instructions=formatting_instructions,
                truncation_note=truncation_note,
                observability_context=llm_observability_context,
            )
            if summary_text:
                model_used = fallback_model

        if not summary_text:
            raise ValueError("Tool call failed to create a summary. Please try again.")

        summary_bytes = (summary_text or "").strip().encode("utf-8")
        content_type = "text/plain; charset=utf-8"

        upload_result = upload_bytes(
            content=summary_bytes,
            filename=filename,
            prefix=artifact_prefix,
            bucket=os.getenv("MINIO_BUCKET"),
            content_type=content_type,
        )
        if not upload_result.get("stored"):
            raise RuntimeError(upload_result.get("error") or "Failed to upload summary artifact")

        used_sources = ["last_summary"]
        if chat_history:
            used_sources.append("chat_history")
        if document_urls:
            used_sources.append("document_urls")
        missing_sources = [
            s
            for s in ("chat_history", "document_urls")
            if s not in used_sources
        ]
        low_confidence = [
            str(item.get("source_id"))
            for item in evidence_items
            if float(item.get("confidence", 1.0)) < 0.5
        ]

        processing_status = "success" if model_used else "partial"
        metrics = {
            "summarised_text": (summary_text or "").strip(),
            "processing_status": processing_status,
            "final_output_type": output_format,
            "source_counts": source_counts,
            "model_policy": policy,
            "coverage_report": {
                "used_sources": used_sources,
                "missing_sources": missing_sources,
                "low_confidence_topics": low_confidence[:10],
            },
            "model_used": model_used,
            "summary_length": len(summary_text or ""),
            "token_limits": {
                "max_output_tokens_per_call": _MAX_OUTPUT_TOKENS_PER_CALL,
                "max_tokens_requested": requested_max_tokens,
                "max_tokens_effective": max_tokens,
                "max_tokens_clamped": requested_max_tokens != max_tokens,
            },
        }
        if truncation_sources:
            metrics["limits_hit"] = truncation_info
        if compression_meta:
            compressed_any = any(
                isinstance(meta, dict) and bool(meta.get("compressed"))
                for meta in compression_meta.values()
            )
            metrics["context_compression"] = {**compression_meta, "compressed_any": compressed_any}

        metrics_payload = copy.deepcopy(metrics)
        metrics_payload = _strip_self_from_metrics(metrics_payload)
        _ensure_metrics_required_keys(metrics_payload, source_counts, policy, output_format)
        metrics_payload["self"] = {}

        lineage_record_id = f"lineage_{tenant_id}_{ts_suffix}"

        return ToolResult(
            tool_id=self.NAMESPACE,
            tool_version=self.VERSION,
            schema_version=self.SCHEMA_VERSION,
            artifact_refs=[],
            lineage_record_id=lineage_record_id,
            metrics=metrics_payload,
            bucket=upload_result.get("bucket"),
            key=upload_result.get("key"),
            summarised_text=(summary_text or "").strip(),
        )


def create_cumulative_summary_tool(
    policy=None,
    artifacts=None,
    lineage=None,
    events=None,
    budgets=None,
    redactor=None,
    artifact_persister=None,
) -> CumulativeSummaryTool:
    return CumulativeSummaryTool(
        policy=policy,
        artifacts=artifacts,
        lineage=lineage,
        events=events,
        budgets=budgets,
        redactor=redactor,
        artifact_persister=artifact_persister,
    )

