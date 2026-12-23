"""Deterministic checks that don't need an LLM: ask-or-act, and reading a confirmation reply."""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Dish, Restaurant

_WORD = re.compile(r"[a-z]+")

# Food and action words that make a message actionable on their own (dish, cuisine and
# restaurant names come from the dataset).
SIGNAL_WORDS = {
    # meals and preferences
    "breakfast", "lunch", "dinner", "snack", "snacks", "dessert", "desserts", "sweet",
    "spicy", "mild", "healthy", "light", "veg", "vegetarian", "vegan", "jain", "egg",
    "chicken", "mutton", "fish", "prawn", "paneer", "rice", "cheap", "budget", "meal",
    # Hinglish
    "chawal", "dal", "roti", "sabzi", "murgh", "anda", "meetha", "teekha", "nashta",
    # order and cart actions
    "track", "status", "where", "cancel", "cart", "menu", "deliver", "delivery", "eta",
}  # fmt: skip

# Never signals, even though some appear in dish or restaurant names.
VAGUE_WORDS = {
    "something", "nice", "good", "make", "it", "two", "some", "the", "and", "special", "food",
    "cafe", "hub", "house", "kitchen", "point", "corner", "express", "junction",
}  # fmt: skip

_BUDGET = re.compile(
    r"(₹|\brs\.?|\brupees?\b|\bunder\b|\bbelow\b|\bwithin\b)\s*\d+|\d+\s*(₹|rs\b|rupees?)"
)


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


_vocab: frozenset[str] | None = None


def vocabulary(db: Session) -> frozenset[str]:
    """Words from cuisines, dish names and restaurant names (computed once; the menu is static)."""
    global _vocab
    if _vocab is None:
        names = [
            *db.scalars(select(Dish.name)),
            *db.scalars(select(Restaurant.name)),
            *db.scalars(select(Restaurant.cuisine)),
        ]
        words = {w for name in names for w in _words(name) if len(w) >= 3}
        _vocab = frozenset(words - VAGUE_WORDS)
    return _vocab


def should_ask(text: str, vocab: frozenset[str], has_context: bool) -> bool:
    """True when the message gives nothing to act on and there's nothing to resolve it against.

    "something nice" or "make it two" in a new chat with an empty cart: ask one question.
    With a cart, an order or earlier turns, the agent resolves it ("make it two" = the dish just
    discussed), and a reply to our question is never asked about again.
    """
    if has_context:
        return False
    words = set(_words(text))
    if words & (SIGNAL_WORDS | vocab) or _BUDGET.search(text.lower()):
        return False
    return True


YES = {
    "yes", "yeah", "yep", "yup", "ya", "haan", "han", "ha", "ok", "okay", "sure", "confirm",
    "confirmed", "proceed", "place", "order", "go", "absolutely", "theek", "thik", "perfect",
    "great", "fine", "done", "good",
}  # fmt: skip
NO = {"no", "nope", "nah", "cancel", "stop", "dont", "nahi", "nahin", "mat", "not", "never"}
FILLER = {
    "please", "pls", "it", "the", "ahead", "do", "hai", "ji", "kar", "karo", "now", "that",
    "this", "sounds", "and", "t",
}  # fmt: skip


def classify_reply(text: str) -> str:
    """'yes', 'no' or 'other' for a reply to a confirmation.

    Strict on purpose: only a reply made of yes-words counts as yes. "yes but make it 2" and
    "hmm ok maybe" are 'other' and go back to Genie, which shows the preview again.
    """
    words = _words(text)
    if not words:
        return "other"
    if all(w in YES | FILLER for w in words) and any(w in YES for w in words):
        return "yes"
    if all(w in NO | FILLER for w in words) and any(w in NO for w in words):
        return "no"
    return "other"
