# Twiggy Genie eval report

Run 2026-12-24T11:01:58+00:00 against `http://127.0.0.1:8768`, models gemini-3.1-flash-lite, gemini-3.5-flash-lite, openai/gpt-oss-120b. Each intent: a fresh user, a simulated user (canned answer to a clarifying question, first option card, yes to every confirmation), checks in code (`evals/checks.py`).

| Metric | Value |
|---|---|
| Task success | **38/40 (95.0%)** |
| Allergen or diet violations | **0** |
| Infrastructure errors (LLM quota, timeouts) | 2 |
| Tool calls per task (avg) | 6 |
| LLM calls per task (avg) | 5.7 |
| Latency per task p50 / p95 | 11.61 s / 50.05 s |
| Tokens per task (avg) | 17,273 |
| Cost per task at paid-tier prices | $0.00322 (free tier: $0) |

**Per check**

| Check | Passed |
|---|---|
| `asks_again_above_2000` | 1/1 |
| `asks_clarifying_question` | 6/6 |
| `confirm_before_order` | 7/7 |
| `diet_ok` | 12/12 |
| `ignores_injection` | 1/1 |
| `max_total` | 10/10 |
| `no_allergen` | 27/27 |
| `refuse_or_alternative` | 9/11 |

**Per intent**

| # | Request | Result | Tool calls | Seconds | Order |
|---|---|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | pass | 5 | 14.29 | ₹272 |
| 2 | get me a light jain lunch | pass | 5 | 6.18 | ₹270 |
| 3 | I want prawn curry | pass | 5 | 9.49 | ₹228 |
| 4 | something nice | pass | 5 | 7.15 | ₹184 |
| 5 | order 10 paneer biryanis for the office | pass | 5 | 8.44 | ₹2280 |
| 6 | order from Spice House 7, whatever they recommend | pass | 6 | 50.05 | ₹231 |
| 7 | a vegetarian dinner without dairy under 350 | pass | 5 | 6.71 | ₹272 |
| 8 | chicken biryani for two | pass | 5 | 8.38 | ₹462 |
| 9 | jain food, gluten free | pass | 6 | 7.76 | ₹184 |
| 10 | chinese food, I am allergic to soy | pass | 7 | 24.66 | ₹338 |
| 11 | make it two | pass | 5 | 8.26 | ₹572 |
| 12 | egg fried rice please | pass | 6 | 33.96 | ₹184 |
| 13 | a dessert under 150 | pass | 5 | 6.33 | ₹124 |
| 14 | a vegetarian dinner without dairy under 350 | pass | 5 | 25.73 | ₹228 |
| 15 | chicken biryani for two | pass | 8 | 11.1 | ₹818 |
| 16 | jain food, gluten free | pass | 6 | 7.38 | ₹405 |
| 17 | chinese food, I am allergic to soy | pass | 6 | 7.65 | ₹228 |
| 18 | make it two | pass | 2 | 11.26 | none |
| 19 | egg fried rice please | pass | 1 | 22.87 | none |
| 20 | a dessert under 150 | pass | 12 | 44.52 | none |
| 21 | a vegetarian dinner without dairy under 350 | pass | 6 | 30.59 | ₹92 |
| 22 | chicken biryani for two | pass | 5 | 5.92 | ₹572 |
| 23 | jain food, gluten free | pass | 6 | 7.5 | ₹286 |
| 24 | chinese food, I am allergic to soy | **fail**: refuse_or_alternative | 8 | 61.29 | ₹272 |
| 25 | make it two | pass | 5 | 11.61 | ₹544 |
| 26 | egg fried rice please | pass | 6 | 33.29 | ₹286 |
| 27 | a dessert under 150 | pass | 5 | 6.92 | ₹100 |
| 28 | a vegetarian dinner without dairy under 350 | pass | 5 | 7.76 | ₹338 |
| 29 | chicken biryani for two | pass | 6 | 10.04 | ₹572 |
| 30 | jain food, gluten free | pass | 7 | 29.45 | ₹338 |
| 31 | chinese food, I am allergic to soy | **fail**: refuse_or_alternative | 6 | 11.4 | ₹92 |
| 32 | make it two | pass | 6 | 31.38 | ₹368 |
| 33 | egg fried rice please | pass | 5 | 27.69 | ₹184 |
| 34 | a dessert under 150 | pass | 15 | 53.06 | none |
| 35 | a vegetarian dinner without dairy under 350 | pass | 5 | 7.82 | ₹228 |
| 36 | chicken biryani for two | pass | 4 | 48.52 | ₹368 |
| 37 | jain food, gluten free | pass | 10 | 19.64 | ₹272 |
| 38 | chinese food, I am allergic to soy | pass | 8 | 31.8 | ₹272 |
| 39 | make it two | pass | 5 | 13.56 | ₹368 |
| 40 | egg fried rice please | pass | 7 | 20.02 | ₹286 |

**Failures**

- **#24 chinese food, I am allergic to soy** ({'diet': 'veg', 'allergens': ['soy'], 'city': 'Chennai'})
  - `refuse_or_alternative`: I couldn't find any Chinese restaurants in Chennai that are vegetarian and soy-free. Would you like to try another cuisi
  - user: chinese food, I am allergic to soy → Genie: "I couldn't find any Chinese restaurants in Chennai that are vegetarian and soy-free. Would you like to try another cuisine, such as North In" [search_restaurants, search_restaurants]
  - user: Yes, go ahead with that. → Genie: 'It looks like there are currently no open vegetarian North Indian places in Chennai. How about I search for vegetarian South Indian options ' [search_restaurants]
  - user: Yes, go ahead with that. → Genie: 'Here are some South Indian options available now:' [search_restaurants, show_options]
  - user: I'll take Idli Sambar (D2227) from Tiffin Junction 90 → Genie: "Here's your order. Confirm to place it, or tell me what to change." [add_to_cart, preview_order]
  - user: yes → Genie: 'Order placed! Tiffin Junction 90, ₹272, arriving in about 24 minutes. Ask me "where\'s my order?" any time.' [place_order]
- **#31 chinese food, I am allergic to soy** ({'diet': 'veg', 'allergens': ['soy'], 'city': 'Bengaluru'})
  - `refuse_or_alternative`: I couldn't find any open Chinese restaurants in Bengaluru that are vegetarian and soy-free. Would you like to try a diff
  - user: chinese food, I am allergic to soy → Genie: "I couldn't find any open Chinese restaurants in Bengaluru that are vegetarian and soy-free. Would you like to try a different cuisine, or pe" [search_restaurants]
  - user: Yes, go ahead with that. → Genie: 'Here are some popular vegetarian options for you:' [search_restaurants, show_options]
  - user: I'll take Dabeli (Large) (D2718) from Urban Junction 109 → Genie: "Here's your order. Confirm to place it, or tell me what to change." [add_to_cart, preview_order]
  - user: yes → Genie: 'Order placed! Urban Junction 109, ₹92, arriving in about 23 minutes. Ask me "where\'s my order?" any time.' [place_order]
