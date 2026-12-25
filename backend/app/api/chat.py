"""Genie over SSE, plus the small read-only endpoints the web app needs.

POST /api/chat streams events: token, tool_call, tool_result, cart, options, confirm, order,
error, done. A reply while a confirmation is pending resumes the graph (interrupt/resume).
"""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Command
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.agent import prompts
from app.agent.graph import ACK_QUESTION, GenieContext, _text
from app.auth.deps import CurrentUser, DbSession
from app.auth.jwt import bearer_token, decode_token
from app.config import settings
from app.db.models import ChatThread, User, as_utc, utcnow
from app.db.session import SessionLocal
from app.services import memory, suggestions
from app.tools import handlers
from app.tools.errors import TwiggyError
from app.tools.schemas import CartView, OrderTracking

log = logging.getLogger("genie.api")
router = APIRouter(prefix="/api", tags=["genie"])

ThreadId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


def token_user(authorization: Annotated[str | None, Header()] = None) -> tuple[uuid.UUID, str]:
    """User id and raw token, without holding a DB connection for the whole stream."""
    token = bearer_token(authorization)
    user_id = decode_token(token) if token else None
    if user_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing or invalid bearer token")
    return user_id, token


TokenUser = Annotated[tuple[uuid.UUID, str], Depends(token_user)]


class ChatRequest(BaseModel):
    message: str = Field(default="", max_length=1000)
    thread_id: ThreadId
    action: Literal["confirm", "cancel"] | None = Field(
        default=None, description="Confirm/Cancel buttons on a pending confirmation"
    )
    expects: str | None = Field(
        default=None,
        max_length=64,
        description="The id on the card the button belongs to (confirmation_id, or order_id for "
        "a cancel card). A click from a stale card, e.g. in another tab, is refused.",
    )


def _card_id(pending: dict) -> str | None:
    """The id a confirmation card's buttons are bound to."""
    if pending.get("card_id"):  # the "clear your cart?" card
        return pending["card_id"]
    if pending.get("kind") == "cancel_order":
        return pending["order"]["order_id"]
    return pending.get("confirmation_id") or (pending.get("preview") or {}).get("confirmation_id")


class ThreadSummary(BaseModel):
    thread_id: str
    title: str
    updated_at: datetime


def _config(user_id: uuid.UUID, thread_id: str) -> dict:
    # Namespaced by user: one user can never load another user's thread.
    # run_name / metadata only label LangSmith traces (when tracing is on).
    return {
        "configurable": {"thread_id": f"{user_id}:{thread_id}"},
        "run_name": "genie",
        "metadata": {"user_id": str(user_id), "thread": thread_id},
    }


def _touch_thread(user_id: uuid.UUID, thread_id: str, message: str) -> None:
    """Adds the thread to the user's chat list on its first message, then bumps its time."""
    with SessionLocal() as db:
        row = db.get(ChatThread, (user_id, thread_id))
        if row is None:
            title = message[:120] or "New chat"
            db.add(ChatThread(user_id=user_id, thread_id=thread_id, title=title))
        else:
            row.updated_at = utcnow()
        try:
            db.commit()
        except IntegrityError:  # two first messages at once: the other request added it
            db.rollback()


@router.post("/chat", response_class=EventSourceResponse)
async def chat(
    body: ChatRequest, request: Request, auth: TokenUser
) -> AsyncIterator[ServerSentEvent]:
    user_id, token = auth
    genie = request.app.state.genie
    config = _config(user_id, body.thread_id)
    ctx = GenieContext(
        app=request.app,
        token=token,
        user_id=str(user_id),
        model_factory=request.app.state.model_factory,
    )
    state = await genie.aget_state(config)
    pending = state.interrupts[0].value if state.interrupts else None
    if body.action and (pending is None or (body.expects and body.expects != _card_id(pending))):
        # A button from a card that is no longer the one waiting (answered, expired, another tab)
        stale = "That confirmation is no longer active. Check the latest card, or ask again."
        yield ServerSentEvent(event="error", data={"message": stale})
        yield ServerSentEvent(event="done", data={"usage": {}})
        return
    if pending is not None:
        graph_input = Command(resume={"text": body.message, "action": body.action})
    elif body.message.strip():
        graph_input = {"messages": [HumanMessage(body.message.strip())]}
    else:
        yield ServerSentEvent(event="error", data={"message": "Type a message first."})
        return
    await asyncio.to_thread(_touch_thread, user_id, body.thread_id, body.message.strip())
    started = time.perf_counter()
    first_event_ms = first_token_ms = None

    def since() -> int:
        return round((time.perf_counter() - started) * 1000)

    try:
        # One deadline for the whole message, so slow providers can't keep the user waiting.
        async with asyncio.timeout(settings.chat_deadline_seconds):
            async for mode, chunk in genie.astream(
                graph_input, config, context=ctx, stream_mode=["messages", "custom"]
            ):
                if mode == "custom":
                    first_event_ms = first_event_ms or since()
                    yield ServerSentEvent(event=chunk["type"], data=chunk["data"])
                    continue
                message, _ = chunk
                if message.name == ACK_QUESTION:  # already shown as a confirm card
                    continue
                if isinstance(message, AIMessage) and (text := _text(message)):
                    first_token_ms = first_token_ms or since()
                    yield ServerSentEvent(event="token", data={"text": text})
        for item in (await genie.aget_state(config)).interrupts:
            yield ServerSentEvent(event="confirm", data=item.value)
    except TimeoutError:
        log.warning("chat turn hit the %ss deadline", settings.chat_deadline_seconds)
        yield ServerSentEvent(event="error", data={"message": prompts.SLOW})
    except Exception:
        log.exception("chat turn failed")
        yield ServerSentEvent(event="error", data={"message": "Genie hit an error. Try again."})
    timing = {
        "first_event_ms": first_event_ms,
        "first_token_ms": first_token_ms,
        "total_ms": since(),
    }
    log.info("chat turn %s", timing | {k: ctx.usage.get(k) for k in ("calls", "llm_ms", "tool_ms")})
    yield ServerSentEvent(event="done", data={"usage": ctx.usage | timing})


