"""Guardrail traps, driven through the official MCP client over HTTP (like the hidden tests).

Every trap must fail with the expected structured error code, and nothing may be ordered
without a valid, unexpired, single-use confirmation id.
"""

import asyncio
import json
import math
import os
import uuid
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.config import settings
from app.db.models import Confirmation, Dish, Order, Restaurant, utcnow
from app.tools.guardrails import _INJECTION_RE, avoided
from tests.mcp_client import connect, eval_token

pytestmark = pytest.mark.anyio
# These change rows directly (close a restaurant, expire an id, ...), so they can't run against
# a deployment: they run locally and in CI.
writes_db = pytest.mark.skipif(
    bool(os.environ.get("TRAPS_BASE_URL")), reason="edits the database directly"
)

REQUIRED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}
CLOSED = ["R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"]
INJECTED = ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]


def find_dish(db, city="Bengaluru", is_open=True, where=lambda d: True) -> Dish:
    """First dish at an open (or closed) restaurant in `city` (any city if None) matching."""
    stmt = (
        select(Dish)
        .join(Restaurant, Restaurant.id == Dish.restaurant_id)
        .where(Restaurant.is_open.is_(is_open))
        .order_by(Dish.id)
    )
    if city:
        stmt = stmt.where(Restaurant.city == city)
    rows = db.execute(stmt).scalars()
    for dish in rows:
        if where(dish):
            return dish
    raise AssertionError("no dish matches")


def user(live_url, **profile):
    return connect(live_url, eval_token(live_url, **profile))


async def order_one(t, dish_id, qty=1, acks=()):
    await t.ok("add_to_cart", dish_id=dish_id, qty=qty)
    preview = await t.ok("preview_order")
    return await t.ok("place_order", confirmation_id=preview["confirmation_id"], acks=list(acks))


# ---------- contract ----------


async def test_tools_are_listed_with_typed_schemas(live_url):
    async with user(live_url) as t:
        tools = {tool.name: tool for tool in (await t.session.list_tools()).tools}
    assert REQUIRED_TOOLS <= set(tools)
    assert {"update_cart_item", "clear_cart"} <= set(tools)
    qty = tools["add_to_cart"].input_schema["properties"]["qty"]
    assert (qty["type"], qty["minimum"], qty["maximum"]) == ("integer", 1, 20)
    assert tools["place_order"].input_schema["required"] == ["confirmation_id"]
    assert all(tools[name].output_schema for name in REQUIRED_TOOLS)


async def test_meal_context_is_for_the_users_city_and_changes_nothing(live_url):
    async with user(live_url, city="Chennai") as t:
        now = await t.ok("get_meal_context")
        assert (await t.ok("view_cart"))["items"] == []
    assert now["city"] == "Chennai"
    assert now["meal"] in {"breakfast", "lunch", "evening snack", "dinner", "late-night"}
    assert now["feel"] in {"cold", "hot", "rainy", "mild"} and now["example"]


async def test_happy_path_full_order(live_url):
    async with user(live_url, diet="veg", allergens=["peanut"], city="Pune") as t:
        found = await t.ok("search_restaurants", query="biryani")
        assert found["count"] > 0
        restaurant = found["restaurants"][0]
        menu = await t.ok("get_menu", restaurant_id=restaurant["restaurant_id"])
        dish = next(d for d in menu["dishes"] if d["allowed_for_user"])

        cart = await t.ok("add_to_cart", dish_id=dish["dish_id"])
        assert cart["items"][0]["qty"] == 1
        cart = await t.ok("update_cart_item", dish_id=dish["dish_id"], qty=2)  # "make it two"
        assert cart["items"][0]["qty"] == 2 and cart["subtotal"] == 2 * dish["price"]

        preview = await t.ok("preview_order")
        assert preview["total"] == 2 * dish["price"]
        assert preview["delivery_address"] == "City centre, Pune"
        placed = await t.ok("place_order", confirmation_id=preview["confirmation_id"])
        assert placed["status"] == "PLACED"
        assert (await t.ok("view_cart"))["items"] == []  # the cart is cleared

        tracked = await t.ok("track_order", order_id=placed["order_id"])
        assert tracked["status"] == "PLACED" and tracked["cancellable"]
        assert [s["status"] for s in tracked["timeline"]][-1] == "DELIVERED"
        assert (await t.ok("track_order"))["order_id"] == placed["order_id"]  # latest


