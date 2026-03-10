#!/usr/bin/env python3
"""
Script to analyze Excel files using Azure OpenAI GPT-5.2-chat.
This script:
1. Reads an Excel file
2. Converts it to a structured format
3. Sends it to GPT-5.2-chat for comprehensive analysis
4. Returns key insights, trends, anomalies, and executive summary

Usage:
  python scripts/3_analyze_excel.py path/to/file.xlsx
  python scripts/3_analyze_excel.py path/to/file.xlsx --output report.txt
"""
import sys
import os
import re
import argparse
import json
from io import BytesIO
from pathlib import Path
from datetime import datetime
from urllib.request import Request, urlopen
from dataclasses import dataclass

import structlog

from openai import AzureOpenAI

try:
    import pandas as pd
except ImportError:
    print("❌ Error: pandas is required for Excel analysis")
    print("Install it with: pip install pandas openpyxl")
    sys.exit(1)

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class AzureOpenAIEnvConfig:
    """
    Azure OpenAI configuration sourced from the same `.env` variables used by this repo.

    Primary variables (preferred):
    - LLM_API_KEY
    - LLM_API_BASE (Azure endpoint, e.g. https://<resource>.openai.azure.com/)
    - LLM_API_VERSION
    - LLM_DEPLOYMENT (deployment name). If unset, falls back to LLM_MODEL.
    - LLM_TEMPERATURE

    Backwards-compat / alternate variables (fallback only):
    - OPENAI_API_KEY, OPENAI_API_VERSION, AZURE_ENDPOINT, OPENAI_MODEL, TEMPERATURE
    """

    api_key: str
    api_version: str
    azure_endpoint: str
    deployment: str
    temperature: float | None = None


def _safe_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        s = str(value).strip()
        if not s:
            return None
        return float(s)
    except Exception:
        return None


def get_azure_openai_env_config() -> AzureOpenAIEnvConfig:
    """
    Build Azure OpenAI config from repo `.env` / environment variables.

    We try to load via `reinvention_ai_tools.config.settings` first because that
    pins the env file to `packages/tools/.env` regardless of current working directory.
    If import fails (e.g., script executed outside installed package context), we fall
    back to `os.environ` only.
    """
    settings = None
    try:
        from reinvention_ai_tools.config import settings as _settings  # type: ignore

        settings = _settings
    except Exception:
        settings = None

    def _get(name: str) -> str | None:
        if settings is not None and hasattr(settings, name):
            try:
                val = getattr(settings, name)
                if val is None:
                    return None
                s = str(val).strip()
                return s if s else None
            except Exception:
                pass
        v = os.getenv(name)
        if v is None:
            return None
        v = v.strip()
        return v if v else None

    api_key = _get("LLM_API_KEY") or _get("OPENAI_API_KEY")
    api_version = _get("LLM_API_VERSION") or _get("OPENAI_API_VERSION") or "2024-12-01-preview"
    azure_endpoint = _get("LLM_API_BASE") or _get("AZURE_ENDPOINT")
    deployment = _get("LLM_DEPLOYMENT") or _get("LLM_MODEL") or _get("OPENAI_MODEL") or "gpt-5.2-chat"
    temperature = _safe_float(_get("LLM_TEMPERATURE") or _get("TEMPERATURE"))

    missing = []
    if not api_key:
        missing.append("LLM_API_KEY")
    if not azure_endpoint:
        missing.append("LLM_API_BASE")
    if missing:
        raise ValueError(
            "Missing required Azure OpenAI environment variables: "
            + ", ".join(missing)
            + ". Ensure `packages/tools/.env` is present (or variables are exported) and includes them."
        )

    return AzureOpenAIEnvConfig(
        api_key=api_key,
        api_version=api_version,
        azure_endpoint=azure_endpoint,
        deployment=deployment,
        temperature=temperature,
    )


def _parse_minio_path(url_or_path: str) -> tuple[str, str] | None:
    """
    If url_or_path looks like a MinIO bucket/key path (no scheme or path-only),
    return (bucket, key). Returns None for full http(s) URLs.
    """
    s = (url_or_path or "").strip()
    if not s:
        return None
    lower = s.lower()
    if lower.startswith("http://") or lower.startswith("https://"):
        return None
    path = s.split("?")[0].lstrip("/")
    parts = path.split("/")
    if len(parts) < 2:
        return None
    bucket = parts[0]
    key = "/".join(parts[1:])
    return (bucket, key)


