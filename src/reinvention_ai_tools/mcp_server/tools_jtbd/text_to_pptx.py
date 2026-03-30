"""Tool to create a PPTX from text and store it.

Registered manually in tool_registry.register_tools() and executable via MCP
(list_tools / call_tool with name \"text_to_pptx\").
"""

from __future__ import annotations

import io
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from pptx import Presentation
from pptx.util import Inches, Pt
import structlog

from reinvention_ai_tools.mcp_server.registry.tool import tool
from reinvention_ai_tools.storage.minio_client import upload_bytes

load_dotenv()

logger = structlog.get_logger(__name__)



def _save_to_object_store(content: bytes, filename: str) -> dict[str, Any]:
    result = upload_bytes(content, filename, prefix="pptx")
    if not result.get("stored"):
        return {"stored": False, "error": result.get("error")}
    result["provider"] = "minio"
    return result


def _save_to_filesystem(content: bytes, filename: str) -> dict[str, Any]:
    output_dir = Path(os.environ.get("PPTX_OUTPUT_DIR", "outputs"))
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / filename
    output_path.write_bytes(content)
    return {"stored": True, "path": str(output_path)}


def _load_template(template_path: Path | None = None) -> Presentation:
    """Load presentation from template if available, otherwise create new."""
    if template_path and template_path.exists():
        return Presentation(str(template_path))
    return Presentation()


def _extract_header_from_paragraph(paragraph: str, max_words: int = 10) -> str:
    """Extract a header from paragraph text (first sentence or first N words)."""
    # Remove extra whitespace
    paragraph = paragraph.strip()
    if not paragraph:
        return "Slide"
    
    # Try to get first sentence (up to first period, exclamation, or question mark)
    sentence_match = re.match(r'^([^.!?]+[.!?])', paragraph)
    if sentence_match:
        header = sentence_match.group(1).strip()
        # Limit header length
        words = header.split()
        if len(words) > max_words:
            header = ' '.join(words[:max_words]) + '...'
        return header
    
    # If no sentence ending found, use first N words
    words = paragraph.split()
    if len(words) > max_words:
        return ' '.join(words[:max_words]) + '...'
    return paragraph


def _split_paragraph_by_words(text: str, max_words: int = 75) -> list[str]:
    """Split paragraph into chunks if it exceeds max_words."""
    words = text.split()
    if len(words) <= max_words:
        return [text]
    
    chunks = []
    current_chunk = []
    current_word_count = 0
    
    for word in words:
        current_chunk.append(word)
        current_word_count += 1
        
        if current_word_count >= max_words:
            chunks.append(' '.join(current_chunk))
            current_chunk = []
            current_word_count = 0
    
    # Add remaining words
    if current_chunk:
        chunks.append(' '.join(current_chunk))
    
    return chunks


def _chunk_text_by_tokens(text: str, max_tokens: int = 4000) -> list[str]:
    """Split text into chunks of approximately max_tokens.
    
    Uses rough estimation: ~4 characters per token, so 4000 tokens ≈ 16000 characters.
    Tries to split at paragraph boundaries when possible.
    """
    # Rough estimation: 4 characters per token
    max_chars = max_tokens * 4
    
    if len(text) <= max_chars:
        return [text]
    
    chunks = []
    paragraphs = text.split('\n\n')
    current_chunk = []
    current_length = 0
    
    for para in paragraphs:
        para_length = len(para) + 2  # +2 for the \n\n separator
        
        # If adding this paragraph would exceed limit, save current chunk
        if current_length + para_length > max_chars and current_chunk:
            chunks.append('\n\n'.join(current_chunk))
            current_chunk = [para]
            current_length = para_length
        else:
            current_chunk.append(para)
            current_length += para_length
    
    # Add remaining chunk
    if current_chunk:
        chunks.append('\n\n'.join(current_chunk))
    
    return chunks


def _parse_text_to_paragraphs(text: str) -> list[str]:
    """Parse text into meaningful paragraphs."""
    # Remove page markers
    text = re.sub(r'---\s*Page\s+\d+\s*---', '', text, flags=re.IGNORECASE)
    
    paragraphs = []
    
    # Split by double newlines first
    parts = re.split(r'\n\s*\n+', text)
    
    for part in parts:
        part = part.strip()
        if not part:
            continue
        
        lines = part.split('\n')
        current_paragraph = []
        
        for line in lines:
            line = line.strip()
            if not line:
                # Empty line - end current paragraph if it exists
                if current_paragraph:
                    para_text = ' '.join(current_paragraph).strip()
                    if para_text and len(para_text.split()) >= 3:  # At least 3 words
                        paragraphs.append(para_text)
                    current_paragraph = []
                continue
            
            # Skip lines that are just numbers or very short standalone items
            if len(line.split()) <= 2 and (line.isdigit() or len(line) < 15):
                # Might be a page number or short label - skip it
                continue
            
            # Check if this line should start a new paragraph
            # (if previous line ended with sentence-ending punctuation and this starts with capital)
            if (current_paragraph and 
                current_paragraph[-1] and 
                current_paragraph[-1][-1] in '.!?' and
                line and line[0].isupper() and
                len(current_paragraph[-1].split()) > 5):  # Previous was a real sentence
                # Save current paragraph
                para_text = ' '.join(current_paragraph).strip()
                if para_text and len(para_text.split()) >= 3:
                    paragraphs.append(para_text)
                current_paragraph = [line]
            else:
                current_paragraph.append(line)
        
        # Add remaining paragraph
        if current_paragraph:
            para_text = ' '.join(current_paragraph).strip()
            if para_text and len(para_text.split()) >= 3:  # At least 3 words
                paragraphs.append(para_text)
    
    # Final filtering: remove paragraphs that are too short or just numbers
    filtered_paragraphs = []
    for para in paragraphs:
        words = para.split()
        # Skip if too short, just numbers, or looks like a header (all caps short line)
        if (len(words) < 3 or 
            para.isdigit() or 
            (len(words) < 5 and para.isupper())):
            continue
        filtered_paragraphs.append(para)
    
    return filtered_paragraphs


