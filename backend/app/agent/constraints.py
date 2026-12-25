"""Constraints the user states in the chat ("no peanuts", "veg only today", "under 300 total",
"within 30 minutes"), read in code (no LLM call) and kept across turns.

They sit on top of the saved profile and only ever tighten it: allergens add up and the stricter
diet wins. Hard ones (allergens, diet) are enforced by Genie's graph code before option cards,
cart changes and previews; the MCP tools keep enforcing the profile for every client. Soft ones
(ETA, spice, quantity) steer the LLM and show as warnings. Dishes the user turned down ("no
dosa", "dosa nahi chahiye") are matched against dish names from the dataset: they're left out
of what the LLM sees and of option cards, and can't be added until the user asks for them
again. A total above `max_total` needs the user's explicit yes (the OVER_LIMIT question).
Everything clears once an order is placed or the user starts over.
"""

import re

from pydantic import BaseModel

from app.agent.intent import is_hinglish
from app.domain import ALLERGENS

DIET_RANK = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}  # higher = stricter

# Words people use for the 7 allergens the dataset tags.
ALLERGEN_WORDS = {
    "peanut": "peanut", "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut",
    "dairy": "dairy", "milk": "dairy", "lactose": "dairy",
    "egg": "egg", "eggs": "egg", "anda": "egg",
    "gluten": "gluten", "wheat": "gluten",
    "soy": "soy", "soya": "soy",
    "shellfish": "shellfish", "prawn": "shellfish", "prawns": "shellfish", "shrimp": "shellfish",
    "crab": "shellfish", "cashew": "tree_nut", "cashews": "tree_nut", "almond": "tree_nut",
    "almonds": "tree_nut",
}  # fmt: skip
# "no nuts" is read the safe way: tree nuts and peanuts.
NUT_WORDS = {"nut", "nuts", "tree nut", "tree nuts"}
# Allergies people mention that no dish in the dataset is tagged with: only name matching helps.
UNSUPPORTED = {"sesame", "mustard", "celery", "lupin", "sulphite", "sulfite", "mushroom", "corn"}
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
           "eight": 8, "nine": 9, "ten": 10}  # fmt: skip
HINDI_NUMBERS = {"ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5}

_NEGATION = re.compile(
    r"\b(?:no|without|not|avoid|free of|allergic to|allergy to|allergy|zero)\s+"
    r"((?:[a-z]+[ ,&]*){1,5})"
)
_FREE = re.compile(r"\b([a-z]+)[- ]free\b")
_HINDI_NO = re.compile(r"\b([a-z]+)\s+(?:nahi|nahin|mat)\b")
_STOP = {"i", "im", "am", "under", "please", "delivered", "within", "in", "for", "that", "which"}
_DIET = [
    ("jain", re.compile(r"\bjain\b")),
    ("eggetarian", re.compile(r"\beggetarian\b")),
    ("veg", re.compile(r"\bvegetarian\b|\b(?:only|pure|strictly|just|i am|i'm|im|main)\s+veg\b"
                       r"|\bveg only\b|\bno (?:meat|chicken|non[- ]?veg)\b")),
]  # fmt: skip
_ETA = re.compile(
    r"\b(?:within|in|under|below|less than)\s*(\d{1,3})\s*(?:min|mins|minutes)\b"
    r"|\b(\d{1,3})\s*(?:min|mins|minutes)\s*(?:ke andar|mein|me|tak)\b"
)
_LIMIT = re.compile(
    r"(?:under|below|within|less than|upto|up to|max(?:imum)?|budget(?: of| is)?"
    r"|total(?: of| is)?|maximum total is)\s*(?:₹|rs\.?|inr)?\s*(\d{2,5})\b"
    r"(?!\s*(?:min|mins|minutes?|hrs?|hours?|km))"
    r"|(\d{2,5})\s*(?:₹|rs\.?|rupees?)?\s*(?:ke andar|tak|se kam)"
)
# Checked before _SPICY: "kam teekhe", "not too spicy" and "teekha nahi" ask for less spice.
_MILD = re.compile(
    r"\b(?:not (?:too |very |that |so )?spicy|no spice|non[- ]spicy|mild|less spic[ey]"
    r"|kam (?:spicy|teekh[aeiy]|mirch)|(?:spicy|teekh[aeiy]|mirch) (?:nahi|nahin|nhi|mat)"
    r"|bina mirch)\b"
)
_SPICY = re.compile(r"\b(?:spicy|teekha|teekhe|hot)\b")
_NUM = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|ek|do|teen|chaar|char|paanch)"
_QTY_MAKE = re.compile(rf"\bmake (?:it|that)\s+{_NUM}\b")  # "make it two", "make that 3"
_QTY_FOR = re.compile(rf"\bfor {_NUM}\b")  # "biryani for two"
# "10 paneer biryanis", "2 pav bhaji" (not "30 minutes", "300 rs", "200 ke andar")
_QTY_COUNT = re.compile(rf"\b{_NUM}\s+(?!min|mins|minutes|rs|rupees|ke|tak|km|or|to\b)[a-z]")
# Dishes the user turned down: "no dosa", "not kadai paneer or pav bhaji", "dosa vosa nhi khana".
_AVOID_AFTER = re.compile(
    r"\b(?:no|not|without|avoid|skip|except|other than|apart from|don['’]?t (?:want|like)|hate"
    r"|nothing (?:with|like)|none of)"
    r"\s+((?:[a-z]+[ ,&]*){1,6})"
)
_AVOID_BEFORE = re.compile(r"((?:[a-z]+ +){1,3})(?:nahi|nahin|nhi|nai|mat)\b")
_JOINERS = {"or", "and", "any", "more", "the", "a", "an", "nor", "aur", "ya", "koi"}
_RESET = re.compile(r"\b(?:start over|reset|new order|forget (?:it|that|everything)|never ?mind)\b")


