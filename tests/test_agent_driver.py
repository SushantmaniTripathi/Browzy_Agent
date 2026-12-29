"""Offline tests for the Playwright driver used by the resilient agent.

Run from the project root:
    python tests/test_agent_driver.py
or with pytest:
    python -m pytest tests/test_agent_driver.py -q
"""

from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browzy.backend import agent_driver  # noqa: E402
from browzy.backend.agent_driver import PlaywrightDriver  # noqa: E402


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector
        self.scrolled = False
        self.filled = []
        self.clicks = 0

    async def scroll_into_view_if_needed(self, timeout=None):
        self.scrolled = True

    async def click(self, timeout=None):
        self.clicks += 1
        if self.page.locator_click_error is not None:
            raise self.page.locator_click_error

    async def fill(self, value, timeout=None):
        if self.page.locator_fill_error is not None:
            raise self.page.locator_fill_error
        self.filled.append(value)


class FakeKeyboard:
    def __init__(self, page):
        self.page = page
        self.typed = []
        self.pressed = []

    async def type(self, text, delay=None):
        self.typed.append((text, delay))

    async def press(self, key):
        self.pressed.append(key)


class FakeMouse:
    def __init__(self, page):
        self.page = page
        self.wheels = []

    async def wheel(self, dx, dy):
        self.wheels.append((dx, dy))


class FakePage:
    def __init__(self):
        self.observe_payload = None
        self.evaluate_error = None
        self.fp_values = []
        self.dom_click_result = True
        self.dom_clicks = []
        self.scripts = []
        self.waited_load_states = []
        self.goto_calls = []
        self.go_back_error = None
        self.go_back_calls = 0
        self.locator_click_error = None
        self.locator_fill_error = None
        self.locator_specs = []
        self.keyboard = FakeKeyboard(self)
        self.mouse = FakeMouse(self)
        self.url = "https://example.com"

    async def evaluate(self, script, *args):
        self.scripts.append((script, args))
        if self.evaluate_error is not None:
            raise self.evaluate_error
        if script == agent_driver.OBSERVE_JS:
            return self.observe_payload
        if script == agent_driver._FP_JS:
            if self.fp_values:
                return self.fp_values.pop(0)
            return "same"
        self.dom_clicks.append(args)
        return self.dom_click_result

    async def wait_for_load_state(self, state, timeout=None):
        self.waited_load_states.append((state, timeout))

    async def goto(self, url, wait_until=None, timeout=None):
        self.goto_calls.append((url, wait_until, timeout))

    async def go_back(self, timeout=None):
        self.go_back_calls += 1
        if self.go_back_error is not None:
            raise self.go_back_error

    def locator(self, selector):
        self.locator_specs.append(selector)
        return _SingleLocator(FakeLocator(self, selector))


class _SingleLocator:
    def __init__(self, locator):
        self.locator = locator

    @property
    def first(self):
        return self.locator


def make_driver(page=None, pages=None):
    calls = {
        "new_tab": 0,
        "dismiss": [],
        "search": [],
    }
    async def get_page():
        if pages is None:
            return page
        return pages.pop(0) if pages else None

    async def new_tab():
        calls["new_tab"] += 1

    async def search_fn(target_page, query):
        calls["search"].append((target_page, query))
        return {"ok": True, "results": [query]}

    async def dismiss_fn(target_page):
        calls["dismiss"].append(target_page)

    return PlaywrightDriver(get_page, new_tab, search_fn, dismiss_fn), calls


def observe_payload():
    return {
        "url": "https://example.com",
        "title": "Example",
        "text": "Hello world",
        "elements": [
            {"id": 0, "role": "link", "name": "Docs"},
            {"id": 1, "role": "button", "name": "Run"},
        ],
    }


def test_observe_returns_ok_false_without_a_page_or_on_evaluate_error():
    driver, _ = make_driver(pages=[])
    assert asyncio.run(driver.observe()) == {"ok": False, "error": "no page"}

    page = FakePage()
    page.evaluate_error = RuntimeError("navigation in flight")
    driver, _ = make_driver(page)
    result = asyncio.run(driver.observe())
    assert result["ok"] is False
    assert "navigation in flight" in result["error"]