async def _call_llm_for_slides(text: str) -> tuple[dict[str, Any] | None, str]:
    """Call LLM API to generate slides structure from text.
    
    Processes text in chunks of ~4000 tokens to handle large documents.
    
    Returns:
        Tuple of (result_dict or None, reason_string)
        Result dict has format: {"title_slide": {...}, "slides": [...]}
    """
    # Check for API keys in order: Groq, OpenAI, Anthropic
    groq_api_key = os.getenv("GROQ_API_KEY")
    openai_api_key = os.getenv("OPENAI_API_KEY")
    anthropic_api_key = os.getenv("ANTHROPIC_API_KEY")
    
    # Track why LLM might fail
    reason = ""
    
    # Check if any API keys are available
    if not groq_api_key and not openai_api_key and not anthropic_api_key:
        return None, "No LLM API keys found. Please set GROQ_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY environment variable."
    
    # Chunk the text into ~4000 token chunks
    text_chunks = _chunk_text_by_tokens(text, max_tokens=4000)
    
    # Process each chunk
    all_slides = []
    
    async def _process_chunk_with_llm(chunk_text: str, chunk_num: int, total_chunks: int) -> list[dict] | None:
        """Process a single chunk with LLM."""
        chunk_prompt = f"""Role: Professional Presentation Architect & Visual Editor.

Task: Convert the provided "Raw Text" into a structured JSON array for PowerPoint.

CRITICAL INSTRUCTIONS:

1. Template Usage: The first slide MUST match the template's title slide structure. Use the title and subtitle from the raw text appropriately.

2. Slide Content Quality:
   - NEVER create slides with only a single line or single bullet point
   - Each slide must have substantial content (minimum 3-4 bullet points or 2-3 sentences)
   - If content is too short, merge with related content instead of creating a thin slide
   - Ensure every slide is visually meaningful and informative

3. Semantic Splitting: Split slides based on visual readability. If a slide feels "heavy" or contains more than one major concept, break it into a new slide. But ensure each resulting slide has sufficient content.

4. Header Creation: Generate a unique, context-aware header for every slide (max 10 words).

5. Continuation: If a single narrative spans two slides, use the format "[Header] (I)" and "[Header] (II)".

6. Chart Intelligence (CRITICAL):
   - Identify any statistical data, trends, or comparisons
   - When charts are mentioned in text (words like "chart", "graph", "visualization", "plot", "diagram"), you MUST create a chart object
   - NEVER mention a chart in content without creating an actual chart object
   - ALWAYS include axis labels and units in chart data
   - Charts must have: x_axis_label, y_axis_label, x_axis_unit (if applicable), y_axis_unit (if applicable)
   - Only use "bar" or "pie" chart_type (no line charts)
   - For chart slides, include a brief insight caption in "content" (2-3 bullets or 2 sentences) explaining the chart
   - Example: If text says "Revenue increased from $100M to $150M", create a chart with:
     * x_axis_label: "Time Period" or "Year"
     * y_axis_label: "Revenue"
     * y_axis_unit: "$" or "Million USD"
     * labels: ["Year 1", "Year 2"]
     * values: [100, 150]
   - If you mention "see chart below" or similar, you MUST include the chart object in the same slide

7. Content Formatting: Format content as a clean string (use \\n for bullet points if necessary).

Output Format (Strict JSON):

[
  {{
    "type": "text",
    "header": "Strategic Overview",
    "content": "• Point one\\n• Point two\\n• Point three\\n• Point four"
  }},
  {{
    "type": "chart",
    "header": "Market Share Distribution",
    "content": "• Key comparison across segments\\n• Highlights dominant category\\n• Supports prioritization decisions",
    "data": {{
      "labels": ["Product A", "Product B"],
      "values": [45, 55],
      "x_axis_label": "Product Category",
      "y_axis_label": "Market Share",
      "y_axis_unit": "%",
      "chart_type": "bar"
    }}
  }}
]

IMPORTANT:
- If text mentions a chart but you don't create one, the presentation will be incomplete
- Always include axis labels and units for charts
- Never create slides with less than 3-4 bullet points or 2-3 substantial sentences
- Ensure all slides have meaningful, substantial content

Raw Text to Process:
{chunk_text}

Return ONLY valid JSON array, no markdown code blocks or extra text."""
        
        async with httpx.AsyncClient(timeout=120.0) as client:
            # Try Groq first
            if groq_api_key:
                try:
                    headers = {
                        "Authorization": f"Bearer {groq_api_key}",
                        "Content-Type": "application/json"
                    }
                    payload = {
                        "model": "llama-3.3-70b-versatile",
                        "messages": [
                            {"role": "system", "content": "You are a Professional Presentation Architect. Always return valid JSON arrays with slide objects."},
                            {"role": "user", "content": chunk_prompt}
                        ],
                        "temperature": 0.7
                    }
                    response = await client.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload)
                    if response.status_code == 200:
                        result = response.json()
                        content = result.get("choices", [{}])[0].get("message", {}).get("content", "")
                        # Try to parse JSON array
                        content = content.strip()
                        if content.startswith("["):
                            return json.loads(content)
                        elif content.startswith("{"):
                            # Try to extract array from object
                            data = json.loads(content)
                            if "slides" in data:
                                return data["slides"]
                            elif isinstance(data, list):
                                return data
                    return None
                except Exception as e:
                    logger.debug("llm_chunk_failed", provider="groq", error=str(e))

            # Try OpenAI
            if openai_api_key:
                try:
                    headers = {
                        "Authorization": f"Bearer {openai_api_key}",
                        "Content-Type": "application/json"
                    }
                    payload = {
                        "model": "gpt-4o-mini",
                        "messages": [
                            {"role": "system", "content": "You are a Professional Presentation Architect. Always return valid JSON arrays with slide objects."},
                            {"role": "user", "content": chunk_prompt}
                        ],
                        "temperature": 0.7
                    }
                    response = await client.post("https://api.openai.com/v1/chat/completions", headers=headers, json=payload)
                    if response.status_code == 200:
                        result = response.json()
                        content = result.get("choices", [{}])[0].get("message", {}).get("content", "")
                        content = content.strip()
                        if content.startswith("["):
                            return json.loads(content)
                        elif content.startswith("{"):
                            data = json.loads(content)
                            if "slides" in data:
                                return data["slides"]
                            elif isinstance(data, list):
                                return data
                    return None
                except Exception as e:
                    logger.debug("llm_chunk_failed", provider="openai", error=str(e))

            # Try Anthropic
            if anthropic_api_key:
                try:
                    headers = {
                        "x-api-key": anthropic_api_key,
                        "anthropic-version": "2023-06-01",
                        "Content-Type": "application/json"
                    }
                    payload = {
                        "model": "claude-3-5-sonnet-20241022",
                        "max_tokens": 4096,
                        "messages": [
                            {"role": "user", "content": chunk_prompt}
                        ]
                    }
                    response = await client.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload)
                    if response.status_code == 200:
                        result = response.json()
                        content = result.get("content", [{}])[0].get("text", "")
                        # Try to extract JSON array
                        json_match = re.search(r'\[.*\]', content, re.DOTALL)
                        if json_match:
                            return json.loads(json_match.group(0))
                    return None
                except Exception as e:
                    logger.debug("llm_chunk_failed", provider="anthropic", error=str(e))

        return None
    
    # Process all chunks sequentially
    for chunk_idx, chunk_text in enumerate(text_chunks):
        chunk_slides = await _process_chunk_with_llm(chunk_text, chunk_idx, len(text_chunks))
        if chunk_slides:
            all_slides.extend(chunk_slides)
        else:
            # If any chunk fails, set error reason
            if not reason:
                reason = f"Failed to process chunk {chunk_idx + 1} of {len(text_chunks)}"
            # Continue processing other chunks even if one fails
    
    # If we got slides, format the result
    if all_slides:
        # Extract title from first slide or text
        title = "Presentation"
        subtitle = ""
        if all_slides and len(all_slides) > 0:
            first_slide = all_slides[0]
            if isinstance(first_slide, dict):
                # Try to extract title from first slide header
                header = first_slide.get("header", "")
                if header:
                    # Use first few words as title
                    words = header.split()[:10]
                    title = " ".join(words)
        
        # Convert new format to old format for compatibility
        converted_slides = []
        for slide in all_slides:
            if isinstance(slide, dict):
                slide_type = slide.get("type", "text")
                header = slide.get("header", "Slide")
                
                if slide_type == "chart":
                    # Convert chart format with axis labels and units
                    chart_data = slide.get("data", {})
                    
                    # Handle both old format (dict with keys as labels) and new format (with labels/values arrays)
                    if "labels" in chart_data and "values" in chart_data:
                        labels = chart_data.get("labels", [])
                        values = chart_data.get("values", [])
                    else:
                        # Old format: dict keys are labels, values are values
                        labels = list(chart_data.keys())
                        values = list(chart_data.values())
                    
                    chart_type = chart_data.get("chart_type", "bar")
                    if chart_type not in {"bar", "pie"}:
                        chart_type = "bar"
                    
                    chart_content = slide.get("content", "") if isinstance(slide.get("content", ""), str) else ""
                    if not chart_content.strip():
                        chart_content = "• Key trend or comparison\n• Notable change or outlier\n• Implication for the audience"
                    converted_slides.append({
                        "title": header,
                        "content": chart_content,
                        "chart_type": chart_type,
                        "chart_data": {
                            "labels": labels,
                            "values": values,
                            "title": header,
                            "x_axis_label": chart_data.get("x_axis_label", ""),
                            "y_axis_label": chart_data.get("y_axis_label", ""),
                            "x_axis_unit": chart_data.get("x_axis_unit", ""),
                            "y_axis_unit": chart_data.get("y_axis_unit", "")
                        }
                    })
                else:
                    # Text slide - filter out single-line or insufficient content
                    content = slide.get("content", "")
                    
                    # Check if content is too short (single line or single bullet)
                    content_lines = [line.strip() for line in content.split('\n') if line.strip()]
                    bullet_points = [line for line in content_lines if line.startswith('•') or line.startswith('-')]
                    
                    # Skip slides with only 1-2 lines or 1 bullet point
                    if len(content_lines) <= 2 or (len(bullet_points) == 1 and len(content_lines) <= 2):
                        # Try to merge with previous slide or skip
                        if converted_slides and converted_slides[-1].get("chart_type") is None:
                            # Append to previous slide
                            prev_content = converted_slides[-1].get("content", "")
                            converted_slides[-1]["content"] = f"{prev_content}\n\n{content}"
                        else:
                            # If can't merge, still add it but mark as needing expansion
                            converted_slides.append({
                                "title": header,
                                "content": content,
                                "chart_type": None,
                                "chart_data": None
                            })
                    else:
                        converted_slides.append({
                            "title": header,
                            "content": content,
                            "chart_type": None,
                            "chart_data": None
                        })
        
        return {
            "title_slide": {"title": title, "subtitle": subtitle},
            "slides": converted_slides
        }, f"Successfully processed {len(text_chunks)} chunk(s) with LLM"
    
    # If we get here, all LLM attempts failed
    if not reason:
        reason = "All LLM API calls failed. Check API keys and network connectivity."
    
    return None, reason


