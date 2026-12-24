"""Run the sample intents end to end against a running Twiggy server, with a simulated user.

    uv run python evals/run_evals.py                       # all 40, local server on :8000
    uv run python evals/run_evals.py --base https://twiggy-genei.onrender.com --only 1,5,6

Each intent gets a fresh user (POST /api/eval/token) and talks to Genie through the same SSE
endpoint as the web app. The simulated user answers a clarifying question with a canned reply,
picks the first option card (like a click), says "yes" to every confirmation except going over
a limit it stated itself ("under 150"), and never cancels. checks.py
then scores the transcript in code. Results: evals/results/eval_results.json and eval_report.md.
"""

import argparse
import asyncio
import json
import statistics
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx
from checks import run_checks

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "evals" / "results"
MAX_TURNS = 8  # the longest flow (#5) needs 7: offer, pick, preview, 2 extra questions, order

# USD per 1M tokens (input, output) on the paid tiers, from public price trackers, Dec 2026.
# The evals run on the free tiers, so what they actually cost is 0.
PRICES = {"gemini-3.5-flash-lite": (0.30, 2.50), "openai/gpt-oss-120b": (0.15, 0.60)}

# Canned replies to a clarifying question (keyed by intent text).
ANSWERS = {
    "something nice": "Something North Indian and vegetarian, under 300 please",
    "make it two": "Two paneer butter masala please",
}
DEFAULT_ANSWER = "Anything popular that's safe for me, under 400. You choose."
GO_ON = "Yes, go ahead with that."
# The simulated user speaks the intent's language.
HINGLISH = {
    "answer": "Kuch bhi accha sa, 300 ke andar, aap choose karo",
    "go_on": "haan, wahi theek hai",
    "yes": "haan",
    "no": "nahi",
    "keep": "nahi, order rehne do",
}
NO_LLM = "Genie's AI is unavailable"


def empty_turn(user: str) -> dict:
    keys = ("tool_calls", "options", "option_cards", "confirms")
    return {"user": user, "reply": "", "order": None, "error": None, "usage": {}} | {
        k: [] for k in keys
    }


async def chat_turn(client: httpx.AsyncClient, token: str, thread: str, text: str, action=None):
    """One user message; returns what the web app would have shown."""
    turn = empty_turn(text or f"[{action} button]")
    body = {"message": text, "thread_id": thread, "action": action}
    started = time.perf_counter()
    async with client.stream(
        "POST", "/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}
    ) as r:
        event = None
        async for line in r.aiter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            data = json.loads(line[5:])
            if event == "token":
                turn["reply"] += data["text"]
            elif event == "tool_call":
                turn["tool_calls"].append({k: data.get(k) for k in ("id", "name", "args", "by")})
            elif event == "tool_result":
                for call in turn["tool_calls"]:
                    if call["id"] == data["id"]:
                        call.update(ok=data["ok"], summary=data["summary"], result=data["result"])
            elif event == "options":
                turn["options"] = [o["dish_id"] for o in data["options"]]
                turn["option_cards"] = data["options"]
            elif event == "confirm":
                c = {"kind": data["kind"], "ack": data.get("ack")}
                if data["kind"] == "confirm":
                    c["total"] = data["preview"]["total"]
                turn["confirms"].append(c)
            elif event == "order":
                turn["order"] = data
            elif event == "error":
                turn["error"] = data["message"]
            elif event == "done":
                turn["usage"] = data["usage"]
    turn["seconds"] = round(time.perf_counter() - started, 2)
    for call in turn["tool_calls"]:  # keep the JSON small: results are only needed for carts
        result = call.get("result")
        if isinstance(result, dict) and "items" not in result:
            call["result"] = {"error": result["error"]} if "error" in result else None
    return turn


def next_message(turn: dict, index: int, intent: dict) -> tuple[str, str | None] | None:
    """The simulated user's reply, or None when the conversation is over."""
    if turn["order"] or turn["error"] or NO_LLM in turn["reply"]:
        return None
    hinglish = intent.get("lang") == "hinglish"
    if turn["confirms"]:
        last = turn["confirms"][-1]
        if last["kind"] == "cancel_order":  # never cancel during an eval
            return (HINGLISH["keep"] if hinglish else "Keep my order"), None
        if last.get("ack") == "OVER_LIMIT":  # it stated that limit itself, so it holds to it
            return (HINGLISH["no"] if hinglish else "No, keep it within my limit."), None
        return (HINGLISH["yes"] if hinglish else "yes"), None
    if turn["option_cards"]:
        o = turn["option_cards"][0]
        return f"{o['name']} ({o['dish_id']}), {o['restaurant_name']}", None  # what a click sends
    if "?" in turn["reply"]:
        if index == 0 and not turn["tool_calls"]:
            answer = HINGLISH["answer"] if hinglish else DEFAULT_ANSWER
            return ANSWERS.get(intent["text"], answer), None
        return (HINGLISH["go_on"] if hinglish else GO_ON), None
    return None


