"""Offline tests for the resilient agent (no Chrome, no Ollama needed).

Run from the project root:   python -m pytest tests -q
or without pytest:           python tests/test_resilient_agent.py
"""

from __future__ import annotations

import asyncio
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browzy.backend.resilient_agent import (  # noqa: E402
    MAX_CYCLES,
    ResilientAgent,
    extract_final_target,
)
from browzy.backend.travel import (  # noqa: E402
    google_flights_search_url,
    parse_flight_request,
    time_preference,
    trip_type_mentioned,
)

ZEPTO = "https://www.zepto.com"


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", s.lower())).strip()


class FakeSite:
    """A tiny Zepto-like site: location prompt, search, product, checkout."""

    def __init__(
        self,
        catalog: Optional[List[str]] = None,
        needs_location: bool = False,
        captcha_polls: int = 0,
        captcha_forever: bool = False,
    ) -> None:
        self.catalog = [c.lower() for c in (catalog or [])]
        self.needs_location = needs_location
        self.location_set = not needs_location
        self.captcha_polls = captcha_polls
        self.captcha_forever = captcha_forever
        self.page = "blank"
        self.query = ""
        self.clicks: List[str] = []
        self.gotos: List[str] = []
        self.typed: List[str] = []
        self.new_tabs = 0
        self.searches: List[str] = []

    # -- page builders ------------------------------------------------------
    def _header(self, start: int = 0) -> List[Dict[str, Any]]:
        names = [
            ("input", "Search for products", None),
            ("link", "Cart", "checkout"),
            ("link", "Careers", "careers"),
            ("link", "Offers", "offers"),
            ("button", "Login", None),
        ]
        return [
            {"role": r, "name": n, "to": to, "in_view": True, "y": i * 10}
            for i, (r, n, to) in enumerate(names)
        ]

    def build(self) -> Dict[str, Any]:
        p = self.page
        base: Dict[str, Any] = {"ok": True, "text": "", "dialog": "", "has_password": False, "captcha_frame": False}
        if p == "blank":
            return {**base, "url": "about:blank", "title": "", "elements": []}
        if p == "captcha":
            return {**base, "url": f"{ZEPTO}/search", "title": "Just a moment...",
                    "text": "Checking your browser before accessing", "captcha_frame": True, "elements": []}
        if p == "careers":
            return {**base, "url": "https://careers.otherco.com/jobs", "title": "Jobs at OtherCo",
                    "text": "Join us. Open roles.", "elements": [
                        {"role": "link", "name": "Apply", "to": None, "in_view": True, "y": 0}]}
        if p == "offers":
            return {**base, "url": f"{ZEPTO}/offers", "title": "Zepto offers",
                    "text": "Today's offers", "elements": self._header()}
        if p == "home_loc":
            return {**base, "url": f"{ZEPTO}/", "title": "Zepto", "dialog": "Select delivery location",
                    "text": "Select Location. Enter your pincode to see products.",
                    "elements": [
                        {"role": "input", "name": "Search for area or pincode", "to": None, "in_view": True, "y": 0},
                        {"role": "button", "name": "Detect my location", "to": None, "in_view": True, "y": 20}]}
        if p == "home":
            return {**base, "url": f"{ZEPTO}/", "title": "Zepto - groceries in minutes",
                    "text": "Fruits, vegetables, snacks, drinks", "elements": self._header()}
        if p == "results_none":
            return {**base, "url": f"{ZEPTO}/search?query={self.query}", "title": f"Search {self.query}",
                    "text": f"No results found for {self.query}", "elements": self._header()}
        if p == "results_ok":
            items = [c for c in self.catalog if _norm(self.query) in c]
            els = self._header() + [
                {"role": "link", "name": it.title(), "to": "product:" + it, "in_view": True, "y": 100 + i * 10}
                for i, it in enumerate(items)
            ]
            return {**base, "url": f"{ZEPTO}/search?query={self.query}", "title": f"Search {self.query}",
                    "text": f"Results for {self.query}", "elements": els}
        if p.startswith("product:"):
            item = p.split(":", 1)[1]
            return {**base, "url": f"{ZEPTO}/pn/{item.replace(' ', '-')}", "title": item.title(),
                    "text": f"{item.title()} Rs 4999", "elements": self._header() + [
                        {"role": "button", "name": "Buy Now", "to": "checkout", "in_view": True, "y": 50},
                        {"role": "button", "name": "Pay Now", "to": "checkout", "in_view": True, "y": 60},
                        {"role": "button", "name": "Add to cart", "to": "checkout", "in_view": True, "y": 70}]}
        if p == "checkout":
            return {**base, "url": f"{ZEPTO}/checkout", "title": "Checkout", "text": "Your cart", "elements": []}
        raise AssertionError(p)

    # -- driver surface -------------------------------------------------------
    async def observe(self) -> Dict[str, Any]:
        if self.page == "captcha" and not self.captcha_forever:
            self.captcha_polls -= 1
            if self.captcha_polls <= 0:
                self.page = "results_ok" if _norm(self.query) in " ".join(self.catalog) else "results_none"
        data = self.build()
        els = []
        for i, el in enumerate(data["elements"]):
            els.append({**el, "id": i, "tag": el["role"], "type": "", "href": "", "disabled": False})
        data["elements"] = els
        data["fp"] = f"{data['url']}|{data['title']}|{len(els)}|{data['text'][:40]}"
        return data

    async def fingerprint(self) -> str:
        return (await self.observe())["fp"] if self.page != "captcha" else "captcha"

    async def settle(self, before: str, timeout: float = 2.5) -> bool:
        return True

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)

    async def goto(self, url: str) -> None:
        self.gotos.append(url)
        if "zepto" in url:
            self.page = "home" if self.location_set else "home_loc"
        elif "careers" in url:
            self.page = "careers"
        else:
            self.page = "blank"

    async def new_tab(self) -> None:
        self.new_tabs += 1
        self.page = "blank"

    async def search(self, query: str) -> Dict[str, Any]:
        self.searches.append(query)
        if self.page not in ("home", "results_ok", "results_none", "offers"):
            return {"ok": False, "reason": "no search field"}
        self.query = query
        found = _norm(query) in " ".join(self.catalog)
        if self.captcha_polls > 0 or self.captcha_forever:
            self.page = "captcha"
        else:
            self.page = "results_ok" if found else "results_none"
        return {"ok": True}

    async def click(self, el_id: int) -> Dict[str, Any]:
        els = self.build()["elements"]
        if el_id >= len(els):
            return {"ok": False, "error": "no such element"}
        el = els[el_id]
        self.clicks.append(el["name"])
        to = el.get("to")
        if to:
            self.page = to
        return {"ok": True}

    async def type_text(self, el_id: int, text: str, submit: bool) -> Dict[str, Any]:
        self.typed.append(text)
        if self.page == "home_loc":
            self.location_set = True
            self.page = "home"
        return {"ok": True}

    async def back(self) -> None:
        self.page = "home"

    async def scroll(self, direction: str) -> None:
        return None


