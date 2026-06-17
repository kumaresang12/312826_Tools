from __future__ import annotations

import asyncio
import importlib
import json
import os
import re
import zipfile
from io import BytesIO
from typing import Any

import httpx
import structlog
from docx import Document

from reinvention_ai_tools.storage.minio_client import build_download_url, get_object_bytes, upload_bytes

from .excel_analyser import extraction as excel_extraction

logger = structlog.get_logger(__name__)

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
    line = re.sub(
        r"^\[?\s*turn\s*\d+\s*\]?\s*(user|assistant|system)\s*:\s*",
        "",
        line,
        flags=re.IGNORECASE,
    )
    return line.strip()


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
        ctype_map = {
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "gif": "image/gif",
            "emf": "image/x-emf",
            "wmf": "image/x-wmf",
        }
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


_MINIO_CONSOLE_SHARE_RE = re.compile(
    r"/api/v1/download-shared-object/([A-Za-z0-9+/=_-]+)$"
)


def _resolve_minio_console_share_url(url: str) -> tuple[str, str] | None:
    """Extract (bucket, key) from a MinIO Console share URL.

    MinIO Console share URLs encode the actual presigned S3 URL as base64 in the path:
      http://host:9001/api/v1/download-shared-object/<base64(http://host:9000/bucket/key?...)>

    Returns (bucket, key) if parseable, else None.
    """
    import base64
    from urllib.parse import urlparse, unquote

    m = _MINIO_CONSOLE_SHARE_RE.search(url)
    if not m:
        return None
    encoded = m.group(1)
    padded = encoded + "=" * (4 - len(encoded) % 4) if len(encoded) % 4 else encoded
    try:
        decoded = base64.b64decode(padded).decode("utf-8", errors="replace")
    except Exception:
        try:
            decoded = base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
        except Exception:
            return None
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
        content_type = _content_type_from_filename(disposition_filename)
        lower_url = (disposition_filename or url).lower()
    else:
        # Rewrite localhost/127.0.0.1 URLs to use internal MinIO endpoint
        from urllib.parse import urlparse

        download_url = url
        minio_endpoint = os.getenv("MINIO_ENDPOINT", "")
        if minio_endpoint and ("localhost" in url or "127.0.0.1" in url):
            try:
                parsed_url = urlparse(url)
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
    elif content_type.startswith("image/") or any(
        lower_url.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp")
    ):
        raw_text = f"Image document from URL: {url}"
        structured = {"content_type": content_type, "image_url": url, "image_urls": [url]}
        modality = "image"
    else:
        if _looks_like_xlsx(content):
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
