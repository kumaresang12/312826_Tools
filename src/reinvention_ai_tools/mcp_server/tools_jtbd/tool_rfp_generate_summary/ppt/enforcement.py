from __future__ import annotations

import logging
import os
import re
from typing import Any, Callable


EXEC_SUMMARY_REQUIRED_HEADERS = (
    "Problem Statement",
    "Client Challenges",
    "Client Objectives",
    "Proposed Solution",
)


_NUMERIC_BULLET_RE = re.compile(
    r"^\s*(?P<label>.+?)\s*[:\-–—]\s*(?P<value>[-+]?\d+(?:\.\d+)?)(?:\s*(?P<unit>%|[A-Za-z]{1,10}))?\s*$"
)


def is_versus_or_difference(text: str) -> bool:
    """Detect comparison/versus patterns in text."""
    if not text or not isinstance(text, str):
        return False
    lower = text.lower()
    return any(
        tok in lower
        for tok in (" vs ", " vs.", " versus ", " difference", " comparison", " compared ", " before vs ", " after ")
    ) or re.search(r"\bvs\b|\bversus\b", lower) is not None

logger = logging.getLogger(__name__)


def _env_truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def validate_exec_summary_structure(
    ppt_payload: list[dict[str, Any]],
    *,
    strict: bool | None = None,
) -> list[str]:
    """Validate (and optionally enforce) Executive Summary subheaders.

    Historically this was fail-fast. For development / inspection workflows we allow a
    non-fatal mode (default) so a deck can still be rendered and the raw LLM output
    inspected. When non-strict, we log + annotate speaker notes on the Executive Summary
    slide instead of raising.
    """
    if strict is None:
        # Default to non-strict to avoid blocking output inspection.
        # Set PPT_STRICT_EXEC_SUMMARY_HEADERS=true to restore fail-fast behavior.
        strict = _env_truthy(os.getenv("PPT_STRICT_EXEC_SUMMARY_HEADERS", "false"))

    exec_slide = None
    for s in ppt_payload:
        if not isinstance(s, dict):
            continue
        header = str(s.get("header") or "")
        if "executive summary" in header.lower():
            exec_slide = s
            break
    if not exec_slide:
        return

    candidate_lines: list[str] = []
    if str(exec_slide.get("type") or "").strip().lower() == "two_column":
        cols = exec_slide.get("columns") or []
        if isinstance(cols, list):
            for c in cols:
                if isinstance(c, dict):
                    candidate_lines.extend([str(x) for x in (c.get("bullets") or []) if str(x).strip()])
    else:
        candidate_lines = [str(x) for x in (exec_slide.get("bullets") or []) if str(x).strip()]

    missing = []
    hay = "\n".join(candidate_lines)
    for h in EXEC_SUMMARY_REQUIRED_HEADERS:
        if h.lower() not in hay.lower():
            missing.append(h)
    if missing:
        msg = f"Executive Summary missing required subheaders: {', '.join(missing)}"
        logger.warning(
            "ppt_exec_summary_missing_required_subheaders",
            extra={"missing": missing},
        )

        # Make it visible in the generated output without failing the tool.
        note = f"[validation_warning] {msg}"
        existing_notes = str(exec_slide.get("speaker_notes") or "").strip()
        if note not in existing_notes:
            exec_slide["speaker_notes"] = (existing_notes + ("\n\n" if existing_notes else "") + note).strip()

        if strict:
            raise ValueError(msg)

    return missing


