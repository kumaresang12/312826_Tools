"""LLM helpers for Claude skills DOCX tool."""

# from .calls import (
from .calls_withgraphs import (
    build_structured_context_with_llm,
    generate_document_payload_with_llm,
    generate_docx_with_skills,
    upload_file_to_foundry,
)
# from .prompts import (
from .prompts_withgraph import (
    EVIDENCE_STRUCTURING_SYSTEM,
    DOCUMENT_DRAFT_SYSTEM,
    DIRECT_DOCX_SKILLS_SYSTEM,
)

__all__ = [
    "build_structured_context_with_llm",
    "generate_document_payload_with_llm",
    "generate_docx_with_skills",
    "upload_file_to_foundry",
    "EVIDENCE_STRUCTURING_SYSTEM",
    "DOCUMENT_DRAFT_SYSTEM",
    "DIRECT_DOCX_SKILLS_SYSTEM",
]