class RequestConstraints(BaseModel):
    """What the user asked for in this chat, on top of their profile."""

    max_total: int | None = None
    max_eta: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    diet: str | None = None  # only kept when stricter than the profile
    allergens: list[str] = []  # said in the chat, on top of the profile's
    unsupported: list[str] = []  # allergies no dish is tagged with: can't be guaranteed
    quantity: int | None = None
    avoid: list[str] = []  # dishes turned down in this chat ("dosa", "kadai paneer")
    wanted: list[str] = []  # dishes this message asks for: lifts an earlier "no" (not kept)

    def merge(self, new: "RequestConstraints") -> "RequestConstraints":
        """Later messages override preferences; restrictions only ever add up."""
        diet = max((d for d in (self.diet, new.diet) if d), key=DIET_RANK.get, default=None)
        spice_changed = new.min_spice is not None or new.max_spice is not None
        # Asking for a dish again ("ok, masala dosa then") lifts an earlier "no dosa".
        kept = [a for a in self.avoid if not any(avoids(w, [a]) for w in new.wanted)]
        return RequestConstraints(
            max_total=new.max_total or self.max_total,
            max_eta=new.max_eta or self.max_eta,
            min_spice=new.min_spice if spice_changed else self.min_spice,
            max_spice=new.max_spice if spice_changed else self.max_spice,
            diet=diet,
            allergens=sorted(set(self.allergens) | set(new.allergens)),
            unsupported=sorted(set(self.unsupported) | set(new.unsupported)),
            quantity=new.quantity or self.quantity,
            avoid=sorted(set(kept) | set(new.avoid)),
        )

    def for_profile(self, profile_diet: str, profile_allergens: list[str]) -> "RequestConstraints":
        """Drop what the profile already covers, so only the extra restrictions remain."""
        diet = self.diet if self.diet and DIET_RANK[self.diet] > DIET_RANK[profile_diet] else None
        extra = sorted(set(self.allergens) - set(profile_allergens))
        return self.model_copy(update={"diet": diet, "allergens": extra})

    def describe(self) -> str:
        return "; ".join(self.labels()) or "none"

    def labels(self) -> list[str]:
        parts = []
        if self.max_total:
            parts.append(f"total at most ₹{self.max_total}")
        if self.max_eta:
            parts.append(f"arrives within {self.max_eta} min")
        if self.min_spice:
            parts.append(f"spice {self.min_spice}+")
        if self.max_spice is not None:
            parts.append(f"spice at most {self.max_spice}")
        if self.diet:
            parts.append(f"{self.diet} only (said in this chat)")
        if self.allergens:
            parts.append(f"no {', '.join(self.allergens)} (said in this chat)")
        if self.unsupported:
            parts.append(f"allergic to {', '.join(self.unsupported)} (not tagged: can't guarantee)")
        if self.quantity:
            parts.append(f"quantity {self.quantity}")
        if self.avoid:
            parts.append(f"not {', '.join(self.avoid)}")
        return parts


