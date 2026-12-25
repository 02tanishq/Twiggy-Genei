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
import functools
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from sqlalchemy import select

from app.agent import intent, prompts
from app.agent.constraints import RequestConstraints, avoids, extract
from app.agent.llm import LLMUnavailable, ModelFactory, record_usage
from app.agent.mcp_bridge import HIDDEN_FROM_LLM, ToolResult, call_tool, mcp_session, tool_specs
from app.db.models import Dish, Restaurant, User
from app.db.session import SessionLocal
from app.services import memory, suggestions
from app.services.hours import open_now
from app.tools import handlers
from app.tools.errors import TwiggyError
from app.tools.guardrails import diet_allows, dish_conflicts

log = logging.getLogger("genie")

MAX_LLM_CALLS = 8  # per user message: stops runaway tool loops
HISTORY = 30  # messages sent to the LLM
CART_TOOLS = {"add_to_cart", "update_cart_item", "replace_cart_item", "clear_cart", "view_cart"}
PICK_FIRST = (
    "The user sees these as cards. Add nothing to the cart until their reply names one (a dish, "
    "a restaurant or 'the first one'). If it doesn't (e.g. 'make it three'), ask which one. "
    "Options with 'replaces' are a swap: the pick is replace_cart_item, not add_to_cart."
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
    cache: dict = field(default_factory=dict)  # identical read-only tool calls within one message


class GenieState(MessagesState):
    context: str  # profile, cart and latest order, refreshed every turn
    budget: int | None  # the profile budget
    constraints: dict  # RequestConstraints said in the chat, kept until an order is placed
    profile_rules: dict  # the profile's diet and allergens (the tools enforce those)
    lang: str  # "en" or "hi" (Hinglish): the language of the app's own messages
    pending: dict | None  # the preview waiting for the user's yes
    pending_cancel: dict | None  # the order the LLM asked to cancel, waiting for the user's yes
    pending_clear: dict | None  # a cart the LLM asked to empty, waiting for the user's yes
    shown: list[dict]  # the option cards just shown (dish_id, restaurant_id), for a click
    seen: list[str]  # dish names shown as options in this chat, so they aren't repeated
    asked: bool  # the last turn was Genie's clarifying question: the reply is never asked about


# ---------- helpers ----------


def _reply_in(messages: list[AnyMessage], lang: str) -> list[AnyMessage]:
    """The reply language, repeated after the user's latest message for the LLM only (it isn't
    saved): models follow the language of the chat so far over a line in the system prompt."""
    last = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=None)
    if last is None:
        return messages
    note = f"\n\n[Reply in {prompts.LANGUAGE.get(lang, 'English')}.]"
    said = HumanMessage(_text(messages[last]) + note)
    return [*messages[:last], said, *messages[last + 1 :]]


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
    """Profile, cart, latest order, the time and weather, and the ask-or-act vocabulary."""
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
            "moment": suggestions.moment(db, user.city, user.default_budget),
            "vocab": intent.vocabulary(db),
        }


def _constraints(state: GenieState) -> RequestConstraints:
    return RequestConstraints(**(state.get("constraints") or {}))


def _dish_words() -> frozenset[str]:
    with SessionLocal() as db:  # queried once, then cached
        return intent.dish_words(db)


def _base(name: str) -> str:
    """A dish name without its size: sizes of one dish ("Kadai Paneer (Large)") are one dish."""
    return re.sub(r"\s*\(.*\)$", "", name)


_WORDS = re.compile(r"[a-z]+")


def _absorb(state: GenieState, text: str) -> RequestConstraints:
    """This message's constraints merged into the chat's ("start over" clears them)."""
    found, reset = extract(text, _dish_words())
    return (RequestConstraints() if reset else _constraints(state)).merge(found)


def _extra(state: GenieState) -> RequestConstraints:
    """The chat's constraints minus what the profile already enforces in the tools."""
    rules = state.get("profile_rules") or {"diet": "nonveg", "allergens": []}
    return _constraints(state).for_profile(rules["diet"], rules["allergens"])


def _within_limits(dish: Dish, c: RequestConstraints) -> bool:
    """Price and spice limits said in this chat ("250 ke andar", "kam teekha"): Genie's own
    suggestions keep to them (a cart over a price limit is asked about at the confirm card)."""
    if c.max_total and dish.price * (c.quantity or 1) > c.max_total:
        return False
    if c.min_spice is not None and dish.spice_level < c.min_spice:
        return False
    return c.max_spice is None or dish.spice_level <= c.max_spice


