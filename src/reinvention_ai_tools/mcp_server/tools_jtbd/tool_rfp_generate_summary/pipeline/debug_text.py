"""Debug text builders for structured output (chat history, agent outputs, documents)."""
from __future__ import annotations

from typing import Any

from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary._text_utils import (
    clean_evidence_text,
    coerce_clean_list,
    looks_like_noise_line,
    sanitize_text,
    section,
    strip_conversation_prefix,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.ppt import (
    synthesis as ppt_synthesis,
)


def build_debug_chat_history_text(
    evidence_items: list[dict[str, Any]],
    chat_history: list[dict[str, str]],
    claims: list[dict[str, Any]],
    debug_download_urls: dict[str, str | None],
    document_urls: list[str],
) -> str:
    """Build debug output from chat history input only."""
    chat_ev = [e for e in evidence_items if e.get("source_type") == "chat_history"]
    chat_ev_ids = {e.get("source_id") for e in chat_ev}
    chat_claims = [c for c in claims if c.get("evidence_ref") in chat_ev_ids]

    out = "# Debug Output - Chat History\n\n"
    out += "Summary of conversation content shared as input.\n\n---\n\n"
    if not chat_history:
        out += "(No chat history was provided as input.)\n\n"

    # Problem statement: first user message or first substantial content
    problem: list[str] = []
    for item in chat_history:
        role = str(item.get("role", "")).lower()
        content = str(item.get("content", "")).strip()
        if not content or looks_like_noise_line(content):
            continue
        if role == "user" and len(content) > 20:
            problem.append(sanitize_text(content[:500], max_len=400))
            break
    if not problem and chat_history:
        first = chat_history[0].get("content", "")
        if first:
            problem.append(sanitize_text(str(first)[:500], max_len=400))
    out += section("Problem statement", problem or ["(No clear problem statement in chat.)"])

    # Key discussion points from chat turns
    discussion: list[str] = []
    for item in chat_history:
        content = strip_conversation_prefix(str(item.get("content", "")))
        content = sanitize_text(content, max_len=300)
        if content and not looks_like_noise_line(content) and len(content) > 15:
            discussion.append(content)
    discussion = list(dict.fromkeys(discussion))[:15]
    out += section("Challenges / Key discussion points", discussion or ["(Extract from conversation.)"])

    # Current scenario (from assistant responses or context)
    current: list[str] = []
    for item in chat_history:
        if str(item.get("role", "")).lower() == "assistant":
            content = sanitize_text(str(item.get("content", ""))[:400], max_len=350)
            if content and not looks_like_noise_line(content):
                current.append(content)
    out += section("Current Scenario or Landscape", current[:6] or ["(From conversation context.)"])

    # Prior engagement (keywords in chat)
    prior: list[str] = []
    for item in chat_history:
        raw = str(item.get("content", ""))[:600].lower()
        if any(kw in raw for kw in ("engagement", "prior", "previous", "client", "project", "delivery", "experience")):
            prior.append(sanitize_text(str(item.get("content", ""))[:300], max_len=250))
    out += section("Prior engagement", prior[:6] or ["(Mentioned in conversation if applicable.)"])

    # Possible Solutions (from claims or assistant responses)
    solutions: list[str] = [c.get("claim", "")[:300] for c in chat_claims if c.get("claim")][:8]
    if not solutions:
        for item in chat_history:
            if str(item.get("role", "")).lower() == "assistant":
                content = str(item.get("content", ""))
                if any(kw in content.lower() for kw in ("solution", "recommend", "offer", "approach")):
                    solutions.append(sanitize_text(content[:300], max_len=250))
    out += section("Possible Solutions and Accenture offerings", solutions[:8] or ["(Extract from conversation.)"])

    # Journey steps
    steps: list[str] = []
    for item in chat_history:
        content = str(item.get("content", ""))
        if any(kw in content.lower() for kw in ("step", "phase", "roadmap", "timeline", "next")):
            steps.append(sanitize_text(content[:200], max_len=180))
    out += section("Journey steps", steps[:8] or ["(As discussed in conversation.)"])

    # Claims extracted from chat
    claim_lines = [c.get("claim", "")[:250] for c in chat_claims[:10] if c.get("claim")]
    out += section("Extracted claims (for PPT)", claim_lines or ["(No claims extracted.)"])

    out += "MinIO Bucket URLs\n\n"
    out += f"- Chat history: {debug_download_urls.get('chat_history') or '(not stored)'}\n"
    out += f"- Agent outputs: {debug_download_urls.get('agent_outputs') or '(not stored)'}\n"
    out += f"- Documents: {debug_download_urls.get('documents') or '(not stored)'}\n"
    if document_urls:
        out += "- Input document URLs:\n"
        for u in document_urls[:15]:
            out += f"  - {u}\n"
    out += "\n"
    return out


def build_debug_agent_outputs_structured(
    evidence_items: list[dict[str, Any]],
    agent_outputs: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    debug_download_urls: dict[str, str | None],
    document_urls: list[str],
) -> str:
    """Build debug output from agent outputs: structured extraction of payload content."""
    agent_ev = [e for e in evidence_items if e.get("source_type") == "agent_output"]
    agent_ev_ids = {e.get("source_id") for e in agent_ev}
    agent_claims = [c for c in claims if c.get("evidence_ref") in agent_ev_ids]

    out = "# Debug Output - Agent Outputs (Structured Extraction)\n\n"
    out += "Content extracted from agent output payloads. Charts, tables, flows, and key data.\n\n---\n\n"
    if not agent_ev:
        out += "(No agent outputs were provided as input.)\n\n"

    for idx, e in enumerate(agent_ev):
        source_id = e.get("source_id", f"agent_{idx + 1}")
        payload = (e.get("structured_data") or {}) if isinstance(e.get("structured_data"), dict) else {}
        raw_text = str(e.get("raw_text", ""))[:20000]

        out += f"## Agent Output {idx + 1}: {source_id}\n\n"

        if raw_text.strip():
            out += "### Raw Content\n\n"
            lines = clean_evidence_text(raw_text).splitlines()
            for line in lines[:60]:
                if line.strip():
                    out += f"- {sanitize_text(line, max_len=400)}\n"
            if len(lines) > 60:
                out += f"\n(... {len(lines) - 60} more lines)\n"
            out += "\n"

        table_structs = payload.get("table_structures") or []
        chart_cands = payload.get("chart_candidates") or []
        if table_structs:
            out += "### Tables\n\n"
            for t_idx, tbl in enumerate(table_structs[:5]):
                out += ppt_synthesis.table_to_markdown(tbl, sanitize_text=sanitize_text, max_rows=8) + "\n\n"
        if chart_cands:
            out += "### Charts\n\n"
            for c in chart_cands[:5]:
                if isinstance(c, dict):
                    title = c.get("title", "Chart")
                    cats = c.get("categories") or []
                    out += f"- **{title}**: categories={cats[:6]}\n"
            out += "\n"

        for key in ("charts", "summary", "context", "overview", "description", "findings"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                out += f"### {key.replace('_', ' ').title()}\n\n{sanitize_text(val[:1500], max_len=1500)}\n\n"
            elif isinstance(val, list) and val:
                out += f"### {key.replace('_', ' ').title()}\n\n"
                for v in val[:10]:
                    out += f"- {sanitize_text(str(v), max_len=300)}\n"
                out += "\n"

    claim_lines = [c.get("claim", "")[:250] for c in agent_claims[:10] if c.get("claim")]
    out += "## Extracted claims (for PPT)\n\n"
    out += "\n".join(f"- {cl}" for cl in claim_lines) if claim_lines else "(No claims extracted.)\n"

    out += "\n\nMinIO Bucket URLs\n\n"
    out += f"- Chat history: {debug_download_urls.get('chat_history') or '(not stored)'}\n"
    out += f"- Agent outputs: {debug_download_urls.get('agent_outputs') or '(not stored)'}\n"
    out += f"- Documents: {debug_download_urls.get('documents') or '(not stored)'}\n"
    if document_urls:
        out += "- Input document URLs:\n"
        for u in document_urls[:15]:
            out += f"  - {u}\n"
    out += "\n"
    return out


def build_debug_documents_text(
    evidence_items: list[dict[str, Any]],
    document_urls: list[str],
    claims: list[dict[str, Any]],
    debug_download_urls: dict[str, str | None],
) -> str:
    """Build debug output from document inputs only."""
    doc_ev = [e for e in evidence_items if e.get("source_type") == "document_url"]
    doc_ev_ids = {e.get("source_id") for e in doc_ev}
    doc_claims = [c for c in claims if c.get("evidence_ref") in doc_ev_ids]

    out = "# Debug Output - Documents (Structured Extraction)\n\n"
    out += "Content extracted from input files. Each document's context is structured by type.\n\n---\n\n"

    if not doc_ev:
        out += "(No documents were processed. Add document URLs as input.)\n\n"

    for idx, e in enumerate(doc_ev):
        source_id = e.get("source_id", f"doc_{idx + 1}")
        modality = str(e.get("modality", "document"))
        raw_text = str(e.get("raw_text", ""))[:40000]
        structured = e.get("structured_data") or {}
        if not isinstance(structured, dict):
            structured = {}

        doc_url = ""
        for c in e.get("citations") or []:
            if isinstance(c, dict) and c.get("document_url"):
                doc_url = str(c["document_url"])
                break
        if not doc_url and idx < len(document_urls):
            doc_url = document_urls[idx]

        out += f"## Document {idx + 1}: {source_id} ({modality.upper()})\n\n"
        if doc_url:
            out += f"URL: {doc_url}\n\n"

        if raw_text:
            cleaned = clean_evidence_text(raw_text)
            summary_lines = cleaned.splitlines()
            summary_lines = [l.strip() for l in summary_lines if l.strip() and len(l.strip()) > 8]
            if summary_lines:
                out += "### Extracted Content\n\n"
                for line in summary_lines[:200]:
                    out += f"- {sanitize_text(line, max_len=500)}\n"
                if len(summary_lines) > 200:
                    out += f"\n(... {len(summary_lines) - 200} more lines)\n"
                out += "\n"
        elif modality in ("xlsx", "xls", "csv"):
            out += "### Extracted Content\n\n"
            out += "- Spreadsheet data; see Data Summary and tables below for structure and insights.\n\n"

        # Excel/CSV/XLS: data summary, tables, chart suggestions
        if modality in ("xlsx", "xls", "csv"):
            table_structs = structured.get("table_structures") or []
            chart_cands = structured.get("chart_candidates") or []
            out += "### Data Summary\n\n"
            if table_structs:
                for t_idx, tbl in enumerate(table_structs[:5]):
                    tid = tbl.get("table_id", f"Table {t_idx + 1}")
                    headers = tbl.get("headers") or []
                    rows = tbl.get("rows") or []
                    out += f"**{tid}** ({len(headers)} columns, {len(rows)} rows)\n\n"
                    md = ppt_synthesis.table_to_markdown(tbl, sanitize_text=sanitize_text, max_rows=8)
                    if md:
                        out += md + "\n\n"
            else:
                out += "(No structured tables extracted.)\n\n"

            if chart_cands:
                out += "### Suggested Charts for PPT\n\n"
                for c_idx, cand in enumerate(chart_cands[:5]):
                    title = cand.get("title", f"Chart {c_idx + 1}")
                    ctype = cand.get("chart_type", "bar")
                    cats = cand.get("categories") or []
                    series = cand.get("series") or []
                    out += f"- **{title}**: {ctype.upper()} chart"
                    if cats:
                        out += f" \u2013 categories: {', '.join(str(c) for c in cats[:6])}"
                    if len(series) == 2:
                        out += " (two-column comparison / versus)"
                    out += "\n"
                out += "\n"
            out += "### Flow / Process (if sequential data)\n\n"
            flow_steps: list[str] = []
            for tbl in (structured.get("table_structures") or [])[:2]:
                rows = tbl.get("rows") or []
                headers = tbl.get("headers") or []
                h_lower = " ".join(str(h).lower() for h in headers)
                if any(kw in h_lower for kw in ("step", "phase", "stage", "order", "sequence")):
                    for row in rows[:8]:
                        if isinstance(row, list) and row:
                            flow_steps.append(sanitize_text(str(row[0]), max_len=100))
            if flow_steps:
                out += " \u2192 ".join(flow_steps) + "\n\n"
            else:
                out += "(Extract sequential steps from data if applicable.)\n\n"

            excel_summary = structured.get("excel_analysis_summary")
            if isinstance(excel_summary, str) and excel_summary.strip():
                out += "### Excel analysis (insights)\n\n"
                out += sanitize_text(excel_summary[:8000], max_len=8000) + "\n\n"

        # PDF/DOCX: tables and images
        elif modality in ("pdf", "docx"):
            table_structs = structured.get("table_structures") or []
            image_count = structured.get("image_count", 0)
            image_urls = structured.get("image_urls") or []
            if table_structs:
                out += "### Tables\n\n"
                for tbl in table_structs[:4]:
                    out += ppt_synthesis.table_to_markdown(tbl, sanitize_text=sanitize_text, max_rows=6) + "\n\n"
            if image_count or image_urls:
                out += f"### Images: {image_count or len(image_urls)} extracted\n\n"
                for url in (image_urls or [])[:5]:
                    if isinstance(url, str) and url.startswith("http"):
                        out += f"- {url[:120]}...\n" if len(url) > 120 else f"- {url}\n"

        # Markdown / text: tables if present
        elif modality in ("markdown", "text"):
            table_structs = structured.get("table_structures") or []
            if table_structs:
                out += "### Tables\n\n"
                for tbl in table_structs[:4]:
                    out += ppt_synthesis.table_to_markdown(tbl, sanitize_text=sanitize_text, max_rows=6) + "\n\n"
        out += "\n"

    # Document-level claims
    claim_lines = [c.get("claim", "")[:250] for c in doc_claims[:10] if c.get("claim")]
    out += "## Extracted claims from documents (for PPT)\n\n"
    if claim_lines:
        for cl in claim_lines:
            out += f"- {cl}\n"
    else:
        out += "(No claims extracted.)\n"

    out += "MinIO Bucket URLs\n\n"
    out += f"- Chat history: {debug_download_urls.get('chat_history') or '(not stored)'}\n"
    out += f"- Agent outputs: {debug_download_urls.get('agent_outputs') or '(not stored)'}\n"
    out += f"- Documents: {debug_download_urls.get('documents') or '(not stored)'}\n"
    out += "- Input document URLs:\n"
    for u in document_urls[:15]:
        out += f"  - {u}\n"
    out += "\n"
    return out


def build_structured_debug_text(
    synthesis: dict[str, Any],
    evidence_items: list[dict[str, Any]],
    source_type_label: str,
    debug_download_urls: dict[str, str | None],
    document_urls: list[str],
) -> str:
    """Build combined structured text (for correlated_summary.md). Uses synthesis from all sources."""
    cs = synthesis.get("correlated_summary") or {}

    out = f"# Correlated Summary - {source_type_label}\n\n"
    out += "---\n\n"

    problem = coerce_clean_list(cs.get("context") or [], max_items=6, max_len=400)
    out += section("Problem statement", problem or ["(Summarize from evidence.)"])

    gaps = coerce_clean_list(cs.get("gaps") or [], max_items=8, max_len=300)
    risks = coerce_clean_list(cs.get("risks") or [], max_items=8, max_len=300)
    challenges = list(dict.fromkeys(gaps + risks))[:12]
    out += section("Challenges", challenges)

    current = coerce_clean_list(cs.get("current_state") or [], max_items=10, max_len=350)
    out += section("Current Scenario or Landscape", current)

    prior: list[str] = []
    for e in evidence_items:
        raw = str(e.get("raw_text", ""))[:800].strip()
        if not raw:
            continue
        if any(kw in raw.lower() for kw in ("engagement", "prior", "previous", "client", "project", "delivery")):
            prior.append(sanitize_text(raw, max_len=300))
    out += section("Prior engagement", prior[:6] or ["(Extract from documents or agent outputs if available.)"])

    recs = coerce_clean_list(cs.get("recommendations") or [], max_items=10, max_len=350)
    out += section("Possible Solutions and Accenture offerings", recs)

    roadmap = coerce_clean_list(cs.get("roadmap") or [], max_items=10, max_len=200)
    out += section("Journey steps", roadmap)

    metrics = coerce_clean_list(cs.get("metrics") or [], max_items=6, max_len=200)
    extra: list[str] = []
    for e in evidence_items:
        structured = e.get("structured_data") or {}
        if isinstance(structured, dict) and structured.get("note"):
            extra.append(sanitize_text(structured["note"], max_len=200))
    extra = list(dict.fromkeys(extra + metrics))[:8]
    out += section("Any additional point for PPT preparation", extra if extra else ["(As identified from evidence.)"])

    out += "MinIO Bucket URLs\n\n"
    out += f"- Chat history: {debug_download_urls.get('chat_history') or '(not stored)'}\n"
    out += f"- Agent outputs: {debug_download_urls.get('agent_outputs') or '(not stored)'}\n"
    out += f"- Documents: {debug_download_urls.get('documents') or '(not stored)'}\n"
    if document_urls:
        out += "- Input document URLs:\n"
        for u in document_urls[:15]:
            out += f"  - {u}\n"
    out += "\n"
    return out
