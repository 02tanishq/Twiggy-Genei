"""Genie: a LangGraph agent over our own MCP tools (ARCHITECTURE.md §9).

load_context -> ask (one clarifying question) -> END
             -> agent <-> tools
                             -> END            after show_options (the user picks next)
                             -> confirm_gate   after a successful preview_order
                             -> cancel_gate    when the LLM asks to cancel an order
confirm_gate: interrupt() until the human says yes (and yes to each extra question), then
GRAPH CODE calls place_order. The LLM is never given place_order, and its cancel_order calls
only ever reach the user as a question: cancel_gate cancels after their yes.
"""

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from app.agent import intent, prompts
from app.agent.llm import LLMUnavailable, ModelFactory, record_usage
from app.agent.mcp_bridge import HIDDEN_FROM_LLM, ToolResult, call_tool, mcp_session, tool_specs
from app.db.models import Dish, Restaurant, User
from app.db.session import SessionLocal
from app.services import memory, suggestions
from app.tools import handlers
from app.tools.errors import TwiggyError
from app.tools.guardrails import dish_conflicts

log = logging.getLogger("genie")

MAX_LLM_CALLS = 8  # per user message: stops runaway tool loops
HISTORY = 30  # messages sent to the LLM
CART_TOOLS = {"add_to_cart", "update_cart_item", "clear_cart", "view_cart"}
IST = ZoneInfo("Asia/Kolkata")
PICK_FIRST = (
    "The user sees these as cards. Add nothing to the cart until their reply names one (a dish, "
    "a restaurant or 'the first one'). If it doesn't (e.g. 'make it three'), ask which one."
)
ACK_QUESTION = "ack_question"  # name of ack questions kept in history (not re-streamed)


@dataclass
class GenieContext:
    """Per-request runtime data. Never checkpointed (the token must not be stored)."""

    app: Any  # the ASGI app, for in-process MCP calls
    token: str
    user_id: str
    model_factory: ModelFactory
    usage: dict = field(default_factory=dict)


class GenieState(MessagesState):
    context: str  # profile, cart and latest order, refreshed every turn
    budget: int | None  # the profile budget
    stated_limit: int | None  # "under 300" in the chat: kept until an order is placed
    lang: str  # "en" or "hi" (Hinglish): the language of the app's own messages
    pending: dict | None  # the preview waiting for the user's yes
    pending_cancel: dict | None  # the order the LLM asked to cancel, waiting for the user's yes


# ---------- helpers ----------


def _text(message: AnyMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content if isinstance(p, dict))


def _recent(messages: list[AnyMessage]) -> list[AnyMessage]:
    """The last HISTORY messages, starting at a user message (never an orphan tool result).

    Search and menu results from earlier turns become their one-line summary: the cart, the
    latest order and the profile are in the system prompt every turn anyway.
    """
    recent = messages[-HISTORY:]
    while recent and not isinstance(recent[0], HumanMessage):
        recent = recent[1:]
    last_user = max((i for i, m in enumerate(recent) if isinstance(m, HumanMessage)), default=0)
    return [
        ToolMessage(
            f"[earlier result, shortened: {m.artifact or m.name}]",
            tool_call_id=m.tool_call_id,
            name=m.name,
        )
        if i < last_user and isinstance(m, ToolMessage) and m.name in BIG_RESULTS
        else m
        for i, m in enumerate(recent)
    ]


def _snapshot(user_id: str) -> dict:
    """Profile, cart, latest order and the ask-or-act vocabulary (read-only)."""
    with SessionLocal() as db:
        user = db.get(User, uuid.UUID(user_id))
        cart = handlers.view_cart(db, user).model_dump(mode="json")
        try:
            order = handlers.track_order(db, user).model_dump(mode="json")
        except TwiggyError:
            order = None
        profile = {
            k: getattr(user, k)
            for k in ("diet", "allergens", "avoid", "city", "default_budget", "address_text")
        }
        return {
            "profile": profile,
            "cart": cart,
            "order": order,
            "memory": memory.preferences(db, user),
            "vocab": intent.vocabulary(db),
        }


