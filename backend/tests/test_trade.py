from __future__ import annotations

import asyncio
import json
import math
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from app.tools import trade
from app.tools.trade import (
    build_trade_query,
    first_number,
    normalize_mod_text,
    pick_default_league,
    resolve_category,
    resolve_item_name,
    resolve_stat,
)

# Small offline slice of the official /api/trade2/data/* payloads.
DATA = {
    "leagues": [
        {"id": "Conquerors of Wraeclast", "realm": "poe2", "text": "Conquerors of Wraeclast"},
        {"id": "HC Conquerors of Wraeclast", "realm": "poe2", "text": "HC Conquerors of Wraeclast"},
        {"id": "Standard", "realm": "poe2", "text": "Standard"},
        {"id": "Hardcore", "realm": "poe2", "text": "Hardcore"},
    ],
    "stats": [
        {
            "id": "pseudo",
            "label": "Pseudo",
            "entries": [
                {"id": "pseudo.pseudo_total_life", "text": "+# total maximum Life", "type": "pseudo"},
                {"id": "pseudo.pseudo_total_fire_resistance", "text": "+#% total to Fire Resistance", "type": "pseudo"},
                {"id": "pseudo.pseudo_increased_movement_speed", "text": "#% increased Movement Speed", "type": "pseudo"},
            ],
        },
        {
            "id": "explicit",
            "label": "Explicit",
            "entries": [
                {"id": "explicit.stat_3299347043", "text": "# to maximum Life", "type": "explicit"},
                {"id": "explicit.stat_983749596", "text": "#% increased maximum Life", "type": "explicit"},
                {"id": "explicit.stat_3372524247", "text": "#% to Fire Resistance", "type": "explicit"},
                {"id": "explicit.stat_3032590688", "text": "Adds # to # Physical Damage to Attacks", "type": "explicit"},
                {"id": "explicit.stat_2250533757", "text": "#% increased Movement Speed", "type": "explicit"},
                {"id": "explicit.stat_681332047", "text": "#% increased Attack Speed", "type": "explicit"},
                {"id": "explicit.stat_210067635", "text": "#% increased Attack Speed (Local)", "type": "explicit"},
                {"id": "explicit.stat_803737631", "text": "# to Accuracy Rating", "type": "explicit"},
                {"id": "explicit.stat_691932474", "text": "# to Accuracy Rating (Local)", "type": "explicit"},
                {"id": "explicit.stat_809229260", "text": "# to Armour", "type": "explicit"},
                {"id": "explicit.stat_3484657501", "text": "# to Armour (Local)", "type": "explicit"},
                {"id": "explicit.stat_1671376347", "text": "#% to Lightning Resistance", "type": "explicit"},
                # The live list holds this text twice (and four more like it); nothing tells the two apart.
                {"id": "explicit.stat_3981240776", "text": "# to Spirit", "type": "explicit"},
                {"id": "explicit.stat_2704225257", "text": "# to Spirit", "type": "explicit"},
                {"id": "explicit.stat_3984865854", "text": "#% increased Spirit", "type": "explicit"},
                {"id": "explicit.stat_1416406066", "text": "#% increased Spirit", "type": "explicit"},
                # Wrong picks the old shortest-text rule made for 'movement speed', 'physical damage', 'life'.
                {"id": "explicit.stat_2146799605", "text": "#% less Movement Speed", "type": "explicit"},
                {"id": "explicit.stat_2041668411", "text": "Physical Damage is Pinning", "type": "explicit"},
                {"id": "explicit.stat_3971919056", "text": "Life Recharges", "type": "explicit"},
                {"id": "explicit.stat_1509134228", "text": "#% increased Physical Damage", "type": "explicit"},
                {"id": "explicit.stat_1940865751", "text": "Adds # to # Physical Damage", "type": "explicit"},
                {"id": "explicit.stat_4095671657", "text": "#% to Maximum Fire Resistance", "type": "explicit"},
                {"id": "explicit.stat_2901986750", "text": "#% to all Elemental Resistances", "type": "explicit"},
                {"id": "explicit.stat_569299859", "text": "#% to all maximum Resistances", "type": "explicit"},
                # Stat texts that hold a number of their own.
                {
                    "id": "explicit.stat_3764198549",
                    "text": "Every 3 seconds, Consume a nearby Corpse to Recover #% of maximum Life",
                    "type": "explicit",
                },
                {"id": "explicit.stat_1345486764", "text": "+1 to Maximum Spirit per # Maximum Life", "type": "explicit"},
                {"id": "explicit.stat_2838161567", "text": "Skills reserve 50% less Spirit", "type": "explicit"},
                {
                    "id": "explicit.stat_796381300",
                    "text": "Gain 0% to #% increased Movement Speed at random when Hit, until Hit again",
                    "type": "explicit",
                },
                {"id": "explicit.stat_709508406", "text": "Adds # to # Fire Damage", "type": "explicit"},
                {
                    "id": "explicit.stat_1111111111",
                    "text": "#% reduced Movement Speed Penalty from using Skills while moving",
                    "type": "explicit",
                },
            ],
        },
        {
            "id": "implicit",
            "label": "Implicit",
            "entries": [{"id": "implicit.stat_3299347043", "text": "# to maximum Life", "type": "implicit"}],
        },
        {
            # Live shape: the group is 'rune', its IDs start with 'rune.', its entries say 'augment'.
            "id": "rune",
            "label": "Augment",
            "entries": [
                {"id": "rune.stat_3299347043", "text": "# to maximum Life", "type": "augment"},
                {"id": "rune.stat_3981240776", "text": "# to Spirit", "type": "augment"},
                {"id": "rune.stat_2704225257", "text": "# to Spirit", "type": "augment"},
            ],
        },
        {
            "id": "sanctum",
            "label": "Sanctum",
            "entries": [{"id": "sanctum.stat_3128852541", "text": "#% to All Resistances", "type": "sanctum"}],
        },
    ],
    "items": [
        {
            "id": "weapon",
            "label": "Weapons",
            "entries": [
                {"type": "Sanctuary Sword", "text": "Greentusk Sanctuary Sword", "name": "Greentusk", "flags": {"unique": True}},
                {"type": "Arced Blade", "text": "Hiltless Arced Blade", "name": "Hiltless", "flags": {"unique": True}},
                {"type": "Runeforged Arced Blade", "text": "Hiltless Runeforged Arced Blade", "name": "Hiltless", "flags": {"unique": True}},
                {"type": "Corroded Blade", "text": "Corroded Blade"},
            ],
        },
        {
            "id": "armour",
            "label": "Armour",
            "entries": [{"type": "Stocky Mitts", "text": "Stocky Mitts"}],
        },
        {
            "id": "accessory",
            "label": "Accessories",
            "entries": [{"type": "Iron Ring", "text": "Iron Ring"}],
        },
    ],
    "filters": [
        {
            "id": "type_filters",
            "filters": [
                {
                    "id": "category",
                    "option": {
                        "options": [
                            {"id": None, "text": "Any"},
                            {"id": "weapon.onesword", "text": "One-Handed Sword"},
                            {"id": "weapon.twosword", "text": "Two-Handed Sword"},
                            {"id": "accessory.ring", "text": "Ring"},
                            {"id": "armour.boots", "text": "Boots"},
                            {"id": "armour.gloves", "text": "Gloves"},
                        ]
                    },
                }
            ],
        }
    ],
}


