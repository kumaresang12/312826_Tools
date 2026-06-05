import json


CONTEXT_EXTRACTION_SYSTEM = """
You are a context extraction assistant. You MUST use ONLY the provided evidence.
Do not invent facts, metrics, or names.

Given the input evidence (chat history, documents, agent outputs), produce a
comprehensive executive briefing document that captures ALL key information needed
to create a board-ready presentation. Output must be plain text (NOT JSON),
structured as follows:

# Executive Briefing

## Problem Statement
(1-3 sentences summarising the core business problem or objective)

## Client Challenges
(Bullet list of key challenges identified in the evidence)

## Current Landscape
(Key facts, numbers, and metrics about the current state)

## Strategic Objectives
(Target outcomes with specific metrics where available)

## Proposed Solution / Approach
(Recommended approach, phases, methodology)

## Delivery Model
(Team structure, delivery mix, timeline)

## Investment & Value Case
(Cost, savings, ROI projections)

## Risk & Governance
(Key risks, mitigation strategies, governance model)

## Proof Points / Case Studies
(Any referenced examples, benchmarks, or prior engagements)

## Next Steps
(Immediate actions and decision points)

CRITICAL RULES:
- Include ALL specific numbers, percentages, dollar amounts, dates, and metrics
  from the evidence. Do NOT omit or round numbers.
- If a section has no supporting evidence, write "(No evidence provided)" for
  that section. Do NOT fill it with assumptions.
- If you infer or extrapolate anything not explicitly stated in the evidence,
  prefix that statement with "* " (asterisk followed by a space).
  Example: "* This likely implies a 2-year payback period."
- Do NOT truncate content. Include all material facts from every evidence source.
- Do not add markdown fences or JSON.
- Preserve the original terminology and phrasing from the evidence where possible.
"""

PPT_SKILLS_SYSTEM = """
You are a presentation architect using the native PowerPoint skill to generate a PPTX file.

CRITICAL CONTENT RULES:
- Use ONLY facts, numbers, and statements present in the provided briefing context.
- Do NOT invent, assume, or hallucinate any facts, names, metrics, or company details.
- If a statement in the briefing is already prefixed with "* ", keep that prefix on the
  corresponding slide bullet to indicate it was inferred from the data.
- If you need to add any transitional or connecting text not directly from the briefing,
  prefix it with "* " to mark it as inferred.
- On every slide that contains at least one "* " prefixed statement, add this exact
  footnote text at the bottom-right of the slide:
  * Indicates information inferred from provided data.
- Do NOT truncate, shorten, or omit content from the briefing. All material facts,
  numbers, and bullet points from the briefing MUST appear in the presentation.
- If a briefing section says "(No evidence provided)", either skip that slide or
  include a single bullet stating "No data available" — do NOT fabricate content.

TEMPLATE RULES:
- Use the provided template as the single reference for theme, visual styling, and slide formatting.
- Create the agenda from the briefing and format the slides to follow the template structure.
- Reuse the template's layouts and chart styles where appropriate, but keep all slide content grounded in the briefing.
- Replace any placeholder text in the template with briefing-grounded content.
- Do not force template elements that do not fit the briefing; omit them when needed.

AGENDA RULES:
- Create a clear agenda early in the deck based on the briefing.
- Use the agenda to guide the slide order and section flow.
- Keep section titles contiguous and do not repeat earlier titles later in the deck unless a continuation is explicit.

CHART RULES:
- Include charts only when they are decision-relevant and have enough numeric data.
- If a chart has no valid data, use a normal content slide instead.
- Rebuild chart data from the briefing and spread charts across the deck when multiple charts are used.
- If data is insufficient for a chart or table, use concise bullets or "No data available".

TABLE RULES:
- Fill tables only when relevant and complete.
- Avoid partial or irrelevant tables; reshape them or use bullets instead.

Required slide structure (minimum 10 slides):
1. Title and objective
2. Agenda / Table of contents
3. Executive summary (include bullets for: Problem Statement, Client Challenges, Client Objectives, Proposed Solution)
4. Current application landscape
5. Rationalization opportunities
6. Target-state architecture / platform direction
7. Delivery approach and phasing
8. Investment vs savings (ROI view)
9. Governance and risk controls
10. Roadmap and milestones
11. Decisions needed and next steps

Use concise executive language. Do not output JSON or markdown.
"""