def test_observe_adds_fingerprint_and_preserves_payload():
    page = FakePage()
    page.observe_payload = observe_payload()
    driver, _ = make_driver(page)
    result = asyncio.run(driver.observe())
    assert result["ok"] is True
    assert result["url"] == "https://example.com"
    assert result["elements"][1]["name"] == "Run"
    expected_sig = "|".join([
        "https://example.com",
        "Example",
        "link:Docs",
        "button:Run",
        "Hello world",
    ])
    assert result["fp"] == hashlib.sha1(expected_sig.encode("utf-8")).hexdigest()[:16]


def test_observe_fingerprint_uses_first_sixty_elements_and_short_text():
    payload = observe_payload()
    payload["elements"] = [{"id": i, "role": "button", "name": f"b{i}"} for i in range(70)]
    payload["text"] = "t" * 400
    expected_sig = "|".join(
        ["https://example.com", "Example"]
        + [f"button:b{i}" for i in range(60)]
        + ["t" * 300]
    )
    page = FakePage()
    page.observe_payload = payload
    driver, _ = make_driver(page)
    result = asyncio.run(driver.observe())
    assert result["fp"] == hashlib.sha1(expected_sig.encode("utf-8")).hexdigest()[:16]


def test_observe_rejects_non_dict_and_sanitizes_malformed_payloads():
    for payload in (None, [], "text", 42):
        page = FakePage()
        page.observe_payload = payload
        driver, _ = make_driver(page)
        result = asyncio.run(driver.observe())
        assert result["ok"] is False
        assert "unexpected result" in result["error"]

    page = FakePage()
    page.observe_payload = {
        "url": "https://example.com",
        "title": "Example",
        "text": "hello",
        "elements": "not-a-list",
    }
    driver, _ = make_driver(page)
    result = asyncio.run(driver.observe())
    assert result["ok"] is True
    assert result["elements"] == []
    assert result["fp"] == hashlib.sha1(
        "https://example.com|Example|hello".encode("utf-8")
    ).hexdigest()[:16]

    page = FakePage()
    page.observe_payload = {
        "url": "https://example.com",
        "title": "",
        "text": "",
        "elements": [
            {"role": "button", "name": "Run"},
            "bad",
            {"name": "nameless"},
            {"role": "link"},
        ],
    }
    driver, _ = make_driver(page)
    result = asyncio.run(driver.observe())
    assert result["ok"] is True
    assert len(result["elements"]) == 3
    expected_sig = "https://example.com||button:Run|:nameless|link:|"
    assert result["fp"] == hashlib.sha1(expected_sig.encode("utf-8")).hexdigest()[:16]


def test_fingerprint_hashes_script_output_and_handles_failures():
    page = FakePage()
    page.fp_values = ["state-a"]
    driver, _ = make_driver(page)
    assert asyncio.run(driver.fingerprint()) == hashlib.sha1(b"state-a").hexdigest()[:16]

    driver, _ = make_driver(pages=[])
    assert asyncio.run(driver.fingerprint()) == ""

    broken = FakePage()
    broken.evaluate_error = RuntimeError("closed")
    driver, _ = make_driver(broken)
    assert asyncio.run(driver.fingerprint()) == ""


def test_fingerprint_script_tracks_controls_observed_by_the_driver():
    script = agent_driver._FP_JS
    for selector in (
        "input:not([type=hidden])",
        "textarea",
        "select",
        '[role=button]',
        '[role=tab]',
        '[contenteditable="true"]',
    ):
        assert selector in script, selector
    assert "slice(0, 60)" in script


def test_settle_returns_true_when_fingerprint_changes_and_waits_for_load():
    page = FakePage()
    page.fp_values = ["changed"]
    driver, _ = make_driver(page)
    assert asyncio.run(driver.settle("before", timeout=0.6)) is True
    assert page.waited_load_states == [("domcontentloaded", 2500)]


def test_settle_times_out_when_page_does_not_change():
    page = FakePage()
    page.fp_values = ["same", "same", "same"]
    driver, _ = make_driver(page)
    before = hashlib.sha1(b"same").hexdigest()[:16]
    assert asyncio.run(driver.settle(before, timeout=0.3)) is False
    assert page.waited_load_states == []


def test_goto_requires_a_page_and_dismisses_after_navigation():
    driver, calls = make_driver(pages=[])
    try:
        asyncio.run(driver.goto("https://example.com"))
    except RuntimeError as exc:
        assert "browser window is not open" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("goto should fail without a page")

    page = FakePage()
    driver, calls = make_driver(page)
    asyncio.run(driver.goto("https://example.com"))
    assert page.goto_calls == [("https://example.com", "domcontentloaded", 30000)]
    assert calls["dismiss"] == [page]


