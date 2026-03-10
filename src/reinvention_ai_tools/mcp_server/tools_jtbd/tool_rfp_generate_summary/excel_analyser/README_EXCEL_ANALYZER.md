# Excel Analyzer Script

## Overview

The `3_analyze_excel.py` script uses Azure OpenAI GPT-5.2-chat to perform
comprehensive analysis of Excel files, providing statistical summaries, trend
analysis, anomaly detection, business insights, and executive summaries.

## Features

- **Automated Data Reading**: Reads all sheets from Excel files (.xlsx, .xls)
- **Statistical Analysis**: Generates comprehensive statistical summaries
- **Trend Detection**: Identifies patterns, correlations, and temporal trends
- **Anomaly Detection**: Flags outliers, data quality issues, and risks
- **Business Insights**: Provides actionable recommendations
- **Executive Summary**: Delivers 5-7 key bullet points for leadership

## Installation

1. Install required dependencies:

```bash
pip install pandas openpyxl
```

Or install all requirements:

```bash
pip install -r requirements.txt
```

2. Ensure your `.env` file has the Azure OpenAI credentials configured.

## Usage

### Basic Usage

```bash
python scripts/3_analyze_excel.py path/to/your/file.xlsx
```

### Save Report to File

```bash
python scripts/3_analyze_excel.py data.xlsx --output analysis_report.txt
```

### Short Form

```bash
python scripts/3_analyze_excel.py sales_data.xlsx -o report.txt
```

## What the Script Does

### Step 1: Read Excel File

- Reads all sheets in the Excel file
- Extracts column names, data types, and dimensions
- Calculates basic statistics
- Identifies missing values
- Samples first 10 rows from each sheet

### Step 2: AI Analysis

- Sends structured data to Azure OpenAI GPT-5.2-chat
- Requests comprehensive analysis covering:
  - Key statistical summaries
  - Trends and patterns
  - Anomalies or risks
  - Business insights
  - Executive summary (5-7 bullets)

### Step 3: Generate Report

- Displays analysis in terminal
- Saves detailed report to text file
- Includes timestamp and metadata

## Output Format

The analysis report includes:

1. **KEY STATISTICAL SUMMARIES**
   - Data characteristics and quality
   - Important metrics and KPIs
   - Distribution patterns

2. **TRENDS AND PATTERNS**
   - Temporal trends
   - Correlations
   - Growth/decline patterns

3. **ANOMALIES OR RISKS**
   - Outliers
   - Data quality issues
   - Risk factors

4. **BUSINESS INSIGHTS**
   - Actionable recommendations
   - Performance indicators
   - Opportunities

5. **EXECUTIVE SUMMARY**
   - 5-7 critical bullet points
   - Strategic implications
   - Key takeaways

## Example

```bash
# Analyze a sales report
python scripts/3_analyze_excel.py data/sales_report_2024.xlsx -o sales_analysis.txt

# Output:
# ================================================================================
# EXCEL FILE ANALYZER - Azure OpenAI GPT-5.2-chat
# ================================================================================
#
# [1/3] Reading Excel file: sales_report_2024.xlsx
#   ✓ Sheet 'Sales': 1000 rows × 8 columns
#   ✓ Sheet 'Products': 50 rows × 5 columns
#
# [2/3] Analyzing with Azure OpenAI GPT-5.2-chat...
#   ✓ Analysis complete (tokens used: 3245)
#
# [3/3] Saving report to: sales_analysis.txt
#   ✓ Report saved successfully
#
# ================================================================================
# ANALYSIS RESULTS
# ================================================================================
# [Analysis content displayed here...]
```

## Supported File Types

- `.xlsx` (Excel 2007+)
- `.xls` (Excel 97-2003)

## Requirements

- Python 3.8+
- pandas
- openpyxl
- openai (Azure OpenAI SDK)
- Valid Azure OpenAI credentials in `.env`

## Error Handling

The script handles common errors:

- File not found
- Invalid file format
- Missing dependencies
- API connection issues
- Empty or corrupted Excel files

## Tips for Best Results

1. **Clean Data**: Ensure your Excel file has proper headers
2. **Reasonable Size**: Very large files (>10MB) may take longer to process
3. **Multiple Sheets**: The script analyzes all sheets - organize data logically
4. **Data Types**: Use appropriate data types (dates, numbers, text)
5. **Context**: Files with clear column names get better insights

## Troubleshooting

### "pandas is required" error

```bash
pip install pandas openpyxl
```

### "File not found" error

- Check the file path is correct
- Use absolute path if relative path doesn't work

### API errors

- Verify `.env` file has correct `OPENAI_API_KEY`
- Check Azure endpoint is accessible
- Ensure model name is correct (`gpt-5.2-chat`)

## Integration with Other Scripts

This script is part of the demo suite:

- `1_process_documents.py` - Process PDF/PPT documents
- `2_search.py` - Search processed documents
- `3_analyze_excel.py` - Analyze Excel files (this script)
- `demo.py` - All-in-one demo

## License

Part of the ARC MCP Demo project.
