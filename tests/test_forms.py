"""Offline tests for form field matching, vault merging and safety guards.

Run from the project root:
    python tests/test_forms.py
or with pytest:
    python -m pytest tests/test_forms.py -q
"""

from __future__ import annotations

import asyncio
import re
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browzy.backend import forms  # noqa: E402


@contextmanager
def temp_profile():
    original = forms.PROFILE_PATH
    with tempfile.TemporaryDirectory() as tmp:
        forms.PROFILE_PATH = Path(tmp) / "profile.json"
        try:
            yield forms.PROFILE_PATH
        finally:
            forms.PROFILE_PATH = original


def field(**kwargs: Any) -> Dict[str, Any]:
    base = {"label": "", "name": "", "id": "", "placeholder": "", "autocomplete": ""}
    base.update(kwargs)
    return base


class FakeLocator:
    def __init__(self, frame, idx: int):
        self.frame = frame
        self.idx = idx

    @property
    def first(self):
        return self

    async def scroll_into_view_if_needed(self, timeout=None):
        return None

    async def fill(self, value, timeout=None):
        self.frame.values[self.idx] = value

    async def input_value(self):
        return self.frame.values.get(self.idx, "")


class FakeFrame:
    def __init__(self, fields: List[Dict[str, Any]], url: str):
        self.fields = fields
        self.url = url
        self.values = {f["idx"]: f.get("value", "") for f in fields}

    def is_detached(self):
        return False

    async def evaluate(self, script):
        return [
            dict(f, value=self.values.get(f["idx"], f.get("value", "")))
            for f in self.fields
        ]

    def locator(self, selector: str):
        match = re.search(r'data-browzy-field="(\d+)"', selector)
        idx = int(match.group(1)) if match else 0
        return FakeLocator(self, idx)


class FakePage:
    def __init__(self, fields: List[Dict[str, Any]], url: str = "https://example.com/apply"):
        self.url = url
        self.frames = [FakeFrame(fields, url)]


def email_fields() -> List[Dict[str, Any]]:
    return [
        {
            "idx": 0,
            "tag": "input",
            "type": "text",
            "id": "",
            "name": "email",
            "placeholder": "",
            "ariaLabel": "",
            "autocomplete": "email",
            "label": "Email address",
            "value": "",
            "options": [],
        }
    ]


def test_autofill_respects_explicit_empty_profile():
    with temp_profile():
        forms.save_profile({"email": "saved@example.com"})
        empty_page = FakePage(email_fields())
        result = asyncio.run(forms.autofill(empty_page, profile={}))
        assert result["filled"] == 0
        assert empty_page.frames[0].values[0] == ""

        explicit_page = FakePage(email_fields())
        result = asyncio.run(
            forms.autofill(explicit_page, profile={"email": "explicit@example.com"})
        )
        assert result["filled"] == 1
        assert explicit_page.frames[0].values[0] == "explicit@example.com"


def test_normalize_tokens_and_candidate_strings():
    assert forms.normalize_string("Full Name") == "fullname"
    assert forms.normalize_string("  E-mail: a@b.c ") == "emailabc"
    assert forms.normalize_string("") == ""
    assert forms._tokens("Aadhaar Number / ID") == ["aadhaar", "number", "id"]

    strings = forms.candidate_strings(
        {"id": "fname", "name": "first", "placeholder": "Your first name",
         "ariaLabel": "First name", "label": "First name", "autocomplete": "given-name"}
    )
    assert strings[0] == "fname"
    assert "given name" in strings


def test_match_field_key_resolves_common_labels():
    assert forms.match_field_key(field(label="Email"), forms.SCHEMA_KEYS) == "email"
    assert forms.match_field_key(field(label="Email address"), forms.SCHEMA_KEYS) == "email"
    assert forms.match_field_key(field(label="First name"), forms.SCHEMA_KEYS) == "first_name"
    assert forms.match_field_key(field(label="Surname"), forms.SCHEMA_KEYS) == "last_name"
    assert forms.match_field_key(field(label="Full name"), forms.SCHEMA_KEYS) == "full_name"
    assert forms.match_field_key(field(label="Company name"), forms.SCHEMA_KEYS) == "company"
    assert forms.match_field_key(field(label="ZIP code"), forms.SCHEMA_KEYS) == "pincode"
    assert forms.match_field_key(field(label="Address line 2"), forms.SCHEMA_KEYS) == "address_line2"
    assert forms.match_field_key(field(label="Date of birth"), forms.SCHEMA_KEYS) == "dob"
    assert forms.match_field_key(field(label="Mobile number"), forms.SCHEMA_KEYS) == "phone"


