"""Direct offline unit tests for ``app.tools._trade_price_helpers``."""

from __future__ import annotations

from collections import deque

from app.tools._trade_price_helpers import (
    CacheEntry,
    RuleTriple,
    ServerStateEntry,
    SummaryThresholds,
    _as_pair,
    _cheapest_entry,
    _collect_listing_stats,
    _extract_listing_price,
    _parse_one_triple,
    _parse_server_state_entry,
    as_str_dict,
    as_str_list,
    blocked_error_payload,
    empty_listings_result,
    extract_search_ids,
    fmt_amount,
    format_wait,
    fuzzy_refusal,
    http_error_payload,
    is_obj_dict,
    is_obj_list,
    is_obj_tuple,
    limited_payload,
    link_fields,
    merge_blocked_until,
    merge_cache,
    merge_checks,
    merge_rules,
    merge_sent,
    merge_server_state,
    no_filters_refusal,
    parse_env_flag,
    parse_rule_triple,
    parse_triples,
    refusal_detail_from_body,
    retry_after,
    serialize_rules,
    serialize_sent,
    serialize_server_state,
    state_unavailable_payload,
    summarize_listings_with,
    to_float,
    to_int,
    unexpected_response_payload,
    unknown_league_refusal,
    unresolved_refusal,
)

DEFAULT_THRESHOLDS: SummaryThresholds = {
    "cheapest_shown": 5,
    "min_confidence": 5,
    "main_currency_min_share": 0.6,
}


def _make_listing(
    amount: object,
    currency: object = "exalted",
    *,
    name: str = "Rage Gyre",
    type_line: str = "Iron Ring",
    base_type: str | None = None,
    indexed: str = "2026-12-17T10:00:00Z",
) -> dict[str, object]:
    item: dict[str, object] = {"name": name}
    if type_line:
        item["typeLine"] = type_line
    if base_type is not None:
        item["baseType"] = base_type
    return {
        "listing": {"price": {"amount": amount, "currency": currency}, "indexed": indexed},
        "item": item,
    }


def test_type_guards_and_shallow_conversions() -> None:
    assert is_obj_dict({"a": 1}) is True
    assert is_obj_dict(["a"]) is False
    assert is_obj_list([1, 2]) is True
    assert is_obj_list((1, 2)) is False
    assert is_obj_tuple((1, 2)) is True
    assert is_obj_tuple([1, 2]) is False
    assert as_str_dict({"a": 1, "b": "x"}) == {"a": 1, "b": "x"}
    assert as_str_dict({1: "x"}) is None
    assert as_str_dict("not-a-dict") is None
    assert as_str_list(["a", 1, "b", None]) == ["a", "b"]
    assert as_str_list("abc") == []


def test_to_float_and_to_int_scalars_strings_and_rejections() -> None:
    assert to_float(True) is None
    assert to_float(False) is None
    assert to_float(3) == 3.0
    assert to_float(2.5) == 2.5
    assert to_float("4.25") == 4.25
    assert to_float("nope") is None
    assert to_float(None) is None

    assert to_int(True) is None
    assert to_int(False) is None
    assert to_int(7) == 7
    assert to_int(7.9) == 7
    assert to_int("12") == 12
    assert to_int("12.5") is None
    assert to_int([]) is None


def test_parse_env_flag_strips_comments_and_quotes() -> None:
    text = (
        "OTHER=1\n"
        "# TRADE_PRICE_CHECK_ENABLED=true\n"
        'trade_price_check_enabled = "True" # inline comment\n'
    )
    assert parse_env_flag(text, "TRADE_PRICE_CHECK_ENABLED") == "True"
    assert parse_env_flag("NO_EQUALS_LINE\n", "TRADE_PRICE_CHECK_ENABLED") is None
    assert parse_env_flag("OTHER='yes'\n", "OTHER") == "yes"


