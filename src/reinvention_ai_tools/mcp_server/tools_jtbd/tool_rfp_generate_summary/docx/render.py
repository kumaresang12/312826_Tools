from __future__ import annotations

import logging
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor

logger = logging.getLogger(__name__)

_DEFAULT_PRIMARY = RGBColor(62, 29, 126)
_DEFAULT_ACCENT = RGBColor(98, 39, 214)
_DEFAULT_DARK = RGBColor(33, 33, 33)
_WHITE = RGBColor(255, 255, 255)
_LIGHT_BG = RGBColor(244, 241, 252)
_ALT_ROW_BG = RGBColor(234, 226, 247)


def _resolve_palette(palette_id: str | None) -> dict[str, RGBColor]:
    palette = {
        "primary": _DEFAULT_PRIMARY,
        "accent": _DEFAULT_ACCENT,
        "dark": _DEFAULT_DARK,
    }
    if not palette_id:
        return palette
    try:
        from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.ppt.palettes import (
            get_palette,
            hex_to_rgb,
        )

        pal = get_palette(palette_id)
        if pal:
            if hasattr(pal, "primary") and pal.primary:
                r, g, b = hex_to_rgb(pal.primary)
                palette["primary"] = RGBColor(r, g, b)
            if hasattr(pal, "accent") and pal.accent:
                r, g, b = hex_to_rgb(pal.accent)
                palette["accent"] = RGBColor(r, g, b)
    except Exception:
        logger.debug("palette module unavailable, using defaults", exc_info=True)
    return palette


def _load_document(template_path: str | None) -> Document:
    if template_path:
        path = Path(template_path)
        if path.exists():
            return Document(str(path))
    return Document()


def _set_cell_shading(cell, color: RGBColor) -> None:
    """Apply background shading to a table cell via XML (python-docx has no direct API)."""
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), f"{color}")
    shading.set(qn("w:val"), "clear")
    cell._tc.get_or_add_tcPr().append(shading)


def _add_horizontal_rule(document: Document) -> None:
    """Insert a thin horizontal line via a bottom-border paragraph."""
    p = document.add_paragraph()
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "999999")
    pBdr.append(bottom)
    pPr.append(pBdr)


def _apply_body_style(paragraph, *, font_size: int = 11) -> None:
    fmt = paragraph.paragraph_format
    fmt.space_after = Pt(4)
    fmt.line_spacing = 1.15
    for run in paragraph.runs:
        run.font.size = Pt(font_size)


def _add_page_numbers(document: Document) -> None:
    """Add 'Page X' to the default footer of each section."""
    for section in document.sections:
        footer = section.footer
        footer.is_linked_to_previous = False
        p = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run("Page ")
        run.font.size = Pt(8)
        run.font.color.rgb = RGBColor(128, 128, 128)

        fld_char_begin = OxmlElement("w:fldChar")
        fld_char_begin.set(qn("w:fldCharType"), "begin")
        run_elem = run._r
        run_elem.append(fld_char_begin)

        instr_run = OxmlElement("w:r")
        instr_text = OxmlElement("w:instrText")
        instr_text.set(qn("xml:space"), "preserve")
        instr_text.text = " PAGE "
        instr_run.append(instr_text)
        run_elem.addnext(instr_run)

        fld_char_end = OxmlElement("w:fldChar")
        fld_char_end.set(qn("w:fldCharType"), "end")
        end_run = OxmlElement("w:r")
        end_run.append(fld_char_end)
        instr_run.addnext(end_run)


