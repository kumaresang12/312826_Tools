from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

SLIDE_MAPPING_SCHEMA_VERSION = "1.0"


class SlideMappingEntry(BaseModel):
    """Content assignment for a single slide index in the template."""

    model_config = ConfigDict(extra="forbid")

    slide_index: int = Field(..., ge=1, description="1-based slide index in the template.")
    title: str = Field(default="", description="Slide title text.")
    body_bullets: list[str] = Field(default_factory=list, description="Main bullet content for body placeholders.")
    speaker_notes: list[str] = Field(default_factory=list, description="Speaker notes lines for the slide.")


class SlideMappingPayload(BaseModel):
    """Strict model for Claude output that maps content onto template slides."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = Field(default=SLIDE_MAPPING_SCHEMA_VERSION)
    output_format: Literal["slide_index_to_content_json"] = Field(default="slide_index_to_content_json")
    slide_count: int = Field(..., ge=1)
    slides: list[SlideMappingEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_slides(self) -> "SlideMappingPayload":
        seen: set[int] = set()
        for slide in self.slides:
            if slide.slide_index in seen:
                raise ValueError(f"Duplicate slide_index in mapping: {slide.slide_index}")
            if slide.slide_index > self.slide_count:
                raise ValueError(
                    f"slide_index {slide.slide_index} exceeds declared slide_count {self.slide_count}"
                )
            seen.add(slide.slide_index)
        return self


def slide_mapping_json_schema() -> dict[str, Any]:
    """Return JSON schema dict for the strict slide mapping payload."""
    return SlideMappingPayload.model_json_schema()


def parse_slide_mapping_json(raw_text: str) -> SlideMappingPayload:
    """Parse JSON (optionally wrapped in markdown fences) into strict mapping payload."""
    text = str(raw_text or "").strip()
    text = re.sub(r"^```(?:json)?", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"```$", "", text).strip()
    if not text:
        raise ValueError("MODEL_OUTPUT_INVALID: Empty slide mapping response")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"MODEL_OUTPUT_INVALID: Invalid JSON: {exc}") from exc
    return validate_slide_mapping_payload(payload)


def validate_slide_mapping_payload(payload: Any) -> SlideMappingPayload:
    """Validate arbitrary payload against strict slide mapping schema."""
    try:
        return SlideMappingPayload.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"MODEL_OUTPUT_INVALID: Slide mapping schema validation failed: {exc}") from exc