def test_parse_triples_and_parse_rule_triple() -> None:
    assert _parse_one_triple(" 5 : 10 : 60 ") == (5, 10, 60)
    assert _parse_one_triple("5:10") is None
    assert _parse_one_triple("5:ten:60") is None
    assert parse_triples("5:10:60, bad, 15:60:300") == [(5, 10, 60), (15, 60, 300)]
    assert parse_triples(None) == []

    assert parse_rule_triple([5, 10.0, "60"]) == (5, 10, 60)
    assert parse_rule_triple([5, 10]) is None
    assert parse_rule_triple((5, 10, 60)) is None
    assert parse_rule_triple([5, True, 60]) is None
    assert parse_rule_triple([5, "x", 60]) is None


def test_format_wait_fmt_amount_retry_after_and_link_fields() -> None:
    assert format_wait(0.0) == "1 second"
    assert format_wait(1.0) == "1 second"
    assert format_wait(1.1) == "2 seconds"
    assert format_wait(60) == "1 minute"
    assert format_wait(61) == "2 minutes"

    assert fmt_amount(3.0) == 3
    assert isinstance(fmt_amount(3.0), int)
    assert fmt_amount(3.14159) == 3.14

    assert retry_after({"retry-after": "15"}, 60.0) == 15.0
    assert retry_after({"retry-after": "-5"}, 60.0) == 0.0
    assert retry_after({"retry-after": "invalid"}, 60.0) == 60.0
    assert retry_after({}, 30.0) == 30.0

    assert link_fields({"url": "https://x", "league": "Standard", "extra": 1}) == {
        "url": "https://x",
        "league": "Standard",
    }
    assert link_fields(None) == {}


def test_as_pair_accepts_two_element_list_or_tuple_only() -> None:
    assert _as_pair([1, "a"]) == (1, "a")
    assert _as_pair((2, "b")) == (2, "b")
    assert _as_pair([1]) is None
    assert _as_pair((1, 2, 3)) is None
    assert _as_pair("ab") is None


def test_merge_rules_sent_checks_and_blocked_until() -> None:
    rules: dict[str, list[RuleTriple]] = {"search": [(5, 10, 60)]}
    merge_rules(rules, None)
    merge_rules(rules, {"search": "bad", "empty": ["bad"], "fetch": [[12, 4, 10], "skip"]})
    assert rules == {"search": [(5, 10, 60)], "fetch": [(12, 4, 10)]}

    sent: dict[str, deque[float]] = {"search": deque([10.0, 30.0])}
    merge_sent(sent, None)
    merge_sent(sent, {"search": [20.0, "bad", 30.0], "fetch": [5.0]})
    assert list(sent["search"]) == [10.0, 20.0, 30.0]
    assert list(sent["fetch"]) == [5.0]

    assert list(merge_checks(deque([2.0, 5.0]), [1.0, 5.0, "x"])) == [1.0, 2.0, 5.0]
    assert list(merge_checks(deque([2.0]), "bad")) == [2.0]

    blocked: dict[str, float] = {"search": 100.0}
    merge_blocked_until(blocked, None)
    merge_blocked_until(blocked, {"search": 50.0, "fetch": "200.5", "ignore": True})
    assert blocked == {"search": 100.0, "fetch": 200.5}


def test_merge_server_state_and_parse_server_state_entry() -> None:
    assert _parse_server_state_entry("bad") is None
    assert _parse_server_state_entry(["bad", [[1, 10, 0]]]) is None
    assert _parse_server_state_entry([100.0, "not-list"]) is None
    assert _parse_server_state_entry([100.0, [[1, 10, 0], "skip"]]) == (100.0, [(1, 10, 0)])
    assert _parse_server_state_entry((100.0, [])) == (100.0, [])

    state: dict[str, ServerStateEntry] = {"search": (100.0, [(2, 10, 0)])}
    merge_server_state(state, None)
    merge_server_state(
        state,
        {
            "search": [99.0, [[1, 10, 0]]],
            "fetch": [101.0, [[3, 4, 0]]],
            "invalid": [102.0, "bad"],
        },
    )
    assert state["search"] == (100.0, [(2, 10, 0)])
    assert state["fetch"] == (101.0, [(3, 4, 0)])
    assert "invalid" not in state

    merge_server_state(state, {"search": [100.0, [[4, 10, 0]]]})
    assert state["search"] == (100.0, [(4, 10, 0)])


