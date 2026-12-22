from __future__ import annotations

from pathlib import Path

from app.item_compare import compare_item_against_build
from app.pob_parser import _parse_pob_item_block
from app.weapon_dps import load_weapon_bases, weapon_dps_from_base

# Expected numbers are Path of Building 2's own item tooltip values for the same items.
EMPYREAN_SIEGE_MODS = [
    "Rune: Lesser Storm Rune",
    "Rune: Desert Rune",
    "Adds 7 to 11 Fire Damage",
    "Adds 1 to 10 Lightning Damage",
    "Bonded: 30% increased Ignite Magnitude",
    "Bonded: 30% increased Magnitude of Shock you inflict",
    "17% increased Physical Damage",
    "Adds 1 to 6 Lightning Damage",
    "+16 to Accuracy Rating",
    "29% increased Elemental Damage with Attacks",
    "7% increased Attack Speed",
    "Gain 4 Mana per enemy killed",
]

POB_XML_SIEGE = """Rarity: RARE
Empyrean Siege
Recurve Bow
Unique ID: 1ec9b99c
Item Level: 18
Quality: 8
Sockets: S S
Rune: Lesser Storm Rune
Rune: Desert Rune
LevelReq: 16
Implicits: 4
{enchant}{rune}Adds 7 to 11 Fire Damage
{enchant}{rune}Adds 1 to 10 Lightning Damage
{enchant}{rune}Bonded: 30% increased Ignite Magnitude
{enchant}{rune}Bonded: 30% increased Magnitude of Shock you inflict
17% increased Physical Damage
Adds 1 to 6 Lightning Damage
+16 to Accuracy Rating
29% increased Elemental Damage with Attacks
7% increased Attack Speed
Gain 4 Mana per enemy killed
"""

TURKISH_SULPHUR_BREEZE = """Eşya Sınıfı: Yay
Nadirlik: Nadir
Kükürt Esinti
Çift Kirişli Yay
--------
Fiziksel Hasar: 24-43 (augmented)
Ateş Hasarı: 9-18 (fire)
Kritik Vuruş Şansı: 5.00%
Saniye Başına Saldırı: 1.29 (augmented)
--------
Gerektirdiği: Seviye 28, 52 Çvk
--------
Eşya Seviyesi: 28
--------
Adds 5(4-6) to 8(7-11) Physical Damage
İsabet oranına +75(61-84)
Adds 9(7-11) to 18(13-19) Fire Damage
Saldırı hızında %12(11-13) artış
Tüm atış yeteneklerinin seviyesine +1
"""


def test_weapon_dps_matches_pob2_for_an_imported_bow():
    dps = weapon_dps_from_base("Recurve Bow", EMPYREAN_SIEGE_MODS, quality=8)
    assert dps["physical_min"] == 19 and dps["physical_max"] == 39
    assert dps["attacks_per_second"] == 1.18
    assert dps["physical_dps"] == 34.22
    assert dps["elemental_dps"] == 21.24
    assert dps["total_dps"] == 55.46
    assert dps["critical_hit_chance_pct"] == 5.0


def test_weapon_dps_matches_pob2_for_added_phys_and_attack_speed():
    mods = [
        "Adds 5 to 8 Physical Damage",
        "+75 to Accuracy Rating",
        "Adds 9 to 18 Fire Damage",
        "12% increased Attack Speed",
        "+1 to Level of all Projectile Skills",
    ]
    dps = weapon_dps_from_base("Dualstring Bow", mods, quality=0)
    assert dps["total_dps"] == 60.63
    assert dps["physical_dps"] == 43.22


def test_weapon_dps_handles_crit_reduced_speed_and_unknown_bases():
    mods = ["+1.5% to Critical Hit Chance", "20% increased Critical Hit Chance", "10% reduced Attack Speed"]
    dps = weapon_dps_from_base("Recurve Bow", mods)
    assert dps["critical_hit_chance_pct"] == 7.8
    assert dps["attacks_per_second"] == 0.99
    assert weapon_dps_from_base("Not A Real Base", []) is None
    assert weapon_dps_from_base("", []) is None


def test_pob_item_block_keeps_quality_and_every_mod():
    item = _parse_pob_item_block(POB_XML_SIEGE)
    assert item["quality"] == 8
    assert item["base_type"] == "Recurve Bow"
    # 4 rune-granted and 6 own mods; the two "Rune: <name>" lines name the runes, they are not mods
    assert len(item["modifiers"]) == 10
    assert not any(m.startswith("Rune:") for m in item["modifiers"])
    assert item["runes"] == ["Lesser Storm Rune", "Desert Rune"]
    assert len(item["rune_mods"]) == 4 and item["sockets"] == 2


def test_turkish_item_compares_against_imported_bow_by_weapon_dps():
    build = {
        "variants": [
            {
                "items": [
                    {
                        "slot": "mainHand",
                        "name": "Empyrean Siege",
                        "item_class": "Recurve Bow",
                        "base_type": "Recurve Bow",
                        "quality": 8,
                        "rarity": "Rare",
                        "stats": [],
                        "modifiers": EMPYREAN_SIEGE_MODS,
                    }
                ]
            }
        ]
    }
    res = compare_item_against_build(TURKISH_SULPHUR_BREEZE, loaded_build=build)
    assert res["matched_slot"] == "mainHand"
    assert res["equipped"]["metrics"]["dps"]["total_dps"] == 55.46
    assert res["deltas"]["dps"]["candidate_total"] == 60.63
    assert res["deltas"]["dps"]["pct"] == 9.3
    assert res["verdict"] == "upgrade"
    assert "+9.3% Weapon DPS" in res["summary"]