def _options(user_id: str, dish_ids: list[str]) -> list[dict]:
    """Option cards for show_options. Unknown, unsafe or closed dishes are dropped in code."""
    out = []
    with SessionLocal() as db:
        user = db.get(User, uuid.UUID(user_id))
        for dish_id in dish_ids[:3]:
            dish = db.get(Dish, str(dish_id).strip().upper())
            if dish is None or dish_conflicts(dish, user):
                continue
            restaurant = db.get(Restaurant, dish.restaurant_id)
            if not restaurant.is_open:
                continue
            out.append(
                {
                    "dish_id": dish.id,
                    "name": dish.name,
                    "price": dish.price,
                    "veg_type": dish.veg_type,
                    "spice_level": dish.spice_level,
                    "rating": dish.rating,
                    "restaurant_id": restaurant.id,
                    "restaurant_name": restaurant.name,
                    "eta_minutes": dish.prep_minutes + handlers._travel(restaurant, user),
                }
            )
    return out


def _summary(name: str, result: ToolResult) -> str:
    """One line for the tool trace."""
    d = result.data
    if not result.ok:
        return f"{d.get('error')}: {d.get('message', '')}"
    if name == "search_restaurants":
        return f"{d['count']} restaurant(s)" + (f". {d['note']}" if d.get("note") else "")
    if name == "get_menu":
        return f"{d['name']}: {d['allowed_count']} of {len(d['dishes'])} dishes fit you"
    if name in CART_TOOLS:
        return f"{d['item_count']} item(s), Rs {d['subtotal']}"
    if name == "preview_order":
        return f"Rs {d['total']}, ETA {d['eta_minutes']} min, acks {d['required_acks'] or 'none'}"
    if d.get("awaiting_user_confirmation"):  # an intercepted cancel_order
        return "waiting for the user's yes"
    if name in ("place_order", "track_order", "cancel_order"):
        return f"{d['order_id'][:8]}: {d['status']}"
    if name == "show_options":
        return f"{len(d['options'])} option(s) shown"
    return "ok"


DISH_KEYS = ("dish_id", "name", "price", "spice_level", "veg_type", "eta_minutes")
BIG_RESULTS = {"search_restaurants", "get_menu"}  # shortened once the user has moved on


def _for_llm(name: str, data: dict) -> dict:
    """What the LLM sees of a tool result: what it needs to choose and explain, nothing more.

    Leaves out restaurant descriptions (untrusted text, so the LLM never sees them) and lists
    dishes the user can't have only by name and reason. The full result still goes to the web
    app's trace. Keeps requests small enough for free tiers (Groq allows 8,000 tokens a minute).
    """
    if "error" in data:
        keys = ("error", "message", "details", "suggestions")
        return {k: data[k] for k in keys if data.get(k)}
    if name == "search_restaurants":
        restaurants = [
            {
                **{k: r[k] for k in ("restaurant_id", "name", "cuisine", "rating", "eta_minutes")},
                "dishes": [{k: d[k] for k in DISH_KEYS} for d in r["matching_safe_dishes"]],
            }
            for r in data["restaurants"]
        ]
        return {"count": data["count"], "note": data.get("note"), "restaurants": restaurants}
    if name == "get_menu":
        dishes = data["dishes"]
        return {
            **{k: data[k] for k in ("restaurant_id", "name", "cuisine", "is_open", "note")},
            "dishes_you_can_order": [
                {k: d[k] for k in DISH_KEYS} for d in dishes if d["allowed_for_user"]
            ],
            "not_for_this_user": [
                f"{d['name']}: {', '.join(d['conflicts'])}"
                for d in dishes
                if not d["allowed_for_user"]
            ][:10],
        }
    if name == "track_order":
        return {k: v for k, v in data.items() if k != "timeline"}
    return data