def test_merge_cache_keeps_strictly_newer_entries() -> None:
    cache: dict[str, CacheEntry] = {"k1": (100.0, {"summary": "old"})}
    merge_cache(cache, None)
    merge_cache(
        cache,
        {
            "k1": [100.0, {"summary": "same-ts"}],
            "k2": (105.0, {"summary": "new"}),
            "bad_shape": [1],
            "bad_ts": ["oops", {"summary": "x"}],
            "bad_val": [200.0, "not-dict"],
        },
    )
    assert cache == {
        "k1": (100.0, {"summary": "old"}),
        "k2": (105.0, {"summary": "new"}),
    }
    merge_cache(cache, {"k1": [101.0, {"summary": "newer"}]})
    assert cache["k1"] == (101.0, {"summary": "newer"})


def test_serialize_helpers_prune_expired_timestamps() -> None:
    rules: dict[str, list[RuleTriple]] = {"search": [(5, 10, 60), (15, 60, 300)]}
    sent: dict[str, deque[float]] = {"search": deque([10.0, 50.0, 95.0]), "other": deque([99.0])}
    state: dict[str, ServerStateEntry] = {"search": (100.0, [(2, 10, 0)])}

    assert serialize_rules(rules) == {"search": [[5, 10, 60], [15, 60, 300]]}
    assert serialize_sent(sent, rules, now=100.0) == {"search": [50.0, 95.0], "other": []}
    assert serialize_server_state(state) == {"search": [100.0, [[2, 10, 0]]]}


def test_extract_listing_price_cheapest_entry_and_collect_stats() -> None:
    assert _extract_listing_price({}) is None
    assert _extract_listing_price({"listing": {"price": {"amount": 5, "currency": ""}}}) is None
    assert _extract_listing_price({"listing": {"price": {"amount": True, "currency": "exalted"}}}) is None
    assert _extract_listing_price(_make_listing("2.5", "divine")) == (2.5, "divine")

    fallback_item = _make_listing(3.0, "exalted", name="", type_line="", base_type="Amethyst Ring", indexed="now")
    assert _cheapest_entry(fallback_item, 3.0, "exalted") == {
        "price": "3 exalted",
        "item": "Amethyst Ring",
        "listed": "now",
    }
    assert _cheapest_entry({}, 1.5, "chaos") == {"price": "1.5 chaos", "item": "", "listed": None}

    items: list[object] = [
        "skip",
        {"listing": {}},
        _make_listing(1, "exalted", name="First"),
        _make_listing(2, "exalted", name="Second"),
        _make_listing(3, "divine", name="Third"),
    ]
    accum = _collect_listing_stats(items, cheapest_shown=2)
    assert accum["read"] == 3
    assert accum["first"] == (1.0, "exalted")
    assert accum["by_currency"] == {"exalted": [1.0, 2.0], "divine": [3.0]}
    assert len(accum["cheapest"]) == 2


def test_summarize_listings_with_empty_and_populated_cases() -> None:
    empty = summarize_listings_with([{"listing": {}}], total=5, partial=True, thresholds=DEFAULT_THRESHOLDS)
    assert empty["price"] is None
    assert empty["cheapest_price"] is None
    assert "No priced listings" in str(empty["summary"])
    assert "Partial:" in str(empty["summary"])

    items: list[dict[str, object]] = [_make_listing(a, "exalted") for a in (1, 2, 2, 3, 3, 4, 5, 6, 7, 8)] + [
        _make_listing(1, "divine")
    ]
    summary = summarize_listings_with(items, total=10000, partial=True, thresholds=DEFAULT_THRESHOLDS)
    assert summary["price"] == {"currency": "exalted", "min": 1, "median": 4, "max": 8, "listings": 10}
    assert summary["cheapest_price"] == {"amount": 1, "currency": "exalted"}
    assert summary["other_currencies"] == [{"currency": "divine", "listings": 1, "min": 1}]
    text = str(summary["summary"])
    assert "10,000+ listings match." in text
    assert "Also listed: 1 in divine (from 1)." in text
    assert "Partial:" in text

    mixed_items: list[object] = []
    mixed_items.append(_make_listing(1, "exalted"))
    mixed_items.append(_make_listing(2, "divine"))
    mixed = summarize_listings_with(mixed_items, total=2, partial=False, thresholds=DEFAULT_THRESHOLDS)
    mixed_text = str(mixed["summary"])
    assert "Low confidence:" in mixed_text
    assert "Mixed currencies:" in mixed_text


