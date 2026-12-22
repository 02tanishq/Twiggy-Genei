"""Order lifecycle, computed from timestamps on every read (no worker, no queue).

Minutes since the order was placed (times SIM_SPEED):
    PLACED            0 <= t < 1
    ACCEPTED          1 <= t < 3
    PREPARING         3 <= t < prep           (accepting happens inside the prep time)
    OUT_FOR_DELIVERY  prep <= t < prep + travel
    DELIVERED         t >= prep + travel      (= the quoted ETA)
    CANCELLED         cancelled_at is set (wins over the clock)
Dataset prep times are 10-30 minutes, so the windows never overlap.
"""

from datetime import datetime

from app.config import settings
from app.db.models import Order, as_utc, utcnow

CANCELLABLE = ("PLACED", "ACCEPTED")


def milestones(prep_minutes: int, travel_minutes: int) -> list[tuple[str, float]]:
    """(status, minute it starts), in lifecycle order."""
    out_at = max(prep_minutes, 3)
    return [
        ("PLACED", 0),
        ("ACCEPTED", 1),
        ("PREPARING", 3),
        ("OUT_FOR_DELIVERY", out_at),
        ("DELIVERED", out_at + travel_minutes),
    ]


def elapsed_minutes(order: Order, now: datetime | None = None) -> float:
    seconds = ((now or utcnow()) - as_utc(order.placed_at)).total_seconds()
    return max(seconds, 0) / 60 * settings.sim_speed


def order_status(order: Order, now: datetime | None = None) -> str:
    if order.cancelled_at is not None:
        return "CANCELLED"
    t = elapsed_minutes(order, now)
    status = "PLACED"
    for name, start in milestones(order.prep_minutes, order.travel_minutes):
        if t >= start:
            status = name
    return status
