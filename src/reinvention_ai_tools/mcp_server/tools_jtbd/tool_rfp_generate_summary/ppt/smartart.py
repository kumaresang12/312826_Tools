from __future__ import annotations

import math
import re
from typing import Any, Callable

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt


def _apply_smartart_shadow(shape, *, blur_pt: int = 5, offset_pt: int = 2, opacity: float = 0.15) -> None:
    """Apply an outer drop shadow to SmartArt shapes for visual depth."""
    try:
        from pptx.oxml import parse_xml

        sp = shape._element
        spPr = sp.find(qn("p:spPr"))
        if spPr is None:
            spPr = sp.find(qn("a:spPr"))
        if spPr is None:
            return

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



def fit_process_text(text: str, *, line_width: int = 28) -> str:
    """Format text for SmartArt boxes with word-wrapping and no truncation."""
    clean = str(text or "").strip()
    if not clean:
        return ""
    words = clean.split()
    lines: list[str] = []
    current = ""
    for w in words:
        cand = (current + " " + w).strip()
        if len(cand) <= line_width:
            current = cand
        else:
            if current:
                lines.append(current)
            current = w
    if current:
        lines.append(current)
    return "\n".join(lines).strip()


def _shape_width_inches(width_emu: int) -> float:
    try:
        return float(width_emu) / float(Inches(1))
    except Exception:
        return 3.0


def _estimate_wrapped_lines(text: str, *, width_emu: int) -> int:
    clean = str(text or "").strip()
    if not clean:
        return 1
    width_in = _shape_width_inches(width_emu)
    chars_per_line = max(14, int(width_in * 6.5))
    return max(1, math.ceil(len(clean) / chars_per_line))


def _dynamic_font_size_for_lines(wrapped_lines: int, *, max_pt: int = 14, min_pt: int = 12) -> Pt:
    if wrapped_lines <= 4:
        return Pt(max_pt)
    if wrapped_lines >= 14:
        return Pt(min_pt)
    ratio = (14 - wrapped_lines) / (14 - 4)
    return Pt(min_pt + (max_pt - min_pt) * ratio)


def add_smartart_process_slide(
    presentation: Presentation,
    header: str,
    items: list[str],
    diagram_type: str,
    *,
    clear_slide_text_shapes: Callable[[Any], None],
    set_slide_title: Callable[[Any, Presentation, str], None],
) -> None:
    layout = presentation.slide_layouts[5] if len(presentation.slide_layouts) > 5 else presentation.slide_layouts[1]
    slide = presentation.slides.add_slide(layout)
    clear_slide_text_shapes(slide)
    set_slide_title(slide, presentation, header)

    steps = items[:4] if items else ["Step 1", "Step 2", "Step 3", "Step 4"]
    top = Inches(2.0)
    left = Inches(0.6)
    gap = Inches(0.25)
    width = (presentation.slide_width - Inches(1.2) - gap * (len(steps) - 1)) / len(steps)
    min_height = Inches(1.9)
    max_height = max(min_height, presentation.slide_height - top - Inches(0.6))
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if diagram_type == "process" else MSO_SHAPE.ROUNDED_RECTANGLE
    palette = [
        RGBColor(115, 115, 115),   # grey
        RGBColor(56, 88, 152),     # blue
        RGBColor(106, 78, 168),    # violet
    ]

    max_lines_needed = 1
    for item in steps:
        max_lines_needed = max(max_lines_needed, _estimate_wrapped_lines(item, width_emu=int(width)))
    est_height = Inches(1.2 + min(8.0, max_lines_needed * 0.45))
    height = max(min_height, min(max_height, est_height))
    line_width = max(14, int(_shape_width_inches(int(width)) * 6.5))
    font_size = _dynamic_font_size_for_lines(max_lines_needed, max_pt=13, min_pt=12)

    for idx, item in enumerate(steps):
        x = left + (width + gap) * idx
        shape = slide.shapes.add_shape(shape_type, x, top, width, height)
        shape.fill.solid()
        shape.fill.fore_color.rgb = palette[idx % len(palette)]
        shape.line.color.rgb = RGBColor(255, 255, 255)
        shape.line.width = Pt(1.5)
        _apply_smartart_shadow(shape)
        tf = shape.text_frame
        tf.clear()
        tf.margin_top = Pt(14)
        tf.margin_bottom = Pt(14)
        tf.margin_left = Pt(12)
        tf.margin_right = Pt(12)
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        text_raw = str(item or "").strip()
        label_missing = not re.match(r"^\s*(phase|step)\s*\d+\b", text_raw, flags=re.IGNORECASE)
        if label_missing:
            text_raw = f"Phase {idx + 1}: {text_raw}"
        tf.text = fit_process_text(text_raw, line_width=line_width)
        _font_size = font_size
        _color = RGBColor(255, 255, 255)
        _line_spacing = Pt(4)
        for pidx, para in enumerate(tf.paragraphs):
            para.alignment = PP_ALIGN.CENTER
            para.font.size = _font_size
            if pidx > 0:
                para.space_before = _line_spacing
            para.font.bold = True
            para.font.color.rgb = _color
            for run in para.runs:
                run.font.size = _font_size
                run.font.bold = True
                run.font.color.rgb = _color


