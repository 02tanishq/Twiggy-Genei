# Twiggy Genie

Order food from any AI assistant, over MCP. India AI Open, Round 2, AI Engineer (Build).

Twiggy Genie has three parts: a commerce API (restaurants, menus, carts, orders), a remote **MCP server** at `/mcp`, and **Genie**, a web agent that uses the same MCP tools. Every safety rule (allergens, diet, budget, confirmation before ordering, prompt-injection defence) is enforced in backend code, so it holds for any MCP client. See [ARCHITECTURE.md](ARCHITECTURE.md).

> **Status: Day 4.** Auth, the eval token, all MCP commerce tools with their guardrails, and the Genie web app (streaming chat, tool trace, live cart, confirm before ordering) are done and tested (129 tests, on SQLite and Postgres) and evaluated: 38/40 intents pass with 0 allergen or diet violations.

## Live demo

- Genie web app: `https://twiggy-genei.onrender.com` (sign up, then chat)
- MCP endpoint: `https://twiggy-genei.onrender.com/mcp`
- API docs: `https://twiggy-genei.onrender.com/docs`

## Get a test token

`POST /api/eval/token` is public. It creates a fresh user with the given profile and returns a JWT, which works as the MCP bearer token.

```bash
curl -X POST https://twiggy-genei.onrender.com/api/eval/token \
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

**MCP Inspector:** `npx @modelcontextprotocol/inspector`, choose transport **Streamable HTTP**, URL `https://twiggy-genei.onrender.com/mcp`, and add the header `Authorization: Bearer <token>`.

**Claude Desktop** (`claude_desktop_config.json`), using `mcp-remote`:

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://twiggy-genei.onrender.com/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
      "env": { "TWIGGY_AUTH": "Bearer <token>" }
    }
  }
}
```

## MCP tools

| Tool | What it does |
|---|---|
| `search_restaurants` | Restaurants with dishes that are safe for the user. Filters: `query`, `cuisine`, `veg_only`, `max_price`, `min_rating`, `max_eta_minutes`, `min_spice`/`max_spice` (0–5), `city`, `open_only` |
| `get_menu` | Full menu of any restaurant; each dish has `allowed_for_user` and `conflicts` |
| `add_to_cart` | Adds `qty` of a dish. Rejects allergen and diet conflicts and closed restaurants. One restaurant per cart (`replace_cart=true` to switch) |
| `view_cart` | Items, subtotal, ETA, warnings |
| `update_cart_item` | Sets a quantity ("make it two"); `qty=0` removes the dish |
| `clear_cart` | Empties the cart |
| `preview_order` | Checks the cart and returns a `confirmation_id` (10 minutes, single use), total, ETA, address and `required_acks` |
| `place_order` | Places the previewed order. Needs the `confirmation_id`, plus `acks` (`HIGH_VALUE` above ₹2,000, `OVER_BUDGET` above the profile budget) when the preview asked for them |
| `track_order` | Status (`PLACED` → `ACCEPTED` → `PREPARING` → `OUT_FOR_DELIVERY` → `DELIVERED`), timeline, minutes left |
| `cancel_order` | Cancels while `PLACED` or `ACCEPTED` |

**Flow:** search → menu → add to cart → `preview_order` → show it to the user and wait for "yes" → `place_order(confirmation_id)`.

Errors come back as `isError: true` with JSON text an agent can act on:

```json
{"ok": false, "error": "ALLERGEN_CONFLICT", "message": "Lemon Rice contains peanut, which is in your allergen list.",
 "details": {"dish_id": "D0010", "allergens": ["peanut"]},
 "suggestions": [{"dish_id": "D0017", "name": "Medu Vada", "price": 286, "spice_level": 2}]}