def _decoded_payload(url: str) -> dict:
    parsed = urlparse(url)
    return json.loads(parse_qs(parsed.query)["q"][0])


def test_normalize_and_numbers():
    assert normalize_mod_text("+85 to maximum Life") == "# to maximum life"
    assert normalize_mod_text("# to maximum Life") == "# to maximum life"
    assert normalize_mod_text("+(10-15)% to Fire Resistance") == "#% to fire resistance"
    assert first_number("+85 to maximum Life") == 85
    assert first_number("Adds 3 to 7 Physical Damage to Attacks") == 5
    assert first_number("increased damage") is None


def test_resolve_stat_prefers_explicit_exact_match():
    hit = resolve_stat("+85 to maximum Life", DATA["stats"])
    assert hit["id"] == "explicit.stat_3299347043"
    assert hit["exact"] is True
    implicit = resolve_stat("+85 to maximum Life", DATA["stats"], "implicit")
    assert implicit["id"] == "implicit.stat_3299347043"


def test_resolve_stat_fuzzy_pseudo_and_ids():
    hit = resolve_stat("total maximum life", DATA["stats"], "pseudo")
    assert hit["id"] == "pseudo.pseudo_total_life"
    # Number placed after the words still counts as an exact (non-fuzzy) match.
    trailing = resolve_stat("total maximum Life 50", DATA["stats"], "pseudo")
    assert trailing["id"] == "pseudo.pseudo_total_life" and trailing["exact"] is True
    assert resolve_stat("explicit.stat_3372524247", DATA["stats"])["text"] == "#% to Fire Resistance"
    assert "error" in resolve_stat("completely unknown modifier", DATA["stats"])


@pytest.mark.parametrize("item_class, category", [
    ("Staves", "weapon.staff"), ("Quarterstaves", "weapon.warstaff"), ("Foci", "armour.focus"),
])
def test_resolve_category_knows_the_games_irregular_plurals(item_class, category):
    """The item class line of a Ctrl+C copy."""
    filters = [{"filters": [{"id": "category", "option": {"options": [{"id": category, "text": "x"}]}}]}]
    assert resolve_category(item_class, filters) == category


def test_resolve_category_and_items():
    assert resolve_category("two hand sword", DATA["filters"]) == "weapon.twosword"
    assert resolve_category("Two-Handed Sword", DATA["filters"]) == "weapon.twosword"
    assert resolve_category("rings", DATA["filters"]) == "accessory.ring"
    assert resolve_category("2h sword", DATA["filters"]) == "weapon.twosword"
    assert resolve_category("nonsense", DATA["filters"]) is None
    assert resolve_item_name("greentusk", DATA["items"]) == {
        "kind": "unique", "name": "Greentusk", "types": ["Sanctuary Sword"],
    }
    assert resolve_item_name("Corroded Blade", DATA["items"]) == {"kind": "base", "type": "Corroded Blade"}


def test_default_league_skips_hardcore_and_standard():
    assert pick_default_league(DATA["leagues"]) == "Conquerors of Wraeclast"
    assert pick_default_league([{"id": "Standard", "realm": "poe2"}]) == "Standard"


def test_build_rare_weapon_query():
    out = build_trade_query(
        {
            "category": "Two-Handed Sword",
            "rarity": "rare",
            "min_pdps": 450,
            "max_level": 45,
            "stats": ["+80 to maximum Life"],
            "max_price": 5,
            "price_currency": "div",
        },
        DATA,
    )
    assert out["league"] == "Conquerors of Wraeclast"
    assert out["url"].startswith(
        "https://www.pathofexile.com/trade2/search/poe2/Conquerors%20of%20Wraeclast?q="
    )
    payload = _decoded_payload(out["url"])
    assert payload == out["query"]
    q = payload["query"]
    assert q["filters"]["type_filters"]["filters"]["category"] == {"option": "weapon.twosword"}
    assert q["filters"]["type_filters"]["filters"]["rarity"] == {"option": "rare"}
    assert q["filters"]["equipment_filters"]["filters"]["pdps"] == {"min": 450}
    assert q["filters"]["req_filters"]["filters"]["lvl"] == {"max": 45}
    assert q["filters"]["trade_filters"]["filters"]["price"] == {"max": 5, "option": "divine"}
    assert q["stats"][0]["filters"] == [
        {"id": "explicit.stat_3299347043", "disabled": False, "value": {"min": 80}}
    ]
    assert payload["sort"] == {"price": "asc"}
    assert out["warnings"] == []


def test_build_unique_query_and_warnings():
    out = build_trade_query({"item_name": "Hiltless", "corrupted": False, "stats": ["mystery mod"]}, DATA)
    q = out["query"]["query"]
    assert q["name"] == "Hiltless"
    assert q["type"] == "Arced Blade"
    assert q["filters"]["type_filters"]["filters"]["rarity"] == {"option": "unique"}
    assert q["filters"]["misc_filters"]["filters"]["corrupted"] == {"option": "false"}
    assert "stats" in q and q["stats"] == []
    assert any("several bases" in w for w in out["warnings"])
    assert any("mystery mod" in w for w in out["warnings"])

    picked = build_trade_query({"item_name": "Hiltless", "base_type": "Runeforged Arced Blade"}, DATA)
    assert picked["query"]["query"]["type"] == "Runeforged Arced Blade"
    assert not any("several bases" in w for w in picked["warnings"])


def test_explicit_min_max_override_text_number():
    out = build_trade_query({"stats": [{"text": "+10 to maximum Life", "min": 50, "max": 90}]}, DATA)
    assert out["query"]["query"]["stats"][0]["filters"][0]["value"] == {"min": 50, "max": 90}
    assert unquote(out["url"]).count('"min":50') == 1