def _fetch_content_from_url(url_or_path: str) -> tuple[bytes, str] | None:
    """
    Fetch file content from a MinIO path (bucket/key) or HTTP(S) URL.
    Returns (content_bytes, filename) or None on failure.
    """
    if not url_or_path or not isinstance(url_or_path, str):
        return None
    url_or_path = url_or_path.strip()
    minio_path = _parse_minio_path(url_or_path)
    if minio_path is not None:
        bucket, key = minio_path
        logger.info("fetching_excel_from_minio", bucket=bucket, key=key)
        try:
            from reinvention_ai_tools.storage.minio_client import get_object_bytes

            content = get_object_bytes(bucket, key)
        except Exception as e:
            logger.warning("minio_fetch_failed", bucket=bucket, key=key, error=str(e))
            return None
        if not content:
            logger.warning("minio_fetch_empty", bucket=bucket, key=key)
            return None
        filename = key.split("/")[-1].split("?")[0] or "spreadsheet.xlsx"
        logger.info("minio_fetch_success", bucket=bucket, key=key, filename=filename, size_bytes=len(content))
        return (content, filename)
    if re.match(r"^https?://", url_or_path, flags=re.IGNORECASE):
        logger.info("fetching_excel_from_http", url=url_or_path[:200])
        try:
            req = Request(url_or_path, headers={"User-Agent": "reinvention-ai-tools-excel/1.0"})
            with urlopen(req, timeout=60) as response:  # nosec B310
                content = response.read()
                disp = response.headers.get("Content-Disposition", "")
            if not content:
                logger.warning("http_fetch_empty", url=url_or_path[:200])
                return None
            filename = "spreadsheet.xlsx"
            if disp and "filename=" in disp:
                part = disp.split("filename=")[-1].strip().strip("'\"")
                if part:
                    filename = part.split(";")[0].strip()
            if filename == "spreadsheet.xlsx":
                filename = url_or_path.split("/")[-1].split("?")[0] or filename
            logger.info("http_fetch_success", url=url_or_path[:200], filename=filename, size_bytes=len(content))
            return (content, filename)
        except Exception as e:
            logger.warning("http_fetch_failed", url=url_or_path[:200], error=str(e))
            return None
    logger.debug("url_not_minio_or_http", url_or_path=(url_or_path or "")[:200])
    return None


def _safe_sheet_dict(df) -> dict:
    """Build one sheet's dict with resilient describe/sample_data (can fail on mixed dtypes)."""
    try:
        stats = df.describe(include="all").to_dict() if not df.empty else {}
    except Exception:
        stats = {}
    try:
        sample = df.head(10).to_dict(orient="records")
    except Exception:
        sample = []
    try:
        dtypes = df.dtypes.astype(str).to_dict()
    except Exception:
        dtypes = {c: "unknown" for c in df.columns}
    return {
        "shape": df.shape,
        "columns": df.columns.tolist(),
        "dtypes": dtypes,
        "sample_data": sample,
        "statistics": stats,
        "null_counts": df.isnull().sum().to_dict(),
        "total_rows": len(df),
    }


def _read_excel_to_struct(file_path: str) -> dict | None:
    """Read Excel file to structured format. Returns None on error (no print/sys.exit)."""
    if not pd:
        return None
    try:
        ext = Path(file_path).suffix.lower() or ".xlsx"
        engine = "openpyxl" if ext == ".xlsx" else None
        excel_file = pd.ExcelFile(file_path, engine=engine)
        sheets_data = {}
        for sheet_name in excel_file.sheet_names:
            try:
                df = pd.read_excel(excel_file, sheet_name=sheet_name)
                sheets_data[sheet_name] = _safe_sheet_dict(df)
            except Exception:
                continue
        if not sheets_data:
            return None
        return {
            "filename": Path(file_path).name,
            "sheets": sheets_data,
            "sheet_count": len(excel_file.sheet_names),
            "sheet_names": excel_file.sheet_names,
        }
    except Exception:
        return None


def _read_excel_to_struct_from_bytes(content: bytes, filename: str) -> dict | None:
    """Read Excel from in-memory bytes (avoids temp file; more reliable on Windows). Returns None on error."""
    if not pd or not content:
        logger.debug("excel_read_skipped", reason="no_pandas_or_empty_content", filename=filename)
        return None
    ext = Path(filename).suffix.lower() or ".xlsx"
    engine = "openpyxl" if ext == ".xlsx" else ("xlrd" if ext == ".xls" else "openpyxl")
    try:
        buffer = BytesIO(content)
        excel_file = pd.ExcelFile(buffer, engine=engine)
    except Exception as e:
        if engine != "openpyxl":
            try:
                buffer = BytesIO(content)
                excel_file = pd.ExcelFile(buffer, engine="openpyxl")
            except Exception as e2:
                logger.warning("excel_parse_failed", filename=filename, error=str(e2))
                return None
        else:
            logger.warning("excel_parse_failed", filename=filename, error=str(e))
            return None
    sheets_data = {}
    for sheet_name in excel_file.sheet_names:
        try:
            df = pd.read_excel(excel_file, sheet_name=sheet_name)
            sheets_data[sheet_name] = _safe_sheet_dict(df)
        except Exception as e:
            logger.debug("excel_sheet_skip", sheet=sheet_name, filename=filename, error=str(e))
            continue
    if not sheets_data:
        logger.warning("excel_parse_no_sheets", filename=filename)
        return None
    logger.info(
        "excel_parsed",
        filename=filename,
        sheet_count=len(excel_file.sheet_names),
        sheet_names=excel_file.sheet_names,
    )
    return {
        "filename": Path(filename).name,
        "sheets": sheets_data,
        "sheet_count": len(excel_file.sheet_names),
        "sheet_names": excel_file.sheet_names,
    }


