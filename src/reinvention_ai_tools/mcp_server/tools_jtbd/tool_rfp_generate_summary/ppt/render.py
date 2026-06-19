from __future__ import annotations

import logging
import re
from io import BytesIO
from pathlib import Path
from typing import Any, Callable
from urllib.request import Request, urlopen

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

from .enforcement import apply_deck_enforcements
from .palettes import Palette, get_palette, hex_to_rgb
from .smartart import add_smartart_slide
from .._text_utils import max_bullets_for_content, max_bullets_for_blueprint

logger = logging.getLogger(__name__)

WIDESCREEN_WIDTH_IN = 13.333
WIDESCREEN_HEIGHT_IN = 7.5

_INFERRED_TAG = "<inferred>"
_INFERRED_FOOTNOTE = "* Indicates information inferred from provided data."


def _looks_like_toc_header(header: str) -> bool:
    """Return True if the slide header indicates a Table of Contents / Agenda slide."""
    h = str(header or "").strip().lower()
    return h in {"table of contents", "contents", "agenda"} or "table of contents" in h


def _looks_instruction_like(text: str) -> bool:
    t = str(text or "").strip().lower()
    return (
        "see speaker notes" in t
        or "key point from evidence" in t
        or "detail or next step" in t
        or "instruction to" in t
        or "provide a clear roadmap" in t
    )


def _clean_render_lines(lines: list[str]) -> list[str]:
    cleaned: list[str] = []
    for line in lines:
        text = str(line or "").strip()
        if not text or _looks_instruction_like(text):
            continue
        cleaned.append(text)
    return cleaned


def _split_inferred_marker(text: Any) -> tuple[str, bool]:
    stmt = str(text or "").strip()
    if not stmt:
        return "", False
    stmt = stmt.lstrip("-• ").strip()
    inferred = False
    idx = stmt.lower().find(_INFERRED_TAG)
    if idx >= 0:
        inferred = True
        stmt = (stmt[:idx] + " " + stmt[idx + len(_INFERRED_TAG) :]).strip()
    stmt = stmt.lstrip("-*• ").strip()
    return stmt, inferred


def _prepare_render_lines(
    value: Any,
    *,
    show_inferred_prefix: bool,
    max_items: int | None = None,
) -> tuple[list[str], bool]:
    if isinstance(value, list):
        raw_items = value
    elif isinstance(value, tuple | set):
        raw_items = list(value)
    elif isinstance(value, str):
        raw_items = [ln for ln in value.splitlines() if ln and ln.strip()]
    elif value is None:
        raw_items = []
    else:
        raw_items = [value]
    rendered: list[str] = []
    has_inferred = False
    for raw in raw_items:
        stmt, inferred = _split_inferred_marker(raw)
        if not stmt or _looks_instruction_like(stmt):
            continue
        if inferred:
            has_inferred = True
            stmt = f"* {stmt}" if show_inferred_prefix else stmt
        rendered.append(stmt)
        if max_items is not None and len(rendered) >= max_items:
            break
    return rendered, has_inferred


def _add_inferred_footnote(slide, presentation: Presentation) -> None:
    footnote_box = slide.shapes.add_textbox(
        Inches(0.6),
        presentation.slide_height - Inches(0.35),
        presentation.slide_width - Inches(1.2),
        Inches(0.2),
    )
    tf = footnote_box.text_frame
    _set_text_frame_padding(tf, top=1, bottom=1, left=2, right=2)
    _enable_text_autofit(tf)
    tf.text = _INFERRED_FOOTNOTE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.RIGHT
    p.font.size = Pt(8)
    p.font.color.rgb = RGBColor(95, 95, 95)


def _estimated_textbox_height_inches(lines: list[str], *, base: float = 1.6, width_factor: float = 64.0) -> float:
    chars = sum(len(str(x or "")) for x in lines)
    line_count = max(1, len(lines))
    est_wrapped = max(line_count, int(chars / width_factor) + line_count)
    return base + min(4.6, est_wrapped * 0.22)


def _enable_text_autofit(text_frame) -> None:
    try:
        text_frame.word_wrap = True
        text_frame.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    except Exception:
        pass


def _set_text_frame_padding(
    text_frame,
    *,
    top: float = 10,
    bottom: float = 10,
    left: float = 8,
    right: float = 8,
) -> None:
    """Apply consistent textbox padding (pt) when available."""
    try:
        text_frame.margin_top = Pt(top)
        text_frame.margin_bottom = Pt(bottom)
        text_frame.margin_left = Pt(left)
        text_frame.margin_right = Pt(right)
    except Exception:
        return


def _reshape_textbox_for_lines(
    shape,
    lines: list[str],
    *,
    base: float,
    width_factor: float,
    min_height_emu: int,
    max_height_emu: int,
) -> None:
    """Resize textbox/shape height to fit expected content size within bounds."""
    try:
        est_emu = int(Inches(_estimated_textbox_height_inches(lines, base=base, width_factor=width_factor)))
        shape.height = max(min_height_emu, min(max_height_emu, est_emu))
    except Exception:
        return


def _dynamic_body_font_size(lines: list[str], *, max_pt: int = 18, min_pt: int = 14) -> Pt:
    """Pick a font size based on estimated content density."""
    if not lines:
        return Pt(max_pt)
    chars = sum(len(str(x or "")) for x in lines)
    line_count = max(1, len(lines))
    est_wrapped = max(line_count, int(chars / 70) + line_count)
    if est_wrapped <= 6:
        return Pt(max_pt)
    if est_wrapped >= 22:
        return Pt(min_pt)
    ratio = (22 - est_wrapped) / (22 - 6)
    size = min_pt + (max_pt - min_pt) * ratio
    return Pt(size)


def _apply_gradient_fill(shape, primary_hex: str, secondary_hex: str, *, angle: float = 135.0) -> None:
    try:
        shape.fill.gradient()
        shape.fill.gradient_angle = angle
        stops = shape.fill.gradient_stops
        r1, g1, b1 = hex_to_rgb(primary_hex)
        r2, g2, b2 = hex_to_rgb(secondary_hex)
        stops[0].color.rgb = RGBColor(r1, g1, b1)
        stops[0].position = 0.0
        stops[1].color.rgb = RGBColor(r2, g2, b2)
        stops[1].position = 1.0
    except Exception:
        shape.fill.solid()
        r, g, b = hex_to_rgb(primary_hex)
        shape.fill.fore_color.rgb = RGBColor(r, g, b)


def _apply_shadow(shape, *, blur_pt: int = 6, offset_pt: int = 3, opacity: float = 0.18) -> None:
    """Apply an outer drop shadow to a shape for visual depth (body text boxes only)."""
    try:
        from pptx.oxml import parse_xml

        sp = shape._element
        spPr = sp.find(qn("p:spPr"))
        if spPr is None:
            spPr = sp.find(qn("a:spPr"))
        if spPr is None:
            return

        # Remove existing effectLst if any
        for old in spPr.findall(qn("a:effectLst")):
            spPr.remove(old)

        blur_emu = int(Emu(Pt(blur_pt)))
        dist_emu = int(Emu(Pt(offset_pt)))
        alpha_val = int(opacity * 100000)

        effect_xml = (
            f'<a:effectLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            f'<a:outerShdw blurRad="{blur_emu}" dist="{dist_emu}" dir="2700000" algn="tl" rotWithShape="0">'
            f'<a:srgbClr val="000000"><a:alpha val="{alpha_val}"/></a:srgbClr>'
            f'</a:outerShdw></a:effectLst>'
        )
        effect_elem = parse_xml(effect_xml)
        spPr.append(effect_elem)
    except Exception:
        pass


