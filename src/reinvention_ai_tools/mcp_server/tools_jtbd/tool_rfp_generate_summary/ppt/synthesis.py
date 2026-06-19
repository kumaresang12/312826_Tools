from __future__ import annotations

import json
from typing import Any

from .._text_utils import max_bullets_for_content, max_bullets_for_blueprint


_INFERRED_TAG = "<inferred>"


def _strip_leading_bullet_markers(text: str) -> str:
    return str(text or "").strip().lstrip("-*• ").strip()


def _is_inferred_tagged(text: Any) -> bool:
    raw = _strip_leading_bullet_markers(str(text or ""))
    return raw.lower().startswith(_INFERRED_TAG)


def _normalize_inferred_tagged_line(text: Any) -> str:
    raw = _strip_leading_bullet_markers(str(text or ""))
    if not raw.lower().startswith(_INFERRED_TAG):
        return ""
    statement = raw[len(_INFERRED_TAG) :].strip()
    if not statement:
        return ""
    return f"{_INFERRED_TAG} {statement}"


def _looks_instruction_like(text: str) -> bool:
    t = str(text or "").strip().lower()
    return (
        "see speaker notes" in t
        or "key point from evidence" in t
        or "detail or next step" in t
        or "instruction to" in t
        or "provide a clear roadmap" in t
    )


def _clean_line(text: Any, *, sanitize_text, max_len: int) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    if _is_inferred_tagged(raw):
        line = _normalize_inferred_tagged_line(raw)
    else:
        line = sanitize_text(raw, max_len=max_len).strip()
    if not line:
        return ""
    if _looks_instruction_like(line):
        return ""
    line = line.strip(" -\t")
    return line


def _coerce_list_preserving_inferred(
    value: Any,
    *,
    max_items: int,
    sanitize_text,
    max_len: int,
) -> list[str]:
    if isinstance(value, list):
        items = value
    elif isinstance(value, tuple | set):
        items = list(value)
    elif isinstance(value, str):
        items = [ln for ln in value.splitlines() if ln and ln.strip()]
    elif value is None:
        items = []
    else:
        items = [value]
    out: list[str] = []
    for item in items:
        raw = str(item or "").strip()
        if not raw:
            continue
        if _is_inferred_tagged(raw):
            line = _normalize_inferred_tagged_line(raw)
        else:
            line = sanitize_text(raw, max_len=max_len).strip()
        if not line or _looks_instruction_like(line):
            continue
        out.append(line)
        if len(out) >= max_items:
            break
    return out


def _normalize_exec_summary_bullet(text: Any) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    inferred = _is_inferred_tagged(raw)
    canonical = _normalize_inferred_tagged_line(raw) if inferred else _strip_leading_bullet_markers(raw)
    if not canonical:
        return ""
    payload = canonical[len(_INFERRED_TAG) :].strip() if inferred else canonical
    if "|" in payload:
        left, right = [p.strip() for p in payload.split("|", 1)]
        if left and right:
            payload = f"{left}: {right}"
    normalized = payload.strip()
    if not normalized:
        return ""
    return f"{_INFERRED_TAG} {normalized}" if inferred else normalized


def _looks_like_toc_header(header: str) -> bool:
    h = str(header or "").strip().lower()
    return h in {"table of contents", "contents", "agenda"} or "table of contents" in h


def table_to_markdown(tbl: dict[str, Any], *, sanitize_text, max_rows: int = 15) -> str:
    headers = tbl.get("headers") or []
    rows = tbl.get("rows") or []
    if not headers and rows:
        headers = [f"Col{i+1}" for i in range(len(rows[0]))]
    if not headers:
        return ""
    headers = [sanitize_text(h, max_len=80) for h in headers[:12]]
    sep = "| " + " | ".join("---" for _ in headers) + " |"
    lines = ["| " + " | ".join(headers) + " |", sep]
    for row in rows[:max_rows]:
        cells = [sanitize_text(c, max_len=80) for c in (row if isinstance(row, list) else [row])[: len(headers)]]
        cells = cells + [""] * (len(headers) - len(cells))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def format_slide_instruction_md(
    slide: dict[str, Any],
    slide_index: int,
    *,
    sanitize_text,
    source_labels: list[str] | None = None,
) -> str:
    stype = str(slide.get("type", "bullet_standard")).strip()
    header = sanitize_text(str(slide.get("header", "Slide")), max_len=120)
    out = f"### Slide {slide_index}: {header}\n\n"
    out += f"- **Type**: `{stype}`\n"
    if source_labels:
        out += f"- **Source trace**: {', '.join(source_labels)}\n"
    if slide.get("purpose"):
        out += f"- **Purpose**: {sanitize_text(str(slide['purpose']), max_len=300)}\n"
    bullets = slide.get("bullets")
    if bullets and isinstance(bullets, list):
        out += "- **Bullets**:\n"
        for b in bullets:
            out += f"  - {sanitize_text(str(b), max_len=300)}\n"
    columns = slide.get("columns")
    if columns and isinstance(columns, list):
        out += "- **Columns**:\n"
        for c in columns[:6]:
            if isinstance(c, dict):
                ch = c.get("col_header") or c.get("title") or "Column"
                out += f"  - **{sanitize_text(str(ch), max_len=60)}**: "
                col_bullets = c.get("bullets") or []
                if col_bullets:
                    out += "; ".join(sanitize_text(str(x), max_len=80) for x in col_bullets) + "\n"
                else:
                    out += "(none)\n"
    items = slide.get("items")
    if items and isinstance(items, list):
        out += f"- **Items (e.g. process steps)**: {' → '.join(sanitize_text(str(x), max_len=60) for x in items[:10])}\n"
    if slide.get("headers") or slide.get("rows"):
        headers = slide.get("headers") or []
        rows = slide.get("rows") or []
        out += f"- **Table**: headers={headers[:6]}; {len(rows)} row(s)\n"
    if slide.get("image_url"):
        out += f"- **Image URL**: {sanitize_text(str(slide['image_url']), max_len=200)}\n"
    if slide.get("chart_type") or slide.get("chart_data"):
        out += f"- **Chart type**: {slide.get('chart_type', 'N/A')}\n"
    out += "\n"
    return out


