"""Is a restaurant open now?

`is_open` False means the restaurant is closed: it can't take orders at any hour, and asking
for it by name says so. Otherwise its `open_hours` decide ("10:00-23:00", or "18:00-02:00" past
midnight), by the time in India. One function, used by search, menus, carts, checkout and
Genie's option cards.
"""

from datetime import datetime, time
from zoneinfo import ZoneInfo

from app.config import settings

IST = ZoneInfo("Asia/Kolkata")


def now_ist() -> time:
    """The time in India; settings.clock_ist ("20:00") fixes it, for tests."""
    if settings.clock_ist:
        return time.fromisoformat(settings.clock_ist)
    return datetime.now(IST).time().replace(second=0, microsecond=0)


def _span(open_hours: str) -> tuple[time, time] | None:
    try:
        start, end = (time.fromisoformat(part.strip()) for part in open_hours.split("-"))
    except ValueError:
        return None  # hours we can't read never close a restaurant
    return start, end


def within_hours(open_hours: str, at: time) -> bool:
    span = _span(open_hours)
    if span is None:
        return True
    start, end = span
    if start <= end:
        return start <= at < end
    return at >= start or at < end  # past midnight: "18:00-02:00"


def open_now(restaurant, at: time | None = None) -> bool:
    return restaurant.is_open and within_hours(restaurant.open_hours, at or now_ist())


def opens_at(restaurant) -> str:
    """'10:00', when the restaurant opens (its hours as written if they can't be read)."""
    span = _span(restaurant.open_hours)
    return span[0].strftime("%H:%M") if span else restaurant.open_hours


def first_opening(restaurants, at: time | None = None) -> str | None:
    """The soonest opening time among listed restaurants that are closed now."""
    at = at or now_ist()
    now = at.hour * 60 + at.minute
    waits = []
    for r in restaurants:
        if r.is_open and (span := _span(r.open_hours)):
            start = span[0].hour * 60 + span[0].minute
            waits.append(((start - now) % (24 * 60), opens_at(r)))
    return min(waits)[1] if waits else None