def test_older_imports_without_base_type_fall_back_to_item_class():
    build = {
        "variants": [
            {
                "items": [
                    {
                        "slot": "mainHand",
                        "name": "Empyrean Siege",
                        "item_class": "Recurve Bow",
                        "stats": [],
                        "modifiers": EMPYREAN_SIEGE_MODS,
                    }
                ]
            }
        ]
    }
    res = compare_item_against_build(TURKISH_SULPHUR_BREEZE, loaded_build=build)
    # No quality stored on older imports: counted as 0%
    assert res["equipped"]["metrics"]["dps"]["physical_max"] == 36
    assert "dps" in res["deltas"]


def test_overlay_compare_gets_its_own_prompt_block():
    from app.agent import _format_overlay_compare_block

    block = _format_overlay_compare_block(
        [{"kind": "item", "data": {"source": "overlay_compare", "deltas": {"dps": {"pct": 9.3}}}}]
    )
    assert "IN-GAME ITEM SWAP COMPARISON" in block
    assert '"pct": 9.3' in block
    assert "overlay_compare" not in block
    assert "Explain specifically WHY" not in block


def test_quality_multiplies_local_increased_physical_damage():
    # PoB2 Item.lua: round(min * (1 + physInc / 100) * (1 + quality / 100)); adding the two
    # percentages instead (170%) would give 41-84 here.
    dps = weapon_dps_from_base("Recurve Bow", ["150% increased Physical Damage"], quality=20)
    assert (dps["physical_min"], dps["physical_max"]) == (45, 93)
    assert dps["physical_dps"] == 75.9
    plain = weapon_dps_from_base("Recurve Bow", ["150% increased Physical Damage"], quality=0)
    assert (plain["physical_min"], plain["physical_max"]) == (38, 78)
    only_quality = weapon_dps_from_base("Recurve Bow", [], quality=20)
    assert (only_quality["physical_min"], only_quality["physical_max"]) == (18, 37)


def test_pob_range_lines_resolve_to_the_rolled_value():
    from app.weapon_dps import resolve_pob_range

    assert resolve_pob_range("{range:0.5}(120-160)% increased Physical Damage") == "140% increased Physical Damage"
    assert resolve_pob_range("{range:1}(120-160)% increased Physical Damage") == "160% increased Physical Damage"
    assert resolve_pob_range("{range:0}{crafted}(120-160)% increased Physical Damage") == (
        "{crafted}120% increased Physical Damage"
    )
    # min + range * (max - min), rounded half away from zero like PoB2
    assert resolve_pob_range("{range:0.5}Adds (5-8) to (10-15) Physical Damage") == "Adds 7 to 13 Physical Damage"
    assert resolve_pob_range("{range:0.25,0.75}Adds (4-8) to (10-18) Fire Damage") == "Adds 5 to 16 Fire Damage"
    assert resolve_pob_range("{range:0.5}+(1.5-2.5)% to Critical Hit Chance") == "+2% to Critical Hit Chance"
    assert resolve_pob_range("{range:0.3}+(1.5-2.5)% to Critical Hit Chance") == "+1.8% to Critical Hit Chance"
    assert resolve_pob_range("{range:0.5}(-10-0)% increased Attack Speed") == "5% reduced Attack Speed"
    # No {range} tag: PoB2's default roll (0.5). No range: untouched, tags included.
    assert resolve_pob_range("(10-20)% increased Attack Speed") == "15% increased Attack Speed"
    assert resolve_pob_range("{crafted}17% increased Physical Damage") == "{crafted}17% increased Physical Damage"
    assert resolve_pob_range("Adds 5(4-6) to 8(7-11) Physical Damage") == "Adds 5(4-6) to 8(7-11) Physical Damage"


def test_pob_item_with_range_lines_counts_them_in_the_weapon_dps():
    block = (
        "Rarity: UNIQUE\nTest Unique\nRecurve Bow\nQuality: 20\nImplicits: 0\n"
        "{range:0.5}(120-160)% increased Physical Damage\n"
        "{range:1}(5-10)% increased Attack Speed\n"
    )
    item = _parse_pob_item_block(block)
    assert item["modifiers"] == ["140% increased Physical Damage", "10% increased Attack Speed"]
    dps = weapon_dps_from_base(item["base_type"], item["modifiers"], item["quality"])
    # 15-31 base * 2.4 * 1.2 = 43.2-89.28; 1.1 aps * 1.1 = 1.21
    assert (dps["physical_min"], dps["physical_max"]) == (43, 89)
    assert dps["attacks_per_second"] == 1.21
    # The raw PoB line works too
    raw = weapon_dps_from_base("Recurve Bow", ["{range:0.5}(120-160)% increased Physical Damage"], 20)
    assert (raw["physical_min"], raw["physical_max"]) == (43, 89)


def test_load_weapon_bases_returns_empty_for_non_object_json(tmp_path: Path, monkeypatch):
    from app import weapon_dps

    path = tmp_path / "weapon_bases.json"
    path.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(weapon_dps, "WEAPON_BASES_PATH", path)
    load_weapon_bases.cache_clear()
    try:
        assert load_weapon_bases() == {}
    finally:
        load_weapon_bases.cache_clear()
