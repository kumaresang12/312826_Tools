from __future__ import annotations

import base64
import json
import os
from io import BytesIO
from typing import Any

import importlib
import structlog
from pptx import Presentation

from reinvention_ai_tools.storage.minio_client import build_download_url, upload_bytes
from .. import shared as cs
from ..excel_analyser import extraction as excel_extraction

logger = structlog.get_logger(__name__)
_xlrd_module: Any | None = None
try:
    _xlrd_module = importlib.import_module("xlrd")
    _HAS_XLRD = True
except ImportError:
    _HAS_XLRD = False


def normalize_chat_history(chat_history: Any) -> list[dict[str, str]]:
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


def normalize_agent_outputs(agent_outputs: Any) -> list[dict[str, Any]]:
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


def coerce_document_urls(document_urls: Any) -> list[str]:
    if document_urls is None:
        return []
    if isinstance(document_urls, str):
        return [document_urls.strip()] if document_urls.strip() else []
    if not isinstance(document_urls, list):
        return []
    return [str(url).strip() for url in document_urls if str(url).strip()]


def decode_base64(value: str) -> bytes | None:
    if not value:
        return None
    try:
        return base64.b64decode(value, validate=True)
    except Exception:
        try:
            return base64.b64decode(value)
        except Exception:
            return None


def coerce_document_uploads(document_uploads: Any) -> list[dict[str, Any]]:
    if document_uploads is None:
        return []
    raw_items = document_uploads if isinstance(document_uploads, list) else [document_uploads]
    normalized: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("filename", "")).strip()
        content_base64 = str(item.get("content_base64", "")).strip()
        if not filename or not content_base64:
            continue
        content = decode_base64(content_base64)
        if not content:
            continue
        normalized.append(
            {
                "filename": filename,
                "content": content,
                "content_type": str(item.get("content_type", "")).strip() or None,
                "source_label": str(item.get("source_label", "")).strip() or None,
            }
        )
    return normalized


def coerce_image_inputs(image_inputs: Any) -> list[dict[str, Any]]:
    if image_inputs is None:
        return []
    raw_items = image_inputs if isinstance(image_inputs, list) else [image_inputs]
    normalized: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url", "")).strip() or None
        content_base64 = str(item.get("content_base64", "")).strip()
        content = decode_base64(content_base64) if content_base64 else None
        if not url and not content:
            continue
        normalized.append(
            {
                "url": url,
                "content": content,
                "content_type": str(item.get("content_type", "")).strip() or None,
                "filename": str(item.get("filename", "")).strip() or None,
            }
        )
    return normalized


def safe_json_dumps(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=True, default=str)
    except Exception:
        return json.dumps(str(value), ensure_ascii=True)


def _extract_pptx_text(content: bytes) -> str:
    try:
        pres = Presentation(BytesIO(content))
    except Exception:
        return ""
    paragraphs: list[str] = []
    for slide in pres.slides:
        for shape in slide.shapes:
            text = str(getattr(shape, "text", "") or "").strip()
            if text:
                paragraphs.append(text)
    return "\n".join(paragraphs)