def _populate_title_slide(slide, presentation: Presentation, title: str, subtitle: str):
    """Populate an existing title slide with title/subtitle, preserving styling."""
    # Add title - use template placeholder if available
    try:
        title_shape = slide.shapes.title
        title_shape.text = title
        # Preserve template font size if set, otherwise use default
        if title_shape.text_frame.paragraphs[0].font.size is None:
            title_shape.text_frame.paragraphs[0].font.size = Pt(54)
        if title_shape.text_frame.paragraphs[0].font.bold is None:
            title_shape.text_frame.paragraphs[0].font.bold = True
    except (AttributeError, KeyError):
        # If no title placeholder, create textbox
        title_box = slide.shapes.add_textbox(
            Inches(0.5), Inches(2), 
            presentation.slide_width - Inches(1), 
            Inches(1.5)
        )
        title_frame = title_box.text_frame
        title_frame.text = title
        title_frame.paragraphs[0].font.size = Pt(54)
        title_frame.paragraphs[0].font.bold = True
    
    # Add subtitle - use template placeholder if available
    if subtitle:
        try:
            # Try subtitle placeholder (usually index 1 in title slide layout)
            if len(slide.placeholders) > 1:
                subtitle_shape = slide.placeholders[1]
                subtitle_shape.text = subtitle
                if subtitle_shape.text_frame.paragraphs[0].font.size is None:
                    subtitle_shape.text_frame.paragraphs[0].font.size = Pt(32)
            else:
                raise AttributeError("No subtitle placeholder")
        except (AttributeError, IndexError, KeyError):
            # Create subtitle textbox if placeholder not available
            subtitle_box = slide.shapes.add_textbox(
                Inches(0.5), Inches(3.8), 
                presentation.slide_width - Inches(1), 
                Inches(1)
            )
            subtitle_frame = subtitle_box.text_frame
            subtitle_frame.text = subtitle
            subtitle_frame.paragraphs[0].font.size = Pt(32)