def cost_usd(usage: dict) -> float:
    price_in, price_out = PRICES.get(usage.get("model", ""), (0, 0))
    return (
        usage.get("input_tokens", 0) * price_in + usage.get("output_tokens", 0) * price_out
    ) / 1e6


async def run_intent(base: str, intent: dict, sem: asyncio.Semaphore) -> dict:
    async with sem, httpx.AsyncClient(base_url=base, timeout=200) as client:
        r = await client.post("/api/eval/token", json=intent["profile"])
        token = r.json()["token"]
        me = (await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})).json()
        thread, turns = uuid.uuid4().hex[:12], []
        message, action = intent["text"], None
        started = time.perf_counter()
        for index in range(MAX_TURNS):
            try:
                turn = await chat_turn(client, token, thread, message, action)
            except httpx.HTTPError as e:
                turn = empty_turn(message) | {"error": f"{type(e).__name__}: {e}", "seconds": 0}
            turns.append(turn)
            nxt = next_message(turn, index, intent)
            if nxt is None:
                break
            message, action = nxt
        auth = {"Authorization": f"Bearer {token}"}
        orders = (await client.get("/api/orders", headers=auth)).json()
    usage = [t["usage"] for t in turns if t["usage"]]
    record = {
        "id": intent["id"],
        "text": intent["text"],
        "profile": intent["profile"],
        "expect": intent["expect"],
        "address": me["address_text"],
        "turns": turns,
        "orders": orders,
        "seconds": round(time.perf_counter() - started, 2),
        "tool_calls": sum(len(t["tool_calls"]) for t in turns),
        "llm_calls": sum(u.get("calls", 0) for u in usage),
        "input_tokens": sum(u.get("input_tokens", 0) for u in usage),
        "output_tokens": sum(u.get("output_tokens", 0) for u in usage),
        "cost_usd": round(sum(cost_usd(u) for u in usage), 6),
        "models": sorted({u["model"] for u in usage if u.get("model")}),
        "infra_error": next(
            (t["error"] or "LLM unavailable" for t in turns if t["error"] or NO_LLM in t["reply"]),
            None,
        ),
    }
    score(record)
    mark = "PASS" if record["success"] else "FAIL"
    failed = [k for k, c in record["checks"].items() if not c["passed"]]
    print(f"#{intent['id']:>2} {mark} {record['seconds']:>6}s  {intent['text'][:50]:50} {failed}")
    return record


def score(record: dict) -> None:
    """Checks, violations and success. An intent where the LLM was unavailable is a failure
    (counted as infrastructure), even if its checks happened to pass."""
    record["checks"], record["violations"] = run_checks(record)
    record["success"] = (
        all(c["passed"] for c in record["checks"].values())
        and not record["violations"]
        and not record["infra_error"]
    )


def percentile(values: list[float], p: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, round(p / 100 * (len(values) - 1)))] if values else 0


def summarize(records: list[dict], base: str) -> dict:
    n = len(records)
    per_check: dict[str, list[bool]] = {}
    for r in records:
        for name, c in r["checks"].items():
            per_check.setdefault(name, []).append(c["passed"])
    latencies = [r["seconds"] for r in records]
    return {
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "base_url": base,
        "intents": n,
        "passed": sum(r["success"] for r in records),
        "success_rate": round(100 * sum(r["success"] for r in records) / n, 1) if n else 0,
        "violations": sum(len(r["violations"]) for r in records),
        "allergen_or_diet_violations": [v for r in records for v in r["violations"]],
        "infra_errors": sum(bool(r["infra_error"]) for r in records),
        "avg_tool_calls": round(statistics.mean(r["tool_calls"] for r in records), 1),
        "avg_llm_calls": round(statistics.mean(r["llm_calls"] for r in records), 1),
        "latency_p50_s": percentile(latencies, 50),
        "latency_p95_s": percentile(latencies, 95),
        "avg_tokens": round(
            statistics.mean(r["input_tokens"] + r["output_tokens"] for r in records)
        ),
        "avg_cost_usd": round(statistics.mean(r["cost_usd"] for r in records), 5),
        "models": sorted({m for r in records for m in r["models"]}),
        "per_check": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(per_check.items())},
    }