def _extract_document_evidence_from_bytes(
    *,
    content: bytes,
    filename: str,
    source_id: str,
    content_type: str | None,
    artifact_prefix: str,
    ts_suffix: str,
) -> dict[str, Any]:
    lower_name = (filename or "").lower()
    ct = (content_type or "").lower() or cs._content_type_from_filename(filename)
    structured: dict[str, Any] = {}
    raw_text = ""
    modality = "document"

    is_pdf = "pdf" in ct or lower_name.endswith(".pdf") or content[:5] == b"%PDF-"
    is_docx = "wordprocessingml.document" in ct or lower_name.endswith(".docx")
    is_doc = lower_name.endswith(".doc") or lower_name.endswith(".docs")
    is_xlsx = (
        "spreadsheetml" in ct
        or lower_name.endswith(".xlsx")
        or lower_name.endswith(".xlsm")
        or cs._looks_like_xlsx(content)
    )
    is_xls = "application/vnd.ms-excel" in ct or lower_name.endswith(".xls")
    is_csv = "csv" in ct or lower_name.endswith(".csv")
    is_markdown = "markdown" in ct or lower_name.endswith(".md")
    is_pptx = lower_name.endswith(".pptx")
    is_ppt = lower_name.endswith(".ppt")

    if is_pdf:
        text, table_rows, table_structures, image_count = cs._extract_pdf_text_and_tables(content)
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=cs._sanitize_text,
        )
        raw_text = text
        structured = {
            "tables": table_rows[:80],
            "table_structures": table_structures[:10],
            "chart_candidates": chart_candidates[:6],
            "image_count": image_count,
            "content_type": ct,
        }
        modality = "pdf"
    elif is_docx:
        text, table_rows, table_structures, image_count, image_refs, chart_refs = cs._extract_docx_text_and_tables(content)
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=cs._sanitize_text,
        )
        raw_text = text
        structured = {
            "tables": table_rows[:80],
            "table_structures": table_structures[:10],
            "chart_candidates": chart_candidates[:6],
            "image_count": image_count,
            "image_refs": image_refs[:20],
            "chart_refs": chart_refs[:20],
            "content_type": ct,
        }
        modality = "docx"
    elif is_xlsx:
        text, table_rows, table_structures, image_refs, chart_refs = excel_extraction.extract_xlsx_text_and_tables(
            content,
            sanitize_text=cs._sanitize_text,
            extract_plain_text=cs._extract_plain_text,
            logger=logger,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=cs._sanitize_text,
        )
        raw_text = text
        structured = {
            "tables": table_rows[:80],
            "table_structures": table_structures[:10],
            "chart_candidates": chart_candidates[:8],
            "image_refs": image_refs[:20],
            "chart_refs": chart_refs[:20],
            "image_count": len(image_refs),
            "content_type": ct,
        }
        modality = "xlsx"
    elif is_xls:
        text, table_rows, table_structures = excel_extraction.extract_xls_text_and_tables(
            content,
            has_xlrd=_HAS_XLRD,
            xlrd_module=_xlrd_module,
            sanitize_text=cs._sanitize_text,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=cs._sanitize_text,
        )
        raw_text = text or cs._extract_plain_text(content)
        structured = {
            "tables": table_rows[:80],
            "table_structures": table_structures[:10],
            "chart_candidates": chart_candidates[:8],
            "content_type": ct,
            "note": "" if text else "Legacy XLS parser unavailable; install xlrd for richer extraction.",
        }
        modality = "xls"
    elif is_csv:
        text, table_rows, table_structures = excel_extraction.extract_csv_text_and_tables(
            content,
            "CSV Table",
            extract_plain_text=cs._extract_plain_text,
            sanitize_text=cs._sanitize_text,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=cs._sanitize_text,
        )
        raw_text = text
        structured = {
            "tables": table_rows[:80],
            "table_structures": table_structures[:10],
            "chart_candidates": chart_candidates[:6],
            "content_type": ct,
        }
        modality = "csv"
    elif is_markdown:
        raw_text = cs._extract_plain_text(content)
        table_structures = excel_extraction.extract_markdown_table_structures(
            raw_text,
            sanitize_text=cs._sanitize_text,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=cs._sanitize_text,
        )
        structured = {
            "table_structures": table_structures[:10],
            "chart_candidates": chart_candidates[:6],
            "content_type": ct,
        }
        modality = "markdown"
    elif is_pptx:
        raw_text = _extract_pptx_text(content)
        structured = {"content_type": ct, "note": "PPTX text extracted from slide shapes."}
        modality = "pptx"
    elif is_ppt:
        raw_text = cs._extract_plain_text(content)
        structured = {"content_type": ct, "note": "Legacy PPT parsed as plain text; prefer PPTX."}
        modality = "ppt"
    elif is_doc:
        raw_text = cs._extract_plain_text(content)
        structured = {
            "content_type": ct,
            "note": "Legacy DOC/DOCS parsed as plain text. Prefer DOCX for full table/image extraction.",
        }
        modality = "doc"
    elif ct.startswith("text/") or lower_name.endswith((".txt", ".text")):
        raw_text = cs._extract_plain_text(content)
        structured = {"content_type": ct}
        modality = "text"
    elif ct.startswith("image/") or lower_name.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
        raw_text = f"Image document: {filename}"
        structured = {"content_type": ct, "image_url": filename, "image_urls": [filename]}
        modality = "image"
    else:
        if cs._looks_like_xlsx(content):
            text, table_rows, table_structures, image_refs, chart_refs = excel_extraction.extract_xlsx_text_and_tables(
                content,
                sanitize_text=cs._sanitize_text,
                extract_plain_text=cs._extract_plain_text,
                logger=logger,
            )
            chart_candidates = excel_extraction.chart_candidates_from_table_structures(
                table_structures,
                source_id=source_id,
                sanitize_text=cs._sanitize_text,
            )
            raw_text = text
            structured = {
                "tables": table_rows[:80],
                "table_structures": table_structures[:10],
                "chart_candidates": chart_candidates[:8],
                "image_refs": image_refs[:20],
                "chart_refs": chart_refs[:20],
                "image_count": len(image_refs),
                "content_type": ct,
                "note": "Detected as xlsx from content (filename had no .xlsx extension).",
            }
            modality = "xlsx"
        else:
            raw_text = cs._extract_plain_text(content)[:8000]
            structured = {
                "content_type": ct,
                "note": "Binary/unknown format parsed as best-effort text",
            }
            modality = "binary"

    if isinstance(structured, dict):
        structured.setdefault("image_urls", [])
        # Extract images from DOCX/PDF/XLSX and upload to MinIO for direct use in PPT
        if artifact_prefix and ts_suffix and modality in ("pdf", "docx", "xlsx"):
            extracted_urls = cs._extract_and_upload_images(
                content, ct, lower_name, source_id, artifact_prefix, ts_suffix
            )
            if extracted_urls:
                existing = list(structured.get("image_urls") or [])
                structured["image_urls"] = list(dict.fromkeys([*extracted_urls, *existing]))[:20]
                if not structured.get("image_url") and extracted_urls:
                    structured["image_url"] = extracted_urls[0]
        raw_image_urls = cs._extract_image_urls_from_any(structured)
        if raw_image_urls:
            merged = list(dict.fromkeys([*list(structured.get("image_urls") or []), *raw_image_urls]))
            structured["image_urls"] = merged[:20]

    return {
        "source_type": "document_upload",
        "source_id": source_id,
        "modality": modality,
        "raw_text": raw_text[:12000],
        "structured_data": structured,
        "confidence": 0.8 if raw_text else 0.5,
        "citations": [{"document_upload": filename, "source_id": source_id}],
    }


