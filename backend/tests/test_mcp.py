"""MCP endpoint: auth gate and a raw JSON-RPC tool call (stateless, JSON responses)."""

from tests.conftest import auth

MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-06-18",
}


def rpc(client, token, method, params=None, id_=1):
    headers = {**MCP_HEADERS, **(auth(token) if token else {})}
    body = {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}
    return client.post("/mcp", headers=headers, json=body, follow_redirects=False)


def eval_token(client, **profile):
    return client.post("/api/eval/token", json={"diet": "veg", "city": "Pune", **profile}).json()[
        "token"
    ]


def test_mcp_without_token_is_401_not_redirect(client):
    r = rpc(client, None, "tools/list")
    assert r.status_code == 401
    assert r.json()["error"] == "UNAUTHORIZED"
    assert "Bearer" in r.headers["www-authenticate"]


def test_mcp_with_bad_token_is_401(client):
    assert rpc(client, "nope", "tools/list").status_code == 401


def test_mcp_ping_returns_token_user(client):
    token = eval_token(client, allergens=["peanut"], city="Chennai", budget=300)
    r = rpc(client, token, "tools/call", {"name": "ping", "arguments": {}})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data["message"] == "pong"
    assert (data["city"], data["allergens"], data["default_budget"]) == ("Chennai", ["peanut"], 300)


def test_mcp_tools_list(client):
    r = rpc(client, eval_token(client), "tools/list")
    names = [t["name"] for t in r.json()["result"]["tools"]]
    assert "ping" in names
