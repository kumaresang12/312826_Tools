"""Load input/output schemas from YAML files in the schemas folder.

Used when DB has no schemas: load from files and optionally backfill DB.
Files follow naming: {tool_id}.input.yaml, {tool_id}.output.yaml, or
any *.input.yaml / *.output.yaml whose top-level "tool" key matches tool_id.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

# Directory containing declarative schema YAMLs (package-relative)
_SCHEMAS_DIR: Path | None = None


def _schemas_dir() -> Path:
    global _SCHEMAS_DIR
    if _SCHEMAS_DIR is None:
        _SCHEMAS_DIR = Path(__file__).resolve().parent
    return _SCHEMAS_DIR


def _load_yaml(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _tool_id_matches(recorded: str, expected: str) -> bool:
    """Compare tool ids (case-insensitive for flexibility)."""
    return (recorded or "").strip().lower() == (expected or "").strip().lower()


def load_schemas_from_folder(tool_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Load input_schema, output_schema, and error_schema for a tool from the schemas folder.

    Lookup order:
    1) {tool_id}.input.yaml and {tool_id}.output.yaml (filename = tool_id).
    2) Scan *.input.yaml and *.output.yaml; use file whose top-level "tool" key matches tool_id.

    Returns:
        (input_schema, output_schema, error_schema). Missing files yield None for that slot.
        error_schema is typically None (no *.error.yaml convention yet).
    """
    root = _schemas_dir()
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    error_schema: dict[str, Any] | None = None

    # 1) Direct filename by tool_id (dots allowed in filename)
    safe_id = tool_id.replace(os.path.sep, "_").strip()
    input_path = root / f"{safe_id}.input.yaml"
    output_path = root / f"{safe_id}.output.yaml"
    inp_doc = _load_yaml(input_path)
    out_doc = _load_yaml(output_path)
    if inp_doc and _tool_id_matches(inp_doc.get("tool"), tool_id):
        input_schema = inp_doc.get("input_schema") if isinstance(inp_doc.get("input_schema"), dict) else None
    if out_doc and _tool_id_matches(out_doc.get("tool"), tool_id):
        output_schema = out_doc.get("output_schema") if isinstance(out_doc.get("output_schema"), dict) else None

    # 2) If not found, scan directory by "tool" key
    if input_schema is None or output_schema is None:
        for path in root.glob("*.input.yaml"):
            doc = _load_yaml(path)
            if doc and _tool_id_matches(doc.get("tool"), tool_id):
                candidate = doc.get("input_schema")
                if isinstance(candidate, dict):
                    input_schema = candidate
                break
        for path in root.glob("*.output.yaml"):
            doc = _load_yaml(path)
            if doc and _tool_id_matches(doc.get("tool"), tool_id):
                candidate = doc.get("output_schema")
                if isinstance(candidate, dict):
                    output_schema = candidate
                break

    return input_schema, output_schema, error_schema
