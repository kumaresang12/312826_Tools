"""Bridge to pptxgenjs renderer via Node.js subprocess.

When Node.js + pptxgenjs are available in the container, this module renders
presentations using pptxgenjs for higher visual quality (gradients, shadows,
modern charts). Falls back to python-pptx if Node.js is not available.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

_SCRIPT_PATH = Path(__file__).parent / "pptxgen_render.js"
_NODE_BIN = shutil.which("node")


def is_pptxgenjs_available() -> bool:
    """Check if Node.js and pptxgenjs are available in the environment."""
    if not _NODE_BIN:
        return False
    if not _SCRIPT_PATH.exists():
        return False
    try:
        npm_root = None
        try:
            npm_proc = subprocess.run(
                ["npm", "root", "-g"],
                capture_output=True,
                timeout=10,
                text=True,
            )
            if npm_proc.returncode == 0:
                npm_root = (npm_proc.stdout or "").strip()
        except Exception:
            npm_root = None

        env = os.environ.copy()
        if npm_root:
            env["NODE_PATH"] = (
                f"{npm_root}{os.pathsep}{env.get('NODE_PATH', '')}" if env.get("NODE_PATH") else npm_root
            )

        result = subprocess.run(
            [
                _NODE_BIN,
                "-e",
                (
                    "try { require('pptxgenjs'); process.exit(0); } "
                    "catch(e) { const cp=require('child_process'); const path=require('path'); "
                    "const g=cp.execSync('npm root -g').toString().trim(); require(path.join(g,'pptxgenjs')); process.exit(0); }"
                ),
            ],
            capture_output=True,
            timeout=10,
            env=env,
        )
        return result.returncode == 0
    except Exception:
        return False


def _synthesis_to_pptxgen_input(
    synthesis: dict[str, Any],
    *,
    palette_hex: dict[str, str] | None = None,
    template_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert internal synthesis dict to pptxgenjs renderer input format."""
    payload = {
        "deck_title": synthesis.get("deck_title", "Presentation"),
        "client_name": synthesis.get("client_name", ""),
        "palette": palette_hex,
        "ppt_payload": synthesis.get("ppt_payload", []),
    }
    if template_metadata:
        payload["template_metadata"] = template_metadata
    return payload


def render_with_pptxgenjs(
    synthesis: dict[str, Any],
    *,
    palette_hex: dict[str, str] | None = None,
    template_path: str | None = None,
    timeout_seconds: int = 60,
) -> bytes | None:
    """Render PPTX using pptxgenjs via Node.js subprocess.

    If template_path is provided, loads cached metadata and applies branding.
    Returns PPTX bytes on success, None on failure (caller should fall back to python-pptx).
    """
    if not _NODE_BIN:
        logger.debug("pptxgenjs_unavailable: node binary not found")
        return None

    if not _SCRIPT_PATH.exists():
        logger.debug("pptxgenjs_unavailable: render script not found")
        return None

    # Load template metadata if a template is specified
    template_metadata = None
    if template_path:
        try:
            from .template_metadata import get_or_extract_metadata
            template_metadata = get_or_extract_metadata(template_path)
        except Exception as exc:
            logger.debug("template_metadata_load_failed: %s", str(exc))

    tmp_dir = None
    try:
        tmp_dir = tempfile.mkdtemp(prefix="pptxgen_")
        input_path = os.path.join(tmp_dir, "input.json")
        output_path = os.path.join(tmp_dir, "output.pptx")

        # Write input JSON
        input_data = _synthesis_to_pptxgen_input(
            synthesis, palette_hex=palette_hex, template_metadata=template_metadata
        )
        with open(input_path, "w", encoding="utf-8") as f:
            json.dump(input_data, f, ensure_ascii=False)

        # Execute pptxgenjs renderer
        env = os.environ.copy()
        try:
            npm_proc = subprocess.run(
                ["npm", "root", "-g"],
                capture_output=True,
                timeout=10,
                text=True,
            )
            if npm_proc.returncode == 0:
                npm_root = (npm_proc.stdout or "").strip()
                if npm_root:
                    env["NODE_PATH"] = (
                        f"{npm_root}{os.pathsep}{env.get('NODE_PATH', '')}" if env.get("NODE_PATH") else npm_root
                    )
        except Exception:
            pass

        result = subprocess.run(
            [_NODE_BIN, str(_SCRIPT_PATH), input_path, output_path],
            capture_output=True,
            timeout=timeout_seconds,
            text=True,
            cwd=tmp_dir,
            env=env,
        )

        if result.returncode != 0:
            logger.warning(
                "pptxgenjs_render_failed: returncode=%s stderr=%s",
                result.returncode,
                result.stderr[:500] if result.stderr else "",
            )
            return None

        # Read output PPTX
        if not os.path.isfile(output_path):
            logger.warning("pptxgenjs_render_no_output: output_path=%s", output_path)
            return None

        with open(output_path, "rb") as f:
            pptx_bytes = f.read()

        if len(pptx_bytes) < 100:
            logger.warning("pptxgenjs_render_empty_output: size=%s", len(pptx_bytes))
            return None

        logger.info(
            "pptxgenjs_render_success: output_size=%s slides=%s",
            len(pptx_bytes),
            len(synthesis.get("ppt_payload", [])),
        )

        # Post-process: apply real OOXML bevel + shadow to shapes via python-pptx
        pptx_bytes = _postprocess_bevel_shadow(pptx_bytes)

        return pptx_bytes

    except subprocess.TimeoutExpired:
        logger.warning("pptxgenjs_render_timeout: timeout=%s", timeout_seconds)
        return None
    except Exception as exc:
        logger.warning("pptxgenjs_render_error: %s", str(exc))
        return None
    finally:
        if tmp_dir and os.path.isdir(tmp_dir):
            try:
                shutil.rmtree(tmp_dir)
            except Exception:
                pass