def test_refusal_builders() -> None:
    base: dict[str, object] = {"url": "https://u", "league": "Standard", "warnings": []}

    assert unresolved_refusal(base, {}) is None
    unresolved = unresolved_refusal(
        base,
        {
            "unresolved": ["stat: life"],
            "stat_candidates": [{"requested": "life", "candidates": [{"text": "+# to Life"}, "skip"]}],
        },
    )
    assert unresolved is not None
    assert unresolved["error"] == "unresolved_filters"
    assert "'life' could be '+# to Life'" in str(unresolved["message"])

    assert fuzzy_refusal(base, {"resolved_stats": [{"exact": True}]}) is None
    fuzzy = fuzzy_refusal(
        base,
        {
            "resolved_stats": [
                {
                    "exact": False,
                    "requested": "life",
                    "matched": "#% max Life",
                    "alternatives": [{"text": "+# to Life"}],
                }
            ]
        },
    )
    assert fuzzy is not None
    assert fuzzy["error"] == "fuzzy_filters"
    assert "other candidates: '+# to Life'" in str(fuzzy["message"])

    assert unknown_league_refusal(base, {"league": "Standard"}, {"leagues": [{"id": "Standard"}]}) is None
    bad_league = unknown_league_refusal(base, {"league": "Nope"}, {"leagues": []})
    assert bad_league is not None
    assert bad_league["error"] == "unknown_league"
    assert "none could be read" in str(bad_league["message"])

    assert no_filters_refusal(base, {"query": {"query": {"name": "Headhunter"}}}) is None
    assert no_filters_refusal(base, {"query": "bad"}) is not None
    assert no_filters_refusal(base, {"query": {"query": "bad"}}) is not None
    assert no_filters_refusal(base, {"query": {"query": {}}}) is not None


def test_refusal_detail_and_error_payload_builders() -> None:
    assert refusal_detail_from_body("not-a-dict") == ""
    assert refusal_detail_from_body({"error": 123}) == ""
    assert refusal_detail_from_body({"error": {"message": ["bad"]}}) == ""
    assert refusal_detail_from_body({"error": "  too\n\tmany\x00  "}) == "too many"
    assert refusal_detail_from_body({"error": {"message": "x" * 500}}) == "x" * 200

    blocked = blocked_error_payload(403, 300.0)
    assert blocked["error"] == "trade_site_blocked"
    assert blocked["retry_after_seconds"] == 300

    http_err = http_error_payload("Trade search", 400, "Invalid")
    assert http_err["detail"] == "Invalid"
    assert "(Invalid)" in str(http_err["message"])
    assert "detail" not in http_error_payload("Trade search", 500, "")

    unexpected = unexpected_response_payload("Trade fetch", 60)
    assert unexpected["error"] == "unexpected_response"
    assert unexpected["retry_after_seconds"] == 60

    link: dict[str, object] = {"url": "https://u", "league": "Standard"}
    own = limited_payload(8.2, link, own_cap=True, max_checks=4)
    assert "at most 4" in str(own["message"])
    api = limited_payload(8.2, link, own_cap=False, max_checks=4)
    assert "trade API limit" in str(api["message"])

    unavail = state_unavailable_payload(None, link)
    assert "unknown error" in str(unavail["message"])

    empty = empty_listings_result(link, "disclosure")
    assert empty["total"] == 0
    assert empty["disclosure"] == "disclosure"

    assert extract_search_ids({"result": ["a", 1, "b"], "total": 9}) == (["a", "b"], 9)
    assert extract_search_ids({"result": ["a", "b"]}) == (["a", "b"], 2)
