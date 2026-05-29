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
