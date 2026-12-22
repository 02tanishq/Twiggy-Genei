"""End-to-end smoke test against a running server, using the official MCP client.

Usage: uv run python backend/scripts/mcp_smoke.py [BASE_URL]   (default http://127.0.0.1:8000)

1. POST /mcp without a token must return 401 (not a 307 redirect).
2. POST /api/eval/token with a profile that has no budget must return a token.
3. An MCP client with that bearer token initialises, lists tools and calls `ping`.
4. A full order: search -> menu -> add -> "make it two" -> preview -> place without the id
   (must fail) -> place -> track -> cancel.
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
                await order_flow(session)


async def call(session: ClientSession, tool: str, ok: bool = True, **args) -> dict:
    result = await session.call_tool(tool, args)
    if ok:
        assert not result.is_error, f"{tool}: {result.content[0].text}"
        return result.structured_content
    assert result.is_error, f"{tool} should have failed"
    return json.loads(result.content[0].text)


async def order_flow(session: ClientSession) -> None:
    found = await call(session, "search_restaurants", query="biryani", limit=3)
    restaurant = found["restaurants"][0]
    print(f"ok  search_restaurants -> {found['count']} results, top {restaurant['name']}")
    menu = await call(session, "get_menu", restaurant_id=restaurant["restaurant_id"])
    dish = next(d for d in menu["dishes"] if d["allowed_for_user"])
    await call(session, "add_to_cart", dish_id=dish["dish_id"])
    cart = await call(session, "update_cart_item", dish_id=dish["dish_id"], qty=2)
    print(f"ok  add_to_cart + update_cart_item -> 2 x {dish['name']} = Rs {cart['subtotal']}")
    preview = await call(session, "preview_order")
    print(f"ok  preview_order -> total Rs {preview['total']}, eta {preview['eta_minutes']} min")
    err = await call(session, "place_order", ok=False, confirmation_id="not-a-real-id")
    assert err["error"] == "CONFIRMATION_INVALID", err
    print("ok  place_order with a fake id -> CONFIRMATION_INVALID")
    placed = await call(session, "place_order", confirmation_id=preview["confirmation_id"])
    print(f"ok  place_order -> {placed['status']} {placed['order_id']}")
    tracked = await call(session, "track_order", order_id=placed["order_id"])
    print(f"ok  track_order -> {tracked['status']}, {tracked['eta_remaining_minutes']} min left")
    cancelled = await call(session, "cancel_order", order_id=placed["order_id"])
    print(f"ok  cancel_order -> {cancelled['status']}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"))
