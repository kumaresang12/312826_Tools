from __future__ import annotations

import logging
from typing import Any

from pptx import Presentation
from pptx.util import Inches, Pt

logger = logging.getLogger(__name__)


def validate_deck(
    presentation: Presentation,
    *,
    strict: bool = False,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    slide_width = presentation.slide_width
    slide_height = presentation.slide_height

    for slide_idx, slide in enumerate(presentation.slides, start=1):
        issues.extend(_check_bounds(slide, slide_idx, slide_width, slide_height))
        issues.extend(_check_overlaps(slide, slide_idx))
        issues.extend(_check_font_minimums(slide, slide_idx, slide_height=slide_height))
        issues.extend(_check_bullet_caps(slide, slide_idx))

    for issue in issues:
        if issue["severity"] == "warning":
            logger.warning(
                "Slide %d, shape %r: %s – %s",
                issue["slide"],
                issue["shape"],
                issue["issue"],
                issue["detail"],
            )

    if strict:
        errors = [i for i in issues if i["severity"] == "error"]
        if errors:
            summary = "; ".join(
                f"Slide {e['slide']} {e['shape']}: {e['issue']}" for e in errors
            )
            raise ValueError(f"Deck validation failed with {len(errors)} error(s): {summary}")

    return issues


def _check_bounds(
    slide,
    slide_idx: int,
    slide_width: int,
    slide_height: int,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for shape in slide.shapes:
        right_edge = shape.left + shape.width
        bottom_edge = shape.top + shape.height

        if right_edge > slide_width:
            issues.append({
                "slide": slide_idx,
                "shape": shape.name,
                "issue": "exceeds right edge",
                "severity": "error",
                "detail": (
                    f"shape right edge {right_edge} > slide width {slide_width} "
                    f"(overflow: {right_edge - slide_width} EMU)"
                ),
            })

        if bottom_edge > slide_height:
            issues.append({
                "slide": slide_idx,
                "shape": shape.name,
                "issue": "exceeds bottom edge",
                "severity": "error",
                "detail": (
                    f"shape bottom edge {bottom_edge} > slide height {slide_height} "
                    f"(overflow: {bottom_edge - slide_height} EMU)"
                ),
            })

    return issues


def _shapes_overlap(s1, s2) -> bool:
    r1_left, r1_top = s1.left, s1.top
    r1_right, r1_bottom = r1_left + s1.width, r1_top + s1.height
    r2_left, r2_top = s2.left, s2.top
    r2_right, r2_bottom = r2_left + s2.width, r2_top + s2.height

    return (
        r1_left < r2_right
        and r1_right > r2_left
        and r1_top < r2_bottom
        and r1_bottom > r2_top
    )


def _check_overlaps(slide, slide_idx: int) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    shapes = list(slide.shapes)

    for i in range(len(shapes)):
        for j in range(i + 1, len(shapes)):
            s1, s2 = shapes[i], shapes[j]
            if not _shapes_overlap(s1, s2):
                continue

            ix_left = max(s1.left, s2.left)
            ix_top = max(s1.top, s2.top)
            ix_right = min(s1.left + s1.width, s2.left + s2.width)
            ix_bottom = min(s1.top + s1.height, s2.top + s2.height)
            ix_area = (ix_right - ix_left) * (ix_bottom - ix_top)

            area1 = s1.width * s1.height
            area2 = s2.width * s2.height
            smaller_area = min(area1, area2)

            # Skip trivial overlaps (< 5% of smaller shape) to avoid false positives from borders
            if smaller_area == 0 or ix_area / smaller_area <= 0.05:
                continue

            pct = ix_area / smaller_area * 100
            issues.append({
                "slide": slide_idx,
                "shape": f"{s1.name} & {s2.name}",
                "issue": "shapes overlap",
                "severity": "warning",
                "detail": f"intersection is {pct:.1f}% of the smaller shape area",
            })

    return issues


def _check_font_minimums(
    slide,
    slide_idx: int,
    *,
    slide_height: int = 0,
    min_body_pt: float = 14.0,
    min_footnote_pt: float = 8.0,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []

    for shape in slide.shapes:
        if not shape.has_text_frame:
            continue

        # Shapes in the bottom quarter get the footnote threshold
        is_bottom_shape = slide_height > 0 and (shape.top + shape.height) > slide_height * 0.75

        for para in shape.text_frame.paragraphs:
            for run in para.runs:
                if run.font.size is None:
                    continue
                font_pt = run.font.size.pt
                threshold = min_footnote_pt if is_bottom_shape else min_body_pt

                if font_pt < threshold:
                    issues.append({
                        "slide": slide_idx,
                        "shape": shape.name,
                        "issue": "font too small",
                        "severity": "warning",
                        "detail": (
                            f"{font_pt}pt < {threshold}pt minimum"
                            f"{' (footnote zone)' if is_bottom_shape else ''}"
                        ),
                    })

    return issues


def _check_bullet_caps(
    slide,
    slide_idx: int,
    *,
    max_bullets: int = 7,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for shape in slide.shapes:
        if not shape.has_text_frame:
            continue

        para_count = len(shape.text_frame.paragraphs)
        if para_count > max_bullets:
            issues.append({
                "slide": slide_idx,
                "shape": shape.name,
                "issue": "too many bullet points",
                "severity": "warning",
                "detail": f"{para_count} paragraphs exceeds cap of {max_bullets}",
            })

    return issues