def add_smartart_cycle_slide(
    presentation: Presentation,
    header: str,
    items: list[str],
    *,
    clear_slide_text_shapes: Callable[[Any], None],
    set_slide_title: Callable[[Any, Presentation, str], None],
) -> None:
    """Simulate a 'cycle' SmartArt using 4–6 nodes and arrow connectors."""
    layout = presentation.slide_layouts[5] if len(presentation.slide_layouts) > 5 else presentation.slide_layouts[1]
    slide = presentation.slides.add_slide(layout)
    clear_slide_text_shapes(slide)
    set_slide_title(slide, presentation, header)

    steps = items[:6] if items else ["Step 1", "Step 2", "Step 3", "Step 4"]
    n = max(4, min(len(steps), 6))
    steps = steps[:n]

    top = Inches(1.9)
    left = Inches(1.0)
    w = Inches(3.4) if n <= 4 else Inches(2.6)
    h = Inches(1.2)
    x_gap = Inches(0.55)
    y_gap = Inches(0.55)

    palette = [
        RGBColor(56, 88, 152),     # blue
        RGBColor(106, 78, 168),    # violet
        RGBColor(115, 115, 115),   # grey
    ]

    if n <= 4:
        positions = [(0, 0), (1, 0), (1, 1), (0, 1)]
    else:
        positions = [(0, 0), (1, 0), (2, 0), (2, 1), (1, 1), (0, 1)]

    boxes = []
    for idx, item in enumerate(steps):
        gx, gy = positions[idx]
        x = left + (w + x_gap) * gx
        y = top + (h + y_gap) * gy
        shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, y, w, h)
        shape.fill.solid()
        shape.fill.fore_color.rgb = palette[idx % len(palette)]
        shape.line.color.rgb = RGBColor(255, 255, 255)
        shape.line.width = Pt(1.5)
        _apply_smartart_shadow(shape)
        tf = shape.text_frame
        tf.clear()
        tf.margin_top = Pt(12)
        tf.margin_bottom = Pt(12)
        tf.margin_left = Pt(10)
        tf.margin_right = Pt(10)
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        line_width = max(14, int(_shape_width_inches(int(w)) * 6.2))
        tf.text = fit_process_text(item, line_width=line_width)
        wrapped = _estimate_wrapped_lines(item, width_emu=int(w))
        size = _dynamic_font_size_for_lines(wrapped, max_pt=13, min_pt=12)
        _line_spacing = Pt(4)
        for pidx, para in enumerate(tf.paragraphs):
            para.alignment = PP_ALIGN.CENTER
            if pidx > 0:
                para.space_before = _line_spacing
            para.font.size = size
            para.font.bold = True
            para.font.color.rgb = RGBColor(255, 255, 255)
            for run in para.runs:
                run.font.size = size
                run.font.bold = True
                run.font.color.rgb = RGBColor(255, 255, 255)
        boxes.append(shape)

    for i in range(len(boxes)):
        a = boxes[i]
        b = boxes[(i + 1) % len(boxes)]
        try:
            ax = int(a.left + a.width)
            ay = int(a.top + a.height / 2)
            bx = int(b.left)
            by = int(b.top + b.height / 2)
            conn = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, ax, ay, bx, by)
            conn.line.color.rgb = RGBColor(160, 160, 160)
            conn.line.width = Pt(2)
        except Exception:
            continue


