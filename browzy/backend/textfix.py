"""Conservative spelling repair for Browzy's *control* vocabulary.

The browser parser is word/regex based, so one typo ("opne", "yotube",
"mubmai") used to make the whole instruction fall through to chat. This module
repairs only words that carry control meaning:

* command verbs at the start of a sentence,
* site names,
* origin/destination cities inside a route,
* month names next to a day number,
* travel vocabulary (flight / cheapest / passenger ...).

Search queries are never rewritten. A token is only replaced when it is one
edit away from a known term (two for long words) and appears in a context where
that term makes sense, so "play kendrick lamar" is left untouched.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from .travel import CITY_CODES

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------
COMMANDS = {
    "open", "goto", "navigate", "visit", "launch", "search", "find", "look",
    "play", "watch", "stream", "compare", "book", "reserve", "buy", "order",
    "fill", "summarize", "summarise", "click", "press", "show", "start",
    "create", "join", "send", "compose", "summarize", "check",
}

SITES = {
    "youtube", "google", "gmail", "github", "wikipedia", "amazon", "flipkart",
    "myntra", "meesho", "spotify", "reddit", "instagram", "linkedin",
    "netflix", "whatsapp", "facebook", "twitter", "ebay", "aliexpress",
    "skyscanner", "kayak", "expedia", "makemytrip", "cleartrip", "ixigo",
    "stackoverflow", "chatgpt", "zomato", "swiggy", "zepto", "blinkit",
    "irctc", "redbus", "oyo", "naukri", "indeed", "glassdoor",
}

CITIES = set(CITY_CODES)

MONTHS = {
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
}

TRAVEL = {
    "flight", "flights", "fly", "flying", "hotel", "hotels", "train",
    "trains", "bus", "buses", "cheapest", "cheap", "ticket", "tickets",
    "trip", "travel", "airport", "morning", "afternoon", "evening",
    "tomorrow", "today", "passenger", "passengers", "return", "departure",
    "oneway", "roundtrip",
    # Itinerary details people routinely misspell in a booking request.
    "depart", "arrival", "itinerary", "airfare", "layover", "nonstop",
}

POLITE_PREFIXES = {
    "", "please", "kindly", "hey", "hi", "ok", "okay", "can", "could", "pls", "plz",
}

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\u2019-]*")
_PROTECT_RE = re.compile(r"https?://\S+|www\.\S+|\S+@\S+\.\S+")
_TRAVEL_CONTEXT_RE = re.compile(
    r"\b(?:flight|flights|fly|flying|airport|ticket|tickets|trip|travel|"
    r"hotel|hotels|train|trains|bus|buses|passenger|passengers|airline)\b"
    r"|\bfrom\b.+\bto\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Damerau-Levenshtein (optimal string alignment)
# ---------------------------------------------------------------------------
def _distance(a: str, b: str, limit: int = 2) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2: Optional[List[int]] = None
    prev = list(range(len(b) + 1))
    for i, char_a in enumerate(a, 1):
        current = [i] + [0] * len(b)
        for j, char_b in enumerate(b, 1):
            cost = 0 if char_a == char_b else 1
            current[j] = min(
                prev[j] + 1,
                current[j - 1] + 1,
                prev[j - 1] + cost,
            )
            if (
                i > 1
                and j > 1
                and char_a == b[j - 2]
                and a[i - 2] == char_b
                and prev2 is not None
            ):
                current[j] = min(current[j], prev2[j - 2] + 1)
        prev2, prev = prev, current
    return prev[-1]


def _nearest(word: str, vocabulary: set, limit: int) -> Optional[str]:
    """Closest vocabulary entry within ``limit`` edits, or None.

    Ties are broken alphabetically rather than by set iteration order, so the
    same typo always maps to the same term on every run and machine.
    """
    low = word.lower()
    if low in vocabulary:
        return None
    best: Optional[str] = None
    best_distance = limit + 1
    for candidate in sorted(vocabulary):
        if abs(len(candidate) - len(low)) > limit:
            continue
        # Most real typos keep the first letter; requiring it avoids turning a
        # random query word into a site name.
        if limit == 1 and candidate[0] != low[0]:
            continue
        distance = _distance(low, candidate, limit)
        if distance < best_distance:
            best, best_distance = candidate, distance
    return best if best_distance <= limit else None


def _match_case(original: str, replacement: str) -> str:
    """Carry the original token's casing over to its corrected spelling."""
    if not original or not replacement:
        return replacement
    if original.isupper() and len(original) > 1:
        return replacement.upper()
    if original[0].isupper() and original[1:].islower():
        return replacement[:1].upper() + replacement[1:]
    return replacement


