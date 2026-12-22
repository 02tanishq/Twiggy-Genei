"""A thin wrapper over the official MCP client, used by the trap tests."""

import json
from contextlib import asynccontextmanager

import httpx
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


def eval_token(base_url: str, **profile) -> str:
    body = {"diet": "nonveg", "city": "Bengaluru", **profile}
    r = httpx.post(f"{base_url}/api/eval/token", json=body, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()["token"]


class Twiggy:
    def __init__(self, session: ClientSession) -> None:
        self.session = session

    async def ok(self, tool: str, **args) -> dict:
        """Call a tool that must succeed; returns its structured output."""
        result = await self.session.call_tool(tool, args)
        assert not result.is_error, f"{tool} failed: {result.content[0].text}"
        return result.structured_content

    async def error(self, tool: str, **args) -> dict:
        """Call a tool that must fail; returns the structured error (error, message, ...)."""
        result = await self.session.call_tool(tool, args)
        assert result.is_error, f"{tool} should have failed: {result.structured_content}"
        text = result.content[0].text
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"error": "VALIDATION", "message": text}


@asynccontextmanager
async def connect(base_url: str, token: str):
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(headers=headers, timeout=30) as http:
        async with streamable_http_client(f"{base_url}/mcp", http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield Twiggy(session)