def _apply_series_shadow_and_bevel(chart, chart_enum) -> None:
    """Apply shadow and bevel to individual chart series (bars, pie slices) not the chart frame.

    This manipulates the OOXML directly to add effectLst (shadow) and sp3d (bevel)
    to each series' spPr element.
    """
    try:
        from lxml import etree
        from pptx.oxml import parse_xml

        # Shadow XML for individual series shapes (Bottom Right, subtle)
        shadow_xml = (
            '<a:effectLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:outerShdw blurRad="50800" dist="38100" dir="2700000" algn="tl" rotWithShape="0">'
            '<a:srgbClr val="000000"><a:alpha val="12000"/></a:srgbClr>'
            '</a:outerShdw></a:effectLst>'
        )

        # Bevel (Round) XML for 3D depth on individual shapes
        bevel_xml = (
            '<a:sp3d xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:bevelT w="25400" h="25400" prst="circle"/>'
            '</a:sp3d>'
        )

        for series_obj in chart.series:
            try:
                ser_element = series_obj._element
                # Find or create spPr for the series
                spPr = ser_element.find(qn("c:spPr"))
                if spPr is None:
                    spPr = etree.SubElement(ser_element, qn("c:spPr"))

                # Add shadow (effectLst) to series spPr
                for old in spPr.findall(qn("a:effectLst")):
                    spPr.remove(old)
                spPr.append(parse_xml(shadow_xml))

                # Add bevel (sp3d) to series spPr
                for old in spPr.findall(qn("a:sp3d")):
                    spPr.remove(old)
                spPr.append(parse_xml(bevel_xml))
            except Exception:
                continue
    except Exception:
        pass


def _apply_slide_background(slide, palette: "Palette") -> None:
    """Apply a subtle gradient background to a slide using palette colors."""
    try:
        bg = slide.background
        fill = bg.fill
        fill.gradient()
        fill.gradient_angle = 160.0
        stops = fill.gradient_stops

        # Use a very light version of the palette bg color → white gradient
        bg_r, bg_g, bg_b = hex_to_rgb(palette.bg)
        # Slightly tint the bg toward the primary for richness
        pr, pg, pb = hex_to_rgb(palette.primary)
        tint_r = min(255, bg_r + int((pr - bg_r) * 0.04))
        tint_g = min(255, bg_g + int((pg - bg_g) * 0.04))
        tint_b = min(255, bg_b + int((pb - bg_b) * 0.04))

        stops[0].color.rgb = RGBColor(tint_r, tint_g, tint_b)
        stops[0].position = 0.0
        stops[1].color.rgb = RGBColor(bg_r, bg_g, bg_b)
        stops[1].position = 1.0
    except Exception:
        pass


def _get_blank_layout(presentation: Presentation):
    """Return the blankest available layout to avoid pre-existing placeholder overlap."""
    layouts = presentation.slide_layouts
    # Prefer layout with fewest placeholders (usually index 6 = "Blank")
    best = None
    min_placeholders = 999
    for layout in layouts:
        count = len(layout.placeholders)
        if count < min_placeholders:
            min_placeholders = count
            best = layout
    # Fallback: if all have many placeholders, use last or index 6
    if best is None:
        best = layouts[6] if len(layouts) > 6 else layouts[-1]
    return best


def _add_speaker_notes(slide, notes_text: str) -> None:
    # Speaker notes are disabled for this tool output.
    return


def _add_slide_number(slide, presentation: Presentation, slide_index: int) -> None:
    try:
        num_box = slide.shapes.add_textbox(
            presentation.slide_width - Inches(1.2),
            presentation.slide_height - Inches(0.35),
            Inches(0.9),
            Inches(0.25),
        )
        tf = num_box.text_frame
        _set_text_frame_padding(tf, top=1, bottom=1, left=2, right=2)
        tf.text = str(slide_index)
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.RIGHT
        p.font.size = Pt(9)
        p.font.color.rgb = RGBColor(150, 150, 150)
    except Exception:
        pass


def _add_underline_accent(slide, left, top, width, palette: Palette) -> None:
    try:
        r, g, b = hex_to_rgb(palette.accent)
        line_shape = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE, left, top, width, Pt(4),
        )
        line_shape.fill.solid()
        line_shape.fill.fore_color.rgb = RGBColor(r, g, b)
        line_shape.line.fill.background()
    except Exception:
        pass


def _palette_color(palette: Palette, field: str) -> RGBColor:
    hex_val = getattr(palette, field, palette.primary)
    r, g, b = hex_to_rgb(hex_val)
    return RGBColor(r, g, b)


def resolve_template_path(explicit_template_path: str | None) -> str | None:
    """Resolve template path; if not provided, use first .potx/.pptx in tool template folder."""
    if explicit_template_path and str(explicit_template_path).strip():
        return str(explicit_template_path).strip()

    tool_dir = Path(__file__).resolve().parents[1]  # .../tool_rfp_generate_summary
    template_dir = tool_dir / "template"
    if not template_dir.exists():
        return None
    candidates = list(template_dir.glob("*.potx")) + list(template_dir.glob("*.pptx"))
    if not candidates:
        return None
    return str(candidates[0])


def _load_presentation(template_path: str | None) -> Presentation:
    if template_path:
        path = Path(template_path)
        if path.exists():
            presentation = Presentation(str(path))
        else:
            presentation = Presentation()
    else:
        presentation = Presentation()

    # Enforce widescreen for all generated decks, including template-backed decks.
    presentation.slide_width = Inches(WIDESCREEN_WIDTH_IN)
    presentation.slide_height = Inches(WIDESCREEN_HEIGHT_IN)
    return presentation


def _get_template_first_last_layouts(presentation: Presentation) -> tuple[Any, Any]:
    slides = presentation.slides
    if len(slides) == 0:
        return None, None
    first = slides[0].slide_layout if len(slides) >= 1 else None
    last = slides[-1].slide_layout if len(slides) >= 2 else None
    if len(slides) == 1:
        last = None
    return first, last


def _clear_existing_slides(presentation: Presentation) -> None:
    while len(presentation.slides) > 0:
        xml_slides = presentation.slides._sldIdLst
        rel_id = xml_slides[-1].rId
        presentation.part.drop_rel(rel_id)
        xml_slides.remove(xml_slides[-1])


def _clear_slide_text_shapes(slide) -> None:
    for shape in list(slide.shapes):
        try:
            if getattr(shape, "has_text_frame", False):
                tf = shape.text_frame
                tf.clear()
                if tf.paragraphs:
                    tf.paragraphs[0].text = ""
        except Exception:
            continue


