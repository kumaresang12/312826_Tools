# Dynamic MCP Headers PoC

This PoC shows how to call MCP tools through a LiteLLM OpenAI-compatible endpoint while sending authorization values dynamically per request using `extra_headers`.

## What this demonstrates

- One shared OpenAI client configured only with LiteLLM endpoint and API key.
- No MCP auth headers baked into client initialization.
- Different MCP servers can receive different auth headers on each request.
- MCP tool outputs are extracted from streamed chunks (`mcp_call_results`) and printed as JSON.

## File

- `dynamic_headers.py`: End-to-end demo script.

## Security review summary

The script avoids hardcoded secrets and reads credentials from environment variables. The current version also includes basic hardening:

- Fails fast when required environment variables are missing.
- Avoids duplicate API requests (cost and exposure reduction).
- Does not log auth headers.
- Keeps sensitive values out of source code.

Before pushing to GitHub:

- Ensure `.env` is in `.gitignore`.
- Rotate any token that was ever accidentally committed.
- Use least-privilege tokens for each MCP server.

## Required environment variables

Create a local `.env` file (or export env vars in your shell):

```bash
LITELLM_API_KEY=...
LITELLM_BASE_URL=http://localhost:4000
LITELLM_MODEL=gpt-5.1-chat
LITELLM_MCP_SERVER_URL=litellm_proxy

GITHUB_TOKEN=...
ART_MCP_HEADER=...
```

Notes:

- `LITELLM_MODEL` and `LITELLM_MCP_SERVER_URL` are optional in code, but recommended to set explicitly.
- Keep values out of shell history where possible.

## How the flow works

1. Script loads environment variables.
2. It builds an OpenAI client with only LiteLLM credentials.
3. For each scenario, it sends:
	- `messages` with the prompt
	- `tools` containing an MCP server reference
	- `extra_headers` containing the scenario-specific auth header
4. Streamed chunks are collected and parsed for `mcp_call_results`.
5. Extracted tool outputs are printed as formatted JSON.

## Run

From repository root:

```bash
python poc/dynamic_headers_tool_call/dynamic_headers.py
```

## Local recreation with LiteLLM proxy and two MCP servers

The exact LiteLLM MCP registration shape depends on your LiteLLM version. Use this as a pattern and adapt to your proxy config schema.

1. Start two MCP servers (example names):
	- `github_mcp`
	- `art_mcp`
2. Register both in LiteLLM proxy config.
3. Start LiteLLM proxy and point `LITELLM_BASE_URL` to it.
4. Keep auth dynamic by passing headers only in each request.

Example conceptual request headers from this PoC:

- GitHub call: `x-mcp-github-authorization: <token>`
- ART call: `x-mcp-art_mcp-x-authorization: <token>`

This separation allows one process to route to multiple MCP servers securely without mutating shared client config.

## Troubleshooting

- `Missing required environment variable`: set the missing key in `.env` or shell.
- Empty `mcp_call_results`: verify MCP server registration and tool availability in LiteLLM.
- Auth failures from MCP server: confirm correct header name and token value for that server.
