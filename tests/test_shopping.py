"""Offline tests for deterministic price comparison and product filtering.

Run from the project root:
    python tests/test_shopping.py
or with pytest:
    python -m pytest tests/test_shopping.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browzy.backend.shopping import (  # noqa: E402
    display_name,
    extract_and_sort_products,
    format_results,
    is_listing_usable,
    matches_query,
    parse_price,
    search_url,
)


def test_parse_price_handles_currency_and_grouping():
    assert parse_price("\u20b91,29,999") == 129999
    assert parse_price("\u20b91,299.00") == 1299
    assert parse_price("$1,299.00") == 1299
    assert parse_price("\u20ac1.299,00") == 1299
    assert parse_price("1,29,999") == 129999


def test_parse_price_ignores_discount_and_emi_figures():
    assert parse_price("\u20b969,999 \u20b979,999 12% off") == 69999
    assert parse_price("\u20b91,499/month") is None
    assert parse_price("\u20b91,999 (\u20b91,499)") == 1499


def test_parse_price_keeps_a_discounted_price_when_it_is_the_only_one():
    assert parse_price("\u20b91,499 11% off") == 1499
    assert parse_price("\u20b91,499 (11% off)") == 1499
    # With a second, undiscounted price the first one still wins.
    assert parse_price("\u20b969,999 \u20b979,999 12% off") == 69999


def test_parse_price_sees_currency_words_in_any_case_as_boundaries():
    # The trailing discount belongs to the second price; the first must win.
    assert parse_price("\u20b979,999 INR 69,999 12% off") == 79999
    assert parse_price("Rs 79,999 Rs 69,999 12% off") == 79999
    assert parse_price("\u20b961,999 inr 79,999 save 15%") == 61999


def test_parse_price_rejects_empty_and_tiny_values():
    assert parse_price(None) is None
    assert parse_price("") is None
    assert parse_price("free") is None
    assert parse_price("19 product ratings") is None


def test_parse_price_ignores_large_rating_and_review_counts():
    assert parse_price("4.5 out of 5 stars 1,234 product ratings") is None
    assert parse_price("1,234 reviews") is None
    # A plain numeric price without a currency symbol still parses.
    assert parse_price("1,299") == 1299


def test_matches_query_requires_the_requested_model():
    assert matches_query("Apple iPhone 15 (128 GB)", "iPhone 15")
    assert not matches_query("Samsung Galaxy S24", "iPhone 15")
    assert not matches_query("iPhone 15 Pro Max", "iPhone 15 Pro")
    assert not matches_query("iPhone 15", "iPhone 15 Pro")
    assert matches_query("Samsung Galaxy S24 Ultra", "S24 Ultra")
    assert not matches_query("Samsung Galaxy S24", "S24 Ultra")
    assert not matches_query("iPhone 17e 15.40 cm Display", "iPhone 15")
    assert matches_query("Anything", "")


def test_matches_query_uses_token_boundaries_and_normalizes_storage():
    # "one" must not match "iPhone" just because it is a substring.
    assert not matches_query("Apple iPhone 15", "one")
    assert matches_query("Apple One subscription", "one")
    assert not matches_query("Boating gear", "boat")
    assert matches_query("Apple iPhone 15 (128 GB)", "iPhone 15 128GB")
    assert not matches_query("Apple iPhone 15 (128 GB)", "iPhone 15 256GB")


def test_is_listing_usable_blocks_accessories_and_condition_terms():
    assert is_listing_usable("Apple iPhone 15", "iPhone 15")
    assert not is_listing_usable("iPhone 15 Silicone Case", "iPhone 15")
    assert not is_listing_usable("iPhone 15 Screen Protector", "iPhone 15")
    assert is_listing_usable("iPhone 15 Case", "iPhone 15 case")
    assert not is_listing_usable("Used iPhone 15", "iPhone 15")
    assert is_listing_usable("Used iPhone 15", "used iPhone 15")


def test_extract_and_sort_products_sorts_and_filters():
    cards = [
        {
            "title": "Apple iPhone 15 128 GB",
            "raw_price": "\u20b969,999",
            "url": "https://shop.example/iphone-15-a",
            "source": "Shop",
        },
        {
            "title": "Apple iPhone 15 128 GB",
            "raw_price": "\u20b961,999",
            "url": "https://shop.example/iphone-15-b",
        },
        {
            "title": "Apple iPhone 15 128 GB",
            "raw_price": "\u20b961,999",
            "url": "https://shop.example/iphone-15-b",
        },
        {
            "title": "Samsung Galaxy S24",
            "raw_price": "\u20b959,999",
            "url": "https://shop.example/s24",
        },
        {
            "title": "iPhone 15 Screen Protector",
            "raw_price": "\u20b9199",
            "url": "https://shop.example/protector",
        },
        {
            "title": "No link iPhone 15",
            "raw_price": "\u20b950,000",
            "url": "javascript:void(0)",
        },
    ]
    items = extract_and_sort_products(cards, query="iPhone 15")
    assert [item["price"] for item in items] == [61999, 69999]
    assert items[0]["title"] == "Apple iPhone 15 128 GB"

    capped = extract_and_sort_products(cards, query="iPhone 15", filters={"max_price": 65000})
    assert [item["price"] for item in capped] == [61999]

    floored = extract_and_sort_products(cards, query="iPhone 15", filters={"min_price": 65000})
    assert [item["price"] for item in floored] == [69999]


def test_extract_and_sort_products_applies_spec_filters_and_cleans_titles():
    cards = [
        {
            "title": "Sponsored Ad - Apple iPhone 15 128 GB",
            "raw_price": "\u20b969,999",
            "url": "https://shop.example/128gb",
            "text": "8 GB RAM 128 GB Storage",
        },
        {
            "title": "Apple iPhone 15 256 GB",
            "raw_price": "\u20b979,999",
            "url": "https://shop.example/256gb",
            "text": "8 GB RAM 256 GB Storage",
        },
    ]
    items = extract_and_sort_products(
        cards,
        query="iPhone 15",
        filters={"ram_gb": 8, "storage_gb": 128},
    )
    assert len(items) == 1
    assert items[0]["title"] == "Apple iPhone 15 128 GB"
    assert items[0]["url"] == "https://shop.example/128gb"


def test_search_url_and_display_name():
    assert search_url("flipkart", "iphone 15") == "https://www.flipkart.com/search?q=iphone+15"
    assert search_url("", "iphone 15").startswith("https://www.google.com/search?tbm=shop")
    assert search_url("shop.example.com", "iphone 15") == "https://shop.example.com/search?q=iphone+15"
    assert "not+a+domain+iphone+15" in search_url("not a domain", "iphone 15")
    assert display_name("flipkart") == "Flipkart"
    assert display_name("") == "Google Shopping"
    assert display_name("unknown") == "unknown"


def test_format_results_renders_prices_and_empty_state():
    rendered = format_results(
        [
            {
                "title": "Apple iPhone 15",
                "price": 61999.0,
                "formatted_price": "\u20b961,999",
                "url": "https://shop.example/iphone",
                "source": "Shop",
            }
        ],
        "iPhone 15",
        "flipkart",
        12,
        "https://www.flipkart.com/search?q=iphone+15",
    )
    assert "Cheapest 1" in rendered
    assert "[Apple iPhone 15 (Shop)](https://shop.example/iphone) \u2014 \u20b961,999" in rendered
    assert "12 listings scanned" in rendered

    empty = format_results([], "iPhone 15", "flipkart", 0, "https://www.flipkart.com/search?q=iphone+15")
    assert "couldn't read any prices" in empty
    assert "https://www.flipkart.com/search?q=iphone+15" in empty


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
