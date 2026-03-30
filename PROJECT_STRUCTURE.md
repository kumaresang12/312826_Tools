# Tools Project Structure

This document describes the complete project structure for the Tools platform.

## Overview

The Tools project follows a similar structure to the Connectors project,
organized by:

- **API Endpoints**: FastAPI route handlers
- **Services**: Business logic layer
- **Data Models**: Pydantic models for API contracts
- **Database Operations**: Database access layer
- **MCP**: Model Context Protocol handlers and registry
- **Export**: Multi-format export system
- **Lineage**: Tamper-evident provenance system
- **Security**: Security scanning and policy enforcement
- **Integration**: External service clients

## Directory Structure

```
tools_source/
├── src/
│   ├── reinvention_ai_tools/       # Main package
│   │   ├── main.py                 # FastAPI app entry point
│   │   ├── config.py               # Configuration management
│   │   │
│   │   ├── backend/                # Backend components
│   │   │   ├── api_endpoints/      # API route handlers
│   │   │   ├── services/           # Business logic
│   │   │   ├── data_models/        # Pydantic models
│   │   │   ├── db_operations/      # Database access
│   │   │   ├── export/             # Export system
│   │   │   ├── lineage/            # Lineage system
│   │   │   ├── security/           # Security scanning
│   │   │   ├── integration/        # External service clients
│   │   │   └── schemas/            # JSON Schemas
│   │   │
│   │   ├── mcp_server/             # MCP Server implementation
│   │   │   ├── handlers/           # MCP Handlers
│   │   │   ├── registry/           # Tool registry
│   │   │   └── server.py           # MCP Server entry point
│   │   │
│   │   ├── storage/                # Storage utilities
│   │   ├── tools/                  # Standard tools
│   │   └── tools_jtbd/             # JTBD-specific tools
│   │
│   ├── verify_imports.py           # Import verification script
│   └── venv/                       # Virtual environment (local)
│
├── tests/                         # Test suite
├── docker/                        # Docker configurations (Dockerfile.api, Dockerfile.mcp)
├── k8s/                           # Kubernetes manifests
├── scripts/                       # Utility scripts (health checks, etc.)
├── docs/                          # Documentation
├── requirements.txt               # Main dependencies
├── docker-compose.yml             # Local deployment orchestration
└── alembic.ini                    # Database migration config
│
├── tests/                         # Test suite
│   ├── unit/                      # Unit tests
│   ├── integration/               # Integration tests
│   ├── e2e/                       # End-to-end tests
│   └── fixtures/                  # Test fixtures
│
├── docker/                        # Docker configs
├── k8s/                           # Kubernetes manifests
├── scripts/                        # Utility scripts
└── docs/                          # Documentation
```

## Key Components

### 1. API Endpoints

**Artifacts API** (`api_endpoints/artifacts/`)

- `POST /v1/artifacts` - Create artifact
- `GET /v1/artifacts/{artifact_id}` - Get artifact
- `GET /v1/artifacts` - List artifacts
- `POST /v1/artifacts/{artifact_id}:export` - Export artifact
- `POST /v1/artifacts/{artifact_id}/versions` - Create version
- `POST /v1/artifacts/search` - Advanced search

**Lineage API** (`api_endpoints/lineage/`)

- `POST /v1/lineage` - Create lineage record
- `GET /v1/lineage/{lineage_record_id}` - Get lineage record
- `GET /v1/lineage/ancestry/{artifact_id}` - Get ancestry graph
- `GET /v1/lineage/derivations/{artifact_id}` - Get derivations graph
- `GET /v1/lineage/impact/{artifact_id}` - Impact analysis
- `POST /v1/lineage/integrity/verify` - Verify integrity

**MCP API** (`api_endpoints/mcp/`)

- `POST /v1/mcp/tools:call` - Execute MCP tool
- `GET /v1/mcp/tools` - List tools
- `GET /v1/mcp/tools/{tool_id}` - Get tool info

**Admin API** (`api_endpoints/admin/`)

- `POST /v1/admin/tools` - Register tool
- `POST /v1/admin/tools/{tool_id}/versions/{version}:deprecate` - Deprecate tool
- `GET /v1/admin/tenants/{tenant_id}/toolsUsage` - Usage stats
- `POST /v1/admin/tenants/{tenant_id}/toolsSettings/killSwitch` - Kill switch

### 2. Services

**ArtifactService**: Manages artifact lifecycle, versioning, storage
**ExportService**: Multi-format export with policy gates **LineageService**:
Tamper-evident lineage recording and queries **ToolExecutionService**: MCP tool
execution with policy enforcement **SecurityService**: OPA policy evaluation,
security scanning

### 3. MCP Protocol

**Tool Registry**: Manages tool registration, versioning, SemVer resolution
**Tool Handler**: Executes MCP tools with schema validation **Schema Handler**:
Validates input/output schemas

### 4. Export System

**Formatters**: PDF, Markdown, JSON, YAML, CSV, ZIP **Watermarking**:
Classification-based watermarking **Policy Gates**: Format restrictions based on
classification

### 5. Lineage System

**Integrity Checker**: Daily integrity verification **Signature Service**:
HMAC-SHA256 signing for tamper-evidence **Graph Queries**: Ancestry,
derivations, impact analysis

## Implementation Patterns

Follow the Connectors project patterns:

1. **API Endpoints**: Thin layer, delegate to services
2. **Services**: Business logic, orchestration
3. **Data Models**: Pydantic models for validation
4. **DB Operations**: Database access abstraction
5. **Integration Clients**: External service clients

## Next Steps

1. Implement core services (artifact, lineage, tool execution)
2. Set up database models and migrations
3. Implement MCP protocol handlers
4. Build export formatters
5. Add security scanning integration
6. Write comprehensive tests

## References

- Connectors project: `/connectors_new/src/connectors/`
- Tools Product Summary: `TOOLS_PRODUCT_SUMMARY.md`