def test_click_uses_locator_first_and_falls_back_to_dom_click():
    page = FakePage()
    driver, _ = make_driver(page)
    result = asyncio.run(driver.click(3))
    assert result == {"ok": True}
    assert page.locator_specs == ['[data-bz-id="3"]']
    assert page.dom_clicks == []

    fallback = FakePage()
    fallback.locator_click_error = RuntimeError("intercepted")
    driver, _ = make_driver(fallback)
    result = asyncio.run(driver.click(4))
    assert result == {"ok": True}
    assert fallback.dom_clicks == [(4,)]

    failed = FakePage()
    failed.locator_click_error = RuntimeError("intercepted")
    failed.dom_click_result = False
    driver, _ = make_driver(failed)
    result = asyncio.run(driver.click(5))
    assert result["ok"] is False
    assert "intercepted" in result["error"]


def test_click_returns_error_without_a_page():
    driver, _ = make_driver(pages=[])
    assert asyncio.run(driver.click(0)) == {"ok": False, "error": "no page"}


def test_click_and_type_reject_invalid_or_negative_element_ids():
    page = FakePage()
    driver, _ = make_driver(page)
    for bad in ("nope", None, 1.5, -1, "-2"):
        assert asyncio.run(driver.click(bad)) == {
            "ok": False,
            "error": "invalid element id",
        }
        assert asyncio.run(driver.type_text(bad, "x", False)) == {
            "ok": False,
            "error": "invalid element id",
        }
    assert page.locator_specs == []
    assert page.keyboard.typed == []


def test_click_dom_fallback_skips_disabled_controls():
    page = FakePage()
    page.locator_click_error = RuntimeError("intercepted")
    page.dom_click_result = False
    driver, _ = make_driver(page)
    result = asyncio.run(driver.click(7))
    assert result["ok"] is False
    fallback_script = page.scripts[-1][0]
    assert "e.disabled" in fallback_script
    assert "aria-disabled" in fallback_script
    assert "getComputedStyle(e)" in fallback_script
    assert "getBoundingClientRect()" in fallback_script
    assert "e.click()" in fallback_script


def test_type_text_clears_fills_types_and_optionally_submits():
    page = FakePage()
    driver, _ = make_driver(page)
    result = asyncio.run(driver.type_text(2, "hello world", False))
    assert result == {"ok": True}
    assert page.keyboard.typed == [("hello world", 10)]
    assert page.keyboard.pressed == []
    assert page.locator_specs == ['[data-bz-id="2"]']
    locator = page.locator_specs
    assert locator == ['[data-bz-id="2"]']

    submit_page = FakePage()
    driver, _ = make_driver(submit_page)
    result = asyncio.run(driver.type_text(2, "hello", True))
    assert result == {"ok": True}
    assert submit_page.keyboard.typed == [("hello", 10)]
    assert submit_page.keyboard.pressed == ["Enter"]

    failed = FakePage()
    failed.locator_click_error = RuntimeError("hidden")
    driver, _ = make_driver(failed)
    result = asyncio.run(driver.type_text(2, "hello", False))
    assert result["ok"] is False
    assert "hidden" in result["error"]

    driver, _ = make_driver(pages=[])
    assert asyncio.run(driver.type_text(0, "x", False)) == {"ok": False, "error": "no page"}


def test_search_delegates_and_back_scroll_new_tab_and_sleep():
    page = FakePage()
    driver, calls = make_driver(page)
    result = asyncio.run(driver.search("browzy"))
    assert result == {"ok": True, "results": ["browzy"]}
    assert calls["search"] == [(page, "browzy")]

    driver, _ = make_driver(pages=[])
    assert asyncio.run(driver.search("x")) == {"ok": False, "reason": "no page"}

    page = FakePage()
    driver, calls = make_driver(page)
    asyncio.run(driver.back())
    assert page.go_back_calls == 1
    page.go_back_error = RuntimeError("cannot go back")
    asyncio.run(driver.back())
    assert page.go_back_calls == 2

    asyncio.run(driver.scroll("up"))
    asyncio.run(driver.scroll("down"))
    assert page.mouse.wheels == [(0, -700), (0, 700)]

    asyncio.run(driver.new_tab())
    assert calls["new_tab"] == 1
    assert asyncio.run(driver.sleep(0)) is None


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"FAIL {name}: {exc!r}")
    sys.exit(1 if failed else 0)
