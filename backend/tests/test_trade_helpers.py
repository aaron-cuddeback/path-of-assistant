"""Direct unit tests for pure helpers in _trade_types, _trade_stats, and _trade_query."""

from __future__ import annotations

import json
import math
from urllib.parse import parse_qs, urlsplit

import pytest

from app.tools import _trade_query as tq
from app.tools import _trade_stats as ts
from app.tools import _trade_types as tt


def _sample_stats() -> list[dict[str, object]]:
    return [
        {
            "id": "explicit",
            "entries": [
                {"id": "explicit.stat_life", "text": "# to maximum Life", "type": "explicit"},
                {"id": "explicit.stat_life_pct", "text": "#% increased maximum Life", "type": "explicit"},
                {"id": "explicit.stat_fire_res", "text": "#% to Fire Resistance", "type": "explicit"},
                {"id": "explicit.stat_max_fire_res", "text": "#% to Maximum Fire Resistance", "type": "explicit"},
                {"id": "explicit.stat_cold_res", "text": "#% to Cold Resistance", "type": "explicit"},
                {"id": "explicit.stat_ms", "text": "#% increased Movement Speed", "type": "explicit"},
                {"id": "explicit.stat_ms_less", "text": "#% less Movement Speed", "type": "explicit"},
                {"id": "explicit.stat_as", "text": "#% increased Attack Speed", "type": "explicit"},
                {"id": "explicit.stat_as_local", "text": "#% increased Attack Speed (Local)", "type": "explicit"},
                {"id": "explicit.stat_armour", "text": "# to Armour", "type": "explicit"},
                {"id": "explicit.stat_armour_local", "text": "# to Armour (Local)", "type": "explicit"},
                {"id": "explicit.stat_spirit_a", "text": "# to Spirit", "type": "explicit"},
                {"id": "explicit.stat_spirit_b", "text": "# to Spirit", "type": "explicit"},
                {"id": "explicit.stat_adds", "text": "Adds # to # Fire Damage", "type": "explicit"},
                {
                    "id": "explicit.stat_recover",
                    "text": "Every 3 seconds, recover #% of maximum Life",
                    "type": "explicit",
                },
                {"id": "explicit.stat_no_hole", "text": "Cannot be Frozen", "type": "explicit"},
                {"id": "explicit.stat_flat_crit", "text": "# to Critical Hit Chance", "type": "explicit"},
                {"id": "explicit.stat_pct_crit", "text": "#% increased Critical Hit Chance", "type": "explicit"},
                {
                    "id": "explicit.stat_long_mana",
                    "text": "#% increased Mana Regeneration Rate while stationary",
                    "type": "explicit",
                },
                {
                    "id": "explicit.stat_long_mana_alt",
                    "text": "#% increased Mana Regeneration Rate while moving",
                    "type": "explicit",
                },
                {"id": "explicit.stat_cafe", "text": "# to Café", "type": "explicit"},
            ],
        },
        {
            "id": "augment",
            "entries": [
                {"id": "rune.stat_fire_res", "text": "#% to Fire Resistance", "type": "augment"},
                {"id": "rune.stat_only_rune", "text": "# to Rune Power", "type": "augment"},
            ],
        },
        {
            "id": "pseudo",
            "entries": [
                {"id": "pseudo.stat_total_fire", "text": "#% total to Fire Resistance", "type": "pseudo"},
            ],
        },
    ]


def _sample_items() -> list[dict[str, object]]:
    return [
        {
            "id": "weapons",
            "entries": [
                {"type": "Corroded Blade"},
                {"name": "Greentusk", "type": "Corroded Blade"},
                {"name": "TwinUnique", "type": "Iron Sword"},
                {"name": "TwinUnique", "type": "Broad Sword"},
            ],
        },
        {
            "id": "armours",
            "entries": [
                {"type": "Plate Vest"},
            ],
        },
        {
            "id": "accessories",
            "entries": [
                {"type": "Iron Ring"},
            ],
        },
    ]


