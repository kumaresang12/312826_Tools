import json
import os
from typing import Any, Iterable

import openai
from dotenv import load_dotenv

load_dotenv()

MODEL_NAME = os.getenv("LITELLM_MODEL", "gpt-5.1-chat")
MCP_SERVER_URL = os.getenv("LITELLM_MCP_SERVER_URL", "litellm_proxy")


def get_required_env(name: str) -> str:
    """Return a required environment variable value or fail fast with a clear message."""
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def extract_mcp_call_results(node: Any) -> list[Any]:
    """Return all mcp_call_results values found recursively in a nested object."""
    results = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if "mcp_call_results" in value:
                results.append(value["mcp_call_results"])
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(node)
    return results


def print_mcp_results(response: Iterable[Any]) -> None:
    """Read the streaming response and print extracted MCP tool call results as JSON."""
    all_chunks = []
    for chunk in response:
        # Keep raw streamed chunk content so we can parse tool output fields after streaming completes.
        all_chunks.append(chunk.model_dump(exclude_none=True))

    mcp_results = extract_mcp_call_results(all_chunks)
    print(json.dumps(mcp_results, indent=2, ensure_ascii=False))


def call_client(client: openai.OpenAI, query: str, extra_headers: dict[str, str]) -> Any:
    """Send one MCP-enabled chat completion request with dynamic per-call headers."""
    return client.chat.completions.create(
        model=MODEL_NAME,
        messages=[
            {
                "role": "user",
                "content": query,
            }
        ],
        tools=[
            {
                "type": "mcp",
                "server_label": "litellm",
                "server_url": MCP_SERVER_URL,
                "require_approval": "never",
            }
        ],
        extra_headers=extra_headers,
        stream=True,
        tool_choice="required",
    )


def main() -> None:
    """Run two MCP tool calls and pass auth values via per-request headers only."""
    client = openai.OpenAI(
        api_key=get_required_env("LITELLM_API_KEY"),
        base_url=get_required_env("LITELLM_BASE_URL"),
    )

    scenarios = [
        {
            "title": "Response for github tools test:",
            "query": "list files on <github_user>/<repo_name> using github tools",
            "headers": {
                "x-mcp-github-authorization": get_required_env("GITHUB_TOKEN"),
            },
        },
        {
            "title": "Response for workbenches test:",
            "query": "list all the workbenches",
            "headers": {
                "x-mcp-art_mcp-x-authorization": get_required_env("ART_MCP_HEADER"),
            },
        },
    ]

    for scenario in scenarios:
        print(scenario["title"])
        response = call_client(client, scenario["query"], scenario["headers"])
        # Do not print request headers because they contain secrets.
        print_mcp_results(response)


if __name__ == "__main__":
    main()