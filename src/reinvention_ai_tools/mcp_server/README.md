# MCP (Model Context Protocol) Server

This folder contains the Reinvention.AI Tools MCP server: a FastMCP-backed
implementation that exposes the tool registry over **stdio** (default) or
**HTTP**.

## Layout

The MCP server is self-contained for a separate Docker image (FastAPI and MCP
run in different containers).

| Path          | Role                                                                                                  |
| ------------- | ----------------------------------------------------------------------------------------------------- |
| `server.py`   | FastMCP server wiring, registry registration, HTTP routes                                             |
| `__main__.py` | Entrypoint for `python -m reinvention_ai_tools.mcp_server` (stdio vs HTTP)                            |
| `handlers/`   | Tool execution (e.g. `ToolExecutor` in `tool_handler.py`)                                             |
| `registry/`   | Tool definition, registry, and types (`tool.py`, `tool_registry.py`, `types.py`)                      |
| `tools/`      | Standard tool abstractions (`standard.py`: `ExecutionContext`, `ToolBase`, `ToolResult`)              |
| `tools_jtbd/` | JTBD tools (e.g. `text_to_pptx`, `generate_summary`, `docx_to_txt`, `correlated_summary`)             |
| `schemas/`    | Schema loader and declarative YAML tool schemas (`schema_loader.py`, `*.input.yaml`, `*.output.yaml`) |

## Code integration summary

Imports and wiring are consistent across the MCP stack and tools:

