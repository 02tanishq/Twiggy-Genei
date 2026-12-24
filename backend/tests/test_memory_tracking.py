"""G2 preference memory ("your usual") and G3 live order tracking (SSE)."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.agent.prompts import usual_text
from app.config import settings
from app.db.models import Order, User, utcnow
from app.main import create_app
from app.tools import handlers
from tests.conftest import auth
from tests.test_mcp_traps import find_dish

LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


@pytest.fixture
def app_client():
    with TestClient(create_app()) as c:
        yield c


def new_user(client, **profile) -> tuple[str, uuid.UUID]:
    body = {"diet": "veg", "city": "Bengaluru", **profile}
    token = client.post("/api/eval/token", json=body).json()["token"]
    return token, uuid.UUID(client.get("/api/me", headers=auth(token)).json()["id"])


def order(db, user_id: uuid.UUID, dish_id: str, qty: int = 1) -> str:
    user = db.get(User, user_id)
    handlers.add_to_cart(db, user, dish_id, qty, replace_cart=True)
    preview = handlers.preview_order(db, user)
    return handlers.place_order(db, user, preview.confirmation_id, preview.required_acks).order_id


def usual(client, token):
    return client.get("/api/memory", headers=auth(token)).json()["usual"]


# ---------- G2 ----------


def test_usual_comes_from_repeated_orders(app_client, db):
    dosa = find_dish(db, where=lambda d: d.veg_type == "veg" and not d.allergens)
    other = find_dish(
        db, where=lambda d: d.veg_type == "veg" and not d.allergens and d.id != dosa.id
    )
    token, user_id = new_user(app_client)
    assert usual(app_client, token) is None

    order(db, user_id, other.id)
    last = usual(app_client, token)
    assert (last["kind"], last["dish_id"]) == ("last", other.id)  # nothing repeated yet

    order(db, user_id, dosa.id, qty=2)
    order(db, user_id, dosa.id, qty=2)
    mine = usual(app_client, token)
    assert (mine["kind"], mine["dish_id"], mine["qty"], mine["times"]) == ("usual", dosa.id, 2, 2)
    assert "in 2 of their 3 orders" in usual_text(mine)


def test_cancelled_orders_are_not_the_usual(app_client, db):
    dish = find_dish(db, where=lambda d: d.veg_type == "veg" and not d.allergens)
    token, user_id = new_user(app_client)
    for _ in range(2):
        cancelled = db.get(Order, uuid.UUID(order(db, user_id, dish.id)))
        cancelled.cancelled_at = utcnow()
    db.commit()
    assert usual(app_client, token) is None


# ---------- G3 ----------


def events(body: str) -> list[tuple[str, dict]]:
    out = []
    for block in body.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields:
            out.append((fields["event"], json.loads(fields["data"])))
    return out


def test_order_stream_follows_the_order_to_delivery(app_client, db, monkeypatch):
    monkeypatch.setattr(settings, "sim_speed", 2000)  # ~40 simulated minutes in about a second
    monkeypatch.setattr(settings, "track_poll_seconds", 0.02)
    dish = find_dish(db, where=lambda d: d.veg_type == "veg" and not d.allergens)
    token, user_id = new_user(app_client)
    order_id = order(db, user_id, dish.id)

    r = app_client.get(f"/api/orders/{order_id}/stream", headers=auth(token))
    assert r.headers["content-type"].startswith("text/event-stream")
    statuses = [data["status"] for kind, data in events(r.text) if kind == "status"]
    assert statuses[-1] == "DELIVERED"  # the stream ends by itself
    seen = list(dict.fromkeys(statuses))
    assert seen == sorted(seen, key=LIFECYCLE.index)  # only ever moves forward


def test_order_stream_is_private(app_client, db):
    dish = find_dish(db, where=lambda d: d.veg_type == "veg" and not d.allergens)
    _, user_id = new_user(app_client)
    order_id = order(db, user_id, dish.id)
    stranger, _ = new_user(app_client)
    r = app_client.get(f"/api/orders/{order_id}/stream", headers=auth(stranger))
    assert events(r.text) == [("error", events(r.text)[0][1])]
    assert events(r.text)[0][1]["error"] == "NOT_FOUND"
    assert app_client.get(f"/api/orders/{order_id}/stream").status_code == 401


# ---------- time-of-day suggestions ----------


@pytest.mark.parametrize(
    ("hour", "meal"),
    [
        (4, "late-night"),
        (5, "breakfast"),
        (11, "lunch"),
        (16, "evening snack"),
        (20, "dinner"),
        (23, "late-night"),
    ],  # fmt: skip
)
def test_meal_follows_the_clock_in_india(hour, meal):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.services.suggestions import meal_now

    assert meal_now(datetime(2026, 12, 24, hour, 30, tzinfo=ZoneInfo("Asia/Kolkata")))[0] == meal


def test_usual_is_most_frequent_and_last_order_is_most_recent(app_client, db):
    dosa = find_dish(db, where=lambda d: d.veg_type == "veg" and not d.allergens)
    biryani = find_dish(
        db, where=lambda d: d.veg_type == "veg" and not d.allergens and d.id != dosa.id
    )
    token, user_id = new_user(app_client)
    order(db, user_id, dosa.id)  # Monday
    order(db, user_id, dosa.id)  # Tuesday
    order(db, user_id, biryani.id, qty=2)  # Wednesday
    memory = app_client.get("/api/memory", headers=auth(token)).json()["usual"]
    assert memory["kind"] == "usual" and memory["dish_id"] == dosa.id  # "my usual"
    assert [(i["dish_id"], i["qty"]) for i in memory["last_order"]["items"]] == [(biryani.id, 2)]


def test_memory_is_private(app_client, db):
    dish = find_dish(db, where=lambda d: d.veg_type == "veg" and not d.allergens)
    _, user_id = new_user(app_client)
    order(db, user_id, dish.id)
    stranger, _ = new_user(app_client)
    assert app_client.get("/api/memory", headers=auth(stranger)).json() == {"usual": None}
