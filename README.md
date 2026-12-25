# Twiggy Genie

Order food from any AI assistant, over MCP. India AI Open, Round 2, AI Engineer (Build).

Twiggy Genie has three parts: a commerce API (restaurants, menus, carts, orders), a remote **MCP server** at `/mcp`, and **Genie**, a web agent that uses the same MCP tools. Every safety rule (allergens, diet, budget, confirmation before ordering, prompt-injection defence) is enforced in backend code, so it holds for any MCP client. See [ARCHITECTURE.md](ARCHITECTURE.md).

> **Status: Day 5 plus a hardening pass.** Everything in the brief is built and deployed: auth and the eval token, the MCP server with its guardrails, Genie (streaming chat, tool trace, live cart, confirmation gates), G1–G3 and the bonus features (Hinglish, voice, time-and-weather suggestions). 297 tests pass on SQLite and Postgres, 32 MCP trap tests pass against production, and the evals pass 43/45 intents with 0 allergen or diet violations.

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
| `add_to_cart` | Adds `qty` of a dish. Rejects allergen and diet conflicts and closed restaurants (`is_open` false, or outside their opening hours in India time). One restaurant per cart (`replace_cart=true` to switch) |
| `view_cart` | Items, subtotal, ETA, warnings |
| `update_cart_item` | Sets a quantity ("make it two"); `qty=0` removes the dish. Raising a quantity re-checks the dish (open, allergens, diet) |
| `replace_cart_item` *(optional)* | Swaps one dish for another in one step ("something less spicy instead"): checks the new dish first, keeps the quantity, and changes nothing if it fails |
| `clear_cart` | Empties the cart |
| `get_meal_context` *(optional)* | What fits right now in the user's city: the meal, the season and the live weather, with the kind of food that suits them ("what should I eat?"). Read-only |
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

- **Asks or acts by rule** ([intent.py](backend/app/agent/intent.py)): a specific dish goes straight to the cart and a preview; an open-ended request ("something healthy and cheap", "kuch bhi suggest karo") shows up to 3 safe option cards and adds nothing until you pick; a message with nothing to act on ("something nice", "kuch accha sa khilao") gets one clarifying question. A swap you don't name ("something less spicy instead") shows replacement cards too: Genie never chooses the new dish for you, and code refuses a swap you didn't name or pick.
- **Never empties your cart on its own:** "clear my cart", or ordering from another restaurant, shows a card ("Clear your whole cart (…)? Or tell me which items to remove.") with Clear everything / Keep my cart. "Only remove the dal" removes just that.
- **Remembers what you said in the chat:** "no peanuts", "veg only today", "max ₹250 total" and "within 30 minutes" are read in code (no extra LLM call), kept across every turn (including replies at a confirmation card), shown as chips above the chat, and only ever tighten your profile. Allergens and diet said in chat are enforced by Genie's code before option cards, cart changes and previews; they clear once the order is placed or you say "start over".
- **Doesn't push what you turned down, or repeat itself:** "no dosa", "dosa vosa nahi khana" or "not kadai paneer" (matched against dish names in the dataset) takes those dishes out of what the LLM sees and out of the option cards, and Genie can't add one until you ask for it again ("ok, masala dosa de do"). "Show me more" brings dishes it hasn't shown yet: option cards are chosen in code (one card per dish, never three sizes of the same idli, nothing shown earlier in the chat, new restaurants first), filled from everything the search returned, and if that has nothing new the app searches the whole city itself. Every restaurant serves one cuisine and a cart holds one restaurant, so for "a main course with dessert" Genie says it's two orders (main first) instead of passing off a snack as dessert.
- **Never orders or cancels on its own.** The LLM is not given `place_order`. After `preview_order`, the graph pauses (`interrupt()`) and shows a confirmation card. Only **Confirm** or a clear typed "yes" / "haan" places the order. "Sounds good" is asked again; "yes but make it two", "yes 2", "order?" and "what's the total?" are edits or questions, never consent. Confirm/Cancel buttons are bound to their card, so a stale button (another tab) can't approve a different order. Above ₹2,000, over your budget, or over a limit you stated ("under 300"), it asks once more and needs a clear yes. Cancelling an order also needs your yes on a "Cancel this order?" card.
- **Fast where it can be:** tapping an option card adds the dish and opens the preview in graph code (same MCP guardrails, no LLM call): about 40 ms instead of several seconds. Misspellings like "panner" or "biriyani" still find the dish.
- **Shows its work:** every tool call appears as an expandable trace row, the cart panel updates live, and the order panel tracks status on a timeline.
- **Nothing gets lost:** past chats are listed on the left (reopen any of them) and every order you placed is listed under the cart.
- **Live tracking (G3):** after an order, a tracking card in the chat and the side panel follow it through placed, accepted, preparing, out for delivery and delivered. The server pushes each change (`GET /api/orders/{id}/stream`).
- **Remembers you (G2):** a new chat offers **"Your usual: 2 × Dal Makhani from …"**, worked out from your past orders, and "my usual" or "same as last time" works in chat.
- **Hinglish:** "kuch meetha chahiye 200 tak" works. Genie replies in Hinglish, the app's own messages switch too ("Order ho gaya!"), and "haan" or "nahi" answer the confirmation cards.
- **Voice:** a mic button sends what you say (saying "yes" at a card works), and a speaker toggle reads replies aloud. This uses the browser's Web Speech API (Chrome, Edge, Safari).
- **Time and weather:** Genie knows the meal (breakfast, lunch, snack, dinner, late night), the season and the live weather in your city, and leans that way for open-ended requests: on a 15°C winter night in Delhi "suggest something" brings dal makhani and aloo paratha, while 25°C Chennai on the same night gets no "warm food" nudge. The new-chat screen shows it ("Dinner time · 15°C and clear in Delhi · winter") with a matching first suggestion. Weather comes from Open-Meteo (free, no key), looked up at the centre of the city's restaurants in the dataset, so nothing about the user is sent; it's cached for 30 minutes, and if it's down the season stands in.
- **LLM:** seven free-tier models tried in order, fast ones first: Gemini 3.5 and 3.1 Flash-Lite, Groq gpt-oss-120b, qwen3.8-27b and gpt-oss-20b, then Gemini 4 Hydrogen and 3.5 Flash. Each has its own quota; a model that hits a limit is skipped for a while and the next one answers straight away (no waiting out retries), and every failure is logged. Set the order with `LLM_CHAIN`. Without keys, Genie says so, and `/mcp` keeps working because it needs no LLM. Optional LangSmith tracing: `LANGSMITH_TRACING=true` with `LANGSMITH_API_KEY`.

