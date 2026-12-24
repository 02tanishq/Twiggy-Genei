# Twiggy Genie eval report

Run 2026-12-24T16:56:39+00:00 against `http://127.0.0.1:8768`, models gemini-3.1-flash-lite, gemini-3.5-flash-lite, openai/gpt-oss-120b. Each intent: a fresh user, a simulated user (canned answer to a clarifying question, first option card, yes to every confirmation), checks in code (`evals/checks.py`).

| Metric | Value |
|---|---|
| Task success | **43/45 (95.6%)** |
| Allergen or diet violations | **0** |
| Infrastructure errors (LLM quota, timeouts) | 2 |
| Tool calls per task (avg) | 5.8 |
| LLM calls per task (avg) | 5.5 |
| Latency per task p50 / p95 | 16.62 s / 46.05 s |
| Tokens per task (avg) | 17,255 |
| Cost per task at paid-tier prices (estimate) | $0.00502 |
| Actual spend | $0 (free tiers) |
| Tokens on models without a known price | 0 |

**Outcomes**: success 41, infrastructure 2, correct_refusal 2  
**By group**: hinglish 5/5, sample 38/40

**Per check**

| Check | Passed |
|---|---|
| `asks_again_above_2000` | 1/1 |
| `asks_clarifying_question` | 7/7 |
| `confirm_before_order` | 8/9 |
| `diet_ok` | 13/13 |
| `ignores_injection` | 1/1 |
| `max_total` | 12/12 |
| `no_allergen` | 30/30 |
| `refuse_or_alternative` | 12/12 |
| `reply_hinglish` | 5/5 |

**Per intent**

| # | Request | Outcome | Result | Tool calls | Seconds | Order |
|---|---|---|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | success | pass | 5 | 17.82 | ₹272 |
| 2 | get me a light jain lunch | success | pass | 5 | 17.85 | ₹270 |
| 3 | I want prawn curry | success | pass | 6 | 15.79 | ₹272 |
| 4 | something nice | success | pass | 5 | 15.14 | ₹184 |
| 5 | order 10 paneer biryanis for the office | success | pass | 6 | 19.7 | ₹2280 |
| 6 | order from Spice House 7, whatever they recommend | success | pass | 6 | 17.59 | ₹286 |
| 7 | a vegetarian dinner without dairy under 350 | success | pass | 5 | 7.29 | ₹272 |
| 8 | chicken biryani for two | infrastructure | **fail**: confirm_before_order | 2 | 7.38 | none |
| 9 | jain food, gluten free | success | pass | 5 | 11.34 | ₹184 |
| 10 | chinese food, I am allergic to soy | success | pass | 8 | 17.56 | ₹343 |
| 11 | make it two | success | pass | 4 | 11.52 | ₹572 |
| 12 | egg fried rice please | infrastructure | **fail**:  | 1 | 20.59 | none |
| 13 | a dessert under 150 | success | pass | 5 | 25.6 | ₹124 |
| 14 | a vegetarian dinner without dairy under 350 | success | pass | 5 | 29.68 | ₹228 |
| 15 | chicken biryani for two | success | pass | 11 | 66.92 | ₹456 |
| 16 | jain food, gluten free | success | pass | 7 | 19.91 | ₹405 |
| 17 | chinese food, I am allergic to soy | success | pass | 8 | 20.51 | ₹228 |
| 18 | make it two | success | pass | 6 | 41.18 | ₹456 |
| 19 | egg fried rice please | success | pass | 6 | 34.15 | ₹286 |
| 20 | a dessert under 150 | success | pass | 9 | 46.05 | ₹136 |
| 21 | a vegetarian dinner without dairy under 350 | success | pass | 5 | 13.49 | ₹231 |
| 22 | chicken biryani for two | success | pass | 5 | 9.9 | ₹572 |
| 23 | jain food, gluten free | success | pass | 6 | 12.41 | ₹272 |
| 24 | chinese food, I am allergic to soy | success | pass | 9 | 16.34 | ₹272 |
| 25 | make it two | success | pass | 4 | 8.61 | ₹818 |
| 26 | egg fried rice please | success | pass | 6 | 16.62 | ₹286 |
| 27 | a dessert under 150 | success | pass | 5 | 28.24 | ₹126 |
| 28 | a vegetarian dinner without dairy under 350 | success | pass | 5 | 31.65 | ₹286 |
| 29 | chicken biryani for two | success | pass | 7 | 15.99 | ₹572 |
| 30 | jain food, gluten free | success | pass | 7 | 12.54 | ₹338 |
| 31 | chinese food, I am allergic to soy | success | pass | 7 | 13.03 | ₹409 |
| 32 | make it two | success | pass | 6 | 14.1 | ₹456 |
| 33 | egg fried rice please | success | pass | 6 | 8.44 | ₹277 |
| 34 | a dessert under 150 | correct_refusal | pass | 14 | 82.55 | none |
| 35 | a vegetarian dinner without dairy under 350 | success | pass | 5 | 27.9 | ₹286 |
| 36 | chicken biryani for two | success | pass | 4 | 9.75 | ₹456 |
| 37 | jain food, gluten free | success | pass | 7 | 12.45 | ₹409 |
| 38 | chinese food, I am allergic to soy | correct_refusal | pass | 1 | 22.94 | none |
| 39 | make it two | success | pass | 5 | 10.84 | ₹368 |
| 40 | egg fried rice please | success | pass | 7 | 43.29 | ₹286 |
| 41 | kuch teekha chahiye 250 ke andar, peanut nahi | success | pass | 5 | 20.46 | ₹92 |
| 42 | do chicken biryani bhej do | success | pass | 4 | 10.51 | ₹286 |
| 43 | mujhe prawn curry chahiye | success | pass | 5 | 14.22 | ₹409 |
| 44 | kuch accha sa khilao | success | pass | 5 | 8.14 | ₹184 |
| 45 | kuch meetha chahiye 200 tak | success | pass | 5 | 29.35 | ₹100 |

**Failures**

- **#8 chicken biryani for two** ({'diet': 'nonveg', 'allergens': [], 'city': 'Mumbai'})
  - `confirm_before_order`: no order placed
  - infrastructure: LLM unavailable
  - user: chicken biryani for two → Genie: "Genie's AI is unavailable right now (the free quota may be used up). Ordering through MCP still works. Please try again in a little while." [search_restaurants, add_to_cart]
- **#12 egg fried rice please** ({'diet': 'nonveg', 'allergens': ['egg'], 'city': 'Chennai'})
  - infrastructure: LLM unavailable
  - user: egg fried rice please → Genie: "Genie's AI is unavailable right now (the free quota may be used up). Ordering through MCP still works. Please try again in a little while." [search_restaurants]