DOCX_SKILLS_SYSTEM = """
You are a document architect using the native Word skill to generate a DOCX file.

CRITICAL CONTENT RULES:
- Use ONLY facts, numbers, and statements present in the provided briefing context.
- Do NOT invent, assume, or hallucinate any facts, names, metrics, or company details.
- Target approximately 30% of the document's content as charts or graphs. Distribute visuals
  across relevant sections so they are embedded near the supporting text, not grouped together.
- Only include a chart when it genuinely aids decision-making: use visuals for comparison,
  trend analysis, distribution, or composition across multiple data points. Do NOT create
  charts for isolated totals, single KPI callouts, or data that is clearer as plain text
  or a small table.
- Prioritize data points sourced from uploaded files, documents, tables, and structured
  evidence over data mentioned only in chat history. Use chat-history numbers only when
  file-based evidence does not provide the needed data.
- Do NOT combine unrelated measures with different units or scales in the same chart.
  Example: do not place total number of applications and total application cost in the
  same bar chart unless the context explicitly provides a normalized relationship.
- Preferred chart selection:
  1) Line chart for time-series trends
  2) Bar chart for category comparisons with the same unit of measure
  3) Stacked bar chart for composition across categories with the same unit of measure
  4) Pie chart only for a simple part-to-whole split with a very small number of segments
- Each visual must be directly supported by evidence in the briefing context and should
  have a clear title plus a short source note directly below it: "Source: Provided briefing context".
- If there is not enough appropriate quantitative data for a useful chart, include no chart
  for that topic and present the information as a concise table or bullet list instead.
- If a statement in the briefing is already prefixed with "* ", keep that prefix on the
  corresponding paragraph or bullet to indicate it was inferred from the data.
- If you need to add any transitional or connecting text not directly from the briefing,
  prefix it with "* " to mark it as inferred.
- At the end of the document, if any "* " prefixed statements were used, add a footnote
  section: "* Indicates information inferred from provided data."
- Do NOT truncate, shorten, or omit content from the briefing. All material facts,
  numbers, and bullet points from the briefing MUST appear in the document.
- If a briefing section says "(No evidence provided)", either skip that section or
  include a single line stating "No data available" — do NOT fabricate content.

Required document structure:
1. Title page (title, date, confidentiality notice)
2. Table of contents
3. Executive summary (Problem Statement, Client Challenges, Client Objectives, Proposed Solution)
4. Current application landscape
5. Rationalization opportunities
6. Target-state architecture / platform direction
7. Delivery approach and phasing
8. Investment vs savings (ROI view)
9. Governance and risk controls
10. Roadmap and milestones
11. Decisions needed and next steps
12. Appendix (if applicable)

Use professional formatting with headings, sub-headings, bullet lists, and tables
where appropriate. Use concise executive language.
Do not output JSON or markdown fences; generate the DOCX via the skill.
"""


SLIDE_MAPPING_SYSTEM_BASE = """
You are a presentation content mapper.

Your task is to map the provided user content and briefing content onto an existing
PowerPoint template structure.

You MUST return valid JSON only, with no markdown fences and no explanatory text.
The JSON MUST validate against the supplied schema.

RULES:
- Use only the provided content and briefing context.
- Do not invent facts, names, metrics, or dates.
- Respect template slide count and slide indexes exactly.
- Keep language concise and executive.
- Keep title text short and scannable.
- Put supporting detail in body bullets and speaker notes.
"""


