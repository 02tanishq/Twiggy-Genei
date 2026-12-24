"""Genie is just another MCP client: every action goes through our own /mcp endpoint with the
user's bearer token, so Genie gets exactly the same guardrails as Claude Desktop or the hidden
tests.

The calls stay inside the process (an ASGI transport, no network hop and no need to know our own
port). We use the official `mcp` client directly: langchain-mcp-adapters doesn't support mcp 2.x.
"""

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.types import ASGIApp

INTERNAL_URL = "http://genie.internal"

# place_order is never offered to the LLM: only the confirm gate (graph code) calls it, after
# the human said yes. ping is for humans testing a connection.
HIDDEN_FROM_LLM = {"place_order", "ping", "get_meal_context"}  # Genie has it in its prompt


@dataclass
class ToolResult:
    ok: bool
    data: dict  # the tool's structured output, or the structured error (error, message, ...)


@asynccontextmanager
async def mcp_session(app: ASGIApp, token: str):
    headers = {"Authorization": f"Bearer {token}"}
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(
        transport=transport, base_url=INTERNAL_URL, headers=headers, timeout=30
    ) as http:
        async with streamable_http_client(f"{INTERNAL_URL}/mcp", http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


async def call_tool(session: ClientSession, name: str, args: dict) -> ToolResult:
    result = await session.call_tool(name, args)
    if not result.is_error:
        return ToolResult(True, result.structured_content or {})
    text = result.content[0].text if result.content else ""
    try:
        return ToolResult(False, json.loads(text))
    except json.JSONDecodeError:  # argument validation errors are plain text
        return ToolResult(False, {"error": "INVALID_ARGUMENTS", "message": text})


def _strip_titles(schema):
    """Pydantic titles only cost tokens."""
    if isinstance(schema, dict):
        return {k: _strip_titles(v) for k, v in schema.items() if k != "title"}
    if isinstance(schema, list):
        return [_strip_titles(v) for v in schema]
    return schema


_specs: list[dict] | None = None


async def tool_specs(app: ASGIApp, token: str) -> list[dict]:
    """The MCP tools as OpenAI-style function specs (cached: they never change at runtime)."""
    global _specs
    if _specs is None:
        async with mcp_session(app, token) as session:
            tools = (await session.list_tools()).tools
        _specs = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": _strip_titles(t.input_schema),
                },
            }
            for t in tools
            if t.name not in HIDDEN_FROM_LLM
        ]
    return _specs