| Component            | Imports / Integration                                                                                                                                                                                                    |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **server.py**        | `ToolExecutor`, `get_registry()`, `register_tools()`, `ToolCall` from `.handlers`, `.registry`; `ExecutionContext`, `ToolBase`, `ToolResult` from `.tools`. Registry is populated at import time via `register_tools()`. |
| **tool_registry.py** | `Tool` from `.tool`; provides `register_tools()` and registers tools from `mcp_server.tools_jtbd` (e.g. `text_to_pptx`).                                                                                                 |
| **tools_jtbd/**      | JTBD tools use `@tool` from `mcp_server.registry.tool` or extend `ToolBase` from `mcp_server.tools.standard`; storage via `reinvention_ai_tools.storage.minio_client`.                                                   |
| **schemas/**         | `schema_loader.load_schemas_from_folder(tool_id)` loads `*.input.yaml` / `*.output.yaml` from this folder (used by tools and optional DB backfill).                                                                      |

The execution path: **server** → **registry** → **executor** runs
`tool.execute(**arguments)` → **tools_jtbd** (e.g. text_to_pptx) →
**storage/minio_client** when MinIO is configured.

## How to run the MCP server

### 1. Stdio (default)

For clients that talk over stdin/stdout (e.g. MCP CLI, IDEs):

```bash
python -m reinvention_ai_tools.mcp_server
```

Or from code:

```python
from reinvention_ai_tools.mcp_server import run_server
run_server()
```

### 2. HTTP

For HTTP transport (e.g. browser, REST clients):

```bash
python -m reinvention_ai_tools.mcp_server --http
```

**Optional flags** (when using
`python -m reinvention_ai_tools.mcp_server --http`):

| Flag                    | Effect                              |
| ----------------------- | ----------------------------------- |
| `--http` or `--uvicorn` | Use HTTP instead of stdio           |
| `--port PORT`           | Listen port (default: `8025`)       |
| `--host HOST`           | Listen address (default: `0.0.0.0`) |

Examples:

```bash
# Default host 0.0.0.0, port 8025
python -m reinvention_ai_tools.mcp_server --http

# Custom port
python -m reinvention_ai_tools.mcp_server --http --port 9000

# Custom host
python -m reinvention_ai_tools.mcp_server --http --host 127.0.0.1 --port 8025

```

HTTP mode needs FastMCP:

```bash
pip install fastmcp
```

FastMCP HTTP uses the Streamable HTTP transport.

## Configuration and environment variables

### MCP server

The MCP server itself does **not** use the app `config.py` or `.env`. It is
driven by:

- **CLI flags** (see above), and
- **Environment variables** (when running in HTTP mode):

| Variable        | Purpose           | Default   |
| --------------- | ----------------- | --------- |
| `MCP_HTTP_HOST` | HTTP bind address | `0.0.0.0` |
| `MCP_HTTP_PORT` | HTTP listen port  | `8025`    |

CLI `--host` and `--port` override these. Example:

```bash
MCP_HTTP_PORT=9000 MCP_HTTP_HOST=127.0.0.1 python -m reinvention_ai_tools.mcp_server --http
```

### Where to set MinIO and bucket config (.env)

MinIO and bucket settings are read by `storage/minio_client.py`: it uses
`os.getenv()` first, with fallbacks from `reinvention_ai_tools.config.settings`
(which loads `.env` via pydantic-settings). The `text_to_pptx` and other JTBD
tools call `load_dotenv()` at import time, so any `.env` in the **process
working directory** is also loaded when the MCP server starts.

**Where to put `.env`**

- Use a `.env` file in the directory from which you run the MCP server (e.g.
  `packages/tools/` or the repo root when you run
  `python -m reinvention_ai_tools.mcp_server` or start the app from there).
- Ensure that directory is the current working directory when the process
  starts, so `load_dotenv()` finds the file.

**Variables used by `storage/minio_client.py` (and thus by `text_to_pptx` and
other tools when storing to MinIO)**

| Variable           | Purpose                    | Default / example                                         |
| ------------------ | -------------------------- | --------------------------------------------------------- |
| `MINIO_ACCESS_KEY` | MinIO access key           | Required for MinIO; no default                            |
| `MINIO_SECRET_KEY` | MinIO secret key           | Required for MinIO; no default                            |
| `MINIO_ENDPOINT`   | MinIO endpoint (host:port) | `localhost:9000`                                          |
| `MINIO_SECURE`     | Use HTTPS                  | `false`; use `true` or `1` for HTTPS                      |
| `MINIO_BUCKET`     | Bucket for artifacts       | Overrides default; if unset, see below                    |
| `S3_BUCKET`        | Alternative bucket name    | If both unset, default is `output-tools-jtbd-text-to-ppt` |

**Example `.env` snippet (MinIO and bucket)**

```env
# MinIO – required for artifact storage when using MinIO
MINIO_ACCESS_KEY=your_access_key
MINIO_SECRET_KEY=your_secret_key
MINIO_ENDPOINT=localhost:9000
MINIO_SECURE=false
MINIO_BUCKET=output-tools-jtbd-text-to-ppt
```

If `MINIO_ACCESS_KEY` and `MINIO_SECRET_KEY` are not set, `minio_client` does
not create a Minio client and uploads fail with “MinIO credentials not
configured”. The `text_to_pptx` tool can still write files to disk via
`PPTX_OUTPUT_DIR` when MinIO is not used.

### Other tool-level / JTBD environment variables

Individual tools (e.g. under `tools_jtbd/`) may use additional env vars. Those
are **not** part of the MCP server config:

| Variable            | Used by      | Purpose                                                                     |
| ------------------- | ------------ | --------------------------------------------------------------------------- |
| `PPTX_OUTPUT_DIR`   | text_to_pptx | Directory for filesystem output when MinIO is not used (default: `outputs`) |
| `GROQ_API_KEY`      | text_to_pptx | Groq API key for LLM-backed slide structure                                 |
| `OPENAI_API_KEY`    | text_to_pptx | OpenAI API key for LLM-backed slide structure                               |
| `ANTHROPIC_API_KEY` | text_to_pptx | Anthropic API key for LLM-backed slide structure                            |

Set these in the same `.env` (or in the process environment) when running tools
that depend on them.

### Main application config (not used by MCP)

The rest of the app (API, DB, Redis, Kafka, etc.) is configured via
`reinvention_ai_tools.config` and its `Settings`/`.env`. The MCP server core
does **not** import config; the tool storage layer (`storage/minio_client.py`)
**does** use `config.settings` as fallback for MinIO/bucket, and tools use env
vars (and `load_dotenv()` at import time).

---

## Cross-verification: `text_to_pptx` via MCP

The `text_to_pptx` tool lives in `mcp_server/tools_jtbd/text_to_pptx.py`, is
discoverable by the MCP registry, and is executable via both stdio and HTTP.
Declarative input and output schemas live in `mcp_server/schemas/` (e.g.
`tools.rfp.proposalPpt.input.yaml`, `tools.rfp.proposalPpt.output.yaml`).

### Execution path

1. **Registration**: On import, `mcp_server.server` calls `register_tools()`
   from `mcp_server.registry.tool_registry`, which imports and registers tools
   from `mcp_server.tools_jtbd`. The `@tool(name="tools.rfp.proposalPpt", ...)`
   decorator in `text_to_pptx.py` produces a `Tool` instance registered under
   that name. Manual registration allows dependency injection and governance
   checks before tools are exposed.

2. **List**: `list_tools` (stdio or HTTP) returns tools from the registry; the
   PPTX tool appears as `tools.rfp.proposalPpt` with its description and
   parameters (e.g. `text`, `text_file`, `filename`, `template_path`).

3. **Call**: A client sends
   `call_tool("tools.rfp.proposalPpt", arguments={...})`. The MCP server builds
   a `ToolCall`, the executor resolves the tool and runs
   `await tool.execute(**arguments)`.

4. **Result**: The tool returns a dict (e.g. `location`, `slides_created`,
   `filename`, or `error`); the server wraps it in MCP `TextContent` and returns
   it to the client.

### How to verify

- **Stdio**: Run `python -m reinvention_ai_tools.mcp_server` and, from an MCP
  client, call `list_tools` and confirm `tools.rfp.proposalPpt` is listed; then
  call
  `call_tool("tools.rfp.proposalPpt", {"text": "Hello world.", "filename": "test.pptx"})`
  and check the returned payload.

- **HTTP**: Run `python -m reinvention_ai_tools.mcp_server --http`, then:
  - `GET /api/tools` — response should include an object with
    `"tool_id": "tools.rfp.proposalPpt"`.
  - `POST /api/tools/tools.rfp.proposalPpt/execute` with body
    `{"arguments": {"text": "Hello world.", "filename": "test.pptx"}}` —
    response should include `success`, `result` (with `location` and
    `slides_created`), and `duration_ms`.

Ensure MinIO credentials or a writable `PPTX_OUTPUT_DIR` (or default `outputs`)
is available so the tool can persist the file. For LLM-backed structure, set one
of `GROQ_API_KEY`, `OPENAI_API_KEY`, or `ANTHROPIC_API_KEY`.

**Prod deployment**: `text_to_pptx` is structured for prod with structlog
(start/done and LLM fallback logs), env-driven output dir (`PPTX_OUTPUT_DIR`),
and explicit `Exception` handling (no bare `except`).

## HTTP endpoints (when run with `--http`)

| Endpoint                    | Method | Description                                  |
| --------------------------- | ------ | -------------------------------------------- |
| `/`                         | GET    | Service info, version, transport, links      |
| `/health`                   | GET    | Liveness/health                              |
| `/api/tools`                | GET    | List tools (name, description, tags, schema) |
| `/api/tools/{name}`         | GET    | Get one tool by name                         |
| `/api/tools/{name}/execute` | POST   | Execute tool; body `{"arguments": {...}}`    |

## Troubleshooting

- **Pydantic deprecation warnings (litellm)**  
  If you see
  `PydanticDeprecatedSince20: Support for class-based config is deprecated...`
  from `litellm`, they come from the litellm package and are suppressed at
  startup in `__main__.py`. They are harmless and are fixed in newer litellm
  releases.

- **`anyio.ClosedResourceError` in message router**  
  When using HTTP/streamable transport, you may see `Error in message router`
  with `anyio.ClosedResourceError`. This usually happens when the MCP client
  (e.g. Cursor or MCP Inspector) closes the connection or stream before the
  server finishes reading. The server continues running and tool calls can still
  succeed; you can ignore these log lines unless you see actual failed requests.

## Dependencies

- **Stdio**: `fastmcp` (FastMCP handles MCP protocol).
- **HTTP**: `fastmcp`.

Install from the package root, e.g.:

```bash
pip install -e ".[dev]"   # or project’s install command
```

Then run as above.
