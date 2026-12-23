"""Genie over SSE, plus the small read-only endpoints the web app needs.

POST /api/chat streams events: token, tool_call, tool_result, cart, options, confirm, order,
error, done. A reply while a confirmation is pending resumes the graph (interrupt/resume).
"""

import asyncio
import logging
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

from app.agent.graph import ACK_QUESTION, GenieContext, _text
from app.auth.deps import CurrentUser, DbSession
from app.auth.jwt import bearer_token, decode_token
from app.db.models import ChatThread, as_utc, utcnow
from app.db.session import SessionLocal
from app.tools import handlers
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


class ThreadSummary(BaseModel):
    thread_id: str
    title: str
    updated_at: datetime


def _config(user_id: uuid.UUID, thread_id: str) -> dict:
    # Namespaced by user: one user can never load another user's thread.
    return {"configurable": {"thread_id": f"{user_id}:{thread_id}"}}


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
    if state.interrupts:
        graph_input = Command(resume={"text": body.message, "action": body.action})
    elif body.message.strip():
        graph_input = {"messages": [HumanMessage(body.message.strip())]}
    else:
        yield ServerSentEvent(event="error", data={"message": "Type a message first."})
        return
    await asyncio.to_thread(_touch_thread, user_id, body.thread_id, body.message.strip())
    try:
        async for mode, chunk in genie.astream(
            graph_input, config, context=ctx, stream_mode=["messages", "custom"]
        ):
            if mode == "custom":
                yield ServerSentEvent(event=chunk["type"], data=chunk["data"])
                continue
            message, _ = chunk
            if message.name == ACK_QUESTION:  # already shown as a confirm card
                continue
            if isinstance(message, AIMessage) and (text := _text(message)):
                yield ServerSentEvent(event="token", data={"text": text})
        for item in (await genie.aget_state(config)).interrupts:
            yield ServerSentEvent(event="confirm", data=item.value)
    except Exception:
        log.exception("chat turn failed")
        yield ServerSentEvent(event="error", data={"message": "Genie hit an error. Try again."})
    yield ServerSentEvent(event="done", data={"usage": ctx.usage})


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


@router.get("/cart", response_model=CartView)
def get_cart(user: CurrentUser, db: DbSession) -> CartView:
    return handlers.view_cart(db, user)


@router.get("/orders", response_model=list[OrderTracking])
def list_orders(user: CurrentUser, db: DbSession) -> list[OrderTracking]:
    return handlers.list_orders(db, user)


@router.get("/orders/latest", response_model=OrderTracking)
def latest_order(user: CurrentUser, db: DbSession) -> OrderTracking:
    return handlers.track_order(db, user)


@router.get("/orders/{order_id}", response_model=OrderTracking)
def get_order(order_id: str, user: CurrentUser, db: DbSession) -> OrderTracking:
    return handlers.track_order(db, user, order_id)