def normalize_typos(text: str) -> Tuple[str, List[Tuple[str, str]]]:
    """Return ``(corrected_text, [(original, corrected), ...])``.

    The correction list is deliberately small and user-facing: the panel uses
    it to explain "Reading 'mubmai' as 'Mumbai'" instead of silently guessing.
    """
    if not text or not text.strip():
        return text, []

    protected = [match.span() for match in _PROTECT_RE.finditer(text)]

    def in_protected(position: int) -> bool:
        return any(start <= position < end for start, end in protected)

    tokens = [
        (match.start(), match.end(), match.group(0))
        for match in _WORD_RE.finditer(text)
        if not in_protected(match.start())
    ]
    if not tokens:
        return text, []

    lowered = text.lower()
    travel_context = bool(_TRAVEL_CONTEXT_RE.search(lowered))

    replacements: Dict[Tuple[int, int], str] = {}
    notes: List[Tuple[str, str]] = []

    def replace(token: Tuple[int, int, str], new: str) -> None:
        if (token[0], token[1]) in replacements:
            return
        corrected = _match_case(token[2], new)
        if corrected == token[2]:
            return
        replacements[(token[0], token[1])] = corrected
        notes.append((token[2], corrected))

    # 1. Command verb at the start (after optional politeness).
    for token in tokens[:2]:
        prefix = text[: token[0]].strip(" ,.!?-").lower()
        if prefix not in POLITE_PREFIXES:
            continue
        if token[2].lower() in COMMANDS:
            break
        candidate = _nearest(token[2], COMMANDS, 1 if len(token[2]) >= 4 else 0)
        if candidate:
            replace(token, candidate)
            break

    # 2. Site names anywhere (one edit for words of 5+ letters).
    for token in tokens:
        word = token[2]
        if len(word) < 5 or word.lower() in SITES:
            continue
        candidate = _nearest(word, SITES, 1)
        if candidate:
            replace(token, candidate)

    # 3. Origin/destination cities inside a route ("from mubmai to hyd").
    if travel_context:
        previous: Dict[int, str] = {}
        for index, token in enumerate(tokens):
            if index:
                previous[index] = tokens[index - 1][2].lower()
        for index, token in enumerate(tokens):
            word = token[2]
            if len(word) < 4 or word.lower() in CITIES:
                continue
            before = previous.get(index, "")
            after = tokens[index + 1][2].lower() if index + 1 < len(tokens) else ""
            if before not in ("from", "to", "via") and after != "to":
                continue
            candidate = _nearest(word, CITIES, 1)
            if candidate:
                replace(token, CITY_CODES[candidate][0])

    # 4. Month names next to a day number ("24 novembar", "novembar 24").
    # Numbers are not word tokens, so inspect the raw text around the token.
    if travel_context:
        for token in tokens:
            word = token[2]
            if len(word) < 5 or word.lower() in MONTHS:
                continue
            before = text[max(0, token[0] - 6): token[0]]
            after = text[token[1]: token[1] + 6]
            if not (
                re.search(r"\d{1,2}(?:st|nd|rd|th)?\s*$", before, re.IGNORECASE)
                or re.match(r"\s*\d{1,2}(?:st|nd|rd|th)?\b", after, re.IGNORECASE)
            ):
                continue
            candidate = _nearest(word, MONTHS, 1)
            if candidate:
                replace(token, candidate.title())

    # 5. Travel vocabulary ("chepest flgiht", "passanger").
    if travel_context:
        for token in tokens:
            word = token[2]
            if len(word) < 5 or (token[0], token[1]) in replacements:
                continue
            if word.lower() in TRAVEL:
                continue
            limit = 2 if len(word) >= 8 else 1
            candidate = _nearest(word, TRAVEL, limit)
            if candidate:
                replace(token, candidate)

    if not replacements:
        return text, []

    output: List[str] = []
    cursor = 0
    for (start, end), new in sorted(replacements.items()):
        output.append(text[cursor:start])
        output.append(new)
        cursor = end
    output.append(text[cursor:])
    return "".join(output), notes
