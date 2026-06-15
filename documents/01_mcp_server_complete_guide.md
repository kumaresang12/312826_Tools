# MCP Server — Complete End-to-End Implementation Guide

> **Version:** 1.0.0  
> **Last Updated:** 2026-04-09  
> **Component:** `src/reinvention_ai_tools/mcp_server/`

---

## Table of Contents

1. [Overview](#1-overview)
2. [Architecture](#2-architecture)
3. [Environment Variables & Configuration](#3-environment-variables--configuration)
4. [Running the MCP Server](#4-running-the-mcp-server)
5. [MCP Protocol — JSON-RPC 2.0](#5-mcp-protocol--json-rpc-20)
6. [Authentication (Keycloak JWT)](#6-authentication-keycloak-jwt)
7. [Tool Registry — How Tools Are Loaded](#7-tool-registry--how-tools-are-loaded)
8. [Tool Execution Flow (End-to-End)](#8-tool-execution-flow-end-to-end)
9. [Idempotency](#9-idempotency)
10. [Artifact Persistence](#10-artifact-persistence)
11. [ToolBase Abstraction](#11-toolbase-abstraction)
12. [ExecutionContext & ToolResult Schemas](#12-executioncontext--toolresult-schemas)
13. [Payload Formats](#13-payload-formats)
14. [Error Handling](#14-error-handling)
15. [Transport Modes](#15-transport-modes)
16. [Docker Deployment](#16-docker-deployment)
17. [Database Schema (tool_registry table)](#17-database-schema-tool_registry-table)
18. [LLM Integration](#18-llm-integration)
19. [Security Considerations](#19-security-considerations)
20. [Implementation Status](#20-implementation-status)

---

## 1. Overview

The MCP Server is a **FastMCP-based tool execution platform** that exposes registered tools via the **Model Context Protocol (MCP)** over JSON-RPC 2.0. It serves as the central execution engine for the Reinvention AI Tools platform.

**Key Responsibilities:**
- Expose tools via MCP protocol (JSON-RPC 2.0 over HTTP or stdio)
- Authenticate callers via Keycloak JWT
- Enforce idempotency for all tool calls (Redis-backed)
- Execute tools using the standardized `ToolBase` abstraction
- Persist artifacts and lineage records via the Backend FastAPI
- Support both registry-decorated tools and DB-driven ToolBase tools

**Tech Stack:**
- **Protocol:** FastMCP (MCP SDK for Python)
- **Transport:** Streamable HTTP (`POST /mcp`) or stdio
- **Auth:** Keycloak RS256 JWT (optional, via `MCP_AUTH_ENABLED`)
- **Cache:** Redis (idempotency)
- **Database:** PostgreSQL + AsyncPG (tool registry)
- **Storage:** MinIO (S3-compatible artifact storage)
- **LLM:** LiteLLM proxy (OpenAI-compatible endpoint)

---

## 2. Architecture

```
┌───────────────────────────────────────────────────────────┐
│                     Canvas Backend / Hub                    │
└──────────────────────────┬────────────────────────────────┘
                           │  POST /mcp (JSON-RPC 2.0)
                           ▼
┌───────────────────────────────────────────────────────────┐
│                  MCP Server (FastMCP)                       │
│  ┌─────────────────┐  ┌──────────────────────────────┐    │
│  │ ASGI Middleware  │  │  FastMCP Application          │    │
│  │ - CORS/Inspector │  │  - tool() decorators          │    │
│  │ - Keycloak Auth  │  │  - JSON-RPC routing           │    │
│  └─────────────────┘  └──────────────────────────────┘    │
│  ┌─────────────────┐  ┌──────────────────────────────┐    │
│  │ Tool Registry    │  │  Tool Executor                │    │
│  │ (in-memory dict) │  │  - ToolBase.execute()         │    │
│  │ + DB sync        │  │  - Idempotency check          │    │
│  └─────────────────┘  │  - Artifact persistence        │    │
│                        └──────────────────────────────┘    │
└──────────────┬──────────────┬──────────────┬──────────────┘
               │              │              │
        ┌──────┴─────┐ ┌─────┴─────┐ ┌──────┴──────┐
        │ PostgreSQL  │ │   Redis   │ │    MinIO    │
        │ (Registry)  │ │ (Cache)   │ │ (Artifacts) │
        └────────────┘ └───────────┘ └─────────────┘
```

---

## 3. Environment Variables & Configuration

All configuration is managed through `src/reinvention_ai_tools/config.py` (`Settings` Pydantic model) and loaded from `.env` or environment variables.

### 3.1 Core MCP Settings

| Variable | Default | Description |
|---|---|---|
| `MCP_AUTH_ENABLED` | `false` | Enable/disable Keycloak JWT authentication |
| `MCP_REQUIRED_ROLES` | `["manager"]` | JWT roles required to call tools |
| `MCP_REGISTER_STANDARD_TOOLS_FROM_DB` | Load ToolBase tools from PostgreSQL `tool_registry` table |

### 3.2 Database

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `postgresql://reinvention_ai_tools:reinvention_ai_tools@localhost:6025/reinvention_ai_tools` | PostgreSQL connection string (async driver: `asyncpg`) |
| `DB_POOL_SIZE` | `10` | Connection pool size |
| `DB_MAX_OVERFLOW` | `20` | Max overflow connections |

### 3.3 Redis (Idempotency Cache)

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | `redis://localhost:6379/0` | Redis connection URL |
| `REDIS_IDEMPOTENCY_TTL` | `3600` | Idempotency cache TTL in seconds (1 hour) |

### 3.4 MinIO (S3-Compatible Storage)

| Variable | Default | Description |
|---|---|---|
| `MINIO_ENDPOINT` | `127.0.0.1:9000` | Internal MinIO endpoint (for server-to-server) |
| `MINIO_PUBLIC_ENDPOINT` | `127.0.0.1:9001` | Public endpoint (for presigned URLs) |
| `MINIO_ACCESS_KEY` | `minioadmin` | MinIO access key |
| `MINIO_SECRET_KEY` | `minioadmin` | MinIO secret key |
| `MINIO_BUCKET` | `artifacts-us-east` | Default bucket name |
| `MINIO_SECURE` | `false` | Use TLS for MinIO connections |
| `MINIO_PRESIGN_EXPIRES` | `43200` | Presigned URL expiry in seconds (12 hours) |

### 3.5 Keycloak Authentication

| Variable | Default | Description |
|---|---|---|
| `KEYCLOAK_URL` | `""` | Keycloak base URL |
| `REALM` | `""` | Keycloak realm name |
| `KEYCLOAK_CLIENT_ID` | `""` | OAuth2 client ID |
| `KEYCLOAK_CLIENT_SECRET` | `""` | OAuth2 client secret |
| `EXPECTED_AUDIENCE` | `""` | Expected `aud` claim in JWT |
| `KEYCLOAK_JWKS_URL` | `""` | JWKS endpoint for RS256 public key fetch |
| `VERIFY_TOKEN_SIGNATURE` | Verify RS256 signature (set `true` in production) |

### 3.6 LLM Configuration

| Variable | Default | Description |
|---|---|---|
| `LLM_API_BASE` | `""` | LiteLLM proxy base URL (e.g., `http://litellm:4000`) |
| `LLM_API_KEY` | `""` | API key for LiteLLM proxy |
| `LLM_MODEL` | `""` | Default LLM model (e.g., `azure/gpt-4`) |
| `LLM_TEMPERATURE` | `0.2` | Default temperature for LLM calls |

### 3.7 Other Services

| Variable | Default | Description |
|---|---|---|
| `MCP_URL` | `http://localhost:8025` | Self-referencing MCP URL (used by Backend to call MCP) |
| `OPA_URL` | `http://localhost:8181` | OPA policy engine URL (TODO: not yet integrated) |
| `KAFKA_BOOTSTRAP_SERVERS` | `localhost:9092` | Kafka bootstrap servers (TODO: placeholder) |
| `REGION` | `US-EAST` | Server region identifier |

### 3.8 Example `.env` File

```env
# Database
DATABASE_URL=postgresql://reinvention_ai:reinvention_ai@localhost:6025/reinvention_ai

# Redis
REDIS_URL=redis://localhost:6379/0

# MinIO
MINIO_ENDPOINT=127.0.0.1:9000
MINIO_PUBLIC_ENDPOINT=127.0.0.1:9001
MINIO_ACCESS_KEY=minioadmin
MINIO_SECRET_KEY=minioadmin
MINIO_BUCKET=artifacts-us-east
MINIO_SECURE=false
MINIO_PRESIGN_EXPIRES=43200

# MCP Auth (disable for local dev)
MCP_AUTH_ENABLED=false
MCP_REGISTER_STANDARD_TOOLS_FROM_DB=true

# LLM
LLM_API_BASE=http://localhost:4000
LLM_API_KEY=sk-your-key
LLM_MODEL=azure/gpt-4
LLM_TEMPERATURE=0.2

# Keycloak (production)
# KEYCLOAK_URL=https://keycloak.example.com
# REALM=eng-sandbox1
# KEYCLOAK_CLIENT_ID=tools-backend-core
# KEYCLOAK_CLIENT_SECRET=your-secret
# EXPECTED_AUDIENCE=tools-backend-core
# KEYCLOAK_JWKS_URL=https://keycloak.example.com/realms/eng-sandbox1/protocol/openid-connect/certs
# VERIFY_TOKEN_SIGNATURE=true
# MCP_AUTH_ENABLED=true
```

---

## 4. Running the MCP Server

### 4.1 Command Line

```bash
# HTTP transport (default) — port 8025
python -m reinvention_ai_tools.mcp_server --transport streamable-http --host 0.0.0.0 --port 8025

# Stdio transport (Claude Desktop / MCP Inspector subprocess)
python -m reinvention_ai_tools.mcp_server --transport stdio
```

### 4.2 CLI Arguments

| Argument | Default | Description |
|---|---|---|
| `--transport` | `streamable-http` | Transport mode: `streamable-http` or `stdio` |
| `--host` | `0.0.0.0` | Bind host (HTTP only) |
| `--port` | `8003` (overridden to `8025` in Docker) | Bind port (HTTP only) |

### 4.3 Entry Point Flow

```
__main__.py
  └── _get_transport()     # resolve from CLI args or MCP_TRANSPORT env
  └── _get_http_host()     # resolve from --host or MCP_HTTP_HOST env
  └── _get_http_port()     # resolve from --port or MCP_HTTP_PORT env
  └── run_server(transport, host, port)
        └── _ensure_tools_registered_and_bound()
        │     └── register_tools()           # populate in-memory registry from DB
        │     └── _register_registry_tools() # bind each to FastMCP with idempotency wrapper
        └── mcp_app.run(transport=...)       # start FastMCP server
```

---

## 5. MCP Protocol — JSON-RPC 2.0

### 5.1 Endpoint

```
POST /mcp
Content-Type: application/json
Authorization: Bearer <JWT>  (when MCP_AUTH_ENABLED=true)
```

### 5.2 Tool Call Request

```json
{
  "jsonrpc": "2.0",
  "id": "req-001",
  "method": "tools/call",
  "params": {
    "name": "tools.rfp.generateCumulativeSummary",
    "arguments": {
      "ctx": {
        "tenant_id": "acme-corp",
        "region": "us-east-1",
        "classification_context": "CONFIDENTIAL",
        "idempotency_key": "unique-key-12345",
        "trace_id": "trace-abc",
        "hub_run_id": "run-xyz",
        "auth_claims": {},
        "params": {
          "document_urls": ["bucket-name/path/to/file.pdf"],
          "chat_history": [],
          "model": "azure/gpt-4"
        }
      }
    }
  }
}
```

### 5.3 Tool Call Response (Success)

```json
{
  "jsonrpc": "2.0",
  "id": "req-001",
  "result": {
    "content": [
      {
        "type": "text",
        "text": "{\"tool_id\": \"tools.rfp.generateCumulativeSummary\", \"tool_version\": \"1.0.0\", \"schema_version\": \"1.0.0\", \"artifact_refs\": [\"https://minio.example.com/artifacts-us-east/acme-corp/document/summary-abc/v1.0.0/summary.md\"], \"lineage_record_id\": \"lin-12345\", \"bucket\": \"artifacts-us-east\", \"key\": \"acme-corp/document/summary-abc/v1.0.0/summary.md\", \"metrics\": {\"duration_ms\": 15000, \"tokens_used\": 4500}}"
      }
    ]
  }
}
```

### 5.4 Tool Call Response (Error)

```json
{
  "jsonrpc": "2.0",
  "id": "req-001",
  "error": {
    "code": -32000,
    "message": "Tool 'tools.rfp.invalidTool' not found"
  }
}
```

### 5.5 Tool List Request

```json
{
  "jsonrpc": "2.0",
  "id": "req-002",
  "method": "tools/list"
}
```

---

## 6. Authentication (Keycloak JWT)

### 6.1 Flow

1. Client sends `Authorization: Bearer <JWT>` header with `POST /mcp`
2. `_KeycloakAuthMiddleware` (ASGI middleware) intercepts the request
3. `authenticate_request()` pipeline runs:
   - Extract Bearer token from header
   - Decode JWT (RS256 if `VERIFY_TOKEN_SIGNATURE=true`)
   - Validate `aud` claim matches `EXPECTED_AUDIENCE`
   - Extract roles from `resource_access.<client_id>.roles`
   - Verify at least one role from `MCP_REQUIRED_ROLES` is present
4. Auth context stored in `contextvars` for downstream tool access
5. Tool wrappers call `get_auth_user()` to access decoded payload

### 6.2 Auth Disabled Mode

When `MCP_AUTH_ENABLED=false`:
- `authenticate_request()` returns a placeholder context `{"auth": "disabled"}`
- No JWT validation occurs
- All tool calls proceed without authentication
- Suitable for local development and testing

### 6.3 JWKS Caching

- Public keys fetched from `KEYCLOAK_JWKS_URL` on first request
- Cached in-memory (module-level) to avoid repeated HTTP calls
- Supports RS256 signing algorithm

### 6.4 On-Behalf-Of (OBO) Token Exchange

For calls from MCP → Backend API, the `token_exchange.py` service provides:
```python
new_token = await exchange_token(
    subject_token="<caller's JWT>",
    target_audience="backend-api-client"
)
```
Uses Keycloak's `urn:ietf:params:oauth:grant-type:token-exchange` grant type.

---

## 7. Tool Registry — How Tools Are Loaded

### 7.1 Two Registration Paths

| Path | Source | Use Case |
|---|---|---|
| **DB-driven (ToolBase)** | `tool_registry` PostgreSQL table | Production tools with full governance |
| **Decorator-based** | `@tool()` decorator in code | Lightweight tools, quick prototyping |

### 7.2 DB-Driven Registration Flow

```
register_tools()
  └── register_standard_tools_from_db_sync()
        └── _register_standard_tools_with_session(session)
              │
              ├── Query: SELECT * FROM tool_registry WHERE status='active'
              │
              └── For each row:
                    ├── Parse implementation_json → {module, factory, factory_kwargs}
                    ├── _load_tool_factory(module) → factory function
                    ├── factory(**factory_kwargs) → ToolBase instance
                    ├── Inject ArtifactPersister
                    ├── Load schemas (YAML fallback if DB has none)
                    ├── register_standard_tool_instance(instance, schemas)
                    └── Add to in-memory registry
```

### 7.3 tool_registry Table Schema

```sql
CREATE TABLE tool_registry (
    tool_id        TEXT    NOT NULL,  -- e.g., 'tools.rfp.generateSummary'
    version        TEXT    NOT NULL,  -- SemVer e.g., '1.0.0'
    metadata_json  JSONB,            -- {description, tags, ...}
    implementation_json JSONB,        -- {module, factory, factory_kwargs}
    input_schema   JSONB,            -- JSON Schema for input validation
    output_schema  JSONB,            -- JSON Schema for output validation
    error_schema   JSONB,            -- JSON Schema for error responses
    policy_annotations JSONB,         -- Access control metadata
    status         TEXT DEFAULT 'active',  -- active|deprecated|retired
    registered_at  TIMESTAMP,
    registered_by  TEXT,
    schema_uri     TEXT,
    PRIMARY KEY (tool_id, version)
);
```

### 7.4 implementation_json Format

```json
{
  "module": "reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary",
  "factory": "create_cumulative_summary_tool",
  "factory_kwargs": {}
}
```

- **module**: Python dotted path to the module containing the factory function
- **factory**: Name of the factory function that returns a ToolBase instance
- **factory_kwargs**: Optional keyword arguments passed to the factory

### 7.5 In-Memory Registry

```python
registry = get_registry()   # singleton ToolRegistry
registry.register(tool)     # register a Tool
registry.get("tool_name")   # lookup by name
registry.list()             # list all tools
```

---

## 8. Tool Execution Flow (End-to-End)

Refer to the sequence diagram in `updated_tools_invocation.mmd` for the visual flow.

### Phase 1: Request Ingestion

```
Client → POST /mcp (JSON-RPC 2.0)
  → _MCPInspectorBrowserMiddleware (CORS handling)
  → _KeycloakAuthMiddleware (JWT validation)
  → FastMCP routing → tool wrapper function
```

### Phase 2: Idempotency Check

```
Tool wrapper:
  1. Build arguments dict from ExecutionContext
  2. IdempotencyChecker(tool_name, arguments)
  3. get_cached() → Redis GET SHA-256(tool_name + canonical_json(arguments))
  4. If cache hit → return cached ToolResult immediately
  5. If cache miss → proceed to execution
```

### Phase 3: Tool Execution

```
For ToolBase tools:
  tool_instance.execute(ctx: ExecutionContext)
    ├── Validate ctx.tenant_id and ctx.region
    ├── events.emit("tool.invoked")        (if events configured)
    ├── policy.assert_model_allowed()      (if policy configured)
    ├── budgets.start(ctx)                 (if budgets configured)
    ├── result = tool.run(ctx)             ← ACTUAL TOOL LOGIC
    ├── redactor.apply(payload, classification)  (if redactor configured)
    └── Return ToolResult
```

### Phase 4: Artifact Persistence

```
If result.bucket and result.key are set:
  ArtifactPersister.create_artifact_from_tool_result()
    → POST /v1/artifacts to Backend FastAPI
    → Backend copies temp file to versioned path in MinIO
    → Backend creates LineageRecord + Artifact + ArtifactVersion
    → Returns: lineage_record_id, bucket, key, download_url
  
  Update ToolResult with persisted paths and lineage_record_id
```

### Phase 5: Response & Caching

```
1. Cache ToolResult in Redis (TTL=3600s)
2. Return ToolResult via JSON-RPC response
```

---

## 9. Idempotency

### 9.1 Two-Level Idempotency

| Level | Key Format | TTL | Purpose |
|---|---|---|---|
| **MCP Level** | `SHA-256(tool_name + canonical_json(arguments))` | 3600s | Prevent duplicate tool execution |
| **Artifact Level** | `artifact:idempotency:{tenant_id}:{idempotency_key}` | 3600s | Prevent duplicate artifact creation |

### 9.2 MCP-Level Implementation

```python
class IdempotencyChecker:
    def __init__(self, tool_name: str, arguments: dict, ttl: int = 3600):
        self._key = generate_idempotency_key(tool_name, arguments)
        # key = "mcp:idempotency:" + SHA256(tool_name + json.dumps(arguments, sort_keys=True))
    
    async def get_cached(self) -> Optional[dict]:
        """Check Redis for cached result."""
    
    async def cache(self, result: dict) -> None:
        """Store result in Redis with TTL."""
```

### 9.3 Idempotency Key Generation

```python
import hashlib, json

def generate_idempotency_key(tool_name: str, arguments: dict) -> str:
    canonical = json.dumps(arguments, sort_keys=True, default=str)
    hash_input = f"{tool_name}:{canonical}"
    return "mcp:idempotency:" + hashlib.sha256(hash_input.encode()).hexdigest()
```

---

## 10. Artifact Persistence

### 10.1 DefaultArtifactPersister

When a tool uploads output to MinIO (sets `result.bucket` and `result.key`), the `ArtifactPersister` hook fires automatically in `ToolBase.execute()`.

```python
class DefaultArtifactPersister:
    async def create_artifact_from_tool_result(
        self, ctx, result, tool_namespace, tool_version
    ) -> ArtifactPersistenceResult:
        # Calls Backend FastAPI: POST /v1/artifacts
        # Payload:
        # {
        #   "idempotency_key": ctx.idempotency_key,
        #   "tenant_id": ctx.tenant_id,
        #   "artifact_type": "document",
        #   "metadata": {"title": ..., "created_by_tool": tool_namespace, ...},
        #   "classification": ctx.classification_context,
        #   "content_uri": f"{result.bucket}/{result.key}",
        #   "lineage_record_id": result.lineage_record_id
        # }
```

### 10.2 What the Backend Does

1. Validates artifact_type and region
2. Checks Redis idempotency cache
3. Copies temp file from MinIO to versioned permanent path
4. Computes SHA-256 content hash
5. Creates LineageRecord → Artifact → ArtifactVersion in one transaction
6. Sets idempotency cache (TTL=3600s)
7. Deletes temp file (best-effort)
8. Returns `ArtifactResponse` with `artifact_id`, `version`, `storage_uri`, `content_hash`

---

## 11. ToolBase Abstraction

### 11.1 Class Hierarchy

```python
class ToolBase(ABC):
    NAMESPACE: str = ""           # e.g., "tools.rfp.generateSummary"
    VERSION: str = "1.0.0"        # SemVer
    SCHEMA_VERSION: str = "1.0.0"
    INPUT_SCHEMA: Optional[dict] = None
    OUTPUT_SCHEMA: Optional[dict] = None
    ERROR_SCHEMA: Optional[dict] = None
    POLICY_ANNOTATIONS: Optional[dict] = None

    def __init__(self, policy=None, artifacts=None, lineage=None,
                 events=None, budgets=None, redactor=None,
                 artifact_persister=None):
        ...

    @abstractmethod
    def run(self, ctx: ExecutionContext) -> ToolResult:
        """Implement tool logic here."""

    async def execute(self, ctx: ExecutionContext) -> ToolResult:
        """Execute with governance hooks (policy, events, lineage, persistence)."""
```

### 11.2 Governance Hooks (in execute())

| Hook | Variable | Purpose | Status |
|---|---|---|---|
| Events | `self.events` | Emit `tool.invoked` / `tool.completed` | TODO (Kafka placeholder) |
| Policy | `self.policy` | OPA policy evaluation | TODO (placeholder) |
| Budgets | `self.budgets` | Token/artifact budget enforcement | TODO (placeholder) |
| Redactor | `self.redactor` | Data masking by classification | TODO (placeholder) |
| Lineage | `self.lineage` | Record lineage (inline) | TODO (placeholder) |
| Artifact Persister | `self.artifact_persister` | Persist to Backend API | **Implemented** |

---

## 12. ExecutionContext & ToolResult Schemas

### 12.1 ExecutionContext (Input)

```python
class ExecutionContext(BaseModel):
    tenant_id: str                      # Multi-tenant isolation
    region: str                         # e.g., "us-east-1"
    classification_context: str         # CONFIDENTIAL | RESTRICTED | INTERNAL | PUBLIC
    idempotency_key: str                # Unique key for deduplication
    trace_id: Optional[str] = None      # Distributed tracing
    hub_run_id: Optional[str] = None    # Canvas Hub execution ID
    auth_claims: Dict[str, Any] = {}    # Decoded JWT claims
    params: Dict[str, Any]              # Tool-specific parameters
```

### 12.2 ToolResult (Output)

```python
class ToolResult(BaseModel):
    tool_id: str                        # e.g., "tools.rfp.generateSummary"
    tool_version: str                   # e.g., "1.0.0"
    schema_version: str                 # e.g., "1.0.0"
    artifact_refs: List[str]            # List of artifact URLs/paths
    lineage_record_id: str              # Lineage tracking ID
    metrics: Optional[dict] = None      # Execution metrics (duration, tokens, etc.)
    bucket: Optional[str] = None        # MinIO bucket (when artifact uploaded)
    key: Optional[str] = None           # MinIO object key (when artifact uploaded)
    summarised_text: Optional[str] = None  # Optional text for chat display
```

---

## 13. Payload Formats

### 13.1 Full Tool Invocation Payload (from Canvas Backend / Hub)

```json
{
  "jsonrpc": "2.0",
  "id": "unique-request-id",
  "method": "tools/call",
  "params": {
    "name": "tools.rfp.generateSummary",
    "arguments": {
      "ctx": {
        "tenant_id": "acme-corp",
        "region": "us-east-1",
        "classification_context": "CONFIDENTIAL",
        "idempotency_key": "hub-run-123-step-2",
        "trace_id": "trace-abc-123",
        "hub_run_id": "run-xyz-456",
        "auth_claims": {
          "sub": "user-id-123",
          "preferred_username": "john.doe",
          "tenant_id": "acme-corp"
        },
        "params": {
          "document_urls": [
            "artifacts-us-east/acme-corp/uploads/rfp-doc.pdf",
            "https://sharepoint.example.com/shared/rfp-requirements.docx"
          ],
          "chat_history": [
            {"role": "user", "content": "Summarize this RFP"},
            {"role": "assistant", "content": "I'll analyze the RFP documents."}
          ],
          "agent_outputs": [],
          "model": "azure/gpt-4"
        }
      }
    }
  }
}
```

### 13.2 Full ToolResult Response

```json
{
  "tool_id": "tools.rfp.generateSummary",
  "tool_version": "1.0.0",
  "schema_version": "1.0.0",
  "artifact_refs": [
    "https://minio.example.com/artifacts-us-east/acme-corp/document/summary-a1b2c3/v1.0.0/proposal_deck.pptx?X-Amz-Signature=..."
  ],
  "lineage_record_id": "lin-uuid-12345",
  "bucket": "artifacts-us-east",
  "key": "acme-corp/document/summary-a1b2c3/v1.0.0/proposal_deck.pptx",
  "metrics": {
    "duration_ms": 25000,
    "tokens_used": 8500,
    "model": "azure/gpt-4",
    "documents_processed": 2,
    "slides_generated": 14,
    "output_path": "artifacts-us-east/acme-corp/document/summary-a1b2c3/v1.0.0/proposal_deck.pptx",
    "self": {}
  }
}
```

---

## 14. Error Handling

### 14.1 Error Categories

| Error | HTTP Status | JSON-RPC Code | Description |
|---|---|---|---|
| Tool not found | - | `-32000` | Tool name not in registry |
| Input validation failed | - | `-32000` | Payload doesn't match input schema |
| Authentication failed | `401` | - | Missing/invalid JWT (returned by middleware, not JSON-RPC) |
| Authorization failed | `403` | - | JWT missing required roles |
| Policy denied | `403` | - | OPA policy evaluation failed |
| Tool execution error | - | `-32000` | Exception in `tool.run()` |
| Artifact persistence failed | - | `-32000` | Backend API call failed (logged, not fatal by default) |

### 14.2 Authentication Error Response (HTTP 401)

```json
{
  "status_code": 401,
  "error": "unauthorized",
  "message": "Missing or invalid Authorization header",
  "extra": {}
}
```

---

## 15. Transport Modes

### 15.1 Streamable HTTP (Default)

- **URL:** `POST http://host:port/mcp`
- **Use Case:** Production deployment, Hub integration
- **Features:** CORS support, auth middleware, JSON responses, stateless

### 15.2 Stdio

- **Use Case:** Claude Desktop, MCP Inspector subprocess mode
- **Protocol:** JSON-RPC over stdin/stdout
- **No auth middleware:** Auth is not applied in stdio mode

---

## 16. Docker Deployment

### 16.1 Docker Compose Service

```yaml
mcp-server:
  build:
    context: .
    dockerfile: docker/Dockerfile.mcp
  ports:
    - '8025:8025'
  depends_on:
    - db (PostgreSQL)
    - redis
    - minio
  environment:
    - DATABASE_URL=postgresql://reinvention_ai:reinvention_ai@db:5432/reinvention_ai
    - REDIS_URL=redis://redis:6379/0
    - MINIO_ENDPOINT=minio:9000
    - MCP_AUTH_ENABLED=true
    - MCP_REGISTER_STANDARD_TOOLS_FROM_DB=true
```

### 16.2 Full Stack

```bash
docker-compose up -d
# API:        http://localhost:8000
# MCP Server: http://localhost:8025
# MinIO:      http://localhost:9000 (API), http://localhost:9001 (console)
# PostgreSQL: localhost:6025
# Redis:      localhost:6379
```

---

## 17. Database Schema (tool_registry table)

The `tool_registry` table is shared between MCP Server and Backend API:

| Column | Type | Description |
|---|---|---|
| `tool_id` | `TEXT (PK)` | Namespaced tool ID: `tools.<domain>.<action>` |
| `version` | `TEXT (PK)` | SemVer: `MAJOR.MINOR.PATCH` |
| `metadata_json` | `JSONB` | Description, tags, display name |
| `implementation_json` | `JSONB` | `{module, factory, factory_kwargs}` |
| `input_schema` | `JSONB` | JSON Schema for input validation |
| `output_schema` | `JSONB` | JSON Schema for output validation |
| `error_schema` | `JSONB` | JSON Schema for error responses |
| `policy_annotations` | `JSONB` | OPA policy metadata |
| `status` | `TEXT` | `active` / `deprecated` / `retired` |
| `registered_at` | `TIMESTAMP` | Registration timestamp |
| `registered_by` | `TEXT` | Registrant identity |
| `schema_uri` | `TEXT` | Link to schema documentation |

---

## 18. LLM Integration

Tools that require LLM capabilities use the `llm_http_client.py` module:

```python
from .llm_http_client import async_chat_completion

response = await async_chat_completion(
    messages=[
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Summarize this document..."}
    ],
    model="azure/gpt-4",
    temperature=0.2,
    team_id="acme-corp"  # tenant isolation via LiteLLM
)
```

- Routes to LiteLLM proxy at `LLM_API_BASE/v1/chat/completions`
- OpenAI-compatible interface
- Supports tenant isolation via `team_id` header
- Auto-strips provider prefixes (e.g., `azure/gpt-4` → `gpt-4` in request)

---

## 19. Security Considerations

1. **JWT Authentication:** RS256 signature verification via Keycloak JWKS endpoint
2. **Role-Based Access:** Required roles (`manager`) enforced at middleware level
3. **Tenant Isolation:** `tenant_id` always extracted from JWT, never from query params (ADR-005) ##Todo as JWT does not contain tenant_id
4. **URL Validation:** Tools validate HTTP URLs to prevent SSRF (no localhost, metadata endpoints, private IPs)
5. **Download Limits:** 50MB max download per document, 200 max PDF pages
6. **Idempotency:** Prevents replay attacks and duplicate execution
7. **CORS:** Configurable allowed origins
8. **Data Classification:** Classification context flows through entire execution pipeline

---

## 20. Implementation Status

| Component | Status | Notes |
|---|---|---|
| FastMCP server + transport | ✅ Implemented | HTTP + stdio |
| Tool registry (in-memory + DB) | ✅ Implemented | Full DB-driven loading |
| Keycloak JWT auth | ✅ Implemented | ASGI middleware |
| Idempotency (Redis) | ✅ Implemented | SHA-256 based |
| ToolBase abstraction | ✅ Implemented | With governance hooks |
| Artifact persistence | ✅ Implemented | MCP → Backend API |
| OBO token exchange | ✅ Implemented | Keycloak grant |
| OPA policy evaluation | ❌ TODO | Placeholder (SecuritySpine) |
| Event bus (Kafka) | ❌ TODO | Placeholder |
| Budget enforcement | ❌ TODO | Placeholder |
| Data redaction | ❌ TODO | Placeholder |
| Inline lineage recording | ❌ TODO | Placeholder |
| Security scanning | ❌ TODO | Placeholder |