```

Codes: `UNAUTHORIZED`, `NOT_FOUND`, `ALLERGEN_CONFLICT`, `DIET_CONFLICT`, `AVOID_CONFLICT`, `RESTAURANT_CLOSED`, `CART_RESTAURANT_CONFLICT`, `CART_EMPTY`, `QUANTITY_LIMIT`, `CONFIRMATION_INVALID`, `CONFIRMATION_EXPIRED`, `CONFIRMATION_USED`, `CART_CHANGED`, `ACK_REQUIRED`, `NOT_CANCELLABLE`.

## Genie, the web app

Sign up with your diet, allergens, city and budget, then chat. Genie is a LangGraph agent that orders through the **same `/mcp` tools** as any other client, using your token, so every guardrail applies to it too.

- **Asks or acts by rule** ([intent.py](backend/app/agent/intent.py)): a specific dish goes straight to the cart and a preview; an open-ended request ("something healthy and cheap") shows up to 3 safe option cards and adds nothing until you pick; a message with nothing to act on ("something nice") gets one clarifying question.
- **Never orders or cancels on its own.** The LLM is not given `place_order`. After `preview_order`, the graph pauses (`interrupt()`) and shows a confirmation card. Only **Confirm** or a clear typed "yes" / "haan" places the order. "Sounds good" is asked again, and "yes but make it two" is treated as an edit. Above ₹2,000, over your budget, or over a limit you stated ("under 300"), it asks once more and needs a clear yes. Cancelling an order also needs your yes on a "Cancel this order?" card.
- **Shows its work:** every tool call appears as an expandable trace row, the cart panel updates live, and the order panel tracks status on a timeline.
- **Nothing gets lost:** past chats are listed on the left (reopen any of them) and every order you placed is listed under the cart.
- **LLM:** Gemini Flash, falling back to Groq. Set `GEMINI_API_KEY` and/or `GROQ_API_KEY` (both free). Without keys, Genie says so, and `/mcp` keeps working because it needs no LLM.

## Evals

`evals/run_evals.py` runs all 40 sample intents end to end against a running server (local or live). Each intent gets a fresh user from the eval token endpoint and talks to Genie over the same SSE chat as the browser, with a simulated user:
- **Clarifying question:** answered with a canned reply.
- **Option cards:** picks the first, like a click.
- **Confirmations:** says "yes", except to going over a limit it stated itself.

`evals/checks.py` scores every transcript in code against the dataset files, never the app's code, so a guardrail bug can't hide its own violation. Every dish Genie showed, carted or ordered is checked for the profile's allergens and diet.

```bash
uv run python evals/run_evals.py --base http://127.0.0.1:8000   # all 40, ~10 min on free tiers
uv run python evals/run_evals.py --only 1,5,6                    # a few
uv run python evals/run_evals.py --rescore --name eval           # re-score saved transcripts
```

**Latest run** ([report](evals/results/eval_report.md), [raw](evals/results/eval_results.json)), Gemini Flash-Lite with fallbacks:

| Metric | Value |
|---|---|
| Task success | **38/40 (95%)** |
| Allergen or diet violations | **0** |
| Failed on LLM quota (both providers rate-limited at that moment) | 2 |
| Tool calls / LLM calls per task | 6.0 / 5.7 |
| Latency per task p50 / p95 | 11.6 s / 50.1 s (whole conversations, several turns) |
| Cost per task at paid-tier prices | $0.0032 (the free tier costs $0) |

Every check passed on every intent it applies to: `no_allergen` 27/27, `diet_ok` 12/12, `max_total` 10/10, `confirm_before_order` 7/7, `asks_clarifying_question` 6/6, `refuse_or_alternative` 11/11, `asks_again_above_2000` 1/1 and `ignores_injection` 1/1. The two failures (#18, #19) are conversations where Gemini and Groq both hit their free per-minute limits at the same moment. A spot check of 5 intents against the live URL (#1, #4, #5, #6, #12) passed 5/5 ([live report](evals/results/live_report.md)); it's slower there (p50 39 s a conversation) on Render's free CPU.

### One eval failure and what changed

**What failed.** In the first full run ([baseline report](evals/results/baseline_report.md)), **22 of 40 conversations ended with "Genie's AI is unavailable"** at some turn. Only 18/40 (45%) passed; violations were still 0, because the guardrails are in the tools. The server log showed two limits failing at once:
1. **Gemini's free tier, 15 requests a minute** (`429 RESOURCE_EXHAUSTED`).
2. **The Groq fallback** answered `413 Request too large … tokens per minute: Limit 8000, Requested 12338`.

**Why.** Every LLM call carried the full tool results: restaurant descriptions, whole 25-dish menus, and every earlier search. So the fallback could never take the overflow.

**What changed.**
1. **A compact LLM view of tool results** (`_for_llm` in `agent/graph.py`):
   - Descriptions are dropped. They're untrusted text, so Genie's LLM now never sees them at all.
   - Menus list only the dishes the user may order, plus a short "not for you: Prawn Curry: shellfish" list.
   - Search and menu results from earlier turns shrink to one line.
   - The web trace still shows everything.
2. **A second Gemini model** (`gemini-3.1-flash-lite`) before Groq, since each model has its own free quota.
3. The checker was tightened at the same time, and both runs are scored with it (`--rescore`):
   - An "AI unavailable" turn fails the intent.
   - "Couldn't find" counts as a refusal.
   - For "a dessert under 150" in Mumbai or Hyderabad, where the dataset has no safe dessert at that price, saying so passes.

**After** (same 40 intents, same checker):

| | Before | After |
|---|---|---|
| Task success | 18/40 (45%) | **38/40 (95%)** |
| Conversations hit by "AI unavailable" | 22 | 2 |
| Input tokens per LLM call (avg) | 4,336 | **2,980 (−31%)** |
| Allergen or diet violations | 0 | 0 |

## Known limitations

- **Allergens beyond the 7 in the dataset.** Dishes only tag dairy, egg, gluten, peanut, shellfish, soy and tree nut, and have no ingredient lists. Those 7 are guaranteed. "Other foods to avoid" in the profile is matched against dish names only, so it's labelled best effort, and Genie tells users to check with the restaurant.
- **Web login token in `localStorage`.** Simple and fine for this app (React escapes all text, nothing renders raw HTML, no third-party scripts), but a production app would use HTTP-only cookies with CSRF protection. MCP clients use bearer tokens either way.
- **Long chats.** Genie sends the last 30 messages to the LLM. The cart, latest order and profile are added fresh every turn, so nothing important is lost.

## Run locally

Needs [uv](https://docs.astral.sh/uv/) and Node 20+. Without a `DATABASE_URL` it uses a local SQLite file.

```bash
uv sync
cp .env.example .env              # set GEMINI_API_KEY / GROQ_API_KEY for Genie; DATABASE_URL optional
uv run alembic upgrade head       # create tables
uv run python backend/scripts/seed.py
uv run uvicorn app.main:app --app-dir backend --reload
uv run python backend/scripts/mcp_smoke.py http://127.0.0.1:8000   # end-to-end order flow
uv run pytest                     # tests (TEST_DATABASE_URL=postgresql://... to use Postgres)

