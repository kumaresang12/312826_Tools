"""
Reusable Excel analyser for .xlsx/.xls: read to structured data and build LLM prompt.

Used by correlated_summary to produce rich summaries (trends, anomalies, executive summary)
from Excel inputs. Optional dependency: pandas + openpyxl (and xlrd for .xls).
If unavailable, read_excel_to_structured_data returns None and callers keep existing behavior.
"""
from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import Any

try:
    import pandas as pd

    _HAS_PANDAS = True
except ImportError:
    _HAS_PANDAS = False
    pd = None  # type: ignore[assignment]


def read_excel_to_structured_data(content: bytes, filename: str = "") -> dict[str, Any] | None:
    """
    Read Excel bytes into the same structure used by the GPT analysis prompt.

    Args:
        content: Raw bytes of .xlsx or .xls file.
        filename: Optional filename (for reporting); used to infer format if needed.

    Returns:
        Dict with keys: filename, sheets, sheet_count, sheet_names.
        Each sheet has: shape, columns, dtypes, sample_data, statistics, null_counts, total_rows.
        Returns None if pandas is not available or reading fails.
    """
    if not _HAS_PANDAS or pd is None:
        return None
    buffer = BytesIO(content)
    try:
        excel_file = pd.ExcelFile(buffer, engine=None)  # openpyxl for xlsx, xlrd for xls if available
    except Exception:
        buffer.seek(0)
        try:
            excel_file = pd.ExcelFile(buffer, engine="openpyxl")
        except Exception:
            return None

    sheets_data: dict[str, Any] = {}
    for sheet_name in excel_file.sheet_names:
        try:
            df = pd.read_excel(excel_file, sheet_name=sheet_name)
        except Exception:
            continue
        stats = df.describe(include="all")
        sheets_data[sheet_name] = {
            "shape": df.shape,
            "columns": df.columns.tolist(),
            "dtypes": df.dtypes.astype(str).to_dict(),
            "sample_data": df.head(10).to_dict(orient="records"),
            "statistics": stats.to_dict() if not df.empty else {},
            "null_counts": df.isnull().sum().to_dict(),
            "total_rows": len(df),
        }

    name = filename or "spreadsheet"
    if not name.lower().endswith((".xlsx", ".xls")):
        name = name + ".xlsx"
    return {
        "filename": Path(name).name,
        "sheets": sheets_data,
        "sheet_count": len(excel_file.sheet_names),
        "sheet_names": excel_file.sheet_names,
    }


def create_excel_analysis_prompt(excel_data: dict[str, Any]) -> str:
    """
    Build the analysis prompt used to get key summaries, trends, anomalies, and executive summary.

    Args:
        excel_data: Output from read_excel_to_structured_data.

    Returns:
        Single string prompt for the LLM.
    """
    prompt = f"""You are a senior data analyst. Analyze the following Excel file data and provide a comprehensive analysis.

**File Information:**
- Filename: {excel_data.get('filename', 'spreadsheet')}
- Number of sheets: {excel_data.get('sheet_count', 0)}
- Sheet names: {', '.join(excel_data.get('sheet_names', []))}

**Data Structure:**
"""

    for sheet_name, sheet_data in (excel_data.get("sheets") or {}).items():
        prompt += f"""

### Sheet: {sheet_name}
- Dimensions: {sheet_data.get('total_rows', 0)} rows × {len(sheet_data.get('columns', []))} columns
- Columns: {', '.join(sheet_data.get('columns', []))}
- Data Types: {json.dumps(sheet_data.get('dtypes', {}), indent=2)}
- Missing Values: {json.dumps(sheet_data.get('null_counts', {}), indent=2)}

**Sample Data (first 10 rows):**
{json.dumps(sheet_data.get('sample_data', []), indent=2, default=str)}

**Statistical Summary:**
{json.dumps(sheet_data.get('statistics', {}), indent=2, default=str)}
"""

    prompt += """

**Required Analysis:**

Please provide a comprehensive analysis with the following sections:

1. **KEY STATISTICAL SUMMARIES**
   - Overall data characteristics
   - Important metrics and KPIs
   - Distribution patterns
   - Data quality assessment

2. **TRENDS AND PATTERNS**
   - Temporal trends (if time-series data exists)
   - Correlations between variables
   - Seasonal patterns or cycles
   - Growth rates or decline patterns

3. **ANOMALIES OR RISKS**
   - Outliers and unusual data points
   - Data quality issues (missing values, inconsistencies)
   - Potential risks or red flags
   - Areas requiring attention

4. **BUSINESS INSIGHTS**
   - Actionable insights from the data
   - Performance indicators
   - Opportunities for improvement
   - Competitive advantages or disadvantages

5. **EXECUTIVE SUMMARY**
   - Provide 5-7 bullet points summarizing the most critical findings
   - Focus on actionable insights and strategic implications
   - Highlight both opportunities and risks

Format your response clearly with headers and bullet points for easy readability.
"""
    return prompt