def _set_slide_title(
    slide,
    presentation: Presentation,
    header: str,
    *,
    sanitize_header: Callable[[Any], str],
) -> None:
    header = sanitize_header(header)
    title_font_size = Pt(28) if len(header) > 55 else (Pt(32) if len(header) > 42 else Pt(40))
    try:
        title_shape = slide.shapes.title
        title_shape.text = header
        tf = title_shape.text_frame
        _enable_text_autofit(tf)
        _set_text_frame_padding(tf, top=6, bottom=6, left=4, right=4)
        tf.paragraphs[0].font.size = title_font_size
        for run in tf.paragraphs[0].runs:
            run.font.size = title_font_size
    except Exception:
        title_box = slide.shapes.add_textbox(
            Inches(0.5), Inches(0.4), presentation.slide_width - Inches(1), Inches(1.1)
        )
        tf = title_box.text_frame
        _enable_text_autofit(tf)
        _set_text_frame_padding(tf, top=6, bottom=6, left=4, right=4)
        tf.text = header
        tf.paragraphs[0].font.size = title_font_size
        tf.paragraphs[0].font.bold = True
        for run in tf.paragraphs[0].runs:
            run.font.size = title_font_size


def _add_title_slide(
    presentation: Presentation,
    title: str,
    subtitle: str,
    *,
    sanitize_header: Callable[[Any], str],
    template_first_layout: Any = None,
    palette: Palette | None = None,
) -> None:
    if template_first_layout is not None and len(presentation.slides) == 0:
        slide = presentation.slides.add_slide(template_first_layout)
        # Ensure template defaults (prepared-by/date/footer text) do not leak into output.
        _clear_slide_text_shapes(slide)
        _set_slide_title(slide, presentation, title, sanitize_header=sanitize_header)
        if subtitle:
            try:
                if len(slide.placeholders) > 1:
                    slide.placeholders[1].text = subtitle
                else:
                    raise ValueError("Subtitle placeholder missing")
            except Exception:
                sub_box = slide.shapes.add_textbox(
                    Inches(0.8),
                    Inches(1.6),
                    presentation.slide_width - Inches(1.6),
                    Inches(0.8),
                )
                stf = sub_box.text_frame
                _enable_text_autofit(stf)
                _set_text_frame_padding(stf, top=4, bottom=4, left=4, right=4)
                stf.text = subtitle
                if stf.paragraphs:
                    stf.paragraphs[0].font.size = Pt(20)
        return
    layout = _get_blank_layout(presentation)
    slide = presentation.slides.add_slide(layout)
    _clear_slide_text_shapes(slide)
    # Apply a bold gradient background for the title slide
    pal = palette or get_palette(None)
    try:
        bg = slide.background
        fill = bg.fill
        fill.gradient()
        fill.gradient_angle = 160.0
        stops = fill.gradient_stops
        r1, g1, b1 = hex_to_rgb(pal.primary)
        r2, g2, b2 = hex_to_rgb(pal.secondary)
        stops[0].color.rgb = RGBColor(r1, g1, b1)
        stops[0].position = 0.0
        stops[1].color.rgb = RGBColor(r2, g2, b2)
        stops[1].position = 1.0
    except Exception:
        pass
    # Title text centered on the colored background
    title_box = slide.shapes.add_textbox(
        Inches(0.8), Inches(1.8), presentation.slide_width - Inches(1.6), Inches(1.6)
    )
    tf = title_box.text_frame
    _enable_text_autofit(tf)
    _set_text_frame_padding(tf, top=6, bottom=6, left=4, right=4)
    tf.text = sanitize_header(title)
    tf.paragraphs[0].font.size = Pt(36)
    tf.paragraphs[0].font.bold = True
    tf.paragraphs[0].font.color.rgb = RGBColor(255, 255, 255)
    tf.paragraphs[0].alignment = PP_ALIGN.CENTER
    if subtitle:
        sub_box = slide.shapes.add_textbox(
            Inches(0.8),
            Inches(3.6),
            presentation.slide_width - Inches(1.6),
            Inches(0.8),
        )
        stf = sub_box.text_frame
        _enable_text_autofit(stf)
        _set_text_frame_padding(stf, top=4, bottom=4, left=4, right=4)
        stf.text = subtitle
        if stf.paragraphs:
            stf.paragraphs[0].font.size = Pt(20)
            stf.paragraphs[0].font.color.rgb = RGBColor(240, 240, 240)
            stf.paragraphs[0].alignment = PP_ALIGN.CENTER


def _add_closing_slide(
    presentation: Presentation,
    text: str,
    *,
    sanitize_header: Callable[[Any], str],
    template_last_layout: Any = None,
    palette: Palette | None = None,
) -> None:
    if template_last_layout is not None:
        slide = presentation.slides.add_slide(template_last_layout)
        try:
            if slide.shapes.title:
                slide.shapes.title.text = text
                slide.shapes.title.text_frame.word_wrap = True
        except Exception:
            pass
        return
    layout = _get_blank_layout(presentation)
    slide = presentation.slides.add_slide(layout)
    _clear_slide_text_shapes(slide)
    # Apply gradient background for closing slide
    pal = palette or get_palette(None)
    try:
        bg = slide.background
        fill = bg.fill
        fill.gradient()
        fill.gradient_angle = 160.0
        stops = fill.gradient_stops
        r1, g1, b1 = hex_to_rgb(pal.primary)
        r2, g2, b2 = hex_to_rgb(pal.secondary)
        stops[0].color.rgb = RGBColor(r1, g1, b1)
        stops[0].position = 0.0
        stops[1].color.rgb = RGBColor(r2, g2, b2)
        stops[1].position = 1.0
    except Exception:
        pass
    box = slide.shapes.add_textbox(
        Inches(0.8), Inches(2.2), presentation.slide_width - Inches(1.6), Inches(1.6)
    )
    tf = box.text_frame
    _enable_text_autofit(tf)
    _set_text_frame_padding(tf, top=6, bottom=6, left=4, right=4)
    tf.text = sanitize_header(text)
    tf.paragraphs[0].font.size = Pt(36)
    tf.paragraphs[0].font.bold = True
    tf.paragraphs[0].font.color.rgb = RGBColor(255, 255, 255)
    tf.paragraphs[0].alignment = PP_ALIGN.CENTER


MAX_PARTITION_HEADER_CHARS = 42


def _partition_header_text(header: str, *, sanitize_header: Callable[[Any], str]) -> str:
    h = sanitize_header(header)
    if len(h) <= MAX_PARTITION_HEADER_CHARS:
        return h
    return (
        h[: MAX_PARTITION_HEADER_CHARS - 1].rsplit(" ", 1)[0] or h[: MAX_PARTITION_HEADER_CHARS - 1]
    ).strip() or "Section"


