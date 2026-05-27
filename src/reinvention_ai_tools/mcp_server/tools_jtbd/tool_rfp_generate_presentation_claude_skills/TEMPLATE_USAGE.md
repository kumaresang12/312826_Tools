# Template-Based PPT Generation Guide

## Overview
The Claude Skills presentation tool now supports template-driven PowerPoint generation. This allows you to generate presentations that maintain consistent branding, layouts, and visual styles from your organization's templates.

## Key Features Added

### 1. **Automatic Template Discovery**
The system automatically discovers and uses templates from the local `template/` folder:
- Looks for `.pptx` or `.potx` files in the `template/` directory
- Uses the first template found (alphabetically sorted)
- Falls back to default layout if no template is provided

### 2. **Template Filename Normalization**
PowerPoint templates are automatically normalized for compatibility:
- `.potx` files are converted to `.pptx` filenames for Claude Skills
- Ensures templates work correctly with the native PowerPoint skill

### 3. **Enhanced System Prompt**
The `PPT_SKILLS_SYSTEM` prompt now includes:
- **TEMPLATE RULES**: Instructions to use template as primary structure
- **CHART RULES**: Guidelines for reusing template chart styles
- **Explicit instructions** to skip template cover pages and maintain branding

### 4. **Template-Aware Generation Instructions**
When a template is detected, the system includes:
- "Use template-driven structure and flow (including agenda/sectioning)"
- "Apply template branding and styling consistently"
- "Reuse template chart placeholders and update data"
- "Use the attached PPTX template as the authoritative guide"

## How to Use Templates

### Option 1: Auto-Discovery (Recommended)
**Best for:** Default templates you want to use consistently

1. Place your template in the `template/` folder:
   ```
   tool_rfp_generate_presentation_claude_skills/
   └── template/
       └── YourTemplate.pptx
   ```

2. Call the tool without specifying a template:
   ```json
   {
     "chat_history": [...],
     "skills": "pptx"
   }
   ```

3. The tool automatically discovers and uses the template

### Option 2: Direct Path
**Best for:** Using templates from external locations

```json
{
  "chat_history": [...],
  "template_path": "/home/adityapranav/ppt_gen/templates/AccenturePPT.pptx",
  "skills": "pptx"
}
```

### Option 3: URL or MinIO Path
**Best for:** Templates stored in cloud or MinIO buckets

```json
{
  "chat_history": [...],
  "template_url": "s3://bucket/templates/corporate_template.pptx",
  "skills": "pptx"
}
```

### Option 4: Base64 Upload
**Best for:** Programmatic template injection

```json
{
  "chat_history": [...],
  "template_upload": {
    "filename": "custom_template.pptx",
    "content_base64": "UEsDBBQACAAI...",
    "content_type": "application/vnd.openxmlformats-officedocument.presentationml.presentation"
  },
  "skills": "pptx"
}
```

## Available Templates

Templates in the workspace:
- `AccenturePPT.pptx` - Accenture corporate template
- `EA_reinvention_template.pptx` - Enterprise Architecture template
- `EA_reinvention_template_withgraphs.pptx` - EA template with pre-built charts
- `Sales_reinvention_template.pptx` - Sales-focused template

Location: `/home/adityapranav/ppt_gen/templates/`

## Technical Details

### Helper Functions Added

#### `_normalize_template_filename(filename: str, is_docx: bool) -> str`
Normalizes template filenames for Claude Skills compatibility. Converts `.potx` to `.pptx` for PowerPoint templates.

**Example:**
```python
_normalize_template_filename("template.potx", is_docx=False)  # Returns "template.pptx"
_normalize_template_filename("doc.docx", is_docx=True)       # Returns "doc.docx"
```

#### `_discover_default_template(is_docx: bool = False) -> Path | None`
Discovers the first template matching the output format in the `template/` folder.

**Returns:**
- `Path` object if template found
- `None` if no template exists

**Patterns searched:**
- **PPTX**: `*.pptx` and `*.potx` files
- **DOCX**: `*.docx` files

### Template Processing Flow

1. **Template Input** (Stage 2)
   - Check for explicit template: `template_upload`, `template_path`, or `template_url`
   - If none provided, auto-discover from `template/` folder
   - Normalize filename for compatibility

2. **Template Upload** (Stage 2)
   - Upload normalized template to Foundry
   - Record upload ID for Claude Skills

3. **Generation Prompt** (Stage 4)
   - If template found: Add "Use the attached PPTX template as the authoritative guide"
   - Include system prompt with TEMPLATE RULES
   - Pass briefing to Claude Skills with template context

4. **Output** (Stage 5)
   - Generated presentation uses template styling and layout
   - Output maintains template branding and visual consistency

## Example: Using EA Template with Graphs

```json
{
  "chat_history": [
    {
      "role": "user",
      "content": "Create a presentation about enterprise architecture modernization with ROI analysis"
    }
  ],
  "template_path": "/home/adityapranav/ppt_gen/templates/EA_reinvention_template_withgraphs.pptx",
  "skills": "pptx",
  "filename": "enterprise_architecture_proposal.pptx",
  "temperature": 0.4,
  "max_tokens": 16384
}
```

**Result:**
- Presentation generated with EA template structure
- Pre-built charts from template used for data visualization
- Accenture branding and styling applied
- ROI analysis presented in template's standard format

## System Prompt Enhancements

### PPT_SKILLS_SYSTEM Updates

**New TEMPLATE RULES section:**
```
TEMPLATE RULES:
- Use the provided template as the primary structure. Skip the first page (scrubbed template cover).
- Reuse template layouts, branding (logos, colors, typography), and styling throughout.
- Reference the Chart References section (last 4 slides) for visual styles and chart types.
- Apply template master slides and theme consistently across all content slides.
```

**New CHART RULES section:**
```
CHART RULES:
- Include charts only when numerical data supports decision-making (trends, comparisons, distributions).
- Target ~15% of slides as charts/graphs (2–3 charts for a 15–20 slide deck).
- Reuse template chart styles; update data and labels only.
- If data is insufficient, use tables or bullets instead. Never fabricate values.
```

## Best Practices

1. **Template Selection**
   - Use Accenture template for client-facing proposals
   - Use Sales template for business development presentations
   - Use EA template for technology/architecture discussions

2. **Chart Usage**
   - Leverage template's pre-built chart styles
   - Update only data and labels, not formatting
   - Use consistent color schemes from template

3. **Branding Consistency**
   - Let template handle logos and colors
   - Focus Claude on content accuracy
   - Maintain template's slide hierarchies

4. **Data Integrity**
   - Don't fabricate values when data insufficient
   - Use "No data available" instead
   - Mark inferred statements with "* "

## Troubleshooting

### Template Not Discovered
- Check `template/` folder exists in tool directory
- Verify template has `.pptx` or `.potx` extension
- Ensure template file is readable

### Template Not Applied
- Check template was uploaded (see logs: `claude_skills_ppt_discovered_template`)
- Verify template format is correct (PPTX, not PDF)
- Check Claude Skills has permission to access template

### Chart Styles Not Reused
- Ensure template has pre-built charts in Chart References section
- Verify data provided matches chart type
- Check template filename normalization in logs

## Files Modified

1. **llm/prompts.py**
   - Updated `PPT_SKILLS_SYSTEM` with TEMPLATE RULES and CHART RULES

2. **claude_skills_ppt.py**
   - Added `_normalize_template_filename()` helper function
   - Added `_discover_default_template()` helper function
   - Enhanced template handling with auto-discovery
   - Updated prompt parts with template-specific instructions
   - Improved template upload logic with normalization