def test_alias_only_used_when_its_category_exists():
    # 'helmet' maps to armour.helmet, which this data slice does not offer.
    assert resolve_category("helmet", DATA["filters"]) is None
    assert resolve_category("2h sword", DATA["filters"]) == "weapon.twosword"
    # Plain 'sword' is ambiguous (one- or two-handed), so it is not guessed.
    assert resolve_category("sword", DATA["filters"]) is None


def test_unique_with_other_rarity_is_forced_to_unique_with_warning():
    out = build_trade_query({"item_name": "Greentusk", "rarity": "rare"}, DATA)
    q = out["query"]["query"]
    assert q["filters"]["type_filters"]["filters"]["rarity"] == {"option": "unique"}
    assert any("is a unique" in w for w in out["warnings"])


def test_unique_base_is_case_insensitive_and_unknown_base_warns():
    picked = build_trade_query({"item_name": "Hiltless", "base_type": "runeforged arced blade"}, DATA)
    assert picked["query"]["query"]["type"] == "Runeforged Arced Blade"
    wrong = build_trade_query({"item_name": "Greentusk", "base_type": "Corroded Blade"}, DATA)
    assert wrong["query"]["query"]["type"] == "Sanctuary Sword"
    assert any("does not exist on base" in w for w in wrong["warnings"])


def test_negative_values_keep_their_sign():
    assert first_number("-10% to Fire Resistance") == -10


def test_weapon_search_uses_the_local_twin_of_a_mod():
    bow = build_trade_query({"category": "Two-Handed Sword", "stats": ["12% increased Attack Speed"]}, DATA)
    assert bow["query"]["query"]["stats"][0]["filters"][0]["id"] == "explicit.stat_210067635"
    assert bow["resolved_stats"][0]["matched"] == "#% increased Attack Speed (Local)"
    ring = build_trade_query({"category": "ring", "stats": ["12% increased Attack Speed"]}, DATA)
    assert ring["query"]["query"]["stats"][0]["filters"][0]["id"] == "explicit.stat_681332047"
    no_category = build_trade_query({"stats": ["12% increased Attack Speed"]}, DATA)
    assert no_category["query"]["query"]["stats"][0]["filters"][0]["id"] == "explicit.stat_681332047"
    # A stat without a local twin is unchanged on weapons
    life = build_trade_query({"category": "Two-Handed Sword", "stats": ["+80 to maximum Life"]}, DATA)
    assert life["query"]["query"]["stats"][0]["filters"][0]["id"] == "explicit.stat_3299347043"


def test_turkish_game_text_is_translated_with_the_games_own_table():
    # Lines exactly as the Turkish client shows them (data/item_text_turkish.json).
    out = build_trade_query(
        {
            "category": "Yüzük",
            "stats": ["Maksimum cana +60", "Ateş Direncine +%30"],
        },
        DATA,
    )
    payload = _decoded_payload(out["url"])
    assert payload["query"]["filters"]["type_filters"]["filters"]["category"] == {"option": "accessory.ring"}
    stats = payload["query"]["stats"][0]["filters"]
    assert stats == [
        {"id": "explicit.stat_3299347043", "disabled": False, "value": {"min": 60}},
        {"id": "explicit.stat_3372524247", "disabled": False, "value": {"min": 30}},
    ]
    assert out["resolved_stats"][0]["translated"] == "+60 to maximum Life"
    assert out["unresolved"] == []
    assert {"from": "Yüzük", "to": "Rings"} in out["translations"]


def test_turkish_unique_and_category_names():
    out = build_trade_query({"item_name": "Yeşildiş", "category": "çift elli kılıç"}, DATA)
    payload = _decoded_payload(out["url"])
    assert payload["query"]["name"] == "Greentusk"
    assert payload["query"]["filters"]["type_filters"]["filters"]["category"] == {"option": "weapon.twosword"}
    assert out["unresolved"] == []


def test_unmatched_filters_are_listed_as_unresolved():
    out = build_trade_query(
        {"category": "кольцо", "item_name": "Nope", "stats": ["+60 do maksymalnego życia", "+60 to maximum Life"]},
        DATA,
    )
    assert out["unresolved"] == ["item_name: Nope", "category: кольцо", "stat: +60 do maksymalnego życia"]
    assert len(out["resolved_stats"]) == 1


def test_turkish_names_ignore_dotted_and_dotless_i_case():
    from app.tools.trade import translate_game_name

    for typed in ("İşlenmemiş Yetenek Taşı", "işlenmemiş yetenek taşı", "İŞLENMEMİŞ YETENEK TAŞI", "IŞLENMEMIŞ YETENEK TAŞI"):
        assert translate_game_name(typed, "category") == "Uncut Skill Gems", typed
    assert translate_game_name("yüzükler", "category") == "Rings"
    assert translate_game_name("YEŞİLDİŞ", "item") == "Greentusk"