def _tool_message(call_id: str, name: str, result: ToolResult) -> ToolMessage:
    data = _for_llm(name, result.data)
    content = json.dumps(data, separators=(",", ":"), ensure_ascii=False, default=str)
    status = "success" if result.ok else "error"
    # artifact: the one-line summary that replaces a big result in later turns
    artifact = _summary(name, result)
    return ToolMessage(content, tool_call_id=call_id, name=name, status=status, artifact=artifact)


def _reply(answer: Any, strict: bool = False, cancel: bool = False) -> tuple[str, str]:
    """(kind, text) from a resume value: buttons send an action, typed replies are classified."""
    answer = answer if isinstance(answer, dict) else {"text": str(answer)}
    text = (answer.get("text") or "").strip()
    action = answer.get("action")
    if action == "confirm":
        return "yes", text or ("Yes, cancel it." if cancel else "Yes, place it.")
    if action == "cancel":
        return "no", text or ("No, keep my order." if cancel else "No, don't place it.")
    if cancel:
        return intent.classify_cancel_reply(text), text
    return intent.classify_reply(text, strict), text


def _ask(
    payload: dict,
    said: list[AnyMessage],
    strict: bool = False,
    cancel: bool = False,
    lang: str = "en",
) -> str:
    """interrupt() until the reply is clear. A soft approval ("sounds good") is asked again."""
    while True:
        kind, text = _reply(interrupt(payload), strict, cancel)
        said.append(HumanMessage(text))
        if kind != "soft":
            return kind
        soft = prompts.text("soft_yes", lang)
        question = " ".join(filter(None, [soft, payload.get("question")]))
        said.append(AIMessage(soft, name=ACK_QUESTION))
        payload = {**payload, "question": question}


async def _app_call(ctx: GenieContext, name: str, args: dict) -> ToolResult:
    """A tool call made by graph code after the user's yes, shown in the trace as 'by app'."""
    write = get_stream_writer()
    call_id = f"gate-{uuid.uuid4().hex[:8]}"
    write({"type": "tool_call", "data": {"id": call_id, "name": name, "args": args, "by": "app"}})
    async with mcp_session(ctx.app, ctx.token) as session:
        result = await call_tool(session, name, args)
    summary = _summary(name, result)
    data = {"id": call_id, "name": name, "ok": result.ok, "summary": summary, "result": result.data}
    write({"type": "tool_result", "data": data})
    return result


# ---------- nodes ----------


