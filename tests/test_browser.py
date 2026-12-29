"""Offline tests for compact page observation and semantic control clicks.

Run from the project root:
    python tests/test_browser.py
or with pytest:
    python -m pytest tests/test_browser.py -q
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browzy.backend import browser_interactions, browser_observation  # noqa: E402


class FakePage:
    def __init__(self, evaluate_result=None, evaluate_error=None, controls=None):
        self.evaluate_result = evaluate_result
        self.evaluate_error = evaluate_error
        self.controls = controls or []
        self.url = "https://example.com/page"
        self.clicks = []
        self.evaluated_scripts = []
        self.title_error = None

    async def evaluate(self, script):
        self.evaluated_scripts.append(script)
        if self.evaluate_error is not None:
            raise self.evaluate_error
        return self.evaluate_result

    async def title(self):
        if self.title_error is not None:
            raise self.title_error
        return "Example Title"

    def _matching(self, predicate):
        return FakeCollection(
            FakeLocator(self, control) for control in self.controls if predicate(control)
        )

    def get_by_role(self, role, name=None):
        return self._matching(
            lambda control: control["role"] == role
            and name is not None
            and bool(name.search(control["text"]))
        )

    def get_by_text(self, pattern):
        return self._matching(lambda control: bool(pattern.search(control["text"])))

    def get_by_label(self, pattern):
        return self._matching(lambda control: bool(pattern.search(control.get("label", ""))))


class FakeCollection:
    def __init__(self, locators):
        self._locators = list(locators)

    async def count(self):
        return len(self._locators)

    def nth(self, index):
        return self._locators[index]


class FakeLocator:
    def __init__(self, page, control):
        self.page = page
        self.control = control
        self.scrolled = False

    async def is_visible(self):
        return self.control.get("visible", True)

    async def is_enabled(self):
        if self.control.get("check_error"):
            raise RuntimeError("detached")
        return self.control.get("enabled", True)

    async def scroll_into_view_if_needed(self):
        self.scrolled = True

    async def click(self, timeout=None):
        if self.control.get("click_error"):
            raise RuntimeError(self.control["click_error"])
        self.page.clicks.append(self.control["text"])
        if self.control.get("on_click"):
            self.control["on_click"](self.page)


def test_observe_page_clips_elements_and_text_and_hashes_signature():
    page = FakePage(
        evaluate_result={
            "url": "https://example.com",
            "title": "Example",
            "elements": [{"role": "button", "name": f"b{i}"} for i in range(5)],
            "text": "x" * 500,
            "media": {"present": True, "paused": False, "current_time": 12.5, "ended": False},
            "signature": "abc",
        }
    )
    result = asyncio.run(browser_observation.observe_page(page, max_chars=250, max_elements=2))
    assert result["ok"] is True
    assert result["url"] == "https://example.com"
    assert result["title"] == "Example"
    assert len(result["elements"]) == 2
    assert result["count"] == 5
    assert len(result["text"]) == 250
    assert result["media"]["current_time"] == 12.5
    assert result["fingerprint"] == hashlib.sha1(b"abc").hexdigest()[:16]

    payload = browser_observation.observation_payload(result)
    assert payload["url"] == "https://example.com"
    assert payload["fingerprint"] == result["fingerprint"]
    assert "ok" not in payload


def test_observe_page_clamps_limits_to_safe_bounds():
    page = FakePage(
        evaluate_result={
            "url": "https://example.com",
            "title": "",
            "elements": [{"role": "link", "name": f"l{i}"} for i in range(100)],
            "text": "y" * 7000,
            "media": None,
            "signature": "",
        }
    )
    result = asyncio.run(browser_observation.observe_page(page, max_chars=99999, max_elements=999))
    assert len(result["elements"]) == 80
    assert len(result["text"]) == 6000

    tiny = asyncio.run(browser_observation.observe_page(page, max_chars=1, max_elements=-5))
    assert tiny["elements"] == []
    assert len(tiny["text"]) == 200


def test_observe_page_returns_ok_false_when_evaluate_fails():
    page = FakePage(evaluate_error=RuntimeError("page crashed"))
    result = asyncio.run(browser_observation.observe_page(page))
    assert result["ok"] is False
    assert "page crashed" in result["error"]


def test_fingerprint_script_covers_contenteditable_and_hidden_controls():
    script = browser_observation._FINGERPRINT_JS
    assert '[contenteditable="true"]' in script
    assert "[contenteditable=\"true\"]" in browser_observation._OBSERVE_JS
    assert "style.visibility === 'hidden'" in script
    assert "style.display === 'none'" in script
    assert "style.opacity === '0'" in script


def test_observe_page_rejects_non_dict_and_non_list_payloads():
    for payload in (None, [], "text"):
        result = asyncio.run(browser_observation.observe_page(FakePage(evaluate_result=payload)))
        assert result["ok"] is False
        assert "unexpected result" in result["error"]

    page = FakePage(
        evaluate_result={
            "url": "https://example.com",
            "elements": "not-a-list",
            "text": 123,
            "signature": None,
        }
    )
    result = asyncio.run(browser_observation.observe_page(page))
    assert result["ok"] is True
    assert result["elements"] == []
    assert result["count"] == 0
    assert result["text"] == "123"


def test_observe_page_tolerates_invalid_limit_types():
    page = FakePage(
        evaluate_result={
            "url": "https://example.com",
            "elements": [{"role": "button", "name": f"b{i}"} for i in range(5)],
            "text": "z" * 300,
            "signature": "sig",
        }
    )
    result = asyncio.run(
        browser_observation.observe_page(page, max_chars="nope", max_elements=None)
    )
    assert len(result["elements"]) == 5
    assert len(result["text"]) == 300

    strict = asyncio.run(
        browser_observation.observe_page(page, max_chars="500", max_elements="2")
    )
    assert len(strict["elements"]) == 2
    assert len(strict["text"]) == 300


def test_page_fingerprint_hashes_and_handles_errors():
    page = FakePage(evaluate_result="raw-state")
    expected = hashlib.sha1(b"raw-state").hexdigest()[:16]
    assert asyncio.run(browser_observation.page_fingerprint(page)) == expected
    assert browser_observation.page_fingerprint is not None
    broken = FakePage(evaluate_error=RuntimeError("gone"))
    assert asyncio.run(browser_observation.page_fingerprint(broken)) == ""


def _controls():
    return [
        {"role": "button", "text": "Start meeting", "visible": True, "enabled": True},
        {"role": "button", "text": "Hidden action", "visible": False, "enabled": True},
        {"role": "button", "text": "Disabled action", "visible": True, "enabled": False},
        {"role": "button", "text": "Detached action", "visible": True, "check_error": True},
        {"role": "button", "text": "Broken click", "click_error": "intercepted"},
        {"role": "link", "text": "Start meeting", "visible": True, "enabled": True},
    ]


def test_click_visible_control_prefers_exact_role_match_and_reports_state():
    page = FakePage(
        evaluate_result="Start meeting\nWelcome to the call",
        controls=_controls(),
    )
    result = asyncio.run(browser_interactions.click_visible_control(page, "  Start meeting! "))
    assert result["ok"] is True
    assert result["text"] == "Start meeting"
    assert result["url"] == "https://example.com/page"
    assert result["title"] == "Example Title"
    assert result["page_state"] == "Start meeting\nWelcome to the call"
    assert page.clicks == ["Start meeting"]


def test_click_visible_control_skips_unusable_candidates():
    page = FakePage(evaluate_result="ok", controls=_controls())
    result = asyncio.run(browser_interactions.click_visible_control(page, "Hidden action"))
    assert result["ok"] is False
    assert "Hidden action" in result["error"]
    assert page.clicks == []

    disabled = asyncio.run(browser_interactions.click_visible_control(page, "Disabled action"))
    assert disabled["ok"] is False
    assert page.clicks == []

    failed = asyncio.run(browser_interactions.click_visible_control(page, "Broken click"))
    assert failed["ok"] is False
    assert page.clicks == []


def test_click_visible_control_reports_success_even_if_post_click_read_fails():
    page = FakePage(
        evaluate_result="ok",
        controls=[
            {
                "role": "button",
                "text": "Submit",
                "visible": True,
                "enabled": True,
                "on_click": lambda p: setattr(
                    p, "evaluate_error", RuntimeError("Execution context was destroyed")
                ),
            },
            {"role": "button", "text": "Submit", "visible": True, "enabled": True},
        ],
    )
    page.title_error = RuntimeError("navigation in progress")
    result = asyncio.run(browser_interactions.click_visible_control(page, "Submit"))
    assert result["ok"] is True
    assert result["title"] == ""
    assert result["page_state"] == ""
    assert result["url"] == "https://example.com/page"
    assert page.clicks == ["Submit"]


def test_click_visible_control_rejects_empty_and_overlong_targets():
    page = FakePage(evaluate_result="")
    empty = asyncio.run(browser_interactions.click_visible_control(page, " ... "))
    assert empty["ok"] is False
    assert "Tell me which control" in empty["error"]

    too_long = asyncio.run(browser_interactions.click_visible_control(page, "x" * 81))
    assert too_long["ok"] is False
    assert "not a usable control name" in too_long["error"]

    for value in (None, 0, []):
        result = asyncio.run(browser_interactions.click_visible_control(page, value))
        assert result["ok"] is False
        assert "Tell me which control" in result["error"]

    numeric = asyncio.run(browser_interactions.click_visible_control(page, 42))
    assert numeric["ok"] is False
    assert "42" in numeric["error"]
    assert page.clicks == []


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