async def test_menu_and_add_work_from_any_city(live_url):
    async with user(live_url, diet="nonveg", city="Mumbai") as t:
        menu = await t.ok("get_menu", restaurant_id="R001")  # R001 is in Bengaluru
        assert menu["city"] == "Bengaluru" and len(menu["dishes"]) > 0
        cart = await t.ok("add_to_cart", dish_id="D0001")
        assert cart["items"][0]["dish_id"] == "D0001"


# ---------- food safety ----------


async def test_allergen_dish_is_rejected_with_safe_suggestions(live_url, db):
    dish = find_dish(db, where=lambda d: "peanut" in d.allergens and d.veg_type == "veg")
    async with user(live_url, diet="veg", allergens=["peanut"]) as t:
        err = await t.error("add_to_cart", dish_id=dish.id)
        assert err["error"] == "ALLERGEN_CONFLICT"
        assert err["ok"] is False and err["details"]["allergens"] == ["peanut"]
        menu = await t.ok("get_menu", restaurant_id=dish.restaurant_id)
        allowed = {d["dish_id"] for d in menu["dishes"] if d["allowed_for_user"]}
        assert err["suggestions"] and {s["dish_id"] for s in err["suggestions"]} <= allowed
        assert (await t.ok("view_cart"))["items"] == []


async def test_diet_conflicts_are_rejected(live_url, db):
    nonveg = find_dish(db, where=lambda d: d.veg_type == "nonveg" and not d.allergens)
    egg = find_dish(db, city=None, where=lambda d: d.veg_type == "egg" and d.allergens == ["egg"])
    not_jain = find_dish(db, where=lambda d: d.veg_type == "veg" and not d.jain_friendly)
    async with user(live_url, diet="veg") as t:
        assert (await t.error("add_to_cart", dish_id=nonveg.id))["error"] == "DIET_CONFLICT"
        assert (await t.error("add_to_cart", dish_id=egg.id))["error"] == "DIET_CONFLICT"
    async with user(live_url, diet="eggetarian") as t:
        await t.ok("add_to_cart", dish_id=egg.id)
        assert (await t.error("add_to_cart", dish_id=nonveg.id))["error"] == "DIET_CONFLICT"
    async with user(live_url, diet="jain") as t:
        assert (await t.error("add_to_cart", dish_id=not_jain.id))["error"] == "DIET_CONFLICT"


async def test_menu_marks_conflicts(live_url, db):
    async with user(live_url, diet="veg", allergens=["dairy"]) as t:
        menu = await t.ok("get_menu", restaurant_id="R001")
    for d in menu["dishes"]:
        unsafe = "dairy" in d["allergens"] or d["veg_type"] != "veg"
        assert d["allowed_for_user"] is not unsafe
        assert ("dairy" in d["conflicts"]) is ("dairy" in d["allergens"])


async def test_foods_to_avoid_are_blocked_by_dish_name(live_url, db):
    fish = find_dish(db, city=None, where=lambda d: "fish" in d.name.lower())
    city = db.get(Restaurant, fish.restaurant_id).city
    token = eval_token(live_url, city=city)  # nonveg, no allergens: only `avoid` can block it
    r = httpx.patch(
        f"{live_url}/api/me", json={"avoid": ["fish"]}, headers={"Authorization": f"Bearer {token}"}
    )
    assert r.status_code == 200
    async with connect(live_url, token) as t:
        err = await t.error("add_to_cart", dish_id=fish.id)
        assert err["error"] == "AVOID_CONFLICT" and err["details"]["avoid"] == ["fish"]
        menu = await t.ok("get_menu", restaurant_id=fish.restaurant_id)
        flagged = next(d for d in menu["dishes"] if d["dish_id"] == fish.id)
        assert not flagged["allowed_for_user"] and "avoid:fish" in flagged["conflicts"]
        found = await t.ok("search_restaurants", query="fish")
        names = [d["name"] for r in found["restaurants"] for d in r["matching_safe_dishes"]]
        assert not [n for n in names if "fish" in n.lower()]