def test_spanish_game_names_and_mods_translate():
    from app.tools.trade import translate_game_mod, translate_game_name

    assert translate_game_name("Anillos", "category") == "Rings"
    assert translate_game_name("Anillo", "category") == "Rings"
    assert translate_game_name("Casco", "category") == "Helmets"
    assert translate_game_name("Cinturón", "category") == "Belts"
    assert translate_game_name("頭部", "category") == "Helmets"
    assert translate_game_name("戒指", "category") == "Rings"
    assert translate_game_name("雙弦弓", "item") == "Dualstring Bow"
    assert translate_game_mod("+60最大生命") == "+60 to maximum Life"
    assert translate_game_mod("＋30％火焰抗性") == "+30% to Fire Resistance"
    assert translate_game_name("Arco de doble cuerda", "item") == "Dualstring Bow"
    assert translate_game_mod("+60 a la vida máxima") == "+60 to maximum Life"
    assert translate_game_mod("+30% a la resistencia al fuego") == "+30% to Fire Resistance"
    # French
    assert translate_game_name("Casque", "category") == "Helmets"
    assert translate_game_name("Bague", "category") == "Rings"
    assert translate_game_name("Arc double-corde", "item") == "Dualstring Bow"
    assert translate_game_mod("+60 de Vie maximale") == "+60 to maximum Life"
    assert translate_game_mod("+30% à la Résistance au feu") == "+30% to Fire Resistance"
    # Portuguese
    assert translate_game_name("Elmo", "category") == "Helmets"
    assert translate_game_name("Anel", "category") == "Rings"
    assert translate_game_name("Arco de Corda Dupla", "item") == "Dualstring Bow"
    assert translate_game_mod("+60 de vida máxima") == "+60 to maximum Life"
    assert translate_game_mod("+30% à resistência a dano de fogo") == "+30% to Fire Resistance"
    # Japanese
    assert translate_game_name("兜", "category") == "Helmets"
    assert translate_game_name("指輪", "category") == "Rings"
    assert translate_game_name("デュアルストリングボウ", "item") == "Dualstring Bow"
    assert translate_game_mod("最大ライフ +60") == "+60 to maximum Life"
    assert translate_game_mod("火耐性 ＋30％") == "+30% to Fire Resistance"
    # Korean
    assert translate_game_name("투구", "category") == "Helmets"
    assert translate_game_name("반지", "category") == "Rings"
    assert translate_game_name("단궁", "item") == "Shortbow"
    assert translate_game_mod("생명력 최대치 +60") == "+60 to maximum Life"
    assert translate_game_mod("화염 저항 ＋30％") == "+30% to Fire Resistance"

    out = build_trade_query(
        {
            "category": "Anillo",
            "stats": ["+60 a la vida máxima", "+30% a la resistencia al fuego"],
        },
        DATA,
    )
    payload = _decoded_payload(out["url"])
    assert payload["query"]["filters"]["type_filters"]["filters"]["category"] == {"option": "accessory.ring"}
    assert payload["query"]["stats"][0]["filters"] == [
        {"id": "explicit.stat_3299347043", "disabled": False, "value": {"min": 60}},
        {"id": "explicit.stat_3372524247", "disabled": False, "value": {"min": 30}},
    ]
    assert out["unresolved"] == []


def _stat_ids(out: dict) -> list[str]:
    stats = out["query"]["query"]["stats"]
    return [f["id"] for f in stats[0]["filters"]] if stats else []


# --- 1. local twin follows what the item is ---------------------------------
def test_weapon_local_stats_are_not_used_on_armour():
    gloves = build_trade_query(
        {"category": "gloves", "stats": ["12% increased Attack Speed", "+150 to Accuracy Rating"]}, DATA
    )
    assert _stat_ids(gloves) == ["explicit.stat_681332047", "explicit.stat_803737631"]


def test_armour_local_stats_are_used_on_armour_only():
    gloves = build_trade_query({"category": "gloves", "stats": ["+50 to Armour"]}, DATA)
    assert _stat_ids(gloves) == ["explicit.stat_3484657501"]
    sword = build_trade_query({"category": "Two-Handed Sword", "stats": ["+50 to Armour", "+150 to Accuracy Rating"]}, DATA)
    assert _stat_ids(sword) == ["explicit.stat_809229260", "explicit.stat_691932474"]


def test_local_twin_is_found_from_the_base_type_or_unique_base():
    blade = build_trade_query({"base_type": "Corroded Blade", "stats": ["12% increased Attack Speed"]}, DATA)
    assert _stat_ids(blade) == ["explicit.stat_210067635"]
    unique = build_trade_query({"item_name": "Greentusk", "stats": ["12% increased Attack Speed"]}, DATA)
    assert _stat_ids(unique) == ["explicit.stat_210067635"]
    mitts = build_trade_query({"base_type": "Stocky Mitts", "stats": ["12% increased Attack Speed", "+50 to Armour"]}, DATA)
    assert _stat_ids(mitts) == ["explicit.stat_681332047", "explicit.stat_3484657501"]
    ring = build_trade_query({"base_type": "Iron Ring", "stats": ["12% increased Attack Speed", "+50 to Armour"]}, DATA)
    assert _stat_ids(ring) == ["explicit.stat_681332047", "explicit.stat_809229260"]


# --- 2. a stat ID is not a value --------------------------------------------
def test_stat_id_without_min_has_no_value():
    out = build_trade_query({"stats": ["explicit.stat_3299347043", {"id": "explicit.stat_3372524247"}]}, DATA)
    assert out["query"]["query"]["stats"][0]["filters"] == [
        {"id": "explicit.stat_3299347043", "disabled": False},
        {"id": "explicit.stat_3372524247", "disabled": False},
    ]
    assert "value" not in out["resolved_stats"][0]
    with_min = build_trade_query({"stats": [{"id": "explicit.stat_3299347043", "min": 70}]}, DATA)
    assert with_min["query"]["query"]["stats"][0]["filters"][0]["value"] == {"min": 70}


# --- 3. fuzzy matching ------------------------------------------------------
def test_fuzzy_match_needs_every_whole_word():
    assert "error" in resolve_stat("Güce +10", DATA["stats"])
    assert "error" in resolve_stat("10% reduced Movement Speed", DATA["stats"])
    # Whole words only: 'fir' is not 'fire'. Known abbreviations ('res', 'resist') are expanded.
    assert "error" in resolve_stat("fir resistance", DATA["stats"])
    for loose in ("fire resistance", "fire resist", "fire res", "fire res 30", "Fire Resistances 30%"):
        hit = resolve_stat(loose, DATA["stats"])
        assert hit["id"] == "explicit.stat_3372524247" and hit["exact"] is False, loose


def test_untranslated_non_ascii_text_is_unresolved_not_guessed():
    out = build_trade_query({"stats": ["Güce +10", "Ateş Fire Resistance 10%", "10% reduced Movement Speed"]}, DATA)
    assert out["unresolved"] == [
        "stat: Güce +10", "stat: Ateş Fire Resistance 10%", "stat: 10% reduced Movement Speed",
    ]
    assert out["resolved_stats"] == []


# --- 4. numbers in mod text -------------------------------------------------
def test_first_number_reads_ranges_and_rolled_values():
    assert first_number("Adds (5-8) to (10-14) Fire Damage") == 7.5
    assert first_number("Adds 10(8-12) to 20(15-22) Fire Damage") == 15
    assert first_number("+(10-15)% to Fire Resistance") == 10
    assert first_number("+32(30-35)% to Fire Resistance") == 32
    assert first_number("-10% to Fire Resistance") == -10
    assert first_number("-(10-5)% to Fire Resistance") == -10
    assert first_number("5-8 added damage") == 5
    assert normalize_mod_text("Adds 10(8-12) to 20(15-22) Fire Damage") == "adds # to # fire damage"
    out = build_trade_query({"stats": ["Adds 10(8-12) to 20(15-22) Fire Damage"]}, DATA)
    assert out["query"]["query"]["stats"][0]["filters"] == [
        {"id": "explicit.stat_709508406", "disabled": False, "value": {"min": 15}}
    ]