async def build_evidence_items(
    *,
    free_form_content: str,
    chat_history: list[dict[str, str]],
    agent_outputs: list[dict[str, Any]],
    document_urls: list[str],
    document_uploads: list[dict[str, Any]],
    image_inputs: list[dict[str, Any]],
    artifact_prefix: str,
    ts_suffix: str,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    evidence_items: list[dict[str, Any]] = []

    if free_form_content:
        evidence_items.append(
            {
                "source_type": "free_form_content",
                "source_id": "content_1",
                "modality": "text",
                "raw_text": free_form_content,
                "structured_data": {"origin": "params.content"},
                "confidence": 0.95,
                "citations": [{"type": "content", "source": "params.content"}],
            }
        )

    if chat_history:
        joined = "\n".join(
            [f"[Turn {item['turn']}] {item['role']}: {item['content']}" for item in chat_history]
        )
        chat_image_urls = cs._extract_image_urls_from_any(chat_history)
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
            sanitize_text=cs._sanitize_text,
        )
        payload_chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            payload_table_structures,
            source_id=str(item.get("id", "agent_output")),
            sanitize_text=cs._sanitize_text,
            max_candidates=3,
        )
        payload_image_urls = cs._extract_image_urls_from_any(payload)
        evidence_items.append(
            {
                "source_type": "agent_output",
                "source_id": str(item.get("id", "agent_output")),
                "modality": str(item.get("type", "generic")),
                "raw_text": safe_json_dumps(payload),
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
                await cs._extract_document_evidence(
                    url=url,
                    index=idx,
                    artifact_prefix=artifact_prefix,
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
        content = upload.get("content") or b""
        filename = str(upload.get("filename") or f"upload_{idx + 1}")
        source_id = f"upload_{idx + 1}"
        content_type = upload.get("content_type")
        if not content:
            continue
        try:
            evidence_items.append(
                _extract_document_evidence_from_bytes(
                    content=content,
                    filename=filename,
                    source_id=source_id,
                    content_type=content_type,
                    artifact_prefix=artifact_prefix,
                    ts_suffix=ts_suffix,
                )
            )
        except Exception as exc:
            logger.warning("document_upload_extraction_failed", filename=filename, error=str(exc))
            evidence_items.append(
                {
                    "source_type": "document_upload",
                    "source_id": source_id,
                    "modality": "document",
                    "raw_text": "",
                    "structured_data": {"error": str(exc), "filename": filename},
                    "confidence": 0.2,
                    "citations": [{"document_upload": filename, "error": str(exc)}],
                }
            )

    for idx, image in enumerate(image_inputs):
        source_id = f"image_{idx + 1}"
        url = image.get("url")
        if url:
            evidence_items.append(
                {
                    "source_type": "image_input",
                    "source_id": source_id,
                    "modality": "image",
                    "raw_text": f"Image input from URL: {url}",
                    "structured_data": {"image_url": url, "image_urls": [url]},
                    "confidence": 0.8,
                    "citations": [{"image_url": url, "source_id": source_id}],
                }
            )
            continue
        content = image.get("content")
        if not content:
            continue
        content_type = image.get("content_type") or "image/png"
        filename = image.get("filename") or f"image_{idx + 1}.png"
        upload_result = upload_bytes(
            content=content,
            filename=filename,
            prefix=f"{artifact_prefix}/images",
            bucket=os.getenv("MINIO_BUCKET"),
            content_type=content_type,
        )
        image_url = None
        if upload_result.get("stored"):
            image_url = build_download_url(upload_result["bucket"], upload_result["key"])
        evidence_items.append(
            {
                "source_type": "image_input",
                "source_id": source_id,
                "modality": "image",
                "raw_text": f"Image input uploaded as {filename}",
                "structured_data": {"image_url": image_url, "image_urls": [image_url] if image_url else []},
                "confidence": 0.8 if image_url else 0.5,
                "citations": [{"image_upload": filename, "source_id": source_id}],
            }
        )

    source_counts = {
        "content_chars": len(free_form_content),
        "chat_turns": len(chat_history),
        "agent_outputs": len(agent_outputs),
        "documents": len(document_urls),
        "uploads": len(document_uploads),
        "images": len(image_inputs),
    }
    return evidence_items, source_counts
