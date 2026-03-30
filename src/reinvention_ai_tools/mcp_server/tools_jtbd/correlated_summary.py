"""Compatibility shim for `tools.rfp.generateSummary`.

The full implementation lives in `tools_jtbd/tool_rfp_generate_summary/correlated_summary.py`.
This shim preserves historical module paths referenced by the tool registry / DB.
"""

from __future__ import annotations

# Prefer a relative import so this works both when the package is imported as
# `src.reinvention_ai_tools...` and when it's imported as `reinvention_ai_tools...`.
from .tool_rfp_generate_summary.correlated_summary import (
    CorrelatedSummaryTool,
    create_correlated_summary_tool,
)

__all__ = ["CorrelatedSummaryTool", "create_correlated_summary_tool"]