def _postprocess_bevel_shadow(pptx_bytes: bytes) -> bytes:
    """Apply real OOXML 3D bevel and shadow effects to shapes in the PPTX.

    This post-processes the pptxgenjs output using python-pptx to inject:
    - a:sp3d with bevelT (Round preset) for 3D raised effect on shapes
    - a:effectLst with outerShdw (Bottom Right) for drop shadow on tables/charts

    These are native PowerPoint 3D Format properties that pptxgenjs cannot produce.
    """
    try:
        import io

        from lxml import etree
        from pptx import Presentation
        from pptx.oxml.ns import qn

        prs = Presentation(io.BytesIO(pptx_bytes))

        for slide in prs.slides:
            for shape in slide.shapes:
                try:
                    _apply_bevel_to_shape(shape, qn, etree)
                except Exception:
                    continue

                # Also apply to chart series if shape has a chart
                if shape.has_chart:
                    try:
                        _apply_bevel_to_chart_series(shape.chart, qn, etree)
                    except Exception:
                        pass

                # Apply to table cells if shape has a table
                if shape.has_table:
                    try:
                        _apply_shadow_to_table(shape, qn, etree)
                    except Exception:
                        pass

        out = io.BytesIO()
        prs.save(out)
        result = out.getvalue()
        logger.debug("postprocess_bevel_shadow_success: size=%s", len(result))
        return result

    except Exception as exc:
        logger.debug("postprocess_bevel_shadow_failed: %s - returning original", str(exc))
        return pptx_bytes


def _apply_bevel_to_shape(shape, qn, etree):
    """Add 3D bevel (Round) to a shape's spPr for raised visual effect."""
    sp = shape._element

    # Find spPr - could be under p:spPr or directly
    spPr = sp.find(qn("p:spPr"))
    if spPr is None:
        return

    # Skip shapes that are just thin lines/accents (height < 0.1 inch = 91440 EMU)
    ext = spPr.find(f".//{qn('a:ext')}")
    if ext is not None:
        cy = int(ext.get("cy", "0"))
        if cy < 91440:
            return

    # Check if shape has a solid or gradient fill (skip unfilled shapes)
    has_fill = spPr.find(qn("a:solidFill")) is not None or spPr.find(qn("a:gradFill")) is not None
    if not has_fill:
        return

    # Add sp3d with bevel if not already present
    existing_sp3d = spPr.find(qn("a:sp3d"))
    if existing_sp3d is not None:
        return  # Already has 3D effect

    # Create sp3d element with Round bevel (top) - subtle raised effect
    sp3d = etree.SubElement(spPr, qn("a:sp3d"))
    bevelT = etree.SubElement(sp3d, qn("a:bevelT"))
    bevelT.set("w", "38100")   # 3pt width
    bevelT.set("h", "25400")   # 2pt height
    bevelT.set("prst", "circle")  # Round preset


def _apply_bevel_to_chart_series(chart, qn, etree):
    """Add 3D bevel to each chart series for raised bar/slice effect."""
    from pptx.oxml import parse_xml

    for series_obj in chart.series:
        try:
            ser_el = series_obj._element
            spPr = ser_el.find(qn("c:spPr"))
            if spPr is None:
                spPr = etree.SubElement(ser_el, qn("c:spPr"))

            # Add bevel if not present
            if spPr.find(qn("a:sp3d")) is None:
                sp3d = etree.SubElement(spPr, qn("a:sp3d"))
                bevelT = etree.SubElement(sp3d, qn("a:bevelT"))
                bevelT.set("w", "25400")
                bevelT.set("h", "19050")
                bevelT.set("prst", "circle")

            # Add shadow to series if not present
            if spPr.find(qn("a:effectLst")) is None:
                effect_xml = (
                    '<a:effectLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                    '<a:outerShdw blurRad="50800" dist="38100" dir="2700000" algn="tl" rotWithShape="0">'
                    '<a:srgbClr val="000000"><a:alpha val="10000"/></a:srgbClr>'
                    '</a:outerShdw></a:effectLst>'
                )
                spPr.append(parse_xml(effect_xml))
        except Exception:
            continue


def _apply_shadow_to_table(shape, qn, etree):
    """Add shadow and bevel to the table shape frame for depth effect."""
    from pptx.oxml import parse_xml

    sp = shape._element
    spPr = sp.find(qn("p:spPr"))
    if spPr is None:
        return

    # Add shadow (Bottom Right) to table frame
    if spPr.find(qn("a:effectLst")) is None:
        effect_xml = (
            '<a:effectLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:outerShdw blurRad="63500" dist="38100" dir="2700000" algn="tl" rotWithShape="0">'
            '<a:srgbClr val="000000"><a:alpha val="15000"/></a:srgbClr>'
            '</a:outerShdw></a:effectLst>'
        )
        spPr.append(parse_xml(effect_xml))

    # Add 3D bevel to table frame
    if spPr.find(qn("a:sp3d")) is None:
        sp3d = etree.SubElement(spPr, qn("a:sp3d"))
        bevelT = etree.SubElement(sp3d, qn("a:bevelT"))
        bevelT.set("w", "25400")
        bevelT.set("h", "19050")
        bevelT.set("prst", "angle")  # Angle bevel for tables