def _add_partition_slide(
    presentation: Presentation,
    header: str,
    *,
    sanitize_header: Callable[[Any], str],
    palette: Palette | None = None,
) -> None:
    pal = palette or get_palette(None)
    layout = _get_blank_layout(presentation)
    slide = presentation.slides.add_slide(layout)
    _clear_slide_text_shapes(slide)
    # Remove all pre-existing shapes to prevent blank textbox overlaps
    for shape in list(slide.shapes):
        try:
            sp = shape._element
            sp.getparent().remove(sp)
        except Exception:
            continue
    # Apply a bold gradient background for the partition slide
    try:
        bg = slide.background
        fill = bg.fill
        fill.gradient()
        fill.gradient_angle = 135.0
        stops = fill.gradient_stops
        r1, g1, b1 = hex_to_rgb(pal.primary)
        r2, g2, b2 = hex_to_rgb(pal.secondary)
        stops[0].color.rgb = RGBColor(r1, g1, b1)
        stops[0].position = 0.0
        stops[1].color.rgb = RGBColor(r2, g2, b2)
        stops[1].position = 1.0
    except Exception:
        pass
    # Center the partition title text
    box = slide.shapes.add_textbox(Inches(0.8), Inches(2.0), presentation.slide_width - Inches(1.6), Inches(1.6))
    tf = box.text_frame
    tf.word_wrap = True
    _enable_text_autofit(tf)
    _set_text_frame_padding(tf, top=12, bottom=10, left=8, right=8)
    partition_title = _partition_header_text(header, sanitize_header=sanitize_header)
    tf.text = partition_title
    p = tf.paragraphs[0]
    p.font.size = Pt(40) if len(partition_title) > 28 else Pt(44)
    p.font.bold = True
    p.font.color.rgb = RGBColor(255, 255, 255)
    p.alignment = PP_ALIGN.CENTER


_COLUMN_SMARTART_PALETTE = [
    RGBColor(115, 115, 115),  # grey
    RGBColor(56, 88, 152),  # blue
    RGBColor(106, 78, 168),  # violet
]


def _build_column_palette(palette: Palette | None) -> list[RGBColor]:
    if palette is None:
        return list(_COLUMN_SMARTART_PALETTE)
    return [
        _palette_color(palette, "primary"),
        _palette_color(palette, "secondary"),
        _palette_color(palette, "accent"),
    ]


def _add_two_column_slide(
    presentation: Presentation,
    header: str,
    columns: list[dict[str, Any]],
    *,
    sanitize_header: Callable[[Any], str],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
    max_bullets: int,
    palette: Palette | None = None,
) -> None:
    layout = _get_blank_layout(presentation)
    slide = presentation.slides.add_slide(layout)
    _clear_slide_text_shapes(slide)
    if palette:
        _apply_slide_background(slide, palette)
    _set_slide_title(slide, presentation, header, sanitize_header=sanitize_header)
    # Add accent underline beneath title
    if palette:
        _add_underline_accent(slide, Inches(0.5), Inches(1.35), Inches(1.8), palette)
    num_cols = max(2, len([c for c in columns if isinstance(c, dict)]))
    left_margin = Inches(0.5)
    gap = Inches(0.25)
    total_width = presentation.slide_width - Inches(1.0) - gap * (num_cols - 1)
    col_w = total_width / num_cols
    top = Inches(1.5)
    max_h = presentation.slide_height - top - Inches(0.5)
    min_h = Inches(1.8)
    col_colors = _build_column_palette(palette)
    header_size, bullet_size = Pt(18), Pt(15)
    white = RGBColor(255, 255, 255)
    for idx in range(num_cols):
        col = columns[idx] if idx < len(columns) and isinstance(columns[idx], dict) else {}
        col_header = (str(col.get("col_header", f"Column {idx + 1}") or "").strip()[:100]).rstrip()
        bullets = _clean_render_lines([str(x).strip() for x in (col.get("bullets") or [])[:max_bullets] if str(x).strip()])
        column_lines = [col_header, *bullets]
        left = left_margin + (col_w + gap) * idx
        shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, col_w, min_h)
        _reshape_textbox_for_lines(
            shape,
            column_lines,
            base=1.8,
            width_factor=56.0,
            min_height_emu=int(min_h),
            max_height_emu=int(max_h),
        )
        shape.fill.solid()
        shape.fill.fore_color.rgb = col_colors[idx % len(col_colors)]
        shape.line.color.rgb = RGBColor(255, 255, 255)
        shape.line.width = Pt(1)
        # Shadow on column boxes for visual depth
        _apply_shadow(shape, blur_pt=6, offset_pt=3, opacity=0.2)
        tf = shape.text_frame
        tf.clear()
        _enable_text_autofit(tf)
        tf.vertical_anchor = MSO_ANCHOR.TOP
        _set_text_frame_padding(tf, top=18, bottom=16, left=14, right=14)
        p0 = tf.paragraphs[0]
        p0.text = col_header
        p0.font.size = header_size
        p0.font.bold = True
        p0.font.color.rgb = white
        for run in p0.runs:
            run.font.size = header_size
            run.font.bold = True
            run.font.color.rgb = white
        bullet_line_spacing = Pt(6)
        for line_idx, line in enumerate(bullets):
            p = tf.add_paragraph()
            p.text = line if len(bullets) == 1 else f"• {line}"
            p.font.size = bullet_size
            p.font.color.rgb = white
            if line_idx > 0:
                p.space_before = bullet_line_spacing
            for run in p.runs:
                run.font.size = bullet_size
                run.font.color.rgb = white


def _add_table_slide(
    presentation: Presentation,
    header: str,
    headers: list[str],
    rows: list[list[str]],
    *,
    sanitize_header: Callable[[Any], str],
    sanitize_text: Callable[[Any, int], str],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
    palette: Palette | None = None,
) -> None:
    layout = _get_blank_layout(presentation)
    slide = presentation.slides.add_slide(layout)
    _clear_slide_text_shapes(slide)
    if palette:
        _apply_slide_background(slide, palette)
    _set_slide_title(slide, presentation, header, sanitize_header=sanitize_header)
    # Add accent underline beneath title
    if palette:
        _add_underline_accent(slide, Inches(0.8), Inches(1.55), Inches(1.8), palette)

    clean_headers = coerce_clean_list(headers, 8, 64)
    clean_rows: list[list[str]] = []
    for row in rows[:12]:
        if not isinstance(row, list):
            continue
        clean_rows.append([sanitize_text(c, 80) for c in row[:8]])

    if not clean_headers and clean_rows:
        clean_headers = [f"Column {idx + 1}" for idx in range(len(clean_rows[0]))]
    if not clean_headers:
        box = slide.shapes.add_textbox(Inches(0.9), Inches(2.4), presentation.slide_width - Inches(1.8), Inches(1.0))
        tf = box.text_frame
        _enable_text_autofit(tf)
        _set_text_frame_padding(tf, top=8, bottom=8, left=8, right=8)
        tf.text = "No table data available."
        tf.paragraphs[0].font.size = Pt(20)
        tf.paragraphs[0].alignment = PP_ALIGN.CENTER
        return

    col_count = min(max(len(clean_headers), 2), 8)
    row_count = min(len(clean_rows) + 1, 13)
    table_w = presentation.slide_width - Inches(1.6)
    table_h = min(presentation.slide_height - Inches(2.5), max(Inches(1.8), Inches(0.42 * row_count)))
    left = int((presentation.slide_width - table_w) / 2)
    top = Inches(1.8)
    table_shape = slide.shapes.add_table(row_count, col_count, left, top, table_w, table_h)
    table = table_shape.table

    header_bg = _palette_color(palette, "primary") if palette else RGBColor(98, 39, 214)
    # Stronger alternating row colors for clear header vs content distinction
    row_even = RGBColor(238, 242, 247)  # Light blue-gray tint
    row_odd = RGBColor(255, 255, 255)   # White

    for c in range(col_count):
        h = clean_headers[c] if c < len(clean_headers) else f"Column {c + 1}"
        cell = table.cell(0, c)
        cell.text = h
        p = cell.text_frame.paragraphs[0]
        p.font.bold = True
        p.font.size = Pt(13)
        p.alignment = PP_ALIGN.CENTER
        cell.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        cell.fill.solid()
        cell.fill.fore_color.rgb = header_bg
        p.font.color.rgb = RGBColor(255, 255, 255)

    for r in range(1, row_count):
        row = clean_rows[r - 1] if r - 1 < len(clean_rows) else []
        for c in range(col_count):
            txt = row[c] if c < len(row) else ""
            cell = table.cell(r, c)
            cell.text = txt
            tf = cell.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = tf.paragraphs[0]
            p.font.size = Pt(12)
            p.alignment = PP_ALIGN.CENTER
            cell.fill.solid()
            cell.fill.fore_color.rgb = row_even if r % 2 == 0 else row_odd

    # Apply shadow to the table shape for visual depth
    _apply_shadow(table_shape, blur_pt=5, offset_pt=3, opacity=0.15)