def test_match_field_key_uses_autocomplete_and_available_keys():
    meta = field(id="x", autocomplete="given-name")
    assert forms.match_field_key(meta, forms.SCHEMA_KEYS) == "first_name"
    assert forms.match_field_key(field(label="Email"), ["phone"]) is None
    assert forms.match_field_key(field(label="Search by email"), forms.SCHEMA_KEYS) is None
    assert forms.match_field_key(field(label="Something unrelated"), forms.SCHEMA_KEYS) is None


def test_save_profile_is_atomic_and_keeps_old_vault_on_failure():
    with temp_profile() as profile_path:
        forms.save_profile({"email": "first@example.com"})
        assert [p.name for p in profile_path.parent.iterdir()] == ["profile.json"]

        from unittest import mock

        with mock.patch.object(forms.os, "replace", side_effect=OSError("boom")):
            forms.save_profile({"email": "second@example.com"})
        assert forms.load_profile() == {"email": "first@example.com"}
        assert [p.name for p in profile_path.parent.iterdir()] == ["profile.json"]


def test_autofill_with_explicit_profile_does_not_overwrite_saved_vault():
    with temp_profile():
        forms.save_profile({"email": "saved@example.com"})
        page = FakePage(email_fields())
        result = asyncio.run(
            forms.autofill(page, profile={"email": "explicit@example.com"})
        )
        assert result["filled"] == 1
        assert result["learned"] == 0
        assert forms.load_profile() == {"email": "saved@example.com"}


def test_blocked_field_is_not_matched_even_with_autocomplete():
    meta = field(label="Search by email", autocomplete="email")
    assert forms.is_blocked(meta)
    assert forms.match_field_key(meta, forms.SCHEMA_KEYS) is None

    coupon = field(label="Apply coupon", autocomplete="given-name")
    assert forms.match_field_key(coupon, forms.SCHEMA_KEYS) is None


def test_is_blocked_protects_sensitive_and_ephemeral_fields():
    blocked_labels = [
        "Search products",
        "Coupon code",
        "Apply promo",
        "Enter OTP",
        "Password",
        "Card number",
        "CVV",
        "Newsletter signup",
        "Meeting code",
        "Enter a code or link",
        "Join link",
        "Gift message",
        "Quantity",
    ]
    for label in blocked_labels:
        assert forms.is_blocked(field(label=label)), label

    allowed_labels = [
        "Email address",
        "Mobile number",
        "Home address",
        "Full name",
        "PIN code",
        "Company",
    ]
    for label in allowed_labels:
        assert not forms.is_blocked(field(label=label)), label


def test_pick_option_matches_exact_then_normalized_then_substring():
    options = ["Female", "Male"]
    assert forms.pick_option(options, "Male") == "Male"
    assert forms.pick_option(["Nonbinary"], "non-binary") == "Nonbinary"
    assert forms.pick_option(["New Delhi"], "delhi") == "New Delhi"
    assert forms.pick_option(["A", "B"], "C") is None
    assert forms.pick_option([], "A") is None
    assert forms.pick_option(["A"], "") is None


def test_plausible_model_label_rejects_unsafe_labels():
    assert forms._plausible_model_label("Email Address")
    assert forms._plausible_model_label("Postal code")
    assert forms._plausible_model_label("Aadhaar number")
    for label in (
        "Search box",
        "Meeting code",
        "Join link",
        "Enter a code or link",
        "Enter OTP",
        "Apply coupon",
        "Password",
        "Username",
        "One two three four five six seven eight nine",
    ):
        assert not forms._plausible_model_label(label), label


