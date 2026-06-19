"""Image extraction and upload helpers for document evidence processing."""
from __future__ import annotations

import os
import zipfile
from io import BytesIO
from typing import Any

import structlog

from reinvention_ai_tools.storage.minio_client import build_download_url, upload_bytes

try:
    import pdfplumber

    _HAS_PDFPLUMBER = True
except ImportError:
    _HAS_PDFPLUMBER = False

logger = structlog.get_logger(__name__)


def extract_images_from_docx(content: bytes) -> list[tuple[bytes, str]]:
    """Extract image bytes and inferred content-type from DOCX. Returns [(bytes, ext), ...]."""
    result: list[tuple[bytes, str]] = []
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            for name in archive.namelist():
                if name.startswith("word/media/") and "/" not in name.replace("word/media/", ""):
                    ext = name.split(".")[-1].lower() if "." in name else "png"
                    if ext not in ("png", "jpg", "jpeg", "gif", "emf", "wmf"):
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


def extract_images_from_pdf(content: bytes) -> list[tuple[bytes, str]]:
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


def extract_images_from_xlsx(content: bytes) -> list[tuple[bytes, str]]:
    """Extract image bytes from XLSX (xl/media/*). Returns [(bytes, ext), ...]."""
    result: list[tuple[bytes, str]] = []
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            for name in archive.namelist():
                if name.startswith("xl/media/") and "/" not in name.replace("xl/media/", ""):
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


def extract_and_upload_images(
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
        image_tuples = extract_images_from_docx(content)
    elif "pdf" in content_type or lower_url.endswith(".pdf") or content[:5] == b"%PDF-":
        image_tuples = extract_images_from_pdf(content)
    elif "spreadsheetml" in content_type or lower_url.endswith(".xlsx"):
        image_tuples = extract_images_from_xlsx(content)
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