def _chat_conflicts(dish: Dish, extra: RequestConstraints) -> list[str]:
    """Why a dish breaks what the user said in this chat (allergens, diet, dishes turned down)."""
    out = [f"{dish.name} contains {a}" for a in dish.allergens if a in extra.allergens]
    if extra.diet and not diet_allows(extra.diet, dish):
        out.append(f"{dish.name} is not {extra.diet}")
    if avoids(dish.name, extra.avoid):
        out.append(f"the user said no {', '.join(extra.avoid)}")
    return out


def _chat_check(name: str, args: dict, user_id: str, extra: RequestConstraints) -> dict | None:
    """Graph code enforces the chat's hard restrictions before a cart change or a preview; the
    MCP tools keep enforcing the profile. Returns an error for the LLM, or None."""
    if not (extra.allergens or extra.diet or extra.avoid):
        return None
    with SessionLocal() as db:
        if name == "preview_order":
            # A dish turned down only stops new additions; what's in the cart stays the user's call.
            extra = extra.model_copy(update={"avoid": []})
            user = db.get(User, uuid.UUID(user_id))
            dishes = [d for _, d in handlers._lines(db, handlers._cart(db, user))]
        else:
            key = {"replace_cart_item": "new_dish_id"}.get(name, "dish_id")
            wanted = name in ("add_to_cart", "replace_cart_item") or (
                name == "update_cart_item" and (args.get("qty") or 0) > 0
            )
            dish = db.get(Dish, str(args.get(key, "")).strip().upper()) if wanted else None
            dishes = [dish] if dish else []
        conflicts = [c for d in dishes for c in _chat_conflicts(d, extra)]
    if not conflicts:
        return None
    return {
        "error": "CHAT_RESTRICTION",
        "message": f"Not allowed by what the user said in this chat: {'; '.join(conflicts)}. "
        "Nothing was changed. Choose a dish that fits, or ask the user.",
        "details": {"conflicts": conflicts},
    }


def _named(name: str, said: str, instead_of: str = "") -> bool:
    """The user named this dish: at least half the words of its name are in what they said
    (plurals count). Words it shares with the dish it would replace don't count."""
    words = set(_WORDS.findall(_base(name).lower())) - {"veg"}
    words -= set(_WORDS.findall(_base(instead_of).lower()))
    heard = set(_WORDS.findall(said.lower()))
    hits = [w for w in words if w in heard or f"{w}s" in heard]
    return bool(words) and 2 * len(hits) >= len(words)


def _unchosen_swap(args: dict, said: str, seen: list[dict]) -> dict | None:
    """A swap to a dish the user didn't choose (they didn't name it in this chat and it wasn't
    an option card): the choice is theirs, so Genie offers options instead. Returns the error."""
    with SessionLocal() as db:
        old = db.get(Dish, str(args.get("dish_id", "")).strip().upper())
        new = db.get(Dish, str(args.get("new_dish_id", "")).strip().upper())
        if old is None or new is None:
            return None  # the tool itself reports an unknown dish
        option = {"dish": _base(new.name), "restaurant": db.get(Restaurant, new.restaurant_id).name}
        if option in seen or _named(new.name, said, old.name):
            return None
        return {
            "error": "CHOOSE_FIRST",
            "message": f"The user didn't choose {new.name}: they didn't name it and it wasn't an "
            f"option. Nothing was changed. Call show_options with 2-3 candidates and "
            f"replaces={old.id}, then wait for their pick.",
        }


def _swap(user_id: str, dish_id: str | None) -> dict | None:
    """The cart dish that show_options(replaces=...) would swap out, and the one restaurant its
    options must come from when other dishes stay in the cart (a cart holds one restaurant)."""
    if not dish_id:
        return None
    with SessionLocal() as db:
        user = db.get(User, uuid.UUID(user_id))
        lines = [d for _, d in handlers._lines(db, handlers._cart(db, user))]
        old = next((d for d in lines if d.id == str(dish_id).strip().upper()), None)
        if old is None:
            return None
        others = any(d.id != old.id for d in lines)
        return {
            "dish_id": old.id,
            "name": old.name,
            "restaurant_id": old.restaurant_id,
            "only": old.restaurant_id if others else None,
        }


