"""Genie: a LangGraph agent over our own MCP tools (ARCHITECTURE.md §9).

load_context -> ask (one clarifying question) -> END
             -> agent <-> tools
                             -> END            after show_options (the user picks next)
                             -> confirm_gate   after a successful preview_order
confirm_gate: interrupt() until the human says yes (and yes to each required ack), then
GRAPH CODE calls place_order. The LLM is never given place_order.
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
    budget: int | None
    pending: dict | None  # the preview waiting for the user's yes


# ---------- helpers ----------


def _text(message: AnyMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content if isinstance(p, dict))


def _recent(messages: list[AnyMessage]) -> list[AnyMessage]:
    """The last HISTORY messages, starting at a user message (never an orphan tool result)."""
    recent = messages[-HISTORY:]
    while recent and not isinstance(recent[0], HumanMessage):
        recent = recent[1:]
    return recent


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
        return {"profile": profile, "cart": cart, "order": order, "vocab": intent.vocabulary(db)}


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
    if name in ("place_order", "track_order", "cancel_order"):
        return f"{d['order_id'][:8]}: {d['status']}"
    if name == "show_options":
        return f"{len(d['options'])} option(s) shown"
    return "ok"


def _tool_message(call_id: str, name: str, result: ToolResult) -> ToolMessage:
    content = json.dumps(result.data, separators=(",", ":"), ensure_ascii=False, default=str)
    status = "success" if result.ok else "error"
    return ToolMessage(content=content, tool_call_id=call_id, name=name, status=status)


def _reply(answer: Any) -> tuple[str, str]:
    """(kind, text) from a resume value: buttons send an action, typed replies are classified."""
    answer = answer if isinstance(answer, dict) else {"text": str(answer)}
    text = (answer.get("text") or "").strip()
    action = answer.get("action")
    if action == "confirm":
        return "yes", text or "Yes, place it."
    if action == "cancel":
        return "no", text or "No, don't place it."
    return intent.classify_reply(text), text


# ---------- nodes ----------


async def load_context(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    snap = await asyncio.to_thread(_snapshot, runtime.context.user_id)
    get_stream_writer()({"type": "cart", "data": snap["cart"]})
    has_context = bool(snap["cart"]["items"] or snap["order"]) or len(state["messages"]) > 1
    ask = intent.should_ask(_text(state["messages"][-1]), snap["vocab"], has_context)
    now = datetime.now(IST).strftime("%a %H:%M")
    return Command(
        goto="ask" if ask else "agent",
        update={
            "context": prompts.context(snap["profile"], snap["cart"], snap["order"], now),
            "budget": snap["profile"]["default_budget"],
            "pending": None,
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
        message = AIMessage("I couldn't finish that. Could you say it more specifically?")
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
    shown: list[dict] = []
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
            else:
                result = await call_tool(session, name, args)
            write(
                {
                    "type": "tool_result",
                    "data": {
                        "id": call["id"],
                        "name": name,
                        "ok": result.ok,
                        "summary": _summary(name, result),
                        "result": result.data,
                    },
                }
            )
            if result.ok and name in CART_TOOLS:
                write({"type": "cart", "data": result.data})
            if result.ok and name == "preview_order":
                pending = result.data
            out.append(_tool_message(call["id"], name, result))

    said_something = bool(_text(ai).strip())
    if pending:
        if not said_something:
            out.append(
                AIMessage("Here's your order. Confirm to place it, or tell me what to change.")
            )
        return Command(goto="confirm_gate", update={"messages": out, "pending": pending})
    if shown:
        intro = next(
            (c["args"].get("intro") for c in ai.tool_calls if c["name"] == "show_options"), None
        )
        write({"type": "options", "data": {"intro": intro, "options": shown}})
        if not said_something:
            out.append(AIMessage(intro or "Here are a few options. Pick one and I'll add it."))
        return Command(goto=END, update={"messages": out})
    return Command(goto="agent", update={"messages": out})


async def confirm_gate(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    """Human in the loop. Code before each interrupt() re-runs on resume, so nothing with side
    effects happens until every answer is in."""
    preview = state["pending"]
    said: list[AnyMessage] = []

    kind, text = _reply(interrupt({"kind": "confirm", "preview": preview}))
    said.append(HumanMessage(text))
    acks: list[str] = []
    for ack in preview["required_acks"]:
        if kind != "yes":
            break
        question = prompts.ack_question(ack, preview["total"], state.get("budget"))
        said.append(AIMessage(question, name=ACK_QUESTION))  # history only; the card showed it
        kind, text = _reply(interrupt({"kind": "ack", "ack": ack, "question": question}))
        said.append(HumanMessage(text))
        acks.append(ack)

    if kind == "no":
        said.append(
            AIMessage("Okay, I haven't placed it. Your cart is saved if you change your mind.")
        )
        return Command(goto=END, update={"messages": said, "pending": None})
    if kind == "other":  # an edit, a question or a hesitant reply: back to the agent
        return Command(goto="agent", update={"messages": said, "pending": None})

    ctx = runtime.context
    write = get_stream_writer()
    args = {"confirmation_id": preview["confirmation_id"], "acks": acks}
    call_id = f"gate-{uuid.uuid4().hex[:8]}"
    write(
        {
            "type": "tool_call",
            "data": {"id": call_id, "name": "place_order", "args": args, "by": "app"},
        }
    )
    async with mcp_session(ctx.app, ctx.token) as session:
        result = await call_tool(session, "place_order", args)
        cart = await call_tool(session, "view_cart", {})
    write(
        {
            "type": "tool_result",
            "data": {
                "id": call_id,
                "name": "place_order",
                "ok": result.ok,
                "summary": _summary("place_order", result),
                "result": result.data,
            },
        }
    )
    write({"type": "cart", "data": cart.data})
    if result.ok:
        write({"type": "order", "data": result.data})
        said.append(AIMessage(prompts.placed_message(result.data)))
    else:
        said.append(AIMessage(prompts.failed_message(result.data)))
    return Command(goto=END, update={"messages": said, "pending": None})


def build_graph(checkpointer):
    graph = StateGraph(GenieState, context_schema=GenieContext)
    graph.add_node("load_context", load_context, destinations=("ask", "agent"))
    graph.add_node("ask", ask)
    graph.add_node("agent", agent, destinations=("tools", END))
    graph.add_node("tools", tools, destinations=("agent", "confirm_gate", END))
    graph.add_node("confirm_gate", confirm_gate, destinations=("agent", END))
    graph.add_edge(START, "load_context")
    graph.add_edge("ask", END)
    return graph.compile(checkpointer=checkpointer)