def build_slide_deck_brief_md(
    synthesis: dict[str, Any],
    evidence_items: list[dict[str, Any]],
    chat_history: list[dict[str, str]],
    agent_outputs: list[dict[str, Any]],
    document_urls: list[str],
    *,
    sanitize_text,
    coerce_clean_list,
    debug_download_urls: dict[str, str | None] | None = None,
    llm_blueprint_input_text: str | None = None,
    llm_blueprint_output: dict[str, Any] | None = None,
) -> str:
    cs = synthesis.get("correlated_summary") or {}
    debug_urls = debug_download_urls or {}

    source_type_labels = {
        "chat_history": "chat_history",
        "agent_output": "agent_outputs",
        "document_url": "documents",
    }
    source_corpus: dict[str, str] = {"chat_history": "", "documents": "", "agent_outputs": ""}
    for e in evidence_items:
        src = source_type_labels.get(str(e.get("source_type", "")).strip(), "")
        if not src:
            continue
        raw = str(e.get("raw_text", "") or "").strip()
        if raw:
            source_corpus[src] += "\n" + raw[:10000]

    def infer_slide_sources(slide: dict[str, Any]) -> list[str]:
        parts: list[str] = []
        for key in ("header", "purpose"):
            if slide.get(key):
                parts.append(str(slide.get(key)))
        bullets = slide.get("bullets")
        if isinstance(bullets, list):
            parts.extend(str(x) for x in bullets[:20])
        items = slide.get("items")
        if isinstance(items, list):
            parts.extend(str(x) for x in items[:20])
        columns = slide.get("columns")
        if isinstance(columns, list):
            for c in columns[:6]:
                if isinstance(c, dict):
                    if c.get("col_header"):
                        parts.append(str(c.get("col_header")))
                    cb = c.get("bullets")
                    if isinstance(cb, list):
                        parts.extend(str(x) for x in cb[:12])
        txt = " ".join(parts).lower().strip()
        if not txt:
            return ["chat_history", "documents", "agent_outputs"]
        tokens = [t for t in txt.split() if len(t) > 4][:80]
        scores: dict[str, int] = {"chat_history": 0, "documents": 0, "agent_outputs": 0}
        for src in scores:
            corpus = source_corpus.get(src, "").lower()
            if not corpus:
                continue
            hit = 0
            for t in tokens:
                if t in corpus:
                    hit += 1
            scores[src] = hit
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        labels = [k for k, v in ranked if v > 0]
        return labels[:2] if labels else ["chat_history", "documents", "agent_outputs"]

    def section(title: str, items: list[str] | str, *, bullet: bool = True) -> str:
        if not items:
            return f"## {title}\n\n(none)\n\n"
        if isinstance(items, str):
            return f"## {title}\n\n{items}\n\n"
        block = "\n".join(f"- {sanitize_text(x, max_len=500)}" for x in items if x) if bullet else "\n".join(str(x) for x in items if x)
        return f"## {title}\n\n{block}\n\n" if block else f"## {title}\n\n(none)\n\n"

    problem = coerce_clean_list(cs.get("context") or [], max_items=6, max_len=400)
    if not problem and chat_history:
        problem = [sanitize_text(chat_history[0].get("content", "")[:500], max_len=400)] if chat_history else []
    out = section("Problem statement", problem or ["(Summarize from chat and documents.)"])
    out += section("Current state / scenario", coerce_clean_list(cs.get("current_state") or [], max_items=10, max_len=350))

    gaps = coerce_clean_list(cs.get("gaps") or [], max_items=8, max_len=300)
    risks = coerce_clean_list(cs.get("risks") or [], max_items=8, max_len=300)
    challenges = list(dict.fromkeys(gaps + risks))[:12]
    out += section("Challenges", challenges)

    prior: list[str] = []
    for e in evidence_items:
        raw = str(e.get("raw_text", ""))[:800].strip()
        if not raw:
            continue
        if any(kw in raw.lower() for kw in ("engagement", "prior", "previous", "client", "project", "delivery")):
            prior.append(sanitize_text(raw, max_len=300))
    if not prior:
        prior = ["(Extract from documents or agent outputs if available.)"]
    out += section("Prior engagements", prior[:6])

    out += section(
        "Possible Solutions or Accenture offerings",
        coerce_clean_list(cs.get("recommendations") or [], max_items=10, max_len=350),
    )
    out += section("Journey steps", coerce_clean_list(cs.get("roadmap") or [], max_items=10, max_len=200))

    if llm_blueprint_input_text:
        out += "## Raw LLM input used to create blueprint\n\n"
        out += "```text\n"
        out += (llm_blueprint_input_text or "").strip() + "\n"
        out += "```\n\n"
    if isinstance(llm_blueprint_output, dict) and llm_blueprint_output:
        try:
            blueprint_json = json.dumps(llm_blueprint_output, ensure_ascii=True, indent=2)
        except Exception:
            blueprint_json = str(llm_blueprint_output)
        out += "## Raw LLM output used for rendering (parsed blueprint JSON)\n\n"
        out += "```json\n"
        out += blueprint_json + "\n"
        out += "```\n\n"

    image_refs: list[str] = []
    for e in evidence_items:
        structured = e.get("structured_data") or {}
        if not isinstance(structured, dict):
            continue
        for url in (structured.get("image_urls") or [])[:5]:
            if url and str(url).strip():
                image_refs.append(str(url).strip())
        url_one = structured.get("image_url")
        if isinstance(url_one, str) and url_one.strip() and url_one not in image_refs:
            image_refs.insert(0, url_one.strip())
    image_refs = list(dict.fromkeys(image_refs))[:20]
    if image_refs:
        out += "## Images (references)\n\n"
        for ref in image_refs:
            out += f"- {ref}\n"
        out += "\n"
    else:
        out += "## Images (references)\n\n(none)\n\n"

    out += "## Tabular data / Comparison / Process / workflow\n\n"
    out += "*Tables and chart data below are extracted from documents; Excel/CSV inputs are converted to markdown tables and chart descriptions for slide deck use.*\n\n"
    tables_md: list[str] = []
    chart_descriptions: list[str] = []
    for e in evidence_items:
        structured = e.get("structured_data") or {}
        if not isinstance(structured, dict):
            continue
        for tbl in (structured.get("table_structures") or [])[:8]:
            if isinstance(tbl, dict):
                md = table_to_markdown(tbl, sanitize_text=sanitize_text)
                if md:
                    label = tbl.get("table_id") or "Table"
                    tables_md.append(f"### {label}\n\n" + md + "\n")
        for cand in (structured.get("chart_candidates") or [])[:5]:
            if isinstance(cand, dict):
                title = cand.get("title") or "Chart"
                cats = cand.get("categories") or []
                chart_descriptions.append(f"- **{title}**: {len(cats)} categories – use for trend/compare slides")
    if tables_md:
        out += "\n".join(tables_md)
    if chart_descriptions:
        out += "### Chart / trend data for slides\n\n" + "\n".join(chart_descriptions) + "\n\n"
    ppt_payload = synthesis.get("ppt_payload") or []
    process_slides = [s for s in ppt_payload if isinstance(s, dict) and (s.get("type") == "smartart" or (s.get("items")))]
    if process_slides:
        out += "### Process / workflow (from synthesis)\n\n"
        for s in process_slides[:3]:
            items = s.get("items") or []
            if items:
                out += "- " + " → ".join(sanitize_text(i, max_len=60) for i in items) + "\n"
    if not tables_md and not chart_descriptions and not process_slides:
        out += "(none – add from documents or agent outputs)\n\n"

    out += "## Slide-by-slide instructions (python-pptx blueprint)\n\n"
    out += "*This section lists the exact slide structures sent to python-pptx for deck generation.*\n\n"
    for idx, slide in enumerate(ppt_payload):
        if not isinstance(slide, dict):
            continue
        out += format_slide_instruction_md(
            slide,
            idx + 1,
            sanitize_text=sanitize_text,
            source_labels=infer_slide_sources(slide),
        )
    out += "\n"

    out += "## MinIO / document URLs (for reference)\n\n"
    out += "- **Chat history summary**: " + (debug_urls.get("chat_history") or "(not stored)") + "\n"
    out += "- **Agent outputs summary**: " + (debug_urls.get("agent_outputs") or "(not stored)") + "\n"
    out += "- **Documents summary**: " + (debug_urls.get("documents") or "(not stored)") + "\n"
    out += "- **Blueprint LLM I/O**: " + (debug_urls.get("blueprint_llm_io") or "(not stored)") + "\n"
    if document_urls:
        out += "- **Input document URLs**:\n"
        for u in document_urls[:15]:
            out += f"  - {u}\n"
    out += "\n"
    return out