def _add_title_page(
    document: Document,
    title: str,
    client_name: str,
    prepared_by: str,
    palette: dict[str, RGBColor],
) -> None:
    # Spacer for vertical centering
    p_spacer = document.add_paragraph()
    p_spacer.paragraph_format.space_before = Pt(48)

    # Horizontal rule above title
    _add_horizontal_rule(document)

    p_title = document.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_before = Pt(36)
    p_title.paragraph_format.space_after = Pt(12)
    run = p_title.add_run(title)
    run.bold = True
    run.font.size = Pt(28)
    run.font.color.rgb = palette["primary"]

    # Horizontal rule below title
    _add_horizontal_rule(document)

    if client_name:
        p_client = document.add_paragraph()
        p_client.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_client.paragraph_format.space_before = Pt(18)
        p_client.paragraph_format.space_after = Pt(12)
        cr = p_client.add_run(f"Prepared for: {client_name}")
        cr.font.size = Pt(16)
        cr.font.color.rgb = palette["dark"]

    p_meta = document.add_paragraph()
    p_meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_meta.paragraph_format.space_after = Pt(6)
    date_str = datetime.now(tz=timezone.utc).strftime("%B %d, %Y")
    mr = p_meta.add_run(f"Prepared by: {prepared_by}  |  Date: {date_str}")
    mr.font.size = Pt(11)
    mr.font.color.rgb = RGBColor(80, 80, 80)

    # Confidentiality notice
    p_conf = document.add_paragraph()
    p_conf.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_conf.paragraph_format.space_before = Pt(36)
    conf_run = p_conf.add_run("CONFIDENTIAL")
    conf_run.bold = True
    conf_run.font.size = Pt(10)
    conf_run.font.color.rgb = RGBColor(160, 40, 40)

    p_notice = document.add_paragraph()
    p_notice.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_notice.paragraph_format.space_after = Pt(6)
    notice_run = p_notice.add_run(
        "This document contains proprietary information and is intended solely for the named recipient(s)."
    )
    notice_run.font.size = Pt(9)
    notice_run.font.italic = True
    notice_run.font.color.rgb = RGBColor(120, 120, 120)

    document.add_page_break()


def _add_toc_placeholder(document: Document, palette: dict[str, RGBColor], slides: list[dict]) -> None:
    # Use a styled paragraph (NOT a heading) so it won't appear inside the TOC itself
    p_title = document.add_paragraph()
    p_title.paragraph_format.space_before = Pt(12)
    p_title.paragraph_format.space_after = Pt(18)
    title_run = p_title.add_run("Table of Contents")
    title_run.bold = True
    title_run.font.size = Pt(20)
    title_run.font.color.rgb = palette["primary"]

    # Build a static TOC from section headers in the payload
    toc_entries: list[tuple[str, int]] = []  # (title, level)
    for slide in slides:
        if not isinstance(slide, dict):
            continue
        # Support both document-native sections (title/type) and legacy ppt_payload (header/type)
        header = str(slide.get("title") or slide.get("header") or "").strip()
        if not header:
            continue
        # Skip TOC entries themselves
        h_lower = header.lower()
        if h_lower in {"table of contents", "contents", "agenda"} or "table of contents" in h_lower:
            continue
        slide_type = str(slide.get("type", "")).strip().lower()
        if slide_type in ("partition", "section"):
            toc_entries.append((header, 1))
        else:
            toc_entries.append((header, 2))

    if toc_entries:
        for entry_text, level in toc_entries:
            p = document.add_paragraph()
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(2)
            if level == 1:
                p.paragraph_format.left_indent = Cm(0)
                run = p.add_run(entry_text)
                run.bold = True
                run.font.size = Pt(13)
                run.font.color.rgb = palette["primary"]
            else:
                p.paragraph_format.left_indent = Cm(1.0)
                run = p.add_run(entry_text)
                run.font.size = Pt(11)
                run.font.color.rgb = RGBColor(60, 60, 60)
    else:
        # Fallback: Word TOC field code (requires manual update)
        paragraph = document.add_paragraph()
        run_begin = paragraph.add_run()
        fldChar_begin = OxmlElement("w:fldChar")
        fldChar_begin.set(qn("w:fldCharType"), "begin")
        run_begin._r.append(fldChar_begin)

        run_instr = paragraph.add_run()
        instrText = OxmlElement("w:instrText")
        instrText.set(qn("xml:space"), "preserve")
        instrText.text = ' TOC \\o "1-2" \\h \\z \\u '
        run_instr._r.append(instrText)

        run_sep = paragraph.add_run()
        fldChar_separate = OxmlElement("w:fldChar")
        fldChar_separate.set(qn("w:fldCharType"), "separate")
        run_sep._r.append(fldChar_separate)

        placeholder_run = paragraph.add_run(
            "Update this field to generate Table of Contents (Ctrl+A, then F9)"
        )
        placeholder_run.font.size = Pt(11)
        placeholder_run.font.italic = True
        placeholder_run.font.color.rgb = RGBColor(128, 128, 128)

        run_end = paragraph.add_run()
        fldChar_end = OxmlElement("w:fldChar")
        fldChar_end.set(qn("w:fldCharType"), "end")
        run_end._r.append(fldChar_end)

    document.add_page_break()


