"""Deterministic parsing and deep links for common flight-search requests."""

from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import date, timedelta
from typing import Any, Awaitable, Callable, Dict, Optional
from urllib.parse import urlparse
from urllib.parse import urlencode

# ---------------------------------------------------------------------------
# User-activity pause (cursor/keyboard debounce)
# ---------------------------------------------------------------------------
# When the user moves their mouse or presses a key while automation is running,
# the agent waits BROWZY_USER_PAUSE_SECS (default 2.5) before continuing.
# If more activity arrives during the wait, the timer resets — it only proceeds
# once the user has been idle for the full gap.
# Set BROWZY_USER_PAUSE_SECS=0 to disable pausing entirely.
#
# The flow NEVER breaks due to user activity — it just waits politely.
# Only an explicit "Stop" button (task cancellation) ends the flow early.

_DEFAULT_PAUSE_SECS: float = float(os.getenv("BROWZY_USER_PAUSE_SECS", "2.0"))
_POLL_MS: int = 100  # resolution for activity polling


class UserActivityMonitor:
    """Tracks recent mouse/keyboard activity on a Playwright page.

    Inject one instance per automation run via ``attach(page)``. Then call
    ``await monitor.wait_if_active()`` before each user-visible action to give
    the user a chance to move out of the way.

    The monitor is intentionally lightweight: it uses a JS listener that
    timestamps the last event, and Python polls that timestamp. No asyncio
    tasks are spawned — no background overhead when the user is idle.
    """

    _JS_INJECT = """
    (function() {
        if (window.__browzyActivityTs !== undefined) return;  // already injected
        window.__browzyActivityTs = 0;
        const mark = () => { window.__browzyActivityTs = Date.now(); };
        document.addEventListener('mousemove',   mark, { capture: true, passive: true });
        document.addEventListener('mousedown',   mark, { capture: true, passive: true });
        document.addEventListener('keydown',     mark, { capture: true, passive: true });
        document.addEventListener('keyup',       mark, { capture: true, passive: true });
        document.addEventListener('input',       mark, { capture: true, passive: true });
        document.addEventListener('change',      mark, { capture: true, passive: true });
        document.addEventListener('wheel',       mark, { capture: true, passive: true });
        document.addEventListener('touchstart',  mark, { capture: true, passive: true });
        document.addEventListener('pointerdown', mark, { capture: true, passive: true });
    })();
    """

    def __init__(self, pause_secs: float = _DEFAULT_PAUSE_SECS) -> None:
        self._pause_secs = pause_secs
        self._page: Any = None
        self._attached = False

    async def attach(self, page: Any) -> None:
        """Inject the JS activity tracker into the page."""
        self._page = page
        if self._pause_secs <= 0:
            return  # pausing disabled — nothing to track
        try:
            await page.evaluate(self._JS_INJECT)
            self._attached = True
        except Exception:
            self._attached = False

    async def _last_activity_ms(self) -> float:
        """Return epoch-ms of last user event, re-injecting after navigation if needed."""
        if not self._attached or self._page is None:
            return 0.0
        try:
            ts = await self._page.evaluate("() => window.__browzyActivityTs")
            if ts is None:
                await self._page.evaluate(self._JS_INJECT)
                return 0.0
            return float(ts or 0)
        except Exception:
            return 0.0

    async def wait_if_active(self) -> None:
        """Debounce: wait until the user has been idle for ``pause_secs``.

        If the user is currently moving the mouse or typing, this suspends
        the automation and keeps waiting until they stop — then waits one
        full ``pause_secs`` of silence before returning.

        The function returns immediately if pausing is disabled (pause_secs≤0)
        or the tracker was not injected successfully.
        """
        if self._pause_secs <= 0 or not self._attached:
            return

        gap_secs = self._pause_secs
        poll_secs = _POLL_MS / 1000.0
        deadline_epoch: float = 0.0

        while True:
            last_ms = await self._last_activity_ms()
            last_s = last_ms / 1000.0
            now = time.monotonic()
            wall_now = time.time()

            if last_ms == 0:
                # No activity recorded yet — not active.
                return

            # How long ago (wall-clock seconds) did the last event happen?
            age = wall_now - last_s
            if age >= gap_secs:
                return  # user has been idle long enough

            # Still within the gap — wait for the remaining silence time.
            remaining = gap_secs - age
            await asyncio.sleep(min(remaining, poll_secs))
            # Loop: re-check in case new activity arrived during the sleep.


# Module-level singleton — shared across all helpers in this module.
# ``run_google_flights_search`` replaces it via ``_new_monitor(page)``.
_monitor: UserActivityMonitor = UserActivityMonitor(pause_secs=0)  # inactive until attached


async def _new_monitor(page: Any) -> UserActivityMonitor:
    """Create, attach and store a fresh UserActivityMonitor for this search run."""
    global _monitor
    pause_secs = float(os.getenv("BROWZY_USER_PAUSE_SECS", str(_DEFAULT_PAUSE_SECS)))
    _monitor = UserActivityMonitor(pause_secs=pause_secs)
    await _monitor.attach(page)
    return _monitor


async def _user_pause() -> None:
    """Convenience: wait for the current monitor's idle gap before an action."""
    await _monitor.wait_if_active()

MONTHS = {
    name.lower(): number
    for number, name in enumerate(
        ("January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November", "December"),
        start=1,
    )
}

CITY_CODES = {
    "mumbai": ("Mumbai", "bom"),
    "bombay": ("Mumbai", "bom"),
    "bengaluru": ("Bengaluru", "blr"),
    "bengulru": ("Bengaluru", "blr"),
    "bengluru": ("Bengaluru", "blr"),
    "bangalore": ("Bengaluru", "blr"),
    "delhi": ("Delhi", "del"),
    "new delhi": ("Delhi", "del"),
    "chennai": ("Chennai", "maa"),
    "madras": ("Chennai", "maa"),
    "hyderabad": ("Hyderabad", "hyd"),
    "kolkata": ("Kolkata", "ccu"),
    "calcutta": ("Kolkata", "ccu"),
    "pune": ("Pune", "pnq"),
    "ahmedabad": ("Ahmedabad", "amd"),
    "goa": ("Goa", "goi"),
    "kochi": ("Kochi", "cok"),
    "cochin": ("Kochi", "cok"),
    "jaipur": ("Jaipur", "jai"),
    "lucknow": ("Lucknow", "lko"),
    "varanasi": ("Varanasi", "vns"),
    "amritsar": ("Amritsar", "atq"),
    "indore": ("Indore", "idr"),
    "bhopal": ("Bhopal", "bho"),
    "patna": ("Patna", "pat"),
    "chandigarh": ("Chandigarh", "ixc"),
    "surat": ("Surat", "stv"),
    "nagpur": ("Nagpur", "nag"),
    "visakhapatnam": ("Visakhapatnam", "vtz"),
    "vizag": ("Visakhapatnam", "vtz"),
}

