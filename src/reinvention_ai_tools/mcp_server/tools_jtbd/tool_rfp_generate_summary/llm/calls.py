from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from reinvention_ai_tools.mcp_server.services.llm_usage_events import LLMUsageEventContext
from reinvention_ai_tools.mcp_server.tools_jtbd.llm_http_client import async_chat_completion as acompletion


# Sensitive keys that should never be logged in clear text
SENSITIVE_KEYS = {"api_key", "authorization", "api_token", "access_token", "secret", "password"}


def redact_sensitive_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    """
    Create a redacted copy of kwargs dictionary, replacing sensitive values with '[REDACTED]'.
    
    This function ensures that sensitive information like API keys never flows to log files.
    
    Args:
        kwargs: Dictionary potentially containing sensitive information
        
    Returns:
        New dictionary with sensitive values redacted
    """
    redacted: dict[str, Any] = {}
    for k, v in kwargs.items():
        key_lower = str(k).lower()
        # Check if key name contains any sensitive terms
        if any(sensitive_key in key_lower for sensitive_key in SENSITIVE_KEYS):
            redacted[k] = "[REDACTED]"
        else:
            redacted[k] = v
    return redacted


def _ensure_litellm_debug_file_handler(litellm_debug_path: Path) -> None:
    """Attach a file handler to LiteLLM loggers (idempotent). No-op when litellm is not installed."""
    handler = logging.FileHandler(litellm_debug_path, mode="a", encoding="utf-8")
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    for logger_name in ("LiteLLM", "litellm", "LiteLLM.llm_custom_logger"):
        ll = logging.getLogger(logger_name)
        ll.setLevel(logging.DEBUG)
        # Avoid adding duplicates
        if not any(isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", None) == handler.baseFilename for h in ll.handlers):
            ll.addHandler(handler)


def log_claim_extraction_failure(
    *,
    log_dir: Path,
    error_log_filename: str,
    litellm_debug_filename: str,
    source_id: str,
    error: str,
    prompt: str = "",
    completion_kwargs_redacted: dict[str, Any] | None = None,
) -> tuple[str, str]:
    log_dir.mkdir(parents=True, exist_ok=True)
    error_log_path = log_dir / error_log_filename
    litellm_debug_path = log_dir / litellm_debug_filename
    try:
        with open(error_log_path, "a", encoding="utf-8") as f:
            f.write("\n" + "=" * 80 + "\n")
            f.write(f"[{datetime.now(timezone.utc).isoformat()}] claim_extraction_failed\n")
            f.write(f"source_id={source_id}\n")
            f.write(f"error={error}\n")
            if prompt:
                preview = prompt[:15000] + "..." if len(prompt) > 15000 else prompt
                f.write(f"prompt_sent_to_llm (length={len(prompt)}):\n---\n{preview}\n---\n")
            if completion_kwargs_redacted:
                f.write(f"request_kwargs_redacted={completion_kwargs_redacted}\n")
            f.write("LiteLLM debug is enabled; subsequent LLM calls will log to: " + str(litellm_debug_path) + "\n")
    except OSError:
        pass
    _ensure_litellm_debug_file_handler(litellm_debug_path)
    return str(error_log_path), str(litellm_debug_path)


def log_blueprint_llm_failure(
    *,
    log_dir: Path,
    error_log_filename: str,
    litellm_debug_filename: str,
    label: str,
    error: str,
    prompt: str = "",
    completion_kwargs_redacted: dict[str, Any] | None = None,
) -> tuple[str, str]:
    log_dir.mkdir(parents=True, exist_ok=True)
    error_log_path = log_dir / error_log_filename
    litellm_debug_path = log_dir / litellm_debug_filename
    try:
        with open(error_log_path, "a", encoding="utf-8") as f:
            f.write("\n" + "=" * 80 + "\n")
            f.write(f"[{datetime.now(timezone.utc).isoformat()}] blueprint_presentation_llm_failed\n")
            f.write(f"label={label}\n")
            f.write(f"error={error}\n")
            if prompt:
                preview = prompt[:15000] + "..." if len(prompt) > 15000 else prompt
                f.write(f"prompt_sent_to_llm (length={len(prompt)}):\n---\n{preview}\n---\n")
            if completion_kwargs_redacted:
                f.write(f"request_kwargs_redacted={completion_kwargs_redacted}\n")
            f.write("LiteLLM debug is enabled; subsequent LLM calls will log to: " + str(litellm_debug_path) + "\n")
    except OSError:
        pass
    _ensure_litellm_debug_file_handler(litellm_debug_path)
    return str(error_log_path), str(litellm_debug_path)


def log_final_llm_call(
    *,
    log_dir: Path,
    log_filename: str,
    call_type: str,
    model: str,
    messages: list[dict[str, Any]],
    response_content: str,
    extra: dict[str, Any] | None = None,
) -> str:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / log_filename
    try:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("\n" + "=" * 80 + "\n")
            f.write(f"[{datetime.now(timezone.utc).isoformat()}] final_llm_call\n")
            f.write(f"call_type={call_type}\n")
            f.write(f"model={model}\n")
            if extra:
                for k, v in extra.items():
                    f.write(f"{k}={v}\n")
            f.write("-" * 40 + " messages " + "-" * 40 + "\n")
            for msg in messages:
                role = msg.get("role", "unknown")
                content = (msg.get("content") or "")
                content_preview = (content[:16000] + "\n... [truncated]") if len(content) > 16000 else content
                f.write(f"[{role}]\n{content_preview}\n\n")
            f.write("-" * 40 + " response " + "-" * 40 + "\n")
            resp_preview = (response_content[:24000] + "\n... [truncated]") if len(response_content) > 24000 else response_content
            f.write(resp_preview + "\n")
    except OSError:
        pass
    return str(log_path)


async def extract_claims_with_llm(
    *,
    model: str,
    api_key: str,
    evidence: dict[str, Any],
    temperature: float,
    api_base: str = "",
    api_version: str = "",
    litellm_model: Callable[[str, str, str | None], str],
    litellm_provider_from_model: Callable[[str], str],
    clean_evidence_text: Callable[[str], str],
    derisk_vocabulary_for_azure: Callable[[str], str],
    sanitize_for_content_policy: Callable[[str, int], str],
    safe_json_dumps: Callable[[Any], str],
    strip_conversation_prefix: Callable[[str], str],
    sanitize_text: Callable[[Any, int], str],
    looks_like_noise_line: Callable[[str], bool],
    normalize_claim_topic: Callable[[str], str],
    logger,
    log_dir: Path,
    claim_error_log_filename: str,
    litellm_debug_filename: str,
    observability_context: LLMUsageEventContext | None = None,
) -> list[dict[str, Any]]:
    source_id = str(evidence.get("source_id", "unknown"))
    raw_text = str(evidence.get("raw_text", ""))
    cleaned_text = clean_evidence_text(raw_text)
    base_text = (cleaned_text or raw_text).strip()
    base_text = derisk_vocabulary_for_azure(base_text)
    snippet_full = sanitize_for_content_policy(base_text, 8000)
    snippet = (snippet_full or base_text)[:12000]
    payload_raw = safe_json_dumps(evidence.get("structured_data", {}))
    payload_derisked = derisk_vocabulary_for_azure(payload_raw)
    payload_sanitized = sanitize_for_content_policy(payload_derisked, 3500)
    payload = (payload_sanitized or payload_derisked)[:4000]

    prompt = (
        "CRITICAL: Extract ONLY claims that are explicitly stated or directly implied in the evidence. Do NOT extrapolate, or invent claims. If a claim is not clearly supported by the text, do not include it. Set confidence low (e.g. 0.3–0.5) for borderline cases."
        "Extract atomic claims from the given evidence.\n"
        "Respond with a JSON array of objects. Each object must have the keys: "
        "claim, topic, entities, numbers, timeframe, evidence_ref, confidence.\n"
        f"Source ID: {source_id}\n"
        f"Evidence Text:\n{snippet}\n\n"
        f"Structured Data:\n{payload}\n"
    )
    litellm_model_name = litellm_model(model, api_key, api_base or None)
    completion_kwargs: dict[str, Any] = {
        "model": litellm_model_name,
        "api_key": api_key,
        "messages": [
            {"role": "system", "content": "Respond with a JSON array only. No commentary or markdown."},
            {"role": "user", "content": prompt},
        ],
        "temperature": float(temperature),
    }
    provider = litellm_provider_from_model(litellm_model_name)
    if provider:
        completion_kwargs["custom_llm_provider"] = provider
    if api_base:
        completion_kwargs["api_base"] = api_base
    if api_version:
        completion_kwargs["api_version"] = api_version
    if observability_context:
        completion_kwargs["observability_context"] = observability_context.with_updates(
            operation_name="extract_claims_with_llm",
            metadata={"source_id": source_id},
        )

    try:
        response = await acompletion(**completion_kwargs)
        content = str(response.choices[0].message.content or "").strip()
    except Exception as exc:
        # Redact sensitive information before logging to prevent clear-text storage of credentials
        kwargs_redacted = redact_sensitive_kwargs(completion_kwargs)
        
        error_log_path, litellm_debug_path = log_claim_extraction_failure(
            log_dir=log_dir,
            error_log_filename=claim_error_log_filename,
            litellm_debug_filename=litellm_debug_filename,
            source_id=source_id,
            error=str(exc),
            prompt=prompt,
            completion_kwargs_redacted=kwargs_redacted,
        )
        try:
            logger.warning(
                "claim_extraction_failed",
                source_id=source_id,
                error=str(exc),
                error_log_path=error_log_path,
                litellm_debug_log_path=litellm_debug_path,
            )
        except Exception:
            pass
        raise

    if not content:
        return []
    if content.startswith("["):
        parsed = json.loads(content)
    else:
        match = re.search(r"\[.*\]", content, re.DOTALL)
        parsed = json.loads(match.group(0)) if match else []
    if not isinstance(parsed, list):
        return []

    normalized: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        claim = str(item.get("claim", "")).strip()
        if not claim:
            continue
        claim = strip_conversation_prefix(sanitize_text(claim, 500))
        if not claim or looks_like_noise_line(claim):
            continue
        normalized.append(
            {
                "claim": claim,
                "topic": str(item.get("topic", normalize_claim_topic(claim))).strip() or "general",
                "entities": item.get("entities", []) if isinstance(item.get("entities"), list) else [],
                "numbers": item.get("numbers", []) if isinstance(item.get("numbers"), list) else [],
                "timeframe": str(item.get("timeframe", "")).strip(),
                "evidence_ref": str(item.get("evidence_ref", source_id)).strip() or source_id,
                "confidence": float(item.get("confidence", 0.65) or 0.65),
            }
        )
    return normalized


async def generate_structured_summary_with_llm(
    *,
    source_type: str,
    evidence_items: list[dict[str, Any]],
    model: str,
    api_key: str,
    temperature: float,
    max_tokens: int,
    api_base: str = "",
    api_version: str = "",
    litellm_model: Callable[[str, str, str | None], str],
    litellm_provider_from_model: Callable[[str], str],
    sanitize_for_content_policy: Callable[[str, int], str],
    is_content_policy_error: Callable[[Exception], bool],
    logger,
    observability_context: LLMUsageEventContext | None = None,
) -> str:
    evidence_parts: list[str] = []
    visual_hints: list[str] = []
    for e in evidence_items:
        raw = str(e.get("raw_text") or "").strip()
        if raw:
            evidence_parts.append(raw)
        structured = e.get("structured_data") or {}
        if isinstance(structured, dict):
            for tbl in (structured.get("table_structures") or [])[:3]:
                if isinstance(tbl, dict) and tbl.get("headers"):
                    visual_hints.append(f"Table: {' | '.join(str(h) for h in tbl.get('headers', [])[:6])}")
            for cand in (structured.get("chart_candidates") or [])[:3]:
                if isinstance(cand, dict):
                    visual_hints.append(f"Chart: {cand.get('title', 'Chart')} ({len(cand.get('categories', []))} categories)")
            for url in (structured.get("image_urls") or [])[:5]:
                if url:
                    visual_hints.append(f"Image: {url}")
            if structured.get("image_url"):
                visual_hints.append(f"Image: {structured.get('image_url')}")

    raw_combined = "\n\n".join(evidence_parts)[:40000]
    if not raw_combined.strip():
        return ""

    visual_block = "\n".join(visual_hints[:15]) if visual_hints else "None explicitly extracted."
    system_msg = (
        "You are a professional document analyst. Your task is to transform project data into a structured "
        "markdown summary for a corporate proposal. Focus on maintaining technical accuracy, metrics, and key quotes."
    )

    async def _call_llm(combined: str) -> str:
        prompt = f"""Please analyze the provided information of type {source_type} and organize it into the following sections:

1. Problem Statement
2. Key Discussion Points
3. Current Landscape
4. Prior Engagement
5. Proposed Solutions
6. Journey Steps
7. PPT Preparation Notes
8. Visual Data (Charts/Tables/Images)

Use "N/A" if a section lacks content. Formatting: Use bullets for conciseness and keep headers exactly as listed above.

Use ONLY information from the SOURCE DATA FOR ANALYSIS section. Do NOT assume, or invent content. Use 'N/A' or 'Not provided' for sections where the source data gives no relevant information.

SOURCE DATA FOR ANALYSIS: {combined}

ADDITIONAL CONTEXT (VISUALS): {visual_block}
Process the data above and generate the markdown report accordingly."""

        litellm_model_name = litellm_model(model, api_key, api_base or None)
        completion_kwargs: dict[str, Any] = {
            "model": litellm_model_name,
            "api_key": api_key,
            "messages": [{"role": "system", "content": system_msg}, {"role": "user", "content": prompt}],
            "temperature": float(temperature),
            "max_tokens": max_tokens,
        }
        provider = litellm_provider_from_model(litellm_model_name)
        if provider:
            completion_kwargs["custom_llm_provider"] = provider
        if api_base:
            completion_kwargs["api_base"] = api_base
        if api_version:
            completion_kwargs["api_version"] = api_version
        if observability_context:
            completion_kwargs["observability_context"] = observability_context.with_updates(
                operation_name="generate_structured_summary_with_llm",
                metadata={"source_type": source_type},
            )
        response = await acompletion(**completion_kwargs)
        return str(response.choices[0].message.content or "").strip()

    combined = sanitize_for_content_policy(raw_combined, 6000)
    try:
        content = await _call_llm(combined)
        return content if content else ""
    except Exception as exc:
        if is_content_policy_error(exc):
            try:
                combined_retry = sanitize_for_content_policy(raw_combined, 2000)
                content = await _call_llm(combined_retry)
                return content if content else ""
            except Exception as retry_exc:
                try:
                    logger.warning("structured_summary_llm_failed", source_type=source_type, error=str(retry_exc))
                except Exception:
                    pass
                return ""
        try:
            logger.warning("structured_summary_llm_failed", source_type=source_type, error=str(exc))
        except Exception:
            pass
        return ""


async def run_excel_analysis_llm(
    *,
    prompt: str,
    model: str,
    api_key: str,
    temperature: float,
    api_base: str,
    api_version: str,
    litellm_model: Callable[[str, str, str | None], str],
    litellm_provider_from_model: Callable[[str], str],
    logger,
    observability_context: LLMUsageEventContext | None = None,
) -> str:
    """Run an Excel analysis prompt through the configured LLM; returns analysis text or empty string."""
    if not model or not api_key:
        return ""
    try:
        litellm_model_name = litellm_model(model, api_key, api_base or None)
        completion_kwargs: dict[str, Any] = {
            "model": litellm_model_name,
            "api_key": api_key,
            "messages": [
                {
                    "role": "system",
                    "content": "You are an expert data analyst. Provide thorough, actionable analysis with clear sections and bullet points.",
                },
                {"role": "user", "content": prompt},
            ],
            "temperature": float(temperature),
            "max_tokens": 16384,
        }
        provider = litellm_provider_from_model(litellm_model_name)
        if provider:
            completion_kwargs["custom_llm_provider"] = provider
        if api_base:
            completion_kwargs["api_base"] = api_base
        if api_version:
            completion_kwargs["api_version"] = api_version
        if observability_context:
            completion_kwargs["observability_context"] = observability_context.with_updates(
                operation_name="run_excel_analysis_llm",
            )
        response = await acompletion(**completion_kwargs)
        content = str(response.choices[0].message.content or "").strip()
        return content if content else ""
    except Exception as exc:
        try:
            logger.warning("excel_analysis_llm_failed", error=str(exc))
        except Exception:
            pass
        return ""


async def generate_proposal_deck_blueprint_llm(
    *,
    input_text: str,
    model: str,
    api_key: str,
    temperature: float,
    max_tokens: int,
    api_base: str,
    api_version: str,
    proposal_deck_blueprint_system: str,
    blueprint_merge_system: str,
    chunk_text_for_llm: Callable[[str, int, int], list[str]],
    normalize_blueprint_llm_content: Callable[[str, int], str],
    extract_first_json_object: Callable[[str], str | None],
    extract_first_json_array: Callable[[str], str | None],
    litellm_model: Callable[[str, str, str | None], str],
    litellm_provider_from_model: Callable[[str], str],
    logger,
    log_dir: Path,
    final_llm_call_log_filename: str,
    observability_context: LLMUsageEventContext | None = None,
) -> dict[str, Any] | None:
    if not (input_text.strip() and model and api_key):
        return None
    full_text = input_text.strip()
    chunks = chunk_text_for_llm(full_text, 40000, 500)
    if not chunks:
        return None

    async def _call_llm_async(messages: list[dict[str, Any]], call_type: str) -> str:
        litellm_model_name = litellm_model(model, api_key, api_base or None)
        kwargs: dict[str, Any] = {
            "model": litellm_model_name,
            "api_key": api_key,
            "messages": messages,
            "temperature": float(temperature),
            "max_tokens": max_tokens,
        }
        provider = litellm_provider_from_model(litellm_model_name)
        if provider:
            kwargs["custom_llm_provider"] = provider
        if api_base:
            kwargs["api_base"] = api_base
        if api_version:
            kwargs["api_version"] = api_version
        if observability_context:
            kwargs["observability_context"] = observability_context.with_updates(
                operation_name="generate_proposal_deck_blueprint_llm",
                metadata={"call_type": call_type},
            )
        response = await acompletion(**kwargs)
        content = str(response.choices[0].message.content or "").strip()
        log_final_llm_call(
            log_dir=log_dir,
            log_filename=final_llm_call_log_filename,
            call_type=call_type,
            model=litellm_model_name,
            messages=messages,
            response_content=content,
            extra={"max_tokens": max_tokens, "temperature": temperature},
        )
        return content

    first_content = f"Input proposal document:\n\n{chunks[0]}"
    content = await _call_llm_async(
        [{"role": "system", "content": proposal_deck_blueprint_system}, {"role": "user", "content": first_content}],
        "blueprint_initial",
    )
    if not content:
        return None
    content = normalize_blueprint_llm_content(content, 50000)
    if content.startswith('"') and ("deck_title" in content[:80] or '"slides"' in content[:80] or '"sections"' in content[:80]):
        content = "{" + content
    json_str = extract_first_json_object(content)
    current: dict[str, Any] | None = None
    if json_str:
        try:
            parsed = json.loads(json_str)
            if isinstance(parsed, dict):
                # Support both PPT ("slides") and DOCX ("sections") schemas
                slides = parsed.get("slides") or parsed.get("Slides")
                sections = parsed.get("sections") or parsed.get("Sections")
                if isinstance(slides, list) and len(slides) >= 1:
                    parsed["slides"] = slides
                    current = parsed
                elif isinstance(sections, list) and len(sections) >= 1:
                    parsed["sections"] = sections
                    current = parsed
        except json.JSONDecodeError:
            pass
    if current is None:
        array_str = extract_first_json_array(content)
        if array_str:
            try:
                items_list = json.loads(array_str)
                if isinstance(items_list, list) and len(items_list) >= 1:
                    # Detect if items are sections (have body_text) or slides
                    if any(isinstance(x, dict) and x.get("body_text") for x in items_list):
                        current = {"deck_title": "Proposal Document", "sections": items_list}
                    else:
                        current = {"deck_title": "Proposal Deck", "slides": items_list}
            except json.JSONDecodeError:
                pass
    if current is None:
        # Blueprint JSON parsing failed — log and retry with simpler instruction
        try:
            logger.warning(
                "blueprint_json_parse_failed",
                content_preview=content[:300] if content else "(empty)",
                content_len=len(content) if content else 0,
            )
        except Exception:
            pass
        # Retry: ask for a simpler JSON response
        retry_instruction = (
            "Your previous response could not be parsed as valid JSON. "
            "Please output ONLY a valid JSON object with this structure: "
            '{"deck_title": "...", "slides": [...]}. '
            "Include at least 10 slides covering all major topics from the input. "
            "Use ONLY information from the input — do NOT invent any facts. "
            "Return ONLY the JSON object, no markdown, no explanation."
        )
        retry_content = await _call_llm_async(
            [
                {"role": "system", "content": proposal_deck_blueprint_system},
                {"role": "user", "content": f"{first_content}\n\n{retry_instruction}"},
            ],
            "blueprint_retry_parse_failed",
        )
        if retry_content:
            retry_content = normalize_blueprint_llm_content(retry_content, 50000)
            retry_json = extract_first_json_object(retry_content)
            if retry_json:
                try:
                    retry_parsed = json.loads(retry_json)
                    if isinstance(retry_parsed, dict):
                        retry_slides = retry_parsed.get("slides") or retry_parsed.get("Slides")
                        if isinstance(retry_slides, list) and len(retry_slides) >= 1:
                            retry_parsed["slides"] = retry_slides
                            current = retry_parsed
                            try:
                                logger.info("blueprint_retry_parse_success", slide_count=len(retry_slides))
                            except Exception:
                                pass
                except json.JSONDecodeError:
                    pass
        if current is None:
            return None

    for i, chunk in enumerate(chunks[1:], start=2):
        merge_user = (
            f"Current blueprint (JSON):\n{json.dumps(current, ensure_ascii=False)}\n\n"
            f"Additional content (part {i} of {len(chunks)}):\n\n{chunk}"
        )
        merge_content = await _call_llm_async(
            [{"role": "system", "content": blueprint_merge_system}, {"role": "user", "content": merge_user}],
            f"blueprint_merge_chunk_{i}",
        )
        if not merge_content:
            continue
        merge_content = normalize_blueprint_llm_content(merge_content, 50000)
        merge_json = extract_first_json_object(merge_content)
        if merge_json:
            try:
                merged = json.loads(merge_json)
                if isinstance(merged, dict):
                    slides_merged = merged.get("slides") or merged.get("Slides")
                    sections_merged = merged.get("sections") or merged.get("Sections")
                    if isinstance(slides_merged, list) and len(slides_merged) >= 1:
                        merged["slides"] = slides_merged
                        current = merged
                    elif isinstance(sections_merged, list) and len(sections_merged) >= 1:
                        merged["sections"] = sections_merged
                        current = merged
            except json.JSONDecodeError:
                pass

    # Guard: if blueprint has too few slides, retry once with explicit instruction
    _MIN_BLUEPRINT_SLIDES = 8
    if current is not None:
        bp_slides = current.get("slides") or current.get("Slides") or []
        if isinstance(bp_slides, list) and 1 <= len(bp_slides) < _MIN_BLUEPRINT_SLIDES:
            try:
                logger.info(
                    "blueprint_too_short_retrying",
                    slide_count=len(bp_slides),
                    min_required=_MIN_BLUEPRINT_SLIDES,
                )
            except Exception:
                pass
            retry_instruction = (
                f"IMPORTANT: Your previous output only produced {len(bp_slides)} slides. "
                f"The input document contains substantial content that MUST be fully represented. "
                f"Re-read ALL the input below carefully and produce AT LEAST {_MIN_BLUEPRINT_SLIDES} content slides. "
                "Cover EVERY major topic, section, and data point from the input. "
                "Use ONLY information from the input — do NOT invent or assume any facts. "
                "If a statement is inferred from context (not directly stated), prefix it with <inferred>. "
                "Vary layouts: include smartart, chart, two_column, and table slides where the data supports it. "
                "Return ONLY valid JSON."
            )
            retry_content = await _call_llm_async(
                [
                    {"role": "system", "content": proposal_deck_blueprint_system},
                    {"role": "user", "content": f"{first_content}\n\n{retry_instruction}"},
                ],
                "blueprint_retry_short",
            )
            if retry_content:
                retry_content = normalize_blueprint_llm_content(retry_content, 50000)
                retry_json = extract_first_json_object(retry_content)
                if retry_json:
                    try:
                        retry_parsed = json.loads(retry_json)
                        if isinstance(retry_parsed, dict):
                            retry_slides = retry_parsed.get("slides") or retry_parsed.get("Slides") or []
                            if isinstance(retry_slides, list) and len(retry_slides) >= len(bp_slides):
                                retry_parsed["slides"] = retry_slides
                                current = retry_parsed
                                try:
                                    logger.info("blueprint_retry_success", new_slide_count=len(retry_slides))
                                except Exception:
                                    pass
                    except json.JSONDecodeError:
                        pass

    return current