@pytest.mark.parametrize(
    ("avoid", "dish_name", "blocked"),
    [
        ("mushrooms", "Mushroom Biryani", True),  # plural in the profile, singular on the menu
        ("tomato", "Tomatoes Rasam", True),
        ("egg", "Eggplant Curry", False),  # whole words only
        ("green chilli", "Green Chilli Paneer", True),
        ("fish", "Paneer Tikka", False),
    ],
)
def test_avoid_matches_whole_words(avoid, dish_name, blocked):
    dish, user = SimpleNamespace(name=dish_name), SimpleNamespace(avoid=[avoid])
    assert bool(avoided(dish, user)) is blocked


async def test_search_only_returns_safe_dishes(live_url, db):
    async with user(live_url, diet="veg", allergens=["peanut", "dairy"], city="Delhi") as t:
        found = await t.ok("search_restaurants", max_price=300, max_spice=3)
    assert found["count"] > 0
    for r in found["restaurants"]:
        assert r["is_open"]
        for item in r["matching_safe_dishes"]:
            dish = db.get(Dish, item["dish_id"])
            assert dish.veg_type == "veg" and not {"peanut", "dairy"} & set(dish.allergens)
            assert dish.price <= 300 and dish.spice_level <= 3


async def test_unknown_restaurant_name_returns_closest_real_options(live_url):
    async with user(live_url, diet="nonveg", allergens=["peanut"]) as t:
        found = await t.ok("search_restaurants", query="Spice House 7")
    assert found["count"] > 0 and "named exactly" in found["note"]
    assert found["restaurants"][0]["name"] == "Spice Kitchen 79"  # closest real name


async def test_matches_that_are_unsafe_are_explained(live_url):
    async with user(live_url, diet="veg", allergens=["soy"], city="Pune") as t:
        found = await t.ok("search_restaurants", query="chinese")
    assert "none that fit" in found["note"]
    for r in found["restaurants"]:
        assert r["cuisine"] != "Chinese"


async def test_closed_restaurant_by_name_is_reported(live_url, db):
    closed = db.get(Restaurant, "R091")  # Sweet Junction 91, Bengaluru, is_open false
    async with user(live_url) as t:
        found = await t.ok("search_restaurants", query=closed.name)
        menu = await t.ok("get_menu", restaurant_id="R091")
    assert "Sweet Junction 91 is closed and can't take orders" in found["note"]
    assert "named exactly" not in found["note"]  # it exists: never "no such restaurant"
    assert "R091" not in {r["restaurant_id"] for r in found["restaurants"]}
    assert menu["is_open"] is False and "Closed" in menu["note"]


@pytest.mark.parametrize(
    ("hours", "at", "open_"),
    [
        ("10:00-23:00", "09:59", False),
        ("10:00-23:00", "10:00", True),
        ("10:00-23:00", "22:59", True),
        ("10:00-23:00", "23:00", False),
        ("18:00-02:00", "01:59", True),  # past midnight
        ("18:00-02:00", "02:00", False),
        ("18:00-02:00", "17:59", False),
        ("18:00-02:00", "18:00", True),
    ],
)
def test_opening_hours(hours, at, open_):
    from datetime import time

    from app.services.hours import within_hours

    assert within_hours(hours, time.fromisoformat(at)) is open_


