"""Resilient browser agent: verify -> roll back -> retry -> ask.

Why this exists
---------------
The old agent loop died after two failed actions (a lifetime counter), had no
notion of "the page I was on when things were still going well", and could
repeat the same wrong click forever. Barriers such as a location prompt, a
login wall or "no results" were not recognised, so an out-of-the-box task like
"open zepto, find gta6 and click buy now" ended in "I couldn't complete that".

This module replaces the loop with an explicit control flow:

    contract -> observe -> barrier? -> rule tactic | one small LLM choice
             -> execute -> observe -> verify against the contract
             -> progress?   record a verified-good checkpoint
             -> mismatch?   record the mistake in the failure ledger,
                            roll back, and retry without repeating it
             -> still stuck after MAX_CYCLES rollbacks?  ASK THE USER.

Design rules
------------
* Rules first, model second. Searching, picking a matching result and clicking
  the named control are deterministic, so most steps cost zero model calls.
  When the model is needed it gets a tiny prompt and answers with one short
  JSON object (thinking disabled), which keeps CPU latency low.
* Every page change is checked against the user's intent (the contract), not
  against the model's own opinion.
* The ledger is enforced in code: a failed (action, target, page) signature is
  refused next time, and it is also shown to the model.
* Barriers are handled by kind. Human-only barriers (CAPTCHA, login) pause and
  poll so the task resumes by itself once the user has solved them in the
  visible browser; the agent never attempts to defeat them. Everything else
  becomes a question in chat; the task state is kept and resumed on the reply.
* Safety rules of the old agent are kept: never click payment/confirm-order
  controls, never type values the user did not supply, never open a store the
  user did not ask for.

The module has no Playwright import. It talks to a small ``Driver`` object (see
``agent_driver.py`` for the real one), which also makes it unit-testable.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

# --------------------------------------------------------------------------
# Budgets
# --------------------------------------------------------------------------
MAX_CYCLES = 2              # full rollback-and-retry cycles before asking
BAD_STEPS_BEFORE_ROLLBACK = 2
FRESH_START_WINDOW = 4      # this many wrong steps with no progress -> new tab
# A rule-driven action usually resolves in one or two steps. Keep an opaque
# page from spending minutes on speculative local-model calls; the agent asks
# with its failure evidence once this bounded budget is exhausted.
MAX_TOTAL_STEPS = 16
MAX_LLM_CALLS = 3
HUMAN_WAIT_SECONDS = 180.0
HUMAN_POLL_SECONDS = 1.5
PENDING_TTL_SECONDS = 1800
LLM_ELEMENT_LIMIT = 25

# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------
_STOP = {"the", "a", "an", "of", "for", "and", "to", "on", "in", "at", "me", "my"}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (text or "").lower())).strip()


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _tokens(text: str) -> List[str]:
    return [t for t in _norm(text).split() if t not in _STOP]


def hit_ratio(text: str, query: str) -> float:
    """Share of query tokens found in ``text`` ("gta6" also matches "GTA 6")."""
    toks = _tokens(query)
    if not toks:
        return 0.0
    if _compact(query) and _compact(query) in _compact(text):
        return 1.0
    hay = f" {_norm(text)} "
    found = sum(1 for t in toks if f" {t} " in hay or (len(t) >= 3 and t in hay))
    return found / len(toks)


def host_of(url: str) -> str:
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except Exception:
        host = ""
    return host[4:] if host.startswith("www.") else host


def _path_of(url: str) -> str:
    try:
        return (urlparse(url or "").path or "")[:40]
    except Exception:
        return ""


# --------------------------------------------------------------------------
# Intent contract
# --------------------------------------------------------------------------
CLICK_PHRASE_RE = re.compile(
    r"\b(?:click|press|tap|hit|select|choose)\s+(?:on\s+)?(?:the\s+)?"
    r"[\"'\u201c\u2018]?(?P<t>[a-z0-9][a-z0-9 \-]{1,40}?)[\"'\u201d\u2019]?"
    r"(?:\s+(?:button|link|option|tab))?\s*(?:$|[.!,;]|\band\b|\bthen\b)",
    re.IGNORECASE,
)
ACTION_PHRASES = (
    "add to cart", "add to bag", "add to basket", "buy now", "book now",
    "apply now", "sign up", "subscribe", "download", "install", "checkout",
)
POSITIONAL = {
    "first", "first link", "first result", "top", "top link", "top result",
    "top one", "it", "this", "that", "link", "result", "next",
}
PAYMENT_RE = re.compile(
    r"\b(?:pay(?:\s+now)?|make\s+payment|proceed\s+to\s+pay(?:ment)?|"
    r"place\s+(?:the\s+)?order|confirm\s+(?:order|payment|booking|purchase)|"
    r"complete\s+(?:purchase|order)|submit\s+payment)\b",
    re.IGNORECASE,
)


@dataclass
class Contract:
    """What the user actually asked for, in checkable form."""

    instruction: str
    site: str = ""
    site_token: str = ""
    url: str = ""
    query: str = ""
    final_target: str = ""
    location: str = ""
    notes: List[str] = field(default_factory=list)

    def allowed_text(self) -> str:
        return " ".join(
            [self.instruction, self.query, self.location, *self.notes]
        ).lower()

    def goal_line(self) -> str:
        bits = [f"goal: {self.instruction[:220]}"]
        if self.site:
            bits.append(f"site: {self.site}")
        if self.query:
            bits.append(f"search: {self.query}")
        if self.final_target:
            bits.append(f"final control: {self.final_target}")
        if self.notes:
            bits.append("user guidance: " + " | ".join(self.notes[-3:]))
        return "; ".join(bits)


def _site_token(site: str) -> str:
    site = (site or "").strip().lower()
    site = re.sub(r"^https?://", "", site).split("/")[0]
    if site.startswith("www."):
        site = site[4:]
    if re.fullmatch(r"[a-z0-9-]{3,}(\.[a-z.]{2,})?", site):
        return site.split(".")[0]
    return ""  # aliases such as google_flights: do not guess a host match


def extract_final_target(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    for match in CLICK_PHRASE_RE.finditer(text):
        target = " ".join(match.group("t").split()).strip(" .,!?").lower()
        if target and target not in POSITIONAL:
            return target
    lowered = text.lower()
    for phrase in ACTION_PHRASES:
        if re.search(rf"\b{re.escape(phrase)}\b\s*[.!]?\s*$", lowered):
            return phrase
    return ""


def build_contract(
    instruction: str,
    plan: Optional[Dict[str, Any]] = None,
    parse: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> Contract:
    instruction = (instruction or "").strip()
    plan = plan or {}
    if not plan and parse is not None:
        try:
            plan = parse(instruction) or {}
        except Exception:
            plan = {}
    contract = Contract(instruction=instruction)
    url = str(plan.get("url") or "").strip()
    platform = str(plan.get("platform") or "").strip().lower()
    if url:
        contract.url = url
        contract.site = host_of(url)
        contract.site_token = _site_token(host_of(url))
    elif platform:
        contract.site = platform
        contract.site_token = _site_token(platform)
    contract.query = str(plan.get("query") or "").strip()
    followup = str(plan.get("followup") or "").strip()
    contract.final_target = (
        extract_final_target(followup) or extract_final_target(instruction)
    )
    return contract


# --------------------------------------------------------------------------
# Ledger, checkpoint, pending state
# --------------------------------------------------------------------------
class Ledger:
    """Failed (action, target, page) signatures. Enforced, not just advised."""

    def __init__(self) -> None:
        self.entries: List[Tuple[str, str]] = []

    @staticmethod
    def signature(kind: str, target: str, url: str) -> str:
        return f"{kind}:{_norm(target)[:40]}@{host_of(url)}{_path_of(url)}"

    def add(self, sig: str, why: str) -> None:
        if not self.blocked(sig):
            self.entries.append((sig, why[:120]))

    def blocked(self, sig: str) -> bool:
        return any(s == sig for s, _ in self.entries)

    def summary(self, limit: int = 5) -> str:
        return "\n".join(f"- {s}: {w}" for s, w in self.entries[-limit:])


@dataclass
class Checkpoint:
    url: str
    stage: int
    step: int


@dataclass
class PendingTask:
    contract: Contract
    ledger: Ledger
    kind: str
    question: str
    searched: bool = False
    created: float = field(default_factory=time.monotonic)


_PENDING: Dict[str, PendingTask] = {}


def store_pending(session_id: str, pending: PendingTask) -> None:
    _PENDING[session_id] = pending


def peek_pending(session_id: str) -> Optional[PendingTask]:
    pending = _PENDING.get(session_id)
    if pending and time.monotonic() - pending.created > PENDING_TTL_SECONDS:
        _PENDING.pop(session_id, None)
        return None
    return pending


def take_pending(session_id: str) -> Optional[PendingTask]:
    pending = peek_pending(session_id)
    _PENDING.pop(session_id, None)
    return pending


def clear_pending(session_id: str) -> None:
    _PENDING.pop(session_id, None)


CANCEL_RE = re.compile(
    r"^\s*(?:cancel|stop|never\s*mind|forget\s+it|abort|drop\s+it|leave\s+it)\b",
    re.IGNORECASE,
)
CONTINUE_RE = re.compile(
    r"^\s*(?:ok(?:ay)?|done|continue|go\s+on|go\s+ahead|proceed|yes|yep|yeah|"
    r"resume|solved|finished|i(?:'| a)?m\s+done|it(?:'| i)?s\s+done)\W*$",
    re.IGNORECASE,
)


@dataclass
class AgentResult:
    status: str  # "done" | "ask" | "failed"
    message: str
    pending: Optional[PendingTask] = None
    steps: int = 0
    llm_calls: int = 0


# --------------------------------------------------------------------------
# Barriers and assessment
# --------------------------------------------------------------------------
CAPTCHA_RE = re.compile(
    r"captcha|verify (?:that )?you(?:'|\u2019)?re (?:a )?human|are you a (?:robot|human)|"
    r"unusual traffic|checking your browser|just a moment|press (?:and|&) hold|"
    r"security check|verification required",
    re.IGNORECASE,
)
LOGIN_RE = re.compile(
    r"(?:log ?in|sign ?in|login)\s+(?:to|or)\s+(?:continue|proceed|view|see)|"
    r"please\s+(?:log ?in|sign ?in)|enter\s+(?:your\s+)?(?:phone|mobile)\s+number|"
    r"enter\s+(?:the\s+)?(?:otp|one[- ]time password)|continue with (?:phone|mobile|email)",
    re.IGNORECASE,
)
LOCATION_RE = re.compile(
    r"(?:select|choose|set|enter|confirm)\s+(?:your\s+)?(?:delivery\s+)?"
    r"(?:location|pin ?code|area|address)|detect\s+(?:my\s+)?location|"
    r"where should we deliver|delivery (?:location|address)",
    re.IGNORECASE,
)
LOCATION_FIELD_RE = re.compile(
    r"location|pin ?code|postal|zip|area|address|city|locality", re.IGNORECASE
)
CONFIRM_RE = re.compile(
    r"^(?:confirm|continue|save|done|apply|proceed|submit|use this)\b", re.IGNORECASE
)
ERROR_RE = re.compile(
    r"\b404\b|page not found|access denied|forbidden|this site can(?:'|\u2019)?t be reached|"
    r"err_[a-z_]+|something went wrong|service unavailable",
    re.IGNORECASE,
)
NO_RESULTS_RE = re.compile(
    r"no results|no (?:items|products|matches)|couldn(?:'|\u2019)?t find|could not find|"
    r"nothing (?:found|matched)|did not match|\b0 results\b|no search results|"
    r"we (?:didn(?:'|\u2019)?t|did not) find",
    re.IGNORECASE,
)
UNAVAILABLE_RE = re.compile(
    r"out of stock|sold out|currently unavailable|notify me|not available for delivery",
    re.IGNORECASE,
)

_RESULT_ROLES = {"link", "button", "listitem", "option", "menuitem", "tab", "a", "div"}
_INPUT_ROLES = {"input", "textarea", "select", "textbox", "searchbox", "combobox"}


@dataclass
class Barrier:
    kind: str   # captcha | login | location | error | no_results | unavailable
    detail: str = ""


@dataclass
class Assessment:
    stage: int
    on_site: bool
    hits: float
    results: List[Dict[str, Any]]
    final_el: Optional[Dict[str, Any]]


@dataclass
class Action:
    kind: str   # goto | search | click | type | scroll | back | ask | done
    el_id: int = -1
    name: str = ""
    text: str = ""
    url: str = ""
    submit: bool = False
    question: str = ""
    summary: str = ""
    source: str = "rule"
    tag: str = ""


def _page_text(obs: Dict[str, Any]) -> str:
    return " ".join(
        [
            str(obs.get("title") or ""),
            str(obs.get("dialog") or ""),
            str(obs.get("text") or "")[:1500],
        ]
    )


def pick_final(elements: List[Dict[str, Any]], phrase: str) -> Optional[Dict[str, Any]]:
    want = _norm(phrase)
    if not want:
        return None
    best, best_rank = None, 0
    for el in elements:
        if el.get("disabled"):
            continue
        name = _norm(el.get("name") or "")
        if not name or str(el.get("role")) in _INPUT_ROLES:
            continue
        if name == want:
            rank = 3
        elif name.startswith(want) or name.endswith(want):
            rank = 2
        elif want in name and len(name) <= len(want) + 14:
            rank = 1
        else:
            continue
        if rank > best_rank or (
            rank == best_rank and best is not None
            and el.get("in_view") and not best.get("in_view")
        ):
            best, best_rank = el, rank
    return best


def pick_results(
    elements: List[Dict[str, Any]], query: str, limit: int = 5
) -> List[Dict[str, Any]]:
    """Visible non-input elements whose label matches the query, best first."""
    rows = []
    for el in elements:
        role = str(el.get("role") or "")
        name = el.get("name") or ""
        if role in _INPUT_ROLES or not name or el.get("disabled"):
            continue
        if role not in _RESULT_ROLES:
            continue
        ratio = hit_ratio(name, query)
        if ratio < 0.5:
            continue
        rows.append((ratio, 1 if el.get("in_view") else 0, -float(el.get("y") or 0), el))
    rows.sort(key=lambda r: (r[0], r[1], r[2]), reverse=True)
    return [r[3] for r in rows[:limit]]


def detect_barrier(
    obs: Dict[str, Any], contract: Contract, searched: bool, stage: int
) -> Optional[Barrier]:
    title = str(obs.get("title") or "")
    dialog = str(obs.get("dialog") or "")
    text = str(obs.get("text") or "")
    head = f"{title} {dialog} {text[:300]}"
    if obs.get("captcha_frame") or CAPTCHA_RE.search(head):
        return Barrier("captcha", "a human-verification challenge")
    if obs.get("has_password") or LOGIN_RE.search(f"{dialog} {text[:600]}"):
        # A visible password field or an explicit "log in to continue" wall.
        if obs.get("has_password") or stage < 2:
            return Barrier("login", "a login wall")
    elements = obs.get("elements") or []
    if stage < 2 and LOCATION_RE.search(f"{dialog} {text[:600]}"):
        if any(
            str(el.get("role")) in _INPUT_ROLES and LOCATION_FIELD_RE.search(el.get("name") or "")
            for el in elements
        ):
            return Barrier("location", "a delivery-location prompt")
    body = _page_text(obs)
    if ERROR_RE.search(f"{title} {text[:400]}"):
        return Barrier("error", "an error page")
    if searched and contract.query and NO_RESULTS_RE.search(body):
        if not pick_results(elements, contract.query, 1):
            return Barrier("no_results", f"no results for \u201c{contract.query}\u201d")
    if contract.final_target and UNAVAILABLE_RE.search(body) and not pick_final(
        elements, contract.final_target
    ):
        return Barrier("unavailable", "the item looks unavailable")
    return None


def assess(
    obs: Dict[str, Any], contract: Contract, searched: bool
) -> Assessment:
    url = str(obs.get("url") or "")
    host = host_of(url)
    on_site = (not contract.site_token) or contract.site_token in host
    elements = obs.get("elements") or []
    hits = hit_ratio(_page_text(obs) + " " + url, contract.query) if contract.query else 0.0
    results = pick_results(elements, contract.query) if contract.query else []
    final_el = pick_final(elements, contract.final_target) if contract.final_target else None
    stage = 0
    if on_site:
        stage = 1
        if contract.query:
            no_res = NO_RESULTS_RE.search(_page_text(obs)) and not results
            if searched and hits >= 0.5 and (results or final_el) and not no_res:
                stage = 2
        if final_el is not None and (not contract.query or stage >= 2 or hits >= 0.5):
            stage = 3
    return Assessment(stage, on_site, hits, results, final_el)


# --------------------------------------------------------------------------
# The agent
# --------------------------------------------------------------------------
SYSTEM_PROMPT = (
    "/no_think\n"
    "You control a web browser. Choose exactly ONE next action as a JSON "
    "object and nothing else.\n"
    'Actions: {"a":"click","id":N} | {"a":"type","id":N,"text":"...","submit":true} | '
    '{"a":"goto","url":"https://..."} | {"a":"scroll","dir":"down"} | {"a":"back"} | '
    '{"a":"ask","q":"one short question for the user"} | {"a":"done","summary":"..."}\n'
    "Rules: use element ids exactly as listed; never repeat an action listed "
    "under FAILED; stay on the site the user named; type only text the user "
    "gave; never click pay/place-order/confirm-payment; if the goal is "
    "impossible or ambiguous, ask. Google Meet: to start use meet.google.com "
    "-> New meeting; to join type the code the user gave into the join field. "
    "Gmail: compose with the Compose button; never send unless asked."
)


class ResilientAgent:
    """Runs one browser task under the verify/rollback/ask policy."""

    def __init__(
        self,
        driver: Any,
        *,
        emit: Callable[[str, str], Awaitable[None]],
        llm: Optional[Callable[[str, str], Awaitable[str]]] = None,
        parse: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
        home: Callable[[str, str], Awaitable[str]],
        site_guard: Optional[Callable[[str, str], str]] = None,
        human_wait: float = HUMAN_WAIT_SECONDS,
        human_poll: float = HUMAN_POLL_SECONDS,
    ) -> None:
        self.d = driver
        self.emit = emit
        self.llm = llm
        self.parse = parse
        self.home = home
        self.site_guard = site_guard
        self.human_wait = human_wait
        self.human_poll = human_poll

    # ---- public API ------------------------------------------------------
    async def run(
        self,
        instruction: str,
        plan: Optional[Dict[str, Any]] = None,
    ) -> AgentResult:
        contract = build_contract(instruction, plan, self.parse)
        return await self._loop(contract, Ledger(), searched=False)

    async def resume(self, pending: PendingTask, answer: str) -> AgentResult:
        for note in self._apply_guidance(pending, answer):
            await self.emit("decision", note)
        return await self._loop(
            pending.contract, pending.ledger, searched=pending.searched
        )

    # ---- guidance from the user's reply -----------------------------------
    def _apply_guidance(self, pending: PendingTask, answer: str) -> List[str]:
        """Apply the reply and return the decisions worth showing in chat."""
        notes: List[str] = []
        contract, text = pending.contract, (answer or "").strip()
        if text:
            contract.notes.append(text[:160])
            contract.notes[:] = contract.notes[-5:]
        if pending.kind == "human" or CONTINUE_RE.match(text):
            return notes
        if pending.kind == "location":
            contract.location = text[:80]
            notes.append(f"Using \u201c{contract.location}\u201d as the location.")
            return notes
        plan: Dict[str, Any] = {}
        if self.parse is not None:
            try:
                plan = self.parse(text) or {}
            except Exception:
                plan = {}
        platform = str(plan.get("platform") or "").strip().lower()
        # The parser defaults bare "search X" to google; only a site the user
        # literally named counts as a switch.
        if platform and not re.search(rf"\b{re.escape(platform)}\b", text, re.IGNORECASE):
            platform = ""
        if platform and plan.get("action") not in ("click",):
            if _site_token(platform) != contract.site_token:
                pending.searched = False  # new site: the search must be redone
            contract.site = platform
            contract.site_token = _site_token(platform)
            notes.append(f"Switching to {platform.title()}.")
        query = str(plan.get("query") or "").strip()
        if query:
            contract.query = query
            pending.searched = False
            notes.append(f"Searching for \u201c{query}\u201d instead.")
        elif (
            not platform
            and pending.kind in ("no_results", "unavailable", "stuck")
            and 0 < len(text.split()) <= 6
            and not CONTINUE_RE.match(text)
        ):
            cleaned = re.sub(
                r"^(?:please\s+)?(?:try|search(?:\s+for)?|look\s+for|find|use|check)\s+",
                "", text, flags=re.IGNORECASE,
            ).strip(" .!?")
            if cleaned:
                contract.query = cleaned
                pending.searched = False
                notes.append(f"Searching for \u201c{cleaned}\u201d instead.")
        return notes

    # ---- main loop ----------------------------------------------------------
    async def _loop(
        self, contract: Contract, ledger: Ledger, searched: bool
    ) -> AgentResult:
        d = self.d
        steps = llm_calls = cycles = 0
        bad_in_row = wrong_since_checkpoint = 0
        mutating = 0
        final_clicked = False
        location_phase = 0
        checkpoint: Optional[Checkpoint] = None
        best_stage = 0
        variant_tried = False

        def result(status: str, message: str, kind: str = "") -> AgentResult:
            pending = None
            if status == "ask":
                pending = PendingTask(contract, ledger, kind or "stuck", message, searched)
            return AgentResult(status, message, pending, steps, llm_calls)

        obs = await d.observe()
        if not obs.get("ok"):
            return result("failed", "The browser window is not available.")

        while steps < MAX_TOTAL_STEPS:
            asm = assess(obs, contract, searched)

            # ---- goal reached (checked before barriers on purpose) -----------
            if final_clicked:
                return result("done", self._done_message(contract, obs, True))
            if not contract.final_target and contract.query and asm.stage >= 2:
                return result("done", self._done_message(contract, obs, False, len(asm.results)))

            # ---- barriers ---------------------------------------------------
            forced: Optional[Action] = None
            barrier = detect_barrier(obs, contract, searched, asm.stage)
            if barrier is None or barrier.kind != "location":
                location_phase = 0
            if barrier is not None:
                if barrier.kind in ("captcha", "login"):
                    cleared, obs = await self._wait_for_human(barrier, contract, searched)
                    if cleared:
                        continue
                    what = "verification" if barrier.kind == "captcha" else "login"
                    return result(
                        "ask",
                        f"I'm waiting on a {what} step in the browser window. "
                        "Complete it there and reply \u201cdone\u201d, and I'll "
                        "continue from where I stopped.",
                        kind="human",
                    )
                if barrier.kind == "location":
                    if contract.location and location_phase < 3:
                        forced = self._location_tactic(
                            obs.get("elements") or [], contract, location_phase
                        )
                        if forced is None:
                            location_phase += 1
                            continue
                    else:
                        site = contract.site or host_of(str(obs.get("url") or "")) or "This site"
                        again = " That location didn't work." if contract.location else ""
                        contract.location = ""
                        return result(
                            "ask",
                            f"{site.title()} needs a delivery location before it "
                            f"shows products.{again} Which pincode or area should I use?",
                            kind="location",
                        )
                elif barrier.kind == "no_results":
                    spaced = re.sub(
                        r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", contract.query
                    )
                    ledger.add(
                        Ledger.signature("search", contract.query, str(obs.get("url"))),
                        "no results",
                    )
                    if not variant_tried and spaced != contract.query:
                        variant_tried = True
                        contract.query = spaced
                        searched = False
                        await self.emit(
                            "decision",
                            f"No results for \u201c{contract.query}\u201d. "
                            f"Retrying with \u201c{spaced}\u201d.",
                        )
                        continue
                    site = contract.site or host_of(str(obs.get("url") or "")) or "the site"
                    tried = ", ".join(
                        sorted(
                            {
                                s.split(":", 1)[1].split("@", 1)[0]
                                for s, _ in ledger.entries
                                if s.startswith("search:")
                            }
                        )
                    )
                    return result(
                        "ask",
                        f"{site.title()} shows no results for \u201c{contract.query}\u201d"
                        + (f" (also tried: {tried})" if tried else "")
                        + ". Should I search a different term, or use another site?",
                        kind="no_results",
                    )
                elif barrier.kind == "unavailable":
                    return result(
                        "ask",
                        f"The item looks unavailable on {contract.site or 'this site'}. "
                        "Want me to look for an alternative, or try another site?",
                        kind="unavailable",
                    )
                elif barrier.kind == "error":
                    ledger.add(
                        Ledger.signature("page", str(obs.get("title")), str(obs.get("url"))),
                        "error page",
                    )
                    bad_in_row = BAD_STEPS_BEFORE_ROLLBACK

            # ---- checkpoint (last verified-good page) -----------------------
            if barrier is None and (
                asm.stage > best_stage or (checkpoint is None and asm.stage >= 1)
            ):
                if asm.stage > best_stage:
                    wrong_since_checkpoint = 0
                best_stage = max(best_stage, asm.stage)
                checkpoint = Checkpoint(str(obs.get("url") or ""), asm.stage, steps)

            # ---- rollback ---------------------------------------------------
            if bad_in_row >= BAD_STEPS_BEFORE_ROLLBACK:
                cycles += 1
                if cycles > MAX_CYCLES:
                    return result("ask", self._stuck_question(contract, ledger), kind="stuck")
                # A rollback is a fresh attempt: give the model a new decision
                # budget. Without this, a model that returned bad JSON in the
                # first cycle exhausted MAX_LLM_CALLS and the agent could never
                # reach the "start a new tab" escalation.
                llm_calls = 0
                if cycles >= MAX_CYCLES:
                    # The current tab's history is the trap. Escalate to a clean
                    # tab so the next attempt starts from a known-good page.
                    await self.emit(
                        "decision",
                        "Starting over in a fresh tab; the current page keeps "
                        "leading nowhere.",
                    )
                    await d.new_tab()
                    checkpoint = None
                    best_stage = 0
                    searched = False
                else:
                    if checkpoint is not None and checkpoint.url:
                        notice = (
                            "No progress. Rolling back to the last good page and "
                            "trying another path."
                        )
                    else:
                        notice = (
                            "No progress. Stepping back one step and trying another path."
                        )
                    await self.emit("decision", notice)
                    # 1-step rollback: go back one page/window instead of refreshing
                    # the entire website from the start.
                    before_url = str(obs.get("url") or "")
                    went_back = await d.back()
                    if not went_back and checkpoint is not None and checkpoint.url != before_url:
                        await d.goto(checkpoint.url)
                    if checkpoint is not None:
                        searched = checkpoint.stage >= 2
                bad_in_row = 0
                location_phase = 0
                obs = await d.observe()
                if not obs.get("ok"):
                    return result("failed", "The browser window is not available.")
                continue

            # ---- choose the next action -------------------------------------
            action = forced or self._tactic(obs, asm, contract, ledger, searched)
            if action is None:
                if self.llm is None or llm_calls >= MAX_LLM_CALLS:
                    return result("ask", self._stuck_question(contract, ledger), kind="stuck")
                llm_calls += 1
                await self.emit(
                    "decision",
                    "No fixed rule matched. Asking the model for the next step.",
                )
                action = await self._ask_llm(obs, asm, contract, ledger)
                if action is None:
                    bad_in_row += 1
                    wrong_since_checkpoint += 1
                    steps += 1
                    continue

            if action.kind == "ask":
                return result(
                    "ask",
                    action.question or self._stuck_question(contract, ledger),
                    kind="stuck",
                )
            if action.kind == "done":
                if mutating and barrier is None:
                    return result(
                        "done", action.summary or self._done_message(contract, obs, False)
                    )
                bad_in_row += 1
                steps += 1
                continue

            # ---- safety + ledger gates --------------------------------------
            sig = Ledger.signature(
                action.kind, action.name or action.url or action.text, str(obs.get("url"))
            )
            blocked_reason = self._gate(action, contract, ledger, sig)
            if blocked_reason:
                await self.emit(
                    "decision",
                    f"Skipping \u201c{action.name or action.text or action.url or action.kind}\u201d: "
                    f"{blocked_reason}.",
                )
                ledger.add(sig, blocked_reason)
                steps += 1
                if action.kind == "click" and PAYMENT_RE.search(action.name or ""):
                    return result(
                        "ask",
                        f"The next step is \u201c{action.name}\u201d, which is a payment or "
                        "confirmation step. I stop before payments; please continue that "
                        "part yourself.",
                        kind="stuck",
                    )
                bad_in_row += 1
                wrong_since_checkpoint += 1
                continue

            # ---- execute ----------------------------------------------------
            await self.emit(*self._label(action))
            before_stage = asm.stage
            ok, err = await self._execute(action, contract)
            steps += 1
            if action.kind == "search":
                searched = True
            if action.tag == "location":
                location_phase += 1
            if action.kind in ("click", "type", "search", "goto"):
                mutating += 1

            new_obs = await d.observe()
            if not new_obs.get("ok"):
                return result("failed", "The browser window is not available.")
            new_asm = assess(new_obs, contract, searched)

            if (
                ok and action.kind == "goto" and action.url == "@home"
                and contract.site_token and not new_asm.on_site
            ):
                # We built this URL from the platform the user named, so a
                # redirect to the site's canonical host is not a mistake.
                parts = host_of(str(new_obs.get("url"))).split(".")
                if len(parts) >= 2 and parts[-2]:
                    contract.site_token = parts[-2]
                    new_asm = assess(new_obs, contract, searched)

            if (
                ok and action.kind == "click" and action.source == "rule"
                and contract.final_target
                and _norm(contract.final_target) in _norm(action.name)
            ):
                final_clicked = True
                obs = new_obs
                continue

            # ---- verify against the contract --------------------------------
            left_site = before_stage > 0 and new_asm.stage == 0
            lost_target = (
                before_stage >= 2 and new_asm.stage < before_stage and new_asm.hits < 0.5
            )
            nothing_happened = (
                ok and obs.get("fp") is not None and new_obs.get("fp") == obs.get("fp")
            )
            if not ok:
                await self.emit(
                    "decision",
                    f"\u201c{action.name or action.text or action.kind}\u201d didn't work "
                    f"({err or 'no visible effect'}). Trying a different approach.",
                )
                ledger.add(sig, err or "failed")
                bad_in_row += 1
                wrong_since_checkpoint += 1
            elif left_site or lost_target:
                ledger.add(
                    sig, f"moved away from the goal ({host_of(str(new_obs.get('url')))})"
                )
                bad_in_row = BAD_STEPS_BEFORE_ROLLBACK
                wrong_since_checkpoint += 1
            elif nothing_happened and action.kind in ("click", "type"):
                ledger.add(sig, "no visible effect")
                bad_in_row += 1
                wrong_since_checkpoint += 1
            elif action.kind == "goto" and action.url == "@home" and not new_asm.on_site:
                ledger.add(sig, "landed on a different site")
                bad_in_row += 1
                wrong_since_checkpoint += 1
            else:
                bad_in_row = 0
            obs = new_obs

        return result("ask", self._stuck_question(contract, ledger), kind="stuck")

    # ---- tactics (no model) ---------------------------------------------------
    def _tactic(
        self,
        obs: Dict[str, Any],
        asm: Assessment,
        contract: Contract,
        ledger: Ledger,
        searched: bool,
    ) -> Optional[Action]:
        url = str(obs.get("url") or "")
        elements = obs.get("elements") or []

        needs_nav = bool(contract.site or contract.url) and (
            not asm.on_site or (not contract.site_token and not host_of(url))
        )
        if needs_nav:
            sig = Ledger.signature("goto", contract.site, url)
            if not ledger.blocked(sig):
                return Action("goto", url=contract.url or "@home", name=contract.site)
            return None

        if asm.final_el is not None and (not contract.query or asm.stage >= 2 or asm.hits >= 0.5):
            el = asm.final_el
            return Action("click", el_id=int(el["id"]), name=str(el.get("name") or ""))

        if contract.query and not searched:
            return Action("search", text=contract.query, name=contract.query)

        if contract.query and searched and asm.results:
            for el in asm.results:
                sig = Ledger.signature("click", el.get("name") or "", url)
                if not ledger.blocked(sig):
                    return Action("click", el_id=int(el["id"]), name=str(el.get("name") or ""))
        return None

    def _location_tactic(
        self, elements: List[Dict[str, Any]], contract: Contract, phase: int
    ) -> Optional[Action]:
        if phase == 0:
            for el in elements:
                if str(el.get("role")) in _INPUT_ROLES and LOCATION_FIELD_RE.search(el.get("name") or ""):
                    return Action("type", el_id=int(el["id"]), name=str(el.get("name") or ""), text=contract.location, submit=True, tag="location")
            return None
        if phase == 1:
            for el in elements:
                role = str(el.get("role"))
                if role in _INPUT_ROLES or not el.get("name"):
                    continue
                if role in ("option", "listitem") or hit_ratio(el.get("name") or "", contract.location) >= 0.5:
                    return Action("click", el_id=int(el["id"]), name=str(el.get("name") or ""), tag="location")
            return None
        if phase == 2:
            for el in elements:
                if CONFIRM_RE.match(str(el.get("name") or "")) and not el.get("disabled"):
                    return Action("click", el_id=int(el["id"]), name=str(el.get("name") or ""), tag="location")
        return None

    # ---- model fallback ---------------------------------------------------------
    async def _ask_llm(
        self,
        obs: Dict[str, Any],
        asm: Assessment,
        contract: Contract,
        ledger: Ledger,
    ) -> Optional[Action]:
        elements = self._rank(obs.get("elements") or [], contract)[:LLM_ELEMENT_LIMIT]
        lines = [
            f"{el['id']}|{el.get('role')}|{str(el.get('name'))[:60]}" for el in elements
        ]
        failed = ledger.summary()
        user = (
            f"{contract.goal_line()}\n"
            f"progress stage: {asm.stage} (0 wrong site, 1 on site, 2 target visible, 3 final control visible)\n"
            f"page: {obs.get('url')} | {str(obs.get('title'))[:80]}\n"
            f"text: {str(obs.get('text') or '')[:350]}\n"
            + (f"FAILED (do not repeat):\n{failed}\n" if failed else "")
            + "elements (id|role|name):\n" + "\n".join(lines)
        )
        try:
            raw = await self.llm(SYSTEM_PROMPT, user)  # type: ignore[misc]
        except Exception:
            return None
        return self._parse_action(raw, elements)

    def _rank(self, elements: List[Dict[str, Any]], contract: Contract) -> List[Dict[str, Any]]:
        goal = " ".join([contract.query, contract.final_target, contract.instruction])

        def score(el: Dict[str, Any]) -> Tuple[float, int, float]:
            name = el.get("name") or ""
            return (
                hit_ratio(name, goal) + (1.5 if contract.final_target and _norm(contract.final_target) in _norm(name) else 0),
                1 if el.get("in_view") else 0,
                -float(el.get("y") or 0),
            )

        return sorted(elements, key=score, reverse=True)

    @staticmethod
    def _parse_action(raw: str, elements: List[Dict[str, Any]]) -> Optional[Action]:
        match = re.search(r"\{.*\}", raw or "", re.DOTALL)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        kind = str(data.get("a") or data.get("action") or "").lower()
        by_id = {int(el["id"]): el for el in elements}
        if kind in ("click", "type"):
            try:
                el_id = int(data.get("id"))
            except (TypeError, ValueError):
                return None
            el = by_id.get(el_id)
            if el is None:
                return None
            return Action(
                kind, el_id=el_id, name=str(el.get("name") or ""),
                text=str(data.get("text") or ""), submit=bool(data.get("submit")), source="llm",
            )
        if kind == "goto":
            return Action("goto", url=str(data.get("url") or ""), name=str(data.get("url") or ""), source="llm")
        if kind == "scroll":
            return Action("scroll", text=str(data.get("dir") or "down"), source="llm")
        if kind == "back":
            return Action("back", source="llm")
        if kind == "ask":
            return Action("ask", question=str(data.get("q") or data.get("question") or ""), source="llm")
        if kind == "done":
            return Action("done", summary=str(data.get("summary") or ""), source="llm")
        return None

    # ---- gates + execution ---------------------------------------------------------
    def _gate(self, action: Action, contract: Contract, ledger: Ledger, sig: str) -> str:
        if ledger.blocked(sig):
            return "repeat of a failed action"
        if action.kind == "click" and PAYMENT_RE.search(action.name or ""):
            return "payment step; never clicked"
        if action.kind == "type":
            text = (action.text or "").strip().lower()
            if not text or text not in contract.allowed_text():
                return "text the user did not provide"
        if action.kind == "goto" and action.url and action.url != "@home" and self.site_guard:
            return self.site_guard(action.url, contract.instruction) or ""
        return ""

    async def _execute(self, action: Action, contract: Contract) -> Tuple[bool, str]:
        d = self.d
        try:
            if action.kind == "goto":
                url = action.url
                if url == "@home" or not url:
                    url = await self._home_url(contract)
                if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
                    url = "https://" + url
                await d.goto(url)
                return True, ""
            if action.kind == "search":
                res = await d.search(action.text)
                return bool(res.get("ok")), str(res.get("reason") or "")
            if action.kind == "click":
                before = await d.fingerprint()
                res = await d.click(action.el_id)
                if res.get("ok"):
                    await d.settle(before)
                return bool(res.get("ok")), str(res.get("error") or "")
            if action.kind == "type":
                before = await d.fingerprint()
                res = await d.type_text(action.el_id, action.text, action.submit)
                if res.get("ok") and action.submit:
                    await d.settle(before)
                return bool(res.get("ok")), str(res.get("error") or "")
            if action.kind == "scroll":
                await d.scroll(action.text or "down")
                return True, ""
            if action.kind == "back":
                await d.back()
                return True, ""
        except Exception as exc:
            return False, str(exc)[:160]
        return False, "unknown action"

    async def _home_url(self, contract: Contract) -> str:
        if contract.url:
            return contract.url
        return await self.home(contract.site, contract.query)

    # ---- human barriers ------------------------------------------------------------------
    async def _wait_for_human(
        self, barrier: Barrier, contract: Contract, searched: bool
    ) -> Tuple[bool, Dict[str, Any]]:
        """Pause and poll. The agent never touches the challenge itself."""
        what = (
            "Verification needed. Please complete it in the browser window; "
            "I'll continue automatically."
            if barrier.kind == "captcha"
            else "Login needed. Please log in in the browser window; "
            "I'll continue automatically."
        )
        await self.emit("decision", what)
        deadline = time.monotonic() + self.human_wait
        obs: Dict[str, Any] = {}
        while time.monotonic() < deadline:
            await self.d.sleep(self.human_poll)
            obs = await self.d.observe()
            if not obs.get("ok"):
                return False, obs
            asm = assess(obs, contract, searched)
            still = detect_barrier(obs, contract, searched, asm.stage)
            # Only the barrier we paused on has to be gone; a different one
            # (e.g. "no results") is handled by the main loop afterwards.
            if still is None or still.kind != barrier.kind:
                await self.emit("decision", "Thanks, continuing.")
                return True, obs
        return False, obs

    # ---- messages ---------------------------------------------------------------------------
    @staticmethod
    def _label(action: Action) -> Tuple[str, str]:
        if action.kind == "goto":
            return "open_url", f"Opening {action.name or action.url}"
        if action.kind == "search":
            return "search", f"Searching for \u201c{action.text}\u201d"
        if action.kind == "click":
            return "click", f"Clicking \u201c{action.name}\u201d"
        if action.kind == "type":
            return "type_text", f"Typing \u201c{action.text[:40]}\u201d"
        return "status", f"{action.kind.title()}"

    @staticmethod
    def _done_message(
        contract: Contract, obs: Dict[str, Any], clicked: bool, matches: int = 0
    ) -> str:
        site = (contract.site or host_of(str(obs.get("url") or ""))).title()
        url = obs.get("url") or ""
        if clicked:
            q = f" for \u201c{contract.query}\u201d" if contract.query else ""
            return (
                f"Clicked \u201c{contract.final_target}\u201d{q} on {site}. I stopped "
                f"there: I don't complete payments or confirm orders.\n\n{url}"
            )
        return (
            f"Searched {site} for \u201c{contract.query}\u201d; {matches} matching "
            f"result{'s' if matches != 1 else ''} visible.\n\n{url}"
        )

    @staticmethod
    def _stuck_question(contract: Contract, ledger: Ledger) -> str:
        tried = ledger.summary(3)
        base = (
            f"I got stuck on \u201c{contract.instruction[:120]}\u201d after "
            f"{MAX_CYCLES} rollback-and-retry rounds."
        )
        if tried:
            base += f" What didn't work:\n{tried}\n"
        return base + " Which site, control or search term should I use instead?"
