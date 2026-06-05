from __future__ import annotations

from io import BytesIO

import pytest
from pptx import Presentation

from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_presentation_claude_skills.claude_skills_ppt import (
    _parse_ppt_template_structure,
    _populate_template_with_slide_mapping,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_presentation_claude_skills.llm.slide_mapping_schema import (
    parse_slide_mapping_json,
    validate_slide_mapping_payload,
)


def _build_simple_template_bytes() -> bytes:
    presentation = Presentation()
    slide_layout = presentation.slide_layouts[1]  # Title and Content
    slide = presentation.slides.add_slide(slide_layout)
    slide.shapes.title.text = "Template Title"
    body = slide.placeholders[1]
    body.text = "Template Body"

    out = BytesIO()
    presentation.save(out)
    return out.getvalue()


def test_parse_template_structure_extracts_slide_and_placeholder_counts() -> None:
    template_bytes = _build_simple_template_bytes()

    structure = _parse_ppt_template_structure(
        content=template_bytes,
        filename="template.pptx",
    )

    assert structure["slide_count"] == 1
    assert structure["total_placeholders"] >= 2
    assert structure["total_title_placeholders"] >= 1
    assert structure["total_body_placeholders"] >= 1
    assert structure["slides"][0]["slide_index"] == 1


def test_populate_template_writes_title_body_and_notes() -> None:
    template_bytes = _build_simple_template_bytes()
    payload = {
        "schema_version": "1.0",
        "output_format": "slide_index_to_content_json",
        "slide_count": 1,
        "slides": [
            {
                "slide_index": 1,
                "title": "New Title",
                "body_bullets": ["Point A", "Point B"],
                "speaker_notes": ["Talk track 1", "Talk track 2"],
            }
        ],
    }

    output_bytes, stats = _populate_template_with_slide_mapping(
        template_bytes=template_bytes,
        mapping_payload=payload,
    )

    result = Presentation(BytesIO(output_bytes))
    slide = result.slides[0]

    assert slide.shapes.title.text == "New Title"
    assert "Point A" in slide.placeholders[1].text
    assert "Point B" in slide.placeholders[1].text
    assert "Talk track 1" in slide.notes_slide.notes_text_frame.text
    assert stats["mapped_slides"] == 1
    assert stats["titles_written"] == 1
    assert stats["bodies_written"] == 1
    assert stats["notes_written"] == 1


def test_slide_mapping_json_validation_rejects_duplicate_indexes() -> None:
    payload = {
        "schema_version": "1.0",
        "output_format": "slide_index_to_content_json",
        "slide_count": 2,
        "slides": [
            {"slide_index": 1, "title": "A", "body_bullets": [], "speaker_notes": []},
            {"slide_index": 1, "title": "B", "body_bullets": [], "speaker_notes": []},
        ],
    }

    with pytest.raises(ValueError, match="MODEL_OUTPUT_INVALID"):
        validate_slide_mapping_payload(payload)


def test_slide_mapping_json_parser_accepts_plain_json() -> None:
    raw = (
        '{'
        '"schema_version":"1.0",'
        '"output_format":"slide_index_to_content_json",'
        '"slide_count":1,'
        '"slides":[{"slide_index":1,"title":"X","body_bullets":[],"speaker_notes":[]}]'
        '}'
    )

    parsed = parse_slide_mapping_json(raw)
    assert parsed.slide_count == 1
    assert len(parsed.slides) == 1
