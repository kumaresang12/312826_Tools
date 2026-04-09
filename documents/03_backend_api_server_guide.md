# Backend FastAPI Server — Complete Documentation

> **Version:** 1.0.0  
> **Last Updated:** 2026-04-09  
> **Component:** `src/reinvention_ai_tools/backend/` + `src/reinvention_ai_tools/main.py`

---

## Table of Contents

1. [Overview](#1-overview)
2. [Architecture](#2-architecture)
3. [Environment Variables & Configuration](#3-environment-variables--configuration)
4. [Running the Backend Server](#4-running-the-backend-server)
5. [API Endpoints](#5-api-endpoints)
6. [Data Models (SQLAlchemy ORM)](#6-data-models-sqlalchemy-orm)
7. [Pydantic Schemas (Request/Response)](#7-pydantic-schemas-requestresponse)
8. [Services Layer](#8-services-layer)
9. [Database Operations](#9-database-operations)
10. [Security & Authentication](#10-security--authentication)
11. [Multi-Tenancy](#11-multi-tenancy)
12. [Idempotency](#12-idempotency)
13. [Artifact Lifecycle](#13-artifact-lifecycle)
14. [Versioning (SemVer)](#14-versioning-semver)
15. [Search & Discovery](#15-search--discovery)
16. [Lineage & Provenance](#16-lineage--provenance)
17. [Tool Registration & Invocation](#17-tool-registration--invocation)
18. [Export & Watermarking](#18-export--watermarking)
19. [Integration Points](#19-integration-points)
20. [Error Handling](#20-error-handling)
21. [Docker Deployment](#21-docker-deployment)
22. [Implementation Status](#22-implementation-status)

---

## 1. Overview

The Backend FastAPI server is the **primary REST API** for the Reinvention AI Tools platform. It manages artifacts, lineage records, tool registrations, and tenant settings.

**Key Responsibilities:**
- CRUD operations for artifacts (create, get, search, soft-delete)
- Immutable versioning with SemVer
- Tamper-evident lineage recording
- Tool registry management (register, deprecate, retire)
- Tenant configuration and kill-switch
- Full-text search with PostgreSQL FTS
- Idempotent operations via Redis caching
- Multi-tenant isolation with tenant_id enforcement

**Tech Stack:**
- **Framework:** FastAPI + Uvicorn
- **Database:** PostgreSQL 16 + AsyncPG (SQLAlchemy async)
- **Cache:** Redis 7 (idempotency)
- **Storage:** MinIO (S3-compatible)
- **Auth:** Keycloak JWT (via Security Spine, currently placeholder)
- **Serialization:** Pydantic v2

---

## 2. Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                      External Clients                        │
│              (Canvas Hub, Admin UI, MCP Server)               │
└───────────────────────────┬─────────────────────────────────┘
                            │ HTTP REST
                            ▼
┌─────────────────────────────────────────────────────────────┐
│                FastAPI Application (main.py)                  │
│  ┌──────────────┐ ┌──────────────┐ ┌───────────────────┐    │
│  │ /v1/artifacts │ │ /v1/admin    │ │ /v1/lineage (TODO)│    │
│  │ (CRUD+Search) │ │ (Tools+Mgmt) │ │ (Provenance)      │    │
│  └──────┬───────┘ └──────┬───────┘ └─────────┬─────────┘    │
│         │                │                    │              │
│  ┌──────▼────────────────▼────────────────────▼──────┐       │
│  │                  Services Layer                    │       │
│  │  ArtifactService | AdminService | LineageService   │       │
│  └──────────────────────┬────────────────────────────┘       │
│         │               │               │                    │
│  ┌──────▼──────┐ ┌──────▼──────┐ ┌──────▼──────┐            │
│  │ PostgreSQL  │ │   Redis     │ │    MinIO    │            │
│  │ (Artifacts, │ │ (Idempot.)  │ │ (Files)     │            │
│  │  Lineage,   │ │             │ │             │            │
│  │  Registry)  │ │             │ │             │            │
│  └─────────────┘ └─────────────┘ └─────────────┘            │
└─────────────────────────────────────────────────────────────┘
```

---

## 3. Environment Variables & Configuration

All configuration is in `src/reinvention_ai_tools/config.py` (`Settings` class, Pydantic BaseSettings).

### 3.1 Application

| Variable | Default | Description |
|---|---|---|
| `APP_NAME` | `"Tools API"` | Application name |
| `VERSION` | `"1.0.0"` | Application version |
| `REGION` | `"US-EAST"` | Server region |
| `DEBUG` | `false` | Debug mode |
| `ROOT_PATH` | `""` | FastAPI root_path (for reverse proxy) |

### 3.2 Database

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `postgresql://reinvention_ai_tools:reinvention_ai_tools@localhost:6025/reinvention_ai_tools` | PostgreSQL connection URL |
| `DB_POOL_SIZE` | `10` | SQLAlchemy pool size |
| `DB_MAX_OVERFLOW` | `20` | Max overflow connections |

> **Note:** The async driver `asyncpg` is used. The `DATABASE_URL` is auto-converted to `postgresql+asyncpg://` by the database module.

### 3.3 Redis

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | `redis://localhost:6379/0` | Redis connection URL |
| `REDIS_IDEMPOTENCY_TTL` | `3600` | Idempotency cache TTL (seconds) |

### 3.4 MinIO (S3-Compatible Storage)

| Variable | Default | Description |
|---|---|---|
| `MINIO_ENDPOINT` | `127.0.0.1:9000` | Internal MinIO endpoint |
| `MINIO_PUBLIC_ENDPOINT` | `127.0.0.1:9001` | Public endpoint (presigned URLs) |
| `MINIO_ACCESS_KEY` | `minioadmin` | MinIO access key |
| `MINIO_SECRET_KEY` | `minioadmin` | MinIO secret key |
| `MINIO_BUCKET` | `artifacts-us-east` | Default bucket |
| `MINIO_SECURE` | `false` | Use TLS |

### 3.5 MCP Server

| Variable | Default | Description |
|---|---|---|
| `MCP_URL` | `http://localhost:8025` | MCP Server URL (for tool invocation) |

### 3.6 Keycloak / Auth

| Variable | Default | Description |
|---|---|---|
| `KEYCLOAK_URL` | `""` | Keycloak base URL |
| `REALM` | `""` | Keycloak realm |
| `KEYCLOAK_CLIENT_ID` | `""` | OAuth2 client ID |
| `KEYCLOAK_CLIENT_SECRET` | `""` | OAuth2 client secret |
| `EXPECTED_AUDIENCE` | `""` | Expected JWT audience |
| `KEYCLOAK_JWKS_URL` | `""` | JWKS endpoint URL |
| `JWT_SECRET_KEY` | `""` | JWT secret (for HS256, legacy) |
| `JWT_ALGORITHM` | `"HS256"` | JWT algorithm |

### 3.7 Security & Policy

| Variable | Default | Description |
|---|---|---|
| `OPA_URL` | `http://localhost:8181` | OPA policy engine URL |
| `OPA_TIMEOUT` | `5` | OPA request timeout (seconds) |
| `VAULT_URL` | `http://localhost:8200` | HashiCorp Vault URL |
| `VAULT_ROLE` | `tools-role` | Vault role |
| `ALLOWED_ORIGINS` | `["*"]` | CORS allowed origins |

### 3.8 Kafka (Events)

| Variable | Default | Description |
|---|---|---|
| `KAFKA_BOOTSTRAP_SERVERS` | `localhost:9092` | Kafka bootstrap servers |
| `KAFKA_TOPIC_PREFIX` | `tools` | Event topic prefix |

### 3.9 LLM

| Variable | Default | Description |
|---|---|---|
| `LLM_API_BASE` | `""` | LiteLLM proxy URL |
| `LLM_API_KEY` | `""` | LLM API key |
| `LLM_MODEL` | `""` | Default LLM model |
| `LLM_TEMPERATURE` | `"0.2"` | Default temperature |

### 3.10 Other

| Variable | Default | Description |
|---|---|---|
| `SUPPORTED_REGIONS` | `["us-east-1", "eu-west-1"]` | Supported residency regions |
| `EXPORT_RETENTION_DAYS` | `90` | Export file retention |
| `MAX_EXPORT_SIZE_MB` | `100` | Maximum export size |
| `LINEAGE_INTEGRITY_CHECK_INTERVAL_HOURS` | `24` | Lineage integrity check interval |

---

## 4. Running the Backend Server

### 4.1 Local Development

```bash
# Activate virtual environment
source .venv/bin/activate  # or .venv\Scripts\Activate.ps1 on Windows

# Install dependencies
pip install -r requirements.txt

# Run database migrations
alembic upgrade head

# Start the server
uvicorn reinvention_ai_tools.main:app --host 0.0.0.0 --port 8000 --reload
```

### 4.2 Docker

```bash
docker-compose up -d api
# API available at http://localhost:8000
```

### 4.3 API Documentation

- **Swagger UI:** `http://localhost:8000/docs`
- **ReDoc:** `http://localhost:8000/redoc`

### 4.4 Health Checks

```bash
# Liveness
curl http://localhost:8000/health
# Response: {"status": "healthy", "region": "US-EAST"}

# Readiness
curl http://localhost:8000/health/ready
# Response: {"status": "ready", "dependencies": {"database": true, "redis": true, ...}}
```

---

## 5. API Endpoints

### 5.1 Artifact API (`/v1/artifacts`)

| Method | Path | Description | Status |
|---|---|---|---|
| `POST` | `/v1/artifacts` | Create artifact (idempotent) | ✅ Implemented |
| `GET` | `/v1/artifacts` | Get artifact by ID + optional version | ✅ Implemented |
| `DELETE` | `/v1/artifacts/{artifact_id}` | Soft delete artifact | ✅ Implemented |
| `POST` | `/v1/artifacts/{artifact_id}/versions` | Create new version | ✅ Implemented |
| `GET` | `/v1/artifacts/{artifact_id}/versions` | List all versions | ✅ Implemented |
| `POST` | `/v1/artifacts/:search` | Full-text search with filters | ✅ Implemented |

#### POST /v1/artifacts — Create Artifact

**Request:**
```json
{
  "idempotency_key": "unique-key-123",
  "tenant_id": "acme-corp",
  "artifact_type": "document",
  "metadata": {
    "title": "RFP Summary Report",
    "description": "Executive summary of ACME Corp RFP",
    "format": "application/pdf",
    "created_by_tool": "tools.rfp.generateSummary",
    "tool_version": "1.0.0",
    "run_id": "run-xyz-456"
  },
  "classification": "CONFIDENTIAL",
  "content_uri": "artifacts-us-east/temp/acme-corp/summary.pdf",
  "lineage_record_id": "lin-uuid-12345",
  "tags": ["rfp", "summary", "acme"]
}
```

**Response (201 Created):**
```json
{
  "artifact_id": "artifact://acme-corp/document/summary-a1b2c3",
  "tenant_id": "acme-corp",
  "version": "1.0.0",
  "artifact_type": "document",
  "classification": "CONFIDENTIAL",
  "residency": "us-east-1",
  "storage_uri": "artifacts-us-east/acme-corp/document/summary-a1b2c3/v1.0.0/summary.pdf",
  "size_bytes": 245760,
  "content_hash": "sha256:a1b2c3d4e5f6...",
  "metadata": { ... },
  "tags": ["rfp", "summary", "acme"],
  "lineage_record_id": "lin-uuid-12345",
  "status": "active",
  "created_at": "2026-04-09T10:30:00Z"
}
```

**Response (200 OK — Idempotency Hit):**
Returns existing artifact if `idempotency_key` was already used.

#### GET /v1/artifacts — Get Artifact

**Query Parameters:**
| Param | Type | Required | Description |
|---|---|---|---|
| `artifact_id` | string | Yes | Artifact ID |
| `tenant_id` | string | Yes | Tenant ID |
| `version` | string | No | Specific version (defaults to latest) |

#### POST /v1/artifacts/{artifact_id}/versions — Create Version

**Request:**
```json
{
  "new_version": "1.1.0",
  "parent_version": "1.0.0",
  "content_uri": "artifacts-us-east/temp/updated-content.pdf",
  "change_summary": "Updated executive summary with Q2 data",
  "lineage_record_id": "lin-uuid-67890"
}
```

#### POST /v1/artifacts/:search — Full-Text Search

**Request:**
```json
{
  "query": "RFP summary",
  "filters": {
    "artifact_type": "document",
    "classification": "CONFIDENTIAL",
    "tags": ["rfp"],
    "created_after": "2026-01-01T00:00:00Z",
    "created_before": "2026-12-31T23:59:59Z"
  },
  "sort_by": "relevance",
  "limit": 20,
  "offset": 0
}
```

**Response:**
```json
{
  "results": [ ... ],
  "total_count": 42,
  "limit": 20,
  "offset": 0,
  "query_metadata": {
    "query": "RFP summary",
    "search_type": "full_text"
  }
}
```

### 5.2 Admin API (`/v1/admin`)

| Method | Path | Description | Status |
|---|---|---|---|
| `POST` | `/v1/admin/tools` | Register new tool | ✅ Implemented |
| `GET` | `/v1/admin/tools` | List all tools | ✅ Implemented |
| `GET` | `/v1/admin/tools/{tool_id}/versions/{version}` | Get tool details | ✅ Implemented |
| `POST` | `/v1/admin/tools/{tool_id}/versions/{version}:deprecate` | Deprecate tool | ✅ Implemented |
| `POST` | `/v1/admin/tools/{tool_id}/versions/{version}:retire` | Retire tool | ✅ Implemented |
| `GET` | `/v1/admin/tenants/{tenant_id}/toolsSettings` | Get tenant settings | ✅ Implemented |
| `PUT` | `/v1/admin/tenants/{tenant_id}/toolsSettings` | Update tenant settings | ✅ Implemented |
| `POST` | `/v1/admin/tenants/{tenant_id}/toolsSettings/killSwitch` | Kill switch | ✅ Implemented |
| `GET` | `/v1/admin/tenants/{tenant_id}/toolsUsage` | Usage stats | ✅ Implemented (mock) |
| `GET` | `/v1/admin/tenants/{tenant_id}/toolsUsage/history` | Usage history | ✅ Implemented (mock) |
| `POST` | `/v1/admin/support/diagnostics` | Generate diagnostic bundle | ✅ Implemented |
| `POST` | `/v1/admin/tools/invoke` | Invoke tool + create artifact | ✅ Implemented |
| `POST` | `/v1/admin/tools/invoke-api` | Invoke tool via HTTP | ✅ Implemented |

#### POST /v1/admin/tools — Register Tool

**Request:**
```json
{
  "tool_id": "tools.rfp.myNewTool",
  "version": "1.0.0",
  "metadata": {
    "description": "My new tool description",
    "tags": ["rfp"]
  },
  "implementation_json": {
    "module": "reinvention_ai_tools.mcp_server.tools_jtbd.my_tool",
    "factory": "create_my_tool",
    "factory_kwargs": {}
  },
  "input_schema": { ... },
  "output_schema": { ... }
}
```

#### POST /v1/admin/tools/invoke — Invoke Tool

**Request:**
```json
{
  "tool_id": "tools.rfp.generateSummary",
  "version": "1.0.0",
  "tenant_id": "acme-corp",
  "region": "us-east-1",
  "classification": "CONFIDENTIAL",
  "payload": {
    "document_urls": ["artifacts-us-east/acme-corp/uploads/rfp.pdf"],
    "chat_history": [],
    "model": "azure/gpt-4"
  },
  "artifact_type": "document",
  "artifact_title": "RFP Summary",
  "artifact_description": "Generated summary",
  "artifact_format": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  "artifact_tags": ["rfp", "summary"]
}
```

**How it works internally:**
1. Validates `tool_id` exists in registry
2. Validates input against `input_schema` (if present)
3. Calls MCP Server: `POST {MCP_URL}/mcp` with JSON-RPC `tools/call`
4. Extracts `ToolResult` from MCP response
5. If result has `bucket`/`key`, creates artifact via `ArtifactService.create_artifact()`
6. Returns combined response with tool output + artifact metadata

#### POST /v1/admin/tenants/{tenant_id}/toolsSettings/killSwitch

**Request:**
```json
{
  "enabled": true,
  "reason": "Investigating security incident",
  "expires_at": "2026-04-10T00:00:00Z"
}
```

### 5.3 Lineage API (`/v1/lineage`) — Currently Commented Out

| Method | Path | Description | Status |
|---|---|---|---|
| `POST` | `/v1/lineage` | Create lineage record | ✅ Implemented (router disabled) |
| `GET` | `/v1/lineage/{lineage_record_id}` | Get lineage record | ✅ Implemented (router disabled) |
| `GET` | `/v1/lineage/ancestry/{artifact_id}` | Trace inputs backward | ✅ Implemented (router disabled) |
| `GET` | `/v1/lineage/derivations/{artifact_id}` | Trace outputs forward | ✅ Implemented (router disabled) |
| `GET` | `/v1/lineage/impact/{artifact_id}` | Impact analysis | ✅ Implemented (router disabled) |
| `POST` | `/v1/lineage/integrity/verify` | Verify integrity | ✅ Implemented (router disabled) |

> **Note:** The lineage router is implemented but commented out in `main.py`. Uncomment to enable:
> ```python
> app.include_router(lineage.router, prefix="/v1/lineage", tags=["Lineage"])
> ```

### 5.4 Events API (`/v1/events`) — TODO

Placeholder for async event endpoints. Not yet implemented.

---

## 6. Data Models (SQLAlchemy ORM)

### 6.1 Artifact

**Table:** `artifacts`
**File:** `src/reinvention_ai_tools/backend/data_models/artifact.py`

| Column | Type | Description |
|---|---|---|
| `artifact_id` | `TEXT (PK)` | Format: `artifact://{tenant}/{type}/{slug}` |
| `tenant_id` | `TEXT (FK)` | Multi-tenant isolation |
| `version` | `TEXT` | Current SemVer (e.g., `1.0.0`) |
| `artifact_type` | `TEXT` | document, manifest, template_bundle, dataset_snapshot, code_bundle, structured_json |
| `classification` | `TEXT` | Public, Internal, Confidential, Restricted |
| `residency` | `TEXT` | Region (us-east-1, eu-west-1, etc.) |
| `storage_uri` | `TEXT` | MinIO object path |
| `size_bytes` | `BIGINT` | File size |
| `content_hash` | `TEXT` | SHA-256 hash |
| `metadata_json` | `JSONB` | Title, description, format, created_by_tool, etc. |
| `tags` | `TEXT[]` | PostgreSQL array for search |
| `lineage_record_id` | `TEXT (FK)` | Link to lineage record |
| `status` | `TEXT` | active, deleted, deprecated |
| `retention_expires_at` | `TIMESTAMP` | Data retention deadline |
| `created_at` | `TIMESTAMP` | Creation time |
| `updated_at` | `TIMESTAMP` | Last update time |
| `deleted_at` | `TIMESTAMP` | Soft delete time |
| `deleted_by` | `TEXT` | Who deleted |
| `deletion_reason` | `TEXT` | Why deleted |

### 6.2 ArtifactVersion

**Table:** `artifact_versions`

| Column | Type | Description |
|---|---|---|
| `version_id` | `UUID (PK)` | Unique version ID |
| `artifact_id` | `TEXT (FK)` | Parent artifact |
| `tenant_id` | `TEXT` | Tenant |
| `version` | `TEXT` | SemVer (unique with artifact_id) |
| `parent_version` | `TEXT` | Previous version SemVer |
| `storage_uri` | `TEXT` | Version-specific storage path |
| `size_bytes` | `BIGINT` | File size for this version |
| `content_hash` | `TEXT` | SHA-256 for this version |
| `change_summary` | `TEXT` | Human-readable changelog |
| `lineage_record_id` | `TEXT (FK)` | Version-specific lineage |
| `status` | `TEXT` | Version lifecycle |
| `created_at` | `TIMESTAMP` | Version creation time |

### 6.3 LineageRecord

**Table:** `lineage_records`
**File:** `src/reinvention_ai_tools/backend/data_models/lineage.py`

| Column | Type | Description |
|---|---|---|
| `lineage_record_id` | `TEXT (PK)` | Unique ID |
| `artifact_id` | `TEXT (FK, nullable)` | Associated artifact (nullable for pre-creation) |
| `artifact_version` | `TEXT` | Version at time of lineage |
| `artifact_type` | `TEXT` | Artifact type |
| `tool_id` | `TEXT` | Tool that created this |
| `tool_version` | `TEXT` | Tool version |
| `run_id` | `TEXT` | Execution run ID |
| `step_id` | `TEXT` | Pipeline step ID |
| `invocation_id` | `TEXT` | Unique invocation ID |
| `inputs` | `JSONB` | Input parameters |
| `input_artifact_hashes` | `JSONB` | SHA-256 hashes of inputs |
| `parameters_hash` | `TEXT` | SHA-256 of execution params |
| `policy_decisions` | `JSONB` | OPA policy decisions |
| `approval_ids` | `JSONB` | Required approvals |
| `execution` | `JSONB` | Duration, status, errors |
| `record_hash` | `TEXT` | SHA-256 of entire record (tamper-evidence) |
| `signature` | `TEXT` | HMAC-SHA256 signature |
| `previous_record_hash` | `TEXT` | Chain to previous record |
| `chain_index` | `INTEGER` | Chain position |
| `created_at` | `TIMESTAMP` | Creation time |
| `created_by_system` | `TEXT` | System that created this |

### 6.4 TenantSettings

**Table:** `tenant_settings`
**File:** `src/reinvention_ai_tools/backend/data_models/tenant.py`

| Column | Type | Description |
|---|---|---|
| `tenant_id` | `TEXT (PK)` | Tenant identifier |
| `tool_allowlist` | `JSONB` | Tools allowed (empty = all) |
| `max_tokens_per_day` | `INTEGER` | Daily token budget |
| `max_artifacts_per_day` | `INTEGER` | Daily artifact limit |
| `max_exports_per_day` | `INTEGER` | Daily export limit |
| `export_settings` | `JSONB` | Export config (watermark, formats) |
| `kill_switch_enabled` | `BOOLEAN` | Emergency pause |
| `kill_switch_reason` | `TEXT` | Kill switch reason |
| `kill_switch_expires_at` | `TIMESTAMP` | Auto-disable time |

### 6.5 ToolsRegistry

**Table:** `tool_registry`
**File:** `src/reinvention_ai_tools/backend/data_models/admin.py`

Shared with MCP Server. See Section 5.2 for details. Composite PK: `(tool_id, version)`.

---

## 7. Pydantic Schemas (Request/Response)

### 7.1 Artifact Schemas

**File:** `src/reinvention_ai_tools/backend/schemas/artifact_schemas.py`

**Enums:**

```python
class ArtifactType(str, Enum):
    document = "document"
    manifest = "manifest"
    template_bundle = "template_bundle"
    dataset_snapshot = "dataset_snapshot"
    code_bundle = "code_bundle"
    structured_json = "structured_json"

class ClassificationLevel(str, Enum):
    Public = "Public"
    Internal = "Internal"
    Confidential = "Confidential"
    Restricted = "Restricted"

class ArtifactStatus(str, Enum):
    active = "active"
    deleted = "deleted"
    deprecated = "deprecated"

class SearchSortBy(str, Enum):
    relevance = "relevance"
    created_at_desc = "created_at_desc"
    created_at_asc = "created_at_asc"
    size_desc = "size_desc"
```

**Key Models:**

| Model | Purpose |
|---|---|
| `ArtifactMetadata` | title, description, format, created_by_tool, tool_version, run_id |
| `CreateArtifactRequest` | idempotency_key, tenant_id, artifact_type, metadata, classification, content_uri, lineage_record_id, tags |
| `ArtifactResponse` | Full artifact with computed fields |
| `CreateVersionRequest` | new_version, parent_version, content_uri, change_summary, lineage_record_id |
| `SearchRequest` | query, filters (type, classification, tags, dates), sort_by, limit, offset |
| `SearchResponse` | results, total_count, limit, offset, query_metadata |
| `SoftDeleteArtifactRequest` | deleted_by, deletion_reason |

### 7.2 Admin Schemas

**File:** `src/reinvention_ai_tools/backend/schemas/admin_schemas.py`

| Model | Purpose |
|---|---|
| `ToolRegistrationRequest` | tool_id, version, implementation_json, metadata, schemas |
| `ToolRegistrationResponse` | + registered_at, registered_by, status |
| `ToolSummary` | tool_id, latest_version, all_versions, status |
| `ToolListResponse` | tools[], total_count |
| `TenantSettingsResponse` | tenant_id, tool_allowlist, budgets, export_settings, kill_switch |
| `UpdateTenantSettingsRequest` | Partial update |
| `ToolBudgets` | max_tokens_per_day, max_artifacts_per_day, max_exports_per_day |
| `ExportSettings` | watermark_required, allowed_formats |
| `ToolInvokeRequest` | tool_id, version, payload, tenant_id, region, classification, artifact fields |
| `ToolInvokeResponse` | tool_id, version, response, artifact |
| `UpdateKillSwitchRequest` | enabled, reason, expires_at |
| `UsageStatisticsResponse` | invocations, artifacts, exports, tokens, storage |
| `UsageHistoryResponse` | metric, granularity, data_points[] |

---

## 8. Services Layer

### 8.1 ArtifactService

**File:** `src/reinvention_ai_tools/backend/services/artifact_service.py`

| Method | Description |
|---|---|
| `create_artifact(request, tenant_id, region)` | Create v1.0.0 artifact with idempotency |
| `create_artifact_version(artifact_id, request, tenant_id, region)` | Create subsequent version |
| `get_artifact(artifact_id, tenant_id, version)` | Get latest or specific version |
| `list_artifact_versions(artifact_id, tenant_id)` | Version history (newest first) |
| `search_artifacts(request, tenant_id)` | Full-text search |
| `soft_delete_artifact(artifact_id, tenant_id, request)` | Mark as deleted |

**Key Implementation Details:**

1. **Artifact ID Format:** `artifact://{tenant_id}/{artifact_type}/{slug}`
   - Slug = `{title_slug}-{sha256_suffix}` (deterministic from idempotency_key)
   
2. **Idempotency:** Redis key = `artifact:idempotency:{tenant_id}:{idempotency_key}`
   - Cache hit → return existing artifact (HTTP 200)
   - Cache miss → create new (HTTP 201)

3. **Storage Operations:** 
   - Copy temp file to versioned path: `{tenant}/{type}/{slug}/v{version}/{filename}`
   - Compute SHA-256 content hash
   - Delete temp file (best-effort)

4. **Transaction:**
   - Single DB transaction: LineageRecord → Artifact → ArtifactVersion
   - Backfill `artifact_id` on LineageRecord after insert

### 8.2 AdminService

**File:** `src/reinvention_ai_tools/backend/services/admin_service.py`

| Method | Description |
|---|---|
| `register_tool(request)` | Register tool in DB |
| `list_tools(tool_id, status)` | List with filtering & grouping |
| `get_tool_registration(tool_id, version)` | Get full schema |
| `deprecate_tool(tool_id, version, request)` | Mark deprecated |
| `retire_tool(tool_id, version, request)` | Mark retired |
| `get_tenant_settings(tenant_id)` | Get config |
| `update_tenant_settings(tenant_id, request)` | Update config |
| `update_kill_switch(tenant_id, request)` | Emergency pause |
| `get_tenant_usage(tenant_id)` | Usage stats (mock) |
| `get_tenant_usage_history(tenant_id)` | Usage history (mock) |
| `invoke_tool(request)` | Execute tool via MCP + persist artifact |
| `invoke_tool_api(request)` | HTTP wrapper for invoke_tool |

**MCP Integration in invoke_tool():**
```python
# Build MCP JSON-RPC request
mcp_payload = {
    "jsonrpc": "2.0",
    "method": "tools/call",
    "params": {
        "name": request.tool_id,
        "arguments": {
            "ctx": {
                "tenant_id": request.tenant_id,
                "region": request.region,
                "classification_context": request.classification,
                "idempotency_key": f"{request.tenant_id}-{uuid4()}",
                "params": request.payload,
            }
        }
    }
}

# Call MCP Server
response = httpx.post(f"{settings.MCP_URL}/mcp", json=mcp_payload)

# Extract tool result from JSON-RPC response
result = json.loads(response.json()["result"]["content"][0]["text"])

# If tool uploaded to MinIO, create artifact
if result.get("bucket") and result.get("key"):
    artifact = artifact_service.create_artifact(...)
```

### 8.3 AuthService

**File:** `src/reinvention_ai_tools/backend/services/auth_service.py`

| Dependency | Description |
|---|---|
| `get_current_tenant()` | FastAPI dependency → extracts tenant_id from JWT |
| `get_current_user()` | FastAPI dependency → returns full user context |

> **Note:** Currently uses `SecuritySpineClient().validate_token()` which is a TODO placeholder.

---

## 9. Database Operations

### 9.1 Database Configuration

**File:** `src/reinvention_ai_tools/backend/db_operations/database.py`

```python
# Async engine with asyncpg
engine = create_async_engine(DATABASE_URL, pool_size=DB_POOL_SIZE, max_overflow=DB_MAX_OVERFLOW)
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession)

async def get_db():
    """FastAPI dependency for database sessions."""
    async with AsyncSessionLocal() as session:
        yield session
```

### 9.2 Tool Registry DB Operations

**File:** `src/reinvention_ai_tools/backend/db_operations/tool_registry_db.py`

| Method | Description |
|---|---|
| `register_tool(tool_data)` | INSERT into tool_registry |
| `get_tool(tool_id, version)` | SELECT by composite key |
| `list_tools(tool_id, status)` | Filtered query |
| `update_tool_status(tool_id, version, status)` | Update lifecycle |
| `get_tenant_settings(tenant_id)` | Fetch tenant config |
| `upsert_tenant_settings(tenant_id, data)` | Insert or update |
| `update_kill_switch(tenant_id, enabled, reason, expires)` | Kill switch CRUD |

### 9.3 Auto-Table Creation

On startup, the backend creates all tables automatically:

```python
@app.on_event("startup")
async def on_startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
```

---

## 10. Security & Authentication

### 10.1 Current State

- **CORS:** All origins allowed (`["*"]`) — should be restricted in production
- **Auth:** `SecuritySpineClient` is a TODO placeholder
- **JWT:** Keycloak JWT validation planned (port from MCP server)
- **RLS:** PostgreSQL Row-Level Security designed but not yet enforced

### 10.2 Planned Auth Flow (ADR-005)

1. Extract JWT from `Authorization: Bearer <token>` header
2. Validate RS256 signature via Keycloak JWKS
3. Extract `tenant_id` from JWT claims (NEVER from query params)
4. Apply as FastAPI dependency: `Depends(get_current_tenant)`
5. Use tenant_id for all DB queries

### 10.3 Data Classification

| Level | Storage | Export Formats | Watermark |
|---|---|---|---|
| Public | Any region | All | No |
| Internal | Tenant region | All | No |
| Confidential | Tenant region (strict) | PDF, MD, JSON, YAML, ZIP | Mandatory |
| Restricted | Tenant region (pinned) | PDF only | Mandatory + enhanced |

---

## 11. Multi-Tenancy

### 11.1 Tenant Isolation

- Every artifact, version, and lineage record has a `tenant_id` column
- All queries filter by `tenant_id`
- Artifact IDs embed tenant: `artifact://{tenant_id}/{type}/{slug}`
- Redis keys include tenant: `artifact:idempotency:{tenant_id}:{key}`
- MinIO paths include tenant: `{tenant_id}/{type}/{slug}/v{version}/{filename}`

### 11.2 Tenant Settings

Each tenant has configurable:
- **Tool Allowlist:** Which tools are permitted (empty = all)
- **Budgets:** max_tokens_per_day, max_artifacts_per_day, max_exports_per_day
- **Export Settings:** Watermark requirements, allowed formats
- **Kill Switch:** Emergency pause for all tenant tools

### 11.3 Residency Enforcement (ADR-005)

- Artifacts must stay in the tenant's pinned region
- Cross-region transfers are blocked
- Supported regions configured via `SUPPORTED_REGIONS`
- Residency violations return `403 Forbidden`

---

## 12. Idempotency

### 12.1 How It Works

```
Request with idempotency_key
    → Redis GET "artifact:idempotency:{tenant_id}:{idempotency_key}"
    → Cache hit? → Return existing artifact (200 OK)
    → Cache miss? → Create new artifact → Cache result (TTL=3600s) → Return (201 Created)
```

### 12.2 Key Format

```
artifact:idempotency:{tenant_id}:{idempotency_key}
```

### 12.3 TTL

Configurable via `REDIS_IDEMPOTENCY_TTL` (default: 3600 seconds = 1 hour).

---

## 13. Artifact Lifecycle

```
Created (active) → Deprecated → Retired/Deleted
                                    ↓
                               Retention (7 years)
                                    ↓
                               Hard Delete (after retention)
```

### 13.1 States

| State | Description |
|---|---|
| `active` | Normal state, fully accessible |
| `deprecated` | Still accessible but flagged for phase-out |
| `deleted` | Soft-deleted, data retained for retention period |

### 13.2 Soft Delete (ADR-006)

- Marks artifact as `status='deleted'`
- Sets `deleted_at`, `deleted_by`, `deletion_reason`
- Data retained for 7 years minimum (compliance)
- Legal hold prevents deletion during litigation
- GDPR: Anonymize PII rather than delete when retention applies

---

## 14. Versioning (SemVer)

### 14.1 Format

`MAJOR.MINOR.PATCH` (e.g., `1.0.0`, `1.1.0`, `2.0.0`)

### 14.2 Rules

- First version is always `1.0.0`
- New version must be greater than parent
- Each version is immutable (new storage path)
- `artifacts` table points to latest version
- `artifact_versions` table stores full history

### 14.3 Storage Path

```
{tenant_id}/{artifact_type}/{artifact_slug}/v{version}/{filename}
```

Example:
```
acme-corp/document/rfp-summary-a1b2c3/v1.0.0/summary.pdf
acme-corp/document/rfp-summary-a1b2c3/v1.1.0/summary.pdf
```

---

## 15. Search & Discovery

### 15.1 Full-Text Search

Uses PostgreSQL's built-in full-text search:

```sql
-- Combines metadata title, description, and tags into a search vector
to_tsvector('english', metadata->>'title' || ' ' || metadata->>'description' || ' ' || array_to_string(tags, ' '))
```

### 15.2 Search Filters

| Filter | Type | Description |
|---|---|---|
| `artifact_type` | string | Filter by type enum |
| `classification` | string | Filter by classification level |
| `tags` | string[] | Overlap filter (PostgreSQL `&&` operator) |
| `created_after` | datetime | Created after this time |
| `created_before` | datetime | Created before this time |

### 15.3 Sort Options

| Sort | Description |
|---|---|
| `relevance` | PostgreSQL ts_rank (requires query text) |
| `created_at_desc` | Newest first |
| `created_at_asc` | Oldest first |
| `size_desc` | Largest first |

### 15.4 Pagination

- `limit`: Max results (default 50, max 100)
- `offset`: Skip N results
- `total_count`: Total matching results returned in response

---

## 16. Lineage & Provenance

### 16.1 Design (ADR-004)

- **Append-only:** INSERT-only, no UPDATE/DELETE
- **Tamper-evident:** SHA-256 content hash + HMAC-SHA256 signature
- **Chain integrity:** Each record references previous record hash

### 16.2 Creation Flow

During artifact creation:
1. Generate `lineage_record_id`
2. Insert LineageRecord (artifact_id nullable)
3. Insert Artifact + ArtifactVersion
4. Backfill `artifact_id` on LineageRecord
5. Commit transaction

### 16.3 Query Patterns

| Pattern | Endpoint | Description |
|---|---|---|
| Ancestry | `GET /v1/lineage/ancestry/{artifact_id}` | What inputs created this? |
| Derivations | `GET /v1/lineage/derivations/{artifact_id}` | What was derived from this? |
| Impact | `GET /v1/lineage/impact/{artifact_id}` | What breaks if deleted? |
| Integrity | `POST /v1/lineage/integrity/verify` | Verify tamper-evidence |

---

## 17. Tool Registration & Invocation

### 17.1 Registration Flow

```
POST /v1/admin/tools
  → AdminService.register_tool()
    → ToolRegistryDB.register_tool()
      → INSERT INTO tool_registry (tool_id, version, ...)
```

### 17.2 Tool Lifecycle

```
Active → Deprecated → Retired
```

| Action | Effect |
|---|---|
| Deprecate | Tool still callable but flagged in listings |
| Retire | Tool removed from active registry |

### 17.3 Invocation Flow (Admin API → MCP → Backend)

```
POST /v1/admin/tools/invoke
  → AdminService.invoke_tool()
    → Build JSON-RPC payload
    → POST {MCP_URL}/mcp (tools/call)
    → MCP executes tool → returns ToolResult
    → Extract bucket/key from result
    → ArtifactService.create_artifact()
    → Return combined response
```

---

## 18. Export & Watermarking

### 18.1 Current Status: TODO

Export and watermarking modules are placeholder:
- `src/reinvention_ai_tools/backend/export/formatters/` — CSV, JSON, PDF, Markdown, YAML, ZIP formatters
- `src/reinvention_ai_tools/backend/export/watermarking/` — Watermark service

### 18.2 Planned Flow (ADR-003)

1. User requests export: `POST /v1/artifacts/{id}:export`
2. Validate classification allows requested format
3. OPA policy evaluation (watermark required?)
4. Background worker converts format
5. Apply watermark for Confidential/Restricted
6. Upload to S3, generate signed URL (24h expiry)
7. Return download link

---

## 19. Integration Points

| Integration | Client | Status |
|---|---|---|
| MCP Server | `httpx.post(MCP_URL/mcp)` | ✅ Implemented |
| Security Spine | `SecuritySpineClient` | ❌ TODO |
| Hub | `HubClient` | ❌ TODO |
| Marketplace | `MarketplaceClient` | ❌ TODO |
| Connectors | `ConnectorsClient` | ❌ TODO |
| Kafka Events | `KafkaService` | ❌ TODO |

---

## 20. Error Handling

### 20.1 Exception Types

| Exception | HTTP Status | Description |
|---|---|---|
| `ResidencyViolation` | 403 | Artifact region doesn't match tenant |
| `TenantNotFound` | 404 | Tenant ID doesn't exist |
| `InvalidArtifactType` | 400 | Unsupported artifact type |
| Generic `HTTPException` | Various | Standard FastAPI errors |

### 20.2 Error Response Format

```json
{
  "detail": "Residency violation: tenant acme-corp requires us-east-1, got eu-west-1"
}
```

---

## 21. Docker Deployment

### 21.1 Docker Compose

```yaml
api:
  build:
    context: .
    dockerfile: docker/Dockerfile.api
  ports:
    - '8000:8000'
  environment:
    - DATABASE_URL=postgresql://reinvention_ai:reinvention_ai@db:5432/reinvention_ai
    - REDIS_URL=redis://redis:6379/0
    - MINIO_ENDPOINT=minio:9000
    - MCP_URL=http://mcp-server:8025
  depends_on:
    - db
    - redis
```

### 21.2 Dependencies

```
db (PostgreSQL 16) → port 6025 (mapped from 5432)
redis (Redis 7)    → port 6379
minio              → port 9000 (API), 9001 (console)
```

---

## 22. Implementation Status

| Component | Status | Notes |
|---|---|---|
| FastAPI server + CORS | ✅ Implemented | main.py |
| Artifact CRUD | ✅ Implemented | Full lifecycle |
| Artifact versioning | ✅ Implemented | SemVer + immutable storage |
| Artifact search (FTS) | ✅ Implemented | PostgreSQL full-text |
| Soft delete | ✅ Implemented | With retention |
| Tool registration | ✅ Implemented | CRUD + lifecycle |
| Tool invocation (via MCP) | ✅ Implemented | JSON-RPC proxy |
| Tenant settings | ✅ Implemented | Allowlist, budgets, kill switch |
| Idempotency (Redis) | ✅ Implemented | TTL-based |
| Lineage recording | ✅ Implemented | Router disabled |
| Lineage queries | ✅ Implemented | Router disabled |
| Auth (JWT/Keycloak) | ❌ TODO | Placeholder SecuritySpine |
| RLS (Row-Level Security) | ❌ TODO | Designed, not enforced |
| Export / watermarking | ❌ TODO | Placeholder modules |
| Kafka events | ❌ TODO | Placeholder |
| OPA policy evaluation | ❌ TODO | Placeholder |
| Security scanning | ❌ TODO | Placeholder |
| Diagnostic bundles | ✅ Implemented | Support tooling |
| Usage metrics | ✅ Implemented | Mock data |
