"""Excel analyser utilities for `tools.rfp.generateSummary`."""

import importlib.util
from pathlib import Path

from .analyzer import create_excel_analysis_prompt, read_excel_to_structured_data

# Load run_analysis from 3_analyze_excel.py (uses repo .env / env vars for LiteLLM proxy)
_analyze_path = Path(__file__).resolve().parent / "3_analyze_excel.py"
if _analyze_path.exists():
    _spec = importlib.util.spec_from_file_location("_analyze_excel", _analyze_path)
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    run_analysis = getattr(_mod, "run_analysis", None)
else:
    run_analysis = None

__all__ = ["read_excel_to_structured_data", "create_excel_analysis_prompt", "run_analysis"]