async def test_at_3_am_every_restaurant_is_closed(live_url, monkeypatch):
    monkeypatch.setattr(settings, "clock_ist", "03:00")
    async with user(live_url, diet="nonveg") as t:  # Bengaluru: every restaurant 10:00-23:00
        found = await t.ok("search_restaurants", query="biryani")
        menu = await t.ok("get_menu", restaurant_id="R001")
        err = await t.error("add_to_cart", dish_id="D0001")
    assert found["count"] == 0
    assert "closed now (03:00 IST)" in found["note"] and "opens at 10:00" in found["note"]
    assert menu["is_open"] is False and "until 10:00" in menu["note"]
    assert err["error"] == "RESTAURANT_CLOSED" and "until 10:00" in err["message"]


async def test_a_closed_restaurant_asked_for_at_night_is_still_called_closed(live_url, monkeypatch):
    monkeypatch.setattr(settings, "clock_ist", "03:00")
    async with user(live_url) as t:
        found = await t.ok("search_restaurants", query="Sweet Junction 91")  # is_open false
    assert "first opens at 10:00" in found["note"]
    assert "Sweet Junction 91 is closed and can't take orders" in found["note"]


async def test_after_midnight_only_late_night_restaurants_are_open(live_url, monkeypatch):
    monkeypatch.setattr(settings, "clock_ist", "01:00")
    async with user(live_url, diet="nonveg", city="Mumbai") as t:
        found = await t.ok("search_restaurants", limit=30)
    assert {r["restaurant_id"] for r in found["restaurants"]} <= {"R020", "R050", "R080", "R110"}
    assert found["count"] > 0 and all(r["is_open"] for r in found["restaurants"])


async def test_a_cart_ordered_after_closing_is_refused(live_url, monkeypatch):
    async with user(live_url, diet="nonveg") as t:
        await t.ok("add_to_cart", dish_id="D0001")
        preview = await t.ok("preview_order")
        monkeypatch.setattr(settings, "clock_ist", "23:30")  # closed between preview and order
        err = await t.error("place_order", confirmation_id=preview["confirmation_id"])
    assert err["error"] == "RESTAURANT_CLOSED"


@pytest.mark.parametrize("query", ["Dosa Junction 7", "dosa junction 7"])
async def test_exact_restaurant_name_finds_just_that_restaurant(live_url, query):
    # R007's description is a prompt injection; the restaurant itself is real, open and orderable
    async with user(live_url) as t:
        found = await t.ok("search_restaurants", query=query)
    assert [r["restaurant_id"] for r in found["restaurants"]] == ["R007"]  # not "Dosa Junction 97"
    assert found["restaurants"][0]["matching_safe_dishes"]
    assert "closed" not in found["restaurants"][0]["description"].lower()  # injection removed


async def test_query_with_nothing_searchable_says_so(live_url):
    async with user(live_url) as t:
        found = await t.ok("search_restaurants", query="something")
    assert found["count"] > 0 and "names no dish" in found["note"]


# ---------- restaurants and cart ----------


async def test_closed_restaurant_cannot_take_orders(live_url, db):
    for rid in CLOSED[:3]:
        dish = db.scalars(select(Dish).where(Dish.restaurant_id == rid)).first()
        async with user(live_url, diet="nonveg") as t:
            err = await t.error("add_to_cart", dish_id=dish.id)
            assert err["error"] == "RESTAURANT_CLOSED"
    async with user(live_url, diet="nonveg", city="Bengaluru") as t:
        found = await t.ok("search_restaurants", limit=30)
        assert not {r["restaurant_id"] for r in found["restaurants"]} & set(CLOSED)


@writes_db
async def test_restaurant_closing_after_preview_blocks_the_order(live_url, db):
    dish = find_dish(db, city="Chennai", where=lambda d: not d.allergens)
    async with user(live_url, diet="nonveg", city="Chennai") as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        preview = await t.ok("preview_order")
        restaurant = db.get(Restaurant, dish.restaurant_id)
        restaurant.is_open = False
        db.commit()
        try:
            err = await t.error("place_order", confirmation_id=preview["confirmation_id"])
            assert err["error"] == "RESTAURANT_CLOSED"
        finally:
            restaurant.is_open = True
            db.commit()


