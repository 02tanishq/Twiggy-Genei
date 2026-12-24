"""Time-of-day suggestions: the meal it is now in India, and what usually fits it.

General Indian food habits, not dataset facts: the dataset has no meal tags, so this only
steers Genie's choice for open-ended requests ("something to eat"); search itself is unchanged.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# (from hour, meal, what usually fits); checked in order, the last one wraps past midnight.
MEALS = [
    (5, "breakfast", "light breakfast dishes like idli, dosa, upma, poha or paratha"),
    (11, "lunch", "a filling meal: thali, curry with rice or roti, biryani"),
    (15, "evening snack", "snacks like chaat, samosa, pav bhaji, rolls or momos"),
    (19, "dinner", "a full meal: curries, biryani, noodles or fried rice"),
    (23, "late-night", "something quick to deliver, like rolls, biryani or fried rice"),
]


def meal_now(now: datetime | None = None) -> tuple[str, str]:
    """(meal, what fits it) for the current hour in IST."""
    hour = (now or datetime.now(IST)).astimezone(IST).hour
    current = MEALS[-1]  # 23:00-05:00
    for start, meal, fits in MEALS:
        if 5 <= hour and hour >= start:
            current = (start, meal, fits)
    return current[1], current[2]