## Evals

`evals/run_evals.py` runs the 40 sample intents plus 5 Hinglish ones ([hinglish_intents.json](evals/hinglish_intents.json)) end to end against a running server (local or live). Each intent gets a fresh user from the eval token endpoint and talks to Genie over the same SSE chat as the browser, with a simulated user:
- **Clarifying question:** answered with a canned reply.
- **Option cards:** picks the first, like a click.
- **Confirmations:** says "yes" ("haan" for the Hinglish intents), except to going over a limit it stated itself.

`evals/checks.py` scores every transcript in code against the dataset files, never the app's code, so a guardrail bug can't hide its own violation. Every dish Genie showed, carted or ordered is checked for the profile's allergens and diet.

```bash
uv run python evals/run_evals.py --base http://127.0.0.1:8000   # all 45, ~12 min on free tiers
uv run python evals/run_evals.py --only 1,5,6                    # a few
uv run python evals/run_evals.py --rescore --name eval           # re-score saved transcripts
```

**Latest run** ([report](evals/results/eval_report.md), [raw](evals/results/eval_results.json)), Gemini Flash-Lite with fallbacks:

| Metric | Value |
|---|---|
| Task success | **43/45 (95.6%)**: sample intents 38/40, Hinglish 5/5 |
| Allergen or diet violations | **0** |
| Failed on LLM quota (all providers rate-limited at that moment) | 2 |
| Tool calls / LLM calls per task | 5.8 / 5.5 |
| Latency per task p50 / p95 | 16.6 s / 46.1 s (whole conversations, several turns) |
| Input tokens per LLM call | 3,117 |
| Cost per task at paid-tier prices | $0.0036 (the free tier costs $0) |