def _fetch_image_bytes(image_url: str) -> bytes | None:
    url = str(image_url or "").strip()
    if not url or not re.match(r"^https?://", url, flags=re.IGNORECASE):
        return None
    try:
        req = Request(url, headers={"User-Agent": "reinvention-ai-tools/1.0"})
        with urlopen(req, timeout=8) as response:  # nosec B310
            return response.read()
    except Exception:
        return None


def _add_image_with_text_slide(
    presentation: Presentation,
    header: str,
    image_url: str,
    caption: str,
    bullets: list[str],
    *,
    sanitize_header: Callable[[Any], str],
    sanitize_text: Callable[[Any, int], str],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
) -> bool:
    image_bytes = _fetch_image_bytes(image_url)
    if not image_bytes:
        return False
    layout = _get_blank_layout(presentation)
    slide = presentation.slides.add_slide(layout)
    _clear_slide_text_shapes(slide)
    _set_slide_title(slide, presentation, header, sanitize_header=sanitize_header)

    left = Inches(0.6)
    top = Inches(1.7)
    image_w = (presentation.slide_width * 0.55)
    image_h = presentation.slide_height - Inches(2.4)
    body_left = left + image_w + Inches(0.25)
    body_w = presentation.slide_width - body_left - Inches(0.6)

    try:
        slide.shapes.add_picture(BytesIO(image_bytes), left, top, width=image_w, height=image_h)
    except Exception:
        return False

    box = slide.shapes.add_textbox(body_left, top, body_w, image_h)
    tf = box.text_frame
    _set_text_frame_padding(tf, top=8, bottom=8, left=6, right=6)
    _enable_text_autofit(tf)
    cap = sanitize_text(caption, 160) or "Visual insight"
    p0 = tf.paragraphs[0]
    p0.text = cap
    p0.font.bold = True
    p0.font.size = Pt(18)
    bullet_line_spacing = Pt(5)
    clean_bullets = [str(x).strip() for x in bullets[:5] if str(x).strip()]
    for line in clean_bullets:
        p = tf.add_paragraph()
        p.text = f"• {line}"
        p.font.size = Pt(14)
        p.space_before = bullet_line_spacing
    _reshape_textbox_for_lines(
        box,
        [cap, *clean_bullets],
        base=1.8,
        width_factor=58.0,
        min_height_emu=int(Inches(1.8)),
        max_height_emu=int(image_h),
    )
    return True