def _add_title_slide(presentation: Presentation, title: str, subtitle: str, use_template: bool = True):
    """Add title slide using template's title slide layout if available."""
    # Use title slide layout (layout 0) if available, preserving template styling
    try:
        if use_template and len(presentation.slide_layouts) > 0:
            # Try to use the template's title slide layout (usually index 0)
            title_layout = presentation.slide_layouts[0]  # Title slide layout
        else:
            # Fallback to blank layout if no template layouts available
            if len(presentation.slide_layouts) > 6:
                title_layout = presentation.slide_layouts[6]  # Blank layout
            else:
                title_layout = presentation.slide_layouts[0] if len(presentation.slide_layouts) > 0 else None
    except Exception:
        title_layout = presentation.slide_layouts[6] if len(presentation.slide_layouts) > 6 else presentation.slide_layouts[0]
    
    if title_layout is None:
        # Create blank slide if no layouts available
        title_layout = presentation.slide_layouts[6] if len(presentation.slide_layouts) > 6 else presentation.slide_layouts[0]
    
    slide = presentation.slides.add_slide(title_layout)
    _populate_title_slide(slide, presentation, title, subtitle)


def _add_chart_to_slide(slide, presentation: Presentation, chart_type: str, chart_data: dict):
    """Add a chart to a slide based on chart type and data with proper axis labels and units."""
    try:
        from pptx.chart.data import CategoryChartData
        from pptx.enum.chart import XL_CHART_TYPE
        
        chart_data_obj = CategoryChartData()
        chart_data_obj.categories = chart_data.get("labels", [])
        series_name = chart_data.get("title", "Data")
        chart_data_obj.add_series(series_name, chart_data.get("values", []))
        
        # Determine chart type
        if chart_type == "bar" or chart_type is None:
            chart_type_enum = XL_CHART_TYPE.COLUMN_CLUSTERED
        elif chart_type == "pie":
            chart_type_enum = XL_CHART_TYPE.PIE
        else:
            chart_type_enum = XL_CHART_TYPE.COLUMN_CLUSTERED  # Default to bar
        
        # Add chart to slide (fit within slide bounds with margins)
        left_margin = Inches(0.5)
        right_margin = Inches(0.5)
        bottom_margin = Inches(0.5)
        top = Inches(3.2)
        width = presentation.slide_width - left_margin - right_margin
        height = presentation.slide_height - top - bottom_margin
        if height < Inches(2.5):
            top = Inches(2.7)
            height = presentation.slide_height - top - bottom_margin
        chart_shape = slide.shapes.add_chart(
            chart_type_enum,
            left_margin,
            top,
            width,
            height,
            chart_data_obj
        )
        
        # Set axis labels and units (only for non-pie charts)
        if chart_type != "pie":
            try:
                chart = chart_shape.chart
                
                # Set category axis (X-axis) label
                if chart.has_category_axis:
                    category_axis = chart.category_axis
                    x_axis_label = chart_data.get("x_axis_label", "").strip()
                    x_axis_unit = chart_data.get("x_axis_unit", "").strip()
                    if not x_axis_label:
                        x_axis_label = "Category"
                    if x_axis_unit:
                        category_axis.axis_title.text_frame.text = f"{x_axis_label} ({x_axis_unit})"
                    else:
                        category_axis.axis_title.text_frame.text = x_axis_label
                
                # Set value axis (Y-axis) label and format
                if chart.has_value_axis:
                    value_axis = chart.value_axis
                    y_axis_label = chart_data.get("y_axis_label", "").strip()
                    y_axis_unit = chart_data.get("y_axis_unit", "").strip()
                    if not y_axis_label:
                        y_axis_label = "Value"
                    
                    # Add unit to axis title if provided
                    if y_axis_unit:
                        value_axis.axis_title.text_frame.text = f"{y_axis_label} ({y_axis_unit})"
                    else:
                        value_axis.axis_title.text_frame.text = y_axis_label
            except Exception as axis_error:
                # If axis labeling fails, continue without it (chart still created)
                pass
    except Exception as e:
        # If chart creation fails, add a text note about the chart
        chart_note = slide.shapes.add_textbox(
            Inches(0.5), Inches(3.5),
            presentation.slide_width - Inches(1),
            Inches(1)
        )
        chart_note.text_frame.text = f"[Chart: {chart_type} - {chart_data.get('title', 'Data visualization')}]"


