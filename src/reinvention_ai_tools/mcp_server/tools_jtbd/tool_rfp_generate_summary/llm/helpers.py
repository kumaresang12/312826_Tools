from __future__ import annotations

import os
import re
from typing import Any


MAX_CHARS_PER_BLUEPRINT_CHUNK = 22_000
BLUEPRINT_CHUNK_OVERLAP = 500


def llm_api_key() -> str:
    return str(os.getenv("LLMLITE_API_KEY") or os.getenv("LLM_API_KEY") or "").strip()


def llm_api_base() -> str:
    return str(os.getenv("LLM_API_BASE") or "").strip()


def llm_api_version() -> str:
    return str(os.getenv("LLM_API_VERSION") or "").strip()


def llm_deployment() -> str:
    return str(os.getenv("LLM_DEPLOYMENT") or os.getenv("LLM_MODEL") or "").strip()


def llm_temperature_default() -> float:
    try:
        return float(os.getenv("LLM_TEMPERATURE", "0.2").strip() or "0.2")
    except (ValueError, TypeError):
        return 0.2


def llm_temperature_for_request(temperature: float, api_base: str) -> float:
    if (api_base or "").strip():
        return 1.0
    return temperature


def ensure_azure_env(api_key: str) -> None:
    base = llm_api_base()
    if not base:
        return
    os.environ["AZURE_API_BASE"] = base
    if api_key:
        os.environ["AZURE_API_KEY"] = api_key
    version = llm_api_version()
    if version:
        os.environ["AZURE_API_VERSION"] = version


def ensure_groq_api_key(api_key: str) -> None:
    if not api_key or not api_key.strip().startswith("gsk_"):
        return
    if os.getenv("GROQ_API_KEY"):
        return
    os.environ["GROQ_API_KEY"] = api_key.strip()


def is_openai_style_model(model: str) -> bool:
    m = str(model or "").strip().lower()
    return m.startswith("gpt-") or m.startswith("gpt4") or m.startswith("o1-") or m == "gpt-4o"


def litellm_model(model: str, api_key: str, api_base: str | None = None) -> str:
    model = str(model or "").strip()
    if not model:
        model = str(os.getenv("LLM_MODEL") or "").strip()

    base = (
        (api_base or "").strip()
        or llm_api_base()
        or str(os.getenv("AZURE_API_BASE") or "").strip()
        or str(os.getenv("OPENAI_API_BASE") or "").strip()
    ).strip()
    if base:
        deployment = llm_deployment() or model or "gpt-5.2-chat"
        return f"azure/{deployment}"
    if not model:
        return model
    if "/" in model:
        return model

    api_key = (api_key or "").strip()
    if api_key.startswith("gsk_") and is_openai_style_model(model):
        env_model = str(os.getenv("LLMLITE_MODEL") or os.getenv("LLM_MODEL") or "").strip()
        if env_model:
            model = env_model
            if "/" in model:
                return model
            return f"groq/{model}"
    if api_key.startswith("gsk_"):
        return f"groq/{model}"
    return model


def litellm_provider_from_model(litellm_model_name: str) -> str | None:
    if not litellm_model_name or "/" not in litellm_model_name:
        return None
    return litellm_model_name.split("/", 1)[0].strip() or None


def extract_first_json_object(text: str) -> str | None:
    if not text or not isinstance(text, str):
        return None
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*```\s*$", "", s)
    start = s.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escape = False
    i = start
    while i < len(s):
        c = s[i]
        if escape:
            escape = False
            i += 1
            continue
        if in_string:
            if c == '"':
                in_string = False
            elif c == "\\":
                escape = True
            i += 1
            continue
        if c == '"':
            in_string = True
            i += 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return s[start : i + 1]
        i += 1
    return None


def extract_first_json_array(text: str) -> str | None:
    if not text or not isinstance(text, str):
        return None
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*```\s*$", "", s)
    start = s.find("[")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escape = False
    i = start
    while i < len(s):
        c = s[i]
        if escape:
            escape = False
            i += 1
            continue
        if in_string:
            if c == '"':
                in_string = False
            elif c == "\\":
                escape = True
            i += 1
            continue
        if c == '"':
            in_string = True
            i += 1
            continue
        if c == "[" or c == "{":
            depth += 1
        elif c == "]" or c == "}":
            depth -= 1
            if depth == 0:
                return s[start : i + 1]
        i += 1
    return None


