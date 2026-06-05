# Scope and Constraints: Template-Mapped Claude PPT Generation

## Objective
Enable a workflow where a user uploads a `.pptx` template and free-form content, then receives a populated `.pptx` with template branding preserved.

## In Scope (Phase 1)
- Accept template upload (`.pptx`) and free-form content input in one tool call.
- Parse template structure before LLM generation:
  - slide index
  - layout name
  - title placeholders
  - body placeholders
  - speaker notes availability
- Build a system prompt that includes:
  - target slide count
  - detected slide types/layouts
  - output format contract (`JSON` mapping slide index to content)
  - tone and writing style
- Call Claude Sonnet through LiteLLM using streaming.
- Validate model output against strict JSON schema.
- Populate the uploaded template via `python-pptx`:
  - write title/body placeholders
  - write speaker notes
  - avoid non-text shape mutation
- Generate downloadable `.pptx` artifact.
- Return clear, user-oriented error messages for:
  - invalid/unsupported template
  - model/API failure
  - JSON validation failure
  - placeholder mapping failure

## Out of Scope (Phase 1)
- Redesigning slides or adding/removing slide masters.
- Auto-creating new complex chart visuals from scratch.
- Multi-template blending.
- Theme transformation between different brand systems.
- Persistent user-content archives beyond session needs.

## Hard Constraints
- Preserve template branding and layout:
  - no edits to masters/themes
  - no edits to non-text visual elements except explicit text placeholders and notes
- Use Claude Sonnet model `claude-sonnet-4-6` or newer via LiteLLM.
- Use streaming for LLM calls.
- Do not persist raw user content after session completion.
- Keep final output as `.pptx` and return downloadable reference.

## API Contract Changes Required
- Add `params.content` as canonical free-form text input.
- Keep existing inputs (`chat_history`, `document_uploads`, etc.) as optional compatibility paths.
- Keep `template_upload` as primary template ingress; enforce `.pptx` for this flow.
- Add response metrics fields for mapping quality and placeholder coverage.

## Validation Rules (Acceptance-Oriented)
- Reject unsupported templates when no writable title/body placeholders exist.
- Require at least one content source (`content` or equivalent legacy source).
- Require LLM JSON payload to map only valid slide indexes.
- Require placeholder writes to be bounded to template-defined text placeholders and notes.

## Error Taxonomy (User-Facing)
- `TEMPLATE_UNSUPPORTED`: Template cannot be safely populated.
- `TEMPLATE_INVALID`: Not a valid `.pptx` or corrupted file.
- `INPUT_INVALID`: Missing or malformed content.
- `MODEL_CALL_FAILED`: LiteLLM/Claude request failed.
- `MODEL_OUTPUT_INVALID`: Response is not valid mapping JSON.
- `POPULATION_FAILED`: Placeholder or notes injection failed.
- `ARTIFACT_WRITE_FAILED`: Output PPT could not be stored/served.

## Acceptance Criteria Mapping
- User can upload `.pptx`: in scope via `template_upload`.
- User can enter free-form content: in scope via new `params.content`.
- Prompt maps content to template structure: in scope via parsed-structure prompt.
- Claude Sonnet via LiteLLM with structure + content + system prompt: in scope.
- Downloadable `.pptx` generated: in scope.
- Titles/body/notes match user content: in scope with JSON mapping + injection.
- Branding preserved: constrained by placeholder-only write policy.
- Clear errors surfaced: in scope via taxonomy and mapped responses.

## Non-Functional Constraints
- Determinism over creativity for structural mapping.
- Bounded latency through streaming and schema-first validation.
- Auditability through metrics and structured error codes.

## Exit Criteria for Item 1
Item 1 is complete when:
- This scope is approved as the implementation baseline.
- No conflicting requirements remain unresolved.
- Item 2 can proceed without re-opening scope decisions.