def read_excel_file(file_path: str) -> dict:
    """
    Read Excel file and convert to structured format.
    (CLI use: prints and exits on error.)
    """
    print(f"\n[1/3] Reading Excel file: {Path(file_path).name}")
    data = _read_excel_to_struct(file_path)
    if data is None:
        print("❌ Error reading Excel file")
        sys.exit(1)
    for sheet_name, sheet_data in data["sheets"].items():
        print(f"  ✓ Sheet '{sheet_name}': {sheet_data['total_rows']} rows × {len(sheet_data['columns'])} columns")
    return data


def create_analysis_prompt(excel_data: dict) -> str:
    """
    Create a comprehensive prompt for GPT analysis.

    Args:
        excel_data: Structured Excel data

    Returns:
        Formatted prompt string
    """
    prompt = f"""You are a senior data analyst. Analyze the following Excel file data and provide a comprehensive analysis.

**File Information:**
- Filename: {excel_data['filename']}
- Number of sheets: {excel_data['sheet_count']}
- Sheet names: {', '.join(excel_data['sheet_names'])}

**Data Structure:**
"""

    for sheet_name, sheet_data in excel_data["sheets"].items():
        prompt += f"""

### Sheet: {sheet_name}
- Dimensions: {sheet_data['total_rows']} rows × {len(sheet_data['columns'])} columns
- Columns: {', '.join(sheet_data['columns'])}
- Data Types: {json.dumps(sheet_data['dtypes'], indent=2)}
- Missing Values: {json.dumps(sheet_data['null_counts'], indent=2)}

**Sample Data (first 10 rows):**
{json.dumps(sheet_data['sample_data'], indent=2)}

**Statistical Summary:**
{json.dumps(sheet_data['statistics'], indent=2)}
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

Please format your response clearly with headers and bullet points for easy readability.
"""
    return prompt


def analyze_with_gpt(prompt: str, config: AzureOpenAIEnvConfig, quiet: bool = False) -> str:
    """
    Send data to Azure OpenAI for analysis.
    Returns analysis text, or empty string on error when quiet=True.
    """
    if not AzureOpenAI or config is None:
        return ""
    if not quiet:
        print("\n[2/3] Analyzing with Azure OpenAI...")
    try:
        client = AzureOpenAI(
            api_key=config.api_key,
            api_version=config.api_version,
            azure_endpoint=config.azure_endpoint,
        )
        create_kwargs = {
            # For Azure OpenAI, `model` is the deployment name.
            "model": config.deployment,
            "messages": [
                {
                    "role": "system",
                    "content": "You are an expert data analyst with deep expertise in statistical analysis, business intelligence, and strategic insights. Provide thorough, actionable analysis.",
                },
                {"role": "user", "content": prompt},
            ],
            "max_completion_tokens": 4096,
        }
        # Some Azure models (e.g. gpt-5.2-chat) only support temperature=1; omit otherwise.
        temp = getattr(config, "temperature", None)
        if temp == 1.0:
            create_kwargs["temperature"] = 1.0
        response = client.chat.completions.create(**create_kwargs)
        analysis = response.choices[0].message.content or ""
        usage = getattr(response.usage, "total_tokens", None)
        if not quiet and usage:
            print(f"  ✓ Analysis complete (tokens used: {response.usage.total_tokens})")
        return analysis
    except Exception as e:
        logger.warning("analyze_with_gpt_failed", error=str(e))
        if not quiet:
            print(f"❌ Error calling Azure OpenAI: {e}")
            sys.exit(1)
        return ""


def display_analysis(analysis: str):
    """Display analysis in terminal with formatting."""
    print("\n" + "=" * 80)
    print("ANALYSIS RESULTS")
    print("=" * 80 + "\n")
    print(analysis)
    print("\n" + "=" * 80 + "\n")