def chunk_text_for_llm(
    text: str,
    max_chars: int = MAX_CHARS_PER_BLUEPRINT_CHUNK,
    overlap: int = BLUEPRINT_CHUNK_OVERLAP,
) -> list[str]:
    text = (text or "").strip()
    if not text or len(text) <= max_chars:
        return [text] if text else []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        segment = text[start:end]
        if end < len(text):
            last_break = max(segment.rfind("\n\n"), segment.rfind("\n"), segment.rfind(". "))
            if last_break > max_chars // 2:
                segment = segment[: last_break + 1].rstrip()
                end = start + len(segment)
        chunks.append(segment)
        start = end - overlap if overlap > 0 and end < len(text) else end
    return chunks


def normalize_blueprint_llm_content(content: str, *, max_len: int = 50000) -> str:
    if not content or not isinstance(content, str):
        return ""
    s = content.strip().lstrip("\ufeff")
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\s*```\s*$", "", s).strip()
    if len(s) > max_len:
        s = s[:max_len]
    return s


def derisk_vocabulary_for_azure(text: str) -> str:
    if not text:
        return ""
    out = str(text)
    out = re.sub(r"\bdecommission\s+candidates\b", "retirement targets", out, flags=re.IGNORECASE)
    out = re.sub(r"\bdecommission\s+candidate\b", "retirement target", out, flags=re.IGNORECASE)
    out = re.sub(r"\boffshore\s*/\s*onshore\s*mix\b", "remote/local resource balance", out, flags=re.IGNORECASE)
    out = re.sub(r"\bonshore\s*/\s*offshore\s*mix\b", "local/remote resource balance", out, flags=re.IGNORECASE)
    out = re.sub(r"\b(\d+%)\s*offshore\b", r"\1 remote", out, flags=re.IGNORECASE)
    out = re.sub(r"\b(\d+%)\s*onshore\b", r"\1 local", out, flags=re.IGNORECASE)
    out = re.sub(r"\boffshore\b", "remote", out, flags=re.IGNORECASE)
    out = re.sub(r"\bonshore\b", "local", out, flags=re.IGNORECASE)
    out = re.sub(r"\bexecuting\s+(\d+)\s*[-–]\s*(\d+)\s*apps?\b", r"modernizing \1-\2 apps", out, flags=re.IGNORECASE)
    out = re.sub(r"\bexecute\s+(\d+)\s*[-–]\s*(\d+)\s*apps?\b", r"process \1-\2 apps", out, flags=re.IGNORECASE)
    out = re.sub(r"\bexecution\s+rate\b", "processing rate", out, flags=re.IGNORECASE)
    out = re.sub(r"\bestate\s+reduction\b", "portfolio optimization", out, flags=re.IGNORECASE)
    out = re.sub(r"\breduction\s+potential\b", "optimization potential", out, flags=re.IGNORECASE)
    out = re.sub(r"\bboard-ready\s+storyline\b", "executive summary", out, flags=re.IGNORECASE)
    return out


def sanitize_for_content_policy(text: str, max_chars: int = 6000) -> str:
    if not text:
        return ""
    out = str(text).strip()[:max_chars]
    out = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b", "[email]", out)
    out = re.sub(r"\b\d{10,}\b", "[number]", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    out = re.sub(r" {3,}", "  ", out)
    return out.strip()


def is_content_policy_error(exc: BaseException) -> bool:
    err_str = str(exc).lower()
    return (
        "content" in err_str and ("policy" in err_str or "filter" in err_str or "management" in err_str)
    ) or "contentpolicyviolation" in type(exc).__name__.lower()
