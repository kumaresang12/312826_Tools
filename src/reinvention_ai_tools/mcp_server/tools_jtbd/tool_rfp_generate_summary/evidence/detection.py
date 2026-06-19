"""Detection helpers for identifying document types from content bytes."""
from __future__ import annotations

import re
import zipfile
from io import BytesIO


def looks_like_xlsx(content: bytes) -> bool:
    """Detect xlsx from content (ZIP with xl/workbook.xml or xl/workbook.bin). For proxy URLs without .xlsx extension."""
    if len(content) < 22 or content[:2] != b"PK":
        return False
    try:
        with zipfile.ZipFile(BytesIO(content), "r") as zf:
            names = zf.namelist()
            # Require Excel-specific paths — [Content_Types].xml alone is insufficient
            # as it exists in ALL OOXML formats (docx, pptx, xlsx)
            return "xl/workbook.xml" in names or "xl/workbook.bin" in names
    except Exception:
        return False


def looks_like_pptx(content: bytes) -> bool:
    """Detect pptx from content (ZIP with ppt/presentation.xml). For proxy URLs without .pptx extension."""
    if len(content) < 22 or content[:2] != b"PK":
        return False
    try:
        with zipfile.ZipFile(BytesIO(content), "r") as zf:
            names = zf.namelist()
            return "ppt/presentation.xml" in names
    except Exception:
        return False


def filename_from_content_disposition(header: str) -> str | None:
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


def parse_minio_path(url_or_path: str) -> tuple[str, str] | None:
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


def content_type_from_filename(filename: str) -> str:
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
    if ext in ("pptx", "potx"):
        return "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    if ext == "ppt":
        return "application/vnd.ms-powerpoint"
    if ext == "csv":
        return "text/csv"
    if ext == "md":
        return "text/markdown"
    return "application/octet-stream"
