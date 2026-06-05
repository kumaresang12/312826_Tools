# API Contract: Claude Skills Template-Mapped PPT

## Primary User Flow
1. User uploads template to temporary MinIO location.
2. UI generates MinIO presigned URL for that object.
3. UI calls `tools.rfp.generatePresentationClaudeSkills` with:
   - `params.content`
   - `params.template_url` (presigned URL)
   - optional `params.delete_template_after_fetch=true` (default true)
4. Tool validates template, parses slide structure, requests slide mapping from Sonnet (streamed), validates mapping JSON, and populates template text placeholders + speaker notes.
5. Tool returns downloadable generated PPT in `artifact_refs`.

## Request Shape (Relevant Fields)
```json
{
  "tenant_id": "acme",
  "region": "us-east-1",
  "classification_context": "CONFIDENTIAL",
  "idempotency_key": "ppt-run-001",
  "params": {
    "content": "Create a board-ready modernization deck...",
    "template_url": "https://minio.example.com/temp-storage/sessions/abc123/template.pptx?X-Amz-Algorithm=AWS4-HMAC-SHA256&...",
    "delete_template_after_fetch": true,
    "skills": "pptx",
    "filename": "modernization_deck.pptx"
  }
}
```

## Template Source Precedence
1. `template_url` (preferred; presigned URL or bucket/key)
2. `template_upload` (base64 payload)
3. `template_path` (filesystem path)
4. Auto-discovered template from local `template/` folder

## Validation Rules
- `content` or another supported input source must be present.
- PPT flow accepts `.pptx` / `.potx` templates only.
- Template must be parseable by `python-pptx`.
- Template must contain at least one writable title/body placeholder across slides.
- Slide mapping response must validate against strict schema.

## Error Codes (User-Facing Prefixes)
- `INPUT_INVALID:` Invalid or missing input values.
- `TEMPLATE_INVALID:` Template missing, malformed, or unsupported extension/format.
- `TEMPLATE_UNSUPPORTED:` Template parsed, but has no usable writable placeholders/slides.
- `MODEL_CALL_FAILED:` LLM/mapping/generation call failed.
- `MODEL_OUTPUT_INVALID:` LLM output JSON failed schema validation.
- `POPULATION_FAILED:` Local template population failed.
- `ARTIFACT_WRITE_FAILED:` Final output artifact upload failed.
- `PROCESSING_FAILED:` Fallback error for unexpected failures.

## Output Notes
- `artifact_refs` includes generated PPT download reference.
- `metrics` includes:
  - template structure summary
  - slide mapping validation status
  - template population mode (`python_pptx` or `skills`)
  - write counts for titles, bodies, and notes

## Data Retention Notes
- Template source can be deleted after fetch when `delete_template_after_fetch=true` and template source is MinIO-addressable.
- Final generated PPT artifact is persisted to MinIO output bucket and returned via `artifact_refs`.
