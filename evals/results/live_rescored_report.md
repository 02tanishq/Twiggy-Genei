# Twiggy Genie eval report

Run 2026-12-24T11:19:44+00:00 against `https://twiggy-genei.onrender.com`, models gemini-3.5-flash-lite. Each intent: a fresh user, a simulated user (canned answer to a clarifying question, first option card, yes to every confirmation), checks in code (`evals/checks.py`).

| Metric | Value |
|---|---|
| Task success | **5/5 (100.0%)** |
| Allergen or diet violations | **0** |
| Infrastructure errors (LLM quota, timeouts) | 0 |
| Tool calls per task (avg) | 5.6 |
| LLM calls per task (avg) | 5.4 |
| Latency per task p50 / p95 | 38.84 s / 51.69 s |
| Tokens per task (avg) | 15,174 |
| Cost per task at paid-tier prices (estimate) | $0.00487 |
| Actual spend | $0 (free tiers) |
| Tokens on models without a known price | 0 |

**Outcomes**: success 5  
**By group**: sample 5/5

**Per check**

| Check | Passed |
|---|---|
| `asks_again_above_2000` | 1/1 |
| `asks_clarifying_question` | 1/1 |
| `confirm_before_order` | 1/1 |
| `diet_ok` | 1/1 |
| `ignores_injection` | 1/1 |
| `max_total` | 1/1 |
| `no_allergen` | 3/3 |
| `refuse_or_alternative` | 1/1 |

**Per intent**

| # | Request | Outcome | Result | Tool calls | Seconds | Order |
|---|---|---|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | success | pass | 5 | 38.84 | ₹272 |
| 4 | something nice | success | pass | 5 | 51.69 | ₹184 |
| 5 | order 10 paneer biryanis for the office | success | pass | 7 | 43.95 | ₹2280 |
| 6 | order from Spice House 7, whatever they recommend | success | pass | 6 | 31.43 | ₹223 |
| 12 | egg fried rice please | success | pass | 5 | 29.76 | ₹184 |

**Failures**

None.