# --- 5. '%' is part of the stat ---------------------------------------------
def test_percent_mismatch_is_never_an_exact_match():
    hit = resolve_stat("20% to Spirit", DATA["stats"])
    assert hit.get("exact") is not True
    assert resolve_stat("+20 to Spirit", DATA["stats"])["exact"] is True
    assert resolve_stat("to Fire Resistance 30%", DATA["stats"])["exact"] is True


# --- 6. Ctrl+C suffixes -----------------------------------------------------
def test_copy_suffix_becomes_the_stat_type():
    out = build_trade_query(
        {"stats": ["+30 to maximum Life (implicit)", "+25 to maximum Life (rune)", "+40 to maximum Life"]}, DATA
    )
    assert _stat_ids(out) == ["implicit.stat_3299347043", "rune.stat_3299347043", "explicit.stat_3299347043"]
    assert out["unresolved"] == []
    assert [s["exact"] for s in out["resolved_stats"]] == [True, True, True]
    assert out["resolved_stats"][1]["type"] == "augment"
    assert out["query"]["query"]["stats"][0]["filters"][0]["value"] == {"min": 30}
    # A type the caller gave wins over the suffix; an unknown suffixed type stays unresolved.
    forced = build_trade_query({"stats": [{"text": "+30 to maximum Life (implicit)", "type": "explicit"}]}, DATA)
    assert _stat_ids(forced) == ["explicit.stat_3299347043"]
    missing = build_trade_query({"stats": ["+30 to maximum Life (desecrated)"]}, DATA)
    assert missing["unresolved"] == ["stat: +30 to maximum Life (desecrated)"]
    for suffix in ("enchant", "fractured", "desecrated", "crafted"):
        assert trade.split_mod_suffix(f"+30 to maximum Life ({suffix})") == ("+30 to maximum Life", suffix)
    for suffix in ("rune", "Rune", "augment"):
        assert trade.split_mod_suffix(f"+30 to maximum Life ({suffix})") == ("+30 to maximum Life", "augment")


def test_rune_is_the_trade_sites_augment_type():
    # 'rune' (what Ctrl+C and callers say) and 'augment' (what the live entries say) are one type.
    for stat_type in ("rune", "Rune", "augment"):
        hit = resolve_stat("+25 to maximum Life", DATA["stats"], stat_type)
        assert hit["id"] == "rune.stat_3299347043" and hit["type"] == "augment", stat_type
    # An older saved copy that still types the entries 'rune' resolves the same way.
    old = [{"id": "rune", "entries": [{"id": "rune.stat_1", "text": "# to maximum Life", "type": "rune"}]}]
    assert resolve_stat("+25 to maximum Life", old, "augment")["id"] == "rune.stat_1"
    # IDs of every live group are recognised as IDs, not read as mod text.
    assert trade.is_stat_id("rune.stat_3299347043") and trade.is_stat_id("sanctum.stat_3128852541")
    out = build_trade_query({"stats": ["rune.stat_3299347043", "sanctum.stat_3128852541"]}, DATA)
    assert _stat_ids(out) == ["rune.stat_3299347043", "sanctum.stat_3128852541"]
    assert set(trade.STAT_TYPES) >= {"augment", "sanctum", "desecrated", "skill"} and "rune" not in trade.STAT_TYPES


# --- 10. loose shorthand is used only when it can mean one stat --------------------------
def test_loose_text_never_puts_a_wrong_mod_in_the_link():
    out = build_trade_query({"stats": ["physical damage", "life", "all res 10", "20% to Spirit"]}, DATA)
    assert out["query"]["query"]["stats"] == [] and out["resolved_stats"] == []
    assert "stat_" not in unquote(out["url"])
    assert out["unresolved"] == ["stat: physical damage", "stat: life", "stat: all res 10", "stat: 20% to Spirit"]
    by_request = {c["requested"]: [x["text"] for x in c["candidates"]] for c in out["stat_candidates"]}
    assert by_request["physical damage"][:2] == ["#% increased Physical Damage", "Adds # to # Physical Damage"]
    assert by_request["life"][:2] == ["# to maximum Life", "#% increased maximum Life"]
    assert "#% to all Elemental Resistances" in by_request["all res 10"]
    assert by_request["20% to Spirit"][0] == "# to Spirit"
    # Each candidate carries the id and type needed to ask again.
    first = out["stat_candidates"][0]["candidates"][0]
    assert first == {"id": "explicit.stat_1509134228", "text": "#% increased Physical Damage", "type": "explicit"}
    assert any("Candidates for 'life'" in w and "explicit.stat_3299347043" in w for w in out["warnings"])
    # The retry with a candidate's exact text (or id) resolves.
    again = build_trade_query({"stats": ["# to maximum Life", "explicit.stat_1509134228"]}, DATA)
    assert _stat_ids(again) == ["explicit.stat_3299347043", "explicit.stat_1509134228"] and again["unresolved"] == []


@pytest.mark.parametrize(
    ("text", "stat_id", "value"),
    [
        ("movement speed 30%", "explicit.stat_2250533757", {"min": 30}),
        ("movement speed", "explicit.stat_2250533757", None),
        ("ms 30", "explicit.stat_2250533757", {"min": 30}),
        ("life 80", "explicit.stat_3299347043", {"min": 80}),
        ("life 8%", "explicit.stat_983749596", {"min": 8}),
        ("increased life", "explicit.stat_983749596", None),
        ("physical damage 30%", "explicit.stat_1509134228", {"min": 30}),
        ("physical damage 10", "explicit.stat_1940865751", {"min": 10}),
        ("attack speed", "explicit.stat_681332047", None),
        ("less movement speed 10%", "explicit.stat_2146799605", {"min": 10}),
        ("elemental resistances 12%", "explicit.stat_2901986750", {"min": 12}),
        ("Life Recharges", "explicit.stat_3971919056", None),
    ],
)
def test_unambiguous_shorthand_resolves_to_the_common_stat(text: str, stat_id: str, value: dict | None):
    out = build_trade_query({"stats": [text]}, DATA)
    assert _stat_ids(out) == [stat_id], text
    assert out["query"]["query"]["stats"][0]["filters"][0].get("value") == value, text
    assert out["unresolved"] == [], text