def _add_chart_slide(
    presentation: Presentation,
    header: str,
    chart_type: str,
    chart_data: dict[str, Any],
    bullets: list[str],
    *,
    sanitize_header: Callable[[Any], str],
    sanitize_text: Callable[[Any, int], str],
    parse_numeric: Callable[[Any], float | None],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
    palette: Palette | None = None,
) -> None:
    layout = _get_blank_layout(presentation)
    slide = presentation.slides.add_slide(layout)
    _clear_slide_text_shapes(slide)
    if palette:
        _apply_slide_background(slide, palette)
    _set_slide_title(slide, presentation, header, sanitize_header=sanitize_header)
    # Add accent underline beneath title
    if palette:
        _add_underline_accent(slide, Inches(0.6), Inches(1.45), Inches(1.8), palette)

    categories = chart_data.get("categories") if isinstance(chart_data.get("categories"), list) else []
    categories = [sanitize_text(c, 40) for c in categories[:12] if sanitize_text(c, 40)]
    series = chart_data.get("series") if isinstance(chart_data.get("series"), list) else []
    clean_series: list[dict[str, Any]] = []
    for ser in series[:6]:
        if not isinstance(ser, dict):
            continue
        name = sanitize_text(ser.get("name", "Series"), 36) or "Series"
        vals = ser.get("values") if isinstance(ser.get("values"), list) else []
        numeric_vals = [v for v in (parse_numeric(v) for v in vals[:12]) if v is not None]
        if numeric_vals:
            clean_series.append({"name": name, "values": numeric_vals})

    chart_left = Inches(0.6)
    chart_top = Inches(1.65)
    chart_width = min(presentation.slide_width - Inches(1.2), Inches(11))
    chart_height = min(presentation.slide_height - Inches(3.6), Inches(4.8))
    x_label = sanitize_text(chart_data.get("x_axis_label"), 60) or "Category"
    y_label = sanitize_text(chart_data.get("y_axis_label"), 60) or "Value"
    x_unit = sanitize_text(chart_data.get("x_axis_unit"), 20) or "categories"
    y_unit = sanitize_text(chart_data.get("y_axis_unit"), 20) or "count"

    if categories and clean_series:
        data = CategoryChartData()
        data.categories = categories
        for ser in clean_series:
            usable_vals = ser["values"][: len(categories)]
            if len(usable_vals) == len(categories):
                data.add_series(ser["name"], usable_vals)

        ctype = str(chart_type or "bar").strip().lower()
        # Extended chart type mapping
        if ctype == "pie":
            chart_enum = XL_CHART_TYPE.PIE
        elif ctype == "doughnut" or ctype == "donut":
            chart_enum = XL_CHART_TYPE.DOUGHNUT
        elif ctype == "line":
            chart_enum = XL_CHART_TYPE.AREA  # Prefer area over line for visual weight
        elif ctype == "area":
            chart_enum = XL_CHART_TYPE.AREA
        elif ctype in ("stacked_bar", "stacked", "bar_stacked"):
            chart_enum = XL_CHART_TYPE.BAR_STACKED
        elif ctype == "radar" or ctype == "spider":
            chart_enum = XL_CHART_TYPE.RADAR_FILLED
        elif ctype == "scatter" or ctype == "xy":
            chart_enum = XL_CHART_TYPE.XY_SCATTER
        elif ctype == "bubble":
            chart_enum = XL_CHART_TYPE.BUBBLE
        else:
            chart_enum = XL_CHART_TYPE.COLUMN_CLUSTERED

        # Funnel: render as horizontal bar chart (best fallback)
        if ctype == "funnel":
            chart_enum = XL_CHART_TYPE.BAR_CLUSTERED

        try:
            chart_shape = slide.shapes.add_chart(chart_enum, chart_left, chart_top, chart_width, chart_height, data)
            chart = chart_shape.chart
            chart.has_legend = len(clean_series) > 1
            if chart.has_legend:
                try:
                    chart.legend.include_in_layout = True
                    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
                except Exception:
                    pass
            if chart_enum not in (XL_CHART_TYPE.PIE, XL_CHART_TYPE.DOUGHNUT, XL_CHART_TYPE.RADAR_FILLED):
                try:
                    if hasattr(chart, "category_axis"):
                        chart.category_axis.has_title = True
                        chart.category_axis.axis_title.text_frame.text = f"{x_label} ({x_unit})"
                    if hasattr(chart, "value_axis"):
                        chart.value_axis.has_title = True
                        chart.value_axis.axis_title.text_frame.text = f"{y_label} ({y_unit})"
                except Exception:
                    pass
            # Enable data labels for visual clarity
            try:
                plot = chart.plots[0]
                plot.has_data_labels = True
                data_labels = plot.data_labels
                data_labels.show_value = True
                data_labels.show_category_name = False
                if chart_enum in (XL_CHART_TYPE.PIE, XL_CHART_TYPE.DOUGHNUT):
                    data_labels.show_percentage = True
                    data_labels.show_value = False
            except Exception:
                pass
            # Apply palette colors to chart series - use per-element colors for 3+ items
            if palette:
                try:
                    # Extended colors for per-bar/per-slice coloring
                    extended_colors = [
                        palette.primary, palette.accent, palette.secondary,
                        "#C084FC", "#6D28D9", "#9333EA", "#4F46E5", "#7C3AED",
                        "#A855F7", "#8B5CF6", "#6366F1", "#818CF8",
                    ]
                    # Per-point coloring only for pie, doughnut, bar, column (not line/area/radar)
                    supports_point_color = chart_enum in (
                        XL_CHART_TYPE.PIE, XL_CHART_TYPE.DOUGHNUT,
                        XL_CHART_TYPE.COLUMN_CLUSTERED, XL_CHART_TYPE.BAR_CLUSTERED,
                    )
                    if len(clean_series) == 1 and len(categories) >= 3 and supports_point_color:
                        # Per-bar/per-slice coloring for single series
                        series_obj = chart.series[0]
                        for pt_idx in range(min(len(categories), len(series_obj.values))):
                            try:
                                color_hex = extended_colors[pt_idx % len(extended_colors)]
                                r, g, b = hex_to_rgb(color_hex)
                                point = series_obj.points[pt_idx]
                                point.format.fill.solid()
                                point.format.fill.fore_color.rgb = RGBColor(r, g, b)
                            except Exception:
                                break
                    else:
                        # Per-series coloring
                        for idx_s, series_obj in enumerate(chart.series):
                            color_hex = extended_colors[idx_s % len(extended_colors)]
                            r, g, b = hex_to_rgb(color_hex)
                            series_obj.format.fill.solid()
                            series_obj.format.fill.fore_color.rgb = RGBColor(r, g, b)
                except Exception:
                    pass
            # Apply shadow/bevel to individual chart series (bars/slices), NOT the chart frame
            try:
                _apply_series_shadow_and_bevel(chart, chart_enum)
            except Exception:
                pass
        except Exception:
            categories = []

    if not categories or not clean_series:
        fallback = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, chart_left, chart_top, chart_width, chart_height)
        fallback.fill.solid()
        fallback.fill.fore_color.rgb = RGBColor(243, 245, 248)
        fallback.line.color.rgb = RGBColor(180, 185, 192)
        tf = fallback.text_frame
        tf.margin_top = Pt(14)
        tf.margin_bottom = Pt(14)
        tf.margin_left = Pt(12)
        tf.margin_right = Pt(12)
        tf.text = "Chart placeholder (insufficient numeric data)"
        _enable_text_autofit(tf)
        tf.paragraphs[0].alignment = PP_ALIGN.CENTER
        tf.paragraphs[0].font.size = Pt(16)
        tf.paragraphs[0].font.bold = True

    notes = _clean_render_lines([str(x).strip() for x in bullets[:3] if str(x).strip()])
    if notes:
        note_top = chart_top + chart_height + Inches(0.15)
        note_h_min = Inches(0.7)
        note_h_max = max(Inches(0.7), presentation.slide_height - note_top - Inches(0.2))
        note_box = slide.shapes.add_textbox(Inches(0.8), note_top, presentation.slide_width - Inches(1.6), note_h_min)
        tf2 = note_box.text_frame
        _set_text_frame_padding(tf2, top=6, bottom=6, left=6, right=6)
        _enable_text_autofit(tf2)
        bullet_line_spacing = Pt(5)
        for idx, line in enumerate(notes):
            p = tf2.paragraphs[0] if idx == 0 else tf2.add_paragraph()
            p.text = line if len(notes) == 1 else f"• {line}"
            p.font.size = Pt(14)
            if idx > 0:
                p.space_before = bullet_line_spacing
        _reshape_textbox_for_lines(
            note_box,
            notes,
            base=0.7,
            width_factor=75.0,
            min_height_emu=int(note_h_min),
            max_height_emu=int(note_h_max),
        )


def _add_bullet_slide(
    presentation: Presentation,
    header: str,
    bullets: list[str],
    *,
    sanitize_header: Callable[[Any], str],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
    max_bullets: int,
    palette: Palette | None = None,
) -> None:
    layout = _get_blank_layout(presentation)
    slide = presentation.slides.add_slide(layout)
    _clear_slide_text_shapes(slide)
    if palette:
        _apply_slide_background(slide, palette)
    _set_slide_title(slide, presentation, header, sanitize_header=sanitize_header)

    # Add accent underline beneath title for visual polish
    if palette:
        _add_underline_accent(slide, Inches(0.8), Inches(1.55), Inches(2.0), palette)

    lines = _clean_render_lines([str(x).strip() for x in bullets[:max_bullets] if str(x).strip()]) or ["No content available."]
    min_body_h = Inches(1.8)
    max_body_h = presentation.slide_height - Inches(2.2)
    body_box = slide.shapes.add_textbox(
        Inches(0.8), Inches(1.8), presentation.slide_width - Inches(1.6), min_body_h
    )
    _reshape_textbox_for_lines(
        body_box,
        lines,
        base=2.0,
        width_factor=70.0,
        min_height_emu=int(min_body_h),
        max_height_emu=int(max_body_h),
    )
    tf = body_box.text_frame
    _set_text_frame_padding(tf, top=10, bottom=10, left=8, right=8)
    _enable_text_autofit(tf)
    # Apply shadow for visual depth
    _apply_shadow(body_box, blur_pt=4, offset_pt=2, opacity=0.12)
    # 0.5 line spacing between bullets (~9pt for 18pt font)
    bullet_line_spacing = Pt(9)
    dynamic_font = _dynamic_body_font_size(lines)
    for idx, line in enumerate(lines):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.text = line if len(lines) == 1 else f"\u2022 {line}"
        p.font.size = dynamic_font
        if idx > 0:
            p.space_before = bullet_line_spacing