def add_smartart_pyramid_slide(
    presentation: Presentation,
    header: str,
    items: list[str],
    *,
    clear_slide_text_shapes: Callable[[Any], None],
    set_slide_title: Callable[[Any, Presentation, str], None],
) -> None:
    """Simulate a 'pyramid' SmartArt using stacked trapezoids (3–5 levels)."""
    layout = presentation.slide_layouts[5] if len(presentation.slide_layouts) > 5 else presentation.slide_layouts[1]
    slide = presentation.slides.add_slide(layout)
    clear_slide_text_shapes(slide)
    set_slide_title(slide, presentation, header)

    levels = items[:5] if items else ["Level 1", "Level 2", "Level 3"]
    n = max(3, min(len(levels), 5))
    levels = levels[:n]

    top = Inches(1.75)
    max_w = presentation.slide_width - Inches(2.0)
    min_w = max_w * 0.45
    y_gap = Inches(0.12)
    left_center = presentation.slide_width / 2

    palette = [
        RGBColor(106, 78, 168),    # violet
        RGBColor(56, 88, 152),     # blue
        RGBColor(115, 115, 115),   # grey
    ]

    widths: list[int] = []
    lines_needed: list[int] = []
    for idx, txt in enumerate(reversed(levels)):
        frac = idx / max(n - 1, 1)
        w = int(min_w + (max_w - min_w) * frac)
        widths.append(w)
        lines_needed.append(_estimate_wrapped_lines(txt, width_emu=w))

    raw_heights: list[float] = []
    for ln in lines_needed:
        raw_heights.append(float(Inches(0.78 + min(1.9, ln * 0.28))))
    total_raw = sum(raw_heights) + float(y_gap) * (n - 1)
    available_h = float(presentation.slide_height - top - Inches(0.35))
    scale = min(1.0, available_h / total_raw) if total_raw > 0 else 1.0
    scaled_heights = [max(float(Inches(0.9)), h * scale) for h in raw_heights]

    y_cursor = top
    for idx, txt in enumerate(reversed(levels)):
        w = widths[idx]
        x = int(left_center - (w / 2))
        h = int(scaled_heights[idx])
        y = int(y_cursor)
        shape = slide.shapes.add_shape(MSO_SHAPE.TRAPEZOID, x, y, w, h)
        y_cursor = y_cursor + h + y_gap
        shape.fill.solid()
        shape.fill.fore_color.rgb = palette[idx % len(palette)]
        shape.line.color.rgb = RGBColor(255, 255, 255)
        shape.line.width = Pt(1.5)
        _apply_smartart_shadow(shape)
        tf = shape.text_frame
        tf.clear()
        tf.margin_top = Pt(10)
        tf.margin_bottom = Pt(10)
        tf.margin_left = Pt(8)
        tf.margin_right = Pt(8)
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        line_width = max(14, int(_shape_width_inches(int(w)) * 6.6))
        tf.text = fit_process_text(txt, line_width=line_width)
        wrapped = _estimate_wrapped_lines(txt, width_emu=int(w))
        size = _dynamic_font_size_for_lines(wrapped, max_pt=14, min_pt=12)
        _line_spacing = Pt(4)
        for pidx, para in enumerate(tf.paragraphs):
            para.alignment = PP_ALIGN.CENTER
            if pidx > 0:
                para.space_before = _line_spacing
            para.font.size = size
            para.font.bold = True
            para.font.color.rgb = RGBColor(255, 255, 255)
            for run in para.runs:
                run.font.size = size
                run.font.bold = True
                run.font.color.rgb = RGBColor(255, 255, 255)