def _would_empty(user_id: str, name: str, args: dict) -> dict | None:
    """What this call would throw away: clear_cart, or add_to_cart(replace_cart) from another
    restaurant, on a cart with something in it. None if nothing would be lost."""
    if not (name == "clear_cart" or (name == "add_to_cart" and args.get("replace_cart"))):
        return None
    with SessionLocal() as db:
        user = db.get(User, uuid.UUID(user_id))
        cart = handlers.view_cart(db, user)
        if not cart.items:
            return None
        new_place = None
        if name == "add_to_cart":
            dish = db.get(Dish, str(args.get("dish_id", "")).strip().upper())
            if dish is None or dish.restaurant_id == cart.restaurant_id:
                return None  # nothing is emptied (an unknown dish fails in the tool anyway)
            new_place = db.get(Restaurant, dish.restaurant_id).name
        return {
            "restaurant_name": cart.restaurant_name,
            "items": [{"name": i.name, "qty": i.qty} for i in cart.items],
            "total": cart.subtotal,
            "new_restaurant": new_place,
        }


def _heard(state: GenieState, said: list[AnyMessage]) -> dict:
    """A reply at a card that goes back to Genie ("actually no dairy", "max 250 total") can add
    constraints and switch the language, like any message."""
    text = _text(said[-1])
    return {
        "constraints": _absorb(state, text).model_dump(),
        "lang": intent.reply_language(text, state.get("lang", "en")),
    }


def _seen(state: GenieState) -> list[dict]:
    """Options shown in this chat: {"dish", "restaurant"} (older chats kept dish names only)."""
    return [
        s if isinstance(s, dict) else {"dish": s, "restaurant": ""} for s in state.get("seen") or []
    ]


def _turn_pool(messages: list[AnyMessage]) -> list[str]:
    """Dish ids the LLM saw in this turn's search and menu results, latest results first."""
    ids: list[str] = []
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, ToolMessage) and message.name in ("search_restaurants", "get_menu"):
            try:
                data = json.loads(message.content)
            except ValueError:
                continue
            ids += [d["dish_id"] for r in data.get("restaurants", []) for d in r["dishes"]]
            ids += [d["dish_id"] for d in data.get("dishes_you_can_order", [])]
    return ids


_AGAIN = re.compile(r"\b(?:again|earlier|previous|first ones?|pehle wal[aeiy]|wapas|dobara)\b")


def _options(
    user_id: str,
    picks: list[str],
    extra: RequestConstraints,
    seen: list[dict] = (),
    pool: list[str] = (),
    asked: str = "",
    swap: dict | None = None,
) -> list[dict]:
    """Option cards for show_options, chosen in code from the LLM's picks, then from this turn's
    search results (`pool`), so a poor pick never means the same food again.

    Dropped: unknown, unsafe or closed dishes, and anything that breaks what the user said in
    this chat. One card per dish: other sizes or restaurants of a dish aren't new options, unless
    the user named that dish (`asked` is their message). Dishes shown earlier in this chat are
    skipped unless named or asked for again ("pehle wale"). Results from restaurants not shown
    yet come before the rest. For a swap (`swap`, from _swap) the dish being replaced isn't an
    option, and each option says which cart dish it replaces.
    """
    named = extract(asked, _dish_words())[0].wanted
    again = bool(_AGAIN.search(asked.lower()))
    shown_dishes = {s["dish"] for s in seen}
    shown_places = {s["restaurant"] for s in seen}
    picks = [str(i).strip().upper() for i in picks[:6]]
    ids = list(dict.fromkeys([*picks, *pool]))
    with SessionLocal() as db:
        user = db.get(User, uuid.UUID(user_id))
        dishes = {d.id: d for d in db.scalars(select(Dish).where(Dish.id.in_(ids)))}
        wanted_places = {d.restaurant_id for d in dishes.values()}
        places = {
            r.id: r for r in db.scalars(select(Restaurant).where(Restaurant.id.in_(wanted_places)))
        }
        allowed = [
            dishes[i]
            for i in ids
            if i in dishes
            and open_now(places[dishes[i].restaurant_id])
            and not dish_conflicts(dishes[i], user)
            and not _chat_conflicts(dishes[i], extra)
            and _within_limits(dishes[i], extra)
            and not (swap and _base(dishes[i].name) == _base(swap["name"]))
            and not (swap and swap["only"] and dishes[i].restaurant_id != swap["only"])
        ]

        chosen: list[Dish] = []

        def fits(dish: Dish) -> bool:
            base, by_name = _base(dish.name), avoids(dish.name, named)
            if base in shown_dishes and not (again or by_name):
                return False
            return not any(
                _base(c.name) == base and (c.restaurant_id == dish.restaurant_id or not by_name)
                for c in chosen
            )

        for tier in ("picked", "new place", "rest"):
            for dish in allowed:
                place = places[dish.restaurant_id]
                if len(chosen) == 3 or (tier == "picked") != (dish.id in picks):
                    continue
                if tier == "new place" and (  # a swap stays in the same kitchen first
                    place.id != swap["restaurant_id"]
                    if swap
                    else place.name in shown_places or place.id in {c.restaurant_id for c in chosen}
                ):
                    continue
                if fits(dish):
                    chosen.append(dish)
        return [
            {
                "dish_id": dish.id,
                "name": dish.name,
                "price": dish.price,
                "veg_type": dish.veg_type,
                "spice_level": dish.spice_level,
                "rating": dish.rating,
                "restaurant_id": dish.restaurant_id,
                "restaurant_name": places[dish.restaurant_id].name,
                "eta_minutes": dish.prep_minutes
                + handlers._travel(places[dish.restaurant_id], user),
                **({"replaces": swap["dish_id"]} if swap else {}),
            }
            for dish in chosen
        ]