def run_analysis(
    content_or_url: bytes | str,
    filename: str | None = "spreadsheet.xlsx",
) -> str:
    """
    Run Excel analysis on in-memory content or a MinIO/HTTP URL.

    - If content_or_url is bytes: filename is used for extension (default "spreadsheet.xlsx").
    - If content_or_url is str: treated as MinIO path (bucket/key) or HTTP(S) URL;
      file is fetched and filename is derived from key/URL. The filename argument is ignored.

    Uses repo `.env`/environment variables (LLM_*) for Azure OpenAI configuration.
    Returns analysis text or empty string on error.
    """
    content = None
    resolved_filename = (filename or "spreadsheet.xlsx").strip()

    if isinstance(content_or_url, bytes):
        logger.info("run_analysis_input", input_type="bytes", filename=resolved_filename, size_bytes=len(content_or_url))
        content = content_or_url
        if not resolved_filename or not resolved_filename.lower().endswith((".xlsx", ".xls")):
            resolved_filename = "spreadsheet.xlsx"
    elif isinstance(content_or_url, str) and content_or_url.strip():
        logger.info("run_analysis_input", input_type="url", url_or_path=content_or_url.strip()[:200])
        fetched = _fetch_content_from_url(content_or_url.strip())
        if fetched is None:
            logger.warning("run_analysis_fetch_failed", url_or_path=content_or_url.strip()[:200])
            return ""
        content, resolved_filename = fetched
    else:
        logger.warning("run_analysis_invalid_input", input_type=type(content_or_url).__name__)
        return ""

    if not content or not pd or AzureOpenAI is None:
        logger.warning("run_analysis_skipped", reason="no_content_or_missing_deps", has_content=bool(content))
        return ""
    ext = Path(resolved_filename).suffix.lower() or ".xlsx"
    if ext not in (".xlsx", ".xls"):
        ext = ".xlsx"
    try:
        excel_data = _read_excel_to_struct_from_bytes(content, resolved_filename)
        if not excel_data:
            logger.warning("run_analysis_excel_parse_failed", filename=resolved_filename)
            return ""
        excel_data["filename"] = Path(resolved_filename).name
        prompt = create_analysis_prompt(excel_data)
        config = get_azure_openai_env_config()
        logger.info("run_analysis_calling_gpt", filename=resolved_filename)
        analysis = analyze_with_gpt(prompt, config, quiet=True) or ""
        if analysis:
            logger.info("run_analysis_success", filename=resolved_filename, summary_len=len(analysis))
        else:
            logger.warning("run_analysis_gpt_empty", filename=resolved_filename)
        return analysis
    except Exception as e:
        logger.warning("run_analysis_error", filename=resolved_filename, error=str(e))
        return ""


def main():
    """Main analysis function"""
    if not pd:
        print("❌ Error: pandas is required. Install with: pip install pandas openpyxl")
        sys.exit(1)
    if AzureOpenAI is None:
        print("❌ Error: openai package required. Install with: pip install openai")
        sys.exit(1)
    parser = argparse.ArgumentParser(
        description="Analyze Excel files using Azure OpenAI (config from .env / environment variables)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/3_analyze_excel.py data.xlsx
  python scripts/3_analyze_excel.py sales_report.xlsx
  python scripts/3_analyze_excel.py financial_data.xlsx
        """,
    )
    parser.add_argument("excel_file", type=str, help="Path to Excel file (.xlsx or .xls)")
    args = parser.parse_args()

    print("\n" + "=" * 80)
    print("EXCEL FILE ANALYZER - Azure OpenAI")
    print("=" * 80)

    # Validate file exists
    if not Path(args.excel_file).exists():
        print(f"\n❌ Error: File not found: {args.excel_file}")
        sys.exit(1)

    # Validate file extension
    if not args.excel_file.lower().endswith((".xlsx", ".xls")):
        print("\n❌ Error: File must be an Excel file (.xlsx or .xls)")
        sys.exit(1)

    try:
        config = get_azure_openai_env_config()

        # Step 1: Read Excel file
        excel_data = read_excel_file(args.excel_file)

        # Step 2: Create prompt and analyze
        prompt = create_analysis_prompt(excel_data)
        analysis = analyze_with_gpt(prompt, config)

        # Step 3: Display results (no file output)
        display_analysis(analysis)

        print("✅ Analysis complete!")
        print(f"\nFile analyzed: {args.excel_file}")
        print()

    except KeyboardInterrupt:
        print("\n\n⚠️  Analysis interrupted by user")
        sys.exit(1)
    except Exception as e:
        print(f"\n❌ Error: {e}")
        print("\nMake sure you have:")
        print("1. Created .env file with LLM_API_KEY, LLM_API_BASE, LLM_API_VERSION, LLM_DEPLOYMENT/LLM_MODEL")
        print("2. Installed dependencies: pip install pandas openpyxl")
        print("3. Valid Excel file path\n")
        sys.exit(1)


if __name__ == "__main__":
    main()