def _add_section_heading(
    document: Document,
    text: str,
    palette: dict[str, RGBColor],
    *,
    sanitize_header: Callable[[Any], str],
) -> None:
    _add_horizontal_rule(document)
    heading = document.add_heading(sanitize_header(text), level=1)
    for run in heading.runs:
        run.font.color.rgb = palette["primary"]
        run.font.size = Pt(20)
        run.bold = True


def _add_bullet_section(
    document: Document,
    header: str,
    bullets: list[str],
    palette: dict[str, RGBColor],
    *,
    sanitize_header: Callable[[Any], str],
) -> None:
    heading = document.add_heading(sanitize_header(header), level=2)
    for run in heading.runs:
        run.font.size = Pt(16)
        run.bold = True

    has_inferred = False
    for bullet in bullets:
        text = str(bullet or "").strip()
        if not text:
            continue
        processed, is_inferred = _process_inferred_text(text)
        if is_inferred:
            has_inferred = True
        p = document.add_paragraph(processed, style="List Bullet")
        _apply_body_style(p)

    if has_inferred:
        p_note = document.add_paragraph()
        p_note.paragraph_format.space_before = Pt(4)
        run = p_note.add_run(_INFERRED_FOOTNOTE)
        run.font.size = Pt(8)
        run.font.italic = True
        run.font.color.rgb = RGBColor(128, 128, 128)