def avoids(name: str, avoid: list[str]) -> bool:
    """True when a dish name contains a dish the user turned down ("dosa" in "Masala Dosa")."""
    low = name.lower()
    return any(re.search(rf"\b{re.escape(a)}s?\b", low) for a in avoid)


def _stem(word: str, dishes: frozenset[str]) -> str | None:
    """The dish word, also for a plural ("dosas"); None if it isn't one."""
    if word in dishes and word not in ALLERGEN_WORDS:
        return word
    return word[:-1] if word.endswith("s") and word[:-1] in dishes else None


def _runs(words: list[str], dishes: frozenset[str]) -> list[str]:
    """Every run of dish words: "kadai paneer chahiye, dosa nahi" -> kadai paneer, dosa."""
    runs, run = [], []
    for word in [*words, ""]:
        if stem := _stem(word, dishes):
            run.append(stem)
        elif run:
            runs.append(" ".join(run))
            run = []
    return runs


def _turned_down(low: str, dishes: frozenset[str]) -> list[str]:
    found = []
    for m in _AVOID_AFTER.finditer(low):  # "no dosa or idli", "not kadai paneer, give me..."
        run = []
        for word in re.findall(r"[a-z]+", m.group(1)):
            if stem := _stem(word, dishes):
                run.append(stem)
                continue
            if run:
                found.append(" ".join(run))
                run = []
            if word not in _JOINERS:
                break
        if run:
            found.append(" ".join(run))
    for m in _AVOID_BEFORE.finditer(low):  # "dosa nahi", "kadai paneer bilkul nahi"
        words = re.findall(r"[a-z]+", m.group(1))
        if words and not _stem(words[-1], dishes):
            words = words[:-1]  # one word in between: "dosa vosa nhi", "paneer bilkul nahi"
        run = []
        for word in reversed(words):
            if not (stem := _stem(word, dishes)):
                break
            run.insert(0, stem)
        if run:
            found.append(" ".join(run))
    return found


def _number(word: str, hinglish: bool) -> int | None:
    if word.isdigit():
        return int(word)
    return NUMBERS.get(word) or (HINDI_NUMBERS.get(word) if hinglish else None)


def extract(text: str, dishes: frozenset[str] = frozenset()) -> tuple[RequestConstraints, bool]:
    """The constraints stated in one message, and whether the user asked to start over.
    `dishes` (dish-name words from the dataset) lets it read dishes the user turned down."""
    low = text.lower()
    allergens, unsupported = set(), set()
    patterns = (_NEGATION, _FREE, _HINDI_NO)
    phrases = [m.group(1) for pattern in patterns for m in pattern.finditer(low)]
    for phrase in phrases:
        for word in re.findall(r"[a-z]+", phrase):
            if word in _STOP:
                break
            if word in ALLERGEN_WORDS:
                allergens.add(ALLERGEN_WORDS[word])
            elif word in NUT_WORDS:
                allergens |= {"tree_nut", "peanut"}
            elif word in UNSUPPORTED:
                unsupported.add(word)
    allergens &= set(ALLERGENS)

    diet = next((name for name, pattern in _DIET if pattern.search(low)), None)
    eta = next((int(g) for m in _ETA.finditer(low) for g in m.groups() if g), None)
    limit = next((int(g) for m in _LIMIT.finditer(low) for g in m.groups() if g), None)
    min_spice = max_spice = None
    if _MILD.search(low):
        max_spice = 2
    elif _SPICY.search(low):
        min_spice = 3

    hinglish = is_hinglish(text)
    quantity = None
    for pattern in (_QTY_MAKE, _QTY_FOR, _QTY_COUNT):
        if (m := pattern.search(low)) and (quantity := _number(m.group(1), hinglish)):
            break
    if quantity is not None and not 1 <= quantity <= 20:
        quantity = None

    avoid = _turned_down(low, dishes)
    wanted = [r for r in _runs(re.findall(r"[a-z]+", low), dishes) if not avoids(r, avoid)]

    found = RequestConstraints(
        max_total=limit,
        max_eta=eta,
        min_spice=min_spice,
        max_spice=max_spice,
        diet=diet,
        allergens=sorted(allergens),
        unsupported=sorted(unsupported),
        quantity=quantity,
        avoid=sorted(set(avoid)),
        wanted=wanted,
    )
    return found, bool(_RESET.search(low))