def enforce_bullet_wordcount_with_speaker_notes(
    slide: dict[str, Any],
    *,
    min_words: int = 30,
    speaker_notes_max_len: int = 1200,
) -> None:
    """If bullets are too short, annotate and push expansion request into speaker notes.

    This is a deterministic guardrail (does not generate text), so we don't silently ship
    non-compliant bullets.
    """

    header_lc = str(slide.get("header") or "").strip().lower()
    # TOC/agenda slides must remain concise headings, not long explanatory bullets.
    if "table of contents" in header_lc or header_lc in {"contents", "agenda"}:
        return

    def wc(text: str) -> int:
        return len([w for w in str(text or "").strip().split() if w])

    def handle_list(bullets: list[str]) -> list[str]:
        notes_added: list[str] = []
        out: list[str] = []
        for b in bullets:
            b_clean = str(b or "").strip()
            if not b_clean:
                continue
            if wc(b_clean) < min_words:
                notes_added.append(f"[Expanded explanation required]: {b_clean}")
                out.append(b_clean if b_clean.endswith((".", "!", "?")) else (b_clean + "."))
            else:
                out.append(b_clean)
        if notes_added:
            existing = str(slide.get("speaker_notes") or "").strip()
            merged = (existing + ("\n\n" if existing else "") + "\n".join(notes_added)).strip()
            slide["speaker_notes"] = merged[:speaker_notes_max_len]
        return out

    st = str(slide.get("type") or "").strip().lower()
    if st == "two_column":
        cols = slide.get("columns") or []
        if isinstance(cols, list):
            for c in cols:
                if isinstance(c, dict) and isinstance(c.get("bullets"), list):
                    c["bullets"] = handle_list([str(x) for x in c.get("bullets") or []])
    elif st in ("bullet_standard", "closing"):
        if isinstance(slide.get("bullets"), list):
            slide["bullets"] = handle_list([str(x) for x in slide.get("bullets") or []])
    elif st == "smartart":
        if isinstance(slide.get("items"), list):
            slide["items"] = handle_list([str(x) for x in slide.get("items") or []])


def chart_from_numeric_bullets(
    bullets: list[str],
    *,
    sanitize_text: Callable[[Any], str],
    parse_numeric: Callable[[Any], float | None],
) -> dict[str, Any] | None:
    """Conservative chart promotion: parse bullets like 'Category: 12' into a bar chart."""
    points: list[tuple[str, float]] = []
    for b in bullets:
        m = _NUMERIC_BULLET_RE.match(str(b or ""))
        if not m:
            continue
        label = sanitize_text(m.group("label") or "")
        val = parse_numeric(m.group("value"))
        if label and val is not None:
            points.append((label, float(val)))
    if len(points) < 3:
        return None
    points = points[:10]
    categories = [p[0] for p in points]
    values = [p[1] for p in points]
    return {
        "categories": categories,
        "series": [{"name": "Value", "values": values}],
        "x_axis_label": "Category",
        "y_axis_label": "Value",
        "x_axis_unit": "",
        "y_axis_unit": "",
    }


def promote_chart_slides(
    ppt_payload: list[dict[str, Any]],
    *,
    coerce_list: Callable[[Any], list],
    sanitize_text: Callable[[Any], str],
    parse_numeric: Callable[[Any], float | None],
) -> list[dict[str, Any]]:
    """Promote numeric bullet slides into chart slides when parsing is reliable."""
    out: list[dict[str, Any]] = []
    for s in ppt_payload:
        if not isinstance(s, dict):
            continue
        st = str(s.get("type") or "").strip().lower()
        if st == "bullet_standard":
            bullets = [str(x) for x in coerce_list(s.get("bullets"))]
            chart_data = chart_from_numeric_bullets(bullets, sanitize_text=sanitize_text, parse_numeric=parse_numeric)
            if chart_data and not s.get("chart_data"):
                promoted = dict(s)
                promoted["type"] = "chart"
                promoted["chart_type"] = infer_best_chart_type(chart_data, str(s.get("header", "")))
                promoted["chart_data"] = chart_data
                promoted["bullets"] = bullets[:2]
                out.append(promoted)
                continue
        out.append(s)
    return out


_TIME_SERIES_RE = re.compile(
    r"(?:Q[1-4]|FY|20\d{2}|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|Month|Year|Week)",
    re.IGNORECASE,
)

_PERCENTAGE_UNIT_RE = re.compile(r"^\s*%|percent", re.IGNORECASE)


