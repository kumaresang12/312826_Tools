"""LLM helpers for Claude skills tool."""

from .calls import (
    extract_context_with_llm,
    generate_file_with_skills,
    upload_file_to_foundry,
)
from .prompts import (
    CONTEXT_EXTRACTION_SYSTEM,
    DOCX_SKILLS_SYSTEM,
    PPT_SKILLS_SYSTEM,
)

# Backward-compatible alias
generate_ppt_with_skills = generate_file_with_skills

__all__ = [
    "extract_context_with_llm",
    "generate_file_with_skills",
    "generate_ppt_with_skills",
    "upload_file_to_foundry",
    "CONTEXT_EXTRACTION_SYSTEM",
    "DOCX_SKILLS_SYSTEM",
    "PPT_SKILLS_SYSTEM",
]