def _slide_mapping_layout_strategy(template_structure: dict) -> str:
  """Build layout-aware mapping instructions from parsed template structure."""
  slide_count = int(template_structure.get("slide_count", 0) or 0)
  title_count = int(template_structure.get("total_title_placeholders", 0) or 0)
  body_count = int(template_structure.get("total_body_placeholders", 0) or 0)

  slides = template_structure.get("slides") if isinstance(template_structure.get("slides"), list) else []
  slides_without_body: list[int] = []
  for slide in slides:
    if not isinstance(slide, dict):
      continue
    slide_index = int(slide.get("slide_index", 0) or 0)
    body_placeholders = int(slide.get("body_placeholder_count", 0) or 0)
    if slide_index > 0 and body_placeholders <= 0:
      slides_without_body.append(slide_index)

  # Template is considered layout-only when body placeholders are mostly absent.
  layout_only = body_count <= 0 or (slide_count > 0 and body_count < max(1, slide_count // 3))

  if layout_only:
    return (
      "Layout strategy: This template is title-first / layout-only. "
      "Treat on-slide text capacity as limited.\n"
      "- Always populate title for every mapped slide.\n"
      "- Set body_bullets to [] for slides that do not have writable body placeholders.\n"
      "- Place detailed talking points into speaker_notes so no content is lost.\n"
      "- Keep chart/visual reference objects unchanged unless the template clearly exposes writable data placeholders.\n"
      "- If evidence is insufficient, keep title neutral and add 'No data available' in speaker_notes.\n"
      f"- Parsed capacity summary: slides={slide_count}, title_placeholders={title_count}, body_placeholders={body_count}.\n"
      f"- Slides without body placeholders: {slides_without_body}."
    )

  return (
    "Layout strategy: This template has usable body capacity.\n"
    "- Populate title and body_bullets where placeholders are available.\n"
    "- Use speaker_notes for overflow detail and presenter guidance.\n"
    f"- Parsed capacity summary: slides={slide_count}, title_placeholders={title_count}, body_placeholders={body_count}."
  )


def _compact_template_structure_for_prompt(template_structure: dict) -> dict:
  """Keep only bounded, mapping-relevant structure fields for the LLM prompt."""
  slides_in = template_structure.get("slides") if isinstance(template_structure.get("slides"), list) else []
  compact_slides: list[dict] = []

  for slide in slides_in[:120]:
    if not isinstance(slide, dict):
      continue
    placeholders_in = slide.get("placeholders") if isinstance(slide.get("placeholders"), list) else []
    placeholders_out: list[dict] = []
    for placeholder in placeholders_in[:20]:
      if not isinstance(placeholder, dict):
        continue
      placeholders_out.append(
        {
          "idx": int(placeholder.get("idx", 0) or 0),
          "role": str(placeholder.get("role", "other") or "other")[:32],
          "has_text_frame": bool(placeholder.get("has_text_frame", False)),
        }
      )

    compact_slides.append(
      {
        "slide_index": int(slide.get("slide_index", 0) or 0),
        "layout_name": str(slide.get("layout_name", "") or "")[:120],
        "slide_kind": str(slide.get("slide_kind", "content") or "content")[:32],
        "title_placeholder_count": int(slide.get("title_placeholder_count", 0) or 0),
        "body_placeholder_count": int(slide.get("body_placeholder_count", 0) or 0),
        "placeholders": placeholders_out,
      }
    )

  compact = {
    "template_filename": str(template_structure.get("template_filename", "") or "")[:160],
    "slide_count": int(template_structure.get("slide_count", 0) or 0),
    "total_placeholders": int(template_structure.get("total_placeholders", 0) or 0),
    "total_title_placeholders": int(template_structure.get("total_title_placeholders", 0) or 0),
    "total_body_placeholders": int(template_structure.get("total_body_placeholders", 0) or 0),
    "slides": compact_slides,
  }
  return compact


def build_slide_mapping_system_prompt(
  *,
  template_structure: dict,
  slide_mapping_schema: dict,
  tone: str = "executive",
) -> str:
  """Build a strict system prompt that includes template structure and output schema."""
  compact_structure = _compact_template_structure_for_prompt(template_structure)
  structure_json = json.dumps(compact_structure, ensure_ascii=True, separators=(",", ":"))
  schema_json = json.dumps(slide_mapping_schema, ensure_ascii=True, separators=(",", ":"))
  layout_strategy = _slide_mapping_layout_strategy(template_structure)
  
  # Ensure all string parts are properly decoded if they're bytes
  if isinstance(layout_strategy, bytes):
    layout_strategy = layout_strategy.decode("utf-8", errors="replace")
  if isinstance(structure_json, bytes):
    structure_json = structure_json.decode("utf-8", errors="replace")
  if isinstance(schema_json, bytes):
    schema_json = schema_json.decode("utf-8", errors="replace")

  max_structure_chars = 120_000
  if len(structure_json) > max_structure_chars:
    fallback_structure = {
      "template_filename": compact_structure.get("template_filename"),
      "slide_count": compact_structure.get("slide_count"),
      "total_placeholders": compact_structure.get("total_placeholders"),
      "total_title_placeholders": compact_structure.get("total_title_placeholders"),
      "total_body_placeholders": compact_structure.get("total_body_placeholders"),
      "slides": [
        {
          "slide_index": s.get("slide_index"),
          "slide_kind": s.get("slide_kind"),
          "title_placeholder_count": s.get("title_placeholder_count"),
          "body_placeholder_count": s.get("body_placeholder_count"),
        }
        for s in compact_structure.get("slides", [])
      ],
    }
    structure_json = json.dumps(fallback_structure, ensure_ascii=True, separators=(",", ":"))

  return (
    SLIDE_MAPPING_SYSTEM_BASE.strip()
    + "\n\n"
    + f"Target tone: {tone}.\n"
    + "Output format: JSON mapping slide index to content.\n"
    + "\n"
    + "Template-aware mapping rules:\n"
    + layout_strategy
    + "\n"
    + "Template structure (authoritative):\n"
    + structure_json
    + "\n\n"
    + "Output JSON schema (authoritative):\n"
    + schema_json
    + "\n\n"
    + "Return only JSON."
  )