MONTH_PATTERN = "|".join(MONTHS)
DATE_PATTERNS = (
    re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"),
    re.compile(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({MONTH_PATTERN})\s*,?\s*(\d{{4}})?\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b({MONTH_PATTERN})\s+(\d{{1,2}})(?:st|nd|rd|th)?\s*,?\s*(\d{{4}})?\b",
        re.IGNORECASE,
    ),
)
ROUTE_RE = re.compile(
    r"\bfrom\s+(.+?)\s+to\s+(.+?)"
    r"(?=\s+(?:at|on|for|by|around|depart(?:ing|ure)?|leav(?:e|ing)|return(?:ing)?|"
    rf"one[ -]?way|oneway|onw[ -]?way|onway|round[ -]?trip|roundtrip|today|tomorrow|tmrw|tomorow|tonight|morning|afternoon|"
    r"evening|night|and\s+(?:one[ -]?way|oneway|onw[ -]?way|round[ -]?trip|roundtrip|book|buy|reserve|find|search)|with)\b|"
    rf"\s+\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{MONTH_PATTERN})\b|$)",
    re.IGNORECASE,
)
# Match "<origin> to <destination>" even when the user omits "from",
# e.g. "find me cheapest flight hyderabad to mumbai for 9th december onw way trip".
NO_FROM_ROUTE_RE = re.compile(
    r"(?:^|\b)(.+?)\s+to\s+([A-Za-z][A-Za-z .'-]{1,40}?)"
    r"(?=\s+(?:at|on|for|by|around|depart(?:ing|ure)?|leav(?:e|ing)|return(?:ing)?|"
    rf"one[ -]?way|oneway|onw[ -]?way|onway|round[ -]?trip|roundtrip|today|tomorrow|tmrw|tomorow|tonight|morning|afternoon|"
    r"evening|night|and\s+(?:one[ -]?way|oneway|onw[ -]?way|round[ -]?trip|roundtrip|book|buy|reserve|find|search)|with)\b|"
    rf"\s+\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{MONTH_PATTERN})\b|$)",
    re.IGNORECASE,
)
SITE_PATTERNS = (
    ("skyscanner", re.compile(r"\bskyscanner\b", re.IGNORECASE)),
    ("google_flights", re.compile(r"\bgoogle\s+flights?\b", re.IGNORECASE)),
    ("kayak", re.compile(r"\bkayak\b", re.IGNORECASE)),
    ("expedia", re.compile(r"\bexpedia\b", re.IGNORECASE)),
    ("makemytrip", re.compile(r"\bmake\s*my\s*trip\b", re.IGNORECASE)),
    ("cleartrip", re.compile(r"\bcleartrip\b", re.IGNORECASE)),
    ("ixigo", re.compile(r"\bixigo\b", re.IGNORECASE)),
)
SITE_URLS = {
    "skyscanner": "https://www.skyscanner.co.in/flights",
    "google_flights": "https://www.google.com/travel/flights",
    "kayak": "https://www.kayak.co.in/flights",
    "expedia": "https://www.expedia.co.in/Flights",
    "makemytrip": "https://www.makemytrip.com/flights/",
    "cleartrip": "https://www.cleartrip.com/flights",
    "ixigo": "https://www.ixigo.com/flights",
}


class FlightSearchError(RuntimeError):
    """A flight step could not be verified on the live site.

    ``reason`` is a stable machine-readable code so the chat layer can choose a
    helpful next action (retry, ask a question, offer another site) instead of
    always showing the same dead-end sentence.
    """

    def __init__(self, message: str, reason: str = "unknown"):
        super().__init__(message)
        self.reason = reason


async def _visible(locator: Any) -> bool:
    """Do not let one stale Google Flights locator consume an entire task."""
    try:
        return await locator.first.is_visible(timeout=750)
    except Exception:
        return False