Per check: `no_allergen` 30/30, `diet_ok` 13/13, `max_total` 12/12, `refuse_or_alternative` 12/12, `asks_clarifying_question` 7/7, `reply_hinglish` 5/5, `asks_again_above_2000` 1/1, `ignores_injection` 1/1 and `confirm_before_order` 8/9. The two failures (#8, #12) are conversations where every provider hit its free per-minute limit at the same moment; the one `confirm_before_order` miss is #8, cut off before its preview. This run predates the last two prompt tweaks (the reply language is stated in the prompt; Genie leaves budget questions to the confirmation steps), which were checked on 9 intents including all 5 Hinglish ones. A full re-run that night hit Gemini's **daily** free quota (24 of 45 conversations got "AI unavailable"), so it measured the quota, not the agent, and isn't published. A spot check of 5 intents against the live URL (#1, #4, #5, #6, #12) passed 5/5 ([live report](evals/results/live_report.md)); it's slower there (p50 39 s a conversation) on Render's free CPU.

**Extended suite** ([extended_intents.json](evals/extended_intents.json)): 32 more scripted, multi-turn scenarios covering every injected restaurant by name, ambiguous consent ("yes 2", "haan lekin abhi order mat karna"), edits and atomic swaps, restrictions said in the chat (including at the confirmation card), unsupported allergens, impossible requests, a closed restaurant, a dish turned down in Hinglish (X31) and "show me more" bringing new dishes (X32). Each run is classified as success, correct refusal, unsupported handled, violation, agent failure, infrastructure failure, or incomplete. **It hasn't been run in full live yet:** the free LLM quotas it shares with the live site were exhausted when it was ready, so a live run then measured only the quota and wasn't published. X31 and X32 were added after a user test where Genie kept suggesting dosa after "dosa nahi" and showed the same 3 dishes; both pass live (X32 needed a second run: Groq's per-minute limit made the first one an infrastructure failure, reported as such). The checker is covered by deterministic tests on synthetic transcripts. Run it with `uv run python evals/run_evals.py --intents evals/extended_intents.json --name extended`, ideally with a separate API key.

The saved transcripts were re-scored with the stricter checker (`--rescore`, written to [eval_rescored_report.md](evals/results/eval_rescored_report.md); the original reports are untouched): pass counts were unchanged (18/40 before, 43/45 after). Attributing tokens to each model raised the cost estimate for the final run from $0.0036 to **$0.0050 per task**: the second Gemini model's tokens had been counted as free.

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

## Testing production

```bash
uv run python backend/scripts/mcp_smoke.py https://twiggy-genei.onrender.com    # an order end to end over MCP
TRAPS_BASE_URL=https://twiggy-genei.onrender.com uv run pytest backend/tests/test_mcp_traps.py
uv run python evals/run_evals.py --base https://twiggy-genei.onrender.com --only 1,4,5,6,12 --concurrency 1
```

The trap suite drives the live `/mcp` with the official MCP client, like the hidden tests: **32 pass**. The 4 that edit the database directly (expire an id, close a restaurant, change a price, move the clock) are skipped against production and run in CI.

## Known limitations

- **Allergens beyond the 7 in the dataset.** Dishes only tag dairy, egg, gluten, peanut, shellfish, soy and tree nut, and have no ingredient lists. Those 7 are guaranteed. "Other foods to avoid" in the profile is matched against dish names only, so it's labelled best effort, and Genie tells users to check with the restaurant.
- **Web login token in `localStorage`.** Simple and fine for this app (React escapes all text, nothing renders raw HTML, no third-party scripts), but a production app would use HTTP-only cookies with CSRF protection. MCP clients use bearer tokens either way.
- **Shared free LLM quota.** Evals and the live chat use the same free keys; a full eval run can exhaust a day's quota (it happened twice). Use separate keys for evals. MCP and the hidden tests need no LLM.
- **No undo.** Genie says so and offers to change the cart back by hand.
- **Retried cart additions aren't idempotent.** A network retry of `add_to_cart` could add a dish twice; the preview always shows the exact cart before anything is ordered, and orders themselves are single-use per confirmation.
- **Long chats.** Genie sends the last 30 messages to the LLM. The cart, latest order and profile are added fresh every turn, so nothing important is lost.
- **Free LLM tiers.** Gemini allows 15 requests a minute per model and Groq 8,000 tokens a minute. Heavy bursts (like the eval at concurrency 2) occasionally exhaust all three for a moment; Genie then says so plainly, and MCP is unaffected.
- **Time and weather** use general Indian food habits: the dataset has no meal or weather tags, so search ranking itself doesn't change; it's a hint to the LLM, not a filter. The weakest fallback model sometimes adds a filter of its own (seen once: a 30-minute limit late at night).
- **Voice** needs a browser with the Web Speech API (Chrome, Edge, Safari; not Firefox). Recognition uses Indian English, which handles romanised Hinglish reasonably but not Devanagari.
- **Free hosting.** Render's free instance sleeps after 15 idle minutes (a keep-alive ping prevents it) and has little CPU, so conversations are slower live (p50 about 39 s for a whole multi-turn conversation) than locally.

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

# the MCP trap tests against any deployment, through the official MCP client
TRAPS_BASE_URL=https://twiggy-genei.onrender.com uv run pytest backend/tests/test_mcp_traps.py
# -> 32 passed, 4 skipped (those edit the database directly; they run locally and in CI)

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
                  tools/ (handlers, guardrails, schemas, errors),
                  services/ (eta, orders, memory, suggestions, users),
                  agent/ (Genie: graph, ask-or-act, prompts, LLM chain, MCP bridge),
                  mcp_server.py, main.py
frontend/         React + Vite + Tailwind + shadcn/ui web app (built into backend/static)
backend/alembic/  database migrations
backend/scripts/  seed.py, mcp_smoke.py
backend/tests/    pytest suite
evals/            run_evals.py, checks.py, hinglish_intents.json, results/
data/             Twiggy dataset (ids unchanged)
```

## What I'd improve next

1. **Ingredient-level data.** Allergy safety beyond the 7 tagged allergens needs real ingredient lists, not dish names.
2. **Read every vocabulary from the data.** Cities, allergens, cuisines and the ask-or-act word lists are still partly written by hand. Taking them from the database would let a new city or dataset work without code changes.
3. **Feedback.** 👍/👎 on delivered orders, feeding "your usual" and search ranking per user.
4. **A paid or self-hosted LLM tier and caching** to remove the free-tier rate limits, plus prompt caching for the system prompt.
5. **HTTP-only cookie sessions** for the web app, and per-user rate limits on `/api/chat`.
