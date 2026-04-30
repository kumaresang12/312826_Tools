# test_mcp MCP Client Usage

This folder contains a lightweight FastAPI MCP client that simulates the Canvas -> Tools MCP flow.

## 1) Install dependencies

From repository root:

```bash
cd <path-to-312826_Tools>
python -m venv .venv
source .venv/bin/activate
pip install -r test_mcp/requirements.txt
```

## 2) Configure environment values

Create `test_mcp/.env` with values for your environment:

```dotenv
KEYCLOAK_URL=<keycloak-url>
REALM=<keycloak-realm>
KEYCLOAK_CLIENT_ID=canvas-backend-core
KEYCLOAK_CLIENT_SECRET=<canvas-backend-core-client-secret>
TOOLS_AUDIENCE=tools-backend-core
TOOLS_MCP_URL=<tools-mcp-url>
MCP_CLIENT_AUTH_REQUIRED=true
```

Notes:
- `KEYCLOAK_URL` + `REALM` must match the incoming JWT `iss` realm.
- `TOOLS_AUDIENCE` must be the audience accepted by Tools MCP.

## 3) Start the MCP client server

From repository root:

```bash
cd <path-to-312826_Tools>
source .venv/bin/activate
uvicorn test_mcp.app:app --reload --port 8011
```

## 4) Health check

```bash
curl -i http://127.0.0.1:8011/health
```

Expected: HTTP 200 with `{"status":"ok"}`.

## 5) Invoke tool through MCP client

Use `test_mcp/sample_input.json` as body:

```bash
curl -X POST http://127.0.0.1:8011/invoke \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <bearer-token-from-canvas>" \
  --data @test_mcp/sample_input.json
```

## 6) Check output artifact URL

If response includes `artifact_refs`, open the generated presigned URL directly.

If you get `SignatureDoesNotMatch`:
- Ensure you copied the URL exactly (no trailing slash, quote, or backslash).
- Do not edit query parameters.
- Ensure URL host is the same host used when presigning.
