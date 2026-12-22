"""Deterministic guardrails. Day 1: the restaurant-description sanitizer.

The sanitizer only reduces noise. The real injection defences are structural: the delivery
address is never a tool input, orders need a confirmation id, and open/closed comes from a
typed column, so a missed phrasing still can't change anything.
"""

import re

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
