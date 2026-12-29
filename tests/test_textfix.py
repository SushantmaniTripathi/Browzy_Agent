"""Offline tests for conservative spelling repair (no browser, no model).

Run from the project root:
    python tests/test_textfix.py
or with pytest:
    python -m pytest tests/test_textfix.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browzy.backend.textfix import normalize_typos  # noqa: E402


def test_command_and_site_typos_are_repaired():
    fixed, notes = normalize_typos("opne yotube and play lofi")
    assert fixed == "open youtube and play lofi"
    assert ("opne", "open") in notes
    assert ("yotube", "youtube") in notes


def test_travel_itinerary_typos_are_repaired():
    fixed, notes = normalize_typos(
        "chepest flgiht from mubmai to hyd on 24 novembar"
    )
    assert "cheapest" in fixed and "flight" in fixed
    assert "Mumbai" in fixed and "November" in fixed
    assert ("mubmai", "Mumbai") in notes
    assert ("novembar", "November") in notes


def test_destination_city_and_month_are_repaired():
    fixed, _ = normalize_typos(
        "find me a cheep flight from dehli to bengaluru on 3 febuary"
    )
    assert "cheap" in fixed
    assert "Delhi" in fixed
    assert "February" in fixed


def test_search_query_is_never_rewritten():
    # "kendrick lamar" is not control vocabulary: leave it exactly as typed.
    fixed, notes = normalize_typos("play kendrick lamar")
    assert fixed == "play kendrick lamar"
    assert notes == []


def test_urls_and_emails_are_protected():
    text = "open https://exmple.com/yotube and search cats"
    fixed, notes = normalize_typos(text)
    assert fixed == text
    assert notes == []


def test_already_correct_text_is_unchanged():
    text = "open youtube and play lofi"
    fixed, notes = normalize_typos(text)
    assert fixed == text
    assert notes == []


def test_sentence_case_and_all_caps_are_preserved():
    fixed, _ = normalize_typos("Opne yotube and play lofi")
    assert fixed == "Open youtube and play lofi"

    fixed, notes = normalize_typos("OPNE YOTUBE")
    assert fixed == "OPEN YOUTUBE"
    assert ("OPNE", "OPEN") in notes
    assert ("YOTUBE", "YOUTUBE") in notes

    fixed, _ = normalize_typos("Open Yotube")
    assert fixed == "Open Youtube"


def test_departure_arrival_and_itinerary_typos_are_repaired():
    fixed, notes = normalize_typos(
        "flgiht from dehli to mumbai with depature and itinerrary on 24 novembar"
    )
    assert "departure" in fixed
    assert "itinerary" in fixed
    assert ("depature", "departure") in notes
    assert ("itinerrary", "itinerary") in notes

    fixed, _ = normalize_typos("cheapest airfar from delhi to mumbai next friday")
    assert "airfare" in fixed


def test_command_after_a_polite_prefix_is_repaired():
    assert normalize_typos("please opne yotube")[0] == "please open youtube"
    assert normalize_typos("pls opne yotube")[0] == "pls open youtube"
    # The polite word itself must never be rewritten into a command.
    assert normalize_typos("hey yotube")[0] == "hey youtube"


def test_unknown_site_name_is_not_guessed():
    fixed, notes = normalize_typos("open mycompanyportal and search leave")
    assert fixed == "open mycompanyportal and search leave"
    assert notes == []


def test_equidistant_candidates_pick_the_same_word_every_time():
    from browzy.backend.textfix import _nearest

    # "aac" is one edit from both "aaa" and "aab". Set iteration order is
    # randomised per process, so the tie-break must be explicit.
    assert _nearest("aac", {"aab", "aaa"}, 1) == "aaa"
    assert _nearest("aac", {"aaa", "aab"}, 1) == "aaa"


def test_blank_and_whitespace_input_are_returned_unchanged():
    for value in ("", "   ", "\n\t"):
        assert normalize_typos(value) == (value, [])


def test_email_and_url_domains_are_never_rewritten():
    text = "send the form to hr@yotube.com and open https://yotube.com/x"
    fixed, notes = normalize_typos(text)
    assert fixed == text
    assert notes == []


def test_correction_notes_follow_text_order_without_duplicates():
    fixed, notes = normalize_typos("opne yotube and play lofi")
    assert fixed == "open youtube and play lofi"
    assert notes == [("opne", "open"), ("yotube", "youtube")]


def test_router_and_parser_accept_typos():
    from browzy.backend.backend import classify_intent, parse_instruction

    assert classify_intent("opne yotube and play lofi") == "browser"
    plan = parse_instruction("chepest flgiht from mubmai to hyd on 24 novembar")
    assert plan is not None
    assert plan["action"] == "travel"
    assert plan["origin"] == "Mumbai"
    assert plan["travel_date"].endswith("-11-24")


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
