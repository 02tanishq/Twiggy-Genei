"""End-to-end smoke test against a running server, using the official MCP client.

Usage: uv run python backend/scripts/mcp_smoke.py [BASE_URL]   (default http://127.0.0.1:8000)

1. POST /mcp without a token must return 401 (not a 307 redirect).
2. POST /api/eval/token with a profile that has no budget must return a token.
3. An MCP client with that bearer token initialises, lists tools and calls `ping`.
"""

import asyncio
import json
import sys
import urllib.error
import urllib.request

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


def _post(url: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url, json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, {}


async def main(base: str) -> None:
    status, _ = _post(f"{base}/mcp", {})
    assert status == 401, f"POST /mcp without token: expected 401, got {status}"
    print("ok  POST /mcp without token -> 401")

    status, body = _post(f"{base}/api/eval/token", {"diet": "veg", "city": "Pune"})
    assert status == 200 and body.get("token"), f"eval token failed: {status} {body}"
    print("ok  POST /api/eval/token (no budget) -> token")

    headers = {"Authorization": f"Bearer {body['token']}"}
    async with httpx2.AsyncClient(headers=headers, timeout=60) as http:
        async with streamable_http_client(f"{base}/mcp", http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = [t.name for t in (await session.list_tools()).tools]
                print(f"ok  MCP initialize + tools/list -> {tools}")
                result = await session.call_tool("ping", {})
                assert not result.is_error, result
                print(f"ok  tools/call ping -> {result.structured_content}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"))