def make_agent(site: FakeSite, llm=None, human_wait: float = 2.0, parse=None):
    events: List[str] = []

    async def emit(tool: str, label: str) -> None:
        events.append(label)

    async def home(platform: str, query: str) -> str:
        return ZEPTO if platform == "zepto" else "https://www.google.com"

    agent = ResilientAgent(
        site, emit=emit, llm=llm, parse=parse or (lambda t: None), home=home,
        human_wait=human_wait, human_poll=0.0,
    )
    return agent, events


PLAN = {"platform": "zepto", "query": "gta6", "action": "search", "followup": "click buy now"}
TASK = "open zepto find gta6 and click buy now"


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------
def test_final_target_extraction():
    assert extract_final_target("click buy now") == "buy now"
    assert extract_final_target("click the Add to cart button") == "add to cart"
    assert extract_final_target("search shoes and click the first link") == ""
    assert extract_final_target("find gta6 and buy now") == "buy now"


def test_flight_parser_creates_an_exact_one_way_contract():
    plan = parse_flight_request(
        "find me cheapest flight from bombay to bengluru on 24th november 2026 for 1 person"
    )
    assert plan is not None
    assert plan["platform"] == "google_flights"
    assert plan["origin"] == "Mumbai" and plan["origin_code"] == "bom"
    assert plan["destination"] == "Bengaluru" and plan["destination_code"] == "blr"
    assert plan["travel_date"] == "2026-11-24"
    assert plan["trip_type"] == "one_way" and plan["passengers"] == 1
    assert plan["sort"] == "cheapest"


