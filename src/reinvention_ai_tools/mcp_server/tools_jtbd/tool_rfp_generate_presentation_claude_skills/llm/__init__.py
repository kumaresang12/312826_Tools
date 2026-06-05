"""LLM helpers for Claude skills tool."""

from .calls import (
    extract_context_with_llm,
    generate_slide_mapping_with_llm,
    generate_file_with_skills,
    upload_file_to_foundry,
)
from .prompts import (
    build_slide_mapping_system_prompt,
    CONTEXT_EXTRACTION_SYSTEM,
    DOCX_SKILLS_SYSTEM,
    PPT_SKILLS_SYSTEM,
    SLIDE_MAPPING_SYSTEM_BASE,
)
from .slide_mapping_schema import (
    SLIDE_MAPPING_SCHEMA_VERSION,
    SlideMappingEntry,
    SlideMappingPayload,
    parse_slide_mapping_json,
    slide_mapping_json_schema,
    validate_slide_mapping_payload,
)

# Backward-compatible alias
generate_ppt_with_skills = generate_file_with_skills

__all__ = [
    "extract_context_with_llm",
    "generate_slide_mapping_with_llm",
    "generate_file_with_skills",
    "generate_ppt_with_skills",
    "upload_file_to_foundry",
    "CONTEXT_EXTRACTION_SYSTEM",
    "DOCX_SKILLS_SYSTEM",
    "PPT_SKILLS_SYSTEM",
    "SLIDE_MAPPING_SYSTEM_BASE",
    "build_slide_mapping_system_prompt",
    "SLIDE_MAPPING_SCHEMA_VERSION",
    "SlideMappingEntry",
    "SlideMappingPayload",
    "slide_mapping_json_schema",
    "parse_slide_mapping_json",
    "validate_slide_mapping_payload",
]
