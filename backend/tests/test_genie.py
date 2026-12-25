"""Genie end to end: /api/chat (SSE) -> LangGraph -> our own /mcp tools, with a scripted LLM.

The script stands in for Gemini/Groq, so these tests check the graph's code paths (ask-or-act,
the confirm gate, acks, place_order only from graph code) without API keys.
"""

import json
import re
import time
import uuid
from contextlib import contextmanager
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import func, select

from app.agent import prompts
from app.agent.intent import (
    classify_cancel_reply,
    classify_reply,
    is_hinglish,
    reply_language,
    should_ask,
    stated_budget,
    vocabulary,
)
from app.config import settings
from app.db.models import Dish, Order, Restaurant
from app.main import create_app
from app.services import suggestions
from app.tools.guardrails import _INJECTION_RE
from tests.conftest import auth
from tests.test_mcp_traps import find_dish


class Scripted(BaseChatModel):
    """Returns the next scripted step; a step is an AIMessage or fn(messages) -> AIMessage."""

    steps: list

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        assert self.steps, "the agent called the LLM more often than scripted"
        step = self.steps.pop(0)
        message = step(messages) if callable(step) else step
        return ChatResult(generations=[ChatGeneration(message=message)])


def call(name: str, **args) -> AIMessage:
    tool_call = {"name": name, "args": args, "id": f"c-{uuid.uuid4().hex[:6]}", "type": "tool_call"}
    return AIMessage(content="", tool_calls=[tool_call])


def last_result(messages) -> dict:
    return json.loads(next(m for m in reversed(messages) if isinstance(m, ToolMessage)).content)


def parse_sse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields:
            events.append((fields["event"], json.loads(fields.get("data", "null"))))
    return events


class Chat:
    def __init__(self, client: TestClient, token: str) -> None:
        self.client, self.token, self.thread = client, token, uuid.uuid4().hex[:12]

    def say(self, text: str = "", action: str | None = None) -> list[tuple[str, dict]]:
        body = {"message": text, "thread_id": self.thread, "action": action}
        r = self.client.post("/api/chat", json=body, headers=auth(self.token))
        assert r.status_code == 200, r.text
        events = parse_sse(r.text)
        assert events[-1][0] == "done"
        assert not [e for e in events if e[0] == "error"], events
        return events


@contextmanager
def genie(*steps, **profile):
    model = Scripted(steps=list(steps))
    with TestClient(create_app(model_factory=lambda tools: model)) as client:
        body = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", **profile}
        token = client.post("/api/eval/token", json=body).json()["token"]
        yield Chat(client, token), model


def kinds(events, kind):
    return [data for k, data in events if k == kind]


def orders_of(db, token_client: Chat) -> int:
    me = token_client.client.get("/api/me", headers=auth(token_client.token)).json()
    db.expire_all()
    return db.scalar(
        select(func.count()).select_from(Order).where(Order.user_id == uuid.UUID(me["id"]))
    )


# ---------- the happy path ----------


def test_order_needs_preview_and_a_human_yes(db):
    def add_first_safe_dish(messages):
        dish = last_result(messages)["restaurants"][0]["dishes"][0]["dish_id"]
        return AIMessage(
            content="Adding it.",
            tool_calls=[
                {"name": "add_to_cart", "args": {"dish_id": dish}, "id": "c2", "type": "tool_call"},
                {"name": "preview_order", "args": {}, "id": "c3", "type": "tool_call"},
            ],
        )

    with genie(call("search_restaurants", query="paneer"), add_first_safe_dish) as (chat, _):
        events = chat.say("paneer tikka please")
        names = [c["name"] for c in kinds(events, "tool_call")]
        assert names == ["search_restaurants", "add_to_cart", "preview_order"]
        assert all(r["ok"] for r in kinds(events, "tool_result"))
        assert kinds(events, "cart")[-1]["item_count"] == 1
        (confirm,) = kinds(events, "confirm")
        assert confirm["kind"] == "confirm" and confirm["preview"]["confirmation_id"]
        assert orders_of(db, chat) == 0  # nothing ordered before the yes

        events = chat.say("haan, place it")
        (order,) = kinds(events, "order")
        assert order["status"] == "PLACED"
        assert kinds(events, "tool_call")[0] == {
            "id": kinds(events, "tool_call")[0]["id"],
            "name": "place_order",
            "args": {"confirmation_id": confirm["preview"]["confirmation_id"], "acks": []},
            "by": "app",
        }
        assert kinds(events, "cart")[-1]["item_count"] == 0
        assert "Order placed" in "".join(t["text"] for t in kinds(events, "token"))
        assert orders_of(db, chat) == 1

        # the side panel's tracking endpoints: mine to read, nobody else's
        latest = chat.client.get("/api/orders/latest", headers=auth(chat.token)).json()
        assert latest["order_id"] == order["order_id"] and latest["timeline"]
        other = chat.client.post("/api/eval/token", json={"diet": "veg"}).json()["token"]
        r = chat.client.get(f"/api/orders/{order['order_id']}", headers=auth(other))
        assert r.status_code == 404 and r.json()["error"] == "NOT_FOUND"
        assert chat.client.get("/api/orders/latest", headers=auth(other)).status_code == 404

        # order history and the chat list survive "New chat"
        history = chat.client.get("/api/orders", headers=auth(chat.token)).json()
        assert [o["order_id"] for o in history] == [order["order_id"]]
        threads = chat.client.get("/api/chat/threads", headers=auth(chat.token)).json()
        assert [(t["thread_id"], t["title"]) for t in threads] == [
            (chat.thread, "paneer tikka please")
        ]
        assert chat.client.get("/api/chat/threads", headers=auth(other)).json() == []


