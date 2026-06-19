"""Main async document evidence extractor — downloads, detects type, and extracts content."""
from __future__ import annotations

import asyncio
import base64
import os
import re
from typing import Any
from urllib.parse import urlparse, unquote

import httpx
import structlog

from reinvention_ai_tools.storage.minio_client import get_object_bytes
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary._text_utils import (
    extract_image_urls_from_any,
    is_image_url,
    sanitize_text,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.excel_analyser import (
    extraction as excel_extraction,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.evidence.detection import (
    content_type_from_filename,
    filename_from_content_disposition,
    looks_like_pptx,
    looks_like_xlsx,
    parse_minio_path,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.evidence.extractors import (
    extract_docx_text_and_tables,
    extract_pdf_text_and_tables,
    extract_plain_text,
    extract_pptx_text_and_tables,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.evidence.images import (
    extract_and_upload_images,
)

logger = structlog.get_logger(__name__)


_MINIO_CONSOLE_SHARE_RE = re.compile(
    r"/api/v1/download-shared-object/([A-Za-z0-9+/=_-]+)$"
)


def _resolve_minio_console_share_url(url: str) -> tuple[str, str] | None:
    """Extract (bucket, key) from a MinIO Console share URL.

    MinIO Console share URLs encode the actual presigned S3 URL as base64 in the path:
      http://host:9001/api/v1/download-shared-object/<base64(http://host:9000/bucket/key?...)>

    Returns (bucket, key) if parseable, else None.
    """
    m = _MINIO_CONSOLE_SHARE_RE.search(url)
    if not m:
        return None
    encoded = m.group(1)
    # Handle URL-safe base64
    padded = encoded + "=" * (4 - len(encoded) % 4) if len(encoded) % 4 else encoded
    try:
        decoded = base64.b64decode(padded).decode("utf-8", errors="replace")
    except Exception:
        try:
            decoded = base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
        except Exception:
            return None
    # decoded should be like: http://host:9000/bucket/key?X-Amz-...
    try:
        parsed = urlparse(decoded)
        path = unquote(parsed.path).lstrip("/")
        parts = path.split("/", 1)
        if len(parts) >= 2 and parts[0] and parts[1]:
            bucket = parts[0]
            key = parts[1].split("?")[0]
            return (bucket, key)
    except Exception:
        pass
    return None


async def extract_document_evidence(
    *,
    url: str,
    index: int,
    artifact_prefix: str = "",
    ts_suffix: str = "",
) -> dict[str, Any]:
    """Download a document from URL or MinIO path, detect its type, and extract structured evidence."""
    content: bytes
    content_type: str
    content_disposition: str = ""
    disposition_filename: str | None = None
    lower_url: str = url.lower()

    # Try to resolve MinIO Console share URLs (base64-encoded presigned URLs)
    minio_path = parse_minio_path(url)
    if minio_path is None:
        console_path = _resolve_minio_console_share_url(url)
        if console_path is not None:
            minio_path = console_path
            logger.info("resolved_minio_console_share_url", bucket=console_path[0], key=console_path[1])

    if minio_path is not None:
        bucket, key = minio_path
        content = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: get_object_bytes(bucket, key),
        )
        if not content:
            raise ValueError(f"MinIO download failed or empty: {bucket}/{key}")
        disposition_filename = key.split("/")[-1].split("?")[0] or "download"
        content_type = content_type_from_filename(disposition_filename)
        lower_url = (disposition_filename or url).lower()
    else:
        # Rewrite localhost/127.0.0.1 URLs to use internal MinIO endpoint
        download_url = url
        minio_endpoint = os.getenv("MINIO_ENDPOINT", "")
        if minio_endpoint and ("localhost" in url or "127.0.0.1" in url):
            try:
                parsed_url = urlparse(url)
                # Replace host:port with internal MinIO endpoint
                if parsed_url.port in (9000, 9001):
                    download_url = url.replace(
                        f"{parsed_url.hostname}:{parsed_url.port}",
                        minio_endpoint,
                    )
                    logger.info("rewrote_localhost_url_to_internal", original_host=parsed_url.hostname, new_endpoint=minio_endpoint)
            except Exception:
                pass

        timeout = float(os.getenv("CORRELATED_SUMMARY_DOC_TIMEOUT_SECONDS", "30"))
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(download_url)
            response.raise_for_status()
            content = response.content
            content_type = str(response.headers.get("content-type", "")).lower()
            content_disposition = str(response.headers.get("content-disposition", "")).strip()
        disposition_filename = filename_from_content_disposition(content_disposition)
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
    is_pptx = (
        "presentationml" in content_type
        or "ms-powerpoint" in content_type
        or lower_url.endswith(".pptx")
        or lower_url.endswith(".potx")
        or lower_url.endswith(".ppt")
        or disposition_lower.endswith(".pptx")
        or disposition_lower.endswith(".potx")
        or disposition_lower.endswith(".ppt")
        or looks_like_pptx(content)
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
        or looks_like_xlsx(content)
    )
    is_xls = (
        "application/vnd.ms-excel" in content_type
        or lower_url.endswith(".xls")
        or disposition_lower.endswith(".xls")
    )
    is_csv = "csv" in content_type or lower_url.endswith(".csv")
    is_markdown = "markdown" in content_type or lower_url.endswith(".md")

    # Lazy imports for optional modules
    import importlib
    _xlrd_module: Any | None = None
    _HAS_XLRD = False
    try:
        _xlrd_module = importlib.import_module("xlrd")
        _HAS_XLRD = True
    except ImportError:
        pass

    if is_pdf:
        text, table_rows, table_structures, image_count = extract_pdf_text_and_tables(content)
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=sanitize_text,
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
    elif is_pptx:
        text, table_rows, table_structures, image_count = extract_pptx_text_and_tables(content)
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=sanitize_text,
        )
        raw_text = text
        structured = {
            "tables": table_rows[:200],
            "table_structures": table_structures[:40],
            "chart_candidates": chart_candidates[:6],
            "image_count": image_count,
            "content_type": content_type,
        }
        modality = "pptx"
    elif is_docx:
        text, table_rows, table_structures, image_count, image_refs, chart_refs = extract_docx_text_and_tables(content)
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=sanitize_text,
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
            sanitize_text=sanitize_text,
            extract_plain_text=extract_plain_text,
            logger=logger,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=sanitize_text,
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
            sanitize_text=sanitize_text,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=sanitize_text,
        )
        raw_text = text or extract_plain_text(content)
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
            extract_plain_text=extract_plain_text,
            sanitize_text=sanitize_text,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=sanitize_text,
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
        raw_text = extract_plain_text(content)
        table_structures = excel_extraction.extract_markdown_table_structures(
            raw_text,
            sanitize_text=sanitize_text,
        )
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structures,
            source_id=source_id,
            sanitize_text=sanitize_text,
        )
        structured = {
            "table_structures": table_structures[:20],
            "chart_candidates": chart_candidates[:6],
            "content_type": content_type,
        }
        modality = "markdown"
    elif is_doc:
        raw_text = extract_plain_text(content)
        structured = {
            "content_type": content_type,
            "note": "Legacy DOC/DOCS parsed as plain text. Prefer DOCX for full table/image extraction.",
        }
        modality = "doc"
    elif content_type.startswith("text/") or any(lower_url.endswith(ext) for ext in (".txt", ".text")):
        raw_text = extract_plain_text(content)
        structured = {"content_type": content_type}
        modality = "text"
    elif content_type.startswith("image/") or any(lower_url.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp")):
        raw_text = f"Image document from URL: {url}"
        structured = {"content_type": content_type, "image_url": url, "image_urls": [url]}
        modality = "image"
    else:
        if looks_like_pptx(content):
            text, table_rows, table_structures, image_count = extract_pptx_text_and_tables(content)
            chart_candidates = excel_extraction.chart_candidates_from_table_structures(
                table_structures,
                source_id=source_id,
                sanitize_text=sanitize_text,
            )
            raw_text = text
            structured = {
                "tables": table_rows[:200],
                "table_structures": table_structures[:40],
                "chart_candidates": chart_candidates[:6],
                "image_count": image_count,
                "content_type": content_type,
                "note": "Detected as pptx from content (proxy URL had no .pptx extension).",
            }
            modality = "pptx"
            logger.info("pptx_detected_from_content", url=url[:120], content_type=content_type)
        elif looks_like_xlsx(content):
            text, table_rows, table_structures, image_refs, chart_refs = excel_extraction.extract_xlsx_text_and_tables(
                content,
                sanitize_text=sanitize_text,
                extract_plain_text=extract_plain_text,
                logger=logger,
            )
            chart_candidates = excel_extraction.chart_candidates_from_table_structures(
                table_structures,
                source_id=source_id,
                sanitize_text=sanitize_text,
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
            raw_text = extract_plain_text(content)[:8000]
            structured = {
                "content_type": content_type,
                "note": "Binary/unknown format parsed as best-effort text",
            }
            modality = "binary"

    if isinstance(structured, dict):
        structured.setdefault("image_urls", [])
        if is_image_url(url):
            structured["image_url"] = url
            structured["image_urls"] = [url] + list(structured.get("image_urls") or [])
        # Excel analysis via excel_analyser (uses repo .env / env vars for Azure OpenAI).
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
        # Extract images from DOCX/PDF/XLSX/PPTX and upload to MinIO for direct use in PPT
        if artifact_prefix and ts_suffix and modality in ("pdf", "docx", "xlsx", "pptx"):
            extracted_urls = extract_and_upload_images(
                content, content_type, lower_url, source_id, artifact_prefix, ts_suffix
            )
            if extracted_urls:
                existing = list(structured.get("image_urls") or [])
                structured["image_urls"] = list(dict.fromkeys([*extracted_urls, *existing]))[:20]
                if not structured.get("image_url") and extracted_urls:
                    structured["image_url"] = extracted_urls[0]
        raw_image_urls = extract_image_urls_from_any(structured)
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