def _sample_filters() -> list[dict[str, object]]:
    return [
        {
            "id": "type_filters",
            "filters": [
                {
                    "id": "category",
                    "option": {
                        "options": [
                            {"id": "weapon.twosword", "text": "Two Hand Sword"},
                            {"id": "armour.chest", "text": "Body Armour"},
                            {"id": "armour.quiver", "text": "Quiver"},
                            {"id": "accessory.ring", "text": "Ring"},
                        ]
                    },
                },
                {"id": "rarity", "option": {"options": []}},
            ],
        }
    ]


def _sample_leagues() -> list[dict[str, object]]:
    return [
        {"id": "Standard", "realm": "poe2"},
        {"id": "Hardcore", "realm": "poe2"},
        {"id": "HC Dawn", "realm": "poe2"},
        {"id": "SSF Dawn", "realm": "poe2"},
        {"id": "Old League", "realm": "poe1"},
        {"id": "Dawn of the Hunt", "realm": "poe2"},
    ]


def _no_translate(_text: str, _kind: str) -> str | None:
    return None


def _no_mod_translate(_text: str) -> str | None:
    return None


# --------------------------------------------------------------------------- #
# _trade_types
# --------------------------------------------------------------------------- #
def test_parse_finite_float_and_primitives() -> None:
    assert tt.parse_finite_float(12) == 12
    assert tt.parse_finite_float(" 12,5 ") == 12.5
    assert tt.parse_finite_float("bad") is None
    assert tt.parse_finite_float("nan") is None
    assert tt.parse_finite_float("inf") is None
    assert tt.parse_finite_float(True) is None
    assert tt.parse_finite_float(math.inf) is None
    assert tt.parse_finite_float(None) is None
    assert tt.clean_num(12.0) == 12
    assert tt.clean_num(12.5) == 12.5
    assert tt.to_range(None, None) is None
    assert tt.to_range(10.0, 20.5) == {"min": 10, "max": 20.5}
    assert tt.has_non_ascii_letter("Yüzük") is True
    assert tt.has_non_ascii_letter("Ring +10") is False


def test_dict_and_list_coercions() -> None:
    assert tt.as_str_dict({"a": 1, 2: "b"}) == {"a": 1}
    assert tt.as_str_dict([1, 2]) is None
    assert tt.to_str_dict("nope") == {}
    assert tt.to_obj_list([1, "a"]) == [1, "a"]
    assert tt.to_obj_list("not-a-list") == []
    assert tt.to_dict_list([{"a": 1}, "skip", {1: 2}]) == [{"a": 1}, {}]
    assert tt.to_dict_list(None) == []
    assert tt.dedupe_strs(["a", "b", "a", "c", "b"]) == ["a", "b", "c"]


def test_query_state_helpers() -> None:
    state = tt.build_initial_state(
        {"status": "online", "name": "  Ring  ", "bad": 5, "neg": -3, "num": "4.0"},
        {"leagues": []},
        frozenset({"available", "online"}),
    )
    assert state.query["status"] == {"option": "online"}
    assert state.text_field("name") == "Ring"
    assert state.text_field("missing") == ""
    assert state.text_field("bad") == ""
    assert state.number(None, "x") is None
    assert state.number("abc", "x") is None
    assert state.number("4.0", "num") == 4
    assert state.amount("neg") is None
    tt.put_query_filter(state.filters, "type_filters", "rarity", {"option": "rare"})
    assert state.filters["type_filters"]["filters"] == {"rarity": {"option": "rare"}}
    state.filters["weird"] = {"filters": "broken"}
    tt.put_query_filter(state.filters, "weird", "k", {"option": "v"})
    assert state.filters["weird"]["filters"] == {"k": {"option": "v"}}

    bad_state = tt.build_initial_state({"status": "bogus"}, {}, frozenset({"available"}))
    assert bad_state.query["status"] == {"option": "available"}
    bad_state.reject("spec", "invalid", "expected an object of filters")
    assert any("expected an object" in w for w in bad_state.warnings)