def add_smartart_matrix_slide(
    presentation: Presentation,
    header: str,
    items: list[str],
    *,
    clear_slide_text_shapes: Callable[[Any], None],
    set_slide_title: Callable[[Any, Presentation, str], None],
) -> None:
    """Simulate a 'matrix' SmartArt using adaptive grids (3x1, 2x2, 3x2, 3x3)."""
    layout = presentation.slide_layouts[5] if len(presentation.slide_layouts) > 5 else presentation.slide_layouts[1]
    slide = presentation.slides.add_slide(layout)
    clear_slide_text_shapes(slide)
    set_slide_title(slide, presentation, header)

    vals = [str(x).strip() for x in (items or []) if str(x or "").strip()][:9]
    if not vals:
        vals = ["Quadrant 1", "Quadrant 2", "Quadrant 3", "Quadrant 4"]

    count = len(vals)
    if count <= 3:
        cols, rows = 3, 1
    elif count <= 4:
        cols, rows = 2, 2
    elif count <= 6:
        cols, rows = 3, 2
    else:
        cols, rows = 3, 3

    left = Inches(0.9)
    top = Inches(1.9)
    gap = Inches(0.18)
    total_w = presentation.slide_width - Inches(1.8) - gap * (cols - 1)
    total_h = presentation.slide_height - Inches(3.0) - gap * (rows - 1)
    cell_w = total_w / cols
    cell_h = min(total_h / rows, Inches(1.6))

    palette = [
        RGBColor(56, 88, 152),     # blue
        RGBColor(106, 78, 168),    # violet
        RGBColor(115, 115, 115),   # grey
    ]

    for idx, txt in enumerate(vals):
        r = idx // cols
        c = idx % cols
        x = left + (cell_w + gap) * c
        y = top + (cell_h + gap) * r
        shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, y, cell_w, cell_h)
        shape.fill.solid()
        shape.fill.fore_color.rgb = palette[idx % len(palette)]
        shape.line.color.rgb = RGBColor(255, 255, 255)
        shape.line.width = Pt(1.2)
        _apply_smartart_shadow(shape)
        tf = shape.text_frame
        tf.clear()
        tf.margin_top = Pt(10)
        tf.margin_bottom = Pt(10)
        tf.margin_left = Pt(8)
        tf.margin_right = Pt(8)
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        line_width = max(12, int(_shape_width_inches(int(cell_w)) * 6.2))
        tf.text = fit_process_text(txt, line_width=line_width)
        wrapped = _estimate_wrapped_lines(txt, width_emu=int(cell_w))
        size = _dynamic_font_size_for_lines(wrapped, max_pt=(12 if rows >= 3 else 14), min_pt=12)
        _line_spacing = Pt(3)
        for pidx, para in enumerate(tf.paragraphs):
            para.alignment = PP_ALIGN.CENTER
            if pidx > 0:
                para.space_before = _line_spacing
            para.font.size = size
            para.font.bold = True
            para.font.color.rgb = RGBColor(255, 255, 255)
            for run in para.runs:
                run.font.size = size
                run.font.bold = True
                run.font.color.rgb = RGBColor(255, 255, 255)


def add_smartart_slide(
    presentation: Presentation,
    header: str,
    items: list[str],
    diagram_type: str,
    *,
    clear_slide_text_shapes: Callable[[Any], None],
    set_slide_title: Callable[[Any, Presentation, str], None],
) -> None:
    """Dispatch SmartArt simulation based on diagram_type."""
    dt = str(diagram_type or "process").strip().lower()
    if dt == "cycle":
        return add_smartart_cycle_slide(
            presentation,
            header,
            items,
            clear_slide_text_shapes=clear_slide_text_shapes,
            set_slide_title=set_slide_title,
        )
    if dt == "pyramid":
        return add_smartart_pyramid_slide(
            presentation,
            header,
            items,
            clear_slide_text_shapes=clear_slide_text_shapes,
            set_slide_title=set_slide_title,
        )
    if dt == "matrix":
        return add_smartart_matrix_slide(
            presentation,
            header,
            items,
            clear_slide_text_shapes=clear_slide_text_shapes,
            set_slide_title=set_slide_title,
        )
    return add_smartart_process_slide(
        presentation,
        header,
        items,
        dt,
        clear_slide_text_shapes=clear_slide_text_shapes,
        set_slide_title=set_slide_title,
    )

