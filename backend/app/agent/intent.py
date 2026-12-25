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


_dish_words: frozenset[str] | None = None


def dish_words(db: Session) -> frozenset[str]:
    """Words of dish names ("dosa", "kadai", "paneer"), for dislikes like "no dosa" (computed
    once; the menu is static). Sizes in brackets ("Regular", "Combo") and "veg" don't count."""
    global _dish_words
    if _dish_words is None:
        names = [re.sub(r"\(.*?\)", "", name) for name in db.scalars(select(Dish.name))]
        _dish_words = frozenset(w for name in names for w in _words(name) if len(w) >= 3) - {"veg"}
    return _dish_words


# Handing the choice to Genie ("kuch bhi", "surprise me", "suggest something") is something to
# act on: it shows options that fit the time and weather.
_DELEGATE = re.compile(
    r"\b(?:anything|surprise me|you (?:choose|pick|decide)|recommend|suggest|kuch bhi|koi bhi"
    r"|(?:aap|tum|tu) (?:hi )?(?:batao|bataiye|bata|decide|choose|chuno))\b"
)


def actionable(text: str, vocab: frozenset[str]) -> bool:
    """The message names food, a limit or an action, or hands the choice to Genie."""
    lower = text.lower()
    words = set(_words(text))
    return bool(words & (SIGNAL_WORDS | vocab) or _BUDGET.search(lower) or _DELEGATE.search(lower))


def should_ask(text: str, vocab: frozenset[str], has_context: bool) -> bool:
    """True when the message gives nothing to act on and there's nothing to resolve it against.

    "something nice" or "make it two" in a new chat with an empty cart: ask one question.
    With something in the cart, an order on its way or an earlier request in this chat, the agent
    resolves it ("make it two" = the dish just discussed), and a reply to our question is never
    asked about again.
    """
    return not has_context and not actionable(text, vocab)


# Explicit approval. OK_WORDS count as yes at the first confirmation only; SOFT words never place
# an order on their own ("sounds good" gets "just to be sure: place it?").
YES = {
    "yes", "yeah", "yep", "yup", "ya", "haan", "han", "ha", "confirm", "confirmed", "proceed",
    "place", "order", "go", "absolutely", "theek", "thik",
}  # fmt: skip
OK_WORDS = {"ok", "okay", "sure"}
SOFT = {"good", "great", "perfect", "fine", "done", "nice", "cool"}
NO = {"no", "nope", "nah", "cancel", "stop", "dont", "nahi", "nahin", "mat", "not", "never"}
FILLER = {
    "please", "pls", "it", "the", "ahead", "do", "hai", "ji", "kar", "karo", "now", "that",
    "this", "sounds", "and", "t", "my", "looks",
}  # fmt: skip


_NOT_CONSENT = re.compile(r"[0-9?₹]")


def classify_reply(text: str, strict: bool = False) -> str:
    """'yes', 'soft', 'no' or 'other' for a reply to a confirmation.

    Only a reply made of approval words counts. 'soft' ("sounds good", or "ok" when strict, as
    for the extra question above Rs 2,000) is asked again rather than taken as a yes. "yes but
    make it 2" and "hmm ok maybe" are 'other' and go back to Genie.
    """
    # A number, a question or a price is never consent: "yes 2" and "order 3" are edits, and
    # "order?" or "what's the total?" are questions. They go back to Genie.
    if _NOT_CONSENT.search(text):
        return "other"
    words = _words(text)
    if not words:
        return "other"
    approving = YES | OK_WORDS | SOFT
    if all(w in approving | FILLER for w in words) and any(w in approving for w in words):
        explicit = YES if strict else YES | OK_WORDS
        return "yes" if any(w in explicit for w in words) else "soft"
    if all(w in NO | FILLER for w in words) and any(w in NO for w in words):
        return "no"
    return "other"