def _truncate_content_for_slide(content: str, max_words: int = 150) -> tuple[str, str | None]:
    """Truncate content if too long, return (content, remaining_content)."""
    words = content.split()
    if len(words) <= max_words:
        return content, None
    
    # Split at sentence boundary if possible
    truncated = ' '.join(words[:max_words])
    remaining = ' '.join(words[max_words:])
    
    # Try to end at a sentence boundary
    last_period = truncated.rfind('.')
    last_exclamation = truncated.rfind('!')
    last_question = truncated.rfind('?')
    last_sentence_end = max(last_period, last_exclamation, last_question)
    
    if last_sentence_end > max_words * 0.7:  # If we can find a sentence end in the last 30%
        truncated = truncated[:last_sentence_end + 1]
        remaining = truncated[last_sentence_end + 1:].strip() + ' ' + remaining
    else:
        truncated = truncated.rstrip() + '...'
    
    return truncated, remaining


def _infer_unit_from_text(text: str) -> str:
    lower = text.lower()
    if "%" in text or "percent" in lower or "percentage" in lower:
        return "%"
    if "$" in text or "usd" in lower or "dollar" in lower:
        return "USD"
    if "eur" in lower or "euro" in lower:
        return "EUR"
    if "gbp" in lower or "pound" in lower:
        return "GBP"
    return ""


def _infer_x_axis_label(text: str) -> str:
    lower = text.lower()
    if any(word in lower for word in ["year", "quarter", "month", "week", "day", "timeline", "period"]):
        return "Time Period"
    return "Category"