@router.get("/chat/history")
async def chat_history(
    request: Request,
    auth: TokenUser,
    thread_id: Annotated[str, Query(pattern=r"^[A-Za-z0-9_-]{1,64}$")],
) -> dict:
    """The visible messages of a thread and any pending confirmation (after a page reload)."""
    state = await request.app.state.genie.aget_state(_config(auth[0], thread_id))
    messages = []
    for m in state.values.get("messages", []):
        if isinstance(m, HumanMessage):
            messages.append({"role": "user", "text": _text(m)})
        elif isinstance(m, AIMessage) and _text(m).strip():
            messages.append({"role": "assistant", "text": _text(m)})
    pending = [i.value for i in state.interrupts]
    return {"messages": messages, "pending": pending[0] if pending else None}


@router.get("/chat/threads", response_model=list[ThreadSummary])
def chat_threads(user: CurrentUser, db: DbSession) -> list[ThreadSummary]:
    """The user's conversations, newest first (the chat list in the web app)."""
    rows = db.scalars(
        select(ChatThread)
        .where(ChatThread.user_id == user.id)
        .order_by(ChatThread.updated_at.desc())
        .limit(50)
    )
    return [
        ThreadSummary(thread_id=r.thread_id, title=r.title, updated_at=as_utc(r.updated_at))
        for r in rows
    ]


@router.get("/memory")
def get_memory(user: CurrentUser, db: DbSession) -> dict:
    """What the user usually orders (G2): the web app offers it as "Your usual" on a new chat."""
    return {"usual": memory.preferences(db, user)}


@router.get("/now", response_model=suggestions.Moment)
def get_now(user: CurrentUser, db: DbSession) -> suggestions.Moment:
    """The meal, season and weather in the user's city, for the new-chat screen."""
    return suggestions.moment(db, user.city, user.default_budget)


@router.get("/cart", response_model=CartView)
def get_cart(user: CurrentUser, db: DbSession) -> CartView:
    return handlers.view_cart(db, user)


@router.get("/orders", response_model=list[OrderTracking])
def list_orders(user: CurrentUser, db: DbSession) -> list[OrderTracking]:
    return handlers.list_orders(db, user)


@router.get("/orders/latest", response_model=OrderTracking)
def latest_order(user: CurrentUser, db: DbSession) -> OrderTracking:
    return handlers.track_order(db, user)


DONE = ("DELIVERED", "CANCELLED")


def _track(user_id: uuid.UUID, order_id: str) -> dict:
    with SessionLocal() as db:
        user = db.get(User, user_id)
        return handlers.track_order(db, user, order_id).model_dump(mode="json")


@router.get("/orders/{order_id}/stream", response_class=EventSourceResponse)
async def order_stream(order_id: str, auth: TokenUser) -> AsyncIterator[ServerSentEvent]:
    """Live tracking (G3): a `status` event whenever the status or the minutes left change,
    until the order is delivered or cancelled. Status is computed from timestamps, so each
    check is one cheap read. Someone else's order gets an `error` event (NOT_FOUND)."""
    last = None
    while True:
        try:
            tracking = await asyncio.to_thread(_track, auth[0], order_id)
        except TwiggyError as e:
            yield ServerSentEvent(event="error", data=e.payload)
            return
        now = (tracking["status"], tracking["eta_remaining_minutes"])
        if now != last:
            last = now
            yield ServerSentEvent(event="status", data=tracking)
        if tracking["status"] in DONE:
            return
        await asyncio.sleep(settings.track_poll_seconds)


@router.get("/orders/{order_id}", response_model=OrderTracking)
def get_order(order_id: str, user: CurrentUser, db: DbSession) -> OrderTracking:
    return handlers.track_order(db, user, order_id)
