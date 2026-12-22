# Twiggy Genie

Order food from any AI assistant, over MCP. India AI Open, Round 2, AI Engineer (Build).

Twiggy Genie has three parts: a commerce API (restaurants, menus, carts, orders), a remote **MCP server** at `/mcp`, and **Genie**, a web agent that uses the same MCP tools. Every safety rule (allergens, diet, budget, confirmation before ordering, prompt-injection defence) is enforced in backend code, so it holds for any MCP client. See [ARCHITECTURE.md](ARCHITECTURE.md).

> **Status: Day 1.** Auth, profiles, the eval token, the seeded dataset and an authenticated MCP endpoint (`ping` tool) are done. The commerce tools come next.

## Live demo

- Base URL: `https://<your-app>.onrender.com`
- MCP endpoint: `https://<your-app>.onrender.com/mcp`
- API docs: `https://<your-app>.onrender.com/docs`

## Get a test token

`POST /api/eval/token` is public. It creates a fresh user with the given profile and returns a JWT, which works as the MCP bearer token.

```bash
curl -X POST https://<your-app>.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# -> {"token": "eyJhbGciOi..."}
```

| Field | Required | Values |
|---|---|---|
| `diet` | yes | `veg`, `jain`, `eggetarian`, `nonveg` |
| `city` | no (default `Bengaluru`) | `Bengaluru`, `Mumbai`, `Delhi`, `Hyderabad`, `Chennai`, `Pune` |
| `allergens` | no (default `[]`) | `dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`, `tree_nut` |
| `budget` | no (default `null` = no limit) | rupees |

The delivery address of a test user is the centre of its city. Tokens are valid for 7 days.

## Connect an MCP client

Every request to `/mcp` needs `Authorization: Bearer <token>`. Without it the server answers `401`.

**MCP Inspector:** `npx @modelcontextprotocol/inspector`, choose transport **Streamable HTTP**, URL `https://<your-app>.onrender.com/mcp`, and add the header `Authorization: Bearer <token>`.

**Claude Desktop** (`claude_desktop_config.json`), using `mcp-remote`:

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://<your-app>.onrender.com/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
      "env": { "TWIGGY_AUTH": "Bearer <token>" }
    }
  }
}
```

## Run locally

Needs [uv](https://docs.astral.sh/uv/). Without a `DATABASE_URL` it uses a local SQLite file.

```bash
uv sync
cp .env.example .env              # optional: set DATABASE_URL (Supabase) and JWT_SECRET
uv run alembic upgrade head       # create tables
uv run python backend/scripts/seed.py
uv run uvicorn app.main:app --app-dir backend --reload
uv run python backend/scripts/mcp_smoke.py http://127.0.0.1:8000   # end-to-end check
uv run pytest                     # tests
```

## Deploy (free)

The app is one Docker container: [Dockerfile](Dockerfile) runs migrations and the idempotent seed on start, then serves on `$PORT`.

1. **Database:** create a free Supabase project. Copy the **Session pooler** connection string (Connect → Session pooler). The direct connection is IPv6-only.
2. **App:** on Render, choose **New → Blueprint** and pick this GitHub repo. [render.yaml](render.yaml) creates one free Docker web service, generates `JWT_SECRET` and asks for `DATABASE_URL`. Every push to `main` redeploys.
3. **Check:** `uv run python backend/scripts/mcp_smoke.py https://<your-app>.onrender.com`
4. **Keep awake:** Render's free tier sleeps after 15 minutes without traffic (the next request then waits about a minute). Add a [cron-job.org](https://cron-job.org) job that calls `https://<your-app>.onrender.com/health/db` every 10 minutes. This also keeps Supabase from pausing. As a backup, set the GitHub repository variable `LIVE_URL` and [keepalive.yml](.github/workflows/keepalive.yml) will ping the same URL.

One service running all month uses at most 744 of Render's 750 free hours, so keep it the only free service in the Render workspace.

## Project layout

```
backend/app/      FastAPI app: api/ (REST), auth/ (JWT, passwords), db/ (models, seed),
                  tools/ (guardrails), mcp_server.py, main.py
backend/alembic/  database migrations
backend/scripts/  seed.py, mcp_smoke.py
backend/tests/    pytest suite
data/             Twiggy dataset (ids unchanged)
```