def build_presentation_bytes(
    synthesis: dict[str, Any],
    *,
    template_path: str | None,
    sanitize_text: Callable[[Any, int], str],
    sanitize_header: Callable[[Any], str],
    coerce_clean_list: Callable[[Any, int, int], list[str]],
    parse_numeric: Callable[[Any], float | None],
    max_bullets_per_slide: int,
    max_bullets_per_slide_blueprint: int,
    show_inferred_in_slide_deck: bool = False,
    palette_id: str | None = None,
) -> tuple[bytes, int, str]:
    """Render ppt_payload into a PPTX bytes blob.

    Attempts pptxgenjs (Node.js) first for higher-quality visual output.
    Falls back to python-pptx if Node.js/pptxgenjs is not available or fails.
    """
    title = str(synthesis.get("deck_title") or "Proposal PPT").strip() or "Proposal PPT"
    ppt_payload = synthesis.get("ppt_payload", [])
    if not isinstance(ppt_payload, list):
        ppt_payload = []

    # Apply enforcement BEFORE any rendering path (pptxgenjs or python-pptx)
    ppt_payload = apply_deck_enforcements(
        ppt_payload,
        coerce_list=lambda v: coerce_clean_list(v, 9999, 5000),
        sanitize_text=lambda v: sanitize_text(v, 40),
        sanitize_header=sanitize_header,
        parse_numeric=parse_numeric,
        partition_start_after_payload_index=2,
        partition_group_size=5,
        bullet_min_words=14,
    )
    # Update synthesis with enforced payload for downstream renderers
    synthesis = dict(synthesis)
    synthesis["ppt_payload"] = ppt_payload
    total_slides_est = max(1, len(ppt_payload))

    # ── Try pptxgenjs path (higher visual quality) ──────────────────────────
    try:
        from .pptxgen_bridge import is_pptxgenjs_available, render_with_pptxgenjs

        if is_pptxgenjs_available():
            palette = get_palette(palette_id or synthesis.get("palette_id"))
            palette_hex = {
                "primary": palette.primary,
                "secondary": palette.secondary,
                "accent": palette.accent,
                "bg": palette.bg,
                "text_dark": palette.text_dark,
                "text_light": palette.text_light,
            }
            pptx_bytes = render_with_pptxgenjs(
                synthesis,
                palette_hex=palette_hex,
                template_path=template_path,
                timeout_seconds=60,
            )
            if pptx_bytes:
                logger.info("pptxgenjs_render_used: slides=%s title=%s", total_slides_est, title)
                return pptx_bytes, total_slides_est, title
            logger.warning("pptxgenjs_render_returned_no_bytes_fallback: title=%s", title)
        else:
            logger.info("pptxgenjs_unavailable_fallback_to_python_pptx: title=%s", title)
    except Exception as exc:
        logger.warning("pptxgenjs_fallback_to_python_pptx: title=%s error=%s", title, str(exc))

    # ── Fallback: python-pptx rendering ─────────────────────────────────────
    palette = get_palette(palette_id or synthesis.get("palette_id"))
    presentation = _load_presentation(template_path)
    template_first_layout, template_last_layout = _get_template_first_last_layouts(presentation)
    _clear_existing_slides(presentation)

    title = str(synthesis.get("deck_title") or "Proposal PPT").strip() or "Proposal PPT"
    client_name = str(synthesis.get("client_name") or "").strip()
    # Title slide should show only topic + client name (no placeholder text).
    subtitle = client_name
    correlated = synthesis.get("correlated_summary") if isinstance(synthesis.get("correlated_summary"), dict) else None

    # Do not use template first layout for title slide because some templates
    # carry static master text (e.g., event footer/tagline) that should not appear.
    _add_title_slide(presentation, title, subtitle, sanitize_header=sanitize_header, template_first_layout=None, palette=palette)
    total_slides = 1

    # ppt_payload already enforced above (before pptxgenjs attempt)
    ppt_payload = synthesis.get("ppt_payload", [])
    if not isinstance(ppt_payload, list):
        ppt_payload = []

    def _is_real_bullet(b: str) -> bool:
        t = (b or "").strip()
        if not t or len(t) < 4:
            return False
        if _looks_instruction_like(t):
            return False
        return True

    def _coerce_list(value: Any) -> list[str]:
        lines, _ = _prepare_render_lines(value, show_inferred_prefix=show_inferred_in_slide_deck)
        return lines

    for slide in ppt_payload:
        if not isinstance(slide, dict):
            continue
        slide_type = str(slide.get("type", "bullet_standard")).strip().lower()
        header = sanitize_header(slide.get("header", "Slide"))
        inferred_present_on_payload = False

        bullets, bullets_inferred = _prepare_render_lines(
            slide.get("bullets"),
            show_inferred_prefix=show_inferred_in_slide_deck,
        )
        inferred_present_on_payload = inferred_present_on_payload or bullets_inferred
        if not bullets and isinstance(slide.get("content"), str) and slide.get("content", "").strip():
            bullets, content_inferred = _prepare_render_lines(
                slide["content"],
                show_inferred_prefix=show_inferred_in_slide_deck,
            )
            inferred_present_on_payload = inferred_present_on_payload or content_inferred
        slide["bullets"] = bullets

        if slide_type in ("bullet_standard", "bullets", "section") or slide_type not in (
            "partition", "two_column", "table", "image_with_text", "chart", "smartart", "closing"
        ):
            real_bullets = [b for b in bullets if _is_real_bullet(b)]
            if not real_bullets:
                continue
            # TOC/agenda slides: allow more bullets per slide so contents stay on one slide
            # Otherwise, dynamically compute based on content density
            if _looks_like_toc_header(header):
                bullets_per_chunk = 25
            else:
                bullets_per_chunk = max_bullets_for_content(bullets, slide_type=slide_type)
            bullet_chunks: list[list[str]] = []
            for i in range(0, len(bullets), bullets_per_chunk):
                bullet_chunks.append(bullets[i : i + bullets_per_chunk])
            slide["_bullet_chunks"] = bullet_chunks
            slide["_max_bullets_per_chunk"] = bullets_per_chunk
            slide["bullets"] = bullets
        elif slide_type == "two_column":
            columns = slide.get("columns") or []
            if isinstance(columns, list):
                normalized_columns: list[dict[str, Any]] = []
                for col in columns:
                    if not isinstance(col, dict):
                        continue
                    col_header = str(col.get("col_header") or col.get("title") or "Column").strip() or "Column"
                    col_bullets, col_inferred = _prepare_render_lines(
                        col.get("bullets"),
                        show_inferred_prefix=show_inferred_in_slide_deck,
                    )
                    inferred_present_on_payload = inferred_present_on_payload or col_inferred
                    normalized_columns.append({"col_header": col_header, "bullets": col_bullets})
                columns = normalized_columns
                slide["columns"] = columns
            if not columns or not any(isinstance(c, dict) and (c.get("col_header") or c.get("bullets")) for c in columns):
                continue
        elif slide_type == "table":
            if not slide.get("headers") and not slide.get("rows"):
                continue
        elif slide_type == "smartart":
            items, items_inferred = _prepare_render_lines(
                slide.get("items"),
                show_inferred_prefix=show_inferred_in_slide_deck,
            )
            inferred_present_on_payload = inferred_present_on_payload or items_inferred
            slide["items"] = items
            if not items:
                continue

        added = True
        created_slide = None
        slides_added_this_payload = 1
        footnote_added_for_payload = False

        if slide_type == "partition":
            _add_partition_slide(presentation, header, sanitize_header=sanitize_header, palette=palette)
            created_slide = presentation.slides[-1]
        elif slide_type == "two_column":
            columns = slide.get("columns", [])
            _add_two_column_slide(
                presentation,
                header,
                columns if isinstance(columns, list) else [],
                sanitize_header=sanitize_header,
                coerce_clean_list=coerce_clean_list,
                max_bullets=max_bullets_for_blueprint(bullets, slide_type="two_column"),
                palette=palette,
            )
            created_slide = presentation.slides[-1]
        elif slide_type == "table":
            headers_in = slide.get("headers", [])
            rows_in = slide.get("rows", [])
            _add_table_slide(
                presentation,
                header,
                headers_in if isinstance(headers_in, list) else [],
                rows_in if isinstance(rows_in, list) else [],
                sanitize_header=sanitize_header,
                sanitize_text=sanitize_text,
                coerce_clean_list=coerce_clean_list,
                palette=palette,
            )
            created_slide = presentation.slides[-1]
        elif slide_type == "image_with_text":
            image_added = _add_image_with_text_slide(
                presentation,
                header,
                str(slide.get("image_url", "")).strip(),
                str(slide.get("caption", "")).strip(),
                _coerce_list(slide.get("bullets")),
                sanitize_header=sanitize_header,
                sanitize_text=sanitize_text,
                coerce_clean_list=coerce_clean_list,
            )
            if not image_added:
                fallback_lines = _coerce_list(slide.get("bullets"))
                cap = sanitize_text(slide.get("caption"), 140)
                if cap:
                    fallback_lines = [cap, *fallback_lines]
                if fallback_lines:
                    img_limit = max_bullets_for_content(fallback_lines, slide_type="image_with_text")
                    _add_bullet_slide(
                        presentation,
                        header,
                        fallback_lines[:img_limit],
                        sanitize_header=sanitize_header,
                        coerce_clean_list=coerce_clean_list,
                        max_bullets=img_limit,
                        palette=palette,
                    )
                    created_slide = presentation.slides[-1]
                else:
                    added = False
            else:
                created_slide = presentation.slides[-1]
        elif slide_type == "chart":
            chart_bullets, chart_inferred = _prepare_render_lines(
                slide.get("bullets"),
                show_inferred_prefix=show_inferred_in_slide_deck,
            )
            inferred_present_on_payload = inferred_present_on_payload or chart_inferred
            _add_chart_slide(
                presentation,
                header,
                str(slide.get("chart_type", "bar")).strip().lower() or "bar",
                slide.get("chart_data") if isinstance(slide.get("chart_data"), dict) else {},
                chart_bullets,
                sanitize_header=sanitize_header,
                sanitize_text=sanitize_text,
                parse_numeric=parse_numeric,
                coerce_clean_list=coerce_clean_list,
                palette=palette,
            )
            created_slide = presentation.slides[-1]
        elif slide_type == "smartart":
            items = _coerce_list(slide.get("items"))
            add_smartart_slide(
                presentation,
                header,
                items,
                str(slide.get("diagram_type", "process")).strip().lower(),
                clear_slide_text_shapes=_clear_slide_text_shapes,
                set_slide_title=lambda s, pres, h: _set_slide_title(s, pres, h, sanitize_header=sanitize_header),
            )
            created_slide = presentation.slides[-1]
        elif slide_type == "closing":
            _add_closing_slide(presentation, header or "Thank you for your time.", sanitize_header=sanitize_header, template_last_layout=template_last_layout, palette=palette)
            created_slide = presentation.slides[-1]
        else:
            bullet_chunks = slide.get("_bullet_chunks")
            if bullet_chunks:
                num_chunks = len(bullet_chunks)
                slides_added_this_payload = num_chunks
                chunk_max_bullets = slide.get("_max_bullets_per_chunk", max_bullets_for_content(bullets, slide_type=slide_type))
                for idx, chunk in enumerate(bullet_chunks):
                    part_header = f"{header} ({idx + 1}/{num_chunks})" if num_chunks > 1 else header
                    _add_bullet_slide(
                        presentation,
                        part_header,
                        chunk,
                        sanitize_header=sanitize_header,
                        coerce_clean_list=coerce_clean_list,
                        max_bullets=chunk_max_bullets,
                        palette=palette,
                    )
                    created_slide = presentation.slides[-1]
                    chunk_has_inferred = any(str(x).strip().startswith("* ") for x in chunk)
                    if show_inferred_in_slide_deck and chunk_has_inferred:
                        _add_inferred_footnote(created_slide, presentation)
                        footnote_added_for_payload = True
                if num_chunks > 1:
                    created_slide = None
            else:
                dynamic_limit = max_bullets_for_content(bullets, slide_type=slide_type)
                _add_bullet_slide(
                    presentation,
                    header,
                    bullets[:dynamic_limit],
                    sanitize_header=sanitize_header,
                    coerce_clean_list=coerce_clean_list,
                    max_bullets=dynamic_limit,
                    palette=palette,
                )
                created_slide = presentation.slides[-1]

        if (
            show_inferred_in_slide_deck
            and created_slide is not None
            and inferred_present_on_payload
            and not footnote_added_for_payload
        ):
            _add_inferred_footnote(created_slide, presentation)

        slide_notes = str(slide.get("speaker_notes") or "").strip()
        if created_slide is not None and slide_notes:
            _add_speaker_notes(created_slide, slide_notes)

        if created_slide is not None and slide_type != "partition":
            _add_slide_number(created_slide, presentation, total_slides + 1)

        if added:
            total_slides += slides_added_this_payload

    if total_slides == 1 and isinstance(correlated, dict):
        fallback_bullets = _coerce_list(correlated.get("current_state"))
        _add_bullet_slide(
            presentation,
            "Current State",
            fallback_bullets,
            sanitize_header=sanitize_header,
            coerce_clean_list=coerce_clean_list,
            max_bullets=max_bullets_for_content(fallback_bullets, slide_type="bullet_standard"),
            palette=palette,
        )
        total_slides += 1

    try:
        from .validation import validate_deck
        issues = validate_deck(presentation)
        if issues:
            logger.info("ppt_validation_issues: count=%s issues=%s", len(issues), issues[:10])
    except Exception:
        pass

    buffer = BytesIO()
    presentation.save(buffer)
    return buffer.getvalue(), total_slides, title