def _add_two_column_section(
    document: Document,
    header: str,
    columns: list[dict[str, Any]],
    palette: dict[str, RGBColor],
    *,
    sanitize_header: Callable[[Any], str],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
) -> None:
    heading = document.add_heading(sanitize_header(header), level=2)
    for run in heading.runs:
        run.font.size = Pt(16)
        run.bold = True

    valid_cols = [c for c in columns if isinstance(c, dict)]
    if not valid_cols:
        return
    num_cols = len(valid_cols)

    table = document.add_table(rows=1, cols=num_cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = True

    for idx, col in enumerate(valid_cols):
        col_header = str(col.get("col_header") or col.get("title") or f"Column {idx + 1}").strip()
        cell = table.rows[0].cells[idx]
        cell.text = ""
        p_header = cell.paragraphs[0]
        run = p_header.add_run(col_header)
        run.bold = True
        run.font.size = Pt(12)
        run.font.color.rgb = palette["primary"]

        col_bullets = coerce_clean_list(col.get("bullets"), 20, 500)
        for b in col_bullets:
            bp = cell.add_paragraph(str(b).strip())
            bp.style = document.styles["List Bullet"]
            _apply_body_style(bp)

    for cell in table.rows[0].cells:
        _remove_cell_borders(cell)


def _remove_cell_borders(cell) -> None:
    tc = cell._tc
    tcPr = tc.get_or_add_tcPr()
    tcBorders = OxmlElement("w:tcBorders")
    for edge in ("top", "left", "bottom", "right"):
        element = OxmlElement(f"w:{edge}")
        element.set(qn("w:val"), "none")
        element.set(qn("w:sz"), "0")
        element.set(qn("w:space"), "0")
        element.set(qn("w:color"), "auto")
        tcBorders.append(element)
    tcPr.append(tcBorders)


def _add_table_section(
    document: Document,
    header: str,
    headers: list[str],
    rows: list[list[str]],
    palette: dict[str, RGBColor],
    *,
    sanitize_header: Callable[[Any], str],
    sanitize_text: Callable[[Any, int], str],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
) -> None:
    heading = document.add_heading(sanitize_header(header), level=2)
    for run in heading.runs:
        run.font.size = Pt(16)
        run.bold = True

    clean_headers = coerce_clean_list(headers, 8, 64)
    clean_rows: list[list[str]] = []
    for row in rows[:50]:
        if not isinstance(row, list):
            continue
        clean_rows.append([sanitize_text(c, 200) for c in row[:8]])

    if not clean_headers and clean_rows:
        clean_headers = [f"Column {i + 1}" for i in range(len(clean_rows[0]))]
    if not clean_headers:
        p = document.add_paragraph("No table data available.")
        _apply_body_style(p)
        return

    col_count = min(len(clean_headers), 8)
    table = document.add_table(rows=1 + len(clean_rows), cols=col_count)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = True

    for c in range(col_count):
        cell = table.rows[0].cells[c]
        cell.text = clean_headers[c] if c < len(clean_headers) else ""
        _set_cell_shading(cell, palette["accent"])
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for run in p.runs:
            run.bold = True
            run.font.size = Pt(10)
            run.font.color.rgb = _WHITE

    for r_idx, row in enumerate(clean_rows):
        bg = _LIGHT_BG if r_idx % 2 == 0 else _ALT_ROW_BG
        for c in range(col_count):
            cell = table.rows[r_idx + 1].cells[c]
            cell.text = row[c] if c < len(row) else ""
            _set_cell_shading(cell, bg)
            p = cell.paragraphs[0]
            for run in p.runs:
                run.font.size = Pt(10)


def _add_chart_section(
    document: Document,
    header: str,
    chart_type: str,
    chart_data: dict[str, Any],
    palette: dict[str, RGBColor],
    *,
    sanitize_header: Callable[[Any], str],
    sanitize_text: Callable[[Any, int], str],
) -> None:
    heading = document.add_heading(sanitize_header(header), level=2)
    for run in heading.runs:
        run.font.size = Pt(16)
        run.bold = True

    categories = chart_data.get("categories") if isinstance(chart_data.get("categories"), list) else []
    series = chart_data.get("series") if isinstance(chart_data.get("series"), list) else []

    p_note = document.add_paragraph()
    nr = p_note.add_run(f"[Chart: {chart_type or 'bar'} — see original presentation for visual rendering]")
    nr.font.italic = True
    nr.font.size = Pt(10)
    nr.font.color.rgb = RGBColor(128, 128, 128)

    if categories and series:
        cat_labels = [sanitize_text(c, 40) for c in categories[:15]]
        table = document.add_table(rows=1 + len(cat_labels), cols=1 + len(series))
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = True

        table.rows[0].cells[0].text = "Category"
        _set_cell_shading(table.rows[0].cells[0], palette["accent"])
        for run in table.rows[0].cells[0].paragraphs[0].runs:
            run.bold = True
            run.font.color.rgb = _WHITE
            run.font.size = Pt(10)

        for s_idx, ser in enumerate(series[:5]):
            if not isinstance(ser, dict):
                continue
            name = sanitize_text(ser.get("name", "Series"), 36)
            cell = table.rows[0].cells[s_idx + 1]
            cell.text = name
            _set_cell_shading(cell, palette["accent"])
            for run in cell.paragraphs[0].runs:
                run.bold = True
                run.font.color.rgb = _WHITE
                run.font.size = Pt(10)

        for c_idx, cat in enumerate(cat_labels):
            bg = _LIGHT_BG if c_idx % 2 == 0 else _ALT_ROW_BG
            row = table.rows[c_idx + 1]
            row.cells[0].text = cat
            _set_cell_shading(row.cells[0], bg)
            for s_idx, ser in enumerate(series[:5]):
                if not isinstance(ser, dict):
                    continue
                vals = ser.get("values", [])
                val_text = str(vals[c_idx]) if c_idx < len(vals) else ""
                row.cells[s_idx + 1].text = val_text
                _set_cell_shading(row.cells[s_idx + 1], bg)


def _add_smartart_section(
    document: Document,
    header: str,
    items: list[str],
    palette: dict[str, RGBColor],
    *,
    sanitize_header: Callable[[Any], str],
) -> None:
    heading = document.add_heading(sanitize_header(header), level=2)
    for run in heading.runs:
        run.font.size = Pt(16)
        run.bold = True

    for idx, item in enumerate(items, 1):
        text = str(item or "").strip()
        if not text:
            continue
        p = document.add_paragraph(f"{idx}. {text}")
        _apply_body_style(p)


def _add_closing_section(
    document: Document,
    text: str,
    palette: dict[str, RGBColor],
    *,
    sanitize_header: Callable[[Any], str],
) -> None:
    clean_text = sanitize_header(text)
    # Skip closing section entirely if it's just a generic heading with no real content
    generic_closings = {
        "thank you", "closing", "closing remarks", "end",
        "closing statement", "conclusion", "next steps",
    }
    if clean_text.lower().strip() in generic_closings:
        return
    _add_horizontal_rule(document)
    p = document.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(36)
    run = p.add_run(clean_text)
    run.bold = True
    run.font.size = Pt(20)
    run.font.color.rgb = palette["primary"]


_INFERRED_TAG = "<inferred>"
_INFERRED_FOOTNOTE = "* Indicates information inferred from provided data."


def _process_inferred_text(text: str) -> tuple[str, bool]:
    """Replace <inferred> tags with '* ' prefix. Returns (processed_text, had_inferred)."""
    if not text:
        return text, False
    lower = text.lower()
    idx = lower.find(_INFERRED_TAG)
    if idx == -1:
        return text, False
    processed = (text[:idx] + "* " + text[idx + len(_INFERRED_TAG):]).strip()
    return processed, True


def _add_prose_section(
    document: Document,
    header: str,
    body_text: str,
    bullets: list[str],
    palette: dict[str, RGBColor],
    *,
    sanitize_header: Callable[[Any], str],
) -> None:
    """Add a document section with prose body text and optional bullet points."""
    heading = document.add_heading(sanitize_header(header), level=2)
    for run in heading.runs:
        run.font.size = Pt(16)
        run.bold = True

    has_inferred = False

    # Render body text as proper paragraphs
    if body_text:
        paragraphs = [p.strip() for p in body_text.split("\n") if p.strip()]
        for para_text in paragraphs:
            processed, is_inferred = _process_inferred_text(para_text)
            if is_inferred:
                has_inferred = True
            p = document.add_paragraph(processed)
            _apply_body_style(p)

    # Render optional bullets below the prose
    for bullet in bullets:
        text = str(bullet or "").strip()
        if not text:
            continue
        processed, is_inferred = _process_inferred_text(text)
        if is_inferred:
            has_inferred = True
        p = document.add_paragraph(processed, style="List Bullet")
        _apply_body_style(p)

    # Add footnote if any inferred content was present
    if has_inferred:
        p_note = document.add_paragraph()
        p_note.paragraph_format.space_before = Pt(4)
        run = p_note.add_run(_INFERRED_FOOTNOTE)
        run.font.size = Pt(8)
        run.font.italic = True
        run.font.color.rgb = RGBColor(128, 128, 128)


def _is_toc_header(header: str) -> bool:
    """Check if a header represents a Table of Contents."""
    h = str(header or "").strip().lower()
    return h in {"table of contents", "contents", "agenda"} or "table of contents" in h


def _render_docx_sections(
    document: Document,
    sections: list[dict[str, Any]],
    palette: dict[str, RGBColor],
    *,
    sanitize_text: Callable[[Any, int], str],
    sanitize_header: Callable[[Any], str],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
) -> int:
    """Render document-native sections (from DOCX blueprint). Returns section count."""
    section_count = 0

    for section in sections:
        if not isinstance(section, dict):
            continue
        sec_type = str(section.get("type", "heading")).strip().lower()
        title = str(section.get("title") or "").strip()
        if not title:
            continue

        # Skip TOC sections — renderer generates TOC automatically
        if _is_toc_header(title):
            continue

        body_text = str(section.get("body_text") or "").strip()
        bullets_raw = section.get("bullets", [])
        if isinstance(bullets_raw, str):
            bullets_raw = [ln for ln in bullets_raw.splitlines() if ln.strip()]
        elif not isinstance(bullets_raw, list):
            bullets_raw = []
        bullets = [str(b).strip() for b in bullets_raw if str(b or "").strip()]

        # Skip sections with no content at all
        if not body_text and not bullets and sec_type not in ("table", "chart", "two_column"):
            continue

        if sec_type == "heading":
            _add_prose_section(
                document, title, body_text, bullets, palette,
                sanitize_header=sanitize_header,
            )
            section_count += 1

        elif sec_type == "two_column":
            columns = section.get("columns", [])
            if isinstance(columns, list) and columns:
                _add_two_column_section(
                    document, title,
                    columns, palette,
                    sanitize_header=sanitize_header,
                    coerce_clean_list=coerce_clean_list,
                )
                if body_text:
                    p = document.add_paragraph(body_text)
                    _apply_body_style(p)
            else:
                # Fallback: render as prose if no columns
                _add_prose_section(
                    document, title, body_text, bullets, palette,
                    sanitize_header=sanitize_header,
                )
            section_count += 1

        elif sec_type == "table":
            tbl = section.get("table") or {}
            headers_in = tbl.get("headers", [])
            rows_in = tbl.get("rows", [])
            _add_table_section(
                document, title,
                headers_in if isinstance(headers_in, list) else [],
                rows_in if isinstance(rows_in, list) else [],
                palette,
                sanitize_header=sanitize_header,
                sanitize_text=sanitize_text,
                coerce_clean_list=coerce_clean_list,
            )
            if body_text:
                p = document.add_paragraph(body_text)
                _apply_body_style(p)
            section_count += 1

        elif sec_type == "chart":
            chart = section.get("chart") or {}
            chart_type = str(chart.get("type", "bar")).strip().lower()
            _add_chart_section(
                document, title,
                chart_type or "bar", chart, palette,
                sanitize_header=sanitize_header,
                sanitize_text=sanitize_text,
            )
            if body_text:
                p = document.add_paragraph(body_text)
                _apply_body_style(p)
            section_count += 1

        elif sec_type == "closing":
            if body_text:
                _add_horizontal_rule(document)
                p = document.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.space_before = Pt(36)
                run = p.add_run(body_text)
                run.font.size = Pt(14)
                run.font.color.rgb = palette["primary"]
            else:
                _add_closing_section(
                    document, title or "Thank you for your time.",
                    palette, sanitize_header=sanitize_header,
                )
            section_count += 1

        else:
            # Default: treat as prose section
            _add_prose_section(
                document, title, body_text, bullets, palette,
                sanitize_header=sanitize_header,
            )
            section_count += 1

    return section_count


def _render_ppt_payload_as_docx(
    document: Document,
    ppt_payload: list[dict[str, Any]],
    palette: dict[str, RGBColor],
    *,
    sanitize_text: Callable[[Any, int], str],
    sanitize_header: Callable[[Any], str],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
) -> int:
    """Legacy renderer: iterate ppt_payload and map slide types to Word elements.
    Used as fallback when synthesis has no document-native 'sections' key."""
    section_count = 0

    def _partition_has_content(idx: int) -> bool:
        for j in range(idx + 1, len(ppt_payload)):
            subsequent = ppt_payload[j]
            if not isinstance(subsequent, dict):
                continue
            st = str(subsequent.get("type", "")).strip().lower()
            if st in ("partition", "section"):
                return False
            bullets = subsequent.get("bullets", [])
            if isinstance(bullets, str):
                bullets = [ln for ln in bullets.splitlines() if ln.strip()]
            elif not isinstance(bullets, list):
                bullets = []
            if [b for b in bullets if str(b or "").strip()]:
                return True
            if subsequent.get("columns") and isinstance(subsequent["columns"], list) and subsequent["columns"]:
                return True
            if subsequent.get("headers") or subsequent.get("rows"):
                return True
            if subsequent.get("items") and isinstance(subsequent["items"], list) and subsequent["items"]:
                return True
            if subsequent.get("chart_data") or subsequent.get("chart_type"):
                return True
        return False

    for idx, slide in enumerate(ppt_payload):
        if not isinstance(slide, dict):
            continue
        slide_type = str(slide.get("type", "bullet_standard")).strip().lower()
        header = str(slide.get("header") or "Section").strip()

        if slide_type == "title":
            continue

        # Skip TOC slides — the renderer already adds TOC
        if _is_toc_header(header):
            continue

        if slide_type in ("partition", "section"):
            if not _partition_has_content(idx):
                continue
            _add_section_heading(document, header, palette, sanitize_header=sanitize_header)
            section_count += 1

        elif slide_type in ("bullet_standard", "bullets"):
            bullets = slide.get("bullets", [])
            if isinstance(bullets, str):
                bullets = [ln for ln in bullets.splitlines() if ln.strip()]
            elif not isinstance(bullets, list):
                bullets = []
            clean = [str(b).strip() for b in bullets if str(b or "").strip()]
            if clean:
                _add_bullet_section(document, header, clean, palette, sanitize_header=sanitize_header)
                section_count += 1

        elif slide_type == "two_column":
            columns = slide.get("columns", [])
            if isinstance(columns, list) and columns:
                _add_two_column_section(
                    document, header, columns, palette,
                    sanitize_header=sanitize_header,
                    coerce_clean_list=coerce_clean_list,
                )
                section_count += 1

        elif slide_type == "table":
            headers_in = slide.get("headers", [])
            rows_in = slide.get("rows", [])
            _add_table_section(
                document, header,
                headers_in if isinstance(headers_in, list) else [],
                rows_in if isinstance(rows_in, list) else [],
                palette,
                sanitize_header=sanitize_header,
                sanitize_text=sanitize_text,
                coerce_clean_list=coerce_clean_list,
            )
            section_count += 1

        elif slide_type == "chart":
            chart_data = slide.get("chart_data") if isinstance(slide.get("chart_data"), dict) else {}
            _add_chart_section(
                document, header,
                str(slide.get("chart_type", "bar")).strip().lower() or "bar",
                chart_data, palette,
                sanitize_header=sanitize_header,
                sanitize_text=sanitize_text,
            )
            section_count += 1

        elif slide_type == "smartart":
            items = slide.get("items", [])
            if isinstance(items, str):
                items = [ln for ln in items.splitlines() if ln.strip()]
            elif not isinstance(items, list):
                items = []
            clean_items = [str(i).strip() for i in items if str(i or "").strip()]
            if clean_items:
                _add_smartart_section(document, header, clean_items, palette, sanitize_header=sanitize_header)
                section_count += 1

        elif slide_type == "closing":
            _add_closing_section(
                document, header or "Thank you for your time.",
                palette, sanitize_header=sanitize_header,
            )
            section_count += 1

        else:
            bullets = slide.get("bullets", [])
            if isinstance(bullets, str):
                bullets = [ln for ln in bullets.splitlines() if ln.strip()]
            elif not isinstance(bullets, list):
                bullets = []
            clean = [str(b).strip() for b in bullets if str(b or "").strip()]
            if clean:
                _add_bullet_section(document, header, clean, palette, sanitize_header=sanitize_header)
                section_count += 1

    return section_count


def build_document_bytes(
    synthesis: dict[str, Any],
    *,
    template_path: str | None = None,
    sanitize_text: Callable[[Any, int], str],
    sanitize_header: Callable[[Any], str],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
    palette_id: str | None = None,
) -> tuple[bytes, int, str]:
    """Render synthesis dict into DOCX bytes. Returns (bytes, section_count, title)."""
    palette = _resolve_palette(palette_id)
    document = _load_document(template_path)

    title = str(synthesis.get("deck_title") or "Proposal Document").strip() or "Proposal Document"
    client_name = str(synthesis.get("client_name") or "").strip()
    prepared_by = "Accenture"

    _add_title_page(document, title, client_name, prepared_by, palette)

    # Determine rendering path: document-native sections vs legacy ppt_payload
    doc_sections = synthesis.get("doc_sections")
    if not isinstance(doc_sections, list) or not doc_sections:
        doc_sections = None

    ppt_payload = synthesis.get("ppt_payload", [])
    if not isinstance(ppt_payload, list):
        ppt_payload = []

    # Use whichever source is available for TOC generation
    _add_toc_placeholder(document, palette, doc_sections or ppt_payload)

    if doc_sections:
        # Document-native path: proper prose sections
        section_count = _render_docx_sections(
            document, doc_sections, palette,
            sanitize_text=sanitize_text,
            sanitize_header=sanitize_header,
            coerce_clean_list=coerce_clean_list,
        )
    else:
        # Legacy fallback: render ppt_payload as document
        section_count = _render_ppt_payload_as_docx(
            document, ppt_payload, palette,
            sanitize_text=sanitize_text,
            sanitize_header=sanitize_header,
            coerce_clean_list=coerce_clean_list,
        )

    _add_page_numbers(document)

    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue(), section_count, title
