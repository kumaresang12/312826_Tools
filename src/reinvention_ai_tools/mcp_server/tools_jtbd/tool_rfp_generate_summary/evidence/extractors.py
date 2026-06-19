"""Document format extractors: PPTX, DOCX, PDF, plain text."""
from __future__ import annotations

from io import BytesIO
from typing import Any

import structlog

from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary._text_utils import sanitize_text
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.excel_analyser import (
    extraction as excel_extraction,
)

try:
    import pdfplumber

    _HAS_PDFPLUMBER = True
except ImportError:
    _HAS_PDFPLUMBER = False

logger = structlog.get_logger(__name__)


def extract_pptx_text_and_tables(
    content: bytes,
) -> tuple[str, list[str], list[dict[str, Any]], int]:
    """Extract text, tables, and metadata from PPTX content using python-pptx."""
    try:
        from pptx import Presentation as PptxPresentation
    except ImportError:
        logger.warning("python_pptx_not_installed", msg="Install python-pptx for PPTX extraction")
        return extract_plain_text(content), [], [], 0

    try:
        pres = PptxPresentation(BytesIO(content))
    except Exception as exc:
        logger.warning("pptx_parse_failed", error=str(exc))
        return extract_plain_text(content)[:8000], [], [], 0

    paragraphs: list[str] = []
    table_rows: list[str] = []
    table_structures: list[dict[str, Any]] = []
    image_count = 0
    table_idx = 0

    for slide_num, slide in enumerate(pres.slides, 1):
        slide_texts: list[str] = []
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text and shape.text.strip():
                slide_texts.append(shape.text.strip())

            if shape.has_table:
                table_idx += 1
                raw_rows: list[list[str]] = []
                for row_idx, row in enumerate(shape.table.rows):
                    cells = [cell.text.strip() for cell in row.cells]
                    raw_rows.append(cells)
                    if any(cells):
                        table_rows.append(f"Slide {slide_num} Table {table_idx}, Row {row_idx + 1}: " + " | ".join(cells))
                table_struct = excel_extraction.extract_table_structures_from_rows(
                    raw_rows,
                    f"Slide {slide_num} Table {table_idx}",
                    sanitize_text=sanitize_text,
                )
                if table_struct:
                    table_structures.append(table_struct)

            if shape.shape_type and str(shape.shape_type) == "PICTURE (13)":
                image_count += 1

        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes_text = slide.notes_slide.notes_text_frame.text.strip()
            if notes_text:
                slide_texts.append(f"[Notes: {notes_text}]")

        if slide_texts:
            paragraphs.append(f"--- Slide {slide_num} ---")
            paragraphs.extend(slide_texts)

    return "\n".join(paragraphs), table_rows, table_structures, image_count


def extract_docx_text_and_tables(
    content: bytes,
) -> tuple[str, list[str], list[dict[str, Any]], int, list[str], list[str]]:
    """Extract text, tables, images, and chart refs from DOCX content."""
    from docx import Document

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
            sanitize_text=sanitize_text,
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


def extract_pdf_text_and_tables(content: bytes) -> tuple[str, list[str], list[dict[str, Any]], int]:
    """Extract text and tables from PDF content using pdfplumber."""
    if not _HAS_PDFPLUMBER:
        logger.warning("pdfplumber_not_installed", msg="Install pdfplumber for PDF extraction")
        return extract_plain_text(content), [], [], 0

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
                        sanitize_text=sanitize_text,
                    )
                    if table_struct:
                        table_structures.append(table_struct)
                image_count += len(page.images or [])
    except Exception as exc:
        logger.warning("pdf_extraction_partial_failure", error=str(exc))

    return "\n\n".join(paragraphs), table_rows, table_structures, image_count


def extract_plain_text(content: bytes) -> str:
    """Decode bytes to text trying multiple encodings."""
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            text = content.decode(encoding)
            if text:
                return text
        except Exception:
            continue
    return ""