def normalize_synthesis_slides(
    ppt_payload: Any,
    *,
    sanitize_header,
    sanitize_text,
    coerce_clean_list,
    looks_like_noise_line,
    parse_numeric,
    is_versus_or_difference,
    max_bullets_per_slide: int,
) -> list[dict[str, Any]]:
    if not isinstance(ppt_payload, list):
        return []
    normalized: list[dict[str, Any]] = []
    for slide in ppt_payload:
        if not isinstance(slide, dict):
            continue
        s = dict(slide)
        if "slide_type" in s and "type" not in s:
            s["type"] = s.pop("slide_type")
        if "type" in s and isinstance(s["type"], str):
            t = s["type"].strip().lower()
            aliases = {
                "bullet": "bullet_standard",
                "bulleted": "bullet_standard",
                "content": "bullet_standard",
                "section": "partition",
                "image": "image_with_text",
                "image_slide": "image_with_text",
                "table_slide": "table",
                "process_blocks": "smartart",
                "chart_slide": "chart",
                "graph": "chart",
            }
            s["type"] = aliases.get(t, t)
        if "title" in s and "header" not in s:
            s["header"] = s.pop("title")
        s["header"] = sanitize_header(s.get("header", "Slide"))
        if "executive summary" in s["header"].lower() and s.get("type") in {"two_column", "table"}:
            merged_bullets: list[str] = []
            if isinstance(s.get("columns"), list):
                for c in s.get("columns")[:6]:
                    if isinstance(c, dict):
                        for b in (c.get("bullets") or [])[:10]:
                            normalized_bullet = _normalize_exec_summary_bullet(b)
                            if normalized_bullet:
                                merged_bullets.append(normalized_bullet)
            if isinstance(s.get("rows"), list):
                for row in s.get("rows")[:6]:
                    if isinstance(row, list):
                        normalized_row = _normalize_exec_summary_bullet(" | ".join(str(x) for x in row[:6]))
                        if normalized_row:
                            merged_bullets.append(normalized_row)
                    elif row:
                        normalized_row = _normalize_exec_summary_bullet(row)
                        if normalized_row:
                            merged_bullets.append(normalized_row)
            if not merged_bullets:
                merged_bullets = _coerce_list_preserving_inferred(
                    s.get("bullets"),
                    max_items=max_bullets_for_content(
                        s.get("bullets") if isinstance(s.get("bullets"), list) else [],
                        slide_type="bullet_standard",
                    ),
                    sanitize_text=sanitize_text,
                    max_len=420,
                )
            s["type"] = "bullet_standard"
            s.pop("columns", None)
            s.pop("headers", None)
            s.pop("rows", None)
            s["bullets"] = merged_bullets
        if looks_like_noise_line(s["header"]):
            continue
        if "content" in s and "bullets" not in s and s.get("type") != "image_with_text":
            content = s.pop("content")
            if isinstance(content, list):
                s["bullets"] = content
            elif isinstance(content, str) and content.strip():
                s["bullets"] = [ln.strip() for ln in content.splitlines() if ln.strip()]
        if "points" in s and "bullets" not in s:
            s["bullets"] = s.pop("points")
        if "items" in s and "bullets" not in s and s.get("type") != "smartart":
            s["bullets"] = s.pop("items")
        if "bullets" in s:
            cleaned = []
            for b in _coerce_list_preserving_inferred(
                s.get("bullets"),
                max_items=9999,
                sanitize_text=sanitize_text,
                max_len=420,
            ):
                cl = _clean_line(b, sanitize_text=sanitize_text, max_len=420)
                if cl:
                    cleaned.append(cl)
            s["bullets"] = cleaned
        if "purpose" in s:
            s["purpose"] = sanitize_text(s.get("purpose"), max_len=220)
        if "source_quotes" in s:
            s["source_quotes"] = coerce_clean_list(s.get("source_quotes"), max_items=3, max_len=260)
        if "columns" in s and isinstance(s["columns"], list):
            for col in s["columns"]:
                if not isinstance(col, dict):
                    continue
                for alias in ("title", "header", "name", "label"):
                    if alias in col and "col_header" not in col:
                        col["col_header"] = col.pop(alias)
                        break
                if "content" in col and "bullets" not in col:
                    c = col.pop("content")
                    col["bullets"] = c if isinstance(c, list) else [c]
                if "points" in col and "bullets" not in col:
                    col["bullets"] = col.pop("points")
                col["col_header"] = sanitize_text(col.get("col_header", ""), max_len=48) or "Column"
                col_bullets: list[str] = []
                for b in _coerce_list_preserving_inferred(
                    col.get("bullets"),
                    max_items=max_bullets_for_content(
                        col.get("bullets") if isinstance(col.get("bullets"), list) else [],
                        slide_type="two_column",
                    ),
                    sanitize_text=sanitize_text,
                    max_len=320,
                ):
                    cl = _clean_line(b, sanitize_text=sanitize_text, max_len=320)
                    if cl:
                        col_bullets.append(cl)
                col["bullets"] = col_bullets
        table_obj = s.get("table")
        if isinstance(table_obj, dict):
            s.setdefault("headers", table_obj.get("headers", []))
            s.setdefault("rows", table_obj.get("rows", []))
        if "headers" in s:
            s["headers"] = coerce_clean_list(s.get("headers"), max_items=8, max_len=80)
        if "rows" in s and isinstance(s["rows"], list):
            parsed_rows: list[list[str]] = []
            for row in s["rows"][:15]:
                if isinstance(row, list):
                    parsed_rows.append([sanitize_text(c, max_len=90) for c in row[:8]])
                elif isinstance(row, str) and row.strip():
                    parsed_rows.append([sanitize_text(c, max_len=90) for c in row.split("|")[:8]])
            s["rows"] = parsed_rows
        if "data" in s and "chart_data" not in s and isinstance(s.get("data"), dict):
            s["chart_data"] = s.pop("data")
        if "chart" in s and "chart_data" not in s and isinstance(s.get("chart"), dict):
            s["chart_data"] = s.pop("chart")
        if "chart_type" in s and isinstance(s["chart_type"], str):
            ct = s["chart_type"].strip().lower()
            if ct in {"column", "histogram"}:
                s["chart_type"] = "bar"
            elif ct in {"linechart", "line_chart", "line"}:
                s["chart_type"] = "area"
            elif ct in {"column_clustered", "versus", "comparison", "two_column_chart"}:
                s["chart_type"] = "column_clustered"
            elif ct in {"donut"}:
                s["chart_type"] = "doughnut"
            elif ct in {"stacked", "stacked_bar", "bar_stacked"}:
                s["chart_type"] = "stacked_bar"
            elif ct in {"radar", "spider"}:
                s["chart_type"] = "radar"
            elif ct in {"scatter", "xy", "xy_scatter"}:
                s["chart_type"] = "scatter"
            elif ct in {"bubble"}:
                s["chart_type"] = "bubble"
            elif ct in {"funnel"}:
                s["chart_type"] = "funnel"
            elif ct in {"combo", "combination"}:
                s["chart_type"] = "combo"
            elif ct not in {"bar", "pie", "column_clustered", "doughnut", "area", "stacked_bar", "radar", "scatter", "bubble", "funnel", "combo"}:
                s["chart_type"] = "bar"
        if isinstance(s.get("chart_data"), dict):
            cdat = dict(s["chart_data"])
            if "labels" in cdat and "categories" not in cdat:
                cdat["categories"] = cdat.get("labels")
            if "values" in cdat and "series" not in cdat:
                cdat["series"] = [{"name": "Series 1", "values": cdat.get("values")}]
            cats = cdat.get("categories") if isinstance(cdat.get("categories"), list) else []
            cdat["categories"] = [sanitize_text(c, max_len=40) for c in cats[:12] if sanitize_text(c, max_len=40)]
            series = cdat.get("series") if isinstance(cdat.get("series"), list) else []
            normalized_series: list[dict[str, Any]] = []
            for ser in series[:4]:
                if not isinstance(ser, dict):
                    continue
                vals = ser.get("values") if isinstance(ser.get("values"), list) else []
                nvals = [v for v in (parse_numeric(v) for v in vals[:12]) if v is not None]
                if nvals:
                    normalized_series.append(
                        {"name": sanitize_text(ser.get("name", "Series"), max_len=40) or "Series", "values": nvals}
                    )
            cdat["series"] = normalized_series
            cdat["x_axis_label"] = sanitize_text(cdat.get("x_axis_label"), max_len=60) or "Category"
            cdat["y_axis_label"] = sanitize_text(cdat.get("y_axis_label"), max_len=60) or "Value"
            cdat["x_axis_unit"] = sanitize_text(cdat.get("x_axis_unit"), max_len=20) or "categories"
            cdat["y_axis_unit"] = sanitize_text(cdat.get("y_axis_unit"), max_len=20) or "count"
            s["chart_data"] = cdat
            if s.get("type") == "chart" and is_versus_or_difference(str(s.get("header", ""))) and len(normalized_series) == 2:
                s["chart_type"] = "column_clustered"
        if "image" in s and "image_url" not in s and isinstance(s["image"], str):
            s["image_url"] = s.pop("image")
        if "image_path" in s and "image_url" not in s and isinstance(s["image_path"], str):
            s["image_url"] = s.pop("image_path")
        if "caption" in s:
            s["caption"] = sanitize_text(s.get("caption"), max_len=160)
        normalized.append(s)
    return normalized