def test_merge_upload_keeps_readable_spacing_and_adds_new_fields():
    existing = {"full_name": "Aarav Sharma", "job_title": "Product Designer"}
    incoming = {"full_name": "Aarav Sharma", "job_title": "ProductDesigner", "city": "Mumbai"}
    merged = forms.merge_upload(existing, incoming)
    assert merged == {
        "full_name": "Aarav Sharma",
        "job_title": "Product Designer",
        "city": "Mumbai",
    }


def test_merge_upload_handles_fuller_and_shorter_names():
    existing = {
        "full_name": "Aarav Sharma",
        "first_name": "Aarav",
        "last_name": "Sharma",
    }
    fuller = {
        "full_name": "Aarav Kumar Sharma",
        "first_name": "Aarav",
        "middle_name": "Kumar",
        "last_name": "Sharma",
        "city": "Pune",
    }
    merged = forms.merge_upload(existing, fuller)
    assert merged["full_name"] == "Aarav Kumar Sharma"
    assert merged["middle_name"] == "Kumar"
    assert merged["city"] == "Pune"

    shorter = {
        "full_name": "Aarav Sharma",
        "first_name": "Aarav",
        "last_name": "Sharma",
        "phone": "+919876543210",
    }
    merged = forms.merge_upload(forms.merge_upload(existing, fuller), shorter)
    assert merged["full_name"] == "Aarav Kumar Sharma"
    assert merged["middle_name"] == "Kumar"
    assert merged["phone"] == "+919876543210"


def test_vault_roundtrip_and_legacy_demo_cleanup():
    with temp_profile() as profile_path:
        forms.save_profile(
            {"email": " user@example.com ", "phone": "", "city": "Pune"},
            sources=[{"file": "resume.pdf", "kind": "document", "fields": 2, "chars": 100}],
        )
        assert profile_path.is_file()
        assert forms.load_profile() == {"email": "user@example.com", "city": "Pune"}
        assert forms.load_sources()[0]["file"] == "resume.pdf"

        forms.save_profile(dict(forms._LEGACY_DEFAULT_PROFILE))
        assert forms.load_profile() == {}
        assert forms._is_legacy_demo({"first_name": "Aarav", "last_name": "Sharma"})
        assert not forms._is_legacy_demo({"first_name": "Aarav", "custom": "x"})

        profile_path.write_text("{broken json", encoding="utf-8")
        assert forms.load_profile() == {}
        assert forms.load_sources() == []


def test_reconcile_form_sources_keeps_only_current_form():
    document = {"file": "resume.pdf", "kind": "document", "fields": 2, "chars": 100}
    example_form = {"file": "form: example.com", "kind": "form", "fields": 3, "chars": 0}
    other_form = {"file": "form: other.com", "kind": "form", "fields": 1, "chars": 0}
    with temp_profile():
        forms.save_profile({"email": "user@example.com"}, sources=[document, example_form, other_form])
        kept = forms.reconcile_form_sources("https://example.com/apply", has_form=True)
        assert kept == [document, example_form]
        assert forms.load_sources() == [document, example_form]

        kept = forms.reconcile_form_sources("https://newsite.com/form", has_form=True)
        assert kept == [document]

        kept = forms.reconcile_form_sources("https://example.com/apply", has_form=False)
        assert kept == [document]
        assert forms.load_profile() == {"email": "user@example.com"}


def test_learn_key_uses_schema_match_then_slug():
    assert forms._slug_key("First Name") == "first_name"
    assert forms._slug_key("123") == ""
    assert forms._slug_key("") == ""
    assert forms._learn_key(field(label="Email Address"), forms.SCHEMA_KEYS) == "email"
    assert forms._learn_key(field(label="Message"), forms.SCHEMA_KEYS) == ""
    assert forms._learn_key(field(label="Favourite colour"), forms.SCHEMA_KEYS) == ""
    assert forms._learn_key(field(label="Roll Number"), forms.SCHEMA_KEYS) == "roll_number"
    assert forms._learn_key(field(label="Subject", tag="select"), forms.SCHEMA_KEYS) == ""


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