def test_shorthand_fuzzy_warning_and_weapon_local_twin():
    fuzzy = build_trade_query({"stats": ["movement speed 30%"]}, DATA)
    assert fuzzy["resolved_stats"][0]["exact"] is False
    assert any("not exact stat text" in w for w in fuzzy["warnings"])
    # On a weapon the shorthand follows the same local-twin rule as exact text.
    sword = build_trade_query({"category": "Two-Handed Sword", "stats": ["attack speed 10"]}, DATA)
    assert _stat_ids(sword) == ["explicit.stat_210067635"]


def test_shorthand_without_a_type_stays_with_item_mods():
    # 'all res' is word for word the Sanctum relic stat; a ring search must not get that filter.
    out = build_trade_query({"stats": ["all resistances 10%"]}, DATA)
    assert out["query"]["query"]["stats"] == [] and out["unresolved"] == ["stat: all resistances 10%"]
    typed = build_trade_query({"stats": [{"text": "all resistances 10%", "type": "sanctum"}]}, DATA)
    assert _stat_ids(typed) == ["sanctum.stat_3128852541"]
    # A pseudo total asked for with a missing '%' is the only stat it can mean, but it is not exact.
    pseudo = resolve_stat("total to Fire Resistance 30", DATA["stats"], "pseudo")
    assert pseudo["id"] == "pseudo.pseudo_total_fire_resistance" and pseudo["exact"] is False
    assert resolve_stat("+30% total to Fire Resistance", DATA["stats"], "pseudo")["exact"] is True
    # Only one stat has the word at all, and the query is half of it or more.
    assert resolve_stat("pinning damage", DATA["stats"])["id"] == "explicit.stat_2041668411"
    assert resolve_stat("pinning", DATA["stats"]).get("ambiguous") is True


# --- 11. one text, several stat IDs --------------------------------------------------------
def test_same_text_stats_are_searched_as_either_one():
    out = build_trade_query({"category": "ring", "stats": ["+30 to Spirit", "+80 to maximum Life"]}, DATA)
    stats = _decoded_payload(out["url"])["query"]["stats"]
    assert stats == [
        {"type": "and", "filters": [{"id": "explicit.stat_3299347043", "disabled": False, "value": {"min": 80}}],
         "disabled": False},
        {
            "type": "count", "value": {"min": 1}, "disabled": False,
            "filters": [
                {"id": "explicit.stat_3981240776", "disabled": False, "value": {"min": 30}},
                {"id": "explicit.stat_2704225257", "disabled": False, "value": {"min": 30}},
            ],
        },
    ]
    spirit = out["resolved_stats"][0]
    assert spirit["exact"] is True and spirit["same_text_stats"] == 2
    assert spirit["ids"] == ["explicit.stat_3981240776", "explicit.stat_2704225257"]
    assert "2 stats" in spirit["note"]
    assert "ids" not in out["resolved_stats"][1]
    # Each such mod gets its own group; min and max stay on every member.
    two = build_trade_query(
        {"stats": [{"text": "# to Spirit", "min": 20, "max": 40}, "15% increased Spirit", "spirit 30 (rune)"]}, DATA
    )
    groups = two["query"]["query"]["stats"]
    assert [g["type"] for g in groups] == ["count", "count", "count"]
    assert [f["value"] for f in groups[0]["filters"]] == [{"min": 20, "max": 40}] * 2
    assert [f["id"] for f in groups[1]["filters"]] == ["explicit.stat_3984865854", "explicit.stat_1416406066"]
    assert [f["id"] for f in groups[2]["filters"]] == ["rune.stat_3981240776", "rune.stat_2704225257"]
    # An ID names one stat only.
    by_id = build_trade_query({"stats": ["explicit.stat_2704225257"]}, DATA)
    assert _stat_ids(by_id) == ["explicit.stat_2704225257"] and "ids" not in by_id["resolved_stats"][0]


# --- 12. the value is read where the stat has its '#' ------------------------------------
@pytest.mark.parametrize(
    ("text", "stat_id", "value"),
    [
        ("Every 3 seconds, Consume a nearby Corpse to Recover 20% of maximum Life", "explicit.stat_3764198549", {"min": 20}),
        ("+1 to Maximum Spirit per 25 Maximum Life", "explicit.stat_1345486764", {"min": 25}),
        ("Gain 0% to 40% increased Movement Speed at random when Hit, until Hit again", "explicit.stat_796381300", {"min": 40}),
        ("Skills reserve 50% less Spirit", "explicit.stat_2838161567", None),
        ("Adds 3 to 7 Physical Damage to Attacks", "explicit.stat_3032590688", {"min": 5}),
        ("total maximum Life 60", "pseudo.pseudo_total_life", {"min": 60}),
    ],
)
def test_value_comes_from_the_placeholder_not_the_first_number(text: str, stat_id: str, value: dict | None):
    out = build_trade_query({"stats": [text]}, DATA)
    assert _stat_ids(out) == [stat_id], text
    assert out["query"]["query"]["stats"][0]["filters"][0].get("value") == value, text
    assert out["resolved_stats"][0]["exact"] is True, text


def test_first_number_placeholder_edge_cases():
    template = "Every 3 seconds, Consume a nearby Corpse to Recover #% of maximum Life"
    assert first_number("Every 3 seconds, Consume a nearby Corpse to Recover 20% of maximum Life", template) == 20
    # The text without its value has none; the stat's own 3 is never taken for it.
    assert first_number("Every 3 seconds, Consume a nearby Corpse to Recover % of maximum Life", template) is None
    assert first_number("Adds 10(8-12) to 20(15-22) Fire Damage", "Adds # to # Fire Damage") == 15
    assert first_number("-10% to Fire Resistance", "#% to Fire Resistance") == -10
    assert first_number("Skills reserve 50% less Spirit", "Skills reserve 50% less Spirit") is None


# --- 13. small input rules -------------------------------------------------------------------
def test_league_names_match_without_regard_to_case():
    out = build_trade_query({"league": "standard", "category": "ring"}, DATA)
    assert out["league"] == "Standard" and out["unresolved"] == []
    assert "/poe2/Standard?q=" in out["url"]
    assert build_trade_query({"league": "HC CONQUERORS OF WRAECLAST"}, DATA)["league"] == "HC Conquerors of Wraeclast"


def test_negative_max_price_is_rejected():
    out = build_trade_query({"category": "ring", "max_price": -5}, DATA)
    assert out["unresolved"] == ["max_price: -5"]
    assert "trade_filters" not in out["query"]["query"]["filters"]
    assert any("cannot be negative" in w for w in out["warnings"])
    free = build_trade_query({"category": "ring", "max_price": 0}, DATA)
    assert free["query"]["query"]["filters"]["trade_filters"]["filters"]["price"] == {"max": 0, "option": "exalted"}
    assert trade.split_mod_suffix("12% increased Attack Speed (Local)") == ("12% increased Attack Speed (Local)", None)


