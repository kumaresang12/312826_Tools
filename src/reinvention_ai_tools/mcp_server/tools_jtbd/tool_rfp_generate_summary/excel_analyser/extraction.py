from __future__ import annotations

import csv
import re
import zipfile
from io import BytesIO
from typing import Any
from xml.etree import ElementTree as ET


def parse_numeric(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    neg = text.startswith("(") and text.endswith(")")
    cleaned = re.sub(r"[,\s$€£]", "", text)
    cleaned = cleaned.strip("%")
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = cleaned[1:-1]
    try:
        num = float(cleaned)
        return -num if neg else num
    except Exception:
        return None


def is_versus_or_difference(text: str) -> bool:
    if not text or not isinstance(text, str):
        return False
    lower = text.lower()
    return any(
        tok in lower
        for tok in (" vs ", " vs.", " versus ", " difference", " comparison", " compared ", " before vs ", " after ")
    ) or re.search(r"\bvs\b|\bversus\b", lower) is not None


def extract_table_structures_from_rows(
    table_rows: list[list[str]],
    table_label: str,
    *,
    sanitize_text,
) -> dict[str, Any] | None:
    if not table_rows:
        return None
    normalized_rows: list[list[str]] = []
    for row in table_rows:
        cells = [sanitize_text(c, max_len=120) for c in row]
        cells = [c for c in cells if c]
        if cells:
            normalized_rows.append(cells)
    if not normalized_rows:
        return None
    max_cols = max(len(r) for r in normalized_rows)
    if max_cols < 2:
        return None
    padded = [r + [""] * (max_cols - len(r)) for r in normalized_rows]
    headers = padded[0]
    data_rows = padded[1:] if len(padded) > 1 else []
    return {
        "table_id": table_label,
        "columns": max_cols,
        "headers": headers[:8],
        "rows": [r[:8] for r in data_rows[:12]],
    }


def chart_candidates_from_table_structures(
    table_structures: list[dict[str, Any]],
    *,
    source_id: str,
    sanitize_text,
    max_candidates: int = 3,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for table in table_structures[:8]:
        if not isinstance(table, dict):
            continue
        headers = [str(h).strip() for h in (table.get("headers") or []) if str(h).strip()]
        rows = table.get("rows") if isinstance(table.get("rows"), list) else []
        if len(headers) < 2 or not rows:
            continue
        max_cols = min(len(headers), 8)
        table_label = str(table.get("table_id", "Data Trend"))
        is_comparison = is_versus_or_difference(table_label)
        for c in range(1, max_cols):
            series_vals: list[float] = []
            series_cats: list[str] = []
            for row in rows[:12]:
                if not isinstance(row, list) or len(row) <= c:
                    continue
                cat = sanitize_text(row[0], max_len=40)
                val = parse_numeric(row[c])
                if cat and val is not None:
                    series_cats.append(cat)
                    series_vals.append(val)
            if len(series_vals) >= 2 and len(candidates) < max_candidates:
                chart_type = "column_clustered" if (is_comparison and max_cols == 3) else "bar"
                x_label = sanitize_text(headers[0] if headers else "Category", max_len=40) or "Category"
                y_label = sanitize_text(headers[c] if c < len(headers) else "Value", max_len=40) or "Value"
                candidates.append(
                    {
                        "source_id": source_id,
                        "title": sanitize_text(table_label, max_len=80),
                        "chart_type": chart_type,
                        "categories": series_cats[:8],
                        "series": [
                            {
                                "name": sanitize_text(headers[c] if c < len(headers) else "Series", max_len=40) or "Series",
                                "values": series_vals[:8],
                            }
                        ],
                        "x_axis_label": x_label,
                        "y_axis_label": y_label,
                    }
                )
        if len(candidates) >= max_candidates:
            break
    return candidates[:max_candidates]


def extract_table_structures_from_any(
    value: Any,
    *,
    sanitize_text,
    max_tables: int = 8,
) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []

    def _walk(node: Any, label: str) -> None:
        if len(tables) >= max_tables:
            return
        if isinstance(node, dict):
            headers = node.get("headers")
            rows = node.get("rows")
            if isinstance(headers, list) and isinstance(rows, list):
                normalized_rows: list[list[str]] = []
                for row in rows[:20]:
                    if isinstance(row, list):
                        normalized_rows.append([sanitize_text(c, max_len=120) for c in row[:12]])
                candidate = extract_table_structures_from_rows(
                    [headers[:12], *normalized_rows],
                    label,
                    sanitize_text=sanitize_text,
                )
                if candidate:
                    tables.append(candidate)
            for key, child in node.items():
                _walk(child, f"{label}.{key}")
            return
        if isinstance(node, list):
            if node and all(isinstance(item, dict) for item in node[:20]):
                keys: list[str] = []
                for item in node[:20]:
                    for k in item.keys():
                        if k not in keys:
                            keys.append(str(k))
                if len(keys) >= 2:
                    rows = [[sanitize_text(item.get(k, ""), max_len=120) for k in keys] for item in node[:20]]
                    candidate = extract_table_structures_from_rows([keys, *rows], label, sanitize_text=sanitize_text)
                    if candidate:
                        tables.append(candidate)
            for child in node:
                _walk(child, label)

    _walk(value, "payload_table")
    return tables[:max_tables]


def extract_markdown_table_structures(
    text: str,
    *,
    sanitize_text,
) -> list[dict[str, Any]]:
    if not text:
        return []
    lines = [ln.rstrip() for ln in text.splitlines()]
    table_structures: list[dict[str, Any]] = []
    idx = 0
    while idx + 2 < len(lines):
        h = lines[idx].strip()
        sep = lines[idx + 1].strip()
        if "|" in h and re.match(r"^\s*\|?[\s:\-|\t]+\|?\s*$", sep):
            block: list[str] = [h]
            j = idx + 2
            while j < len(lines) and "|" in lines[j]:
                block.append(lines[j].strip())
                j += 1
            rows = [[c.strip() for c in row.strip("|").split("|")] for row in block]
            table = extract_table_structures_from_rows(
                rows,
                f"Markdown Table {len(table_structures) + 1}",
                sanitize_text=sanitize_text,
            )
            if table:
                table_structures.append(table)
            idx = j
            continue
        idx += 1
    return table_structures[:20]


def extract_csv_text_and_tables(
    content: bytes,
    source_label: str,
    *,
    extract_plain_text,
    sanitize_text,
) -> tuple[str, list[str], list[dict[str, Any]]]:
    text = extract_plain_text(content)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "", [], []
    reader = csv.reader(lines)
    parsed_rows: list[list[str]] = []
    table_rows: list[str] = []
    for row_idx, row in enumerate(reader):
        cleaned = [str(c or "").strip() for c in row]
        if any(cleaned):
            parsed_rows.append(cleaned)
            table_rows.append(f"{source_label}, Row {row_idx + 1}: " + " | ".join(cleaned))
        if len(parsed_rows) >= 200:
            break
    table_struct = extract_table_structures_from_rows(parsed_rows, source_label, sanitize_text=sanitize_text)
    return text[:15000], table_rows[:300], [table_struct] if table_struct else []


def extract_xlsx_text_and_tables(
    content: bytes,
    *,
    sanitize_text,
    extract_plain_text,
    logger,
) -> tuple[str, list[str], list[dict[str, Any]], list[str], list[str]]:
    ns = {"a": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    paragraphs: list[str] = []
    table_rows: list[str] = []
    table_structures: list[dict[str, Any]] = []
    image_refs: list[str] = []
    chart_refs: list[str] = []
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in archive.namelist():
                try:
                    root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                    for si in root.findall(".//a:si", ns):
                        text_parts = [t.text or "" for t in si.findall(".//a:t", ns)]
                        shared_strings.append("".join(text_parts).strip())
                except Exception:
                    shared_strings = []

            sheet_names = [n for n in archive.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)]
            for sheet_idx, sheet_name in enumerate(sorted(sheet_names)[:8]):
                try:
                    root = ET.fromstring(archive.read(sheet_name))
                except Exception:
                    continue
                rows_for_table: list[list[str]] = []
                for row_idx, row in enumerate(root.findall(".//a:sheetData/a:row", ns)):
                    values: list[str] = []
                    for cell in row.findall("a:c", ns):
                        ctype = cell.attrib.get("t", "")
                        raw = ""
                        if ctype == "inlineStr":
                            raw = "".join((t.text or "") for t in cell.findall(".//a:t", ns))
                        else:
                            vnode = cell.find("a:v", ns)
                            raw = vnode.text.strip() if vnode is not None and vnode.text else ""
                            if ctype == "s":
                                try:
                                    raw = shared_strings[int(raw)]
                                except Exception:
                                    pass
                        values.append(sanitize_text(raw, max_len=120))
                    if any(values):
                        rows_for_table.append(values)
                        table_rows.append(f"Sheet {sheet_idx + 1}, Row {row_idx + 1}: " + " | ".join(values))
                    if len(rows_for_table) >= 120:
                        break
                table_struct = extract_table_structures_from_rows(
                    rows_for_table,
                    f"Sheet {sheet_idx + 1}",
                    sanitize_text=sanitize_text,
                )
                if table_struct:
                    table_structures.append(table_struct)
                if rows_for_table:
                    paragraphs.append(
                        f"Sheet {sheet_idx + 1}: " + " ; ".join(" | ".join(r) for r in rows_for_table[:5] if any(r))
                    )

            image_refs = [f"xlsx://{n}" for n in archive.namelist() if n.startswith("xl/media/")][:20]
            chart_refs = [f"xlsx://{n}" for n in archive.namelist() if n.startswith("xl/charts/")][:20]
    except Exception as exc:
        logger.warning("xlsx_extraction_failed", error=str(exc))
        return extract_plain_text(content)[:15000], [], [], [], []
    return "\n".join(paragraphs)[:15000], table_rows[:400], table_structures[:40], image_refs, chart_refs


def extract_xls_text_and_tables(
    content: bytes,
    *,
    has_xlrd: bool,
    xlrd_module: Any | None,
    sanitize_text,
) -> tuple[str, list[str], list[dict[str, Any]]]:
    if not has_xlrd or xlrd_module is None:
        return "", [], []
    try:
        workbook = xlrd_module.open_workbook(file_contents=content)
    except Exception:
        return "", [], []
    paragraphs: list[str] = []
    table_rows: list[str] = []
    table_structures: list[dict[str, Any]] = []
    for sheet_idx in range(min(workbook.nsheets, 8)):
        sheet = workbook.sheet_by_index(sheet_idx)
        rows_for_table: list[list[str]] = []
        for row_idx in range(min(sheet.nrows, 150)):
            vals = [sanitize_text(sheet.cell_value(row_idx, c), max_len=120) for c in range(min(sheet.ncols, 10))]
            if any(vals):
                rows_for_table.append(vals)
                table_rows.append(f"Sheet {sheet_idx + 1}, Row {row_idx + 1}: " + " | ".join(vals))
        table_struct = extract_table_structures_from_rows(
            rows_for_table,
            f"Sheet {sheet_idx + 1}",
            sanitize_text=sanitize_text,
        )
        if table_struct:
            table_structures.append(table_struct)
        if rows_for_table:
            paragraphs.append(
                f"Sheet {sheet_idx + 1}: " + " ; ".join(" | ".join(r) for r in rows_for_table[:5] if any(r))
            )
    return "\n".join(paragraphs)[:15000], table_rows[:400], table_structures[:40]