def test_cache_helpers() -> None:
    raw = {
        "failed_at": 100.0,
        "kinds": {
            "leagues": {"fetched_at": 90.0, "result": [{"id": "Dawn"}]},
            "empty": {"fetched_at": 90.0, "result": []},
            "bad": "nope",
        },
    }
    disk, failed_at = tt.parse_disk_cache(raw)
    assert failed_at == 100.0
    assert list(disk) == ["leagues"]
    assert tt.parse_disk_cache("nope") == ({}, 0.0)
    assert tt.parse_disk_cache({"kinds": []}) == ({}, 0.0)
    assert tt.parse_cache_entry({"fetched_at": 1, "result": [{"ok": True}]}) == (1.0, [{"ok": True}])
    assert tt.parse_cache_entry({"fetched_at": True, "result": [1]}) is None
    assert tt.parse_cache_entry({"fetched_at": 1, "result": []}) is None

    assert tt.is_cache_fresh(90.0, 100.0, 20.0) is True
    assert tt.is_cache_fresh(90.0, 120.0, 20.0) is False
    assert tt.is_cache_fresh(130.0, 120.0, 20.0) is False

    mem: tt.CacheMap = {}
    assert tt.missing_cache_kinds(mem, ("leagues", "stats"), 100.0, 20.0) == ["leagues", "stats"]
    still = tt.hydrate_cache_from_disk(mem, ["leagues", "stats"], disk, now=100.0, ttl_seconds=20.0)
    assert still == ["stats"]
    assert "leagues" in mem

    fallback = tt.collect_cache_fallbacks(mem, ["leagues", "stats"], disk)
    assert list(fallback) == ["leagues"]
    assert tt.is_retry_blocked(105.0, 100.0, ["leagues"], fallback=fallback, retry_seconds=60.0) is True
    assert tt.is_retry_blocked(200.0, 100.0, ["leagues"], fallback=fallback, retry_seconds=60.0) is False
    assert tt.select_fallback_entries(["leagues"], fallback) == fallback
    assert tt.unfetched_kinds(["leagues", "stats"], {"leagues": disk["leagues"]}) == ["stats"]

    stale_summary = tt.stale_cache_summary(fallback, 3690.0, "timeout")
    assert stale_summary == {"kinds": ["leagues"], "age_hours": 1.0, "reason": "timeout"}
    loaded = tt.select_loaded_cache(mem, ("leagues",), {"leagues": (50.0, [{"id": "Stale"}])})
    assert loaded == {"leagues": [{"id": "Stale"}]}

    recovered, reason = tt.finish_missing_kinds(["leagues"], {}, fallback, ValueError("boom"))
    assert recovered == fallback
    assert "ValueError: boom" in reason
    with pytest.raises(RuntimeError, match="unrecovered"):
        tt.finish_missing_kinds(["stats"], {}, fallback, RuntimeError("unrecovered"))


# --------------------------------------------------------------------------- #
# _trade_stats
# --------------------------------------------------------------------------- #
def test_stat_text_and_number_helpers() -> None:
    assert ts.normalize_mod_text("+85 to maximum Life.") == "# to maximum life"
    assert ts.canonical_stat_type("Rune") == "augment"
    assert ts.canonical_stat_type("") is None
    assert ts.split_mod_suffix("+30 to maximum Life (implicit)") == ("+30 to maximum Life", "implicit")
    assert ts.split_mod_suffix("+30 to maximum Life") == ("+30 to maximum Life", None)
    assert ts.is_stat_id("explicit.stat_3299347043") is True
    assert ts.is_stat_id("not a stat id") is False

    assert ts.first_number("+60 to maximum Life") == 60
    assert ts.first_number("Adds 10 to 20 Fire Damage") == 15
    assert ts.first_number("10(8-12) to Strength") == 10
    assert ts.first_number("(5-8) to Strength") == 5
    assert ts.first_number(
        "Every 3 seconds, recover 20% of maximum Life",
        "Every 3 seconds, recover #% of maximum Life",
    ) == 20
    assert ts.first_number("Cannot be Frozen", "Cannot be Frozen") is None
    assert ts.first_number("no digits here") is None