def proposal_blueprint_to_synthesis(
    blueprint: dict[str, Any],
    *,
    sanitize_text,
    sanitize_header,
    coerce_clean_list,
    parse_numeric,
    normalize_synthesis_slides,
    max_bullets_per_slide_blueprint: int,
) -> dict[str, Any]:
    slides_in = blueprint.get("slides") or []
    ppt_payload: list[dict[str, Any]] = []
    deck_title = str(blueprint.get("deck_title") or "Proposal Deck").strip() or "Proposal Deck"
    deck_subtitle: str | None = None
    layout_map = {
        "title": "title",
        "section": "partition",
        "two_column": "two_column",
        "bullets": "bullet_standard",
        "chart": "chart",
        "table": "table",
        "smartart": "smartart",
        "closing": "closing",
    }
    max_bullets = max_bullets_per_slide_blueprint  # default cap; overridden per-slide below
    toc_entries: list[str] = []
    has_toc_slide = False
    for s in slides_in:
        if not isinstance(s, dict):
            continue
        layout = str(s.get("layout", "")).strip().lower()
        title = sanitize_text(s.get("title", ""), max_len=90)
        if not title:
            continue
        if layout in {"title", "closing", "section"}:
            continue
        if _looks_like_toc_header(title):
            has_toc_slide = True
            continue
        toc_entries.append(title)
    toc_entries = list(dict.fromkeys(toc_entries))[:12]

    for s in slides_in:
        if not isinstance(s, dict):
            continue
        slide_id = sanitize_text(s.get("slide_id", ""), max_len=16) or ""
        layout = str(s.get("layout", "bullets")).strip().lower()
        slide_type = layout_map.get(layout, "bullet_standard")
        title = sanitize_text(s.get("title", ""), max_len=90) or "Slide"
        content = s.get("content") or {}
        if not isinstance(content, dict):
            content = {}
        purpose = sanitize_text(s.get("purpose", ""), max_len=220)
        source_quotes = coerce_clean_list(s.get("source_quotes"), max_items=3, max_len=260)
        speaker_notes = ""

        # TOC must always be a bullet agenda slide; never chart/table/smartart.
        if _looks_like_toc_header(title):
            has_toc_slide = True
            toc_bullets = [sanitize_text(x, max_len=80) for x in toc_entries if sanitize_text(x, max_len=80)]
            if not toc_bullets:
                toc_bullets = ["Executive Summary", "Current State", "Target State", "Roadmap", "Next Steps"]
            ppt_payload.append(
                {
                    "type": "bullet_standard",
                    "header": title,
                    "bullets": toc_bullets,
                    "purpose": purpose,
                    "source_quotes": source_quotes,
                    "slide_id": slide_id,
                    "speaker_notes": "",
                }
            )
            continue

        if slide_type == "title":
            deck_title = title or deck_title
            deck_subtitle = sanitize_text(content.get("subtitle"), max_len=120) or None
            continue
        if slide_type == "partition":
            ppt_payload.append({"type": "partition", "header": title, "purpose": purpose, "source_quotes": source_quotes, "slide_id": slide_id, "speaker_notes": speaker_notes})
            continue
        if slide_type == "two_column":
            bullets_left = _coerce_list_preserving_inferred(
                content.get("bullets_left"),
                max_items=max_bullets_for_blueprint(
                    content.get("bullets_left") if isinstance(content.get("bullets_left"), list) else [],
                    slide_type="two_column",
                ),
                sanitize_text=sanitize_text,
                max_len=1200,
            )
            bullets_right = _coerce_list_preserving_inferred(
                content.get("bullets_right"),
                max_items=max_bullets_for_blueprint(
                    content.get("bullets_right") if isinstance(content.get("bullets_right"), list) else [],
                    slide_type="two_column",
                ),
                sanitize_text=sanitize_text,
                max_len=1200,
            )
            ppt_payload.append({"type": "two_column", "header": title, "columns": [{"col_header": "Key points", "bullets": bullets_left or ["—"]}, {"col_header": "Details", "bullets": bullets_right or ["—"]}], "purpose": purpose, "source_quotes": source_quotes, "slide_id": slide_id, "speaker_notes": speaker_notes})
            continue
        if slide_type == "table":
            tbl = content.get("table") or {}
            headers = coerce_clean_list(tbl.get("headers"), max_items=8, max_len=80)
            rows = tbl.get("rows") or []
            if isinstance(rows, list):
                rows = [[sanitize_text(c, max_len=90) for c in (row if isinstance(row, list) else [row])[:8]] for row in rows[:15]]
            ppt_payload.append({"type": "table", "header": title, "headers": headers, "rows": rows, "purpose": purpose, "source_quotes": source_quotes, "slide_id": slide_id, "speaker_notes": speaker_notes})
            continue
        if slide_type == "chart":
            ch = content.get("chart") or {}
            chart_type = str(ch.get("type", "bar")).strip().lower()
            if chart_type == "line":
                chart_type = "area"
            if chart_type not in ("bar", "waterfall", "stacked_bar", "pie", "doughnut", "area", "radar", "scatter", "bubble", "funnel", "combo"):
                chart_type = "bar"
            series_in = ch.get("series") or []
            categories: list[str] = []
            series_out: list[dict[str, Any]] = []
            for ser in series_in[:3]:
                if not isinstance(ser, dict):
                    continue
                data = ser.get("data") or []
                xs: list[str] = []
                ys: list[float] = []
                for point in data[:12]:
                    if isinstance(point, dict):
                        x = point.get("x") or point.get("label")
                        y = parse_numeric(point.get("y") or point.get("value"))
                        if x is not None:
                            xs.append(str(x).strip() or "")
                        if y is not None:
                            ys.append(y)
                if not categories and xs:
                    categories = xs
                if ys:
                    series_out.append({"name": sanitize_text(ser.get("name", "Series"), max_len=40) or "Series", "values": ys})
            if not categories and series_out:
                max_len = max((len(ser.get("values", [])) for ser in series_out), default=0)
                categories = [str(i + 1) for i in range(max_len)]
            chart_data = {
                "categories": categories[:12],
                "series": series_out,
                "x_axis_label": ch.get("x_label") or "Category",
                "y_axis_label": ch.get("y_label") or "Value",
                "x_axis_unit": ch.get("x_unit") or "categories",
                "y_axis_unit": ch.get("y_unit") or "count",
            }
            callouts = content.get("callouts") or []
            bullets_from_callouts = []
            for co in callouts:
                if isinstance(co, dict) and (co.get("label") or co.get("value")):
                    bullets_from_callouts.append(f"{co.get('label', '')}: {co.get('value', '')} {co.get('unit', '')}".strip())
            ppt_payload.append({"type": "chart", "header": title, "chart_type": chart_type, "chart_data": chart_data, "bullets": bullets_from_callouts, "purpose": purpose, "source_quotes": source_quotes, "slide_id": slide_id, "speaker_notes": speaker_notes})
            continue
        if slide_type == "smartart":
            items = _coerce_list_preserving_inferred(
                content.get("items") or content.get("bullets_left"),
                max_items=12,
                sanitize_text=sanitize_text,
                max_len=1200,
            )
            diagram_type = str(content.get("diagram_type") or "process").strip().lower()
            if diagram_type not in ("process", "cycle", "pyramid", "matrix"):
                diagram_type = "process"
            if items:
                ppt_payload.append({"type": "smartart", "header": title, "items": items, "diagram_type": diagram_type, "purpose": purpose, "source_quotes": source_quotes, "slide_id": slide_id, "speaker_notes": speaker_notes})
            else:
                fallback_source = content.get("bullets_left") or content.get("bullets_right")
                bullets_fb = _coerce_list_preserving_inferred(
                    fallback_source,
                    max_items=max_bullets_for_blueprint(
                        fallback_source if isinstance(fallback_source, list) else [],
                        slide_type="bullet_standard",
                    ),
                    sanitize_text=sanitize_text,
                    max_len=1200,
                )
                ppt_payload.append({"type": "bullet_standard", "header": title, "bullets": bullets_fb or [purpose] if purpose else ["—"], "purpose": purpose, "source_quotes": source_quotes, "slide_id": slide_id, "speaker_notes": speaker_notes})
            continue
        bullets_left = _coerce_list_preserving_inferred(
            content.get("bullets_left"),
            max_items=max_bullets_for_blueprint(
                content.get("bullets_left") if isinstance(content.get("bullets_left"), list) else [],
                slide_type=slide_type,
            ),
            sanitize_text=sanitize_text,
            max_len=1200,
        )
        bullets_right = _coerce_list_preserving_inferred(
            content.get("bullets_right"),
            max_items=max_bullets_for_blueprint(
                content.get("bullets_right") if isinstance(content.get("bullets_right"), list) else [],
                slide_type=slide_type,
            ),
            sanitize_text=sanitize_text,
            max_len=1200,
        )
        callouts = content.get("callouts") or []
        bullets_extra = []
        for co in callouts:
            if isinstance(co, dict) and (co.get("label") or co.get("value")):
                bullets_extra.append(f"{co.get('label', '')}: {co.get('value', '')} {co.get('unit', '')}".strip())
        all_bullets = list(dict.fromkeys(bullets_left + bullets_right + bullets_extra))
        all_bullets = [
            b for b in (_clean_line(x, sanitize_text=sanitize_text, max_len=420) for x in all_bullets)
            if b
        ]
        if not all_bullets:
            all_bullets = [purpose] if purpose else ["—"]
        ppt_payload.append({"type": "closing" if slide_type == "closing" else "bullet_standard", "header": title, "bullets": all_bullets, "purpose": purpose, "source_quotes": source_quotes, "slide_id": slide_id, "speaker_notes": speaker_notes})

    # Ensure TOC is always present for deck navigation.
    if not has_toc_slide and ppt_payload:
        section_headers = [
            sanitize_text(s.get("header"), max_len=80)
            for s in ppt_payload
            if isinstance(s, dict)
            and s.get("type") not in {"partition", "closing"}
            and sanitize_text(s.get("header"), max_len=80)
            and not _looks_like_toc_header(str(s.get("header")))
        ]
        section_headers = list(dict.fromkeys(section_headers))[:12]
        if not section_headers:
            section_headers = ["Executive Summary", "Current State", "Target State", "Roadmap", "Next Steps"]
        toc_slide = {
            "type": "bullet_standard",
            "header": "Table of Contents",
            "bullets": section_headers,
            "purpose": "Agenda for the executive presentation",
            "source_quotes": [],
            "slide_id": "S02",
            "speaker_notes": "",
        }
        ppt_payload.insert(0, toc_slide)

    correlated_summary = {"context": [deck_title], "current_state": [], "gaps": [], "recommendations": [], "roadmap": [], "risks": [], "metrics": []}
    return {
        "correlated_summary": correlated_summary,
        "ppt_payload": normalize_synthesis_slides(ppt_payload),
        "coverage_report": {"used_sources": [], "missing_sources": [], "low_confidence_topics": []},
        "evidence_index": {},
        "deck_title": deck_title,
        "deck_subtitle": deck_subtitle,
        "client_name": blueprint.get("client_name"),
        "region": blueprint.get("region"),
        "palette_id": blueprint.get("palette_id"),
    }


