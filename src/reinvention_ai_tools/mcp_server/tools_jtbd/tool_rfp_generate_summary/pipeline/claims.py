"""Claim extraction and clustering pipeline helpers."""
from __future__ import annotations

import re
from typing import Any

from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary._text_utils import (
    clean_evidence_text,
    looks_like_noise_line,
    strip_conversation_prefix,
)


def normalize_claim_topic(claim: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", claim.lower())
    return " ".join(words[:5]) if words else "general"


def fallback_claims_from_evidence(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract claims from evidence without LLM.

    Extracts up to 50 claims from raw_text AND structured_data (tables,
    agent payloads) so that the downstream synthesis has real content.
    """
    source_id = str(evidence.get("source_id", "unknown"))
    text = clean_evidence_text(str(evidence.get("raw_text", "")).strip())

    # Also mine structured_data for table rows and nested payloads
    structured = evidence.get("structured_data") or {}
    extra_lines: list[str] = []
    if isinstance(structured, dict):
        tables = structured.get("tables")
        if isinstance(tables, list):
            extra_lines.extend(
                clean_evidence_text(str(t).strip()) for t in tables[:100] if str(t).strip()
            )
        table_structures = structured.get("table_structures")
        if isinstance(table_structures, list):
            for tbl in table_structures[:20]:
                if isinstance(tbl, dict):
                    headers = tbl.get("headers") if isinstance(tbl.get("headers"), list) else []
                    rows = tbl.get("rows") if isinstance(tbl.get("rows"), list) else []
                    if headers:
                        extra_lines.append("Table Headers: " + " | ".join(str(h) for h in headers[:8]))
                    for row in rows[:8]:
                        if isinstance(row, list):
                            extra_lines.append("Table Row: " + " | ".join(str(c) for c in row[:8]))
        chart_candidates = structured.get("chart_candidates")
        if isinstance(chart_candidates, list):
            for cand in chart_candidates[:8]:
                if isinstance(cand, dict):
                    title = str(cand.get("title", "Chart")).strip()
                    cats = cand.get("categories") if isinstance(cand.get("categories"), list) else []
                    extra_lines.append(f"Chart: {title} ({len(cats)} categories)")
        # Flatten nested payload values (agent outputs)
        for key in ("payload", "content", "datasets", "steps", "key_findings"):
            val = structured.get(key)
            if isinstance(val, str) and val.strip():
                extra_lines.append(clean_evidence_text(val.strip()))
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str) and item.strip():
                        extra_lines.append(clean_evidence_text(item.strip()))
                    elif isinstance(item, dict):
                        readable = ", ".join(f"{k}: {v}" for k, v in item.items() if v)
                        if readable:
                            extra_lines.append(readable)

    if not text and not extra_lines:
        return []

    # Split text into meaningful segments (paragraphs first, then sentences)
    segments: list[str] = []
    if text:
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
        for para in paragraphs:
            if len(para) <= 400:
                segments.append(para)
            else:
                sentences = re.split(r"(?<=[.!?])\s+", para)
                segments.extend(s.strip() for s in sentences if s.strip() and len(s.strip()) > 15)

    segments.extend(extra_lines)

    # Deduplicate and filter trivially short lines
    seen: set[str] = set()
    unique_segments: list[str] = []
    for seg in segments:
        seg2 = strip_conversation_prefix(seg)
        normalised = seg2.lower().strip()[:100]
        if (
            normalised
            and normalised not in seen
            and len(seg2.strip()) > 10
            and not looks_like_noise_line(seg2)
        ):
            seen.add(normalised)
            unique_segments.append(seg2.strip())

    claims: list[dict[str, Any]] = []
    for line in unique_segments[:50]:
        numbers = re.findall(r"\d+(?:\.\d+)?%?", line)
        confidence = 0.5
        if numbers:
            confidence = 0.7
        if any(kw in line.lower() for kw in ("roi", "savings", "cost", "revenue", "percent", "%")):
            confidence = 0.75
        claims.append(
            {
                "claim": line[:500],
                "topic": normalize_claim_topic(line),
                "entities": [],
                "numbers": numbers,
                "timeframe": "",
                "evidence_ref": source_id,
                "confidence": confidence,
            }
        )
    return claims


def cluster_claims(claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group claims by topic and sort by coverage."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for claim in claims:
        topic = str(claim.get("topic", "general")).strip().lower() or "general"
        buckets.setdefault(topic, []).append(claim)

    clusters: list[dict[str, Any]] = []
    for topic, items in buckets.items():
        avg_conf = sum(float(item.get("confidence", 0.5)) for item in items) / max(len(items), 1)
        clusters.append(
            {
                "topic": topic,
                "coverage": len(items),
                "confidence": round(avg_conf, 3),
                "claims": items,
            }
        )
    clusters.sort(key=lambda c: (c["coverage"], c["confidence"]), reverse=True)
    return clusters