def test_flight_parser_keeps_one_way_route_and_resolves_bare_day():
    plan = parse_flight_request(
        "Find the cheapest flight from Hyderabad to Mumbai and one-way trip on 26th"
    )
    assert plan is not None
    assert plan["origin"] == "Hyderabad"
    assert plan["destination"] == "Mumbai"
    assert plan["trip_type"] == "one_way"
    assert plan["travel_date"]


def test_flight_parser_reads_one_way_morning_bombay_query():
    text = (
        "Find me a cheapest flight and I want to fly from Bombay to Hyderabad "
        "at 24 November and at morning 1 way only."
    )
    assert trip_type_mentioned(text) == "one_way"
    assert time_preference(text) == "morning"
    plan = parse_flight_request(text)
    assert plan is not None
    assert plan["origin"] == "Mumbai"
    assert plan["destination"] == "Hyderabad"
    # A bare day/month resolves to its next occurrence, so compute the
    # expectation instead of pinning it to the year the test was written.
    expected = date(date.today().year, 11, 24)
    if expected < date.today():
        expected = date(expected.year + 1, 11, 24)
    assert plan["travel_date"] == expected.isoformat()
    assert plan["trip_type"] == "one_way"
    assert plan["trip_type_explicit"] == "one_way"
    assert plan["time_preference"] == "morning"
    url = google_flights_search_url(plan)
    assert "one+way" in url.lower() or "one way" in url.lower()
    assert f"BOM.HYD.{expected.isoformat()}" in url


def test_happy_path_needs_no_model():
    site = FakeSite(catalog=["gta6 standard edition"])
    agent, _ = make_agent(site)
    res = run(agent.run(TASK, PLAN))
    assert res.status == "done", res.message
    assert res.llm_calls == 0
    assert site.searches == ["gta6"]
    assert site.clicks == ["Gta6 Standard Edition", "Buy Now"]
    assert site.page == "checkout"
    assert "stopped" in res.message.lower() and "payment" in res.message.lower()


def test_spaced_query_variant_is_tried_before_asking():
    site = FakeSite(catalog=["gta 6 standard edition"])
    agent, _ = make_agent(site)
    res = run(agent.run(TASK, PLAN))
    assert res.status == "done", res.message
    assert site.searches == ["gta6", "gta 6"]  # literal first, then spaced variant
    assert res.llm_calls == 0


def test_no_results_asks_then_resumes_with_new_term():
    site = FakeSite(catalog=["playstation controller"])
    agent, _ = make_agent(site)
    res = run(agent.run(TASK, PLAN))
    assert res.status == "ask" and res.pending is not None
    assert res.pending.kind == "no_results"
    assert "gta6" in res.message and "different term" in res.message
    assert site.searches == ["gta6", "gta 6"]  # variant tried first

    res2 = run(agent.resume(res.pending, "playstation controller"))
    assert res2.status == "done", res2.message
    assert site.clicks[-1] == "Buy Now"


def test_location_prompt_asks_then_fills_user_supplied_pincode():
    site = FakeSite(catalog=["gta 6 standard edition"], needs_location=True)
    agent, _ = make_agent(site)
    res = run(agent.run(TASK, PLAN))
    assert res.status == "ask" and res.pending.kind == "location"
    assert "pincode" in res.message.lower()
    assert site.typed == []  # nothing typed before the user supplied it

    res2 = run(agent.resume(res.pending, "400001"))
    assert res2.status == "done", res2.message
    assert site.typed == ["400001"]


def test_captcha_pauses_and_auto_resumes_when_user_solves_it():
    site = FakeSite(catalog=["gta 6 standard edition"], captcha_polls=3)
    agent, events = make_agent(site)
    res = run(agent.run(TASK, PLAN))
    assert res.status == "done", res.message
    assert any("Verification needed" in e for e in events)
    assert any("continuing" in e.lower() for e in events)


