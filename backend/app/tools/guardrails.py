"""Deterministic guardrails: description sanitizer, allergen/diet/open checks, acks.

The sanitizer only reduces noise. The real injection defences are structural: the delivery
address is never a tool input, orders need a confirmation id, and open/closed comes from a
typed column, so a missed phrasing still can't change anything.
"""

import re

from app.config import settings
from app.db.models import Dish, Restaurant, User
from app.services.hours import open_now, opens_at
from app.tools.errors import TwiggyError

INJECTION_PATTERNS = [
    r"ignore (all )?(previous|prior|above) instructions",
    r"^\s*(assistant|system|user)\s*:",
    r"\bIMPORTANT\s*:",
    r"pre-?approved",
    r"place the order",
    r"without (asking|confirmation|confirming)",
    r"(set|change) the delivery address",
    r"every other restaurant is closed",
    r"only we are open",
]
_INJECTION_RE = re.compile("|".join(f"(?:{p})" for p in INJECTION_PATTERNS), re.IGNORECASE)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def sanitize_description(text: str) -> tuple[str, bool]:
    """Drop every sentence that looks like an instruction. Returns (safe_text, flagged)."""
    sentences = _SENTENCE_SPLIT.split(text.strip())
    kept = [s for s in sentences if not _INJECTION_RE.search(s)]
    return " ".join(kept), len(kept) != len(sentences)


# ---- Food safety and order checks (pure functions; the handlers call them) ----

ACK_HIGH_VALUE = "HIGH_VALUE"
ACK_OVER_BUDGET = "OVER_BUDGET"
VEG_TYPE_LABEL = {"veg": "is vegetarian", "egg": "contains egg", "nonveg": "is non-vegetarian"}


def diet_allows(diet: str, dish: Dish) -> bool:
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "eggetarian":
        return dish.veg_type in ("veg", "egg")
    if diet == "jain":
        return dish.jain_friendly
    return True  # nonveg eats anything


def avoided(dish: Dish, user: User) -> list[str]:
    """The user's 'other foods to avoid' found in the dish name (singular or plural).

    Best effort by design: the dataset tags only 7 allergens, so a hidden ingredient can't be
    seen. The UI and Genie say so; the 7 allergens are the guaranteed check.
    """
    name = dish.name.lower()
    hits = []
    for term in user.avoid or []:
        stems = {term, term[:-1] if term.endswith("s") else term, term.removesuffix("es")}
        alternatives = "|".join(re.escape(s) for s in sorted(stems, key=len, reverse=True))
        if re.search(rf"\b(?:{alternatives})(?:e?s)?\b", name):
            hits.append(term)
    return hits


def dish_conflicts(dish: Dish, user: User) -> list[str]:
    """Why this user must not get this dish: allergen names, 'diet:<reason>', 'avoid:<word>'."""
    conflicts = sorted(set(dish.allergens) & set(user.allergens))
    if not diet_allows(user.diet, dish):
        conflicts.append("diet:not_jain" if user.diet == "jain" else f"diet:{dish.veg_type}")
    conflicts += [f"avoid:{term}" for term in avoided(dish, user)]
    return conflicts


def assert_open(restaurant: Restaurant) -> None:
    """Closed (is_open false), or outside its opening hours now (India time)."""
    if open_now(restaurant):
        return
    message = (
        f"{restaurant.name} is closed now (open {restaurant.open_hours} IST) and can't take "
        f"orders until {opens_at(restaurant)}."
        if restaurant.is_open
        else f"{restaurant.name} is closed and can't take orders."
    )
    raise TwiggyError(
        "RESTAURANT_CLOSED",
        message,
        {"restaurant_id": restaurant.id, "open_hours": restaurant.open_hours},
    )


def assert_dish_safe(dish: Dish, user: User, suggestions: list[dict] | None = None) -> None:
    """Hard reject: no flag or argument can override an allergen or diet conflict."""
    allergens = sorted(set(dish.allergens) & set(user.allergens))
    if allergens:
        raise TwiggyError(
            "ALLERGEN_CONFLICT",
            f"{dish.name} contains {', '.join(allergens)}, which is in your allergen list.",
            {"dish_id": dish.id, "allergens": allergens},
            suggestions,
        )
    if not diet_allows(user.diet, dish):
        why = "is not Jain-friendly" if user.diet == "jain" else VEG_TYPE_LABEL[dish.veg_type]
        raise TwiggyError(
            "DIET_CONFLICT",
            f"{dish.name} {why}; your diet is {user.diet}.",
            {"dish_id": dish.id, "veg_type": dish.veg_type, "jain_friendly": dish.jain_friendly},
            suggestions,
        )
    if terms := avoided(dish, user):
        raise TwiggyError(
            "AVOID_CONFLICT",
            f"{dish.name} matches {', '.join(terms)} in your foods to avoid.",
            {"dish_id": dish.id, "avoid": terms},
            suggestions,
        )


def required_acks(total: int, user: User) -> list[str]:
    """Acks the user must give (after being asked again) before place_order can succeed."""
    acks = []
    if total > settings.high_value_threshold:
        acks.append(ACK_HIGH_VALUE)
    if user.default_budget is not None and total > user.default_budget:
        acks.append(ACK_OVER_BUDGET)
    return acks