KEEP = {"no", "nope", "nah", "dont", "keep", "not", "nahi", "nahin", "mat", "stop", "wait"}
# Words that mean "yes, empty it" at "Clear your whole cart?" ("haan sab hata do", "clear all").
CLEAR = {
    "clear", "empty", "all", "everything", "whole", "sab", "sabhi", "saara", "sara", "poora",
    "pura", "khali", "khaali", "hata", "hatao", "remove", "delete", "cart", "de", "dedo", "doon",
}  # fmt: skip


def classify_cancel_reply(text: str) -> str:
    """Reply to "Cancel this order?": here "cancel" means yes. Anything unclear is 'other'."""
    if _NOT_CONSENT.search(text):  # "cancel?" or "cancel 2" is not a yes
        return "other"
    words = _words(text)
    if set(words) & KEEP:
        return "no" if all(w in KEEP | FILLER | {"order", "keep"} for w in words) else "other"
    yes = YES | OK_WORDS | {"cancel", "cancelled"}
    if words and all(w in yes | FILLER for w in words):
        return "yes"
    return "other"


def classify_clear_reply(text: str) -> str:
    """Reply to "Clear your whole cart?": 'yes', 'no' (keep it), or 'other' ("only the dal",
    which goes back to Genie to remove just that)."""
    if _NOT_CONSENT.search(text):
        return "other"
    words = _words(text)
    keep = KEEP | {"rehne", "rakho"}  # "rehne do", "cart rakho"
    if set(words) & keep:
        return "no" if all(w in keep | FILLER | {"cart"} for w in words) else "other"
    if words and all(w in YES | OK_WORDS | CLEAR | FILLER for w in words):
        return "yes"
    return "other"


# A limit the user states for this request: "under 300", "below Rs 250", "200 ke andar". Not
# "within 30 minutes" (a time) and not a bare price.
_LIMIT = re.compile(
    r"(?:under|below|within|less than|upto|up to|max(?:imum)?|budget(?: of| is)?)\s*"
    r"(?:₹|rs\.?|inr)?\s*(\d{2,5})\b(?!\s*(?:min|mins|minutes?|hrs?|hours?|km))"
    r"|(\d{2,5})\s*(?:₹|rs\.?|rupees?)?\s*(?:ke andar|tak|se kam)"
)


def stated_budget(text: str) -> int | None:
    match = _LIMIT.search(text.lower())
    return int(match.group(1) or match.group(2)) if match else None


# Hindi words written in Latin letters. Distinctive ones mark a message as Hinglish on their own;
# the common ones ("ke", "aur") need company, since a short English word could match.
HINGLISH_STRONG = {
    "chahiye", "mujhe", "bhej", "bhejo", "khilao", "karo", "karna", "kya", "hai", "hain", "nahi",
    "haan", "accha", "acha", "meetha", "teekha", "khana", "kitna", "jaldi", "dedo", "chalega",
}  # fmt: skip
HINGLISH_COMMON = {"ke", "ka", "ki", "aur", "bhi", "tak", "andar", "wala", "wali", "mera", "kuch"}


def is_hinglish(text: str) -> bool:
    words = set(_words(text))
    return bool(words & HINGLISH_STRONG) or len(words & HINGLISH_COMMON) >= 2


# Common English words. A message needs two of them to switch the conversation to English, so a
# neutral message ("yes", a dish name, an option-card click) keeps the language it was in.
ENGLISH = {
    "i", "want", "would", "like", "please", "the", "for", "me", "my", "is", "are", "what",
    "where", "when", "how", "can", "could", "get", "give", "show", "something", "some", "under",
    "with", "without", "and", "to", "of", "in", "from", "it", "this", "that", "you", "need",
    "make", "order", "take", "an", "am", "have", "there", "any",
}  # fmt: skip


def reply_language(text: str, previous: str = "en") -> str:
    """'hi' (Hinglish) or 'en' for the app's replies, decided in code. Clear Hinglish switches to
    Hinglish, clear English (2+ common English words) switches to English, anything else keeps
    the conversation's language."""
    if is_hinglish(text):
        return "hi"
    if len(set(_words(text)) & ENGLISH) >= 2:
        return "en"
    return previous