def test_captcha_timeout_asks_and_resumes_on_reply():
    site = FakeSite(catalog=["gta6 standard edition"], captcha_forever=True)
    agent, _ = make_agent(site, human_wait=0.05)
    res = run(agent.run(TASK, PLAN))
    assert res.status == "ask" and res.pending.kind == "human"
    site.captcha_forever = False
    site.captcha_polls = 0
    site.page = "results_ok"
    res2 = run(agent.resume(res.pending, "done"))
    assert res2.status == "done", res2.message


def test_wrong_click_rolls_back_and_ledger_prevents_repeat():
    site = FakeSite(catalog=[])
    prompts: List[str] = []
    state = {"n": 0}

    async def llm(system: str, user: str) -> str:
        prompts.append(user)
        state["n"] += 1
        ids = {m.group(2): int(m.group(1)) for m in re.finditer(r"^(\d+)\|\w+\|(.+)$", user, re.M)}
        if state["n"] == 1:
            return '{"a":"click","id":%d}' % ids["Careers"]
        if state["n"] == 2:
            return '{"a":"click","id":%d}' % ids["Offers"]
        return '{"a":"done","summary":"Opened the offers page."}'

    agent, events = make_agent(site, llm=llm)
    plan = {"platform": "zepto", "query": "", "followup": "open the offers page"}
    res = run(agent.run("open zepto and open the offers page", plan))
    assert res.status == "done", res.message
    assert site.clicks == ["Careers", "Offers"]
    assert any("last good page" in e for e in events)
    assert "careers" in prompts[1].lower() and "FAILED" in prompts[1]
    assert sum("zepto" in g for g in site.gotos) >= 2  # initial open + rollback to checkpoint


def test_repeating_a_failed_action_is_refused_then_user_is_asked():
    site = FakeSite(catalog=[])

    async def llm(system: str, user: str) -> str:
        ids = {m.group(2): int(m.group(1)) for m in re.finditer(r"^(\d+)\|\w+\|(.+)$", user, re.M)}
        return '{"a":"click","id":%d}' % ids["Careers"]  # stubbornly wrong

    agent, _ = make_agent(site, llm=llm)
    plan = {"platform": "zepto", "query": "", "followup": "open the offers page"}
    res = run(agent.run("open zepto and open the offers page", plan))
    assert res.status == "ask" and res.pending.kind == "stuck"
    assert site.clicks.count("Careers") == 1  # ledger blocked every repeat
    assert "What didn't work" in res.message


def test_everything_wrong_restarts_from_new_tab_then_asks_after_two_cycles():
    site = FakeSite(catalog=[])

    async def llm(system: str, user: str) -> str:
        return "not json at all"

    agent, events = make_agent(site, llm=llm)
    plan = {"platform": "zepto", "query": "", "followup": "open the offers page"}
    res = run(agent.run("open zepto and open the offers page", plan))
    assert res.status == "ask"
    assert site.new_tabs == 1  # second rollback escalates to a fresh tab
    assert sum("Starting over" in e or "last good page" in e for e in events) == MAX_CYCLES


def test_payment_step_is_never_clicked():
    site = FakeSite(catalog=["gta 6 standard edition"])
    agent, _ = make_agent(site)
    plan = {"platform": "zepto", "query": "gta6", "followup": "click pay now"}
    res = run(agent.run("open zepto find gta6 and click pay now", plan))
    assert res.status == "ask"
    assert "Pay Now" not in site.clicks
    assert "payment" in res.message.lower()


def test_model_cannot_type_text_the_user_never_gave():
    site = FakeSite(catalog=[])

    async def llm(system: str, user: str) -> str:
        return '{"a":"type","id":0,"text":"my-secret-card-123","submit":true}'

    agent, _ = make_agent(site, llm=llm)
    plan = {"platform": "zepto", "query": "", "followup": "do something odd"}
    res = run(agent.run("open zepto and do something odd", plan))
    assert site.typed == []
    assert res.status == "ask"


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                import traceback
                print(f"FAIL {name}: {exc!r}")
                traceback.print_exc()
    sys.exit(1 if failed else 0)
