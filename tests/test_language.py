"""Offline tests for multilingual command normalization.

Run from the project root:
    python tests/test_language.py
or with pytest:
    python -m pytest tests/test_language.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browzy.backend.language import (  # noqa: E402
    detect_language,
    language_label,
    normalize_command,
)


def test_hinglish_play_with_platform():
    assert normalize_command("youtube pe lofi chalao") == "play lofi on youtube"


def test_devanagari_play_keeps_query_script():
    assert (
        normalize_command(
            "\u092f\u0942\u091f\u094d\u092f\u0942\u092c \u092a\u0930 \u0932\u094b\u092b\u0940 \u091a\u0932\u093e\u0913"
        )
        == "play \u0932\u094b\u092b\u0940 on youtube"
    )


def test_hinglish_price_comparison():
    assert (
        normalize_command("flipkart pe iphone ki kimat")
        == "compare prices for iphone on flipkart"
    )
    assert (
        normalize_command("flipkart pe iphone kitne ka hai")
        == "compare prices for iphone on flipkart"
    )


def test_explicit_search_verb_wins_over_price_words_in_the_query():
    assert (
        normalize_command("google pe cost of living search karo")
        == "search cost of living on google"
    )
    assert (
        normalize_command("youtube pe rate my playlist chalao")
        == "play rate my playlist on youtube"
    )


def test_price_question_without_a_verb_is_still_a_comparison():
    assert (
        normalize_command("flipkart pe iphone ka daam")
        == "compare prices for iphone on flipkart"
    )
    assert (
        normalize_command("flipkart pe iphone kitna ka hai")
        == "compare prices for iphone on flipkart"
    )


def test_additional_hinglish_play_and_search_words():
    assert (
        normalize_command("youtube pe arijit singh bajvao")
        == "play arijit singh on youtube"
    )
    assert normalize_command("youtube pe lofi sunao") == "play lofi on youtube"
    assert normalize_command("google pe news dikhao") == "search news on google"
    assert normalize_command("youtube pe lofi dikhado") == "search lofi on youtube"


def test_polite_shorthand_and_open_variants():
    assert (
        normalize_command("youtube pe lofi chala do pls")
        == "play lofi on youtube"
    )
    assert normalize_command("amazon open karo") == "open amazon"
    assert normalize_command("amazon kholna") == "open amazon"


def test_play_without_a_specific_query_keeps_playback_intent():
    assert normalize_command("youtube kholo aur gaana chalao") == "play music on youtube"
    assert normalize_command("spotify pe music chalao") == "play music on spotify"
    assert normalize_command("gaana chalao") == "play music on youtube"


def test_devanagari_fill_form():
    assert (
        normalize_command("\u092e\u093e\u091d\u093e \u092b\u0949\u0930\u094d\u092e \u092d\u0930\u093e\u092f\u091a\u093e \u0906\u0939\u0947")
        == "fill this form with my details"
    )


def test_marathi_search_preserves_query_script():
    assert (
        normalize_command("\u0917\u0942\u0917\u0932 \u0935\u0930 \u0939\u0935\u093e\u092e\u093e\u0928 \u0936\u094b\u0927\u093e")
        == "search \u0939\u0935\u093e\u092e\u093e\u0928 on google"
    )


def test_plain_english_is_untouched():
    text = "please open youtube and search lofi"
    assert normalize_command(text) == text


def test_empty_and_whitespace_input_are_untouched():
    assert normalize_command("") == ""
    assert normalize_command("   ") == "   "


def test_detect_language_labels():
    assert detect_language("please open youtube") == "en-IN"
    assert detect_language("youtube pe lofi chalao") == "hi-IN+en-IN"
    assert detect_language("\u092e\u093e\u091d\u093e \u092b\u0949\u0930\u094d\u092e \u092d\u0930\u093e\u092f\u091a\u093e \u0906\u0939\u0947") == "mr-IN"
    assert detect_language("\u092f\u0942\u091f\u094d\u092f\u0942\u092c \u092a\u0930 \u0935\u0940\u0921\u093f\u092f\u094b \u091a\u0932\u093e\u0913") == "hi-IN"
    assert detect_language("\u092f\u0942\u091f\u094d\u092f\u0942\u092c \u092a\u0930 lofi \u091a\u0932\u093e\u0913") == "hi-IN+en-IN"
    assert detect_language("\u092e\u093e\u091d\u093e \u092b\u0949\u0930\u094d\u092e bhar") == "mr-IN+en-IN"


def test_language_label_formatting():
    assert language_label("hi-IN+en-IN") == "Hindi + English"
    assert language_label("mr-IN") == "Marathi"
    assert language_label("") == ""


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
