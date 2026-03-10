from __future__ import annotations

import os
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

import httpx
from docx import Document
from dotenv import load_dotenv

from reinvention_ai_tools.storage.minio_client import build_download_url, upload_bytes
from reinvention_ai_tools.mcp_server.tools.standard import ExecutionContext, ToolBase, ToolResult

load_dotenv()


def _load_docx_source(file_path: str):
    """Return a path (str) or a BytesIO so Document() can read the .docx."""
    if file_path.startswith(("http://", "https://")):
        response = httpx.get(file_path, timeout=30.0)
        response.raise_for_status()
        return BytesIO(response.content)
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    return str(path)


def _convert_docx_to_text(file_path: str, join_with: str = "\n") -> tuple[str, int]:
    source = _load_docx_source(file_path)
    doc = Document(source)
    paragraphs = [para.text for para in doc.paragraphs]
    return join_with.join(paragraphs), len(paragraphs)


def _output_filename(file_path: str) -> str:
    """Output filename: same as input name (or docx_extract for URL) with timestamp ddmmyyyy_hhmmss.txt."""
    ts = datetime.now(timezone.utc).strftime("%d%m%Y_%H%M%S")
    if file_path.startswith(("http://", "https://")):
        return f"docx_extract_{ts}.txt"
    stem = Path(file_path).stem
    return f"{stem}_{ts}.txt" if stem else f"docx_extract_{ts}.txt"


def _upload_text_to_minio(
    content: bytes,
    filename: str,
    tenant_id: str = "acme",
    prefix: str | None = None,
) -> dict:
    """Upload text content to MinIO at bucket / tool_name / tenant_id. Returns dict (stored, bucket, key, endpoint, provider)."""
    result = upload_bytes(
        content=content,
        filename=filename,
        prefix=prefix or f"tools.rfp.docxToText/{tenant_id}",
        bucket=os.getenv("MINIO_BUCKET"),
        content_type="text/plain; charset=utf-8",
    )
    if not result.get("stored"):
        return {"stored": False, "error": result.get("error")}
    result["provider"] = "minio"
    return result


class DocxToTextTool(ToolBase):
    """Convert a .docx file to plain text."""

    NAMESPACE: str = "tools.rfp.docxToText"
    VERSION: str = "1.0.0"
    SCHEMA_VERSION: str = "1.0.0"

    def run(self, ctx: ExecutionContext) -> ToolResult:
        params = ctx.params or {}

        file_path = params.get("file_path")
        join_with = params.get("join_with", "\n")

        if not file_path:
            raise ValueError("params.file_path is required")

        text, paragraph_count = _convert_docx_to_text(file_path, join_with=join_with)

        text_bytes = text.encode("utf-8")
        output_filename = _output_filename(file_path)

        tenant_id = ctx.tenant_id or "acme"
        artifact_prefix = f"{self.NAMESPACE}/{tenant_id}"
        temp_prefix = os.getenv("MINIO_TEMP_PREFIX")
        upload_prefix = f"{temp_prefix.strip('/')}/{tenant_id}" if temp_prefix else artifact_prefix

        storage_result = _upload_text_to_minio(
            text_bytes,
            filename=output_filename,
            tenant_id=tenant_id,
            prefix=upload_prefix,
        )

        if storage_result.get("stored"):
            location = "minio"
            output_path = f"{storage_result['bucket']}/{storage_result['key']}"
            download_url = build_download_url(
                storage_result["bucket"],
                storage_result["key"],
            )
            artifact_refs = [download_url or output_path]
            metrics = {
                "location": location,
                "filename": output_filename,
                "paragraph_count": paragraph_count,
                "text_length": len(text),
                "output_path": output_path,
                "artifact_storage_prefix": artifact_prefix,
                **{k: v for k, v in storage_result.items() if k in ("stored", "bucket", "key", "endpoint", "provider")},
            }
            bucket = storage_result.get("bucket")
            key = storage_result.get("key")
        else:
            location = "none"
            artifact_refs = []
            metrics = {
                "location": location,
                "filename": output_filename,
                "paragraph_count": paragraph_count,
                "text_length": len(text),
                "stored": False,
                "error": storage_result.get("error") or "MinIO upload failed",
            }
            bucket = None
            key = None

        # Optional: also store via artifacts service if configured
        if self.artifacts and text:
            ref = self.artifacts.store(
                content=text_bytes,
                tenant_id=ctx.tenant_id,
                classification=ctx.classification_context,
            )
            artifact_refs.append(ref)

        return ToolResult(
            tool_id=self.NAMESPACE,
            tool_version=self.VERSION,
            schema_version=self.SCHEMA_VERSION,
            artifact_refs=artifact_refs,
            lineage_record_id="",
            metrics=metrics,
            bucket=bucket,
            key=key,
        )


def create_docx_to_text_tool(
    policy=None,
    artifacts=None,
    lineage=None,
    events=None,
    budgets=None,
    redactor=None,
    artifact_persister=None,
) -> DocxToTextTool:
    return DocxToTextTool(
        policy=policy,
        artifacts=artifacts,
        lineage=lineage,
        events=events,
        budgets=budgets,
        redactor=redactor,
        artifact_persister=artifact_persister,
    )