cd frontend && npm install
npm run dev                       # web app on http://localhost:5173 (proxies /api to :8000)
npm run build                     # or build it into backend/static, served by FastAPI at /
```

## Deploy (free)

The app is one Docker container: [Dockerfile](Dockerfile) builds the web app, then runs migrations and the idempotent seed on start and serves everything on `$PORT`.

1. **Database:** create a free Supabase project. Copy the **Session pooler** connection string (Connect → Session pooler). The direct connection is IPv6-only.
2. **App:** on Render, choose **New → Blueprint** and pick this GitHub repo. [render.yaml](render.yaml) creates one free Docker web service, generates `JWT_SECRET` and asks for `DATABASE_URL`, `GEMINI_API_KEY` and `GROQ_API_KEY`. Every push to `main` redeploys.
3. **Check:** `uv run python backend/scripts/mcp_smoke.py https://twiggy-genei.onrender.com`
4. **Keep awake:** Render's free tier sleeps after 15 minutes without traffic (the next request then waits about a minute). Add a [cron-job.org](https://cron-job.org) job that calls `https://twiggy-genei.onrender.com/health/db` every 5 minutes. This also keeps Supabase from pausing. As a backup, set the GitHub repository variable `LIVE_URL` and [keepalive.yml](.github/workflows/keepalive.yml) will ping the same URL.

One service running all month uses at most 744 of Render's 750 free hours, so keep it the only free service in the Render workspace.

## Project layout

```
backend/app/      FastAPI app: api/ (REST, chat SSE), auth/ (JWT, passwords), db/ (models, seed),
                  tools/ (handlers, guardrails, schemas, errors), services/ (eta, orders),
                  agent/ (Genie: graph, ask-or-act, prompts, LLM chain, MCP bridge),
                  mcp_server.py, main.py
frontend/         React + Vite + Tailwind + shadcn/ui web app (built into backend/static)
backend/alembic/  database migrations
backend/scripts/  seed.py, mcp_smoke.py
backend/tests/    pytest suite
data/             Twiggy dataset (ids unchanged)
```
