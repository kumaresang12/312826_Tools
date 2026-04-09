# How to Create a New tools_jtbd Tool — Step-by-Step Guide

> **Version:** 1.0.0  
> **Last Updated:** 2026-04-09  
> **Target Directory:** `src/reinvention_ai_tools/mcp_server/tools_jtbd/`

---

## Table of Contents

1. [Overview](#1-overview)
2. [Prerequisites](#2-prerequisites)
3. [Architecture Context](#3-architecture-context)
4. [Step-by-Step: Create a New ToolBase Tool](#4-step-by-step-create-a-new-toolbase-tool)
5. [Step-by-Step: Register in Database](#5-step-by-step-register-in-database)
6. [Step-by-Step: Add Input/Output Schemas (YAML)](#6-step-by-step-add-inputoutput-schemas-yaml)
7. [Complete Working Example](#7-complete-working-example)
8. [Tool Naming Conventions (ADR-001)](#8-tool-naming-conventions-adr-001)
9. [Versioning Rules (ADR-002)](#9-versioning-rules-adr-002)
10. [Using MinIO Storage](#10-using-minio-storage)
11. [Using LLM (LiteLLM Proxy)](#11-using-llm-litellm-proxy)
12. [Testing Your Tool](#12-testing-your-tool)
13. [Checklist Before Deployment](#13-checklist-before-deployment)
14. [Reference: Existing Tools](#14-reference-existing-tools)

---

## 1. Overview

A **tools_jtbd tool** (Jobs To Be Done) is a domain-specific capability exposed through the MCP Server. Every tool follows the `ToolBase` pattern, which provides:

- Standardized input via `ExecutionContext` (tenant, region, classification, params)
- Standardized output via `ToolResult` (artifact_refs, lineage, metrics)
- Automatic governance hooks (policy, events, lineage, budgets, redaction)
- Automatic artifact persistence to Backend API (when `bucket`/`key` are set)
- Automatic idempotency via Redis
- Automatic Keycloak JWT authentication

When you create a new tool, you only implement the **business logic** in the `run()` method. Everything else (auth, idempotency, persistence, governance) is handled automatically by the framework.

---

## 2. Prerequisites

- Python 3.12+
- Working MCP Server setup (see `01_mcp_server_complete_guide.md`)
- Access to PostgreSQL database (for tool registration)
- MinIO running (if tool uploads artifacts)
- LiteLLM proxy running (if tool uses LLM)

---

## 3. Architecture Context

```
┌──────────────────────────────────────────────────────┐
│                   MCP Server                          │
│                                                      │
│  POST /mcp → FastMCP → Idempotency → Auth Gate       │
│       ↓                                              │
│  ToolBase.execute(ctx)                               │
│       ├── events.emit("tool.invoked")                │
│       ├── policy.assert_model_allowed()              │
│       ├── budgets.start()                            │
│       ├── ▶ YOUR_TOOL.run(ctx) ◀  ← You write this  │
│       ├── redactor.apply()                           │
│       ├── artifact_persister.create_artifact()       │
│       └── events.emit("tool.completed")              │
│       ↓                                              │
│  Return ToolResult → Cache → JSON-RPC Response       │
└──────────────────────────────────────────────────────┘
```

---

## 4. Step-by-Step: Create a New ToolBase Tool

### Step 4.1: Choose a Tool Namespace

Follow ADR-001 naming convention:
```
tools.<domain>.<action>[.<variant>]
```

Examples:
- `tools.rfp.parseProposal`
- `tools.presales.generateJourneyManifest`
- `tools.execSummary.generateBrief`

### Step 4.2: Create the Tool Directory

For non-trivial tools, create a subdirectory:

```
src/reinvention_ai_tools/mcp_server/tools_jtbd/
└── tool_rfp_my_new_tool/
    ├── __init__.py
    └── my_new_tool.py
```

For simple tools, a single file is fine:
```
src/reinvention_ai_tools/mcp_server/tools_jtbd/
└── my_new_tool.py
```

### Step 4.3: Implement the Tool Class

Create your tool class extending `ToolBase`:

```python
"""My New Tool — One-line description of what it does."""

from __future__ import annotations

import os
from typing import Any

from reinvention_ai_tools.mcp_server.tools.standard import (
    ExecutionContext,
    ToolBase,
    ToolResult,
)

class MyNewTool(ToolBase):
    """Describe what this tool does. This docstring becomes the MCP tool description."""

    NAMESPACE: str = "tools.rfp.myNewTool"         # ADR-001 format
    VERSION: str = "1.0.0"                          # SemVer
    SCHEMA_VERSION: str = "1.0.0"                   # Schema version
    INPUT_SCHEMA: dict | None = None                # Optional: JSON Schema dict
    OUTPUT_SCHEMA: dict | None = None               # Optional: JSON Schema dict
    ERROR_SCHEMA: dict | None = None                # Optional: JSON Schema dict
    POLICY_ANNOTATIONS: dict | None = None          # Optional: OPA annotations

    def run(self, ctx: ExecutionContext) -> ToolResult:
        """
        Core tool logic. This is the ONLY method you MUST implement.
        
        Args:
            ctx: ExecutionContext with tenant_id, region, classification_context,
                 idempotency_key, and params dict containing tool-specific inputs.
        
        Returns:
            ToolResult with artifact_refs, lineage_record_id, metrics, 
            and optionally bucket/key for artifact persistence.
        """
        # 1. Extract parameters from ctx.params
        params = ctx.params or {}
        input_text = params.get("input_text", "")
        model = params.get("model", os.getenv("LLM_MODEL", "azure/gpt-4"))

        if not input_text:
            raise ValueError("params.input_text is required")

        # 2. Perform your tool logic
        #    - Process data
        #    - Call LLM if needed
        #    - Generate output

        output = f"Processed: {input_text}"

        # 3. Upload output to MinIO (if applicable)
        #    This triggers automatic artifact persistence
        from reinvention_ai_tools.storage.minio_client import upload_bytes, build_download_url

        upload_result = upload_bytes(
            content=output.encode("utf-8"),
            filename="output.txt",
            prefix=f"{self.NAMESPACE}/{ctx.tenant_id}",
            bucket=os.getenv("MINIO_BUCKET", "artifacts-us-east"),
            content_type="text/plain; charset=utf-8",
        )

        bucket = upload_result.get("bucket")
        key = upload_result.get("key")
        download_url = build_download_url(bucket, key) if bucket and key else None

        # 4. Build and return ToolResult
        return ToolResult(
            tool_id=self.NAMESPACE,
            tool_version=self.VERSION,
            schema_version=self.SCHEMA_VERSION,
            artifact_refs=[download_url or f"{bucket}/{key}"] if bucket else [],
            lineage_record_id="",  # Will be populated by ArtifactPersister
            metrics={
                "input_length": len(input_text),
                "output_length": len(output),
            },
            bucket=bucket,   # Setting these triggers artifact persistence
            key=key,          # Setting these triggers artifact persistence
        )
```

### Step 4.4: Create the Factory Function

The factory function is what the registry calls to instantiate your tool:

```python
def create_my_new_tool(
    policy=None,
    artifacts=None,
    lineage=None,
    events=None,
    budgets=None,
    redactor=None,
    artifact_persister=None,
) -> MyNewTool:
    """Factory function for MyNewTool."""
    return MyNewTool(
        policy=policy,
        artifacts=artifacts,
        lineage=lineage,
        events=events,
        budgets=budgets,
        redactor=redactor,
        artifact_persister=artifact_persister,
    )
```

### Step 4.5: Create `__init__.py` (if using a subdirectory)

```python
"""My New Tool — Package init."""
from .my_new_tool import MyNewTool, create_my_new_tool

__all__ = ["MyNewTool", "create_my_new_tool"]
```

---

## 5. Step-by-Step: Register in Database

Your tool must be registered in the `tool_registry` PostgreSQL table so the MCP Server loads it on startup.

### Step 5.1: Insert via SQL

```sql
INSERT INTO tool_registry (
    tool_id,
    version,
    metadata_json,
    implementation_json,
    input_schema,
    output_schema,
    error_schema,
    policy_annotations,
    status,
    registered_at,
    registered_by
) VALUES (
    'tools.rfp.myNewTool',
    '1.0.0',
    '{"description": "My new tool description", "tags": ["rfp", "processing"]}'::jsonb,
    '{
        "module": "reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_my_new_tool.my_new_tool",
        "factory": "create_my_new_tool",
        "factory_kwargs": {}
    }'::jsonb,
    NULL,  -- input_schema (loaded from YAML if null)
    NULL,  -- output_schema (loaded from YAML if null)
    NULL,  -- error_schema
    NULL,  -- policy_annotations
    'active',
    NOW(),
    'developer@company.com'
);
```

### Step 5.2: Or Register via Admin API

```bash
curl -X POST http://localhost:8000/v1/admin/tools \
  -H "Content-Type: application/json" \
  -d '{
    "tool_id": "tools.rfp.myNewTool",
    "version": "1.0.0",
    "metadata": {
      "description": "My new tool description",
      "tags": ["rfp", "processing"]
    },
    "implementation_json": {
      "module": "reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_my_new_tool.my_new_tool",
      "factory": "create_my_new_tool",
      "factory_kwargs": {}
    }
  }'
```

### Step 5.3: Verify Registration

```bash
curl http://localhost:8000/v1/admin/tools
```

### Step 5.4: Understanding `implementation_json`

```json
{
  "module": "reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_my_new_tool.my_new_tool",
  "factory": "create_my_new_tool",
  "factory_kwargs": {}
}
```

| Field | Description |
|---|---|
| `module` | Python dotted module path to the file containing your factory function |
| `factory` | Name of the factory function that returns a ToolBase instance |
| `factory_kwargs` | Dict of keyword arguments passed to the factory (usually `{}`) |

**How the loader works:**
1. `_load_tool_factory(module)` does `importlib.import_module(module)`
2. Gets the factory function: `getattr(module, factory_name)`
3. Calls `factory(**factory_kwargs)` → returns your `ToolBase` instance
4. Injects `ArtifactPersister` automatically
5. Registers in in-memory registry + binds to FastMCP

---

## 6. Step-by-Step: Add Input/Output Schemas (YAML)

Schemas are optional but recommended. They enable:
- Input validation before execution
- Output validation after execution
- API documentation
- Schema backfill to database

### Step 6.1: Create Schema Files

Create YAML files in the `schemas/` directory:

```
src/reinvention_ai_tools/mcp_server/schemas/
├── tools.rfp.myNewTool.input.yaml
└── tools.rfp.myNewTool.output.yaml
```

### Step 6.2: Input Schema Example

```yaml
# tools.rfp.myNewTool.input.yaml
tool: tools.rfp.myNewTool
type: input
schema:
  type: object
  required:
    - input_text
  properties:
    input_text:
      type: string
      description: The text to process
    model:
      type: string
      description: LLM model override (optional)
      default: azure/gpt-4
    max_tokens:
      type: integer
      description: Maximum tokens for LLM response
      default: 4096
```

### Step 6.3: Output Schema Example

```yaml
# tools.rfp.myNewTool.output.yaml
tool: tools.rfp.myNewTool
type: output
schema:
  type: object
  required:
    - tool_id
    - tool_version
    - schema_version
    - artifact_refs
    - lineage_record_id
  properties:
    tool_id:
      type: string
    tool_version:
      type: string
    schema_version:
      type: string
    artifact_refs:
      type: array
      items:
        type: string
    lineage_record_id:
      type: string
    metrics:
      type: object
    bucket:
      type: string
    key:
      type: string
```

### Step 6.4: Load Schemas in Your Tool (Optional)

```python
from reinvention_ai_tools.mcp_server.schemas.schema_loader import load_schemas_from_folder

_INPUT_SCHEMA, _OUTPUT_SCHEMA, _ERROR_SCHEMA = load_schemas_from_folder(
    "tools.rfp.myNewTool"
)

class MyNewTool(ToolBase):
    INPUT_SCHEMA = _INPUT_SCHEMA
    OUTPUT_SCHEMA = _OUTPUT_SCHEMA
    ERROR_SCHEMA = _ERROR_SCHEMA
    # ...
```

---

## 7. Complete Working Example

Here is a complete, copy-paste-ready example of a tool that extracts key terms from a document using an LLM.

### 7.1: File Structure

```
src/reinvention_ai_tools/mcp_server/tools_jtbd/
└── tool_rfp_extract_key_terms/
    ├── __init__.py
    └── extract_key_terms.py
```

### 7.2: `__init__.py`

```python
"""Extract Key Terms Tool — Extract key terms and definitions from RFP documents."""
from .extract_key_terms import ExtractKeyTermsTool, create_extract_key_terms_tool

__all__ = ["ExtractKeyTermsTool", "create_extract_key_terms_tool"]
```

### 7.3: `extract_key_terms.py`

```python
"""Extract Key Terms Tool — Extracts key terms and definitions from documents using LLM."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

import structlog

from reinvention_ai_tools.mcp_server.tools.standard import (
    ExecutionContext,
    ToolBase,
    ToolResult,
)
from reinvention_ai_tools.mcp_server.tools_jtbd.llm_http_client import (
    async_chat_completion,
)
from reinvention_ai_tools.storage.minio_client import (
    build_download_url,
    get_object_bytes,
    upload_bytes,
)

logger = structlog.get_logger(__name__)

_SYSTEM_PROMPT = """You are an expert document analyst. Extract all key terms, 
acronyms, and definitions from the provided document text. Return the result 
as a JSON array of objects with keys: "term", "definition", "category"."""


class ExtractKeyTermsTool(ToolBase):
    """Extract key terms, acronyms, and definitions from RFP documents."""

    NAMESPACE: str = "tools.rfp.extractKeyTerms"
    VERSION: str = "1.0.0"
    SCHEMA_VERSION: str = "1.0.0"

    async def run(self, ctx: ExecutionContext) -> ToolResult:
        """Extract key terms from documents.
        
        Expected params:
            document_url (str): MinIO path (bucket/key) or HTTP URL to the document
            model (str, optional): LLM model override
        """
        params = ctx.params or {}
        document_url = params.get("document_url", "")
        model = params.get("model", os.getenv("LLM_MODEL", "azure/gpt-4"))

        if not document_url:
            raise ValueError("params.document_url is required")

        # ── Step 1: Fetch document content ──
        logger.info("fetching_document", url=document_url, tenant=ctx.tenant_id)
        
        if document_url.startswith(("http://", "https://")):
            import httpx
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(document_url)
                resp.raise_for_status()
                doc_text = resp.text
        else:
            # MinIO path: "bucket/key"
            parts = document_url.split("/", 1)
            if len(parts) != 2:
                raise ValueError(f"Invalid MinIO path: {document_url}")
            bucket, key = parts
            doc_bytes = get_object_bytes(bucket, key)
            doc_text = doc_bytes.decode("utf-8", errors="replace")

        # ── Step 2: Call LLM to extract key terms ──
        logger.info("calling_llm", model=model, doc_length=len(doc_text))
        
        response = await async_chat_completion(
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": f"Extract key terms from:\n\n{doc_text[:100000]}"},
            ],
            model=model,
            temperature=0.1,
            team_id=ctx.tenant_id,
        )

        # ── Step 3: Parse LLM response ──
        raw_text = response.get("content", "[]")
        try:
            key_terms = json.loads(raw_text)
        except json.JSONDecodeError:
            key_terms = [{"term": "parse_error", "definition": raw_text, "category": "error"}]

        # ── Step 4: Upload result to MinIO ──
        output_json = json.dumps(key_terms, indent=2, ensure_ascii=False)
        ts = datetime.now(timezone.utc).strftime("%d%m%Y_%H%M%S")
        filename = f"key_terms_{ts}.json"

        upload_result = upload_bytes(
            content=output_json.encode("utf-8"),
            filename=filename,
            prefix=f"{self.NAMESPACE}/{ctx.tenant_id}",
            bucket=os.getenv("MINIO_BUCKET", "artifacts-us-east"),
            content_type="application/json",
        )

        bucket = upload_result.get("bucket")
        key = upload_result.get("key")
        download_url = build_download_url(bucket, key) if bucket and key else None

        # ── Step 5: Return ToolResult ──
        return ToolResult(
            tool_id=self.NAMESPACE,
            tool_version=self.VERSION,
            schema_version=self.SCHEMA_VERSION,
            artifact_refs=[download_url or f"{bucket}/{key}"] if bucket else [],
            lineage_record_id="",  # Populated by ArtifactPersister
            metrics={
                "terms_extracted": len(key_terms),
                "document_length": len(doc_text),
                "model": model,
                "tokens_used": response.get("usage", {}).get("total_tokens", 0),
            },
            bucket=bucket,    # Triggers artifact persistence
            key=key,           # Triggers artifact persistence
        )


def create_extract_key_terms_tool(
    policy=None,
    artifacts=None,
    lineage=None,
    events=None,
    budgets=None,
    redactor=None,
    artifact_persister=None,
) -> ExtractKeyTermsTool:
    """Factory function for ExtractKeyTermsTool."""
    return ExtractKeyTermsTool(
        policy=policy,
        artifacts=artifacts,
        lineage=lineage,
        events=events,
        budgets=budgets,
        redactor=redactor,
        artifact_persister=artifact_persister,
    )
```

### 7.4: Database Registration

```sql
INSERT INTO tool_registry (tool_id, version, metadata_json, implementation_json, status, registered_at, registered_by)
VALUES (
    'tools.rfp.extractKeyTerms',
    '1.0.0',
    '{"description": "Extract key terms, acronyms, and definitions from RFP documents", "tags": ["rfp", "extraction", "llm"]}'::jsonb,
    '{
        "module": "reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_extract_key_terms.extract_key_terms",
        "factory": "create_extract_key_terms_tool",
        "factory_kwargs": {}
    }'::jsonb,
    'active',
    NOW(),
    'developer@company.com'
);
```

### 7.5: Invoke Your Tool

```bash
curl -X POST http://localhost:8025/mcp \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <JWT>" \
  -d '{
    "jsonrpc": "2.0",
    "id": "test-001",
    "method": "tools/call",
    "params": {
      "name": "tools.rfp.extractKeyTerms",
      "arguments": {
        "ctx": {
          "tenant_id": "acme-corp",
          "region": "us-east-1",
          "classification_context": "INTERNAL",
          "idempotency_key": "extract-terms-001",
          "params": {
            "document_url": "artifacts-us-east/acme-corp/uploads/rfp-doc.txt",
            "model": "azure/gpt-4"
          }
        }
      }
    }
  }'
```

---

## 8. Tool Naming Conventions (ADR-001)

### 8.1 Format

```
tools.<domain>.<action>[.<variant>]
```

### 8.2 Rules

| Rule | Example | Notes |
|---|---|---|
| Domain = business area | `rfp`, `presales`, `execSummary` | camelCase |
| Action = what the tool does | `parseProposal`, `generateSummary` | camelCase |
| Variant = optional specialization | `generatePresentation.claude` | Optional |
| Version = NOT in namespace | Via `VERSION` class attribute | SemVer |

### 8.3 Validation

The framework validates tool IDs automatically:
```python
from reinvention_ai_tools.mcp_server.registry.tool import validate_tool_id

validate_tool_id("tools.rfp.myNewTool")    # ✅ Valid
validate_tool_id("my-tool")                 # ❌ Raises ValueError
validate_tool_id("tools.rfp")               # ❌ Raises ValueError (needs action)
```

---

## 9. Versioning Rules (ADR-002)

| Change Type | Version Bump | Example |
|---|---|---|
| Breaking schema change | MAJOR | `1.0.0` → `2.0.0` |
| New optional field | MINOR | `1.0.0` → `1.1.0` |
| Documentation/bug fix | PATCH | `1.0.0` → `1.0.1` |

### What Requires MAJOR Bump
- Remove required input field
- Rename input/output field
- Change field type
- Change semantic meaning of a field

### What Requires MINOR Bump
- Add new optional input parameter
- Add new output field
- Relax validation constraints

### What Requires PATCH Bump
- Fix bug in logic
- Update description
- Internal refactoring (same inputs → same outputs)

---

## 10. Using MinIO Storage

### 10.1 Upload Content

```python
from reinvention_ai_tools.storage.minio_client import upload_bytes, build_download_url

result = upload_bytes(
    content=b"file content",
    filename="output.json",
    prefix=f"tools.rfp.myTool/{ctx.tenant_id}",
    bucket="artifacts-us-east",
    content_type="application/json",
)

# result = {"stored": True, "bucket": "artifacts-us-east", "key": "tools.rfp.myTool/acme/output.json", "endpoint": "..."}
```

### 10.2 Download Content

```python
from reinvention_ai_tools.storage.minio_client import get_object_bytes

content = get_object_bytes("artifacts-us-east", "path/to/file.json")
text = content.decode("utf-8")
```

### 10.3 Generate Presigned URL

```python
from reinvention_ai_tools.storage.minio_client import build_download_url

url = build_download_url("artifacts-us-east", "path/to/file.json")
# Returns presigned URL with MINIO_PRESIGN_EXPIRES TTL
```

### 10.4 Important: Setting `bucket` and `key` on ToolResult

When you set `bucket` and `key` on the returned `ToolResult`, the framework **automatically**:
1. Calls `ArtifactPersister.create_artifact_from_tool_result()`
2. Backend copies temp file to versioned path: `{tenant}/{type}/{slug}/v{version}/{filename}`
3. Creates LineageRecord + Artifact + ArtifactVersion in one DB transaction
4. Updates your ToolResult with permanent `bucket`, `key`, and `download_url`
5. Updates `artifact_refs` with permanent presigned URL

---

## 11. Using LLM (LiteLLM Proxy)

### 11.1 Basic Call

```python
from reinvention_ai_tools.mcp_server.tools_jtbd.llm_http_client import async_chat_completion

response = await async_chat_completion(
    messages=[
        {"role": "system", "content": "You are an expert analyst."},
        {"role": "user", "content": "Analyze this text..."},
    ],
    model="azure/gpt-4",       # or os.getenv("LLM_MODEL")
    temperature=0.2,
    team_id=ctx.tenant_id,      # tenant isolation via LiteLLM
)

content = response.get("content", "")
usage = response.get("usage", {})
```

### 11.2 Required Environment Variables

```env
LLM_API_BASE=http://litellm-proxy:4000   # LiteLLM proxy URL
LLM_API_KEY=sk-your-api-key              # API key
LLM_MODEL=azure/gpt-4                    # Default model
LLM_TEMPERATURE=0.2                      # Default temperature
```

### 11.3 Model Override Pattern

Tools should allow callers to override the model:
```python
model = params.get("model", os.getenv("LLM_MODEL", "azure/gpt-4"))
```

---

## 12. Testing Your Tool

### 12.1 Unit Test

```python
# tests/unit/test_mcp/test_my_new_tool.py
import pytest
from unittest.mock import patch, MagicMock

from reinvention_ai_tools.mcp_server.tools.standard import ExecutionContext
from reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_my_new_tool.my_new_tool import (
    MyNewTool,
    create_my_new_tool,
)


@pytest.fixture
def tool():
    return create_my_new_tool()


@pytest.fixture
def ctx():
    return ExecutionContext(
        tenant_id="test-tenant",
        region="us-east-1",
        classification_context="INTERNAL",
        idempotency_key="test-key-001",
        params={
            "input_text": "Sample input for testing",
        },
    )


def test_tool_namespace(tool):
    assert tool.NAMESPACE == "tools.rfp.myNewTool"
    assert tool.VERSION == "1.0.0"


@patch("reinvention_ai_tools.storage.minio_client.upload_bytes")
@patch("reinvention_ai_tools.storage.minio_client.build_download_url")
def test_tool_run(mock_download_url, mock_upload, tool, ctx):
    mock_upload.return_value = {
        "stored": True,
        "bucket": "artifacts-us-east",
        "key": "tools.rfp.myNewTool/test-tenant/output.txt",
    }
    mock_download_url.return_value = "https://minio.example.com/signed-url"

    result = tool.run(ctx)

    assert result.tool_id == "tools.rfp.myNewTool"
    assert result.bucket == "artifacts-us-east"
    assert len(result.artifact_refs) > 0
```

### 12.2 Integration Test via MCP

```bash
# Start the server
python -m reinvention_ai_tools.mcp_server --transport streamable-http --port 8025

# Call the tool
curl -X POST http://localhost:8025/mcp \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": "test-1",
    "method": "tools/call",
    "params": {
      "name": "tools.rfp.myNewTool",
      "arguments": {
        "ctx": {
          "tenant_id": "test-tenant",
          "region": "us-east-1",
          "classification_context": "INTERNAL",
          "idempotency_key": "test-key-001",
          "params": {"input_text": "Hello world"}
        }
      }
    }
  }'
```

### 12.3 Test with MCP Inspector

```bash
# stdio mode for MCP Inspector
python -m reinvention_ai_tools.mcp_server --transport stdio
```

---

## 13. Checklist Before Deployment

- [ ] **Namespace** follows `tools.<domain>.<action>` convention (ADR-001)
- [ ] **VERSION** and **SCHEMA_VERSION** set correctly
- [ ] **Factory function** created and exported
- [ ] **Database registration** completed (tool_registry table)
- [ ] **`implementation_json`** module path is correct
- [ ] **Input validation** in `run()` — check required params
- [ ] **Error handling** — raise descriptive errors for bad inputs
- [ ] **MinIO upload** — set `bucket` and `key` on ToolResult for persistence
- [ ] **Metrics** populated — duration, tokens, document count, etc.
- [ ] **URL validation** — if fetching external URLs, validate against SSRF
- [ ] **Download limits** — enforce max file size for external downloads
- [ ] **Unit tests** written
- [ ] **Schema YAML** files created (optional but recommended)
- [ ] **MCP_AUTH_ENABLED** tested both enabled and disabled

---

## 14. Reference: Existing Tools

| Tool | Namespace | Type | Description |
|---|---|---|---|
| DocxToText | `tools.rfp.docxToText` | Sync | Convert DOCX to plain text |
| CumulativeSummary | `tools.rfp.generateCumulativeSummary` | Async | Multi-document cumulative summary via LLM |
| CorrelatedSummary | `tools.rfp.generateSummary` | Async | Correlated summary with PPTX generation |
| ClaudeSkillsPPT | `tools.rfp.generatePresentationClaudeSkills` | Async | Claude-powered presentation generation |
| ProposalPPT | `tools.rfp.proposalPpt` | Async | Text-to-PPTX via LLM (decorator-based, not ToolBase) |

### Key Patterns from Existing Tools

1. **DocxToText** — Simplest example. Sync `run()`, single file input, MinIO upload.
2. **CumulativeSummary** — Complex async example. Multi-document fetch, URL validation, LLM integration, chunking for large documents.
3. **CorrelatedSummary** — Full pipeline example. Document processing → claim extraction → blueprint generation → PPTX rendering.

Use `DocxToText` as a starting template for simple tools, and `CumulativeSummary` for LLM-powered tools.