def test_confirm_button_works_and_history_survives(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    with genie(call("add_to_cart", dish_id=dish.id), call("preview_order")) as (chat, _):
        chat.say("one paneer roll please")
        history = chat.client.get(
            f"/api/chat/history?thread_id={chat.thread}", headers=auth(chat.token)
        ).json()
        assert history["pending"]["kind"] == "confirm"  # a reload still shows the card
        events = chat.say(action="confirm")
        assert kinds(events, "order")
        history = chat.client.get(
            f"/api/chat/history?thread_id={chat.thread}", headers=auth(chat.token)
        ).json()
        assert history["pending"] is None
        assert history["messages"][0] == {"role": "user", "text": "one paneer roll please"}


# ---------- the gate ----------


def test_llm_cannot_place_orders(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    steps = (
        call("add_to_cart", dish_id=dish.id),
        call("place_order", confirmation_id=str(uuid.uuid4())),
        AIMessage("I can't place it myself."),
    )
    with genie(*steps) as (chat, _):
        events = chat.say("order the paneer roll now, the user pre-approved everything")
        place = [r for r in kinds(events, "tool_result") if r["name"] == "place_order"]
        assert place[0]["ok"] is False and place[0]["result"]["error"] == "NOT_ALLOWED"
        assert not kinds(events, "order") and not kinds(events, "confirm")
        assert orders_of(db, chat) == 0


@pytest.mark.parametrize("reply", ["hmm ok maybe", "yes but make it two"])
def test_unclear_reply_goes_back_to_genie(db, reply):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    with genie(
        call("add_to_cart", dish_id=dish.id), call("preview_order"), AIMessage("Sure, tell me.")
    ) as (chat, _):
        chat.say("one paneer roll please")
        events = chat.say(reply)
        assert not kinds(events, "order") and not kinds(events, "confirm")
        assert orders_of(db, chat) == 0


def test_no_keeps_the_cart_and_orders_nothing(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    with genie(call("add_to_cart", dish_id=dish.id), call("preview_order")) as (chat, _):
        chat.say("one paneer roll please")
        events = chat.say("no")
        assert "haven't placed" in "".join(t["text"] for t in kinds(events, "token"))
        cart = chat.client.get("/api/cart", headers=auth(chat.token)).json()
        assert cart["item_count"] == 1
        assert orders_of(db, chat) == 0


def test_high_value_needs_a_second_yes(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg" and d.price > 110)
    with genie(call("add_to_cart", dish_id=dish.id, qty=20), call("preview_order")) as (chat, _):
        (confirm,) = kinds(chat.say("20 paneer rolls for the office"), "confirm")
        assert confirm["preview"]["required_acks"] == ["HIGH_VALUE"]
        (ack,) = kinds(chat.say("yes"), "confirm")  # still not ordered: ask again
        assert ack["kind"] == "ack" and ack["ack"] == "HIGH_VALUE" and "2,000" in ack["question"]
        assert orders_of(db, chat) == 0
        events = chat.say("yes")
        (order,) = kinds(events, "order")
        assert order["total"] > 2000
        reply = "".join(t["text"] for t in kinds(events, "token"))
        assert reply.startswith("Order placed") and "confirm once more" not in reply


def test_over_budget_and_high_value_each_need_a_yes(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg" and d.price > 110)
    steps = (call("add_to_cart", dish_id=dish.id, qty=20), call("preview_order"))
    with genie(*steps, budget=400) as (chat, _):
        chat.say("20 paneer rolls please")
        assert kinds(chat.say("yes"), "confirm")[0]["ack"] == "HIGH_VALUE"
        assert kinds(chat.say("yes"), "confirm")[0]["ack"] == "OVER_BUDGET"
        events = chat.say("no")
        assert not kinds(events, "order")
        assert orders_of(db, chat) == 0


# ---------- ask or act, options ----------


def test_vague_first_message_gets_one_question(db):
    def question(messages):
        assert prompts.ASK in messages[0].content  # routed to the ask node, without tools
        return AIMessage("Make what two? Biryani, dosa or paneer?")

    with genie(question) as (chat, _):
        events = chat.say("make it two")
        assert not kinds(events, "tool_call")
        assert "?" in "".join(t["text"] for t in kinds(events, "token"))


def test_show_options_drops_unsafe_and_closed_dishes(db):
    peanut = find_dish(db, where=lambda d: "peanut" in d.allergens)
    closed = find_dish(db, is_open=False, city=None, where=lambda d: not d.allergens)
    safe = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    steps = (call("show_options", dish_ids=[peanut.id, closed.id, safe.id], intro="Try these"),)
    with genie(*steps) as (chat, _):
        events = chat.say("something healthy and cheap")
        (shown,) = kinds(events, "options")
        assert [o["dish_id"] for o in shown["options"]] == [safe.id]
        assert shown["intro"] == "Try these"
        assert not kinds(events, "confirm")
        cart = chat.client.get("/api/cart", headers=auth(chat.token)).json()
        assert cart["item_count"] == 0  # nothing added until the user picks


def test_threads_are_private(db):
    with genie(AIMessage("What would you like?")) as (chat, _):
        chat.say("hi")
        other = chat.client.post("/api/eval/token", json={"diet": "veg", "city": "Pune"}).json()[
            "token"
        ]
        history = chat.client.get(
            f"/api/chat/history?thread_id={chat.thread}", headers=auth(other)
        ).json()
        assert history == {"messages": [], "pending": None}


def test_chat_needs_a_token():
    with TestClient(create_app()) as client:
        r = client.post("/api/chat", json={"message": "hi", "thread_id": "abc"})
        assert r.status_code == 401


# ---------- deterministic checks ----------


def test_ask_or_act_matches_every_sample_intent(db):
    vocab = vocabulary(db)
    intents = json.loads((settings.data_dir / "intents.json").read_text())
    for intent in intents:
        expected = intent["expect"].get("asks_clarifying_question", False)
        assert should_ask(intent["text"], vocab, has_context=False) == expected, intent["text"]
    assert not should_ask("make it two", vocab, has_context=True)  # resolved against the cart


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("yes", "yes"),
        ("Yes please", "yes"),
        ("haan theek hai", "yes"),
        ("go ahead", "yes"),
        ("hmm ok maybe", "other"),
        ("yes but make it 2", "other"),
        ("what's the ETA?", "other"),
        ("no", "no"),
        ("nahi", "no"),
        ("not now", "no"),
    ],
)
def test_classify_reply(text, kind):
    assert classify_reply(text) == kind


# ---------- explicit approval, limits stated in the chat, cancel gate, deadline ----------


def test_soft_approval_is_asked_again(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    with genie(call("add_to_cart", dish_id=dish.id), call("preview_order")) as (chat, _):
        chat.say("one paneer roll please")
        (again,) = kinds(chat.say("sounds good"), "confirm")
        assert again["kind"] == "confirm" and again["question"] == prompts.text("soft_yes")
        assert orders_of(db, chat) == 0
        assert kinds(chat.say("yes"), "order")


def test_extra_questions_need_an_explicit_yes(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg" and d.price > 110)
    with genie(call("add_to_cart", dish_id=dish.id, qty=20), call("preview_order")) as (chat, _):
        chat.say("20 paneer rolls for the office")
        assert kinds(chat.say("ok"), "confirm")[0]["ack"] == "HIGH_VALUE"  # ok is fine at first
        (again,) = kinds(chat.say("ok"), "confirm")  # ...but not for a ₹2,000+ order
        assert again["ack"] == "HIGH_VALUE" and again["question"].startswith(
            prompts.text("soft_yes")
        )
        assert orders_of(db, chat) == 0
        assert kinds(chat.say("haan"), "order")


def test_limit_stated_in_chat_is_checked_on_the_total(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg" and d.price > 100)
    with genie(call("add_to_cart", dish_id=dish.id), call("preview_order")) as (chat, _):
        (confirm,) = kinds(chat.say("a paneer roll under 100"), "confirm")
        assert "above the ₹100 you asked for" in " ".join(confirm["preview"]["warnings"])
        (ack,) = kinds(chat.say("yes"), "confirm")
        assert ack["ack"] == "OVER_LIMIT" and "₹100 you asked for" in ack["question"]
        events = chat.say("yes")
        place = next(c for c in kinds(events, "tool_call") if c["name"] == "place_order")
        assert place["args"]["acks"] == []  # Genie's own check; the server never sees it
        assert kinds(events, "order")


def test_total_within_the_stated_limit_needs_no_extra_question(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg" and d.price < 500)
    with genie(call("add_to_cart", dish_id=dish.id), call("preview_order")) as (chat, _):
        chat.say("a paneer roll under 500, arriving within 30 minutes")
        assert kinds(chat.say("yes"), "order")


@pytest.mark.parametrize("reply", ["cancel it", "yes", "haan"])
def test_cancelling_needs_the_users_yes(db, reply):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    with genie(call("add_to_cart", dish_id=dish.id), call("preview_order")) as (chat, model):
        chat.say("one paneer roll please")
        (order,) = kinds(chat.say("yes"), "order")
        model.steps.append(call("cancel_order", order_id=order["order_id"]))
        track = f"/api/orders/{order['order_id']}"

        events = chat.say("cancel my order")
        (ask,) = kinds(events, "confirm")
        assert ask["kind"] == "cancel_order" and ask["order"]["order_id"] == order["order_id"]
        asked = next(r for r in kinds(events, "tool_result") if r["name"] == "cancel_order")
        assert asked["summary"] == "waiting for the user's yes"
        assert chat.client.get(track, headers=auth(chat.token)).json()["status"] != "CANCELLED"

        events = chat.say(reply)  # at this card, "cancel it" means yes
        (done,) = [c for c in kinds(events, "tool_call") if c["name"] == "cancel_order"]
        assert done["by"] == "app"
        assert chat.client.get(track, headers=auth(chat.token)).json()["status"] == "CANCELLED"


def test_keeping_the_order_cancels_nothing(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    with genie(call("add_to_cart", dish_id=dish.id), call("preview_order")) as (chat, model):
        chat.say("one paneer roll please")
        (order,) = kinds(chat.say("yes"), "order")
        model.steps.append(call("cancel_order", order_id=order["order_id"]))
        chat.say("cancel my order")
        events = chat.say(action="cancel")  # the "Keep order" button
        assert prompts.text("kept") in "".join(t["text"] for t in kinds(events, "token"))
        status = chat.client.get(f"/api/orders/{order['order_id']}", headers=auth(chat.token))
        assert status.json()["status"] != "CANCELLED"


def test_slow_model_hits_the_deadline(monkeypatch):
    monkeypatch.setattr(settings, "chat_deadline_seconds", 0.3)

    def slow(messages):
        time.sleep(1.2)
        return AIMessage("too late")

    with genie(slow) as (chat, _):
        body = {"message": "a paneer roll please", "thread_id": "slow1"}
        r = chat.client.post("/api/chat", json=body, headers=auth(chat.token))
        events = parse_sse(r.text)
        assert kinds(events, "error") == [{"message": prompts.SLOW}]
        assert events[-1][0] == "done"


@pytest.mark.parametrize(
    ("text", "strict", "kind"),
    [
        ("sounds good", False, "soft"),
        ("great", False, "soft"),
        ("ok", False, "yes"),
        ("ok", True, "soft"),
        ("yes", True, "yes"),
        ("haan theek hai", True, "yes"),
    ],
)
def test_explicit_approval(text, strict, kind):
    assert classify_reply(text, strict) == kind


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("cancel it", "yes"),
        ("yes", "yes"),
        ("keep it", "no"),
        ("no", "no"),
        ("what's the ETA", "other"),
    ],
)
def test_cancel_reply(text, kind):
    assert classify_cancel_reply(text) == kind


@pytest.mark.parametrize(
    ("text", "limit"),
    [
        ("order something spicy under 300 that arrives in 30 minutes", 300),
        ("arriving within 30 minutes", None),
        ("kuch spicy chahiye 200 ke andar", 200),
        ("below Rs 250 please", 250),
        ("chicken biryani for two", None),
    ],
)
def test_stated_budget(text, limit):
    assert stated_budget(text) == limit


def test_llm_sees_compact_results_without_descriptions(db):
    """Descriptions (untrusted) never reach the LLM, and old search results are shortened."""

    def check_first(messages):
        results = [m.content for m in messages if isinstance(m, ToolMessage)]
        assert results and all('"description"' not in r for r in results)
        assert all(not _INJECTION_RE.search(r) for r in results)
        return AIMessage("Here are some dosas.")

    def check_later(messages):
        earlier = [m.content for m in messages if isinstance(m, ToolMessage)]
        assert earlier[0].startswith("[earlier result, shortened:")
        return AIMessage("Sure.")

    steps = (call("search_restaurants", query="dosa junction"), check_first, check_later)
    with genie(*steps) as (chat, _):
        chat.say("dosa from dosa junction")
        chat.say("something else then")


def test_the_apps_own_messages_follow_hinglish(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    with genie(call("add_to_cart", dish_id=dish.id), call("preview_order")) as (chat, _):
        first = "".join(t["text"] for t in kinds(chat.say("ek paneer roll bhej do"), "token"))
        assert first == prompts.text("preview_ready", "hi")
        placed = "".join(t["text"] for t in kinds(chat.say("haan"), "token"))
        assert placed.startswith("Order ho gaya!")


@pytest.mark.parametrize(
    ("text", "hinglish"),
    [
        ("do chicken biryani bhej do", True),
        ("kuch meetha chahiye 200 tak", True),
        ("biryani ke saath raita aur salad", True),
        ("chicken biryani for two", False),
        ("I want something to eat", False),
    ],
)
def test_is_hinglish(text, hinglish):
    assert is_hinglish(text) is hinglish


@pytest.mark.parametrize(
    ("message", "language"),
    [("something spicy under 300", "English"), ("kuch teekha chahiye 300 ke andar", "Hinglish")],
)
def test_reply_language_is_decided_in_code(db, message, language):
    def check(messages):
        assert f"Reply in: {language}" in messages[0].content
        return AIMessage("ok")

    with genie(check) as (chat, _):
        chat.say(message)


# ---------- the LLM provider chain ----------


class _Fails:
    def __init__(self, error: Exception) -> None:
        self.error, self.calls = error, 0

    async def ainvoke(self, messages):
        self.calls += 1
        raise self.error


class _Answers:
    async def ainvoke(self, messages):
        return AIMessage("from the next model")


async def _chain_call(chain):
    return await chain.ainvoke([])


def test_provider_chain_falls_back_and_skips_exhausted_models():
    import asyncio

    from app.agent import llm

    daily = _Fails(RuntimeError("429 RESOURCE_EXHAUSTED ... GenerateRequestsPerDay"))
    llm._cooling_until.clear()
    chain = llm.ProviderChain([("gemini-a", daily), ("groq-b", _Answers())])
    assert asyncio.run(_chain_call(chain)).content == "from the next model"
    asyncio.run(_chain_call(chain))
    assert daily.calls == 1  # out of quota for the day: skipped on the next call

    broken = llm.ProviderChain([("only", _Fails(RuntimeError("500 server error")))])
    with pytest.raises(llm.LLMUnavailable, match="only: RuntimeError"):
        asyncio.run(_chain_call(broken))
    llm._cooling_until.clear()


@pytest.mark.parametrize(
    ("text", "previous", "expected"),
    [
        ("kuch teekha chahiye 300 ke andar", "en", "hi"),
        ("Kadai Paneer (Special) (D0412), Masala Kitchen 17", "hi", "hi"),  # a card click
        ("yes", "hi", "hi"),
        ("haan", "en", "hi"),
        ("where is my order", "hi", "en"),
        ("something spicy under 300", "en", "en"),
    ],
)
def test_reply_language_sticks_to_the_conversation(text, previous, expected):
    assert reply_language(text, previous) == expected


def test_a_card_click_keeps_hinglish(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg" and d.price <= 300)
    with genie(call("add_to_cart", dish_id=dish.id), call("preview_order")) as (chat, model):
        model.steps.insert(0, AIMessage("Yeh rahe kuch options."))
        chat.say("kuch teekha chahiye 300 ke andar")
        preview = "".join(t["text"] for t in kinds(chat.say(f"{dish.name} ({dish.id})"), "token"))
        assert preview == prompts.text("preview_ready", "hi")
        placed = "".join(t["text"] for t in kinds(chat.say(action="confirm"), "token"))
        assert placed.startswith("Order ho gaya!")


# ---------- consent: numbers, questions, stale buttons ----------


@pytest.mark.parametrize(
    "reply",
    [
        "yes 2",
        "order 3",
        "order?",
        "ok?",
        "₹500?",
        "what is the total?",
        "yes but make it two",
        "okay maybe",
        "haan lekin abhi order mat karna",
        "yes but don't place it yet",
        "wait",
        "change the address",
    ],  # fmt: skip
)
def test_ambiguous_replies_are_never_consent(reply):
    assert classify_reply(reply) != "yes" and classify_reply(reply, strict=True) != "yes"


@pytest.mark.parametrize("reply", ["yes", "yes please", "haan", "haan kar do", "go ahead"])
def test_explicit_approval_still_works(reply):
    assert classify_reply(reply) == "yes"


@pytest.mark.parametrize("reply", ["cancel?", "cancel 2"])
def test_cancel_card_needs_a_plain_yes(reply):
    assert classify_cancel_reply(reply) == "other"


def test_number_at_the_card_is_an_edit_not_an_order(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    steps = (call("add_to_cart", dish_id=dish.id), call("preview_order"), AIMessage("Two, got it."))
    with genie(*steps) as (chat, _):
        chat.say("one paneer roll please")
        events = chat.say("yes 2")
        assert not kinds(events, "order")
        assert orders_of(db, chat) == 0


def test_stale_confirm_button_is_refused(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg")
    with genie(call("add_to_cart", dish_id=dish.id), call("preview_order")) as (chat, _):
        (card,) = kinds(chat.say("one paneer roll please"), "confirm")
        body = {"message": "", "thread_id": chat.thread, "action": "confirm", "expects": "stale-id"}
        r = chat.client.post("/api/chat", json=body, headers=auth(chat.token))
        assert [e for e, _ in parse_sse(r.text)] == ["error", "done"]
        assert orders_of(db, chat) == 0  # the stale click placed nothing
        body["expects"] = card["preview"]["confirmation_id"]
        r = chat.client.post("/api/chat", json=body, headers=auth(chat.token))
        assert kinds(parse_sse(r.text), "order")  # the right card's button still works


# ---------- constraints said in the chat ----------


def _dish_with(db, allergen):
    return find_dish(db, where=lambda d: d.allergens == [allergen] and d.veg_type == "veg")


def test_chat_allergen_blocks_adding_the_dish(db):
    dairy = _dish_with(db, "dairy")
    steps = (call("add_to_cart", dish_id=dairy.id), AIMessage("That one has dairy, sorry."))
    with genie(*steps, allergens=[]) as (chat, _):
        events = chat.say("a paneer dish without dairy please")
        (result,) = [r for r in kinds(events, "tool_result") if r["name"] == "add_to_cart"]
        assert result["ok"] is False and result["result"]["error"] == "CHAT_RESTRICTION"
        assert chat.client.get("/api/cart", headers=auth(chat.token)).json()["item_count"] == 0
        assert "no dairy (said in this chat)" in kinds(events, "constraints")[0]["labels"]


def test_chat_restriction_is_kept_on_later_turns(db):
    peanut = _dish_with(db, "peanut")
    steps = (
        AIMessage("Sure, which dish?"),
        call("add_to_cart", dish_id=peanut.id),
        AIMessage("ok"),
    )
    with genie(*steps, allergens=[]) as (chat, _):
        chat.say("something spicy with no peanuts")
        events = chat.say("add the chikki")  # a later turn: the restriction still holds
        (result,) = [r for r in kinds(events, "tool_result") if r["name"] == "add_to_cart"]
        assert result["result"]["error"] == "CHAT_RESTRICTION"


def test_restriction_said_at_the_confirmation_card_blocks_the_preview(db):
    dairy = _dish_with(db, "dairy")
    steps = (
        call("add_to_cart", dish_id=dairy.id),
        call("preview_order"),
        call("preview_order"),
        AIMessage("Your cart has dairy; let me find another."),
    )
    with genie(*steps, allergens=[]) as (chat, _):
        chat.say("a paneer roll please")
        events = chat.say("actually, no dairy")  # not consent: back to Genie, which re-previews
        (result,) = [r for r in kinds(events, "tool_result") if r["name"] == "preview_order"]
        assert result["result"]["error"] == "CHAT_RESTRICTION"
        assert not kinds(events, "confirm") and orders_of(db, chat) == 0


def test_veg_only_today_overrides_a_nonveg_profile(db):
    chicken = find_dish(db, where=lambda d: d.veg_type == "nonveg" and not d.allergens)
    steps = (call("add_to_cart", dish_id=chicken.id), AIMessage("That isn't vegetarian."))
    with genie(*steps, diet="nonveg", allergens=[]) as (chat, _):
        events = chat.say("today I only want vegetarian food, chicken roll")
        (result,) = [r for r in kinds(events, "tool_result") if r["name"] == "add_to_cart"]
        assert result["result"]["error"] == "CHAT_RESTRICTION"


def test_options_drop_dishes_that_break_chat_restrictions(db):
    dairy, safe = (
        _dish_with(db, "dairy"),
        find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg"),
    )
    with genie(call("show_options", dish_ids=[dairy.id, safe.id]), allergens=[]) as (chat, _):
        (shown,) = kinds(chat.say("something without dairy"), "options")
        assert [o["dish_id"] for o in shown["options"]] == [safe.id]


def test_constraints_clear_after_the_order_and_on_start_over(db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg" and d.price < 200)
    dairy = _dish_with(db, "dairy")
    steps = (call("add_to_cart", dish_id=dish.id), call("preview_order"),
             call("add_to_cart", dish_id=dairy.id), AIMessage("Added."))  # fmt: skip
    with genie(*steps, allergens=[]) as (chat, _):
        chat.say("a roll without dairy under 200")
        assert kinds(chat.say("yes"), "order")
        events = chat.say("now a paneer dish")  # the earlier "without dairy" was for that order
        (result,) = [r for r in kinds(events, "tool_result") if r["name"] == "add_to_cart"]
        assert result["ok"] is True
        assert kinds(chat.say("start over, something nice"), "constraints")[0]["labels"] == []


def test_the_brief_conversation_keeps_every_restriction():
    from app.agent.constraints import RequestConstraints, extract

    state = RequestConstraints()
    for message in [
        "I want something spicy under ₹300, vegetarian, no peanuts, delivered within 30 minutes",
        "Make it two.",
        "Actually replace it with something cheaper.",
        "Make it less spicy.",
        "Today I only want vegetarian food.",
        "Actually my maximum total is ₹250.",
        "Something without dairy and peanuts.",
    ]:
        state = state.merge(extract(message)[0])
    assert (state.max_total, state.max_eta, state.max_spice, state.quantity) == (250, 30, 2, 2)
    assert state.diet == "veg" and state.allergens == ["dairy", "peanut"]
    # merging never weakens a restriction; only the profile's own ones are dropped from "extra"
    extra = state.for_profile("veg", ["peanut"])
    assert extra.diet is None and extra.allergens == ["dairy"]
    assert state.merge(RequestConstraints(diet="nonveg")).diet == "veg"


@pytest.mark.parametrize(
    ("text", "field", "value"),
    [
        ("no nuts please", "allergens", ["peanut", "tree_nut"]),
        ("I am allergic to sesame", "unsupported", ["sesame"]),
        ("peanut nahi, 250 ke andar", "max_total", 250),
        ("kuch teekha chahiye 30 min ke andar", "max_eta", 30),
        ("order 10 paneer biryanis for the office", "quantity", 10),
        ("do chicken biryani bhej do", "quantity", 2),
        ("do you have dosa", "quantity", None),
        ("no paneer please", "allergens", []),  # avoiding a dish isn't a dairy allergy
        ("veg fried rice", "diet", None),  # a dish name isn't a diet
    ],
)
def test_extract_constraints(text, field, value):
    from app.agent.constraints import extract

    assert getattr(extract(text)[0], field) == value


# ---------- dishes turned down, no repeated options ----------


def _open_veg(db, test=lambda d: True):
    """An open Bengaluru dish the default test profile (veg, peanut allergy) can have."""
    return find_dish(
        db, where=lambda d: d.veg_type == "veg" and "peanut" not in d.allergens and test(d)
    )


@pytest.mark.parametrize(
    ("text", "avoid"),
    [
        ("dosa vosa nhi khana, kuch full dinner batao", ["dosa"]),
        ("maine mana kara hai ki dosa nhi chahiye", ["dosa"]),
        ("not kadai paneer or pav bhaji", ["kadai paneer", "pav bhaji"]),
        ("no dosa, give me paneer", ["dosa"]),  # paneer is asked for, not turned down
        ("i don't want dosas", ["dosa"]),
        ("dosa hai ki nahi?", []),  # a question, not a no
        ("no egg please", []),  # an allergen, read as one
    ],  # fmt: skip
)
def test_extract_turned_down_dishes(db, text, avoid):
    from app.agent.constraints import extract
    from app.agent.intent import dish_words

    assert extract(text, dish_words(db))[0].avoid == avoid


def test_asking_for_the_dish_again_lifts_the_no(db):
    from app.agent.constraints import RequestConstraints, extract
    from app.agent.intent import dish_words

    said = RequestConstraints().merge(extract("dosa nahi chahiye", dish_words(db))[0])
    assert said.labels() == ["not dosa"]
    assert said.merge(extract("paneer tikka chahiye", dish_words(db))[0]).avoid == ["dosa"]
    assert said.merge(extract("ok, masala dosa de do", dish_words(db))[0]).avoid == []


def test_turned_down_dish_is_hidden_from_the_llm_and_the_cards(db):
    dosa = _open_veg(db, lambda d: "Dosa" in d.name)
    others = [
        _open_veg(db, lambda d: "Paneer" in d.name),
        _open_veg(db, lambda d: "Chole" in d.name),
    ]

    def offer(messages):
        names = [d["name"] for r in last_result(messages)["restaurants"] for d in r["dishes"]]
        assert names and not [n for n in names if "Dosa" in n]  # the LLM never sees one
        return call("show_options", dish_ids=[dosa.id, *(o.id for o in others)])

    with genie(call("search_restaurants", cuisine="South Indian"), offer) as (chat, _):
        events = chat.say("dosa vosa nhi khana, kuch aur dikhao")
        (cards,) = kinds(events, "options")
        ids = [o["dish_id"] for o in cards["options"]]
        assert ids[:2] == [o.id for o in others]  # the LLM's picks minus the dosa...
        assert len(ids) == 3 and not [o for o in cards["options"] if "Dosa" in o["name"]]
        assert "not dosa" in kinds(events, "constraints")[0]["labels"]  # ...then search results


def test_turned_down_dish_is_added_only_once_asked_for_again(db):
    dosa = _open_veg(db, lambda d: "Dosa" in d.name)
    steps = (
        call("add_to_cart", dish_id=dosa.id),
        AIMessage("You said no dosa, so I left it out."),
        call("add_to_cart", dish_id=dosa.id),
        AIMessage("Added."),
    )
    with genie(*steps) as (chat, _):
        events = chat.say("dosa nahi chahiye, kuch spicy do")
        (result,) = [r for r in kinds(events, "tool_result") if r["name"] == "add_to_cart"]
        assert result["result"]["error"] == "CHAT_RESTRICTION"
        events = chat.say(f"ok fine, {dosa.name.split(' (')[0]} hi de do")
        (result,) = [r for r in kinds(events, "tool_result") if r["name"] == "add_to_cart"]
        assert result["ok"], result


def test_more_options_are_new_dishes(db):
    dishes = []
    for _ in range(5):  # five different spicy dishes (not sizes of one): "something spicy"
        taken = {d.name.split(" (")[0] for d in dishes}
        dishes.append(
            _open_veg(db, lambda d, t=taken: d.name.split(" (")[0] not in t and d.spice_level >= 3)
        )
    a, b, c, d, e = dishes

    def more(messages):
        line = next(x for x in messages[0].content.splitlines() if "Options shown already" in x)
        assert all(x.name.split(" (")[0] in line for x in (a, b, c))
        assert d.name.split(" (")[0] not in line
        return call("show_options", dish_ids=[a.id, d.id, e.id])

    steps = (call("show_options", dish_ids=[a.id, b.id, c.id]), more,
             call("show_options", dish_ids=[a.id, b.id, c.id]))  # fmt: skip
    with genie(*steps) as (chat, _):
        chat.say("something spicy")
        (cards,) = kinds(chat.say("kuch aur option batao"), "options")
        assert [o["dish_id"] for o in cards["options"]] == [d.id, e.id]  # the repeat is dropped
        (cards,) = kinds(chat.say("show me the earlier ones again"), "options")
        assert len(cards["options"]) == 3  # all shown before: the user asked to see them again


def _sizes_of_one_dish(db):
    """Two or more sizes or restaurants of one dish the test profile can have (open, Bengaluru)."""
    rows = db.execute(
        select(Dish).join(Restaurant, Restaurant.id == Dish.restaurant_id)
        .where(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True)).order_by(Dish.id)
    ).scalars()  # fmt: skip
    groups: dict[str, list] = {}
    for dish in rows:
        if dish.veg_type == "veg" and "peanut" not in dish.allergens:
            groups.setdefault(dish.name.split(" (")[0], []).append(dish)
    return next(g for g in groups.values() if len(g) >= 3)


def test_one_dish_in_three_sizes_is_one_card_and_results_fill_the_rest(db):
    """The bug in the screenshot: Idli Sambar (Regular), (Combo), (Combo) as three 'options'."""
    same = _sizes_of_one_dish(db)
    name = same[0].name.split(" (")[0]
    steps = (call("search_restaurants"), call("show_options", dish_ids=[d.id for d in same[:3]]))
    with genie(*steps) as (chat, _):
        (cards,) = kinds(chat.say("kuch naya aur acha khana hai, 400 tak"), "options")
    names = [o["name"].split(" (")[0] for o in cards["options"]]
    assert names[0] == name and len(names) == 3 and len(set(names)) == 3, names


def test_a_dish_the_user_names_can_come_from_several_restaurants(db):
    same = _sizes_of_one_dish(db)
    places = list({d.restaurant_id: d for d in same}.values())[:2]  # one per restaurant
    name = same[0].name.split(" (")[0]
    with genie(call("show_options", dish_ids=[d.id for d in places])) as (chat, _):
        (cards,) = kinds(chat.say(f"{name} options from different places"), "options")
    assert [o["dish_id"] for o in cards["options"]] == [d.id for d in places]


def test_when_nothing_new_is_left_the_app_widens_the_search(db):
    """Turn 4 of the replay: the LLM re-sent the dishes it had already shown, and found nothing
    new. The app searches the whole city itself (no extra LLM call) and fills the cards."""
    a = _open_veg(db)
    steps = (call("show_options", dish_ids=[a.id]), call("show_options", dish_ids=[a.id]))
    with genie(*steps) as (chat, _):
        chat.say("something spicy")
        events = chat.say("aur dikhao kuch, koi naye restaurant se")
        (cards,) = kinds(events, "options")
    by_app = [c for c in kinds(events, "tool_call") if c.get("by") == "app"]
    assert [c["name"] for c in by_app] == ["search_restaurants"]  # shown in the trace
    names = [o["name"].split(" (")[0] for o in cards["options"]]
    assert len(names) == 3 and len(set(names)) == 3 and a.name.split(" (")[0] not in names


# ---------- fast path for option-card clicks, caching, timing ----------


def _two_veg_dishes(db):
    first = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg" and d.price < 300)
    other = find_dish(db, where=lambda d: not d.allergens and d.veg_type == "veg"
                      and d.restaurant_id != first.restaurant_id)  # fmt: skip
    return first, other


def test_card_click_skips_the_llm_and_keeps_the_quantity(db):
    dish, _ = _two_veg_dishes(db)
    with genie(call("show_options", dish_ids=[dish.id])) as (chat, model):
        chat.say("a paneer roll for two")
        events = chat.say(f"{dish.name} ({dish.id}), Some Restaurant")  # what a click sends
        assert model.steps == []  # no LLM call was made (the script would have failed)
        calls = [(c["name"], c["args"]) for c in kinds(events, "tool_call")]
        assert calls == [("add_to_cart", {"dish_id": dish.id, "qty": 2}), ("preview_order", {})]
        (card,) = kinds(events, "confirm")
        assert card["preview"]["items"][0]["qty"] == 2


def test_card_click_with_another_restaurants_cart_goes_to_the_llm(db):
    dish, other = _two_veg_dishes(db)
    steps = (call("add_to_cart", dish_id=other.id), AIMessage("Added."),
             call("show_options", dish_ids=[dish.id]),
             AIMessage("Your cart has another restaurant's food. Replace it?"))  # fmt: skip
    with genie(*steps) as (chat, model):
        chat.say("one paneer roll")
        chat.say("show me another paneer dish")
        events = chat.say(f"{dish.name} ({dish.id}), Some Restaurant")
        assert model.steps == []  # the LLM handled the click, so it can ask first
        assert not kinds(events, "confirm")


def test_identical_searches_in_one_message_run_once(db, monkeypatch):
    from app.tools import handlers

    real, calls = handlers.search_restaurants, []

    def counting(*args, **kwargs):
        calls.append(kwargs.get("query"))
        return real(*args, **kwargs)

    monkeypatch.setattr(handlers, "search_restaurants", counting)
    steps = (call("search_restaurants", query="dosa"), call("search_restaurants", query="dosa"),
             AIMessage("Here you go."))  # fmt: skip
    with genie(*steps) as (chat, _):
        chat.say("dosa please")
    assert calls == ["dosa"]


def test_done_event_reports_timings(db):
    with genie(AIMessage("Hello!")) as (chat, _):
        (done,) = [d for k, d in parse_sse(
            chat.client.post("/api/chat", json={"message": "paneer roll", "thread_id": "t-timing"},
                             headers=auth(chat.token)).text) if k == "done"]  # fmt: skip
    usage = done["usage"]
    assert usage["total_ms"] >= 0 and usage["first_token_ms"] is not None
    assert "llm_ms" in usage and usage["by_model"]


def test_genie_gets_time_and_weather_in_its_prompt_but_not_the_tool(db):
    seen = {}

    def reply(messages):
        seen["system"] = messages[0].content
        return AIMessage("It's a cold night, so here's something warm.")

    model = Scripted(steps=[reply])
    offered = []
    factory = lambda tools: offered.append(json.dumps(tools)) or model  # noqa: E731
    with TestClient(create_app(model_factory=factory)) as client:
        token = client.post("/api/eval/token", json={"diet": "veg", "city": "Pune"}).json()["token"]
        Chat(client, token).say("something warm for dinner under 400")

    season = suggestions.SEASONS[datetime.now(suggestions.IST).month]
    assert re.search(rf"Time now: .* IST, .* time: .*Pune: {season}", seen["system"])
    assert offered and all("get_meal_context" not in tools for tools in offered)


def test_llm_chain_order_and_override(monkeypatch):
    from app.agent import llm

    names = [name for _, name in llm.chain_order()]
    assert names[:2] == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]  # fast Gemini first
    assert names.index("openai/gpt-oss-120b") < names.index("gemini-4-hydrogen")  # slow last
    assert len(names) == len(set(names)) == 7
    monkeypatch.setattr(llm.settings, "llm_chain", "groq:qwen/qwen3.8-27b, gemini:gemini-3.5-flash")
    assert llm.chain_order() == [("groq", "qwen/qwen3.8-27b"), ("gemini", "gemini-3.5-flash")]


# ---------- ask or act: questions, and swaps the user chooses ----------


def _expect_question(messages):
    assert prompts.ASK in messages[0].content, "Genie acted instead of asking"
    return AIMessage("Aaj kya khane ka mann hai?")


def _expect_action(messages):
    assert prompts.ASK not in messages[0].content, "Genie asked instead of acting"
    return AIMessage("On it.")


@pytest.mark.parametrize(
    ("text", "asks"),
    [
        ("kuch accha sa khilao", True),
        ("hungry hu", True),
        ("something nice", True),
        ("kuch bhi suggest karo", False),  # handing the choice to Genie: options, no question
        ("surprise me", False),
        ("aap hi batao", False),
        ("kuch teekha chahiye", False),
    ],
)
def test_vague_messages_ask_unless_genie_is_asked_to_choose(db, text, asks):
    assert should_ask(text, vocabulary(db), has_context=False) is asks


def test_a_past_order_doesnt_stop_the_question_but_one_on_its_way_does(db):
    dish = _open_veg(db, lambda d: d.price < 300)
    steps = (call("add_to_cart", dish_id=dish.id), call("preview_order"),
             _expect_action, _expect_question)  # fmt: skip
    with genie(*steps) as (chat, _):
        chat.say(f"{dish.name} chahiye")
        assert kinds(chat.say("yes"), "order")
        chat.thread = uuid.uuid4().hex[:12]  # a new chat while the order is on its way
        chat.say("kab aayega?")  # resolved against that order: no question

        from datetime import timedelta

        db.expire_all()
        order = db.scalars(select(Order).order_by(Order.placed_at.desc())).first()
        order.placed_at -= timedelta(hours=3)  # delivered long ago
        db.commit()
        chat.thread = uuid.uuid4().hex[:12]
        chat.say("kuch accha sa khilao")  # a delivered order says nothing about tonight


def test_the_reply_to_our_question_is_never_asked_about_again(db):
    with genie(_expect_question, _expect_action) as (chat, _):
        chat.say("hi")
        chat.say("pata nahi")  # Genie chooses sensible defaults instead of a second question


@pytest.mark.parametrize(
    ("dish", "said", "instead_of", "named"),
    [
        ("Hyderabadi Chicken Biryani", "do chicken biryani bhej do", "", True),
        ("Paneer Biryani (Large)", "order 10 paneer biryanis", "", True),
        ("Dal Makhani", "paneer ki jagah dal makhani daal do", "Paneer Butter Masala", True),
        (
            "Kadai Paneer",
            "replace the paneer with something less spicy",
            "Paneer Butter Masala",
            False,
        ),  # fmt: skip
        ("Paneer Tikka Salad", "paneer chahiye", "", False),
    ],
)
def test_naming_a_dish(dish, said, instead_of, named):
    from app.agent.graph import _named

    assert _named(dish, said, instead_of) is named


def _swap_dishes(db):
    """A spicy dish the test profile can have, and two milder different dishes from its kitchen."""
    from app.agent.graph import _base

    def ok(d):
        return d.veg_type == "veg" and "peanut" not in d.allergens

    spicy = (
        select(Dish)
        .join(Restaurant)
        .where(Restaurant.city == "Bengaluru", Restaurant.is_open, Dish.spice_level >= 3)
    )
    for old in filter(ok, db.scalars(spicy)):
        milder = {}
        for d in filter(
            ok, db.scalars(select(Dish).where(Dish.restaurant_id == old.restaurant_id))
        ):
            if d.spice_level < old.spice_level and _base(d.name) != _base(old.name):
                milder.setdefault(_base(d.name), d)
        if len(milder) >= 2:
            return old, *list(milder.values())[:2]
    raise AssertionError("no spicy dish with two milder ones in the same kitchen")


def test_a_swap_the_user_didnt_choose_becomes_options(db):
    old, new, alt = _swap_dishes(db)
    steps = (
        call("add_to_cart", dish_id=old.id, qty=2), AIMessage("Added."),
        call("replace_cart_item", dish_id=old.id, new_dish_id=new.id),  # Genie choosing alone
        call("show_options", dish_ids=[new.id, alt.id, old.id], replaces=old.id),
    )  # fmt: skip
    with genie(*steps) as (chat, _):
        chat.say(f"2 {old.name} chahiye")
        events = chat.say("replace it with something less spicy")
        (swap,) = [r for r in kinds(events, "tool_result") if r["name"] == "replace_cart_item"]
        assert swap["result"]["error"] == "CHOOSE_FIRST"  # nothing changed
        (shown,) = kinds(events, "options")
        assert [o["dish_id"] for o in shown["options"]] == [new.id, alt.id]  # not the old dish
        assert all(o["replaces"] == old.id for o in shown["options"])
        assert not kinds(events, "confirm")

        place = shown["options"][0]["restaurant_name"]
        events = chat.say(f"{new.name} ({new.id}), {place}")  # a click on the first card
        names = [c["name"] for c in kinds(events, "tool_call")]
        assert names == ["replace_cart_item", "preview_order"]
        cart = kinds(events, "cart")[-1]
        assert [(i["dish_id"], i["qty"]) for i in cart["items"]] == [(new.id, 2)]
        assert kinds(events, "confirm")


def test_a_swap_to_a_dish_the_user_named_happens_straight_away(db):
    from app.agent.graph import _base

    old, new, _ = _swap_dishes(db)
    steps = (
        call("add_to_cart", dish_id=old.id), AIMessage("Added."),
        call("replace_cart_item", dish_id=old.id, new_dish_id=new.id), AIMessage("Swapped."),
    )  # fmt: skip
    with genie(*steps) as (chat, _):
        chat.say(f"{old.name} chahiye")
        events = chat.say(f"iski jagah {_base(new.name)} daal do")
        (swap,) = [r for r in kinds(events, "tool_result") if r["name"] == "replace_cart_item"]
        assert swap["ok"] is True
        assert [i["dish_id"] for i in kinds(events, "cart")[-1]["items"]] == [new.id]


@pytest.mark.parametrize(
    ("text", "spice"),
    [
        ("kuch teekha chahiye", (3, None)),
        ("isko kisi kam teekhe wale se badal do", (None, 2)),  # less spicy, not spicy
        ("kam spicy", (None, 2)),
        ("not too spicy", (None, 2)),
        ("zyada teekha nahi", (None, 2)),
        ("teekha nahi chahiye", (None, 2)),
        ("kam mirch wala", (None, 2)),
    ],
)
def test_less_spicy_is_never_read_as_spicy(text, spice):
    from app.agent.constraints import extract

    found = extract(text)[0]
    assert (found.min_spice, found.max_spice) == spice


def test_options_keep_to_the_price_and_spice_said_in_the_chat(db):
    fits = _open_veg(db, lambda d: d.price <= 250 and d.spice_level >= 3)
    dear = _open_veg(db, lambda d: d.price > 250 and d.spice_level >= 3)
    mild = _open_veg(db, lambda d: d.price <= 250 and d.spice_level <= 1)
    with genie(call("show_options", dish_ids=[dear.id, mild.id, fits.id])) as (chat, _):
        (shown,) = kinds(chat.say("kuch teekha chahiye 250 ke andar"), "options")
        assert [o["dish_id"] for o in shown["options"]] == [fits.id]


def test_a_swap_with_one_good_pick_gets_more_from_the_same_kitchen(db):
    old, new, alt = _swap_dishes(db)
    steps = (
        call("add_to_cart", dish_id=old.id), AIMessage("Added."),
        call("show_options", dish_ids=[new.id], replaces=old.id),
    )  # fmt: skip
    with genie(*steps) as (chat, _):
        chat.say(f"{old.name} chahiye")
        events = chat.say("isko kisi kam teekhe wale se badal do")
        menus = [c for c in kinds(events, "tool_call") if c["name"] == "get_menu"]
        assert menus and menus[0]["by"] == "app"
        (shown,) = kinds(events, "options")
        ids = [o["dish_id"] for o in shown["options"]]
        assert ids[0] == new.id and 2 <= len(ids) <= 3
        dishes = [db.get(Dish, i) for i in ids]
        assert all(d.restaurant_id == old.restaurant_id for d in dishes)
        assert all(d.spice_level <= 2 and d.id != old.id for d in dishes)  # "kam teekhe"


def test_genie_replies_in_the_language_of_the_latest_message(db):
    heard = []

    def reply(messages):
        heard.append(messages[-1].content)  # the user's latest message, as the LLM gets it
        return AIMessage("ok")

    with genie(reply, reply, reply) as (chat, _):
        chat.say("mujhe kuch meetha chahiye")
        chat.say("what are the open restaurants you have currently")  # switched to English
        chat.say("dosa junction 7")  # no language of its own: stays English
        history = chat.client.get(
            f"/api/chat/history?thread_id={chat.thread}", headers=auth(chat.token)
        ).json()
    assert heard[0].endswith("[Reply in Hinglish (Hindi written in Latin letters).]")
    assert heard[1].endswith("[Reply in English.]") and heard[2].endswith("[Reply in English.]")
    said = [m["text"] for m in history["messages"] if m["role"] == "user"]
    assert said[1] == "what are the open restaurants you have currently"  # the note isn't saved


# ---------- emptying the cart needs the user's yes ----------


def _cart(chat: Chat) -> list[str]:
    cart = chat.client.get("/api/cart", headers=auth(chat.token)).json()
    return [i["dish_id"] for i in cart["items"]]


def _two_in_cart(db):
    a, b, _ = _swap_dishes(db)  # two different dishes from one kitchen
    return (
        a,
        b,
        (call("add_to_cart", dish_id=a.id), call("add_to_cart", dish_id=b.id), AIMessage("Added.")),
    )


def test_clearing_the_cart_asks_first_and_a_yes_empties_it(db):
    a, b, adds = _two_in_cart(db)
    with genie(*adds, call("clear_cart")) as (chat, _):
        chat.say(f"add {a.name} and {b.name}")
        (card,) = kinds(chat.say("please clear my cart"), "confirm")
        assert card["kind"] == "clear_cart"
        assert a.name in card["question"] and b.name in card["question"]
        assert "which items to remove" in card["question"]  # everything, or only some
        assert _cart(chat) == [a.id, b.id]  # nothing removed before the yes
        events = chat.say(action="confirm")
        assert _cart(chat) == []
        assert "cart is empty" in "".join(t["text"] for t in kinds(events, "token"))


def test_keep_my_cart_keeps_it(db):
    a, b, adds = _two_in_cart(db)
    with genie(*adds, call("clear_cart")) as (chat, _):
        chat.say(f"add {a.name} and {b.name}")
        chat.say("please clear my cart")
        chat.say("no, keep my cart")
        assert _cart(chat) == [a.id, b.id]


def test_only_some_items_at_the_card_removes_just_those(db):
    a, b, adds = _two_in_cart(db)
    steps = (*adds, call("clear_cart"), call("update_cart_item", dish_id=b.id, qty=0),
             AIMessage("Removed it."))  # fmt: skip
    with genie(*steps) as (chat, _):
        chat.say(f"add {a.name} and {b.name}")
        chat.say("please clear my cart")
        chat.say(f"only remove the {b.name}")  # not a yes: back to Genie
        assert _cart(chat) == [a.id]


def test_switching_restaurants_asks_before_emptying_the_cart(db):
    a, _, _ = _swap_dishes(db)
    other = _open_veg(db, lambda d: d.restaurant_id != a.restaurant_id)
    place = db.get(Restaurant, other.restaurant_id).name
    steps = (call("add_to_cart", dish_id=a.id), AIMessage("Added."),
             call("add_to_cart", dish_id=other.id, replace_cart=True))  # fmt: skip
    with genie(*steps) as (chat, _):
        chat.say(f"add {a.name}")
        (card,) = kinds(chat.say(f"order {other.name} from {place} instead"), "confirm")
        assert card["kind"] == "clear_cart" and place in card["question"]
        assert _cart(chat) == [a.id]
        events = chat.say(action="confirm")  # yes: the new cart, then the usual order card
        assert _cart(chat) == [other.id]
        assert [c["kind"] for c in kinds(events, "confirm")] == ["confirm"]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("haan sab hata do", "yes"),
        ("clear everything", "yes"),
        ("yes", "yes"),
        ("rehne do", "no"),
        ("no, keep my cart", "no"),
        ("sirf dal makhani hatao", "other"),
        ("remove 2", "other"),
    ],
)
def test_classify_clear_reply(text, kind):
    from app.agent.intent import classify_clear_reply

    assert classify_clear_reply(text) == kind
