"""Excel analyser utilities for `tools.rfp.generateSummary`."""

from .analyzer import create_excel_analysis_prompt, read_excel_to_structured_data

try:
    from .analyze_excel import run_analysis
except Exception:
    run_analysis = None

__all__ = ["read_excel_to_structured_data", "create_excel_analysis_prompt", "run_analysis"]

