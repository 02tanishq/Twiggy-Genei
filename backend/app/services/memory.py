"""Preference memory (G2): what a user usually orders, from their order history.

No extra table: past orders already say everything. A dish ordered in 2 or more orders that
weren't cancelled is "your usual" (the most frequent); "same as last time" is the most recent
order with every item (`last_order`). Cancelled orders count for neither.
"""

from collections import Counter
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Order, Restaurant, User
from app.services.hours import open_now

USUAL_MIN_ORDERS = 2


def preferences(db: Session, user: User) -> dict | None:
    orders = db.scalars(
        select(Order)
        .where(Order.user_id == user.id, Order.cancelled_at.is_(None))
        .order_by(Order.placed_at.desc())
        .limit(50)
    ).all()
    if not orders:
        return None
    # How many orders each (restaurant, dish) appeared in, and the usual quantity.
    seen: Counter = Counter()
    qty: dict = {}
    for order in orders:
        for item in order.items:
            key = (order.restaurant_id, item["dish_id"], item["name"])
            seen[key] += 1
            qty.setdefault(key, item["qty"])  # the most recent quantity
    (restaurant_id, dish_id, name), times = seen.most_common(1)[0]
    if times < USUAL_MIN_ORDERS:  # nothing repeated yet: the last order is the best guess
        last = orders[0]
        restaurant_id, dish_id, name = (
            last.restaurant_id,
            last.items[0]["dish_id"],
            last.items[0]["name"],
        )
        times = 1
    restaurant = db.get(Restaurant, restaurant_id)
    last = orders[0]
    last_restaurant = db.get(Restaurant, last.restaurant_id)
    last_order = {
        "restaurant_id": last.restaurant_id,
        "restaurant_name": last_restaurant.name,
        "restaurant_open": open_now(last_restaurant),
        "items": [{k: i[k] for k in ("dish_id", "name", "qty")} for i in last.items],
        "total": last.total,
    }
    return {
        "last_order": last_order,  # "same as last time": the most recent order, every item
        "kind": "usual" if times >= USUAL_MIN_ORDERS else "last",
        "dish_id": dish_id,
        "name": name,
        "qty": qty[(restaurant_id, dish_id, name)],
        "restaurant_id": restaurant_id,
        "restaurant_name": restaurant.name,
        "restaurant_open": open_now(restaurant),
        "times": times,
        "orders": len(orders),
        "typical_spend": round(median(o.total for o in orders)),
    }
