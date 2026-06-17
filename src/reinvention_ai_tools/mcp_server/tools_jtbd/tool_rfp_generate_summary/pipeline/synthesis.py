"""Synthesis builders: fallback (no-LLM) and DOCX blueprint conversion."""
from __future__ import annotations

import re
from typing import Any

from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary._text_utils import (
    coerce_clean_list,
    sanitize_text,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary.excel_analyser import (
    extraction as excel_extraction,
)


def fallback_synthesis(
    clusters: list[dict[str, Any]],
    evidence_items: list[dict[str, Any]],
    source_presence: dict[str, bool],
    source_counts: dict[str, int],
) -> dict[str, Any]:
    """Build synthesis from clustered claims WITHOUT an LLM.

    Extracts actual claim texts from every cluster, separates numeric/KPI claims
    from qualitative findings, detects recommendations/risks/roadmap, and generates
    PPT slides with real data.
    """

    # -- collect all claims ------------------------------------------------
    all_claims: list[str] = []
    numbered_claims: list[str] = []
    for cluster in clusters:
        for claim in cluster.get("claims", []):
            text = str(claim.get("claim", "")).strip()
            if not text:
                continue
            all_claims.append(text)
            if re.search(r"\d", text):
                numbered_claims.append(text)

    # deduplicate (longest first so we keep the richest version)
    seen: set[str] = set()
    unique_claims: list[str] = []
    for c in sorted(all_claims, key=len, reverse=True):
        key = c.lower().strip()[:80]
        if key not in seen:
            seen.add(key)
            unique_claims.append(c)

    key_findings = coerce_clean_list(unique_claims, max_items=9999, max_len=220) or [
        "Insufficient evidence from provided sources"
    ]

    # -- current state (top claims per cluster) ----------------------------
    current_state: list[str] = []
    for cluster in clusters[:6]:
        for claim in cluster.get("claims", []):
            text = str(claim.get("claim", "")).strip()
            if text and len(current_state) < 8:
                current_state.append(text)
    current_state = coerce_clean_list(current_state, max_items=8, max_len=220) or [
        "No significant claims extracted from provided sources"
    ]

    # -- gaps --------------------------------------------------------------
    gaps: list[str] = []
    if not source_presence.get("chat_history"):
        gaps.append("No chat history provided - conversation context missing")
    if not source_presence.get("agent_outputs"):
        gaps.append("No agent outputs provided - analytical data missing")
    if not source_presence.get("document_urls"):
        gaps.append("No documents provided - reference material missing")
    low_conf = [cl for cl in clusters if float(cl.get("confidence", 1.0)) < 0.55]
    if low_conf:
        gaps.append(f"{len(low_conf)} topic(s) have low-confidence evidence")
    if not gaps:
        gaps = (
            ["Limited evidence extracted - consider providing more detailed sources"]
            if len(all_claims) < 5
            else ["All source streams present - review findings below"]
        )

    # -- recommendations (heuristic keyword scan) --------------------------
    recommendations: list[str] = []
    for claim in unique_claims:
        lc = claim.lower()
        if any(kw in lc for kw in ("recommend", "should", "suggest", "target", "need to", "must", "propose")):
            recommendations.append(claim)
    recommendations = coerce_clean_list(recommendations[:8], max_items=5, max_len=200) or [
        "Review extracted findings and validate with subject matter experts"
    ]

    # -- roadmap -----------------------------------------------------------
    roadmap: list[str] = []
    for claim in unique_claims:
        lc = claim.lower()
        if any(kw in lc for kw in ("phase", "step", "stage", "week", "month", "pilot", "scale")):
            roadmap.append(claim)
    roadmap = coerce_clean_list(roadmap[:8], max_items=5, max_len=70) or [
        "Discover",
        "Assess",
        "Plan",
        "Execute",
    ]

    # -- risks -------------------------------------------------------------
    risks: list[str] = []
    for claim in unique_claims:
        lc = claim.lower()
        if any(kw in lc for kw in ("risk", "challenge", "concern", "issue", "complex", "vulnerab")):
            risks.append(claim)
    risks = coerce_clean_list(risks[:8], max_items=5, max_len=180) or [
        "Source data completeness should be validated"
    ]

    # -- metrics -----------------------------------------------------------
    metrics = coerce_clean_list(numbered_claims[:8], max_items=6, max_len=180) if numbered_claims else [
        f"Sources analysed: chat={source_counts.get('chat_turns', 0)}, "
        f"agents={source_counts.get('agent_outputs', 0)}, docs={source_counts.get('documents', 0)}",
        f"Total claims extracted: {len(all_claims)}",
        f"Topic clusters: {len(clusters)}",
    ]

    correlated_summary = {
        "context": key_findings[:5],
        "current_state": current_state[:8],
        "gaps": gaps[:5],
        "recommendations": recommendations[:5],
        "roadmap": roadmap[:5],
        "risks": risks[:5],
        "metrics": metrics[:6],
    }

    # -- visual evidence: tables + image refs -------------------------------
    table_structs: list[dict[str, Any]] = []
    chart_candidates: list[dict[str, Any]] = []
    image_refs: list[str] = []
    for evidence in evidence_items:
        structured = evidence.get("structured_data") or {}
        if isinstance(structured, dict):
            ts = structured.get("table_structures")
            if isinstance(ts, list):
                for t in ts:
                    if isinstance(t, dict):
                        table_structs.append(t)
            cc = structured.get("chart_candidates")
            if isinstance(cc, list):
                for candidate in cc:
                    if isinstance(candidate, dict):
                        chart_candidates.append(candidate)
            image_url = structured.get("image_url")
            if isinstance(image_url, str) and image_url.strip():
                image_refs.append(image_url.strip())
            image_urls = structured.get("image_urls")
            if isinstance(image_urls, list):
                image_refs.extend(str(u).strip() for u in image_urls if str(u).strip())

    if table_structs and not chart_candidates:
        chart_candidates = excel_extraction.chart_candidates_from_table_structures(
            table_structs,
            source_id="document_evidence",
            sanitize_text=sanitize_text,
            max_candidates=2,
        )

    # -- PPT payload: basic slides (Title, Content, Executive Summary) ----
    ppt_payload: list[dict[str, Any]] = []

    # Content slide — key findings from extracted evidence only
    content_bullets: list[str] = []
    for cluster in clusters[:5]:
        for claim in cluster.get("claims", []):
            text = str(claim.get("claim", "")).strip()
            if text and text not in content_bullets:
                content_bullets.append(text)
    if not content_bullets:
        content_bullets = key_findings
    if content_bullets:
        ppt_payload.append({
            "type": "bullet_standard",
            "header": "Content",
            "bullets": content_bullets,
        })

    # Executive Summary — condensed summary from inputs only
    _exec_required_headers = (
        "Problem Statement",
        "Client Challenges",
        "Client Objectives",
        "Proposed Solution",
    )

    def _build_exec_summary_bullets_from_findings(findings: list[str]) -> list[str]:
        clean = [str(x).strip() for x in (findings or []) if str(x).strip()]
        if not clean:
            clean = ["Insufficient evidence from provided sources"]

        buckets: list[list[str]] = [[] for _ in _exec_required_headers]
        for i, txt in enumerate(clean[:12]):
            buckets[i % len(buckets)].append(txt)

        bullets_out: list[str] = []
        fallback = " ".join(clean[:3]).strip() or clean[0]
        for idx, h in enumerate(_exec_required_headers):
            body = " ".join(buckets[idx]).strip() or fallback
            bullets_out.append(f"{h}: {body}")
        return bullets_out

    exec_summary_bullets = _build_exec_summary_bullets_from_findings(key_findings)
    if exec_summary_bullets:
        ppt_payload.append({
            "type": "bullet_standard",
            "header": "Executive Summary",
            "bullets": exec_summary_bullets,
        })

    # Tables from documents (input-derived)
    if table_structs:
        best_table = table_structs[0]
        ppt_payload.append(
            {
                "type": "table",
                "header": "Extracted Data Table",
                "headers": best_table.get("headers", []),
                "rows": best_table.get("rows", []),
            }
        )

    # Charts from Excel/documents (input-derived)
    if chart_candidates:
        best_chart = chart_candidates[0]
        ppt_payload.append(
            {
                "type": "chart",
                "header": "Data Trend Overview",
                "chart_type": best_chart.get("chart_type", "bar"),
                "chart_data": {
                    "categories": best_chart.get("categories", []),
                    "series": best_chart.get("series", []),
                    "x_axis_label": best_chart.get("x_axis_label") or "Category",
                    "y_axis_label": best_chart.get("y_axis_label") or "Value",
                },
                "bullets": metrics if metrics else [],
            }
        )

    coverage_report = {
        "used_sources": [k for k, present in source_presence.items() if present],
        "missing_sources": [k for k, present in source_presence.items() if not present],
        "low_confidence_topics": [c["topic"] for c in clusters if float(c.get("confidence", 1.0)) < 0.55],
    }
    evidence_index = {
        "cluster_count": len(clusters),
        "total_claims": len(all_claims),
        "top_topics": [c["topic"] for c in clusters[:10]],
        "numbered_claims_count": len(numbered_claims),
    }
    return {
        "correlated_summary": correlated_summary,
        "ppt_payload": ppt_payload,
        "coverage_report": coverage_report,
        "evidence_index": evidence_index,
    }


def docx_blueprint_to_synthesis(blueprint: dict[str, Any]) -> dict[str, Any]:
    """Convert a DOCX-native blueprint (with 'sections') to a synthesis dict.

    Unlike the PPT path that converts to ppt_payload, this keeps sections in a
    document-native format (doc_sections) that the DOCX renderer uses directly.
    """
    sections = blueprint.get("sections") or []
    deck_title = str(blueprint.get("deck_title") or "Proposal Document").strip() or "Proposal Document"
    doc_sections: list[dict[str, Any]] = []

    for sec in sections:
        if not isinstance(sec, dict):
            continue
        title = str(sec.get("title") or "").strip()
        if not title:
            continue
        sec_type = str(sec.get("type") or "heading").strip().lower()
        body_text = str(sec.get("body_text") or "").strip()
        bullets = sec.get("bullets") or []
        if isinstance(bullets, str):
            bullets = [ln for ln in bullets.splitlines() if ln.strip()]
        elif not isinstance(bullets, list):
            bullets = []
        bullets = [str(b).strip() for b in bullets if str(b or "").strip()]

        entry: dict[str, Any] = {
            "title": title,
            "type": sec_type,
            "body_text": body_text,
            "bullets": bullets,
        }
        if sec.get("columns") and isinstance(sec["columns"], list):
            entry["columns"] = sec["columns"]
        if sec.get("table") and isinstance(sec["table"], dict):
            entry["table"] = sec["table"]
        if sec.get("chart") and isinstance(sec["chart"], dict):
            entry["chart"] = sec["chart"]

        doc_sections.append(entry)

    return {
        "correlated_summary": {"context": [deck_title], "current_state": [], "gaps": [], "recommendations": [], "roadmap": [], "risks": [], "metrics": []},
        "doc_sections": doc_sections,
        "ppt_payload": [],
        "coverage_report": {"used_sources": [], "missing_sources": [], "low_confidence_topics": []},
        "evidence_index": {},
        "deck_title": deck_title,
        "client_name": blueprint.get("client_name"),
        "palette_id": blueprint.get("palette_id"),
    }
