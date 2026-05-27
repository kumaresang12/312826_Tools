# Implementation Summary: Template-Based PPT Generation

## Changes Completed

### 1. **Modified `/llm/prompts.py`**
Updated `PPT_SKILLS_SYSTEM` with enhanced template support:

**New Sections Added:**
- **TEMPLATE RULES**: How to use templates as primary structure and maintain branding
- **CHART RULES**: Guidelines for reusing template chart styles
- **Target Structure**: 15-20 slide range with template-driven layout

**Key Improvements:**
- Explicit instruction to skip first page (template cover)
- Guidance to reuse template layouts and master slides
- Reference to Chart References section (last 4 slides)
- Instructions to maintain consistent branding (logos, colors, typography)

### 2. **Modified `/claude_skills_ppt.py`**

#### Added Helper Functions:
- **`_normalize_template_filename(filename: str, is_docx: bool) -> str`**
  - Normalizes PowerPoint template filenames
  - Converts `.potx` to `.pptx` for Claude Skills compatibility
  - Ensures template parsing avoids dead-ends

- **`_discover_default_template(is_docx: bool = False) -> Path | None`**
  - Discovers templates from `template/` folder
  - Looks for `.pptx` or `.potx` (PowerPoint) and `.docx` (Word)
  - Returns first alphabetically-sorted match
  - Falls back gracefully if no template found

#### Enhanced Template Handling (Stage 2):
- Added normalization for all template filename handling
- Implemented auto-discovery of templates
- Improved template upload candidates list building
- Added logging for discovered templates

#### Enhanced Prompt Generation (Stage 4):
For PowerPoint specifically, added instructions:
```
- Use template-driven structure and flow (including agenda/sectioning)
- Apply template branding and styling consistently
- Use charts only for decision-relevant numerical data
- Prefer template chart placeholders and update data
- Use attached PPTX template as authoritative guide
```

### 3. **Created `/TEMPLATE_USAGE.md`**
Comprehensive guide including:
- Overview of template features
- 4 ways to use templates (auto-discovery, path, URL, base64)
- Available templates in workspace
- Technical implementation details
- Example workflows
- Best practices
- Troubleshooting guide

## Implementation Details

### Template Processing Pipeline

**Stage 1: Evidence Building**
- No changes (existing functionality)

**Stage 2: Template Upload**
```
1. Check explicit template inputs:
   - template_upload (base64)
   - template_path (file path)
   - template_url (URL/MinIO)

2. Auto-discover if none provided:
   - Call _discover_default_template()
   - Look in tool's template/ folder
   - Find first .pptx or .potx

3. Normalize filenames:
   - Call _normalize_template_filename()
   - Convert .potx → .pptx for PPTX
   - Preserve .docx for Word

4. Upload to Foundry:
   - Record upload IDs
   - Track template filenames
```

**Stage 3: Context Extraction**
- No changes (existing functionality)

**Stage 4: File Generation**
```
1. Select system prompt:
   - Use updated PPT_SKILLS_SYSTEM with template rules

2. Build generation prompt:
   - If template exists:
     - Add template-specific instructions
     - Include "Use as authoritative guide"
   - Pass briefing with template context

3. Generate file with Claude Skills:
   - Include template in upload containers
   - Use skill to render presentation
```

**Stage 5: Artifact Storage**
- No changes (existing functionality)

## Backward Compatibility

✅ **Fully backward compatible**
- Existing code without templates continues to work
- Auto-discovery is optional fallback
- All template parameters remain optional
- Graceful degradation if no template found

## How Templates Are Used

### Auto-Discovery (NEW)
When NO template is explicitly provided:
1. Check if `template/` folder exists
2. Look for `.pptx` or `.potx` files
3. Use first alphabetical match
4. Include in generation prompt as guide

### Explicit Template Path (ENHANCED)
When `template_path` provided:
1. Normalize filename
2. Read file content
3. Upload to Foundry
4. Include in generation prompt

### Template-Driven Instructions (NEW)
When template detected:
- Claude knows about template structure
- Respects template master slides
- Reuses template charts
- Maintains brand guidelines
- Updates data only, not formatting

## Testing Recommendations

### Test 1: Auto-Discovery
```bash
# Place template in tool's template/ folder
cp /home/adityapranav/ppt_gen/templates/AccenturePPT.pptx \
   312826_Tools/src/.../tool_rfp_generate_presentation_claude_skills/template/

# Call tool without template_path parameter
# Verify logs show: "claude_skills_ppt_discovered_template"
```

### Test 2: Explicit Path
```json
{
  "chat_history": [{"role": "user", "content": "Create presentation"}],
  "template_path": "/home/adityapranav/ppt_gen/templates/EA_reinvention_template_withgraphs.pptx",
  "skills": "pptx"
}
```

### Test 3: Template Styling
- Generate presentation with and without template
- Compare slides for:
  - Consistent branding
  - Template master slide usage
  - Chart style reuse
  - Logo/color consistency

## Files to Review

1. **[llm/prompts.py](llm/prompts.py)** - Updated system prompt
2. **[claude_skills_ppt.py](claude_skills_ppt.py)** - Enhanced template handling
3. **[TEMPLATE_USAGE.md](TEMPLATE_USAGE.md)** - Usage guide

## Integration Points

### Dependent on Existing Functionality:
- `build_evidence_items()` - Evidence collection
- `extract_context_with_llm()` - Context extraction
- `generate_file_with_skills()` - CloudFire/Claude Skills
- `upload_file_to_foundry()` - Template upload
- `build_download_url()` - Artifact retrieval

### Uses from `shared.py`:
- `_parse_minio_path()` - MinIO path parsing
- `_content_type_from_filename()` - MIME type detection
- `_filename_from_content_disposition()` - Filename parsing

## Key Design Decisions

1. **Auto-Discovery Fallback**
   - Enables zero-config usage with default templates
   - Graceful degradation if no templates available
   - Reduces user friction

2. **Filename Normalization**
   - Avoids template parsing issues with .potx
   - Ensures Claude Skills compatibility
   - Transparent to users

3. **Template-Aware Prompting**
   - Claude understands template structure
   - Explicit instructions for chart reuse
   - Better output consistency

4. **Optional Template Parameters**
   - Maintains backward compatibility
   - Supports multiple input methods
   - Flexible deployment options

## Future Enhancements

Potential improvements (not implemented):
- Template library with metadata
- Template selection by category
- Template validation before upload
- Template extraction and analysis
- Per-client template configuration
- Template performance analytics
