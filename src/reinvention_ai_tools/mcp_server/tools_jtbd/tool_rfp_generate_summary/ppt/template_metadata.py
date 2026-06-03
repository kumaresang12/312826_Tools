"""Extract branding metadata from a PPTX/POTX template and cache it as JSON.

Extracts:
- Color scheme (primary, accent, background colors from theme)
- Logo images (base64 encoded) from the first and last slide masters
- Background images/fill from slide layouts
- Font family preferences

The extracted metadata is saved alongside the template as `<filename>.meta.json`
so subsequent renders can skip re-extraction.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from io import BytesIO
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.oxml.ns import qn

logger = logging.getLogger(__name__)


def _file_hash(path: str) -> str:
    """Compute SHA256 of a file for cache invalidation."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _extract_theme_colors(presentation: Presentation) -> dict[str, str]:
    """Extract color scheme from the presentation theme XML."""
    colors: dict[str, str] = {}
    try:
        theme = presentation.slide_masters[0].slide_layouts[0].slide_master.element
        # Navigate to a:theme -> a:themeElements -> a:clrScheme
        theme_elem = theme.find(f".//{qn('a:clrScheme')}")
        if theme_elem is None:
            # Try from slide master's theme part
            master = presentation.slide_masters[0]
            theme_part = master.part.slide_master.element
            theme_elem = theme_part.find(f".//{qn('a:clrScheme')}")

        if theme_elem is not None:
            color_map = {
                "dk1": "text_dark",
                "dk2": "text_secondary",
                "lt1": "bg_light",
                "lt2": "bg_secondary",
                "accent1": "primary",
                "accent2": "secondary",
                "accent3": "accent",
                "accent4": "accent2",
                "accent5": "accent3",
                "accent6": "accent4",
                "hlink": "hyperlink",
            }
            for child in theme_elem:
                tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                if tag in color_map:
                    # Get srgbClr or sysClr
                    srgb = child.find(qn("a:srgbClr"))
                    if srgb is not None:
                        colors[color_map[tag]] = srgb.get("val", "")
                    else:
                        sys_clr = child.find(qn("a:sysClr"))
                        if sys_clr is not None:
                            colors[color_map[tag]] = sys_clr.get("lastClr", "")
    except Exception as exc:
        logger.debug("theme_color_extraction_failed error=%s", str(exc))

    return colors


def _extract_fonts(presentation: Presentation) -> dict[str, str]:
    """Extract font families from theme."""
    fonts: dict[str, str] = {}
    try:
        master = presentation.slide_masters[0]
        theme_elem = master.element.find(f".//{qn('a:fontScheme')}")
        if theme_elem is not None:
            major = theme_elem.find(f"{qn('a:majorFont')}/{qn('a:latin')}")
            minor = theme_elem.find(f"{qn('a:minorFont')}/{qn('a:latin')}")
            if major is not None:
                fonts["heading"] = major.get("typeface", "")
            if minor is not None:
                fonts["body"] = minor.get("typeface", "")
    except Exception as exc:
        logger.debug("font_extraction_failed error=%s", str(exc))
    return fonts


def _extract_images_from_slide(slide_or_layout) -> list[dict[str, Any]]:
    """Extract images from a slide/layout as base64 with position info."""
    images: list[dict[str, Any]] = []
    try:
        for shape in slide_or_layout.shapes:
            if shape.shape_type == 13:  # MSO_SHAPE_TYPE.PICTURE
                try:
                    image = shape.image
                    img_bytes = image.blob
                    ext = image.content_type.split("/")[-1] if image.content_type else "png"
                    if ext == "jpeg":
                        ext = "jpg"

                    # Only include reasonably sized images (likely logos, not full-slide backgrounds)
                    if len(img_bytes) > 5_000_000:
                        continue

                    b64 = base64.b64encode(img_bytes).decode("ascii")
                    images.append({
                        "data": b64,
                        "ext": ext,
                        "content_type": image.content_type or f"image/{ext}",
                        "x": float(shape.left) / 914400 if shape.left else 0,
                        "y": float(shape.top) / 914400 if shape.top else 0,
                        "w": float(shape.width) / 914400 if shape.width else 1,
                        "h": float(shape.height) / 914400 if shape.height else 1,
                    })
                except Exception:
                    continue
    except Exception:
        pass
    return images