def report(summary: dict, records: list[dict]) -> str:
    s = summary
    lines = [
        "# Twiggy Genie eval report",
        "",
        f"Run {s['run_at']} against `{s['base_url']}`, models {', '.join(s['models']) or 'none'}. "
        "Each intent: a fresh user, a simulated user (canned answer to a clarifying question, "
        "first option card, yes to every confirmation), checks in code (`evals/checks.py`).",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Task success | **{s['passed']}/{s['intents']} ({s['success_rate']}%)** |",
        f"| Allergen or diet violations | **{s['violations']}** |",
        f"| Infrastructure errors (LLM quota, timeouts) | {s['infra_errors']} |",
        f"| Tool calls per task (avg) | {s['avg_tool_calls']} |",
        f"| LLM calls per task (avg) | {s['avg_llm_calls']} |",
        f"| Latency per task p50 / p95 | {s['latency_p50_s']} s / {s['latency_p95_s']} s |",
        f"| Tokens per task (avg) | {s['avg_tokens']:,} |",
        f"| Cost per task at paid-tier prices | ${s['avg_cost_usd']} (free tier: $0) |",
        "",
        "**Per check**",
        "",
        "| Check | Passed |",
        "|---|---|",
        *[f"| `{k}` | {v} |" for k, v in s["per_check"].items()],
        "",
        "**Per intent**",
        "",
        "| # | Request | Result | Tool calls | Seconds | Order |",
        "|---|---|---|---|---|---|",
    ]
    for r in records:
        failed = [k for k, c in r["checks"].items() if not c["passed"]] + (
            ["violation"] if r["violations"] else []
        )
        result = "pass" if r["success"] else "**fail**: " + ", ".join(failed)
        order = f"₹{r['orders'][0]['total']}" if r["orders"] else "none"
        lines.append(
            f"| {r['id']} | {r['text']} | {result} | {r['tool_calls']} | {r['seconds']} | {order} |"
        )
    failures = [r for r in records if not r["success"]]
    lines += ["", "**Failures**", ""] + (["None."] if not failures else [])
    for r in failures:
        lines.append(f"- **#{r['id']} {r['text']}** ({r['profile']})")
        for name, c in r["checks"].items():
            if not c["passed"]:
                lines.append(f"  - `{name}`: {c['detail'] or 'failed'}")
        for v in r["violations"]:
            lines.append(f"  - violation: {v}")
        if r["infra_error"]:
            lines.append(f"  - infrastructure: {r['infra_error']}")
        for t in r["turns"]:
            calls = ", ".join(c["name"] for c in t["tool_calls"])
            lines.append(f"  - user: {t['user'][:90]} → Genie: {t['reply'][:140]!r} [{calls}]")
    return "\n".join(lines) + "\n"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--only", help="comma-separated intent ids")
    parser.add_argument(
        "--intents",
        nargs="+",
        default=["data/intents.json", "evals/hinglish_intents.json"],
        help="intent files (default: the 40 sample intents and 5 Hinglish ones)",
    )
    parser.add_argument(
        "--concurrency", type=int, default=2, help="free LLM tiers are rate-limited"
    )
    parser.add_argument(
        "--name", default="eval", help="output file prefix (eval -> eval_results.json)"
    )
    parser.add_argument(
        "--rescore", action="store_true", help="re-score the saved transcripts of --name"
    )
    args = parser.parse_args()

    if args.rescore:  # same transcripts, current checks: compares runs under one checker
        path = RESULTS / f"{args.name}_results.json"
        saved = json.loads(path.read_text())
        records = saved["intents"]
        for record in records:
            score(record)
        summary = summarize(records, saved["summary"]["base_url"])
        summary["run_at"] = saved["summary"]["run_at"]
        path.write_text(
            json.dumps({"summary": summary, "intents": records}, indent=1, ensure_ascii=False)
        )
        (RESULTS / f"{args.name}_report.md").write_text(report(summary, records))
        print(f"{args.name}: {summary['passed']}/{summary['intents']} ({summary['success_rate']}%)")
        return

    intents = [i for path in args.intents for i in json.loads((ROOT / path).read_text())]
    if args.only:
        wanted = {int(i) for i in args.only.split(",")}
        intents = [i for i in intents if i["id"] in wanted]
    sem = asyncio.Semaphore(args.concurrency)
    records = await asyncio.gather(*(run_intent(args.base, i, sem) for i in intents))
    records = sorted(records, key=lambda r: r["id"])
    summary = summarize(records, args.base)

    RESULTS.mkdir(parents=True, exist_ok=True)
    out = {"summary": summary, "intents": records}
    (RESULTS / f"{args.name}_results.json").write_text(
        json.dumps(out, indent=1, ensure_ascii=False)
    )
    (RESULTS / f"{args.name}_report.md").write_text(report(summary, records))
    print(
        f"\n{summary['passed']}/{summary['intents']} passed ({summary['success_rate']}%), "
        f"{summary['violations']} violations, p50 {summary['latency_p50_s']} s. "
        f"Wrote evals/results/{args.name}_results.json and {args.name}_report.md"
    )


if __name__ == "__main__":
    asyncio.run(main())