def inject_excel_charts_into_synthesis(
    synthesis: dict[str, Any],
    evidence_items: list[dict[str, Any]],
    *,
    chart_candidates_from_table_structures,
    sanitize_text,
    sanitize_header,
    normalize_synthesis_slides,
    max_charts: int = 6,
) -> None:
    payload = synthesis.get("ppt_payload")
    if not isinstance(payload, list):
        payload = []
    chart_slides: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for evidence in evidence_items:
        structured = evidence.get("structured_data") or {}
        if not isinstance(structured, dict):
            continue
        chart_candidates = list(structured.get("chart_candidates") or [])
        if not chart_candidates and evidence.get("modality") in ("xlsx", "xls"):
            table_structs = structured.get("table_structures") or []
            if table_structs:
                chart_candidates = chart_candidates_from_table_structures(
                    table_structs,
                    source_id=evidence.get("source_id", "doc_1"),
                    max_candidates=max_charts,
                )
        for cand in chart_candidates[:max_charts]:
            if not isinstance(cand, dict) or len(chart_slides) >= max_charts:
                break
            title = sanitize_text(cand.get("title", "Data from documents"), max_len=90) or "Data from documents"
            title_key = title.lower().strip()[:60]
            if title_key in seen_titles:
                continue
            seen_titles.add(title_key)
            categories = cand.get("categories") or []
            series = cand.get("series") or []
            if not categories and not series:
                continue
            chart_type = str(cand.get("chart_type", "bar")).strip().lower() or "bar"
            if chart_type == "line":
                chart_type = "area"
            if chart_type not in ("bar", "pie", "column_clustered", "doughnut", "area", "stacked_bar", "radar", "scatter", "bubble", "funnel", "combo"):
                chart_type = "bar"
            chart_data = {
                "categories": [sanitize_text(c, max_len=40) for c in categories[:12]],
                "series": [
                    {"name": sanitize_text(s.get("name", "Series"), max_len=40) or "Series", "values": (s.get("values") or [])[:12]}
                    for s in series[:3]
                    if isinstance(s, dict) and (s.get("values") or [])
                ],
                "x_axis_label": sanitize_text(cand.get("x_axis_label"), max_len=60) or "Category",
                "y_axis_label": sanitize_text(cand.get("y_axis_label"), max_len=60) or "Value",
                "x_axis_unit": sanitize_text(cand.get("x_axis_unit"), max_len=20) or "categories",
                "y_axis_unit": sanitize_text(cand.get("y_axis_unit"), max_len=20) or "count",
            }
            if not chart_data["series"]:
                continue
            chart_slides.append(
                {
                    "type": "chart",
                    "header": sanitize_header(title),
                    "chart_type": chart_type,
                    "chart_data": chart_data,
                    "bullets": [f"Source: {evidence.get('source_id', 'documents')}"],
                    "source_quotes": [],
                }
            )
    if chart_slides:
        synthesis["ppt_payload"] = payload + normalize_synthesis_slides(chart_slides)
