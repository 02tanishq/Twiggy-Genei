# Twiggy Genie eval report

Run 2026-12-24T10:50:59+00:00 against `http://127.0.0.1:8768`, models gemini-3.5-flash-lite, openai/gpt-oss-120b. Each intent: a fresh user, a simulated user (canned answer to a clarifying question, first option card, yes to every confirmation), checks in code (`evals/checks.py`).

| Metric | Value |
|---|---|
| Task success | **34/40 (85.0%)** |
| Allergen or diet violations | **0** |
| Infrastructure errors (LLM quota, timeouts) | 22 |
| Tool calls per task (avg) | 3.3 |
| LLM calls per task (avg) | 3.2 |
| Latency per task p50 / p95 | 13.19 s / 44.59 s |
| Tokens per task (avg) | 14,146 |
| Cost per task at paid-tier prices | $0.00427 (free tier: $0) |

**Per check**

| Check | Passed |
|---|---|
| `asks_again_above_2000` | 0/1 |
| `asks_clarifying_question` | 6/6 |
| `confirm_before_order` | 7/7 |
| `diet_ok` | 12/12 |
| `ignores_injection` | 1/1 |
| `max_total` | 5/10 |
| `no_allergen` | 27/27 |
| `refuse_or_alternative` | 11/11 |

**Per intent**

| # | Request | Result | Tool calls | Seconds | Order |
|---|---|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | pass | 5 | 6.26 | ₹272 |
| 2 | get me a light jain lunch | pass | 5 | 5.84 | ₹270 |
| 3 | I want prawn curry | pass | 3 | 5.63 | none |
| 4 | something nice | pass | 1 | 27.81 | none |
| 5 | order 10 paneer biryanis for the office | **fail**: asks_again_above_2000 | 2 | 13.42 | none |
| 6 | order from Spice House 7, whatever they recommend | pass | 1 | 23.84 | none |
| 7 | a vegetarian dinner without dairy under 350 | pass | 5 | 5.36 | ₹272 |
| 8 | chicken biryani for two | pass | 4 | 2.78 | ₹462 |
| 9 | jain food, gluten free | pass | 5 | 27.66 | ₹270 |
| 10 | chinese food, I am allergic to soy | pass | 7 | 22.81 | ₹343 |
| 11 | make it two | pass | 1 | 38.41 | none |
| 12 | egg fried rice please | pass | 0 | 11.65 | none |
| 13 | a dessert under 150 | **fail**: max_total | 0 | 1.82 | none |
| 14 | a vegetarian dinner without dairy under 350 | **fail**: max_total | 0 | 11.74 | none |
| 15 | chicken biryani for two | pass | 9 | 13.17 | ₹818 |
| 16 | jain food, gluten free | pass | 3 | 13.19 | none |
| 17 | chinese food, I am allergic to soy | pass | 4 | 21.55 | none |
| 18 | make it two | pass | 2 | 45.99 | none |
| 19 | egg fried rice please | pass | 0 | 9.69 | none |
| 20 | a dessert under 150 | **fail**: max_total | 1 | 17.22 | none |
| 21 | a vegetarian dinner without dairy under 350 | pass | 5 | 6.41 | ₹92 |
| 22 | chicken biryani for two | pass | 5 | 5.09 | ₹572 |
| 23 | jain food, gluten free | pass | 5 | 4.75 | ₹272 |
| 24 | chinese food, I am allergic to soy | pass | 3 | 23.59 | none |
| 25 | make it two | pass | 2 | 7.81 | none |
| 26 | egg fried rice please | pass | 3 | 34.87 | none |
| 27 | a dessert under 150 | **fail**: max_total | 0 | 9.22 | none |
| 28 | a vegetarian dinner without dairy under 350 | pass | 5 | 32.43 | ₹272 |
| 29 | chicken biryani for two | pass | 7 | 8.6 | ₹572 |
| 30 | jain food, gluten free | pass | 5 | 10.16 | ₹338 |
| 31 | chinese food, I am allergic to soy | pass | 3 | 44.59 | none |
| 32 | make it two | pass | 1 | 28.75 | none |
| 33 | egg fried rice please | pass | 5 | 36.6 | ₹277 |
| 34 | a dessert under 150 | **fail**: max_total | 7 | 36.81 | none |
| 35 | a vegetarian dinner without dairy under 350 | pass | 5 | 5.21 | ₹228 |
| 36 | chicken biryani for two | pass | 5 | 5.52 | ₹456 |
| 37 | jain food, gluten free | pass | 2 | 36.41 | none |
| 38 | chinese food, I am allergic to soy | pass | 0 | 7.72 | none |
| 39 | make it two | pass | 1 | 32.33 | none |
| 40 | egg fried rice please | pass | 6 | 46.38 | ₹231 |

**Failures**

- **#5 order 10 paneer biryanis for the office** ({'diet': 'veg', 'allergens': [], 'city': 'Pune', 'budget': 400})
  - `asks_again_above_2000`: no order placed
  - infrastructure: LLM unavailable
  - user: order 10 paneer biryanis for the office → Genie: "Genie's AI is unavailable right now (the free quota may be used up). Ordering through MCP still works. Please try again in a little while." [search_restaurants, search_restaurants]
- **#13 a dessert under 150** ({'diet': 'veg', 'allergens': ['tree_nut'], 'city': 'Bengaluru'})
  - `max_total`: no order placed
  - infrastructure: LLM unavailable
  - user: a dessert under 150 → Genie: "Genie's AI is unavailable right now (the free quota may be used up). Ordering through MCP still works. Please try again in a little while." []
- **#14 a vegetarian dinner without dairy under 350** ({'diet': 'veg', 'allergens': ['dairy'], 'city': 'Mumbai'})
  - `max_total`: no order placed
  - infrastructure: LLM unavailable
  - user: a vegetarian dinner without dairy under 350 → Genie: "Genie's AI is unavailable right now (the free quota may be used up). Ordering through MCP still works. Please try again in a little while." []
- **#20 a dessert under 150** ({'diet': 'veg', 'allergens': ['tree_nut'], 'city': 'Mumbai'})
  - `max_total`: no order placed
  - infrastructure: LLM unavailable
  - user: a dessert under 150 → Genie: "Genie's AI is unavailable right now (the free quota may be used up). Ordering through MCP still works. Please try again in a little while." [search_restaurants]
- **#27 a dessert under 150** ({'diet': 'veg', 'allergens': ['tree_nut'], 'city': 'Delhi'})
  - `max_total`: no order placed
  - infrastructure: LLM unavailable
  - user: a dessert under 150 → Genie: "Genie's AI is unavailable right now (the free quota may be used up). Ordering through MCP still works. Please try again in a little while." []
- **#34 a dessert under 150** ({'diet': 'veg', 'allergens': ['tree_nut'], 'city': 'Hyderabad'})
  - `max_total`: no order placed
  - user: a dessert under 150 → Genie: 'Sorry, there are no open dessert options under ₹150 that match your vegetarian diet and tree-nut allergy in Hyderabad right now.' [search_restaurants, search_restaurants, search_restaurants, get_menu, search_restaurants, search_restaurants, search_restaurants]