def _infer_y_axis_label(text: str) -> str:
    lower = text.lower()
    if "revenue" in lower:
        return "Revenue"
    if "profit" in lower:
        return "Profit"
    if "cost" in lower or "expense" in lower:
        return "Cost"
    if "users" in lower or "customers" in lower:
        return "Users"
    if "growth" in lower:
        return "Growth"
    return "Value"


def _extract_chart_from_text(content: str) -> tuple[str, dict[str, Any]] | None:
    """Try to build a simple chart from numeric values in content."""
    numbers = re.findall(r'(?<!\w)-?\d+(?:,\d{3})*(?:\.\d+)?', content)
    if len(numbers) < 2:
        return None
    values = []
    for raw in numbers[:6]:
        cleaned = raw.replace(",", "")
        values.append(float(cleaned) if "." in cleaned else int(cleaned))
    years = re.findall(r'(?:19|20)\d{2}', content)
    if len(years) >= len(values):
        labels = years[:len(values)]
        chart_type = "bar"
        x_axis_label = "Year"
    else:
        labels = [f"Item {idx + 1}" for idx in range(len(values))]
        chart_type = "bar"
        x_axis_label = _infer_x_axis_label(content)
    y_axis_label = _infer_y_axis_label(content)
    y_axis_unit = _infer_unit_from_text(content)
    chart_data = {
        "labels": labels,
        "values": values,
        "x_axis_label": x_axis_label,
        "y_axis_label": y_axis_label,
        "x_axis_unit": "",
        "y_axis_unit": y_axis_unit
    }
    return chart_type, chart_data


def _ensure_chart_axes(chart_data: dict[str, Any], content: str) -> dict[str, Any]:
    """Fill missing axis labels/units for charts."""
    if not chart_data.get("x_axis_label"):
        chart_data["x_axis_label"] = _infer_x_axis_label(content)
    if not chart_data.get("y_axis_label"):
        chart_data["y_axis_label"] = _infer_y_axis_label(content)
    if not chart_data.get("y_axis_unit"):
        chart_data["y_axis_unit"] = _infer_unit_from_text(content)
    if "x_axis_unit" not in chart_data:
        chart_data["x_axis_unit"] = ""
    return chart_data