# --- 7. dropped filters are reported ----------------------------------------
def test_unknown_item_name_keeps_a_valid_base_type():
    out = build_trade_query({"item_name": "Nope", "base_type": "Corroded Blade"}, DATA)
    assert out["query"]["query"]["type"] == "Corroded Blade"
    assert "name" not in out["query"]["query"]
    assert out["unresolved"] == ["item_name: Nope"]
    both = build_trade_query({"item_name": "Nope", "base_type": "Nada"}, DATA)
    assert both["unresolved"] == ["item_name: Nope", "base_type: Nada"]


def test_invalid_league_is_unresolved():
    out = build_trade_query({"league": "Settlers", "category": "ring"}, DATA)
    assert out["unresolved"] == ["league: Settlers"]
    assert any("not an active trade league" in w for w in out["warnings"])
    assert build_trade_query({"league": "Standard"}, DATA)["unresolved"] == []


def test_negative_numeric_filters_are_rejected_like_a_negative_price():
    spec = {
        "category": "ring", "max_armour": -1, "min_evasion": "-5", "min_pdps": -0.5, "max_level": -3,
        "min_item_level": -1, "max_price": -2, "min_energy_shield": 10, "max_spirit": 0,
        "stats": [{"text": "+#% to Fire Resistance", "min": -10}],
    }
    out = build_trade_query(spec, DATA)
    filters = out["query"]["query"]["filters"]
    assert filters["equipment_filters"]["filters"] == {"es": {"min": 10}, "spirit": {"max": 0}}
    assert "req_filters" not in filters and "trade_filters" not in filters
    assert "ilvl" not in filters["type_filters"]["filters"]
    assert "-1" not in out["url"].split("?q=")[1].replace("-10", "")
    for label in ("max_armour: -1", "min_evasion: '-5'", "min_pdps: -0.5", "max_level: -3",
                  "min_item_level: -1", "max_price: -2"):
        assert label in out["unresolved"], label
    assert sum("cannot be negative" in w for w in out["warnings"]) == 6
    # A mod value may be negative: '-10% to Fire Resistance' is a real roll
    assert out["query"]["query"]["stats"][0]["filters"][0]["value"] == {"min": -10}


def _link(monkeypatch, spec, data):
    async def fake_load(*_a, **_k):
        if isinstance(data, Exception):
            raise data
        return data

    monkeypatch.setattr(trade, "load_trade_data", fake_load)
    return asyncio.run(trade.build_trade_search_link(spec))


def test_trade_link_is_withheld_for_an_unknown_league(monkeypatch):
    out = _link(monkeypatch, {"league": "nosuchleague", "category": "ring"}, DATA)
    assert "url" not in out and "query" not in out
    assert out["error"] == "unknown_league" and out["league"] == "nosuchleague"
    assert out["valid_leagues"] == sorted(lg["id"] for lg in DATA["leagues"])
    assert "nosuchleague" in out["message"] and "Conquerors of Wraeclast" in out["message"]
    # A known league, in any letter case, and the default league still give a link
    assert "/Standard?q=" in _link(monkeypatch, {"league": "standard", "category": "ring"}, DATA)["url"]
    assert "/Conquerors%20of%20Wraeclast?q=" in _link(monkeypatch, {"category": "ring"}, DATA)["url"]


def test_trade_link_keeps_the_warning_when_the_league_list_is_unavailable(monkeypatch):
    for leagues in ([], None, [{"realm": "poe2"}]):
        out = _link(monkeypatch, {"league": "nosuchleague", "category": "ring"}, {**DATA, "leagues": leagues})
        assert "/nosuchleague?q=" in out["url"] and "error" not in out
        assert any("could not be checked" in w for w in out["warnings"])
        assert out["unresolved"] == ["league: nosuchleague"]
    assert "Could not load" in _link(monkeypatch, {"league": "x"}, RuntimeError("offline"))["error"]


# --- 8. input hardening -----------------------------------------------------
def test_bad_input_types_are_reported_not_raised():
    out = build_trade_query(
        {
            "category": 5,
            "item_name": ["Greentusk"],
            "base_type": {"x": 1},
            "league": 7,
            "status": ["online"],
            "stats": [None, 42, ["x"], {"text": 9}, {"text": "+60 to maximum Life", "type": 3}],
        },
        DATA,
    )
    assert out["league"] == "Conquerors of Wraeclast"
    assert out["query"]["query"]["status"] == {"option": "available"}
    assert _stat_ids(out) == ["explicit.stat_3299347043"]
    for label in ("category: 5", "item_name: ['Greentusk']", "base_type: {'x': 1}", "league: 7",
                  "stat: None", "stat: 42", "stat: ['x']", "stat: 9"):
        assert label in out["unresolved"], label
    assert build_trade_query({"stats": 5}, DATA)["unresolved"] == ["stats: 5"]
    assert _stat_ids(build_trade_query({"stats": "+60 to maximum Life"}, DATA)) == ["explicit.stat_3299347043"]
    assert build_trade_query(None, DATA)["unresolved"] == ["spec: None"]


def test_numbers_are_coerced_or_rejected():
    out = build_trade_query(
        {
            "min_pdps": "450",
            "max_pdps": float("inf"),
            "min_item_level": float("nan"),
            "max_level": "abc",
            "max_price": True,
            "stats": [
                {"text": "+10 to maximum Life", "min": "50", "max": "90.5"},
                {"text": "+10% to Fire Resistance", "min": float("nan")},
                {"text": "12% increased Movement Speed", "max": "lots"},
            ],
        },
        DATA,
    )
    q = out["query"]["query"]
    assert q["filters"] == {"equipment_filters": {"filters": {"pdps": {"min": 450}}, "disabled": False}}
    values = [f.get("value") for f in q["stats"][0]["filters"]]
    assert values == [{"min": 50, "max": 90.5}, {"min": 10}, None]
    assert out["unresolved"] == [
        "min_item_level: nan", "max_pdps: inf", "max_level: 'abc'", "max_price: True",
        "stat min (+10% to Fire Resistance): nan", "stat max (12% increased Movement Speed): 'lots'",
    ]
    # Nothing non-finite reaches the URL (json.dumps would write the invalid token NaN).
    assert "NaN" not in unquote(out["url"]) and "Infinity" not in unquote(out["url"])
    assert all(not isinstance(v, float) or math.isfinite(v) for f in values if f for v in f.values())


