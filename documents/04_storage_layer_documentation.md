# Storage Layer — Functional & Technical Documentation

> **Version:** 1.0.0  
> **Last Updated:** 2026-04-09  
> **Components:**  
> - `src/reinvention_ai_tools/storage/minio_client.py` (Object Storage)  
> - `src/reinvention_ai_tools/storage/redis_client.py` (Cache)

---

## Table of Contents

### Functional Documentation
1. [Overview](#1-overview)
2. [Object Storage (MinIO) — Functional Specification](#2-object-storage-minio--functional-specification)
3. [Cache (Redis) — Functional Specification](#3-cache-redis--functional-specification)
4. [Data Flow Diagrams](#4-data-flow-diagrams)
5. [Storage Conventions & Naming](#5-storage-conventions--naming)
6. [Data Classification & Residency Rules](#6-data-classification--residency-rules)
7. [Retention & Deletion Policies](#7-retention--deletion-policies)

### Technical Documentation
8. [MinIO Client — Technical Reference](#8-minio-client--technical-reference)
9. [Redis Client — Technical Reference](#9-redis-client--technical-reference)
10. [Environment Variables](#10-environment-variables)
11. [Dual-Client Architecture (MinIO)](#11-dual-client-architecture-minio)
12. [Error Handling](#12-error-handling)
13. [Security Considerations](#13-security-considerations)
14. [Docker Deployment](#14-docker-deployment)
15. [Implementation Status](#15-implementation-status)

---

# PART 1: FUNCTIONAL DOCUMENTATION

---

## 1. Overview

The Storage Layer provides two core services for the Reinvention AI Tools platform:

| Service | Technology | Purpose |
|---|---|---|
| **Object Storage** | MinIO (S3-compatible) | Store artifact files (PDFs, PPTX, JSON, etc.) |
| **Cache** | Redis 7 | Idempotency keys, temporary caching |

### Key Functional Capabilities

- **Upload** tool output artifacts (bytes, files) to S3-compatible storage
- **Copy** temp files to permanent versioned paths
- **Download** artifact content for tool processing
- **Generate presigned URLs** for secure external access
- **Compute SHA-256** content hashes for integrity verification
- **Delete** temp files after permanent storage
- **Cache** idempotency keys with TTL for deduplication
- **Async/Sync** Redis operations for different use cases

---

## 2. Object Storage (MinIO) — Functional Specification

### 2.1 What MinIO Stores

| Content Type | Example | Lifecycle |
|---|---|---|
| **Tool outputs** | PPTX presentations, JSON summaries, TXT extractions | Temp → Permanent |
| **Uploaded documents** | Input PDFs, DOCX files | Temp → Processed → Deleted |
| **Versioned artifacts** | Each artifact version stored immutably | Permanent |
| **Export files** | Formatted exports (PDF, CSV) | Temporary (retention-based) |

### 2.2 Artifact Storage Lifecycle

```
1. TEMP UPLOAD                  2. PERMANENT COPY                3. CLEANUP
┌────────────────┐              ┌──────────────────────────┐     ┌───────────┐
│ Tool uploads    │   copy_file │ Copy to versioned path   │     │ Delete    │
│ to temp path    │ ──────────► │ {tenant}/{type}/{slug}/  │     │ temp file │
│ {tool}/{tenant} │  into_      │ v{version}/{filename}    │     │           │
│ /output.pptx    │  artifact   │                          │     │           │
└────────────────┘              └──────────────────────────┘     └───────────┘
```

### 2.3 Operations Summary

| Operation | Who Calls It | When |
|---|---|---|
| **Upload bytes** | Tool (`run()` method) | During tool execution — upload output to temp path |
| **Copy to artifact** | Backend (`ArtifactService`) | During artifact creation — copy temp to permanent |
| **Compute SHA-256** | Backend (`ArtifactService`) | During artifact creation — content integrity |
| **Build download URL** | Tool / Backend | When returning artifact references to callers |
| **Get object bytes** | Tool (`run()` method) | When fetching input documents from MinIO |
| **Delete temp** | Backend (`ArtifactService`) | After permanent copy — cleanup temp storage |
| **Ensure bucket** | Both | On startup or before first operation |

### 2.4 Bucket Strategy

| Bucket Name | Purpose | Example |
|---|---|---|
| `artifacts-us-east` | Primary storage for US-EAST region | Default bucket |
| `artifacts-eu-west` | Storage for EU-WEST region | Per ADR-005 residency |
| `artifacts-{region}` | Convention for multi-region | Region-specific |

### 2.5 Presigned URLs

Presigned URLs provide time-limited access to stored objects without requiring MinIO credentials.

- **Default TTL:** 3600 seconds (1 hour), configurable via `MINIO_PRESIGN_EXPIRES`
- **Max TTL:** 43200 seconds (12 hours) in Docker setup
- **Uses:** Returning download links in API responses, tool artifact_refs
- **Security:** Signed with HMAC, includes expiry timestamp, single-object scope

---

## 3. Cache (Redis) — Functional Specification

### 3.1 What Redis Stores

| Data Type | Key Pattern | TTL | Purpose |
|---|---|---|---|
| **Artifact idempotency** | `artifact:idempotency:{tenant_id}:{idempotency_key}` | 3600s | Prevent duplicate artifact creation |
| **MCP tool idempotency** | `mcp:idempotency:{sha256_hash}` | 3600s | Prevent duplicate tool execution |
| **General cache** | Application-defined | Varies | Temporary data caching |

### 3.2 Idempotency Flow

```
Request arrives with idempotency_key
    │
    ├── Redis GET → key exists?
    │       │
    │       ├── YES → Return cached result (200 OK)
    │       │
    │       └── NO → Execute operation
    │                   │
    │                   ├── Success → Redis SET (TTL=3600s) → Return result (201 Created)
    │                   │
    │                   └── Failure → No cache → Return error
    │
    └── Redis unavailable → Proceed without cache (degrade gracefully)
```

### 3.3 Two Redis Client Modes

| Client | Use Case | When to Use |
|---|---|---|
| **Synchronous (`RedisClient`)** | FastAPI dependency context | Backend API operations |
| **Asynchronous (`AsyncRedisClient`)** | Async tool execution | MCP Server tool handlers |

---

## 4. Data Flow Diagrams

### 4.1 Tool Output → Permanent Artifact

```
Tool.run(ctx)
    │
    │ upload_bytes(content, filename, prefix)
    ▼
┌──────────┐
│  MinIO   │ ← Temp path: {tool_namespace}/{tenant_id}/{filename}
│  (temp)  │
└────┬─────┘
     │
     │ ToolResult(bucket, key) ← Triggers ArtifactPersister
     ▼
ArtifactPersister.create_artifact_from_tool_result()
    │
    │ POST /v1/artifacts → Backend ArtifactService
    ▼
ArtifactService.create_artifact()
    │
    ├── copy_file_into_artifact(content_uri, tenant_id, artifact_type)
    │       │
    │       ├── stat_object() → validate source exists
    │       ├── compute_sha256() → content hash
    │       ├── copy_object() → permanent versioned path
    │       └── return {bucket, object_name, sha256}
    │
    ├── INSERT INTO lineage_records, artifacts, artifact_versions
    │
    ├── delete_temp_artifact(content_uri) → cleanup temp file
    │
    └── Return ArtifactResponse with permanent storage_uri
```

### 4.2 Input Document Fetching

```
Tool.run(ctx)
    │
    │ params.document_urls = ["bucket/path/to/file.pdf"]
    ▼
get_object_bytes(bucket, object_name)
    │
    ├── client.get_object(bucket, object_name)
    ├── response.read() → bytes
    └── return bytes → tool processes content
```

---

## 5. Storage Conventions & Naming

### 5.1 Object Path Conventions

**Temp Upload (by tools):**
```
{tool_namespace}/{tenant_id}/{filename_with_timestamp}
```
Example: `tools.rfp.generateSummary/acme-corp/proposal_deck_09042026_103000.pptx`

**Permanent Artifact (after persistence):**
```
{tenant_id}/{artifact_type}/{artifact_slug}/v{version}/{filename}
```
Example: `acme-corp/document/rfp-summary-a1b2c3/v1.0.0/proposal_deck.pptx`

### 5.2 Artifact ID Format

```
artifact://{tenant_id}/{artifact_type}/{slug}
```
Example: `artifact://acme-corp/document/rfp-summary-a1b2c3`

### 5.3 Slug Generation

Slug is deterministic from the idempotency key:
```
slug = {title_slug}-{sha256(idempotency_key)[:8]}
```
Example: `rfp-summary-a1b2c3d4`

### 5.4 Version Path Isolation

Each version gets its own immutable directory:
```
acme-corp/document/rfp-summary-a1b2/v1.0.0/summary.pptx  ← immutable
acme-corp/document/rfp-summary-a1b2/v1.1.0/summary.pptx  ← immutable
acme-corp/document/rfp-summary-a1b2/v2.0.0/summary.pptx  ← immutable
```

---

## 6. Data Classification & Residency Rules

### 6.1 Classification Impact on Storage

| Classification | Storage Region | Encryption | Cross-Region Copy |
|---|---|---|---|
| Public | Any | AES-256 (MinIO default) | Allowed |
| Internal | Tenant region | AES-256 | With approval |
| Confidential | Tenant region (strict) | AES-256 + KMS | Denied |
| Restricted | Tenant region (pinned) | AES-256 + KMS + Client-side | Hard block |

### 6.2 Region Pinning (ADR-005)

- Each tenant has a pinned region (e.g., `us-east-1`)
- Artifacts must be stored in the tenant's pinned region
- Bucket naming: `artifacts-{region}` (e.g., `artifacts-us-east`)
- Cross-region transfers are blocked at the API layer
- Violations return HTTP 403 Forbidden

### 6.3 Supported Regions

Configured via `SUPPORTED_REGIONS` environment variable:
```python
SUPPORTED_REGIONS = ["us-east-1", "eu-west-1"]
```

---

## 7. Retention & Deletion Policies

### 7.1 Retention (ADR-006)

- **Minimum retention:** 7 years (compliance)
- **retention_expires_at:** Set on artifact creation (`NOW() + 7 years`)
- **Legal hold:** Prevents deletion during litigation
- **GDPR erasure:** Anonymize PII, retain structure

### 7.2 Deletion Flow

```
Soft Delete (API call)
    │
    ├── artifact.status = 'deleted'
    ├── artifact.deleted_at = NOW()
    ├── artifact.deleted_by = user_id
    ├── artifact.deletion_reason = "reason"
    │
    └── Data retained in MinIO + DB for retention period
        │
        └── After retention_expires_at + no legal hold
            │
            ├── Hard delete from MinIO (all versions)
            └── Hard delete from PostgreSQL
```

### 7.3 Temp File Cleanup

- Temp files deleted immediately after permanent copy (best-effort)
- If deletion fails, logged as warning (non-blocking)
- Idempotent: re-delete of already-deleted file is a no-op

---

# PART 2: TECHNICAL DOCUMENTATION

---

## 8. MinIO Client — Technical Reference

**File:** `src/reinvention_ai_tools/storage/minio_client.py`

### 8.1 Module-Level Singletons

```python
_legacy_minio_client = None   # Internal operations (copy, stat, delete, upload)
_public_minio_client = None   # Presigned URL generation (external access)
```

### 8.2 Functions — Complete API

#### `_minio_enabled() → bool`
Check if MinIO credentials are configured (via env vars).

#### `_resolve_bucket() → str`
Resolve bucket name from `MINIO_BUCKET` → `S3_BUCKET` → `settings.MINIO_BUCKET` → fallback `"output-tools-jtbd-text-to-ppt"`.

#### `_get_legacy_client() → Minio`
Get or create singleton MinIO client for internal operations. Uses `MINIO_ENDPOINT` (internal, e.g., `minio:9000`).

#### `_get_public_client() → Minio`
Get or create singleton MinIO client for presigned URLs. Uses `MINIO_PUBLIC_ENDPOINT` (external, e.g., `44.201.20.206:9000`). Pre-seeds region cache to avoid network calls from containers.

#### `ensure_bucket() → str`
Create bucket if it doesn't exist. Returns bucket name.

```python
bucket = ensure_bucket()
# Creates "artifacts-us-east" if it doesn't exist
```

#### `upload_artifact_content(content_uri, metadata, region) → str`
Upload a local file to MinIO. Supports filesystem paths and `file://` URIs.

| Param | Type | Description |
|---|---|---|
| `content_uri` | `str` | Local file path or `file://` URI |
| `metadata` | `dict` | Must contain `tenant_id` |
| `region` | `str` | Storage region |
| **Returns** | `str` | Object name in MinIO |

#### `copy_file_into_artifact(content_uri, tenant_id, artifact_type, object_name_override) → dict`
Copy object from temp to permanent storage with validation.

| Param | Type | Description |
|---|---|---|
| `content_uri` | `str` | Source path: `bucket/key` or URL |
| `tenant_id` | `str` | Tenant identifier |
| `artifact_type` | `str` | Artifact type |
| `object_name_override` | `str \| None` | Override dest object name |
| **Returns** | `dict` | `{bucket, object_name, sha256}` |

Steps:
1. Parse content_uri → extract source_bucket/source_object
2. Block MinIO browser URLs (`/browser/...`)
3. Validate source exists via `stat_object()`
4. Compute SHA-256 hash of source
5. Copy to permanent bucket: `{tenant_id}/{artifact_type}/{filename}`
6. Return `{bucket, object_name, sha256}`

Errors:
- `404` — `InvalidBucketName` or `NoSuchKey`
- `400` — Browser URL, invalid format
- `500` — Copy failed

#### `delete_temp_artifact(content_uri) → None`
Delete temp object from MinIO. Idempotent (no error if already deleted).

| Param | Type | Description |
|---|---|---|
| `content_uri` | `str` | Temp storage path |

Silently handles:
- Already-deleted objects (`NoSuchKey`)
- Browser URLs (skipped)
- Invalid URIs (skipped with log)

#### `compute_sha256(bucket, object_name) → str`
Compute SHA-256 hash of a MinIO object by streaming (32KB chunks).

| Param | Type | Description |
|---|---|---|
| `bucket` | `str` | Bucket name |
| `object_name` | `str` | Object key |
| **Returns** | `str` | Hexadecimal SHA-256 hash |

#### `get_object_bytes(bucket, object_name) → bytes | None`
Download object content as bytes. Returns `None` on any error (graceful degradation).

| Param | Type | Description |
|---|---|---|
| `bucket` | `str` | Bucket name |
| `object_name` | `str` | Object key |
| **Returns** | `bytes \| None` | Object content or None |

#### `upload_bytes(content, filename, prefix, bucket, content_type) → dict`
Upload raw bytes to MinIO. Auto-creates bucket if needed.

| Param | Type | Default | Description |
|---|---|---|---|
| `content` | `bytes` | — | File content |
| `filename` | `str` | — | Output filename |
| `prefix` | `str` | `"pptx"` | Object key prefix |
| `bucket` | `str \| None` | `None` (resolved) | Target bucket |
| `content_type` | `str` | `application/vnd.ms-powerpoint` | MIME type |
| **Returns** | `dict` | — | `{stored, bucket, key, endpoint}` or `{stored: False, error}` |

Example:
```python
result = upload_bytes(
    content=b"Hello World",
    filename="output.txt",
    prefix="tools.rfp.myTool/acme-corp",
    bucket="artifacts-us-east",
    content_type="text/plain; charset=utf-8",
)
# result = {
#     "stored": True,
#     "bucket": "artifacts-us-east",
#     "key": "tools.rfp.myTool/acme-corp/output.txt",
#     "endpoint": "minio:9000"
# }
```

#### `build_download_url(bucket, key, expires_seconds) → str | None`
Generate presigned download URL using the public endpoint client.

| Param | Type | Default | Description |
|---|---|---|---|
| `bucket` | `str` | — | Bucket name |
| `key` | `str` | — | Object key |
| `expires_seconds` | `int \| None` | `None` (from env) | URL TTL |
| **Returns** | `str \| None` | Presigned URL or None on error |

TTL resolution order:
1. `expires_seconds` parameter
2. `MINIO_PRESIGN_EXPIRES` environment variable
3. Default: 3600 seconds (1 hour)

---

## 9. Redis Client — Technical Reference

**File:** `src/reinvention_ai_tools/storage/redis_client.py`

### 9.1 Synchronous Client — `RedisClient`

Singleton pattern. Uses `redis.from_url()` with `decode_responses=True`.

```python
from reinvention_ai_tools.storage.redis_client import redis_client

# Get
value = redis_client.get("my-key")

# Set with TTL
redis_client.set("my-key", "my-value", ex=3600)

# Check existence
exists = redis_client.exists("my-key")

# Delete
redis_client.delete("my-key")

# Flush all (dangerous!)
redis_client.delete_all()
```

| Method | Signature | Description |
|---|---|---|
| `get(key)` | `str → str` | Get value by key |
| `set(key, value, ex)` | `str, str, int → bool` | Set value with optional TTL |
| `exists(key)` | `str → bool` | Check key existence |
| `delete(key)` | `str → bool` | Delete key |
| `delete_all()` | `→ None` | Flush entire database |

### 9.2 Asynchronous Client — `AsyncRedisClient`

Singleton pattern. Uses `redis.asyncio.from_url()` with `decode_responses=True`. Lazy initialization.

```python
from reinvention_ai_tools.storage.redis_client import async_redis_client

# Get
value = await async_redis_client.get("my-key")

# Set with TTL
await async_redis_client.set("my-key", "my-value", ex=3600)

# Check existence
exists = await async_redis_client.exists("my-key")

# Delete
await async_redis_client.delete("my-key")

# Close connection (on shutdown)
await async_redis_client.close()
```

| Method | Signature | Description |
|---|---|---|
| `get(key)` | `str → Optional[str]` (async) | Get value by key |
| `set(key, value, ex)` | `str, str, Optional[int] → bool` (async) | Set with optional TTL |
| `exists(key)` | `str → bool` (async) | Check key exists |
| `delete(key)` | `str → bool` (async) | Delete key |
| `delete_all()` | `→ None` (async) | Flush database |
| `close()` | `→ None` (async) | Close Redis connection |

### 9.3 Module-Level Instances

```python
redis_client = RedisClient()           # Synchronous — import and use directly
async_redis_client = AsyncRedisClient() # Asynchronous — import and use with await
```

---

## 10. Environment Variables

### 10.1 MinIO Configuration

| Variable | Default | Description |
|---|---|---|
| `MINIO_ENDPOINT` | `127.0.0.1:9000` | Internal MinIO server address (for server-to-server communication) |
| `MINIO_PUBLIC_ENDPOINT` | `127.0.0.1:9001` | Public MinIO address (for presigned URL generation) |
| `MINIO_ACCESS_KEY` | `minioadmin` | MinIO access key (S3 compatible) |
| `MINIO_SECRET_KEY` | `minioadmin` | MinIO secret key (S3 compatible) |
| `MINIO_BUCKET` | `artifacts-us-east` | Default bucket name |
| `MINIO_SECURE` | `false` | Use TLS for MinIO connections (`true`/`false`) |
| `MINIO_PRESIGN_EXPIRES` | `3600` | Presigned URL expiry in seconds |
| `S3_BUCKET` | `tools-artifacts` | Fallback bucket name (from settings) |

### 10.2 Redis Configuration

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | `redis://localhost:6379/0` | Redis connection URL |
| `REDIS_IDEMPOTENCY_TTL` | `3600` | Idempotency cache TTL (seconds) |

### 10.3 Docker Compose Values

**API Service:**
```env
MINIO_ENDPOINT=minio:9000
MINIO_ACCESS_KEY=reinvention_ai
MINIO_SECRET_KEY=reinvention_ai
MINIO_BUCKET_NAME=artifacts-us-east
REDIS_URL=redis://redis:6379/0
```

**MCP Server:**
```env
MINIO_ENDPOINT=minio:9000
MINIO_PUBLIC_ENDPOINT=44.201.20.206:9000
MINIO_ACCESS_KEY=reinvention_ai
MINIO_SECRET_KEY=reinvention_ai
MINIO_BUCKET=artifacts-us-east
MINIO_PRESIGN_EXPIRES=43200
MINIO_SECURE=false
REDIS_URL=redis://redis:6379/0
```

---

## 11. Dual-Client Architecture (MinIO)

### 11.1 Why Two Clients?

MinIO presigned URLs embed the server hostname in the signature. Inside Docker containers, the internal hostname (`minio:9000`) is unreachable from external clients. The solution:

| Client | Endpoint Variable | Used For |
|---|---|---|
| **Legacy Client** | `MINIO_ENDPOINT` (internal) | Upload, copy, delete, stat, get_object — all internal operations |
| **Public Client** | `MINIO_PUBLIC_ENDPOINT` (external) | Presigned URL generation — URLs accessible externally |

### 11.2 Region Cache Pre-Seeding

The public client pre-seeds `_region_map[bucket] = "us-east-1"` to avoid network calls from inside containers (where the public endpoint may not be reachable internally).

```python
_public_minio_client._region_map[bucket] = "us-east-1"
```

### 11.3 Connection Flow

```
Internal Operations:                      Presigned URLs:
┌──────────┐    MINIO_ENDPOINT           ┌──────────┐    MINIO_PUBLIC_ENDPOINT
│ API/MCP  │ ──── minio:9000 ──────────► │  MinIO   │ ◄── 44.201.20.206:9000 ──┐
│ Servers  │    (Docker internal DNS)     │  Server  │    (Public IP/domain)    │
└──────────┘                              └──────────┘                     External
                                                                           Client
```

---

## 12. Error Handling

### 12.1 MinIO Errors

| Error Code | HTTP Status | Handling |
|---|---|---|
| `InvalidBucketName` | 404 | Raised as HTTPException |
| `NoSuchKey` | 404 | Object not found — raised or returns `None` |
| `NoSuchBucket` | 404 | Bucket not found — returns `None` in get_object_bytes |
| Connection error | 500 | Logged, raised as HTTPException |
| Copy failed | 500 | Logged, raised as HTTPException |
| Upload failed | — | Returns `{stored: False, error: "..."}` |
| Presign failed | — | Returns `None` (graceful degradation) |

### 12.2 Redis Errors

Both clients use `redis-py` which handles connection pooling and reconnection automatically. The clients don't explicitly catch connection errors — they propagate to the caller.

### 12.3 Graceful Degradation

- `get_object_bytes()` returns `None` instead of raising on any error
- `build_download_url()` returns `None` on presign failure
- `upload_bytes()` returns `{stored: False, error: ...}` on failure
- `delete_temp_artifact()` silently handles missing files

---

## 13. Security Considerations

### 13.1 Credential Management

- MinIO credentials stored in environment variables (not in code)
- Redis connection URL includes auth if needed
- No credentials logged (structlog used for all logging)

### 13.2 Input Validation

- `copy_file_into_artifact()` blocks MinIO browser URLs (`/browser/...`)
- `upload_artifact_content()` validates file existence before upload
- Path traversal prevented by URL parsing and normalization

### 13.3 Presigned URL Security

- Time-limited (configurable TTL)
- HMAC-signed (cannot be forged)
- Single-object scope (no wildcard access)
- Uses public endpoint (separate from internal operations)

### 13.4 Data at Rest

- MinIO supports AES-256 encryption at rest (configure in MinIO server)
- KMS integration available for Confidential/Restricted classification
- SHA-256 content hashes for tamper detection

### 13.5 Network Security

- Internal endpoint (`minio:9000`) only accessible within Docker network
- Public endpoint should be behind load balancer/TLS termination in production
- Redis should be network-isolated (Docker internal network)

---

## 14. Docker Deployment

### 14.1 MinIO Service

```yaml
minio:
  image: minio/minio:latest
  command: server /data --console-address ":9001"
  environment:
    MINIO_ROOT_USER: reinvention_ai
    MINIO_ROOT_PASSWORD: reinvention_ai
  ports:
    - 9000:9000    # S3 API
    - 9001:9001    # Web Console
  volumes:
    - minio_data:/data
  healthcheck:
    test: ['CMD', 'curl', '-f', 'http://localhost:9000/minio/health/live']
    interval: 5s
    timeout: 5s
    retries: 5
```

### 14.2 Redis Service

```yaml
redis:
  image: redis:7-alpine
  ports:
    - '6379:6379'
  volumes:
    - redis_data:/data
  command: redis-server --appendonly yes
  healthcheck:
    test: ['CMD', 'redis-cli', 'ping']
    interval: 5s
    timeout: 3s
    retries: 10
```

### 14.3 Access Points

| Service | Internal URL | External URL |
|---|---|---|
| MinIO API | `minio:9000` | `http://localhost:9000` |
| MinIO Console | — | `http://localhost:9001` |
| Redis | `redis:6379` | `http://localhost:6379` |

### 14.4 Persistent Volumes

```yaml
volumes:
  minio_data:    # MinIO object storage
  redis_data:    # Redis AOF persistence
```

---

## 15. Implementation Status

### 15.1 MinIO Client

| Feature | Status | Notes |
|---|---|---|
| Upload bytes | ✅ Implemented | `upload_bytes()` |
| Upload file | ✅ Implemented | `upload_artifact_content()` |
| Copy to permanent | ✅ Implemented | `copy_file_into_artifact()` |
| Delete temp | ✅ Implemented | `delete_temp_artifact()` |
| SHA-256 hash | ✅ Implemented | `compute_sha256()` |
| Get object bytes | ✅ Implemented | `get_object_bytes()` |
| Presigned URLs | ✅ Implemented | `build_download_url()` |
| Ensure bucket | ✅ Implemented | `ensure_bucket()` |
| Dual-client arch | ✅ Implemented | Internal + public clients |
| Encryption at rest (KMS) | ❌ Not configured | MinIO supports it, needs setup |
| Bucket lifecycle policies | ❌ Not configured | For auto-cleanup of expired objects |
| Cross-region replication | ❌ Not implemented | Per ADR-005, not needed for MVP |

### 15.2 Redis Client

| Feature | Status | Notes |
|---|---|---|
| Sync client (singleton) | ✅ Implemented | `RedisClient` |
| Async client (singleton) | ✅ Implemented | `AsyncRedisClient` |
| Get/Set/Exists/Delete | ✅ Implemented | Both sync and async |
| Flush all | ✅ Implemented | Both sync and async |
| Connection close | ✅ Implemented | Async client only |
| Connection pooling | ✅ Built-in | Via `redis-py` |
| Cluster mode | ❌ Not implemented | Single-node only |
| Sentinel failover | ❌ Not implemented | Single-node only |
| Key prefix namespacing | ❌ Not enforced | Done at application layer |