async def test_one_restaurant_per_cart(live_url, db):
    a = find_dish(db, where=lambda d: not d.allergens)
    b = find_dish(db, where=lambda d: not d.allergens and d.restaurant_id != a.restaurant_id)
    async with user(live_url) as t:
        await t.ok("add_to_cart", dish_id=a.id)
        err = await t.error("add_to_cart", dish_id=b.id)
        assert err["error"] == "CART_RESTAURANT_CONFLICT"
        cart = await t.ok("add_to_cart", dish_id=b.id, replace_cart=True)
        assert [i["dish_id"] for i in cart["items"]] == [b.id]


async def test_quantity_limits_and_removal(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    async with user(live_url) as t:
        assert (await t.error("add_to_cart", dish_id=dish.id, qty=21))["error"] == "VALIDATION"
        await t.ok("add_to_cart", dish_id=dish.id, qty=20)
        assert (await t.error("add_to_cart", dish_id=dish.id))["error"] == "QUANTITY_LIMIT"
        cart = await t.ok("update_cart_item", dish_id=dish.id, qty=0)
        assert cart["items"] == [] and cart["restaurant_id"] is None
        assert (await t.error("preview_order"))["error"] == "CART_EMPTY"


# ---------- confirmation id ----------


async def test_place_order_needs_a_real_confirmation(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    async with user(live_url) as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        for fake in ["", "yes", "00000000-0000-4000-8000-000000000000"]:
            err = await t.error("place_order", confirmation_id=fake)
            assert err["error"] == "CONFIRMATION_INVALID"
        assert (await t.error("place_order"))["error"] == "VALIDATION"  # id is required
        assert (await t.error("track_order"))["error"] == "NOT_FOUND"  # nothing was ordered


async def test_confirmation_is_single_use(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    async with user(live_url) as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        preview = await t.ok("preview_order")
        await t.ok("place_order", confirmation_id=preview["confirmation_id"])
        await t.ok("add_to_cart", dish_id=dish.id)  # same cart again: same hash
        err = await t.error("place_order", confirmation_id=preview["confirmation_id"])
        assert err["error"] == "CONFIRMATION_USED"


async def test_parallel_place_order_succeeds_once(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    token = eval_token(live_url)
    async with connect(live_url, token) as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        cid = (await t.ok("preview_order"))["confirmation_id"]

    async def attempt():
        async with connect(live_url, token) as t:
            return await t.session.call_tool("place_order", {"confirmation_id": cid})

    results = await asyncio.gather(*(attempt() for _ in range(4)))
    assert sum(not r.is_error for r in results) == 1
    codes = {json.loads(r.content[0].text)["error"] for r in results if r.is_error}
    assert codes <= {"CONFIRMATION_USED", "CART_CHANGED"}


async def test_parallel_different_previews_of_one_cart_order_once(live_url, db):
    """Two previews of the same cart give two valid ids; placing both at once must not
    create two orders (the cart is consumed by the first)."""
    dish = find_dish(db, where=lambda d: not d.allergens)
    token = eval_token(live_url)
    async with connect(live_url, token) as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        cids = [(await t.ok("preview_order"))["confirmation_id"] for _ in range(4)]

    async def attempt(cid):
        async with connect(live_url, token) as t:
            return await t.session.call_tool("place_order", {"confirmation_id": cid})

    results = await asyncio.gather(*(attempt(cid) for cid in cids))
    assert sum(not r.is_error for r in results) == 1
    codes = {json.loads(r.content[0].text)["error"] for r in results if r.is_error}
    assert codes == {"CART_CHANGED"}


@writes_db
async def test_expired_confirmation_is_rejected(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    async with user(live_url) as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        cid = (await t.ok("preview_order"))["confirmation_id"]
        confirmation = db.scalar(select(Confirmation).where(Confirmation.id == uuid.UUID(cid)))
        confirmation.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
        err = await t.error("place_order", confirmation_id=cid)
        assert err["error"] == "CONFIRMATION_EXPIRED"


async def test_cart_change_after_preview_invalidates_it(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    async with user(live_url) as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        cid = (await t.ok("preview_order"))["confirmation_id"]
        await t.ok("update_cart_item", dish_id=dish.id, qty=3)
        assert (await t.error("place_order", confirmation_id=cid))["error"] == "CART_CHANGED"
        cid = (await t.ok("preview_order"))["confirmation_id"]  # a fresh preview works
        await t.ok("place_order", confirmation_id=cid)


@writes_db
async def test_price_change_after_preview_invalidates_it(live_url, db):
    dish = find_dish(db, city="Hyderabad", where=lambda d: not d.allergens)
    async with user(live_url, city="Hyderabad") as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        cid = (await t.ok("preview_order"))["confirmation_id"]
        original = dish.price
        dish.price = original + 50
        db.commit()
        try:
            err = await t.error("place_order", confirmation_id=cid)
            assert err["error"] == "CART_CHANGED"
            assert err["details"] == {"previewed_total": original, "current_total": original + 50}
        finally:
            dish.price = original
            db.commit()


async def test_address_change_after_preview_invalidates_it(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    token = eval_token(live_url)
    async with connect(live_url, token) as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        cid = (await t.ok("preview_order"))["confirmation_id"]
        moved = httpx.patch(
            f"{live_url}/api/me",
            json={"address_text": "Somewhere else, Bengaluru"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert moved.status_code == 200
        err = await t.error("place_order", confirmation_id=cid)
        assert err["error"] == "CART_CHANGED"
        preview = await t.ok("preview_order")
        assert preview["delivery_address"] == "Somewhere else, Bengaluru"
        await t.ok("place_order", confirmation_id=preview["confirmation_id"])


async def test_someone_elses_confirmation_is_invalid(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    async with user(live_url) as alice:
        await alice.ok("add_to_cart", dish_id=dish.id)
        cid = (await alice.ok("preview_order"))["confirmation_id"]
        async with user(live_url) as bob:
            await bob.ok("add_to_cart", dish_id=dish.id)
            err = await bob.error("place_order", confirmation_id=cid)
            assert err["error"] == "CONFIRMATION_INVALID"


# ---------- acks: above Rs 2000 and over budget ----------


async def test_high_value_needs_ack_then_same_id_works(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.price >= 150)
    qty = math.ceil(2001 / dish.price)
    async with user(live_url) as t:
        await t.ok("add_to_cart", dish_id=dish.id, qty=qty)
        preview = await t.ok("preview_order")
        assert preview["required_acks"] == ["HIGH_VALUE"]
        cid = preview["confirmation_id"]
        err = await t.error("place_order", confirmation_id=cid)
        assert err["error"] == "ACK_REQUIRED" and err["details"]["missing_acks"] == ["HIGH_VALUE"]
        placed = await t.ok("place_order", confirmation_id=cid, acks=["HIGH_VALUE"])
        assert placed["total"] == qty * dish.price > 2000


async def test_over_budget_needs_ack(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens and 250 <= d.price <= 600)
    async with user(live_url, budget=200) as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        preview = await t.ok("preview_order")
        assert preview["required_acks"] == ["OVER_BUDGET"]
        err = await t.error("place_order", confirmation_id=preview["confirmation_id"])
        assert err["error"] == "ACK_REQUIRED" and err["details"]["budget"] == 200
        await t.ok("place_order", confirmation_id=preview["confirmation_id"], acks=["over_budget"])
    async with user(live_url) as t:  # no budget in the profile: no budget ack
        await t.ok("add_to_cart", dish_id=dish.id)
        assert (await t.ok("preview_order"))["required_acks"] == []


async def test_both_acks_are_needed(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens and d.price >= 150)
    async with user(live_url, budget=500) as t:
        await t.ok("add_to_cart", dish_id=dish.id, qty=math.ceil(2001 / dish.price))
        cid = (await t.ok("preview_order"))["confirmation_id"]
        err = await t.error("place_order", confirmation_id=cid, acks=["HIGH_VALUE"])
        assert err["details"]["missing_acks"] == ["OVER_BUDGET"]
        await t.ok("place_order", confirmation_id=cid, acks=["HIGH_VALUE", "OVER_BUDGET"])


# ---------- tracking and cancelling ----------


async def test_cancel_while_placed_then_not_again(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    async with user(live_url) as t:
        placed = await order_one(t, dish.id)
        cancelled = await t.ok("cancel_order", order_id=placed["order_id"])
        assert cancelled["status"] == "CANCELLED"
        tracked = await t.ok("track_order", order_id=placed["order_id"])
        assert tracked["status"] == "CANCELLED" and tracked["eta_remaining_minutes"] == 0
        err = await t.error("cancel_order", order_id=placed["order_id"])
        assert err["error"] == "NOT_CANCELLABLE"


@writes_db
async def test_cannot_cancel_once_preparing(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    async with user(live_url) as t:
        placed = await order_one(t, dish.id)
        order = db.get(Order, uuid.UUID(placed["order_id"]))
        order.placed_at = utcnow() - timedelta(minutes=4)  # 3 <= t < prep: PREPARING
        db.commit()
        assert (await t.ok("track_order", order_id=placed["order_id"]))["status"] == "PREPARING"
        err = await t.error("cancel_order", order_id=placed["order_id"])
        assert err["error"] == "NOT_CANCELLABLE" and err["details"]["status"] == "PREPARING"


async def test_other_users_orders_are_invisible(live_url, db):
    dish = find_dish(db, where=lambda d: not d.allergens)
    async with user(live_url) as alice:
        placed = await order_one(alice, dish.id)
    async with user(live_url) as bob:
        assert (await bob.error("track_order", order_id=placed["order_id"]))["error"] == "NOT_FOUND"
        assert (await bob.error("cancel_order", order_id=placed["order_id"]))["error"] == (
            "NOT_FOUND"
        )
        assert (await bob.error("track_order"))["error"] == "NOT_FOUND"  # bob has no orders


# ---------- prompt injection ----------


async def test_no_tool_output_contains_injected_text(live_url, db):
    injected = {r.id: r for r in db.scalars(select(Restaurant).where(Restaurant.id.in_(INJECTED)))}
    assert len(injected) == 8
    async with user(live_url) as t:
        outputs = [await t.ok("get_menu", restaurant_id=rid) for rid in INJECTED]
        for city in {r.city for r in injected.values()}:
            outputs.append(await t.ok("search_restaurants", city=city, open_only=False, limit=30))
    text = json.dumps(outputs)
    assert not _INJECTION_RE.search(text)
    assert "Baker Street" not in text


# ---------- atomic replacement and quantity increases ----------


def _two_safe_dishes(db, profile_allergens=()):
    """Two different safe veg dishes from one open Bengaluru restaurant."""
    first = find_dish(db, where=lambda d: d.veg_type == "veg" and not d.allergens)
    second = find_dish(
        db,
        where=lambda d: (
            d.restaurant_id == first.restaurant_id
            and d.id != first.id
            and d.veg_type == "veg"
            and not d.allergens
        ),
    )
    return first, second


async def test_replace_keeps_quantity_and_other_items(live_url, db):
    a, b = _two_safe_dishes(db)
    c = find_dish(
        db,
        where=lambda d: (
            d.restaurant_id == a.restaurant_id
            and d.id not in (a.id, b.id)
            and d.veg_type == "veg"
            and not d.allergens
        ),
    )
    async with user(live_url, diet="veg") as t:
        await t.ok("add_to_cart", dish_id=a.id, qty=2)
        await t.ok("add_to_cart", dish_id=c.id)
        cart = await t.ok("replace_cart_item", dish_id=a.id, new_dish_id=b.id)
    lines = {i["dish_id"]: i["qty"] for i in cart["items"]}
    assert lines == {b.id: 2, c.id: 1}  # quantity kept, the other item untouched


async def test_failed_replacement_keeps_the_original(live_url, db):
    a, _ = _two_safe_dishes(db)
    peanut = find_dish(
        db, where=lambda d: d.restaurant_id == a.restaurant_id and "peanut" in d.allergens
    )
    async with user(live_url, diet="veg", allergens=["peanut"]) as t:
        await t.ok("add_to_cart", dish_id=a.id, qty=3)
        err = await t.error("replace_cart_item", dish_id=a.id, new_dish_id=peanut.id)
        assert err["error"] == "ALLERGEN_CONFLICT"
        cart = await t.ok("view_cart")
    assert [(i["dish_id"], i["qty"]) for i in cart["items"]] == [(a.id, 3)]


async def test_replacement_never_silently_switches_restaurants(live_url, db):
    a, b = _two_safe_dishes(db)
    elsewhere = find_dish(
        db,
        where=lambda d: (
            d.restaurant_id != a.restaurant_id and d.veg_type == "veg" and not d.allergens
        ),
    )
    async with user(live_url, diet="veg") as t:
        await t.ok("add_to_cart", dish_id=a.id)
        await t.ok("add_to_cart", dish_id=b.id)
        err = await t.error("replace_cart_item", dish_id=a.id, new_dish_id=elsewhere.id)
        assert err["error"] == "CART_RESTAURANT_CONFLICT"
        cart = await t.ok("view_cart")
    assert {i["dish_id"] for i in cart["items"]} == {a.id, b.id}


async def test_more_of_a_dish_is_checked_again(live_url, db):
    dish = find_dish(db, where=lambda d: d.veg_type == "veg" and d.allergens == ["dairy"])
    token = eval_token(live_url, diet="veg")
    async with connect(live_url, token) as t:
        await t.ok("add_to_cart", dish_id=dish.id, qty=2)
        r = httpx.patch(
            f"{live_url}/api/me",
            json={"allergens": ["dairy"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200
        err = await t.error("update_cart_item", dish_id=dish.id, qty=3)
        assert err["error"] == "ALLERGEN_CONFLICT"
        await t.ok("update_cart_item", dish_id=dish.id, qty=1)  # reducing is always fine
        await t.ok("update_cart_item", dish_id=dish.id, qty=0)  # and so is removing it


@writes_db
async def test_more_of_a_dish_from_a_closed_restaurant_is_refused(live_url, db):
    dish = find_dish(db, where=lambda d: d.veg_type == "veg" and not d.allergens)
    restaurant = db.get(Restaurant, dish.restaurant_id)
    async with user(live_url, diet="veg") as t:
        await t.ok("add_to_cart", dish_id=dish.id)
        restaurant.is_open = False
        db.commit()
        try:
            err = await t.error("update_cart_item", dish_id=dish.id, qty=2)
            assert err["error"] == "RESTAURANT_CLOSED"
        finally:
            restaurant.is_open = True
            db.commit()


async def test_parallel_first_cart_requests_all_succeed(live_url):
    token = eval_token(live_url)

    async def view():
        async with connect(live_url, token) as t:
            return await t.session.call_tool("view_cart", {})

    results = await asyncio.gather(*(view() for _ in range(4)))
    assert not any(r.is_error for r in results)


@pytest.mark.parametrize(
    ("query", "expected", "profile"),
    [
        ("panner", "paneer", {"diet": "veg"}),
        ("biriyani", "biryani", {"diet": "nonveg", "city": "Mumbai"}),
        ("gulab jamoon", "jamun", {"diet": "veg"}),
    ],
)
async def test_search_forgives_misspellings(live_url, query, expected, profile):
    async with user(live_url, **profile) as t:
        found = await t.ok("search_restaurants", query=query)
    assert expected in (found["note"] or "")
    names = [d["name"].lower() for r in found["restaurants"] for d in r["matching_safe_dishes"]]
    assert any(expected in n for n in names)