async def load_context(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    snap = await asyncio.to_thread(_snapshot, runtime.context.user_id)
    get_stream_writer()({"type": "cart", "data": snap["cart"]})
    has_context = bool(snap["cart"]["items"] or snap["order"]) or len(state["messages"]) > 1
    text = _text(state["messages"][-1])
    ask = intent.should_ask(text, snap["vocab"], has_context)
    lang = intent.reply_language(text, state.get("lang", "en"))  # in code, not by the LLM
    meal, fits = suggestions.meal_now()
    now = f"{datetime.now(IST):%a %H:%M} IST, {meal} time: {fits}"
    return Command(
        goto="ask" if ask else "agent",
        update={
            "context": prompts.context(
                snap["profile"], snap["cart"], snap["order"], now, snap["memory"], lang
            ),
            "budget": snap["profile"]["default_budget"],
            "stated_limit": intent.stated_budget(text) or state.get("stated_limit"),
            "lang": lang,
            "pending": None,
            "pending_cancel": None,
        },
    )


async def ask(state: GenieState, runtime: Runtime[GenieContext]) -> dict:
    ctx = runtime.context
    system = prompts.SYSTEM.format(context=state["context"]) + "\n\n" + prompts.ASK
    try:
        model = ctx.model_factory(None)
        message = await model.ainvoke([SystemMessage(system), *_recent(state["messages"])])
        record_usage(message, ctx.usage)
    except LLMUnavailable:
        message = AIMessage(prompts.FALLBACK_QUESTION)
    except Exception:
        log.exception("clarifying question failed; using the fixed one")
        message = AIMessage(prompts.FALLBACK_QUESTION)
    return {"messages": [message]}


async def agent(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    ctx = runtime.context
    if ctx.usage.get("calls", 0) >= MAX_LLM_CALLS:
        message = AIMessage(prompts.text("stuck", state.get("lang", "en")))
        return Command(goto=END, update={"messages": [message]})
    system = prompts.SYSTEM.format(context=state["context"])
    try:
        specs = await tool_specs(ctx.app, ctx.token)
        model = ctx.model_factory([*specs, prompts.SHOW_OPTIONS])
        message = await model.ainvoke([SystemMessage(system), *_recent(state["messages"])])
    except LLMUnavailable:
        message = AIMessage(prompts.NO_LLM)
    except Exception:
        log.exception("LLM call failed on every provider")
        message = AIMessage(prompts.NO_LLM)
    else:
        record_usage(message, ctx.usage)
    goto = "tools" if getattr(message, "tool_calls", None) else END
    return Command(goto=goto, update={"messages": [message]})


async def tools(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    ctx = runtime.context
    write = get_stream_writer()
    ai = state["messages"][-1]
    out: list[AnyMessage] = []
    pending = None
    pending_cancel = None
    shown: list[dict] = []
    limit = state.get("stated_limit")
    async with mcp_session(ctx.app, ctx.token) as session:
        for call in ai.tool_calls:
            name, args = call["name"], call.get("args") or {}
            write({"type": "tool_call", "data": {"id": call["id"], "name": name, "args": args}})
            if name == "show_options":
                shown = await asyncio.to_thread(_options, ctx.user_id, args.get("dish_ids") or [])
                result = ToolResult(bool(shown), {"options": shown, "next_step": PICK_FIRST})
                if not shown:
                    result.data = {
                        "error": "NO_VALID_OPTIONS",
                        "message": "None of those dishes is open and safe for this user. "
                        "Pick dish_ids from search results.",
                    }
            elif name in HIDDEN_FROM_LLM:
                result = ToolResult(
                    False,
                    {
                        "error": "NOT_ALLOWED",
                        "message": f"{name} isn't available to you. Call preview_order: the "
                        "app places the order after the user confirms.",
                    },
                )
            elif name == "cancel_order":
                # Cancelling can't be undone: ask the user first (cancel_gate) if it can happen.
                order = await call_tool(session, "track_order", args)
                if order.ok and order.data["cancellable"]:
                    keys = ("order_id", "restaurant_name", "items", "total", "status")
                    pending_cancel = {k: order.data[k] for k in keys}
                    result = ToolResult(True, {"awaiting_user_confirmation": True, **args})
                else:  # it will fail (not found, or too late) without side effects
                    result = await call_tool(session, name, args)
            else:
                result = await call_tool(session, name, args)
            summary = _summary(name, result)
            write(
                {
                    "type": "tool_result",
                    "data": {
                        "id": call["id"],
                        "name": name,
                        "ok": result.ok,
                        "summary": summary,
                        "result": result.data,
                    },
                }
            )
            if result.ok and name in CART_TOOLS:
                write({"type": "cart", "data": result.data})
            if result.ok and name == "preview_order":
                pending = dict(result.data)
                if limit and pending["total"] > limit:  # shown on the card, asked in the gate
                    pending["warnings"] = [
                        *pending["warnings"],
                        f"₹{pending['total']:,} is above the ₹{limit:,} you asked for.",
                    ]
            out.append(_tool_message(call["id"], name, result))

    said_something = bool(_text(ai).strip())
    if pending:
        if not said_something:
            out.append(AIMessage(prompts.text("preview_ready", state.get("lang", "en"))))
        return Command(goto="confirm_gate", update={"messages": out, "pending": pending})
    if pending_cancel:
        if not said_something:  # the card asks the question; history keeps the turn order
            question = prompts.cancel_question(pending_cancel, state.get("lang", "en"))
            out.append(AIMessage(question, name=ACK_QUESTION))
        return Command(
            goto="cancel_gate", update={"messages": out, "pending_cancel": pending_cancel}
        )
    if shown:
        intro = next(
            (c["args"].get("intro") for c in ai.tool_calls if c["name"] == "show_options"), None
        )
        write({"type": "options", "data": {"intro": intro, "options": shown}})
        if not said_something:
            out.append(AIMessage(intro or prompts.text("options", state.get("lang", "en"))))
        return Command(goto=END, update={"messages": out})
    return Command(goto="agent", update={"messages": out})


async def confirm_gate(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    """Human in the loop. Code before each interrupt() re-runs on resume, so nothing with side
    effects happens until every answer is in."""
    preview = state["pending"]
    limit = state.get("stated_limit")
    lang = state.get("lang", "en")
    said: list[AnyMessage] = []

    kind = _ask({"kind": "confirm", "preview": preview}, said, lang=lang)
    # Extra questions, each needing its own explicit yes ("ok" or "great" isn't enough here):
    # a limit stated in the chat (checked by Genie), then the server's required acks.
    over_limit = [prompts.OVER_LIMIT] if limit and preview["total"] > limit else []
    acks: list[str] = []
    for ack in over_limit + preview["required_acks"]:
        if kind != "yes":
            break
        question = prompts.ack_question(ack, preview["total"], state.get("budget"), limit, lang)
        said.append(AIMessage(question, name=ACK_QUESTION))  # history only; the card showed it
        kind = _ask({"kind": "ack", "ack": ack, "question": question}, said, True, lang=lang)
        if ack != prompts.OVER_LIMIT:
            acks.append(ack)

    if kind == "no":
        said.append(AIMessage(prompts.text("not_placed", lang)))
        return Command(goto=END, update={"messages": said, "pending": None})
    if kind == "other":  # an edit, a question or a hesitant reply: back to the agent
        return Command(goto="agent", update={"messages": said, "pending": None})

    ctx = runtime.context
    args = {"confirmation_id": preview["confirmation_id"], "acks": acks}
    result = await _app_call(ctx, "place_order", args)
    async with mcp_session(ctx.app, ctx.token) as session:
        cart = await call_tool(session, "view_cart", {})
    write = get_stream_writer()
    write({"type": "cart", "data": cart.data})
    update: dict = {"messages": said, "pending": None}
    if result.ok:
        write({"type": "order", "data": result.data})
        said.append(AIMessage(prompts.placed_message(result.data, lang)))
        update["stated_limit"] = None  # that request is done
    else:
        said.append(AIMessage(prompts.failed_message(result.data, lang)))
    return Command(goto=END, update=update)


async def cancel_gate(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    """The LLM asked to cancel an order: only the user's yes makes graph code do it."""
    order = state["pending_cancel"]
    lang = state.get("lang", "en")
    said: list[AnyMessage] = []
    question = prompts.cancel_question(order, lang)
    payload = {"kind": "cancel_order", "order": order, "question": question}
    kind = _ask(payload, said, cancel=True, lang=lang)
    if kind == "no":
        said.append(AIMessage(prompts.text("kept", lang)))
        return Command(goto=END, update={"messages": said, "pending_cancel": None})
    if kind == "other":
        return Command(goto="agent", update={"messages": said, "pending_cancel": None})
    result = await _app_call(runtime.context, "cancel_order", {"order_id": order["order_id"]})
    said.append(AIMessage(prompts.cancelled_message(result.data, lang)))
    return Command(goto=END, update={"messages": said, "pending_cancel": None})


def build_graph(checkpointer):
    graph = StateGraph(GenieState, context_schema=GenieContext)
    graph.add_node("load_context", load_context, destinations=("ask", "agent"))
    graph.add_node("ask", ask)
    graph.add_node("agent", agent, destinations=("tools", END))
    graph.add_node("tools", tools, destinations=("agent", "confirm_gate", "cancel_gate", END))
    graph.add_node("confirm_gate", confirm_gate, destinations=("agent", END))
    graph.add_node("cancel_gate", cancel_gate, destinations=("agent", END))
    graph.add_edge(START, "load_context")
    graph.add_edge("ask", END)
    return graph.compile(checkpointer=checkpointer)