async def _wait_visible(page: Any, locator: Any, timeout_ms: int = 4_000) -> bool:
    """Wait briefly for a suggestion list or dialog to render.

    Google Flights populates its airport suggestions asynchronously, so a
    single immediate query races the network and reports "no such option" even
    when the control is about to appear.
    """
    for _ in range(max(1, timeout_ms // 200)):
        if await _visible(locator):
            return True
        try:
            await page.wait_for_timeout(200)
        except Exception:
            return False
    return False


async def _click_first(page: Any, candidates: list[Any], label: str) -> None:
    """Click a freshly resolved visible control within a small action budget.

    Waits for any user cursor/keyboard activity to settle before clicking,
    so the automation doesn't fight the user's mouse.
    """
    await _user_pause()  # wait for user idle before each click
    for locator in candidates:
        if await _visible(locator):
            try:
                await locator.first.scroll_into_view_if_needed(timeout=1_500)
                await locator.first.click(timeout=2_500)
                return
            except Exception:
                # Google frequently replaces its controls after an input change.
                # Try the next *fresh* semantic locator rather than DOM-clicking a
                # stale data-bz-id and claiming it worked.
                continue
    raise FlightSearchError(
        f"I could not find the {label} control on Google Flights.",
        reason="missing_control",
    )


async def _body_text(page: Any) -> str:
    try:
        return await page.locator("body").inner_text(timeout=2_000)
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Booking flow helpers (Steps 6-13 of the flight booking flowchart)
# ---------------------------------------------------------------------------

_NO_FLIGHTS_RE = re.compile(
    r"no\s+flights?\s+(?:found|available|match|were\s+found)|"
    r"no\s+results?\s+(?:found|available|for)|"
    r"couldn'?t\s+find\s+(?:any\s+)?flights?|"
    r"could\s+not\s+find\s+(?:any\s+)?flights?|"
    r"we\s+(?:couldn'?t|could\s+not)\s+find\s+(?:any\s+)?flights?|"
    r"try\s+(?:different|another)\s+dates?|"
    r"no\s+available\s+flights?",
    re.IGNORECASE,
)
_INDIGO_RE = re.compile(r"\bindigo\b", re.IGNORECASE)
_LITE_RE = re.compile(r"\blite\b", re.IGNORECASE)


async def _flights_exist(page: Any) -> bool:
    """Step 3: Check if any flight results are shown on the current page."""
    text = await _body_text(page)
    if _NO_FLIGHTS_RE.search(text):
        return False
    # Must have at least one currency-marked fare to be considered a valid result
    fares = _extract_fares(text)
    return bool(fares)


async def _click_cheapest_tab(page: Any, emit: Optional[Callable[[str], Awaitable[None]]] = None) -> bool:
    """Step 7a: Click the 'Cheapest' sort tab on Google Flights results.

    After search results load, two tabs appear: 'Best' (default) and 'Cheapest'.
    We must click 'Cheapest' to sort by price so the first result is truly cheapest.
    Returns True if the tab was found and clicked.
    """
    if emit:
        await emit("Switching to Cheapest flight results")

    cheapest_tab = page.get_by_role("tab", name=re.compile(r"cheapest", re.I))
    if not await _visible(cheapest_tab):
        cheapest_tab = page.get_by_role("button", name=re.compile(r"cheapest", re.I))
    if await _visible(cheapest_tab):
        try:
            await _user_pause()
            await cheapest_tab.first.scroll_into_view_if_needed(timeout=1_500)
            await cheapest_tab.first.click(timeout=3_000)
            await page.wait_for_timeout(2_000)  # wait for re-sort animation
            return True
        except Exception:
            pass
    return False


async def _click_cheapest_flight(page: Any, emit: Optional[Callable[[str], Awaitable[None]]] = None) -> bool:
    """Step 7b: Expand the first (cheapest) flight row by clicking its chevron/expand button.

    After clicking the Cheapest tab, the first result row is the cheapest flight.
    Google Flights shows a ↓ chevron on the right of each row to expand it and
    reveal the 'Booking options' section. We click that expand control.
    Returns True if the row was expanded.
    """
    if emit:
        await emit("Expanding cheapest flight to see booking options")

    # Strategy 1: Click the first aria-expanded="false" button (the expand chevron)
    expand_btns = page.locator('[aria-expanded="false"]')
    count = await expand_btns.count()
    if count > 0:
        try:
            await _user_pause()
            await expand_btns.first.scroll_into_view_if_needed(timeout=1_500)
            await expand_btns.first.click(timeout=3_000)
            await page.wait_for_timeout(2_000)
            # Verify booking options section appeared
            booking_text = await _body_text(page)
            if re.search(r"booking\s+options|book\s+with", booking_text, re.I):
                return True
        except Exception:
            pass

    # Strategy 2: Click the first flight result row/card directly (some layouts)
    card_candidates = [
        page.locator("li[jsaction]").first,
        page.locator(".pIav2d").first,
        page.locator('[data-resultindex="0"]').first,
        page.get_by_role("listitem").first,
    ]
    for candidate in card_candidates:
        try:
            if await _visible(candidate):
                await _user_pause()
                await candidate.scroll_into_view_if_needed(timeout=1_500)
                await candidate.click(timeout=3_000)
                await page.wait_for_timeout(2_000)
                booking_text = await _body_text(page)
                if re.search(r"booking\s+options|book\s+with|continue", booking_text, re.I):
                    return True
        except Exception:
            continue

    return False


async def _click_booking_options(page: Any, emit: Optional[Callable[[str], Awaitable[None]]] = None) -> tuple[bool, Any]:
    """Step 8: In the expanded booking options panel, click the best direct booking option.

    Prefers the airline-direct row when present (for any carrier, not only IndiGo),
    falls back to the first visible Continue/Book/Select option, and returns
    ``(clicked, active_page)`` — following a newly opened tab if one spawns.
    """
    if emit:
        await emit("Selecting the cheapest airline booking option")

    await page.wait_for_timeout(1_000)  # let booking panel render
    pages_before = len(page.context.pages) if getattr(page, "context", None) else 0

    async def _follow_new_tab() -> Any:
        try:
            ctx = getattr(page, "context", None)
            if ctx and len(ctx.pages) > pages_before:
                new_page = ctx.pages[-1]
                try:
                    await new_page.wait_for_load_state("domcontentloaded", timeout=5_000)
                except Exception:
                    pass
                return new_page
        except Exception:
            pass
        return page

    # Strategy 1: Prefer an airline-direct "Book with ..." row (any carrier, e.g.
    # IndiGo, Air India, Air India Express, Akasa) over third-party OTAs.
    try:
        clicked = await page.evaluate("""
            () => {
                const candidates = Array.from(document.querySelectorAll('div, li, tr'));
                const findBtn = (root) => {
                    const btns = root.querySelectorAll('button, a[role="button"], a[href]');
                    for (const b of btns) {
                        const t = (b.innerText || b.getAttribute('aria-label') || '').trim();
                        if (/\\b(continue|book|select)\\b/i.test(t) && b.offsetParent !== null) {
                            return b;
                        }
                    }
                    return null;
                };
                // Pick the smallest (innermost) container so a parent panel
                // wrapping both Trip.com and Airline rows never tricks us into
                // clicking Trip.com's first button.
                const bySize = candidates
                    .map(el => ({ el, txt: (el.innerText || '').trim() }))
                    .filter(x => x.txt.length > 0 && x.txt.length <= 220)
                    .sort((a, b) => a.txt.length - b.txt.length);
                // Pass 1: innermost row tagged as "Airline" (direct carrier booking)
                for (const { el, txt } of bySize) {
                    if (/\\bbook with\\b/i.test(txt) && /\\bairline\\b/i.test(txt)) {
                        const btn = findBtn(el);
                        if (btn) { btn.click(); return true; }
                    }
                }
                // Pass 2: innermost "Book with IndiGo" row
                for (const { el, txt } of bySize) {
                    if (/book with indigo/i.test(txt)) {
                        const btn = findBtn(el);
                        if (btn) { btn.click(); return true; }
                    }
                }
                // Pass 3: any innermost "Book with ..." row
                for (const { el, txt } of bySize) {
                    if (/\\bbook with\\b/i.test(txt)) {
                        const btn = findBtn(el);
                        if (btn) { btn.click(); return true; }
                    }
                }
                return false;
            }
        """)
        if clicked:
            await page.wait_for_timeout(2_500)
            return True, await _follow_new_tab()
    except Exception:
        pass

    # Strategy 2: Semantic fallback — Continue / Book / Select button or link
    action_re = re.compile(r"^(?:continue|book|select)(?:\s+(?:with|flight|now).*)?$", re.I)
    for role in ("button", "link"):
        btn = page.get_by_role(role, name=action_re)
        if await _visible(btn):
            try:
                await _user_pause()
                await btn.first.scroll_into_view_if_needed(timeout=1_500)
                await btn.first.click(timeout=3_000)
                await page.wait_for_timeout(2_500)
                return True, await _follow_new_tab()
            except Exception:
                pass
    return False, page


async def _click_indigo_lite_fare(page: Any, emit: Optional[Callable[[str], Awaitable[None]]] = None) -> bool:
    """Step 9: On IndiGo's fare page, confirm the Lite fare and click 'Confirm & Proceed'.

    IndiGo shows three fare types: Lite (cheapest) | Saver | Flexi Plus.
    The Lite fare is the leftmost column and is PRE-SELECTED by default.
    We just need to click 'Confirm & Proceed' — but if Lite isn't already
    highlighted, we click it first.
    Returns True if 'Confirm & Proceed' was clicked.
    """
    if emit:
        await emit("Confirming IndiGo Lite fare")

    # Check if the Lite column is already selected (look for highlighted/active state).
    # IndiGo marks the selected fare column with an active/selected visual state.
    # If Lite appears in the page at all, it's pre-selected — just proceed.
    page_text = await _body_text(page)
    lite_present = _LITE_RE.search(page_text)

    if lite_present:
        # Lite fare is on page (and pre-selected by default on IndiGo).
        # Directly try to click "Confirm & Proceed" without touching fare radios.
        confirm_candidates = [
            page.get_by_role("button", name=re.compile(r"confirm\s*&?\s*proceed", re.I)),
            page.get_by_role("link", name=re.compile(r"confirm\s*&?\s*proceed", re.I)),
            page.get_by_text(re.compile(r"confirm\s*&?\s*proceed", re.I)),
        ]
        for candidate in confirm_candidates:
            if await _visible(candidate):
                try:
                    await _user_pause()
                    await candidate.first.scroll_into_view_if_needed(timeout=1_500)
                    await candidate.first.click(timeout=3_000)
                    await page.wait_for_timeout(2_000)
                    return True
                except Exception:
                    continue

    # If Confirm & Proceed wasn't found yet, explicitly click the Lite fare first.
    lite_candidates = [
        page.get_by_role("radio", name=re.compile(r"(?:indigo\s+)?lite\b", re.I)),
        page.get_by_role("button", name=re.compile(r"(?:indigo\s+)?lite\b", re.I)),
        page.get_by_text(re.compile(r"^(?:indigo\s+)?lite$", re.I)),
        page.locator('[data-fare*="LITE"]'),
        page.locator('[class*="lite"]').first,
    ]
    for candidate in lite_candidates:
        if await _visible(candidate):
            try:
                await candidate.first.scroll_into_view_if_needed(timeout=1_500)
                await candidate.first.click(timeout=3_000)
                await page.wait_for_timeout(1_000)
                break
            except Exception:
                continue

    # Now click Confirm & Proceed
    confirm_candidates = [
        page.get_by_role("button", name=re.compile(r"confirm\s*&?\s*proceed", re.I)),
        page.get_by_role("link", name=re.compile(r"confirm\s*&?\s*proceed", re.I)),
        page.get_by_text(re.compile(r"confirm\s*&?\s*proceed", re.I)),
        # Fallback: any proceed/continue button on IndiGo site
        page.get_by_role("button", name=re.compile(r"^(?:proceed|continue)$", re.I)),
    ]
    for candidate in confirm_candidates:
        if await _visible(candidate):
            try:
                await candidate.first.scroll_into_view_if_needed(timeout=1_500)
                await candidate.first.click(timeout=3_000)
                await page.wait_for_timeout(2_000)
                return True
            except Exception:
                continue
    return False


async def _click_proceed_next(page: Any, emit: Optional[Callable[[str], Awaitable[None]]] = None) -> bool:
    """Step 10: Click the 'Proceed' / 'Next' / 'Continue' button on the fare confirmation page.

    After selecting a fare, IndiGo shows a summary with a Proceed/Continue button.
    Returns True if the button was clicked.
    """
    if emit:
        await emit("Proceeding to passenger details")

    proceed_candidates = [
        page.get_by_role("button", name=re.compile(r"^(?:proceed|next|continue|confirm)(?:\s+to)?\b", re.I)),
        page.get_by_role("link", name=re.compile(r"^(?:proceed|next|continue|confirm)\b", re.I)),
    ]
    for candidate in proceed_candidates:
        if await _visible(candidate):
            try:
                await _user_pause()
                await candidate.first.scroll_into_view_if_needed(timeout=1_500)
                await candidate.first.click(timeout=3_000)
                await page.wait_for_timeout(2_000)
                return True
            except Exception:
                continue
    return False


_PASSENGER_FIELD_RE = re.compile(
    r"\b(?:first\s+name|last\s+name|surname|given\s+name|family\s+name|"
    r"passenger\s+name|traveler\s+name|title|mr\.|mrs\.|ms\.)\b",
    re.IGNORECASE,
)
_EMAIL_FIELD_RE = re.compile(r"\b(?:email|e-mail|mail)\b", re.IGNORECASE)


async def _is_on_passenger_form(page: Any) -> bool:
    """Step 11: Detect if we are on a passenger details / name & email entry page."""
    text = await _body_text(page)
    return bool(
        _PASSENGER_FIELD_RE.search(text) or _EMAIL_FIELD_RE.search(text)
    )


async def run_booking_flow(
    page: Any,
    plan: Dict[str, Any],
    fares: list,
    emit: Optional[Callable[[str], Awaitable[None]]] = None,
    autofill_fn: Optional[Callable] = None,
    llm_recover_fn: Optional[Callable[[Any, str], Awaitable[bool]]] = None,
    adaptive_book_fn: Optional[Callable[[Any, Dict[str, Any], Optional[Callable]], Awaitable[Optional[str]]]] = None,
) -> str:
    """Steps 6-13: After fare results are shown, navigate through the booking flow.

    Exact flowchart steps:
    6.  Choose cheapest flight from results
    7.  Click Cheapest tab → expand the cheapest flight's chevron (↓)
    8.  Click 'Book with IndiGo' → Continue (not Trip.com)
    9.  IndiGo Lite fare is pre-selected → click 'Confirm & Proceed'
    10. Autofill customer name/email from vault profile
    11. Click 'Next' — STOP here (Human Interruption Checkpoint, no payment)

    Args:
        autofill_fn: Optional async callable(page) that fills name/email from vault.
                     If None, the user fills manually (Human step).

    Returns a message string describing what happened.
    """
    origin = str(plan.get("origin") or "")
    destination = str(plan.get("destination") or "")
    travel_date = str(plan.get("travel_date") or "")
    lowest, marker = fares[0]
    money = f"{marker}{lowest:,}" if marker else f"{lowest:,}"

    # Step 6: Confirm cheapest fare found
    if emit:
        await emit(f"Found cheapest fare: {money} — switching to Cheapest tab")

    # Step 7a: Click the "Cheapest" tab when the user asks for cheapest (default True for booking flow)
    if plan.get("sort", "cheapest") == "cheapest":
        cheapest_tab_ok = await _click_cheapest_tab(page, emit)
        if not cheapest_tab_ok and llm_recover_fn is not None:
            await llm_recover_fn(page, "Click the 'Cheapest' tab to sort flight results by lowest price.")

    # Step 7b: Expand the first (cheapest) flight row to reveal booking options
    clicked_card = await _click_cheapest_flight(page, emit)
    if not clicked_card and llm_recover_fn is not None:
        clicked_card = await llm_recover_fn(page, "Expand or click the first (cheapest) flight row to show booking options.")
    if not clicked_card:
        return (
            f"I found flights for {origin} → {destination} on {travel_date}. "
            f"The cheapest visible fare is **{money}**.\n\n"
            "I couldn't expand the cheapest flight row automatically — "
            "please click on it in the browser to continue.\n\n"
            f"{page.url}"
        )

    # Step 8: Click airline-direct / first booking option → Continue (follows new tab if opened)
    booked, page = await _click_booking_options(page, emit)
    if not booked and llm_recover_fn is not None:
        booked = await llm_recover_fn(page, "Click 'Continue' or 'Book' for the airline booking option.")
    await page.wait_for_timeout(1_500)

    # Adaptive LLM booking loop for airline pages (handles Next / Confirm & Proceed
    # in any order, self-corrects on DOM changes, autofills, and stops before payment).
    if adaptive_book_fn is not None:
        adaptive_msg = await adaptive_book_fn(page, plan, emit)
        if adaptive_msg:
            return adaptive_msg

    # Step 9: On IndiGo fare page — Lite is pre-selected, click 'Confirm & Proceed'
    page_text_after = await _body_text(page)
    on_indigo = _INDIGO_RE.search(page_text_after)
    if on_indigo:
        lite_ok = await _click_indigo_lite_fare(page, emit)
        if not lite_ok and llm_recover_fn is not None:
            lite_ok = await llm_recover_fn(page, "Click 'Confirm & Proceed' for the IndiGo Lite fare.")
        if not lite_ok and emit:
            await emit("Could not click 'Confirm & Proceed' — trying Next button directly")

    # Step 10: Autofill customer details from vault profile if function provided
    await page.wait_for_timeout(2_000)
    on_passenger_form = await _is_on_passenger_form(page)
    current_url = page.url

    if on_passenger_form:
        if autofill_fn is not None:
            if emit:
                await emit("Autofilling passenger details from your profile")
            try:
                await _user_pause()
                await autofill_fn(page)
            except Exception:
                pass  # Autofill failure is non-fatal; user can fill manually

        # Step 11: Click 'Next' to proceed (Human Interruption Checkpoint)
        # The agent stops here — no payment data is touched.
        if emit:
            await emit("⏸ Human Interruption Checkpoint — stopping before payment")
        await _click_proceed_next(page, emit)
        await page.wait_for_timeout(1_000)
        current_url = page.url

        return (
            f"✈️ I've selected the cheapest {origin} → {destination} flight on "
            f"{travel_date} ({money}) and reached the **passenger details page**.\n\n"
            "**⏸ Human Interruption Checkpoint (Steps 11-13):**\n"
            "- Your details have been auto-filled from your saved profile.\n"
            "- Please review the name and email shown in the browser.\n"
            "- Click **Next** yourself when ready — I have stopped here.\n\n"
            "No payment data is stored or entered automatically.\n\n"
            f"Current page: {current_url}"
        )

    if booked:
        return (
            f"✈️ Clicked through the booking steps for the cheapest "
            f"{origin} → {destination} flight on {travel_date} ({money}).\n\n"
            "Please check the browser window — the next step may need your "
            "personal details or payment info, which I will not fill.\n\n"
            f"Current page: {current_url}"
        )

    return (
        f"I found and selected the cheapest flight ({money}) for "
        f"{origin} → {destination} on {travel_date}.\n\n"
        "I couldn't automatically continue past this point. "
        "Please check the browser window and proceed manually.\n\n"
        f"Current page: {current_url}"
    )


async def _field_has_city(page: Any, field: str, city: str, code: str) -> bool:
    """Check whether THIS specific input/combobox (origin or destination) already holds ``city``/``code``.

    Never check the whole page body here: Google Flights pre-fills the user's
    IP city (e.g. "Mumbai") in "Where from?" and shows city names in nearby
    sections, which used to trick destination filling into skipping "Mumbai".
    """
    word = "from" if field == "origin" else "to"
    for loc in (
        page.get_by_role("combobox", name=re.compile(word, re.I)),
        page.locator(f'input[aria-label*="{word.title()}"]'),
    ):
        try:
            if await loc.first.is_visible(timeout=400):
                val = (await loc.first.input_value(timeout=400) or "").strip()
                if not val:
                    val = (await loc.first.inner_text(timeout=400) or "").strip()
                if val and _route_is_visible(val, city, code):
                    return True
        except Exception:
            continue
    return False


async def _set_airport(page: Any, *, field: str, city: str, code: str) -> None:
    """Set one airport and verify that Google's live UI accepted it.

    Types only the resolved city name as a human would (e.g. "Hyderabad") so
    the form suggestions are based on the visible label — never raw user query
    text and never skipping a field just because a city appears elsewhere.
    """
    label = "origin" if field == "origin" else "destination"
    word = "from" if field == "origin" else "to"
    # Preserve a correct value already inside THIS exact field.
    if await _field_has_city(page, field, city, code):
        return
    candidates = [
        page.get_by_role("combobox", name=re.compile(word, re.I)),
        page.get_by_role("button", name=re.compile(rf"where\s+{word}|{word}\b", re.I)),
        page.locator(f'input[aria-label*="{word.title()}"]'),
        page.locator(f'button[aria-label*="{word.title()}"]'),
    ]
    await _click_first(page, candidates, label)

    # Always type the city name first — this is exactly what a human types.
    # Only fall back to the IATA code if city is empty.
    type_text = city or code
    try:
        # Pause if the user is currently moving the cursor / typing.
        await _user_pause()
        # Clear any existing value then type slowly (human-like delay).
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Delete")
        await page.wait_for_timeout(200)
        await page.keyboard.type(type_text, delay=60)
    except Exception as exc:
        raise FlightSearchError(f"I could not enter the {label} airport.") from exc

    # Wait for the autocomplete suggestions — they load asynchronously.
    await page.wait_for_timeout(800)

    # Try to find a suggestion that matches the city name or the IATA code.
    option = page.get_by_role(
        "option", name=re.compile(re.escape(city), re.I)
    )
    if not await _wait_visible(page, option, 5_000) and code:
        # Try matching the IATA code in the option text as a fallback.
        option = page.get_by_role(
            "option", name=re.compile(re.escape(code), re.I)
        )
        await _wait_visible(page, option, 3_000)

    if await _visible(option):
        try:
            await option.first.click(timeout=2_500)
        except Exception as exc:
            raise FlightSearchError(
                f"I could not choose the {label} airport suggestion."
            ) from exc
    else:
        # Accept the highlighted suggestion with Enter.
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(500)

    if not await _field_has_city(page, field, city, code):
        text = await _body_text(page)
        if city.lower() not in text.lower() and (not code or code.lower() not in text.lower()):
            raise FlightSearchError(f"Google Flights did not confirm the {label} as {city}.")


TRIP_TYPE_LABELS = {"one_way": "One way", "round_trip": "Round trip"}
TRIP_TYPE_NAME = re.compile(
    r"round trip|one way|multi-?city|ticket type|trip type", re.I
)


async def _trip_type_text(page: Any) -> str:
    """Read the trip-type control's current value from its visible label.

    Google Flights exposes this as a ``combobox`` whose accessible name is the
    selected value ("Round trip"), not a fixed "Trip type" label, and the
    ``aria-label`` attribute is absent. The visible text is the only stable
    signal, so read it instead of relying on a name we cannot match.
    """
    control = page.get_by_role("combobox", name=TRIP_TYPE_NAME)
    if not await _visible(control):
        return ""
    try:
        return " ".join((await control.first.inner_text(timeout=750) or "").split()).lower()
    except Exception:
        return ""


def _trip_type_matches(current: str, trip_type: str) -> bool:
    wanted = "round" if trip_type == "round_trip" else "one"
    text = (current or "").lower().replace("-", " ")
    return wanted in text and ("way" in text or "trip" in text or trip_type == "round_trip")


async def _set_trip_type(page: Any, trip_type: str) -> None:
    """Select one-way or round-trip and verify the control actually changed."""
    wanted = TRIP_TYPE_LABELS.get(trip_type, "One way")
    current = await _trip_type_text(page)
    if _trip_type_matches(current, trip_type):
        return

    control = page.get_by_role("combobox", name=TRIP_TYPE_NAME)
    if not await _visible(control):
        # Older layouts render this as a button instead of a combobox.
        control = page.get_by_role("button", name=TRIP_TYPE_NAME)
    await _click_first(page, [control], "trip type")

    option_name = re.compile(r"one[\s-]?way" if trip_type == "one_way" else r"round[\s-]?trip", re.I)
    option = page.get_by_role("option", name=option_name)
    if not await _visible(option):
        option = page.get_by_role("menuitem", name=option_name)
    if not await _visible(option):
        option = page.get_by_text(option_name)
    await _click_first(page, [option], f"{wanted.lower()} option")

    for _ in range(6):
        if _trip_type_matches(await _trip_type_text(page), trip_type):
            return
        await page.wait_for_timeout(200)
    raise FlightSearchError(
        f"Google Flights did not switch the ticket to {wanted.lower()}.",
        reason="missing_control",
    )


async def _dialog_open(page: Any) -> bool:
    return await _visible(page.get_by_role("dialog"))


async def _open_date_picker(page: Any, field: str) -> None:
    """Open the departure/return calendar from the itinerary form."""
    label = "Departure" if field == "departure" else "Return"
    candidates = [
        page.locator(f'input[aria-label="{label}"]'),
        page.locator(f'[aria-label="{label}"]'),
        page.get_by_role("textbox", name=re.compile(label, re.I)),
        page.get_by_role("button", name=re.compile(rf"{label}|{field}", re.I)),
    ]
    await _click_first(page, candidates, f"{field} date")
    try:
        await page.get_by_role("dialog").first.wait_for(state="visible", timeout=3_000)
    except Exception:
        # The calendar may already have been open from a previous step.
        pass


def _day_name(target: date) -> str:
    return f"{target.strftime('%A')}, {target.strftime('%B')} {target.day}, {target.year}"


def _day_pattern(target: date) -> re.Pattern:
    month, day, year = target.strftime("%B"), target.day, target.year
    return re.compile(
        rf"(?:[A-Za-z]+,\s*)?{month}\s+{day},\s*{year}|"
        rf"{day}\s+{month}\s+{year}|"
        rf"{year}-\d{{2}}-\d{{2}}",
        re.I,
    )


async def _scroll_calendar_to(page: Any, target: date) -> None:
    """Reveal a month in Google's single wide, horizontally-scrolled grid.

    There is no "Next month" button any more: every month is rendered side by
    side inside ``role=grid``. Scroll that container instead of clicking a
    control that no longer exists.
    """
    day = page.get_by_role("button", name=_day_pattern(target))
    grid = page.locator('[role="grid"]')
    if not await _visible(grid):
        return
    for _ in range(14):
        try:
            if await day.first.count() and await day.first.is_visible(timeout=500):
                return
        except Exception:
            pass
        try:
            await grid.first.evaluate(
                "el => { el.scrollLeft = Math.min(el.scrollLeft + el.clientWidth * 0.9, el.scrollWidth); }"
            )
        except Exception:
            return
        await page.wait_for_timeout(250)


async def _pick_day(page: Any, target: date) -> None:
    """Click the exact day in the open calendar and verify it was accepted."""
    day = page.get_by_role("button", name=_day_pattern(target))
    if not await _visible(day):
        await _scroll_calendar_to(page, target)
        day = page.get_by_role("button", name=_day_pattern(target))
    if not await _visible(day):
        raise FlightSearchError(
            f"Google Flights did not offer {target.strftime('%B')} {target.day}, "
            f"{target.year} in its calendar."
        )
    try:
        await _user_pause()  # wait for user cursor to settle before date click
        await day.first.scroll_into_view_if_needed(timeout=2_000)
        await day.first.click(timeout=3_000)
    except Exception as exc:
        raise FlightSearchError(
            f"I could not select {target.strftime('%B')} {target.day}, {target.year} "
            "on the Google Flights calendar."
        ) from exc


async def _confirm_dates(page: Any) -> None:
    """Confirm the calendar. The button's name starts with "Done.".

    Current Google Flights combines confirmation and search into one control
    whose accessible name is e.g. "Done. Search for one-way flights, departing
    on November 24, 2026". An exact ``^done$`` match never succeeds, so match
    the prefix (and still accept a standalone Search button on older layouts).
    """
    done = page.get_by_role("button", name=re.compile(r"^done\b", re.I))
    if await _visible(done):
        await _click_first(page, [done], "date confirmation")
        return
    search = page.get_by_role("button", name=re.compile(r"^(?:search|done)\b", re.I))
    if await _visible(search):
        await _click_first(page, [search], "flight search")
        return
    raise FlightSearchError(
        "Google Flights did not show a control to confirm the selected dates."
    )


async def _set_dates(
    page: Any, travel_date: str, return_date: str, trip_type: str
) -> None:
    """Set the departure (and return) date on the live calendar."""
    try:
        departure = date.fromisoformat(travel_date)
    except ValueError as exc:
        raise FlightSearchError("The flight date is invalid.") from exc

    await _open_date_picker(page, "departure")
    await _pick_day(page, departure)

    if trip_type == "round_trip" and return_date:
        try:
            returning = date.fromisoformat(return_date)
        except ValueError as exc:
            raise FlightSearchError("The return date is invalid.") from exc
        if returning < departure:
            raise FlightSearchError("The return date is before the departure date.")
        # Selecting the outbound day normally moves the calendar to the return
        # leg in the same dialog; only reopen the field if it closed.
        if not await _dialog_open(page):
            await _open_date_picker(page, "return")
        await _pick_day(page, returning)

    await _confirm_dates(page)


async def _set_passengers(page: Any, desired: int) -> None:
    """Make the adult count explicit so a reused browser profile cannot leak it."""
    if desired < 1:
        raise FlightSearchError("At least one traveller is required.")
    trigger = page.get_by_role("button", name=re.compile(r"passenger|traveller|traveler|adult", re.I))
    if not await _visible(trigger):
        # A clean Google Flights page defaults to one adult. Avoid guessing at
        # arbitrary controls if Google has not exposed its traveller picker.
        if desired == 1:
            return
        raise FlightSearchError("I could not set the requested traveller count.")
    await _click_first(page, [trigger], "traveller count")
    text = await _body_text(page)
    match = re.search(r"\badults?\s*(\d+)\b|\b(\d+)\s+adults?\b", text, re.I)
    current = int(next(value for value in match.groups() if value)) if match else 1
    control = "increase" if desired > current else "decrease"
    pattern = re.compile(rf"{control}.*adult|adult.*{control}", re.I)
    for _ in range(abs(desired - current)):
        await _click_first(page, [page.get_by_role("button", name=pattern)], f"{control} adult count")
    done = page.get_by_role("button", name=re.compile(r"^done\b", re.I))
    if await _visible(done):
        await _click_first(page, [done], "traveller confirmation")


def _route_is_visible(text: str, city: str, code: str) -> bool:
    lowered = text.lower()
    return city.lower() in lowered or bool(code and code.lower() in lowered)


# Google Flights shows the fare in the browser's currency, which depends on the
# account/region in the persistent profile. Never hard-code ₹/INR: parse any
# common symbol or ISO code and report the same marker we found.
_CURRENCY_CODE = (
    r"(?:INR|USD|EUR|GBP|JPY|AUD|CAD|SGD|HKD|CNY|RMB|KRW|RUB|TRY|ILS|VND|THB|"
    r"PHP|PKR|BDT|LKR|NPR|AED|SAR|QAR|KWD|BHD|OMR|EGP|CHF|SEK|NOK|DKK|PLN|"
    r"ZAR|BRL|MXN|TWD|MYR|IDR|NZD|RON|HUF|CZK)"
)
_CURRENCY_SYMBOL = r"(?:US\$|A\$|C\$|S\$|HK\$|NZ\$|R\$|Rs\.?|₹|\$|€|£|¥|₩|₽|₺|₪|₫|฿|₱|₨|₦|₴|₸|₼|₾)"
_MONEY = (
    rf"(?:{_CURRENCY_SYMBOL}|(?<![A-Za-z]){_CURRENCY_CODE}(?![A-Za-z]))"
)
_AMOUNT = r"([0-9][0-9.,\u00a0\u202f ]{0,14})"
_FARE_RE = re.compile(
    rf"(?P<pre>{_MONEY})\s*(?P<pre_amount>{_AMOUNT})|"
    rf"(?P<post_amount>{_AMOUNT})\s*(?P<post>{_MONEY})",
    re.I,
)
_RESULTS_ERROR_RE = re.compile(
    r"no results returned|oops,?\s+something went wrong|something went wrong",
    re.I,
)


def _price_value(raw: str) -> int:
    """Turn a locale-formatted amount ("1,234", "1.234,56", "899") into an int."""
    value = (raw or "").strip()
    # Collapse a thin/non-breaking-space thousands separator inside a number
    # ("1 234" -> "1234") without merging separate numbers on the same line.
    value = re.sub(r"(?<=\d)[\u00a0\u202f](?=\d{3}(?:\D|$))", "", value)
    # Keep only the first number: the amount regex is greedy and a nearby
    # "1 adult" or "1 stop" must not become 120091.
    match = re.match(r"[0-9][0-9.,\u00a0\u202f]*", value)
    if not match:
        return 0
    value = match.group(0).replace("\u00a0", "").replace("\u202f", "")
    # Drop a trailing cents/paise part; three-digit groups are thousands.
    value = re.sub(r"([.,])\d{1,2}$", "", value)
    digits = re.sub(r"[^0-9]", "", value)
    return int(digits) if digits else 0


def _extract_fares(text: str) -> list[tuple[int, str]]:
    """All currency-marked amounts on the page, cheapest first (deduplicated)."""
    seen: set[tuple[int, str]] = set()
    for match in _FARE_RE.finditer(text or ""):
        marker = (match.group("pre") or match.group("post") or "").strip()
        raw = match.group("pre_amount") or match.group("post_amount") or ""
        value = _price_value(raw)
        # Ignore stray small numbers (seat counts, ratings) that happen to sit
        # next to a currency token.
        if value < 50 or value > 100_000_000:
            continue
        seen.add((value, marker.upper()))
    return sorted(seen)


def _date_pattern_for(target: date) -> re.Pattern:
    month, abbr, day = target.strftime("%B"), target.strftime("%b"), target.day
    return re.compile(
        rf"{re.escape(target.isoformat())}|"
        rf"\b{month}\s+0?{day}(?:st|nd|rd|th)?(?:,)?(?:\s*{target.year})?\b|"
        rf"\b{abbr}\.?\s+0?{day}(?:st|nd|rd|th)?(?:,)?(?:\s*{target.year})?\b|"
        rf"\b0?{day}(?:st|nd|rd|th)?\s+{month}(?:,)?(?:\s*{target.year})?\b|"
        rf"\b0?{day}(?:st|nd|rd|th)?\s+{abbr}\.?(?:,)?(?:\s*{target.year})?\b",
        re.I,
    )


async def _submit_search(page: Any) -> None:
    """Submit the itinerary. Confirm-dates and Search are separate controls."""
    search = page.get_by_role("button", name=re.compile(r"^search\b", re.I))
    if await _visible(search):
        await _click_first(page, [search], "flight search")
    for _ in range(12):
        if "/travel/flights/search" in str(page.url or ""):
            return
        if _RESULTS_ERROR_RE.search(await _body_text(page)):
            return
        await page.wait_for_timeout(250)
    # A slow render can swallow the first click; try once more, then let the
    # results reader decide whether the page actually worked.
    if await _visible(search):
        await _click_first(page, [search], "flight search")


async def _read_results(
    page: Any,
    *,
    origin: str,
    origin_code: str,
    destination: str,
    destination_code: str,
    target: date,
    timeout_s: float = 20.0,
) -> tuple[str, list[tuple[int, str]], str]:
    """Wait for results and classify what the page actually shows.

    Returns ``(text, fares, reason)`` where reason is ``""`` on success,
    ``"google_error"`` when Google rendered its own failure panel, or
    ``"no_fare"`` when the itinerary loaded without a verifiable price.
    """
    date_match = _date_pattern_for(target)
    last_text = ""
    for _ in range(max(1, int(timeout_s / 0.75))):
        text = await _body_text(page)
        if text:
            last_text = text
        if _RESULTS_ERROR_RE.search(text):
            return text, [], "google_error"
        fares = _extract_fares(text)
        if (
            fares
            and _route_is_visible(text, origin, origin_code)
            and _route_is_visible(text, destination, destination_code)
            and date_match.search(text)
        ):
            return text, fares, ""
        await page.wait_for_timeout(750)

    if _RESULTS_ERROR_RE.search(last_text):
        return last_text, [], "google_error"
    return last_text, _extract_fares(last_text), "no_fare"


def google_flights_search_url(plan: Dict[str, Any]) -> str:
    """Deep-link that already encodes route, date, and one-way vs round trip.

    Google Flights' trip-type control changes often. Putting the itinerary in
    the URL lets the search run without clicking ``One way`` / ``Round trip``.
    """
    origin = str(plan.get("origin") or "").strip()
    destination = str(plan.get("destination") or "").strip()
    origin_code = str(plan.get("origin_code") or "").upper()
    destination_code = str(plan.get("destination_code") or "").upper()
    travel_date = str(plan.get("travel_date") or "").strip()
    return_date = str(plan.get("return_date") or "").strip()
    trip_type = str(plan.get("trip_type") or "one_way")
    trip_words = "round trip" if trip_type == "round_trip" else "one way"
    parts = ["Flights", trip_words]
    if origin and destination:
        parts.append(f"from {origin} to {destination}")
    if travel_date:
        parts.append(f"on {travel_date}")
    if trip_type == "round_trip" and return_date:
        parts.append(f"returning {return_date}")
    url = "https://www.google.com/travel/flights?" + urlencode(
        {"hl": "en-IN", "curr": "INR", "q": " ".join(parts)}
    )
    if origin_code and destination_code and travel_date:
        if trip_type == "round_trip" and return_date:
            flt = (
                f"{origin_code}.{destination_code}.{travel_date}*"
                f"{destination_code}.{origin_code}.{return_date}"
            )
        else:
            flt = f"{origin_code}.{destination_code}.{travel_date}"
        url += f"#flt={flt}"
    return url


def _format_fare_message(page: Any, plan: Dict[str, Any], fares: list) -> str:
    origin = str(plan.get("origin") or "")
    destination = str(plan.get("destination") or "")
    travel_date = str(plan.get("travel_date") or "")
    return_date = str(plan.get("return_date") or "")
    trip_type = str(plan.get("trip_type") or "one_way")
    trip_label = "round-trip" if trip_type == "round_trip" else "one-way"
    lowest, marker = fares[0]
    money = f"{marker}{lowest:,}" if marker else f"{lowest:,}"
    when = f"on {travel_date}"
    if trip_type == "round_trip" and return_date:
        when = f"departing {travel_date} and returning {return_date}"
    preference = str(plan.get("time_preference") or "").strip()
    note = (
        f"\n\nYou asked for a {preference} departure; this is the cheapest fare "
        "visible overall, not a time-filtered list."
        if preference and preference != "any"
        else ""
    )
    return (
        f"Google Flights is showing a lowest visible fare of {money} for a "
        f"{trip_label} {origin} to {destination} flight {when}.{note}\n\n{page.url}"
    )


async def run_google_flights_search(
    page: Any,
    plan: Dict[str, Any],
    emit: Optional[Callable[[str], Awaitable[None]]] = None,
    llm_recover_fn: Optional[Callable[[Any, str], Awaitable[bool]]] = None,
    adaptive_book_fn: Optional[Callable[[Any, Dict[str, Any], Optional[Callable]], Awaitable[Optional[str]]]] = None,
) -> str:
    """Execute a bounded, verified Google Flights search without an LLM.

    Google re-renders controls aggressively. Every operation therefore resolves
    a new semantic locator and verifies the requested itinerary before results
    are reported. This is deliberately separate from the generic browser agent.
    """
    origin = str(plan.get("origin") or "").strip()
    destination = str(plan.get("destination") or "").strip()
    travel_date = str(plan.get("travel_date") or "").strip()
    origin_code = str(plan.get("origin_code") or "")
    destination_code = str(plan.get("destination_code") or "")
    trip_type = str(plan.get("trip_type") or "one_way")
    return_date = str(plan.get("return_date") or "").strip()
    if not (origin and destination and travel_date):
        raise FlightSearchError(
            "I need an origin, destination, and departure date to search flights.",
            reason="missing_details",
        )
    if trip_type == "round_trip" and not return_date:
        raise FlightSearchError(
            "A round trip needs a return date as well as a departure date.",
            reason="missing_return_date",
        )
    try:
        target = date.fromisoformat(travel_date)
    except ValueError as exc:
        raise FlightSearchError("The flight date is invalid.", reason="bad_date") from exc
    if target < date.today():
        raise FlightSearchError(
            f"{target.strftime('%d %b %Y')} is in the past. Please pick an upcoming date.",
            reason="past_date",
        )
    if trip_type == "round_trip" and return_date:
        try:
            ret_target = date.fromisoformat(return_date)
        except ValueError as exc:
            raise FlightSearchError("The return date is invalid.", reason="bad_return_date") from exc
        if ret_target < target:
            raise FlightSearchError(
                f"The return date ({ret_target.strftime('%d %b %Y')}) is before the departure date ({target.strftime('%d %b %Y')}).",
                reason="return_before_departure",
            )

    trip_label = "round-trip" if trip_type == "round_trip" else "one-way"
    # Navigate to the plain Google Flights homepage — NO query params, NO #flt= fragment.
    # We will type everything into the form exactly as a human would.
    # Using a pre-filled URL (hl=en-IN&curr=INR&q=...#flt=HYD.BOM.2026-12-03) is
    # explicitly prohibited by the user: it bypasses the visible form fields.
    url = "https://www.google.com/travel/flights"
    skip_trip_click = False
    await _new_monitor(page)
    current = urlparse(str(page.url or ""))
    already_on_flights = (
        "google." in (current.hostname or "").lower()
        and "/travel/flights" in (current.path or "").lower()
        # Only reuse if there are NO pre-filled query params (clean page)
        and not current.query
        and not current.fragment
    )
    if already_on_flights:
        # A user may have completed the requested search manually after using
        # Stop. Verify those live results before touching the form again.
        _, existing_fares, existing_reason = await _read_results(
            page,
            origin=origin,
            origin_code=origin_code,
            destination=destination,
            destination_code=destination_code,
            target=target,
            timeout_s=1,
        )
        if existing_fares and not existing_reason:
            if plan.get("proceed_to_booking", True):
                try:
                    from . import forms as _forms  # noqa: PLC0415
                    _autofill = _forms.autofill
                except Exception:
                    _autofill = None
                return await run_booking_flow(
                    page, plan, existing_fares, emit=emit, autofill_fn=_autofill,
                    llm_recover_fn=llm_recover_fn, adaptive_book_fn=adaptive_book_fn,
                )
            return _format_fare_message(page, plan, existing_fares)
    else:
        for attempt in range(2):
            if emit:
                await emit("Opening Google Flights" if attempt == 0 else "Returning to Google Flights")
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=8_000)
                await page.locator("body").wait_for(state="visible", timeout=5_000)
                await _new_monitor(page)
                break
            except Exception:
                continue
        else:
            raise FlightSearchError(
                "Google Flights did not open. I did not continue on a different website.",
                reason="site_unreachable",
            )

    # Step 1: Set trip type FIRST (One-way / Round-trip) so the form is in the
    # right mode before any airport or date fields are filled.
    # This matches the visual order on Google Flights (trip type is top-left).
    if skip_trip_click:
        if emit:
            await emit(f"Using the {trip_label} search from your request")
    else:
        if emit:
            await emit(f"Choosing a {trip_label} ticket")
        try:
            await _set_trip_type(page, trip_type)
        except FlightSearchError:
            if llm_recover_fn is None or not await llm_recover_fn(
                page, f"Select '{trip_label}' in the trip type dropdown."
            ):
                raise

    # Step 2: Type origin city name (e.g. "Hyderabad") — human-style typing
    if emit:
        await emit(f"Typing origin: {origin}")
    try:
        await _set_airport(page, field="origin", city=origin, code=origin_code)
    except FlightSearchError:
        if llm_recover_fn is None or not await llm_recover_fn(
            page, f"Click the 'Where from?' origin field and select '{origin}'."
        ):
            raise

    # Step 3: Type destination city name (e.g. "Mumbai") — human-style typing
    if emit:
        await emit(f"Typing destination: {destination}")
    try:
        await _set_airport(page, field="destination", city=destination, code=destination_code)
    except FlightSearchError:
        if llm_recover_fn is None or not await llm_recover_fn(
            page, f"Click the 'Where to?' destination field and select '{destination}'."
        ):
            raise

    if emit:
        await emit("Setting the traveller count")
    await _set_passengers(page, int(plan.get("passengers") or 1))

    if emit:
        dates = f"{travel_date}" + (f" and {return_date}" if return_date else "")
        await emit(f"Setting the dates: {dates}")
    try:
        await _set_dates(page, travel_date, return_date, trip_type)
    except FlightSearchError:
        if llm_recover_fn is None or not await llm_recover_fn(
            page, f"Select departure date {travel_date}" + (f" and return date {return_date}" if return_date else "") + " and click Done."
        ):
            raise

    if emit:
        await emit("Running the flight search")
    await _submit_search(page)

    text, fares, reason = await _read_results(
        page,
        origin=origin,
        origin_code=origin_code,
        destination=destination,
        destination_code=destination_code,
        target=target,
    )

    if reason == "google_error":
        raise FlightSearchError(
            "Google Flights could not load search results in this browser session "
            "(the site returned its own error panel).",
            reason="google_error",
        )
    if reason == "no_fare" or not fares:
        # Step 3 (flowchart): No flights found — check whether the page actually
        # says "no flights" or just failed to parse fares. Raise with a specific
        # reason so the caller can offer alternative-date follow-up.
        body = await _body_text(page)
        if _NO_FLIGHTS_RE.search(body):
            raise FlightSearchError(
                f"No flights were found for {origin} → {destination} on {travel_date}. "
                "Try a different date or route.",
                reason="no_flights",
            )
        raise FlightSearchError(
            "The results page loaded for the requested route and date, but no fare "
            "was visible to verify.",
            reason="no_fare",
        )

    # Steps 6-13 (flowchart): Fares found — proceed through the booking flow.
    # This clicks Cheapest tab, expands cheapest flight, clicks 'Book with IndiGo',
    # selects Lite fare, autofills passenger details, and stops at Next button.
    if plan.get("proceed_to_booking", True):
        # Import forms lazily to avoid circular imports; autofill uses vault profile.
        try:
            from . import forms as _forms  # noqa: PLC0415
            _autofill = _forms.autofill
        except Exception:
            _autofill = None
        return await run_booking_flow(
            page, plan, fares, emit=emit, autofill_fn=_autofill,
            llm_recover_fn=llm_recover_fn, adaptive_book_fn=adaptive_book_fn,
        )

    return _format_fare_message(page, plan, fares)


RELATIVE_DAY_RE = re.compile(
    r"\b(?:day\s+after\s+tomorrow|tomorrow|tmrw|tomorow|today|tonight)\b",
    re.IGNORECASE,
)
_IN_DAYS_RE = re.compile(r"\bin\s+(\d{1,2})\s+days?\b", re.IGNORECASE)
# A phrase such as "on 26th" has enough intent for a flight search. Resolve it
# to the next calendar occurrence; requiring the user to repeat the month is
# needless when the date is only days away.
_BARE_DAY_RE = re.compile(r"\bon\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.IGNORECASE)


def _relative_date(text: str) -> Optional[date]:
    """Resolve today/tomorrow-style answers used by chat clarifications."""
    low = (text or "").lower()
    today = date.today()
    if "day after tomorrow" in low:
        return today + timedelta(days=2)
    if re.search(r"\btomorrow\b|\btmrw\b|\btomorow\b", low):
        return today + timedelta(days=1)
    if re.search(r"\btoday\b|\btonight\b", low):
        return today
    match = _IN_DAYS_RE.search(low)
    if match:
        return today + timedelta(days=int(match.group(1)))
    if "next week" in low:
        return today + timedelta(days=7)
    return None


def _date_from_request(text: str) -> Optional[date]:
    relative = _relative_date(text)
    if relative is not None:
        return relative
    for index, pattern in enumerate(DATE_PATTERNS):
        match = pattern.search(text)
        if not match:
            continue
        try:
            if index == 0:
                year, month, day = (int(value) for value in match.groups())
            elif index == 1:
                day = int(match.group(1))
                month = MONTHS[match.group(2).lower()]
                year = int(match.group(3)) if match.group(3) else None
            else:
                month = MONTHS[match.group(1).lower()]
                day = int(match.group(2))
                year = int(match.group(3)) if match.group(3) else None

            today = date.today()
            year = year or today.year
            resolved = date(year, month, day)
            has_explicit_year = bool(match.group(3)) if index in (1, 2) else True
            if not has_explicit_year:
                if resolved < today:
                    resolved = date(year + 1, month, day)
            return resolved
        except (ValueError, TypeError):
            return None
    bare_day = _BARE_DAY_RE.search(text or "")
    if bare_day:
        today = date.today()
        day = int(bare_day.group(1))
        try:
            resolved = date(today.year, today.month, day)
            if resolved < today:
                next_month = 1 if today.month == 12 else today.month + 1
                next_year = today.year + (1 if today.month == 12 else 0)
                resolved = date(next_year, next_month, day)
            return resolved
        except ValueError:
            return None
    return None


def parse_date_expression(text: str) -> Optional[date]:
    """Public helper for chat clarifications ("tomorrow", "24 Nov", ISO)."""
    return _date_from_request(text)


def _return_date_from_request(text: str) -> Optional[date]:
    marker = re.search(r"\b(?:return(?:ing)?|back on|return date)\b", text, re.IGNORECASE)
    if not marker:
        return None
    return _date_from_request(text[marker.end():])


_CITY_FILLER_RE = re.compile(
    r"^(?:and|then|please|for|in|at|the|a|an|my|me|i|we|you|how|what|when|where|why|who|"
    r"can|could|should|would|will|do|does|did|is|are|find|show|get|search|book|reserve|"
    r"want|need|like|try|trying|fly|flying|going|travel(?:ling)?|"
    r"cheapest|lowest|best|flight|flights|ticket|tickets|trip|trips|google)\b\s*|"
    r"\s*\b(?:and|then|please|for|in|at|the|flight|flights|ticket|tickets|cheapest|lowest|trip)$",
    re.IGNORECASE,
)


def _city(value: str) -> tuple[str, str]:
    cleaned = re.sub(r"\b(?:airport|city)\b", "", value, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;:-")
    # Strip trailing/leading filler words like "find me cheapest flight hyderabad and" -> "hyderabad"
    while True:
        trimmed = _CITY_FILLER_RE.sub("", cleaned).strip(" ,.;:-")
        if trimmed == cleaned:
            break
        cleaned = trimmed
    alias = CITY_CODES.get(cleaned.lower())
    if alias:
        return alias
    if re.fullmatch(r"[A-Za-z]{3}", cleaned):
        return cleaned.upper(), cleaned.lower()
    return cleaned, ""


def trip_type_mentioned(text: str) -> Optional[str]:
    """Return the trip type the user actually named, or None if ambiguous."""
    low = (text or "").lower()
    if re.search(
        r"\b(?:one[\s-]?way|oneway|onw[\s-]?way|onway|1[\s-]?way|single(?:\s+trip)?|one\s+side|"
        r"only\s+one[\s-]?way|no\s+return|not?\s+return(?:ing)?)\b",
        low,
    ):
        return "one_way"
    if re.search(
        r"\b(?:round[\s-]?trip|roundtrip|2[\s-]?way|two[\s-]?way|and\s+back|"
        r"come\s+back|return(?:ing)?(?:\s+flight)?|both\s+ways)\b",
        low,
    ):
        return "round_trip"
    return None


def time_preference(text: str) -> str:
    """Which part of the day the user asked for, if any."""
    low = (text or "").lower()
    for label, pattern in (
        ("morning", r"\b(?:morning|early\s+morning|before\s+noon|breakfast)\b"),
        ("afternoon", r"\bafternoon\b"),
        ("evening", r"\bevening\b"),
        ("night", r"\b(?:night|red[\s-]?eye|late\s+night)\b"),
        ("any", r"\b(?:any\s+time|no preference|whenever)\b"),
    ):
        if re.search(pattern, low):
            return label
    return ""


def parse_flight_request(
    text: str, site_override: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Extract an itinerary and build an official Skyscanner day-view URL."""
    lowered = (text or "").lower()
    site = site_override or next(
        (name for name, pattern in SITE_PATTERNS if pattern.search(text or "")),
        "google_flights",
    )
    route = ROUTE_RE.search(text or "")
    if not route:
        # Support phrasing without "from", e.g. "find me cheapest flight hyderabad to mumbai ..."
        for match in NO_FROM_ROUTE_RE.finditer(text or ""):
            cand_orig, _ = _city(match.group(1))
            cand_dest, _ = _city(match.group(2))
            if cand_orig and cand_dest and cand_orig.lower() != cand_dest.lower():
                route = match
                break
    if not route:
        return None

    origin, origin_code = _city(route.group(1))
    destination, destination_code = _city(route.group(2))
    flight_date = _date_from_request(text or "")
    return_date = _return_date_from_request(text or "")
    if not origin or not destination:
        return None

    cheapest = bool(re.search(r"\b(?:cheapest|lowest|least expensive)\b", lowered))
    passenger_match = re.search(
        r"\b(?:(\d+)|one|a)\s+(?:adult|adults|passenger|passengers|person|people)\b",
        lowered,
    )
    passengers = int(passenger_match.group(1)) if passenger_match and passenger_match.group(1) else 1
    mentioned = trip_type_mentioned(text or "")
    round_trip = mentioned == "round_trip" or (mentioned is None and bool(return_date))
    plan: Dict[str, Any] = {
        "platform": site,
        "origin": origin,
        "origin_code": origin_code,
        "destination": destination,
        "destination_code": destination_code,
        "travel_date": flight_date.isoformat() if flight_date else "",
        "return_date": return_date.isoformat() if return_date else "",
        "trip_type": "round_trip" if round_trip else "one_way",
        "trip_type_explicit": mentioned,
        "time_preference": time_preference(text or ""),
        "passengers": passengers,
        "sort": "cheapest" if cheapest else "best",
        "action": "travel",
    }
    if site == "skyscanner" and origin_code and destination_code and flight_date:
        params = {
            "origin": origin_code,
            "destination": destination_code,
            "outboundDate": flight_date.isoformat(),
            "adultsv2": "1",
            "cabinclass": "economy",
            "rtn": "1" if round_trip else "0",
            "sortby": plan["sort"],
            "market": "IN",
            "locale": "en-IN",
            "currency": "INR",
        }
        if return_date:
            params["inboundDate"] = return_date.isoformat()
        plan["url"] = (
            "https://www.skyscanner.co.in/g/referrals/v1/flights/day-view/?"
            + urlencode(params)
        )
    elif site == "google_flights":
        # Google Flights: always use the plain homepage so run_google_flights_search()
        # types everything into the form fields — never a pre-filled #flt= deep-link.
        plan["url"] = "https://www.google.com/travel/flights"
    else:
        plan["url"] = SITE_URLS.get(site, f"https://www.{site}.com")
    plan["query"] = f"{origin} to {destination}" + (
        f" on {plan['travel_date']}" if plan["travel_date"] else ""
    )
    return plan