def test_resolve_stat_exact_id_loose_and_local_twins() -> None:
    stats = _sample_stats()

    by_id = ts.resolve_stat("explicit.stat_life 50", stats)
    assert by_id["id"] == "explicit.stat_life"
    assert by_id["exact"] is True
    assert "error" in ts.resolve_stat("explicit.stat_missing", stats)

    exact = ts.resolve_stat("+75 to maximum Life", stats)
    assert exact["id"] == "explicit.stat_life"
    assert exact["exact"] is True

    twins = ts.resolve_stat("+15 to Spirit", stats)
    assert twins["ids"] == ["explicit.stat_spirit_a", "explicit.stat_spirit_b"]

    fire = ts.resolve_stat("fire res 30", stats)
    assert fire["id"] == "explicit.stat_fire_res"
    assert fire["exact"] is False

    pct_mismatch = ts.resolve_stat("30% fire res", stats)
    assert pct_mismatch["id"] == "explicit.stat_fire_res"

    pct_life = ts.resolve_stat("30% maximum life", stats)
    assert pct_life["id"] == "explicit.stat_life_pct"

    both = ts.resolve_stat("critical hit chance", stats)
    assert both.get("ambiguous") is True

    flat_pref = ts.resolve_stat("critical hit chance 10", stats)
    assert flat_pref["id"] == "explicit.stat_flat_crit"

    elsewhere = ts.resolve_stat("rune power", stats)
    assert elsewhere.get("ambiguous") is True
    assert "another type" in str(elsewhere["error"])

    direction_near = ts.resolve_stat("more movement speed", stats)
    assert direction_near.get("ambiguous") is True

    majority = ts.resolve_stat("mana regeneration rate while stationary", stats)
    assert majority["id"] == "explicit.stat_long_mana"

    ambig_no_close = ts.resolve_stat("mana regeneration", stats)
    assert ambig_no_close.get("ambiguous") is True

    weapon_as = ts.resolve_stat("12% increased Attack Speed", stats, item_class="weapon")
    assert weapon_as["id"] == "explicit.stat_as_local"
    armour_as = ts.resolve_stat("12% increased Attack Speed", stats, item_class="armour")
    assert armour_as["id"] == "explicit.stat_as"
    armour_ar = ts.resolve_stat("+50 to Armour", stats, item_class="armour")
    assert armour_ar["id"] == "explicit.stat_armour_local"
    any_local = ts.resolve_stat("+50 to Armour", stats, prefer_local=True)
    assert any_local["id"] == "explicit.stat_armour_local"

    assert "error" in ts.resolve_stat("!!!", stats)
    assert "error" in ts.resolve_stat("completely unrelated zzz", stats)


# --------------------------------------------------------------------------- #
# _trade_query
# --------------------------------------------------------------------------- #
def test_category_item_and_league_helpers() -> None:
    items = _sample_items()
    filters = _sample_filters()
    leagues = _sample_leagues()

    assert tq.item_class("weapon.twosword", None, items) == "weapon"
    assert tq.item_class("armour.quiver", None, items) == "other"
    assert tq.item_class(None, "Plate Vest", items) == "armour"
    assert tq.item_class(None, "Iron Ring", items) == "other"
    assert tq.item_class(None, None, items) is None

    assert tq.resolve_category("2h sword", filters) == "weapon.twosword"
    assert tq.resolve_category("rings", filters) == "accessory.ring"
    assert tq.resolve_category("belt", filters) is None
    assert tq.resolve_category("", filters) is None

    assert tq.resolve_item_name("Greentusk", items) == {
        "kind": "unique",
        "name": "Greentusk",
        "types": ["Corroded Blade"],
    }
    assert tq.resolve_item_name("Plate Vest", items) == {"kind": "base", "type": "Plate Vest"}
    assert tq.resolve_item_name("Nope", items) == {"kind": "unknown"}

    assert tq.pick_default_league(leagues) == "Dawn of the Hunt"
    assert tq.pick_default_league([]) == "Standard"

    state = tt.build_initial_state({"league": "dawn of the hunt"}, {"leagues": leagues}, tq.STATUS_OPTIONS)
    assert tq.resolve_league(state) == "Dawn of the Hunt"
    assert state.warnings == []

    bad = tt.build_initial_state({"league": "Ghost"}, {"leagues": leagues}, tq.STATUS_OPTIONS)
    assert tq.resolve_league(bad) == "Ghost"
    assert "league: Ghost" in bad.unresolved

    unchecked = tt.build_initial_state({"league": "Custom"}, {"leagues": []}, tq.STATUS_OPTIONS)
    assert tq.resolve_league(unchecked) == "Custom"
    assert "league: Custom" in unchecked.unresolved