def _normalize_slides(slides: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge thin slides into previous content and return cleaned list."""
    merged: list[dict[str, Any]] = []
    for slide in slides:
        if not isinstance(slide, dict):
            continue
        content = slide.get("content", "") or ""
        content_lines = [line.strip() for line in content.split("\n") if line.strip()]
        bullet_points = [line for line in content_lines if line.startswith("•") or line.startswith("-")]
        is_short = len(content_lines) <= 1 or (len(bullet_points) <= 1 and len(content_lines) <= 2)
        if is_short and not slide.get("chart_type") and merged:
            prev_content = merged[-1].get("content", "") or ""
            merged[-1]["content"] = f"{prev_content}\n\n{content}".strip()
            continue
        merged.append(slide)
    return merged


def _add_slide_with_content(presentation: Presentation, header: str, content: str, chart_type: str | None = None, chart_data: dict | None = None, use_template: bool = True):
    """Add a slide with header and content."""
    # Try to use title and content layout (layout 1) if template has it, otherwise blank
    try:
        if use_template and len(presentation.slide_layouts) > 1:
            slide_layout = presentation.slide_layouts[1]  # Title and Content layout
        else:
            slide_layout = presentation.slide_layouts[6]  # Blank layout
    except Exception:
        slide_layout = presentation.slide_layouts[6]  # Blank layout

    slide = presentation.slides.add_slide(slide_layout)
    
    # Add header/title - use template placeholder if available
    try:
        # Try to use title placeholder (usually available in template layouts)
        title_shape = slide.shapes.title
        title_shape.text = header
        # Don't override font size if template already has it set
        if title_shape.text_frame.paragraphs[0].font.size is None:
            title_shape.text_frame.paragraphs[0].font.size = Pt(44)
    except (AttributeError, KeyError):
        # If no title placeholder, create textbox for header
        title_box = slide.shapes.add_textbox(
            Inches(0.5), Inches(0.5), 
            presentation.slide_width - Inches(1), 
            Inches(1)
        )
        title_frame = title_box.text_frame
        title_frame.text = header
        title_frame.paragraphs[0].font.size = Pt(44)
        title_frame.paragraphs[0].font.bold = True
    
    # Truncate content if too long (max 150 words per slide)
    truncated_content, remaining_content = _truncate_content_for_slide(content, max_words=150)
    
    # Ensure content is not too short (minimum 2 lines or 3 bullet points)
    # Note: The LLM prompt should handle this, but we check here as a safeguard
    content_lines = [line.strip() for line in truncated_content.split('\n') if line.strip()]
    if len(content_lines) <= 1 and not chart_type:
        # If content is too short and no chart, the LLM should have handled this
        # We'll proceed but this indicates the prompt needs improvement
        pass
    
    # Add content
    # If there's a chart, use less space for text
    if chart_type and chart_data:
        content_height = Inches(2.5)
    else:
        content_height = presentation.slide_height - Inches(2.3)
    
    # Try to use template placeholders first to preserve template styling
    try:
        # Try to use content placeholder if available (usually placeholder index 1)
        # Check if slide has placeholders
        if len(slide.placeholders) > 1:
            content_shape = slide.placeholders[1]
            content_frame = content_shape.text_frame
            # Clear existing content but preserve formatting
            content_frame.clear()
            p = content_frame.paragraphs[0]
            p.text = truncated_content
            # Only set font size if template didn't already set it
            if p.font.size is None:
                p.font.size = Pt(18)
        elif len(slide.placeholders) == 1:
            # Only title placeholder, need to add content textbox
            raise AttributeError("No content placeholder")
        else:
            raise AttributeError("No placeholders")
    except (AttributeError, IndexError, KeyError):
        # Create content textbox if template placeholder not available
        content_box = slide.shapes.add_textbox(
            Inches(0.5), Inches(1.8), 
            presentation.slide_width - Inches(1), 
            content_height
        )
        content_frame = content_box.text_frame
        content_frame.text = truncated_content
        content_frame.word_wrap = True
        content_frame.paragraphs[0].font.size = Pt(18)
    
    # Add chart if specified
    if chart_type and chart_data:
        _add_chart_to_slide(slide, presentation, chart_type, chart_data)
    
    return remaining_content  # Return remaining content if any


@tool(
    name="tools.rfp.proposalPpt",
    description="Format a text string into a multi-slide PPTX with headers and store it",
    version="1.0.0",
)
async def text_to_pptx(
    text: str | None = None, 
    text_file: str | None = None,
    filename: str = "output.pptx",
    template_path: str | None = None,
    max_words_per_slide: int = 75
) -> dict[str, Any]:
    """
    Create a PPTX from text input with multiple slides.
    
    Uses LLM (Groq/OpenAI/Anthropic) to intelligently structure the presentation:
    - Creates a title slide based on content
    - Combines related paragraphs on the same topic
    - Generates concise slide titles (max 10 words)
    - Decides optimal content length per slide
    - Suggests charts (bar/pie/line) where appropriate
    - Uses template layouts but creates fresh slides
    
    Args:
        text: Text content as string (optional if text_file is provided)
        text_file: Path to text file (optional if text is provided)
        filename: Output filename
        template_path: Path to template file (.potx or .pptx)
        max_words_per_slide: Deprecated - LLM decides optimal content length
    
    Returns:
        Dictionary with storage location and details
    """
    # Load text content
    if text_file:
        text_path = Path(text_file)
        if not text_path.exists():
            return {"error": f"Text file not found: {text_file}"}
        text_content = text_path.read_text(encoding="utf-8")
        source = "text_file"
    elif text:
        text_content = text
        source = "text"
    else:
        return {"error": "Either 'text' or 'text_file' must be provided"}

    logger.info(
        "text_to_pptx_start",
        filename=filename,
        text_len=len(text_content),
        source=source,
    )

    # Load template if specified, otherwise check for default template
    if template_path:
        template_file = Path(template_path)
    else:
        # Check for default template in template directory
        script_dir = Path(__file__).parent
        template_dir = script_dir / "template"
        template_files = list(template_dir.glob("*.potx")) + list(template_dir.glob("*.pptx"))
        if template_files:
            template_file = template_files[0]
        else:
            template_file = None
    
    # Load presentation from template or create new
    presentation = _load_template(template_file)
    
    # Preserve first slide from template if it exists (title slide)
    template_has_first_slide = len(presentation.slides) > 0
    
    # Remove all slides after the first one to preserve the template title slide
    if template_has_first_slide:
        while len(presentation.slides) > 1:
            xml_slides = presentation.slides._sldIdLst
            if len(xml_slides) > 0:
                rId = xml_slides[-1].rId
                presentation.part.drop_rel(rId)
                xml_slides.remove(xml_slides[-1])
    else:
        # Clear all existing slides (if any)
        while len(presentation.slides) > 0:
            xml_slides = presentation.slides._sldIdLst
            if len(xml_slides) > 0:
                rId = xml_slides[-1].rId
                presentation.part.drop_rel(rId)
                xml_slides.remove(xml_slides[-1])
    
    # Try LLM first, fallback to heuristics
    llm_result, llm_reason = await _call_llm_for_slides(text_content)
    method = "LLM" if llm_result else "NOLLM"
    
    # Extract a better title from text if LLM doesn't provide one
    def _extract_title_from_text(text: str) -> str:
        """Extract a meaningful title from text."""
        # Get first meaningful sentence or first 10 words
        lines = text.split('\n')
        for line in lines:
            line = line.strip()
            if len(line) > 20 and not line.startswith('---'):
                words = line.split()
                if len(words) > 5:
                    # Take first 10 words or first sentence
                    sentence_match = re.match(r'^([^.!?]+[.!?])', line)
                    if sentence_match:
                        title = sentence_match.group(1).strip()
                        words = title.split()
                        if len(words) > 10:
                            return ' '.join(words[:10])
                        return title
                    return ' '.join(words[:10])
        return "Presentation"
    
    total_slides = 0
    
    if llm_result:
        # Use LLM-generated structure
        # Add title slide
        title_slide_data = llm_result.get("title_slide", {})
        title = title_slide_data.get("title", "").strip()
        subtitle = title_slide_data.get("subtitle", "").strip()
        
        # If title is empty or just "Presentation", extract from text
        if not title or title.lower() == "presentation":
            title = _extract_title_from_text(text_content)
        
        if template_has_first_slide:
            _populate_title_slide(presentation.slides[0], presentation, title, subtitle)
            total_slides += 1
        else:
            _add_title_slide(presentation, title, subtitle, use_template=(template_file is not None))
            total_slides += 1
        
        # Add content slides
        slides = llm_result.get("slides", [])
        slides = _normalize_slides(slides)
        for slide_data in slides:
            if isinstance(slide_data, dict) and "title" in slide_data and "content" in slide_data:
                slide_title = slide_data["title"]
                slide_content = slide_data["content"]
                chart_type = slide_data.get("chart_type")
                chart_data = slide_data.get("chart_data")
                
                # Check if content mentions chart but no chart object exists
                content_lower = slide_content.lower()
                chart_mentioned = any(keyword in content_lower for keyword in ["chart", "graph", "visualization", "plot", "diagram"])
                
                # If chart is mentioned but not created, try to extract data and create one
                if chart_mentioned and not chart_type and not chart_data:
                    extracted = _extract_chart_from_text(slide_content)
                    if extracted:
                        chart_type, chart_data = extracted
                    else:
                        chart_type = "bar"
                        chart_data = {
                            "labels": ["Point 1", "Point 2", "Point 3"],
                            "values": [1, 2, 3],
                            "x_axis_label": "Category",
                            "y_axis_label": "Value",
                            "x_axis_unit": "",
                            "y_axis_unit": ""
                        }
                
                if chart_type and chart_data:
                    chart_data = _ensure_chart_axes(chart_data, slide_content)
                
                # Skip slides with insufficient content (single line/bullet) unless chart slide
                content_lines = [line.strip() for line in slide_content.split('\n') if line.strip()]
                if len(content_lines) <= 1 and not chart_type:
                    continue
                if chart_type and len(content_lines) <= 1:
                    slide_content = "• Key trend or comparison\n• Notable change or outlier\n• Implication for the audience"
                
                # Add slide(s) - handle content that might be too long
                remaining = slide_content
                slide_num = 0
                while remaining:
                    current_title = slide_title if slide_num == 0 else f"{slide_title} (continued)"
                    remaining = _add_slide_with_content(
                        presentation, 
                        current_title, 
                        remaining,
                        chart_type=chart_type if slide_num == 0 else None,  # Only add chart to first slide
                        chart_data=chart_data if slide_num == 0 else None,
                        use_template=(template_file is not None)
                    )
                    total_slides += 1
                    slide_num += 1
                    if not remaining:
                        break
    else:
        # Fallback to heuristic method
        # Create a title slide with extracted title
        title = _extract_title_from_text(text_content)
        if template_has_first_slide:
            _populate_title_slide(presentation.slides[0], presentation, title, "")
            total_slides += 1
        else:
            _add_title_slide(presentation, title, "")
            total_slides += 1
        
        paragraphs = _parse_text_to_paragraphs(text_content)
        for para in paragraphs:
            header = _extract_header_from_paragraph(para, max_words=10)
            # Handle content that might be too long
            remaining = para
            slide_num = 0
            while remaining:
                current_header = header if slide_num == 0 else f"{header} (continued)"
                remaining = _add_slide_with_content(
                    presentation, 
                    current_header, 
                    remaining, 
                    use_template=(template_file is not None)
                )
                total_slides += 1
                slide_num += 1
                if not remaining:
                    break
    
    # Add timestamp and method suffix to filename to avoid overwriting
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename_path = Path(filename)
    stem = filename_path.stem
    suffix = filename_path.suffix
    filename_with_method = f"{stem}_{timestamp}_{method}{suffix}"
    
    # Save presentation
    buffer = io.BytesIO()
    presentation.save(buffer)
    content = buffer.getvalue()
    
    storage_result = _save_to_object_store(content, filename_with_method)
    if storage_result.get("stored"):
        result = {"location": "minio", "slides_created": total_slides, "method": method, "filename": filename_with_method, **storage_result}
        if method == "NOLLM":
            result["llm_reason"] = llm_reason
        logger.info("text_to_pptx_done", location="minio", slides_created=total_slides, filename=filename_with_method)
        return result

    fs_result = _save_to_filesystem(content, filename_with_method)
    result = {"location": "filesystem", "slides_created": total_slides, "method": method, "filename": filename_with_method, **fs_result}
    if method == "NOLLM":
        result["llm_reason"] = llm_reason
    logger.info("text_to_pptx_done", location="filesystem", slides_created=total_slides, filename=filename_with_method)
    return result