def infer_best_chart_type(chart_data: dict[str, Any], header: str = "") -> str:
    """Infer the best chart type based on data characteristics.

    Rules:
    - Single series, ≤6 categories, values sum close to 100 → doughnut
    - Single series, ≤4 categories, proportional data → pie
    - 3+ series, same categories → radar
    - Time-series labels (years, months, quarters) → area
    - Descending values (funnel-like) → funnel
    - Header contains 'comparison'/'versus' with 2 series → column_clustered
    - Multiple series showing parts of a whole → stacked_bar
    - Default → bar
    """
    categories = chart_data.get("categories") or []
    series = chart_data.get("series") or []
    y_unit = str(chart_data.get("y_axis_unit") or "").strip().lower()
    header_lc = header.lower()

    num_categories = len(categories)
    num_series = len(series)

    if num_series == 0 or num_categories == 0:
        return "bar"

    # Get first series values
    first_values = (series[0].get("values") or []) if series else []
    numeric_values: list[float] = []
    for value in first_values:
        if isinstance(value, (int, float)):
            numeric_values.append(float(value))
            continue
        if isinstance(value, str):
            candidate = value.strip().replace(",", "")
            if not candidate:
                continue
            try:
                numeric_values.append(float(candidate))
            except ValueError:
                continue

    # Check if data looks like percentages summing to ~100
    is_percentage = _PERCENTAGE_UNIT_RE.search(y_unit) is not None
    values_sum = sum(numeric_values)

    # Single series: consider pie/doughnut
    if num_series == 1:
        if num_categories <= 6 and 90 <= values_sum <= 110:
            return "doughnut" if num_categories > 4 else "pie"
        if is_percentage and num_categories <= 6:
            return "doughnut" if num_categories > 4 else "pie"

    # Check for time-series categories
    cats_text = " ".join(str(c) for c in categories)
    if _TIME_SERIES_RE.search(cats_text):
        return "area"

    # Descending values → funnel
    if num_series == 1 and len(numeric_values) >= 3:
        if all(
            numeric_values[i] >= numeric_values[i + 1]
            for i in range(len(numeric_values) - 1)
        ):
            if numeric_values[0] > 0 and numeric_values[-1] < numeric_values[0] * 0.6:
                return "funnel"

    # Header-based detection
    if is_versus_or_difference(header) and num_series == 2:
        return "column_clustered"

    # 3+ series with same categories → radar for multi-dimensional comparisons
    if num_series >= 3 and num_categories >= 3 and num_categories <= 8:
        return "radar"

    # Multiple series showing composition → stacked_bar
    if num_series >= 2 and is_percentage:
        return "stacked_bar"

    return "bar"


def auto_select_chart_type(slide: dict[str, Any]) -> None:
    """Auto-select better chart type for chart slides that default to 'bar'.

    Only overrides if chart_type is 'bar' (the default/fallback).
    Preserves explicitly set chart types.
    """
    if not isinstance(slide, dict):
        return
    if str(slide.get("type") or "").strip().lower() != "chart":
        return
    current_type = str(slide.get("chart_type") or "bar").strip().lower()
    if current_type != "bar":
        return  # Preserve explicit chart type selections
    chart_data = slide.get("chart_data")
    if not isinstance(chart_data, dict):
        return
    header = str(slide.get("header") or "")
    inferred = infer_best_chart_type(chart_data, header)
    if inferred != "bar":
        slide["chart_type"] = inferred


def enforce_partitions(
    ppt_payload: list[dict[str, Any]],
    *,
    start_after_payload_index: int = 1,
    sanitize_header: Callable[[Any], str],
    group_size: int = 5,
) -> list[dict[str, Any]]:
    """Ensure content slides are grouped under partitions (3-5 slides per section)."""
    enforced: list[dict[str, Any]] = []
    content_since_partition = 0
    group_size = max(2, int(group_size or 3))

    for idx, s in enumerate(ppt_payload):
        if not isinstance(s, dict):
            continue
        st = str(s.get("type") or "").strip().lower()

        if st == "partition":
            enforced.append(s)
            content_since_partition = 0
            continue

        is_content = st not in ("partition", "closing")
        if idx >= start_after_payload_index and is_content:
            prev = enforced[-1] if enforced else None
            prev_type = str(prev.get("type") or "").strip().lower() if isinstance(prev, dict) else ""
            needs_partition = (content_since_partition == 0) or (content_since_partition >= group_size)
            if needs_partition and prev_type != "partition":
                header = sanitize_header(s.get("header") or "Section")
                enforced.append(
                    {
                        "type": "partition",
                        "header": header,
                        "purpose": f"Section introduction for {header}",
                        "speaker_notes": "",
                        "source_quotes": [],
                        "slide_id": f"SEC_{str(s.get('slide_id') or idx)}",
                    }
                )
                content_since_partition = 0
        enforced.append(s)
        if is_content:
            content_since_partition += 1
    return enforced