def test_apply_item_type_stat_weighted_and_finalize() -> None:
    data: dict[str, object] = {
        "stats": _sample_stats(),
        "items": _sample_items(),
        "filters": _sample_filters(),
        "leagues": _sample_leagues(),
        "stale_data": {"kinds": ["stats"], "age_hours": 2.0, "reason": "offline"},
    }
    spec: dict[str, object] = {
        "item_name": "TwinUnique",
        "base_type": "Wrong Base",
        "rarity": "rare",
        "category": "2h sword",
        "min_item_level": 70,
        "min_pdps": 400,
        "max_level": 65,
        "corrupted": "no",
        "max_price": 10,
        "price_currency": "div",
        "stats": [
            "+60 to maximum Life",
            "+15 to Spirit",
            {"text": "10% increased Attack Speed", "min": 12},
            {"id": "explicit.stat_fire_res", "max": 45},
            {"text": "bad", "type": 123},
            42,
        ],
        "roll_share": 0.8,
        "min_matches": 2,
        "weighted_sum": {
            "min": 12.34,
            "max_filters": 10,
            "mods": [
                {"id": "explicit.stat_life", "text": "# to maximum Life", "weight": 1.2345},
                {"id": "unknown.stat_x", "text": "Nope", "weight": 5.0},
            ],
        },
    }

    state = tt.build_initial_state(spec, data, tq.STATUS_OPTIONS)
    league = tq.resolve_league(state)
    tq.apply_item_filters(state, _no_translate)
    assert state.query["name"] == "TwinUnique"
    assert state.query["type"] == "Iron Sword"
    assert state.spec["rarity"] == "unique"

    tq.apply_type_and_misc_filters(state, _no_translate)
    assert state.filters["type_filters"]["filters"]["category"] == {"option": "weapon.twosword"}
    assert state.filters["equipment_filters"]["filters"]["pdps"] == {"min": 400}
    assert state.filters["req_filters"]["filters"]["lvl"] == {"max": 65}
    assert state.filters["misc_filters"]["filters"]["corrupted"] == {"option": "false"}
    assert state.filters["trade_filters"]["filters"]["price"] == {"max": 10, "option": "divine"}

    tq.apply_stat_filters(state, _no_mod_translate)
    assert len(state.resolved_stats) == 4
    assert state.either_groups

    weights = tq.apply_weighted_sum(state)
    assert len(weights) == 1
    assert state.filters["misc_filters"]["filters"]["mirrored"] == {"option": "false"}

    result = tq.finalize_result(state, league, weights)
    parsed_url = urlsplit(str(result["url"]))
    embedded = json.loads(parse_qs(parsed_url.query)["q"][0])
    assert embedded["sort"] == {"statgroup.0": "desc"}
    assert result["weights"] == weights
    assert result["stale_data"] == data["stale_data"]
    assert "weighted" in str(result["note"])


def test_item_translation_and_foreign_stat_rejection() -> None:
    data: dict[str, object] = {
        "stats": _sample_stats(),
        "items": _sample_items(),
        "filters": _sample_filters(),
        "leagues": _sample_leagues(),
    }

    def tr_name(text: str, kind: str) -> str | None:
        if kind == "category" and text == "Yüzük":
            return "Ring"
        if kind == "item" and text == "Yeşildiş":
            return "Greentusk"
        return None

    def tr_mod(text: str) -> str | None:
        if text == "Maksimum cana +60":
            return "+60 to maximum Life"
        return None

    spec: dict[str, object] = {
        "item_name": "Yeşildiş",
        "category": "Yüzük",
        "stats": ["Maksimum cana +60", "café"],
    }
    state = tt.build_initial_state(spec, data, tq.STATUS_OPTIONS)
    tq.apply_item_filters(state, tr_name)
    tq.apply_type_and_misc_filters(state, tr_name)
    tq.apply_stat_filters(state, tr_mod)
    assert state.query["name"] == "Greentusk"
    assert state.filters["type_filters"]["filters"]["category"] == {"option": "accessory.ring"}
    assert any(t["from"] == "Yeşildiş" for t in state.translations)
    assert any("not English mod text" in w for w in state.warnings)