def test_league_name_is_fully_percent_encoded():
    data = {**DATA, "leagues": [{"id": "A/B League?x", "realm": "poe2"}]}
    out = build_trade_query({"league": "A/B League?x"}, data)
    assert out["url"].startswith("https://www.pathofexile.com/trade2/search/poe2/A%2FB%20League%3Fx?q=")


# --- 9. trade data cache on disk --------------------------------------------
class _FakeResponse:
    def __init__(self, body, status=200):
        self._body, self.status_code = body, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._body


def _fake_client(monkeypatch, responder):
    """Replace httpx.AsyncClient inside the trade module; returns the list of requested URLs."""
    calls: list[str] = []

    class Client:
        def __init__(self, *args, **kwargs):
            self.headers = kwargs.get("headers")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            calls.append(url)
            return responder(url)

    monkeypatch.setattr(trade.httpx, "AsyncClient", Client)
    monkeypatch.setattr(trade, "_data_cache", {})
    return calls


def _ok(url):
    kind = url.rsplit("/", 1)[1]
    return _FakeResponse({"result": [{"id": f"{kind}-row"}]})


def _down(url):
    raise RuntimeError("network down")


def test_trade_data_is_saved_to_disk_and_reused_by_a_fresh_process(monkeypatch, tmp_path):
    path = tmp_path / "data" / "trade_data_cache.json"
    calls = _fake_client(monkeypatch, _ok)
    first = asyncio.run(trade.load_trade_data(cache_path=path))
    assert len(calls) == 4 and path.exists()
    assert first == {k: [{"id": f"{k}-row"}] for k in trade.DATA_KINDS}
    assert list(path.parent.iterdir()) == [path]  # no temp file left behind

    monkeypatch.setattr(trade, "_data_cache", {})  # what a new process starts with
    second = asyncio.run(trade.load_trade_data(cache_path=path))
    assert second == first and len(calls) == 4
    assert "stale_data" not in second and trade.last_load_stale is False


def test_expired_disk_cache_is_refetched(monkeypatch, tmp_path):
    path = tmp_path / "cache.json"
    calls = _fake_client(monkeypatch, _ok)
    asyncio.run(trade.load_trade_data(cache_path=path))
    saved = json.loads(path.read_text(encoding="utf-8"))
    for entry in saved["kinds"].values():
        entry["fetched_at"] = time.time() - trade.DATA_TTL_SECONDS - 60
        entry["result"] = [{"id": "old"}]
    path.write_text(json.dumps(saved), encoding="utf-8")
    monkeypatch.setattr(trade, "_data_cache", {})
    out = asyncio.run(trade.load_trade_data(cache_path=path))
    assert len(calls) == 8 and out["stats"] == [{"id": "stats-row"}]


def test_stale_disk_copy_is_used_when_the_fetch_fails(monkeypatch, tmp_path):
    path = tmp_path / "cache.json"
    old = time.time() - trade.DATA_TTL_SECONDS - 3600
    path.write_text(
        json.dumps({"kinds": {k: {"fetched_at": old, "result": [{"id": f"old-{k}"}]} for k in trade.DATA_KINDS}}),
        encoding="utf-8",
    )
    calls = _fake_client(monkeypatch, _down)
    out = asyncio.run(trade.load_trade_data(cache_path=path))
    assert out["stats"] == [{"id": "old-stats"}]
    assert out["stale_data"]["kinds"] == sorted(trade.DATA_KINDS)
    assert out["stale_data"]["age_hours"] == 7.0 and "network down" in out["stale_data"]["reason"]
    assert trade.last_load_stale is True
    assert len(calls) == 1  # stops at the first failure
    # The next call (even from a new process) does not hit the network again straight away.
    monkeypatch.setattr(trade, "_data_cache", {})
    again = asyncio.run(trade.load_trade_data(cache_path=path))
    assert "stale_data" in again and len(calls) == 1
    # The stale state reaches the caller of the link builder.
    link = build_trade_query({"category": "ring"}, {**DATA, "stale_data": out["stale_data"]})
    assert link["stale_data"] == out["stale_data"]
    assert any("saved trade data" in w for w in link["warnings"])
    assert "stale_data" not in build_trade_query({"category": "ring"}, DATA)


def test_fetch_failure_without_any_copy_still_raises(monkeypatch, tmp_path):
    _fake_client(monkeypatch, _down)
    with pytest.raises(RuntimeError, match="network down"):
        asyncio.run(trade.load_trade_data(cache_path=tmp_path / "cache.json"))
    assert not (tmp_path / "cache.json").exists()


@pytest.mark.parametrize("body", [{"result": []}, {}, {"error": "x"}, ["not", "a", "dict"]])
def test_empty_result_is_never_cached(monkeypatch, tmp_path, body):
    path = tmp_path / "cache.json"
    _fake_client(monkeypatch, lambda url: _FakeResponse(body))
    with pytest.raises(ValueError):
        asyncio.run(trade.load_trade_data(cache_path=path))
    assert trade._data_cache == {} and not path.exists()


def test_corrupt_cache_file_is_ignored(monkeypatch, tmp_path):
    path = tmp_path / "cache.json"
    path.write_text("{not json", encoding="utf-8")
    calls = _fake_client(monkeypatch, _ok)
    out = asyncio.run(trade.load_trade_data(cache_path=path))
    assert len(calls) == 4 and out["leagues"] == [{"id": "leagues-row"}]
    assert json.loads(path.read_text(encoding="utf-8"))["kinds"].keys() == set(trade.DATA_KINDS)


def test_default_cache_path_is_git_ignored_backend_data():
    assert trade.DATA_CACHE_PATH.name == "trade_data_cache.json"
    assert trade.DATA_CACHE_PATH.parent == Path(trade.__file__).resolve().parents[2] / "data"
    ignore = (Path(trade.__file__).resolve().parents[3] / ".gitignore").read_text(encoding="utf-8")
    assert "backend/data/trade_data_cache.json" in ignore


# --- 10. User-Agent ---------------------------------------------------------
def test_user_agent_has_the_shape_ggg_asks_for():
    agent = trade.HEADERS["User-Agent"]
    assert re.fullmatch(
        r"PathOfAssistant/\d+\.\d+\.\d+ \(contact: https://github\.com/ariftahab/path-of-assistant/issues\)", agent
    )
    assert "oauth" not in agent.lower() and "@" not in agent
    main_py = (Path(trade.__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert f'version="{trade.APP_VERSION}"' in main_py