def _summary(name: str, result: ToolResult) -> str:
    """One line for the tool trace."""
    d = result.data
    if not result.ok:
        return f"{d.get('error')}: {d.get('message', '')}"
    if d.get("awaiting_user_confirmation"):  # an intercepted cancel_order or cart-emptying call
        return "waiting for the user's yes"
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


DISH_KEYS = ("dish_id", "name", "price", "spice_level", "veg_type", "eta_minutes")
BIG_RESULTS = {"search_restaurants", "get_menu"}  # shortened once the user has moved on


def _for_llm(name: str, data: dict, avoid: list[str] = ()) -> dict:
    """What the LLM sees of a tool result: what it needs to choose and explain, nothing more.

    Leaves out restaurant descriptions (untrusted text, so the LLM never sees them) and lists
    dishes the user can't have only by name and reason, and leaves out dishes the user turned
    down in this chat ("no dosa"). The full result still goes to the web app's trace. Keeps
    requests small enough for free tiers (Groq allows 8,000 tokens a minute).
    """
    if "error" in data:
        keys = ("error", "message", "details", "suggestions")
        return {k: data[k] for k in keys if data.get(k)}
    if name == "search_restaurants":
        restaurants = [
            {
                **{k: r[k] for k in ("restaurant_id", "name", "cuisine", "rating", "eta_minutes")},
                "dishes": [
                    {k: d[k] for k in DISH_KEYS}
                    for d in r["matching_safe_dishes"]
                    if not avoids(d["name"], avoid)
                ],
            }
            for r in data["restaurants"]
        ]
        return {"count": data["count"], "note": data.get("note"), "restaurants": restaurants}
    if name == "get_menu":
        dishes = data["dishes"]
        return {
            **{k: data[k] for k in ("restaurant_id", "name", "cuisine", "is_open", "note")},
            "dishes_you_can_order": [
                {k: d[k] for k in DISH_KEYS}
                for d in dishes
                if d["allowed_for_user"] and not avoids(d["name"], avoid)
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


def _tool_message(
    call_id: str, name: str, result: ToolResult, avoid: list[str] = ()
) -> ToolMessage:
    data = _for_llm(name, result.data, avoid)
    content = json.dumps(data, separators=(",", ":"), ensure_ascii=False, default=str)
    status = "success" if result.ok else "error"
    # artifact: the one-line summary that replaces a big result in later turns
    artifact = _summary(name, result)
    return ToolMessage(content, tool_call_id=call_id, name=name, status=status, artifact=artifact)


def _reply(
    answer: Any, strict: bool = False, cancel: bool = False, clear: bool = False
) -> tuple[str, str]:
    """(kind, text) from a resume value: buttons send an action, typed replies are classified."""
    answer = answer if isinstance(answer, dict) else {"text": str(answer)}
    text = (answer.get("text") or "").strip()
    action = answer.get("action")
    yes, no = (
        ("Yes, cancel it.", "No, keep my order.")
        if cancel
        else ("Yes, clear my cart.", "No, keep my cart.")
        if clear
        else ("Yes, place it.", "No, don't place it.")
    )
    if action == "confirm":
        return "yes", text or yes
    if action == "cancel":
        return "no", text or no
    if cancel:
        return intent.classify_cancel_reply(text), text
    if clear:
        return intent.classify_clear_reply(text), text
    return intent.classify_reply(text, strict), text


def _ask(
    payload: dict,
    said: list[AnyMessage],
    strict: bool = False,
    cancel: bool = False,
    lang: str = "en",
    clear: bool = False,
) -> str:
    """interrupt() until the reply is clear. A soft approval ("sounds good") is asked again."""
    while True:
        kind, text = _reply(interrupt(payload), strict, cancel, clear)
        said.append(HumanMessage(text))
        if kind != "soft":
            return kind
        soft = prompts.text("soft_yes", lang)
        question = " ".join(filter(None, [soft, payload.get("question")]))
        said.append(AIMessage(soft, name=ACK_QUESTION))
        payload = {**payload, "question": question}


async def _app_call(ctx: GenieContext, name: str, args: dict, session=None) -> ToolResult:
    """A tool call made by graph code (after the user's yes, or to widen a search for option
    cards), shown in the trace as 'by app'."""
    write = get_stream_writer()
    call_id = f"app-{uuid.uuid4().hex[:8]}"
    write({"type": "tool_call", "data": {"id": call_id, "name": name, "args": args, "by": "app"}})
    if session is None:
        async with mcp_session(ctx.app, ctx.token) as session:
            result = await call_tool(session, name, args)
    else:
        result = await call_tool(session, name, args)
    summary = _summary(name, result)
    data = {"id": call_id, "name": name, "ok": result.ok, "summary": summary, "result": result.data}
    write({"type": "tool_result", "data": data})
    return result


# ---------- nodes ----------


async def load_context(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    snap = await asyncio.to_thread(_snapshot, runtime.context.user_id)
    get_stream_writer()({"type": "cart", "data": snap["cart"]})
    text = _text(state["messages"][-1])
    found, reset = extract(text, _dish_words())
    # What a vague message ("kuch accha sa", "make it two") can be resolved against: the cart, an
    # order on its way, an earlier request in this chat, or our question just before. A past
    # order that has arrived or was cancelled doesn't say what they want now.
    order = snap["order"]
    earlier = [_text(m) for m in state["messages"][:-1] if m.type == "human"]
    # A stated restriction ("something without dairy", "under 300") is something to act on;
    # a bare quantity ("make it two" in a new chat) still needs a question.
    bare = found.model_copy(update={"quantity": None, "wanted": []})
    has_context = (
        bool(snap["cart"]["items"])
        or bool(order and order["status"] not in ("DELIVERED", "CANCELLED"))
        or bool(state.get("asked"))
        or any(intent.actionable(t, snap["vocab"]) for t in earlier)
        or bare != RequestConstraints()
    )
    ask = intent.should_ask(text, snap["vocab"], has_context)
    lang = intent.reply_language(text, state.get("lang", "en"))  # in code, not by the LLM
    profile = snap["profile"]
    constraints = _absorb(state, text)
    request = constraints.for_profile(profile["diet"], profile["allergens"])
    get_stream_writer()({"type": "constraints", "data": {"labels": request.labels()}})
    picked = _picked(text, state.get("shown") or [], snap["cart"])
    seen = [] if reset else _seen(state)
    return Command(
        goto="pick" if picked else ("ask" if ask else "agent"),
        update={
            "context": prompts.context(
                profile,
                snap["cart"],
                snap["order"],
                snap["moment"].line(),
                snap["memory"],
                lang,
                request.describe(),
                seen,
            ),
            "budget": profile["default_budget"],
            "constraints": constraints.model_dump(),
            "profile_rules": {"diet": profile["diet"], "allergens": profile["allergens"]},
            "lang": lang,
            "pending": None,
            "pending_cancel": None,
            "pending_clear": None,
            "shown": (state.get("shown") or []) if picked else [],  # pick reads them
            "seen": seen,
            "asked": False,
        },
    )


_CARD_PICK = re.compile(r"\((D\d{4})\)")


def _picked(text: str, shown: list[dict], cart: dict) -> str | None:
    """The dish id when the message is a click on an option card just shown, and adding it
    can't switch restaurants (a cart from another restaurant goes to the LLM to ask). A swap
    card needs its dish still in the cart, and the cart's restaurant unless that's the only dish."""
    match = _CARD_PICK.search(text)
    option = next((o for o in shown if match and o["dish_id"] == match.group(1)), None)
    if option is None:
        return None
    in_cart = [i["dish_id"] for i in cart["items"]]
    same_place = cart["restaurant_id"] == option["restaurant_id"]
    if option.get("replaces"):
        ok = option["replaces"] in in_cart and (same_place or in_cart == [option["replaces"]])
    else:
        ok = not in_cart or same_place
    return option["dish_id"] if ok else None


async def pick(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    """A click on an option card: the app already knows the dish, so graph code makes the calls
    (add it, then preview) instead of asking the LLM to rediscover it. They run through the
    tools node like any other call: same MCP guardrails, chat restrictions and confirm gate."""
    dish_id = _CARD_PICK.search(_text(state["messages"][-1])).group(1)
    option = next((o for o in state.get("shown") or [] if o["dish_id"] == dish_id), {})
    if option.get("replaces"):  # a swap card: same quantity, new dish
        args = {"dish_id": option["replaces"], "new_dish_id": dish_id}
        first = {"name": "replace_cart_item", "args": args, "id": f"pick-{dish_id}"}
    else:
        qty = _constraints(state).quantity or 1  # "for two", "10 biryanis" in the request
        args = {"dish_id": dish_id, "qty": qty}
        first = {"name": "add_to_cart", "args": args, "id": f"pick-{dish_id}"}
    calls = [first, {"name": "preview_order", "args": {}, "id": f"pick-{dish_id}-preview"}]
    return Command(goto="tools", update={"messages": [AIMessage("", tool_calls=calls)]})


async def _timed_llm(model, messages: list[AnyMessage], ctx: GenieContext) -> AIMessage:
    """One LLM call, with its time and provider fallbacks added to the turn's usage."""
    started = time.perf_counter()
    try:
        return await model.ainvoke(messages)
    finally:
        usage = ctx.usage
        usage["llm_ms"] = usage.get("llm_ms", 0) + round((time.perf_counter() - started) * 1000)
        usage["fallbacks"] = usage.get("fallbacks", 0) + getattr(model, "fallbacks", 0)


async def ask(state: GenieState, runtime: Runtime[GenieContext]) -> dict:
    ctx = runtime.context
    system = prompts.SYSTEM.format(context=state["context"]) + "\n\n" + prompts.ASK
    try:
        model = ctx.model_factory(None)
        history = _reply_in(_recent(state["messages"]), state.get("lang", "en"))
        message = await _timed_llm(model, [SystemMessage(system), *history], ctx)
        record_usage(message, ctx.usage)
    except LLMUnavailable:
        message = AIMessage(prompts.text("question", state.get("lang", "en")))
    except Exception:
        log.exception("clarifying question failed; using the fixed one")
        message = AIMessage(prompts.text("question", state.get("lang", "en")))
    return {"messages": [message], "asked": True}


async def agent(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    ctx = runtime.context
    if ctx.usage.get("calls", 0) >= MAX_LLM_CALLS:
        message = AIMessage(prompts.text("stuck", state.get("lang", "en")))
        return Command(goto=END, update={"messages": [message]})
    system = prompts.SYSTEM.format(context=state["context"])
    try:
        specs = await tool_specs(ctx.app, ctx.token)
        model = ctx.model_factory([*specs, prompts.SHOW_OPTIONS])
        history = _reply_in(_recent(state["messages"]), state.get("lang", "en"))
        message = await _timed_llm(model, [SystemMessage(system), *history], ctx)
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
    pending_clear = None
    shown: list[dict] = []
    limit = _constraints(state).max_total
    extra = _extra(state)
    said = " ".join(_text(m) for m in state["messages"] if m.type == "human")  # this chat
    async with mcp_session(ctx.app, ctx.token) as session:
        for call in ai.tool_calls:
            name, args = call["name"], call.get("args") or {}
            write({"type": "tool_call", "data": {"id": call["id"], "name": name, "args": args}})
            if pending_clear is not None:  # the user hasn't answered about the cart yet
                result = ToolResult(
                    False,
                    {
                        "error": "NOT_RUN",
                        "message": "Waiting for the user to answer about emptying the cart.",
                    },
                )
            elif not call["id"].startswith("clear-") and (  # "clear-": run after their yes
                emptied := await asyncio.to_thread(_would_empty, ctx.user_id, name, args)
            ):
                call_info = {"name": name, "args": args}
                pending_clear = {**emptied, "call": call_info, "card_id": uuid.uuid4().hex[:12]}
                result = ToolResult(True, {"awaiting_user_confirmation": True})
            elif name == "show_options":
                ids = args.get("dish_ids") or []
                pool = _turn_pool([*state["messages"], *out])
                asked = _text(next(m for m in reversed(state["messages"]) if m.type == "human"))
                swap = await asyncio.to_thread(_swap, ctx.user_id, args.get("replaces"))
                choose = functools.partial(
                    _options, ctx.user_id, ids, extra, _seen(state), swap=swap
                )
                shown = await asyncio.to_thread(choose, pool, asked)
                if swap and len(shown) < 2:  # a swap is a choice: more from the same kitchen
                    kitchen = {"restaurant_id": swap["restaurant_id"]}
                    menu = await _app_call(ctx, "get_menu", kitchen, session)
                    listed = (menu.data.get("dishes") or []) if menu.ok else []
                    more = [d["dish_id"] for d in listed if d["allowed_for_user"]]
                    shown = await asyncio.to_thread(choose, [*pool, *more], asked)
                if not shown:  # nothing new in what the LLM found: widen the search in code
                    c = _constraints(state)
                    wide = {"limit": 30, "max_price": c.max_total, "max_eta_minutes": c.max_eta,
                            "min_spice": c.min_spice, "max_spice": c.max_spice}  # fmt: skip
                    wide = {k: v for k, v in wide.items() if v is not None}
                    found = await _app_call(ctx, "search_restaurants", wide, session)
                    more = [
                        d["dish_id"]
                        for r in (found.data.get("restaurants") or [] if found.ok else [])
                        for d in r["matching_safe_dishes"]
                    ]
                    shown = await asyncio.to_thread(choose, [*pool, *more], asked)
                result = ToolResult(bool(shown), {"options": shown, "next_step": PICK_FIRST})
                if not shown:
                    result.data = {
                        "error": "NO_NEW_OPTIONS",
                        "message": "Nothing new fits: every open, safe dish within this chat's "
                        "limits was shown already. Tell the user, and offer to relax a limit or "
                        "show the earlier options again.",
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
            elif blocked := await asyncio.to_thread(_chat_check, name, args, ctx.user_id, extra):
                result = ToolResult(False, blocked)
            elif (
                name == "replace_cart_item"
                and not call["id"].startswith("pick-")  # a click on a swap card is a choice
                and (blocked := await asyncio.to_thread(_unchosen_swap, args, said, _seen(state)))
            ):
                result = ToolResult(False, blocked)
            else:
                key = (name, json.dumps(args, sort_keys=True))
                started = time.perf_counter()
                if name in ("search_restaurants", "get_menu") and key in ctx.cache:
                    result = ctx.cache[key]  # the same call earlier in this message
                else:
                    result = await call_tool(session, name, args)
                    if name in ("search_restaurants", "get_menu") and result.ok:
                        ctx.cache[key] = result
                elapsed = round((time.perf_counter() - started) * 1000)
                ctx.usage["tool_ms"] = ctx.usage.get("tool_ms", 0) + elapsed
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
            if result.ok and name in CART_TOOLS and not pending_clear:
                write({"type": "cart", "data": result.data})
            if result.ok and name == "preview_order":
                pending = dict(result.data)
                warnings = list(pending["warnings"])
                if limit and pending["total"] > limit:  # shown on the card, asked in the gate
                    warnings.append(f"₹{pending['total']:,} is above the ₹{limit:,} you asked for.")
                if extra.max_eta and pending["eta_minutes"] > extra.max_eta:
                    warnings.append(
                        f"Arrives in about {pending['eta_minutes']} min, later than the "
                        f"{extra.max_eta} min you asked for."
                    )
                pending["warnings"] = warnings
            out.append(_tool_message(call["id"], name, result, extra.avoid))

    said_something = bool(_text(ai).strip())
    if pending_clear:
        if not said_something:  # the card asks the question; history keeps the turn order
            question = prompts.clear_question(pending_clear, state.get("lang", "en"))
            out.append(AIMessage(question, name=ACK_QUESTION))
        return Command(goto="clear_gate", update={"messages": out, "pending_clear": pending_clear})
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
        keys = ("dish_id", "restaurant_id", "replaces")
        cards = [{k: o[k] for k in keys if k in o} for o in shown]
        seen = _seen(state)
        for o in shown:
            entry = {"dish": _base(o["name"]), "restaurant": o["restaurant_name"]}
            seen += [entry] if entry not in seen else []
        return Command(goto=END, update={"messages": out, "shown": cards, "seen": seen})
    return Command(goto="agent", update={"messages": out})


async def confirm_gate(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    """Human in the loop. Code before each interrupt() re-runs on resume, so nothing with side
    effects happens until every answer is in."""
    preview = state["pending"]
    limit = _constraints(state).max_total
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
        payload = {
            "kind": "ack",
            "ack": ack,
            "question": question,
            "confirmation_id": preview["confirmation_id"],  # binds the card's buttons to it
        }
        kind = _ask(payload, said, True, lang=lang)
        if ack != prompts.OVER_LIMIT:
            acks.append(ack)

    if kind == "no":
        said.append(AIMessage(prompts.text("not_placed", lang)))
        return Command(goto=END, update={"messages": said, "pending": None})
    if kind == "other":  # an edit, a question or a hesitant reply: back to the agent
        return Command(
            goto="agent", update={"messages": said, "pending": None, **_heard(state, said)}
        )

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
        update["constraints"] = {}  # that request is done: its constraints too
        update["seen"] = []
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
        update = {"messages": said, "pending_cancel": None, **_heard(state, said)}
        return Command(goto="agent", update=update)
    result = await _app_call(runtime.context, "cancel_order", {"order_id": order["order_id"]})
    said.append(AIMessage(prompts.cancelled_message(result.data, lang)))
    return Command(goto=END, update={"messages": said, "pending_cancel": None})


async def clear_gate(state: GenieState, runtime: Runtime[GenieContext]) -> Command:
    """The LLM asked to empty the cart (or to switch restaurants, which empties it): only the
    user's yes does it. "Only remove the dal" goes back to Genie to remove just that."""
    clear = state["pending_clear"]
    lang = state.get("lang", "en")
    said: list[AnyMessage] = []
    cart = {k: clear[k] for k in ("restaurant_name", "items", "total", "new_restaurant")}
    question = prompts.clear_question(clear, lang)
    payload = {
        "kind": "clear_cart",
        "card_id": clear["card_id"],
        "cart": cart,
        "question": question,
    }
    kind = _ask(payload, said, lang=lang, clear=True)
    if kind == "no":
        said.append(AIMessage(prompts.text("cart_kept", lang)))
        return Command(goto=END, update={"messages": said, "pending_clear": None})
    if kind == "other":
        update = {"messages": said, "pending_clear": None, **_heard(state, said)}
        return Command(goto="agent", update=update)
    call = clear["call"]
    if call["name"] == "clear_cart":
        result = await _app_call(runtime.context, "clear_cart", {})
        if result.ok:
            get_stream_writer()({"type": "cart", "data": result.data})
        said.append(AIMessage(prompts.text("cleared" if result.ok else "stuck", lang)))
        return Command(goto=END, update={"messages": said, "pending_clear": None})
    # Switching restaurants: the new dish goes in, then the usual preview and confirm card.
    tag = uuid.uuid4().hex[:6]
    calls = [
        {"name": "add_to_cart", "args": call["args"], "id": f"clear-{tag}"},
        {"name": "preview_order", "args": {}, "id": f"clear-{tag}-preview"},
    ]
    update = {"messages": [*said, AIMessage("", tool_calls=calls)], "pending_clear": None}
    return Command(goto="tools", update=update)


def build_graph(checkpointer):
    graph = StateGraph(GenieState, context_schema=GenieContext)
    graph.add_node("load_context", load_context, destinations=("ask", "agent", "pick"))
    graph.add_node("pick", pick, destinations=("tools",))
    graph.add_node("ask", ask)
    graph.add_node("agent", agent, destinations=("tools", END))
    graph.add_node(
        "tools", tools, destinations=("agent", "confirm_gate", "cancel_gate", "clear_gate", END)
    )
    graph.add_node("confirm_gate", confirm_gate, destinations=("agent", END))
    graph.add_node("cancel_gate", cancel_gate, destinations=("agent", END))
    graph.add_node("clear_gate", clear_gate, destinations=("agent", "tools", END))
    graph.add_edge(START, "load_context")
    graph.add_edge("ask", END)
    return graph.compile(checkpointer=checkpointer)