def _extract_background(slide_or_layout) -> dict[str, Any] | None:
    """Extract background fill info from a slide/layout."""
    try:
        bg = slide_or_layout.background
        fill = bg.fill
        if fill.type is not None:
            fill_type = str(fill.type).split(".")[-1].lower() if fill.type else None

            if fill_type == "solid":
                color = fill.fore_color.rgb
                return {"type": "solid", "color": str(color)}

            elif fill_type == "gradient":
                stops = []
                for stop in fill.gradient_stops:
                    stops.append({
                        "color": str(stop.color.rgb),
                        "position": float(stop.position),
                    })
                return {
                    "type": "gradient",
                    "angle": float(fill.gradient_angle) if fill.gradient_angle else 0,
                    "stops": stops,
                }

            # Background image (picture fill)
            elif fill_type in ("picture", "background"):
                # Try to get the image blob
                try:
                    bg_elem = slide_or_layout.background._element
                    blip = bg_elem.find(f".//{qn('a:blip')}")
                    if blip is not None:
                        r_embed = blip.get(qn("r:embed"))
                        if r_embed:
                            part = slide_or_layout.part.related_parts.get(r_embed)
                            if part:
                                img_bytes = part.blob
                                b64 = base64.b64encode(img_bytes).decode("ascii")
                                ct = part.content_type or "image/png"
                                return {
                                    "type": "image",
                                    "data": b64,
                                    "content_type": ct,
                                }
                except Exception:
                    pass
    except Exception:
        pass
    return None


def extract_template_metadata(template_path: str) -> dict[str, Any]:
    """Extract all branding metadata from a PPTX/POTX template.

    Returns a dict with: colors, fonts, logos, backgrounds, slide_dimensions.
    """
    prs = Presentation(template_path)

    metadata: dict[str, Any] = {
        "source_file": os.path.basename(template_path),
        "file_hash": _file_hash(template_path),
        "slide_width": float(prs.slide_width) / 914400,
        "slide_height": float(prs.slide_height) / 914400,
        "colors": _extract_theme_colors(prs),
        "fonts": _extract_fonts(prs),
        "logos": [],
        "backgrounds": {
            "title": None,
            "content": None,
            "section": None,
        },
    }

    # Extract logos from slide masters
    for master in prs.slide_masters:
        master_images = _extract_images_from_slide(master)
        # Small images on masters are typically logos
        for img in master_images:
            if img["w"] < 3.0 and img["h"] < 2.0:
                metadata["logos"].append(img)
                break  # Take first logo-sized image per master

    # Extract backgrounds from first few layouts
    layouts = list(prs.slide_layouts)
    if layouts:
        # Title layout (usually first)
        metadata["backgrounds"]["title"] = _extract_background(layouts[0])

        # Content layout (usually second)
        if len(layouts) > 1:
            metadata["backgrounds"]["content"] = _extract_background(layouts[1])

        # Section/partition layout (usually layout 2 or 5)
        section_idx = min(5, len(layouts) - 1) if len(layouts) > 2 else 0
        metadata["backgrounds"]["section"] = _extract_background(layouts[section_idx])

    # Also extract from actual slides if template has sample slides
    slides = list(prs.slides)
    if slides:
        # First slide images are likely logos/branding
        first_slide_images = _extract_images_from_slide(slides[0])
        for img in first_slide_images:
            if img["w"] < 3.0 and img["h"] < 2.0 and len(metadata["logos"]) < 3:
                # Avoid duplicates by size/position
                is_dup = any(
                    abs(l["x"] - img["x"]) < 0.1 and abs(l["y"] - img["y"]) < 0.1
                    for l in metadata["logos"]
                )
                if not is_dup:
                    metadata["logos"].append(img)

    return metadata


def get_or_extract_metadata(template_path: str) -> dict[str, Any] | None:
    """Get cached metadata or extract fresh from template.

    Saves extracted metadata as `<template_name>.meta.json` in the same directory
    as the template. Subsequent calls return the cached version unless the template
    file has changed (detected via SHA256 hash).
    """
    if not template_path or not os.path.isfile(template_path):
        return None

    template_dir = os.path.dirname(template_path)
    template_name = os.path.splitext(os.path.basename(template_path))[0]
    meta_path = os.path.join(template_dir, f"{template_name}.meta.json")

    # Check if cached metadata exists and is still valid
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            # Validate hash matches
            current_hash = _file_hash(template_path)
            if cached.get("file_hash") == current_hash:
                logger.debug("template_metadata_cache_hit path=%s", meta_path)
                return cached
            logger.info("template_metadata_cache_stale path=%s", meta_path)
        except Exception:
            pass

    # Extract fresh metadata
    try:
        metadata = extract_template_metadata(template_path)
    except Exception as exc:
        logger.warning("template_metadata_extraction_failed error=%s path=%s", str(exc), template_path)
        return None

    # Save to cache
    try:
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(metadata, f, indent=2, ensure_ascii=False)
        logger.info("template_metadata_cached path=%s", meta_path)
    except Exception as exc:
        logger.debug("template_metadata_save_failed error=%s", str(exc))

    return metadata