def reshape_slides_for_density(
    ppt_payload: list[dict[str, Any]],
    *,
    toc_bullet_cap: int = 7,
    bullet_cap: int = 7,
    two_column_bullet_cap: int = 6,
    smartart_item_cap: int = 6,
) -> list[dict[str, Any]]:
    """Deterministically reduce crowding and split dense bullet slides."""
    out: list[dict[str, Any]] = []

    for s in ppt_payload:
        if not isinstance(s, dict):
            continue

        slide = dict(s)
        st = str(slide.get("type") or "").strip().lower()
        header = str(slide.get("header") or "").strip()
        header_lc = header.lower()
        is_toc = "table of contents" in header_lc or header_lc in {"contents", "agenda"}

        if st == "smartart" and isinstance(slide.get("items"), list):
            slide["items"] = [str(x) for x in slide.get("items") or []][:smartart_item_cap]
            out.append(slide)
            continue

        if st == "two_column" and isinstance(slide.get("columns"), list):
            cols = []
            for c in slide.get("columns") or []:
                if isinstance(c, dict):
                    col = dict(c)
                    if isinstance(col.get("bullets"), list):
                        col["bullets"] = [str(x) for x in col.get("bullets") or []][:two_column_bullet_cap]
                    cols.append(col)
            slide["columns"] = cols
            out.append(slide)
            continue

        if st == "bullet_standard" and isinstance(slide.get("bullets"), list):
            bullets = [str(x) for x in slide.get("bullets") or [] if str(x).strip()]
            cap = toc_bullet_cap if is_toc else bullet_cap
            if len(bullets) <= cap:
                slide["bullets"] = bullets
                out.append(slide)
                continue

            chunks = [bullets[i : i + cap] for i in range(0, len(bullets), cap)]
            first = dict(slide)
            first["bullets"] = chunks[0]
            out.append(first)

            if not is_toc:
                for idx, chunk in enumerate(chunks[1:], start=2):
                    follow = dict(slide)
                    follow["header"] = f"{header} (cont. {idx})" if header else f"Continuation ({idx})"
                    follow["bullets"] = chunk
                    follow["slide_id"] = f"{str(slide.get('slide_id') or header or 'S')}_CONT_{idx}"
                    out.append(follow)
            continue

        out.append(slide)

    return out


def apply_deck_enforcements(
    ppt_payload: list[dict[str, Any]],
    *,
    coerce_list: Callable[[Any], list],
    sanitize_text: Callable[[Any], str],
    sanitize_header: Callable[[Any], str],
    parse_numeric: Callable[[Any], float | None],
    partition_start_after_payload_index: int = 2,
    partition_group_size: int = 5,
    bullet_min_words: int = 30,
) -> list[dict[str, Any]]:
    """Pre-render enforcement layer: deterministic fixes + (optional) fail-fast guards."""
    payload = [s for s in ppt_payload if isinstance(s, dict)]
    for s in payload:
        header_lc = str(s.get("header") or "").strip().lower()
        st = str(s.get("type") or "").strip().lower()
        if "executive summary" not in header_lc:
            continue
        if st in {"two_column", "table"}:
            merged: list[str] = []
            cols = s.get("columns") or []
            if isinstance(cols, list):
                for c in cols[:6]:
                    if isinstance(c, dict):
                        merged.extend(str(x) for x in (c.get("bullets") or [])[:10] if str(x).strip())
            rows = s.get("rows") or []
            if isinstance(rows, list):
                for row in rows[:8]:
                    if isinstance(row, list):
                        merged.append(" | ".join(str(x) for x in row[:6]))
                    elif row:
                        merged.append(str(row))
            bullets_existing = s.get("bullets") if isinstance(s.get("bullets"), list) else []
            merged.extend(str(x) for x in bullets_existing if str(x).strip())
            s["type"] = "bullet_standard"
            s["bullets"] = merged or ["Executive summary content."]
            s.pop("columns", None)
            s.pop("headers", None)
            s.pop("rows", None)
    validate_exec_summary_structure(payload)
    payload = promote_chart_slides(
        payload,
        coerce_list=coerce_list,
        sanitize_text=sanitize_text,
        parse_numeric=parse_numeric,
    )
    payload = reshape_slides_for_density(payload)
    payload = enforce_partitions(
        payload,
        start_after_payload_index=partition_start_after_payload_index,
        sanitize_header=sanitize_header,
        group_size=partition_group_size,
    )
    # Auto-select better chart types for chart slides that default to 'bar'
    for s in payload:
        auto_select_chart_type(s)
    for s in payload:
        enforce_bullet_wordcount_with_speaker_notes(s, min_words=bullet_min_words)
    return payload

