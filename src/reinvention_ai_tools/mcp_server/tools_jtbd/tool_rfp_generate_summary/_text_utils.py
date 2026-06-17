"""Shared text utility functions for the generateSummary tool.

These pure-text helpers are used by evidence/, pipeline/, and correlated_summary.py.
Extracted here to avoid circular imports between sub-modules.
"""
from __future__ import annotations

import json
import re
from typing import Any


def sanitize_text(value: Any, *, max_len: int = 180) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"^```(?:json)?", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"```$", "", text).strip()
    if text.startswith("{") and text.endswith("}"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                for key in ("header", "title", "name", "summary", "claim", "id", "type"):
                    v = parsed.get(key)
                    if isinstance(v, str) and v.strip():
                        text = v.strip()
                        break
        except Exception:
            pass
    text = re.sub(r"\s+", " ", text).strip(" \"'[]{}")
    return text


def sanitize_header(value: Any) -> str:
    header = sanitize_text(value, max_len=90)
    if not header:
        return "Slide"
    if any(tok in header.lower() for tok in ('"payload"', '"type"', '"id"', "{", "}")):
        tokens = re.findall(r"[A-Za-z0-9]+", header)
        header = " ".join(tokens).strip().title()
    return header.strip() or "Slide"


def looks_like_noise_line(text: str) -> bool:
    line = str(text or "").strip()
    if not line:
        return True
    lc = line.lower()
    if any(
        tok in lc
        for tok in (
            "copyright",
            "all rights reserved",
            "accenture at hannover",
            "generated from multi-source evidence",
            "confidential",
            "for internal use",
        )
    ):
        return True
    if re.search(r"^\[?\s*turn\s*\d+\s*\]?\s*(user|assistant)\s*:", lc):
        return True
    if lc in {"assistant", "user", "system"}:
        return True
    if re.match(r"^[a-z0-9_]{10,}$", lc):
        return True
    if line.count('":') >= 2 or (line.count("{") + line.count("}")) >= 2:
        return True
    if any(tok in lc for tok in ('"payload"', '"type"', '"id"')):
        return True
    return False


def strip_conversation_prefix(text: str) -> str:
    line = str(text or "").strip()
    line = re.sub(r"^\[?\s*turn\s*\d+\s*\]?\s*(user|assistant|system)\s*:\s*", "", line, flags=re.IGNORECASE)
    return line.strip()


def clean_evidence_text(text: str) -> str:
    if not text:
        return ""
    out_lines: list[str] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = strip_conversation_prefix(raw)
        line = sanitize_text(line, max_len=400)
        if not line or looks_like_noise_line(line):
            continue
        key = line.lower()[:140]
        if key in seen:
            continue
        seen.add(key)
        out_lines.append(line)
    return "\n".join(out_lines)


def coerce_clean_list(value: Any, *, max_items: int = 8, max_len: int = 200) -> list[str]:
    if isinstance(value, list):
        raw_items = value
    elif isinstance(value, str) and value.strip():
        raw_items = [ln.strip(" -\u2022\t") for ln in value.splitlines() if ln.strip()]
    else:
        raw_items = []

    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        line = sanitize_text(strip_conversation_prefix(item), max_len=max_len)
        if not line:
            continue
        lc = line.lower()
        if (
            "see speaker notes" in lc
            or "key point from evidence" in lc
            or "detail or next step" in lc
            or "provide a clear roadmap" in lc
            or "instruction to" in lc
        ):
            continue
        if line.startswith("{") or line.startswith("["):
            continue
        if looks_like_noise_line(line):
            continue
        key = line.lower()[:100]
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(line)
        if len(cleaned) >= max_items:
            break
    return cleaned


def section(title: str, items: list[str] | str, *, bullet: bool = True) -> str:
    """Format a section with title and items."""
    if not items:
        return f"{title}\n\n(none)\n\n"
    if isinstance(items, str):
        return f"{title}\n\n{items}\n\n"
    block = "\n".join(f"- {sanitize_text(x, max_len=500)}" for x in items if x) if bullet else "\n".join(str(x) for x in items if x)
    return f"{title}\n\n{block}\n\n" if block else f"{title}\n\n(none)\n\n"


def is_image_url(url: str) -> bool:
    lowered = str(url or "").lower()
    if not lowered:
        return False
    if any(ext in lowered for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")):
        return True
    return any(tok in lowered for tok in ("content-type=image", "image/", "x-amz-signature"))


def extract_urls_from_text(text: str, *, max_urls: int = 30) -> list[str]:
    if not text:
        return []
    matches = re.findall(r"https?://[^\s<>\"]+", text, flags=re.IGNORECASE)
    urls: list[str] = []
    seen: set[str] = set()
    for raw in matches:
        cleaned = raw.rstrip(".,);]>'\"")
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        urls.append(cleaned)
        if len(urls) >= max_urls:
            break
    return urls


def extract_image_urls_from_any(value: Any, *, max_urls: int = 20) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def _walk(node: Any) -> None:
        if len(found) >= max_urls:
            return
        if isinstance(node, str):
            for url in extract_urls_from_text(node, max_urls=max_urls):
                if is_image_url(url):
                    key = url.lower()
                    if key not in seen:
                        seen.add(key)
                        found.append(url)
            return
        if isinstance(node, dict):
            for v in node.values():
                _walk(v)
            return
        if isinstance(node, list):
            for v in node:
                _walk(v)

    _walk(value)
    return found[:max_urls]


def safe_json_dumps(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=True, default=str)
    except Exception:
        return json.dumps(str(value), ensure_ascii=True)


# ── Dynamic bullet limits ───────────────────────────────────────────────────
# Instead of a single fixed cap, compute per-slide based on content density
# and slide type. This avoids both too-sparse and too-cramped slides.

# Fallback defaults (used when dynamic computation isn't applicable)
DEFAULT_MAX_BULLETS_PER_SLIDE = 7
DEFAULT_MAX_BULLETS_PER_SLIDE_BLUEPRINT = 13

# Per-layout-type caps: how many bullet items make sense for each visual form
BULLET_LIMITS_BY_SLIDE_TYPE: dict[str, int | None] = {
    "bullet_standard": None,  # use dynamic calculation
    "bullets": None,          # alias — use dynamic
    "section": None,          # use dynamic
    "two_column": 6,          # per column
    "table": None,            # governed by row count, not bullets
    "chart": 3,               # just annotations below chart
    "smartart": 8,            # process/flow steps
    "image_with_text": 5,     # beside-image bullets
    "partition": 0,           # no bullets (divider slide)
    "closing": 0,             # no bullets
}


def max_bullets_for_content(bullets: list[str], *, slide_type: str = "bullet_standard") -> int:
    """Dynamically decide how many bullets fit on a slide based on content density and type.

    Returns the recommended max bullet count for a single slide of the given type.
    """
    # If the slide type has a fixed cap, use it
    type_limit = BULLET_LIMITS_BY_SLIDE_TYPE.get(slide_type.lower())
    if type_limit is not None:
        return type_limit

    # Dynamic: compute from content density
    if not bullets:
        return DEFAULT_MAX_BULLETS_PER_SLIDE

    avg_chars = sum(len(str(b)) for b in bullets) / len(bullets)

    # Short bullets (labels, KPIs, single phrases) → allow more per slide
    if avg_chars < 40:
        return 10
    # Medium bullets (one-liners, typical business points)
    if avg_chars < 80:
        return 7
    # Long bullets (full sentences, multi-clause) → fewer to stay readable
    if avg_chars < 140:
        return 5
    # Very long (paragraph-style) → minimal per slide
    return 4


def max_bullets_for_blueprint(bullets: list[str], *, slide_type: str = "bullet_standard") -> int:
    """Blueprint-path limit: more generous than fallback, but still content-aware.

    The blueprint path has richer layout control, so we allow more items
    while still adapting to density.
    """
    type_limit = BULLET_LIMITS_BY_SLIDE_TYPE.get(slide_type.lower())
    if type_limit is not None:
        return type_limit

    if not bullets:
        return DEFAULT_MAX_BULLETS_PER_SLIDE_BLUEPRINT

    avg_chars = sum(len(str(b)) for b in bullets) / len(bullets)

    if avg_chars < 40:
        return 13
    if avg_chars < 80:
        return 10
    if avg_chars < 140:
        return 7
    return 5
