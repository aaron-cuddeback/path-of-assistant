"""Direct unit coverage for extracted _agent_types, _agent_build_format, and _agent_text helpers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import app._agent_build_format as build_fmt
import app._agent_text as agent_text
from app._agent_build_format import (
    MEMORY_NOTES_MAX_CHARS,
    fill_from_snapshot,
    flatten_loaded_build,
    format_character_memory,
    format_compact_build,
    format_gear_line,
    format_passive_tree,
    format_pob_calculated_stats,
    format_pob_details,
    format_skills,
    gem_label,
    is_traversable_main,
    item_rune_summary,
    main_skill_note,
    main_tree_node_ids,
    skill_name,
    split_item_mods,
)
from app._agent_text import (
    dedupe_sources,
    detect_class_and_nodes,
    extract_attached_pasted_items,
    extract_urls_from_text,
    format_item_value_block,
    format_not_calculated_block,
    format_overlay_compare_block,
    format_recent_history,
    format_swap_block,
    has_own_words,
    is_equip_statement,
    is_trade_url,
    malformed_trade_urls,
    parse_items_for_chat,
    pasted_item_texts,
    source_title,
    stated_class_and_nodes,
    statement_clauses,
    swap_for_prompt,
    trade_url_is_tool_shaped,
    urls_in_text,
    user_prose,
    user_states_item_ownership,
)
from app._agent_types import (
    as_obj_dict,
    as_obj_list,
    as_raw_sequence_dicts,
    as_squire_gear,
    as_str_list,
    as_str_list_map,
    dict_str,
    is_obj_dict,
    is_obj_sequence,
    is_real_number,
)
from app.passive_tree import PassiveTreeEngine


class _FakeTree(PassiveTreeEngine):
    def __init__(self, *, unknown: int = 0, total: int = 3, with_asc: bool = True) -> None:
        self.ascendancy_to_class = {"deadeye": "ranger"}
        self.class_start_ids = {"ranger": "1"}
        self.nodes = {
            "10": {"name": "Iron Reflexes", "isKeystone": True, "stats": ["Converts Evasion"]},
            "11": {"name": "Fury Bolts", "isNotable": True, "stats": ["+20% Projectile Damage"]},
            "12": {"name": "Ignored Image", "isOnlyImage": True, "isNotable": True},
            "13": {"name": "Asc Node", "ascendancyName": "Deadeye"},
            "14": {"name": "Quest Node", "isQuestReward": True},
            "15": {"name": "Short", "isNotable": True},
            "16": {"name": "Long Small Node", "isNotable": False},
        }
        self._unknown = unknown
        self._total = total
        self._with_asc = with_asc

    def canonical_id(self, nid: str) -> str:
        return nid.strip()

    def for_character(self, class_name: str = "", ascendancy: str = "") -> PassiveTreeEngine:
        _ = (class_name, ascendancy)
        return self

    def summarize_allocated(
        self,
        selected_ids: list[str],
        attribute_overrides: dict[str, list[str]] | None = None,
    ) -> dict[str, object]:
        _ = attribute_overrides
        if selected_ids == ["ws2_only"]:
            return {
                "passive_points": 4,
                "keystones": [{"name": "Swap Key", "stats": ["+10% Speed"]}],
                "notables": [],
                "small_totals": ["+5% Attack Speed"],
            }
        if selected_ids == ["ws2_empty"]:
            return {"passive_points": 1, "keystones": [], "notables": [], "small_totals": []}
        return self._default_summary()

    def _default_summary(self) -> dict[str, object]:
        asc_name = "Deadeye" if self._with_asc else ""
        asc: list[dict[str, object]] = (
            [{"name": "Tailwind", "ascendancy": asc_name, "stats": ["+8% Speed"]}]
            if self._with_asc
            else [{"name": "Nameless Asc"}]
        )
        return {
            "passive_points": 1,
            "ascendancy_points": 2,
            "ascendancy": asc,
            "keystones": [{"name": "Iron Reflexes", "stats": ["Converts Evasion"]}],
            "notables": [{"name": f"Notable {i}", "stats": ["+10% dmg"]} for i in range(62)],
            "small": [{"name": "Small A", "count": 2}, {"name": "Small B", "count": 1}],
            "small_totals": ["+10 Strength"],
            "jewel_sockets": 1,
            "unknown": self._unknown,
            "total": self._total,
        }


SAMPLE_ITEM_TEXT = (
    "Item Class: Bows\n"
    "Rarity: Rare\n"
    "Storm Song\n"
    "Recurve Bow\n"
    "--------\n"
    "Physical Damage: 50-100\n"
    "Attacks per Second: 1.50\n"
    "--------\n"
    "+20% to Fire Resistance\n"
)


def _sample_tree_fn() -> _FakeTree:
    return _FakeTree()


def _sample_memory() -> dict[str, object]:
    return {
        "class_name": "Ranger",
        "ascendancy": "Deadeye",
        "level_or_stage": "Lv 85",
        "notes": "n" * (MEMORY_NOTES_MAX_CHARS + 5),
        "main_skills": ["Lightning Arrow", "Barrage"],
        "passive_nodes": ["Iron Reflexes"],
        "equipped_items": [
            {
                "name": "Storm Song",
                "rarity": "Rare",
                "dps": {"total_dps": 412.5},
                "mods": ["+20% Fire Res", "+15% Attack Speed"],
            },
            "Raw Legacy Item",
        ],
    }


def _sample_pob_stats() -> dict[str, object]:
    return {
        "offence": {
            "dps": 12345.67,
            "dps_source": "Full DPS",
            "dps_without_barrage": 9000.0,
            "speed": 2.5,
            "crit_chance": 45,
            "crit_multiplier": 2.0,
            "hit_chance": 98,
        },
        "defence": {"life": 2500, "energy_shield": 0, "block_chance": 30, "ehp": 8500},
        "resistances": {"fire": 75, "fire_overcap": 15, "cold": 75, "lightning": None, "chaos": -20},
        "attributes": {"str": 120, "dex": 240},
    }


def _sample_pob_config() -> dict[str, object]:
    return {
        "resistance_penalty": -60,
        "enemy_level": 82,
        "enemy_is_boss": "Pinnacle",
        "inputs": {"resistancePenalty": True, "buffOnslaught": True, "usePowerCharges": True},
    }


def test_agent_types_guards_and_coercions() -> None:
    assert is_obj_dict({"a": 1}) is True
    assert is_obj_dict(["a"]) is False
    assert is_obj_sequence((1, 2)) is True
    assert is_obj_sequence("abc") is False
    assert is_real_number(3.5) is True
    assert is_real_number(True) is False
    assert as_obj_list([1, 2]) == [1, 2]
    assert as_obj_list((3, 4)) == [3, 4]
    assert as_obj_list("nope") == []
    assert as_str_list([1, "x"]) == ["1", "x"]


def test_agent_types_mappings_and_squire() -> None:
    assert as_str_list_map("bad") == {}
    assert as_str_list_map({"str": [1, 2], 99: ["skip"]}) == {"str": ["1", "2"]}
    assert as_squire_gear(None) is None
    assert as_squire_gear({"weapon": {"name": "Bow"}, "bad": "str", 1: {}}) == {"weapon": {"name": "Bow"}}
    assert dict_str({"k": "val"}, "k", "fb") == "val"
    assert dict_str({"k": ""}, "k", "fb") == "fb"
    assert as_raw_sequence_dicts(None) == []
    assert as_raw_sequence_dicts([{"a": 1}]) == [{"a": 1}]


def test_character_memory_formatting_and_trimming() -> None:
    assert format_character_memory(None) == ""
    assert format_character_memory({"unrelated": 1}) == ""
    mem = _sample_memory()
    full = format_character_memory(mem)
    assert "## PINNED CHARACTER & BUILD MEMORY" in full
    assert "Ranger / Deadeye / Lv 85" in full
    assert "[notes trimmed]" in full
    assert "[DPS: 412.5]" in full
    assert "Raw Legacy Item" in full
    trimmed = format_character_memory(mem, max_chars=120)
    assert trimmed.endswith("... [memory trimmed]")


def test_character_memory_minimal_branches() -> None:
    block = format_character_memory({"equipped_items": [{"base_type": "Jade Amulet"}]})
    assert "Jade Amulet ()" in block
    assert "Main Skills" not in block
    assert "Notable/Keystone Passives" not in block
    assert "Notes" not in block
    assert "Character:" not in block


def test_main_skill_note_variants() -> None:
    auto = main_skill_note({"auto_main_skill": {"skill": "Spark", "selected": "Arc"}})
    assert len(auto) == 1
    assert "Spark" in auto[0]
    assert "Arc" in auto[0]
    plain = main_skill_note({"main_skill": "Lightning Arrow"})
    assert plain == ["- **DPS is for:** Lightning Arrow"]
    assert main_skill_note({}) == []


def test_pob_calculated_stats_full_and_edge_cases() -> None:
    assert format_pob_calculated_stats(None, None) == []
    lines = format_pob_calculated_stats(_sample_pob_stats(), _sample_pob_config())
    joined = "\n".join(lines)
    assert "DPS: 12,345.7 (Full DPS)" in joined
    assert "DPS without Barrage: 9,000.0" in joined
    assert "Crit Damage: 200% of a hit (+100% Critical Damage Bonus)" in joined
    assert "Life: 2,500" in joined
    assert "Block: 30%" in joined
    assert "Fire: 75% (+15% overcap)" in joined
    assert "Flags: buffOnslaught, usePowerCharges" in joined


def test_pob_calculated_stats_int_str_and_empty_sections() -> None:
    stats: dict[str, object] = {"offence": {"dps": 1500, "crit_multiplier": 250}}
    joined = "\n".join(format_pob_calculated_stats(stats, {"inputs": {}}))
    assert "DPS: 1,500" in joined
    assert "Crit Damage: 250%" in joined
    assert "PoB2 Config" not in joined
    str_stats: dict[str, object] = {"offence": {"dps": "N/A", "crit_multiplier": True}}
    assert "DPS: N/A" in "\n".join(format_pob_calculated_stats(str_stats, None))


def test_flatten_loaded_build_variants() -> None:
    already = {"items": [{"name": "Bow"}]}
    assert flatten_loaded_build(already) == already
    assert flatten_loaded_build({"variants": []}) == {"variants": []}
    variants = [
        {"id": "v0", "title": "Leveling", "items": [{"name": "Short Bow"}]},
        {"id": "v1", "title": "Endgame", "skills": [{"name": "Spark"}]},
    ]
    by_idx = flatten_loaded_build({"active_variant_idx": 1, "variants": variants})
    assert by_idx["active_variant_title"] == "Endgame"
    by_bool = flatten_loaded_build({"active_variant_idx": True, "active_variant_id": "v1", "variants": variants})
    assert by_bool["skills"] == [{"name": "Spark"}]
    by_title = flatten_loaded_build({"active_variant_title": "Endgame", "variants": variants})
    assert by_title["skills"] == [{"name": "Spark"}]
    by_default = flatten_loaded_build({"active_variant_id": "missing", "variants": variants})
    assert by_default["items"] == [{"name": "Short Bow"}]


def test_skills_and_gem_labels() -> None:
    assert skill_name("ManaDrainPlayer") == "Mana Drain"
    assert skill_name("Spark") == "Spark"
    assert gem_label({"name": "Arrow", "level": 7, "quality": 12}, "Skill") == "Arrow (Lv 7, 12% quality)"
    assert gem_label({"name": "", "level": 1, "quality": 0}, "Fallback") == "Fallback"
    skills = [
        {"name": "ThornsPlayer"},
        {"name": "Lightning Arrow", "source": "Item:Voltaxic", "supports": [{"name": "Pierce", "level": 2}]},
        {"name": "Herald of Thunder", "supports": []},
    ]
    joined = "\n".join(format_skills(skills))
    assert "granted by Voltaxic" in joined
    assert "Pierce (Lv 2)" in joined
    assert "Herald of Thunder" in joined
    assert "ThornsPlayer" not in joined
    assert format_skills([{"name": "ThornsPlayer"}]) == []


def test_passive_tree_helpers_and_full_render(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build_fmt._passive_tree_mod, "get_passive_tree", _sample_tree_fn)
    tree = _FakeTree()
    assert is_traversable_main(tree, "missing") is False
    assert is_traversable_main(tree, "12") is False
    assert is_traversable_main(tree, "10") is True
    assert main_tree_node_ids([]) == []
    assert main_tree_node_ids([" 10 ", "10", "13"]) == ["10"]
    passives: dict[str, object] = {
        "selected_ids": ["10", "ws2_only"],
        "weapon_set_nodes": {"1": ["10"], "2": ["ws2_only"]},
        "active_weapon_set": "1",
        "jewels": [{"name": "Ruby"}],
    }
    out = "\n".join(format_passive_tree(passives, class_name="Ranger", ascendancy="Deadeye"))
    assert "Ascendancy (Deadeye)" in out
    assert "Weapon Set 2 only" in out
    assert "**Jewel sockets allocated:** 1" in out
    assert "Small passives:" in out


def test_passive_tree_partial_and_error_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail() -> _FakeTree:
        raise OSError("missing tree")

    monkeypatch.setattr(build_fmt._passive_tree_mod, "get_passive_tree", _fail)
    assert main_tree_node_ids(["10"]) == []
    assert format_passive_tree({"selected_ids": ["10"]}) == []
    partial = {
        "selected_ids": ["10"],
        "keystones": [{"name": "Iron Reflexes", "stats": ["No evasion"]}],
        "notables": [{"name": "Fury Bolts"}],
    }
    text = "\n".join(format_passive_tree(partial))
    assert "Passive Tree (partial" in text
    assert "Iron Reflexes" in text

    monkeypatch.setattr(
        build_fmt._passive_tree_mod,
        "get_passive_tree",
        lambda: _FakeTree(unknown=3, total=3),
    )
    assert "Passive Tree (partial" in "\n".join(format_passive_tree(partial))


def test_passive_tree_unknown_footer_and_empty_ws(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        build_fmt._passive_tree_mod,
        "get_passive_tree",
        lambda: _FakeTree(unknown=1, total=5, with_asc=False),
    )
    passives: dict[str, object] = {
        "selected_ids": ["10", "ws2_empty"],
        "weapon_set_nodes": {"1": ["10"], "2": ["ws2_empty"]},
        "active_weapon_set": "1",
    }
    text = "\n".join(format_passive_tree(passives))
    assert "1 allocated node ids are not in the local tree data" in text
    assert "- **Ascendancy:**" in text
    assert "Weapon Set 2 only" not in text


def test_item_mods_gear_line_and_rune_summary() -> None:
    item: dict[str, object] = {
        "slot": "Weapon 1",
        "node_id": "42",
        "name": "Storm Song",
        "rarity": "Rare",
        "stats": ["DPS: 300"],
        "modifiers": ["Rune: Iron Rune", "Rune: none", "+20% dmg", "+20% dmg", "+10 Life"],
        "rune_mods": ["+20% dmg"],
        "sockets": 2,
    }
    own, runes, rune_mods = split_item_mods(item)
    assert own == ["+20% dmg", "+10 Life"]
    assert runes == ["Iron Rune"]
    assert rune_mods == ["+20% dmg"]
    line = format_gear_line(item, 1, 1)
    assert "tree socket 42" in line
    assert "(+1 more mods)" in line
    assert "Runes: Iron Rune -> +20% dmg" in line
    assert item_rune_summary({"sockets": 0}) is None
    assert item_rune_summary({"sockets": 2, "runes": ["Iron Rune"]}) == {
        "sockets": 2,
        "empty_sockets": 1,
        "runes": ["Iron Rune"],
    }
    empty_line = format_gear_line({"slot": "Helm", "name": "Cap", "sockets": 1}, 2, 2)
    assert "Rune sockets: 1 (empty)" in empty_line


def test_fill_from_snapshot_and_pob_details(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    snap: dict[str, object] = {
        "items": [
            {"slot": "Weapon 1", "name": "OldBow", "modifiers": ["m1"], "runes": ["r1"], "rune_mods": ["rm1"], "sockets": 1},
            {"slot": "Ring 1", "base_type": "Ruby Ring", "modifiers": ["m2"], "runes": [], "rune_mods": [], "sockets": 0},
        ],
        "skills": [{"name": "Spark", "level": 5, "quality": 10, "supports": [{"name": "Pierce", "level": 3, "quality": 4}]}],
        "passives": {"selected_ids": ["10"], "weapon_set_nodes": {"1": ["10"]}},
        "swap_items": [{"slot": "Weapon 2", "name": "Swap"}],
        "pob_stats": {"offence": {"dps": 555, "dps_source": "Full DPS"}},
    }
    build: dict[str, object] = {
        "pob_xml_path": "b.xml",
        "local_item_names": {"Weapon 1": {"pob_name": "OldBow"}},
        "items": [
            {"slot": "Weapon 1", "name": "RenamedBow"},
            {"slot": "Ring 1", "name": "Other", "base_type": "Ruby Ring"},
            "non_dict",
        ],
        "skills": [{"name": "Spark", "supports": [{"name": "Pierce"}, {"name": "Extra"}, "raw_sub"]}, "raw_sk"],
        "passives": {"selected_ids": ["10"]},
        "pob_stats": {"offence": {"dps": 0}},
    }
    filled = fill_from_snapshot(build, snapshot_loader=lambda _p: snap)
    assert filled["swap_items"] == [{"slot": "Weapon 2", "name": "Swap"}]
    assert as_obj_dict(as_obj_dict(filled["pob_stats"]).get("offence")).get("dps") == 555
    assert fill_from_snapshot({"items": [{"rune_mods": []}]}, snapshot_loader=lambda _p: snap) == {
        "items": [{"rune_mods": []}]
    }
    assert fill_from_snapshot(build, snapshot_loader=lambda _p: None)["items"] == build["items"]

    xml_file = tmp_path / "build.xml"
    xml_file.write_text("<xml/>", encoding="utf-8")
    monkeypatch.setattr(build_fmt, "build_details", lambda _x, _s, stem: f"### Notes written in PoB2 ({stem})")
    assert format_pob_details(build, snapshot_path_fn=lambda _p: None) == ""
    assert "### Notes written in PoB2 (build)" in format_pob_details(build, snapshot_path_fn=lambda _p: xml_file)
    missing = tmp_path / "missing.xml"
    assert format_pob_details(build, snapshot_path_fn=lambda _p: missing) == ""


def test_format_compact_build_budgeting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build_fmt._passive_tree_mod, "get_passive_tree", _sample_tree_fn)
    monkeypatch.setattr(build_fmt, "build_details", lambda _x, _s, _st: "")
    assert format_compact_build(None, snapshot_loader=lambda _p: None, snapshot_path_fn=lambda _p: None) == ""
    build: dict[str, object] = {
        "title": "LA Deadeye",
        "active_variant_title": "Endgame",
        "url": "https://example.com/build",
        "tags": ["bow", "crit"],
        "pob_stats": _sample_pob_stats(),
        "pob_config": _sample_pob_config(),
        "main_skill": "Lightning Arrow",
        "items": [{"slot": "Weapon 1", "name": "Bow", "rune_mods": [], "modifiers": ["m1", "m2", "m3"]}],
        "skills": [{"name": "Lightning Arrow", "level": 5}],
        "passives": {"selected_ids": ["10"]},
        "guide_notes": "Guide text " * 200,
    }
    out = format_compact_build(build, max_chars=25000, snapshot_loader=lambda _p: None, snapshot_path_fn=lambda _p: None)
    assert "## LOADED BUILD CONTEXT" in out
    assert "**LA Deadeye** (Endgame)" in out
    assert "### Gear" in out
    assert "### Guide Notes" in out
    tight = format_compact_build(build, max_chars=100, snapshot_loader=lambda _p: None, snapshot_path_fn=lambda _p: None)
    assert "### Guide Notes" not in tight


def test_agent_text_class_node_and_ownership(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_text._passive_tree_mod, "get_passive_tree", _sample_tree_fn)
    assert detect_class_and_nodes("I play Deadeye with Iron Reflexes") == ("Ranger", "Deadeye", ["Iron Reflexes"])
    assert detect_class_and_nodes("okcu oynuyorum")[0] == "Ranger"
    assert detect_class_and_nodes("plain text") == (None, None, [])
    assert user_prose("check this\n" + SAMPLE_ITEM_TEXT + "\nis it good?").strip().startswith("check this")
    assert user_prose("hello world") == "hello world"
    assert statement_clauses("I wear this. Should I swap? Not using it.") == ["I wear this."]
    assert user_states_item_ownership("I am wearing this\n" + SAMPLE_ITEM_TEXT) is True
    assert user_states_item_ownership("Should I replace it?\n" + SAMPLE_ITEM_TEXT) is False
    cls, asc, nodes = stated_class_and_nodes("My Deadeye. I allocated Iron Reflexes and Fury Bolts.")
    assert (cls, asc) == ("Ranger", "Deadeye")
    assert "Iron Reflexes" in nodes


def test_agent_text_history_and_sources() -> None:
    assert dedupe_sources([{"url": "https://a"}, {"url": "https://a"}, {"url": ""}]) == [{"url": "https://a"}]
    assert format_recent_history([{"role": "user", "content": "only"}]) == ""
    hist = [
        {"role": "user", "content": "a" * 50},
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "latest"},
    ]
    out = format_recent_history(hist, max_prior_turns=2, max_turn_chars=30, max_total_chars=40)
    assert "[ASSISTANT]\nreply" in out
    assert "[USER]" not in out
    long_out = format_recent_history(hist, max_prior_turns=2, max_turn_chars=30, max_total_chars=500)
    assert "... [trimmed]" in long_out


def test_agent_text_urls_and_trade_links() -> None:
    good_q = json.dumps({"query": {"status": {"option": "online"}}, "sort": {"price": "asc"}})
    good_url = f"https://www.pathofexile.com/trade2/search/poe2/Standard?q={good_q}"
    bad_url = "https://www.pathofexile.com/trade2/search/poe2/Standard?q={bad}"
    plain_trade = "https://www.pathofexile.com/trade2/search/poe2/Dawn"
    wiki_url = "https://www.poe2wiki.net/wiki/Iron_Reflexes"
    other_url = "https://example.org/ignored"
    assert urls_in_text(f"see {wiki_url}.") == [wiki_url]
    assert is_trade_url(plain_trade) is True
    assert is_trade_url(wiki_url) is False
    assert trade_url_is_tool_shaped(plain_trade) is True
    assert trade_url_is_tool_shaped(bad_url) is False
    assert trade_url_is_tool_shaped(good_url) is True
    assert malformed_trade_urls(f"{bad_url} {bad_url} {plain_trade}") == [bad_url]
    assert source_title(plain_trade, "pathofexile.com") == "Trade search: Dawn"
    assert source_title(wiki_url, "poe2wiki.net") == "Iron Reflexes"
    extracted = extract_urls_from_text(f"{wiki_url} {bad_url} {other_url} {plain_trade}")
    assert [e["domain"] for e in extracted] == ["poe2wiki.net", "pathofexile.com"]
    assert has_own_words(SAMPLE_ITEM_TEXT + "\nshould I equip?") is True
    assert has_own_words(SAMPLE_ITEM_TEXT) is False


def test_agent_text_pasted_items_and_translations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        agent_text,
        "parse_poe2_items_with_text",
        lambda raw: [(raw, {"name": "Bow", "base_type": "Recurve Bow"})],
    )
    monkeypatch.setattr(
        agent_text,
        "translate_item_offline",
        lambda _t: {"source": "tr", "ok": True, "text": "Recurve Bow\nmissing line", "note": "offline", "unknown": ["missing line"]},
    )
    monkeypatch.setattr(agent_text, "apply_english_metrics", lambda item, eng: item.update({"eng": eng}))
    items = parse_items_for_chat(SAMPLE_ITEM_TEXT)
    assert items[0]["translation_note"] == "offline"
    assert items[0]["untranslated_lines"] == ["missing line"]

    monkeypatch.setattr(agent_text, "translate_item_offline", lambda _t: {"source": "english"})
    assert "english_text" not in parse_items_for_chat(SAMPLE_ITEM_TEXT)[0]

    monkeypatch.setattr(agent_text, "translate_item_offline", lambda _t: {"source": "tr", "ok": False})
    monkeypatch.setattr(agent_text, "english_text_for_metrics", lambda _t: "")
    assert "english_text" not in parse_items_for_chat(SAMPLE_ITEM_TEXT)[0]

    attached: list[dict[str, object]] = [
        {"data": {"source": "pasted_item", "raw_text": SAMPLE_ITEM_TEXT}},
        {"data": {"source": "pasted_item", "raw_text": "", "parsed": {"name": "ParsedOnly"}}},
        {"data": {"source": "dragged", "name": "Node"}},
    ]
    parsed, remaining = extract_attached_pasted_items(attached)
    assert len(parsed) == 2
    assert remaining == [{"data": {"source": "dragged", "name": "Node"}}]
    assert len(pasted_item_texts(SAMPLE_ITEM_TEXT, attached)) == 2


def test_agent_text_swap_blocks_and_equip(monkeypatch: pytest.MonkeyPatch) -> None:
    comp: dict[str, object] = {
        "candidate": {"name": "New Bow", "sockets": 1, "runes": ["Iron"]},
        "equipped": {"name": "Old Bow", "sockets": 1, "rune_mods": ["+10"]},
        "matched_slot_label": "Weapon 1",
        "verdict": "upgrade",
        "item_value": {"tier": 1},
    }
    swapped = swap_for_prompt(comp)
    assert swapped["candidate_runes"] == {"sockets": 1, "empty_sockets": 0, "runes": ["Iron"]}
    assert swapped["equipped_runes"] == {"sockets": 1, "empty_sockets": 0, "rune_mods": ["+10"]}
    assert "PASTED ITEM FOR OTHER BUILDS" in format_item_value_block([comp])
    assert "PASTED ITEM SWAPPED INTO THE BUILD" in format_swap_block([swapped])

    monkeypatch.setattr(agent_text, "parse_poe2_items", lambda _t: [{"name": "Test Bow"}])
    monkeypatch.setattr(agent_text, "infer_candidate_slots", lambda _i: ["Weapon 1"])
    assert "Test Bow" in format_not_calculated_block([SAMPLE_ITEM_TEXT])
    monkeypatch.setattr(agent_text, "infer_candidate_slots", lambda _i: [])
    assert format_not_calculated_block([SAMPLE_ITEM_TEXT]) == ""
    monkeypatch.setattr(agent_text, "parse_poe2_items", lambda _t: [])
    assert format_not_calculated_block([SAMPLE_ITEM_TEXT]) == ""

    with_char = [{"data": {"source": "overlay_compare", "deltas": {"character": {"dps": 1}}}}]
    without_char = [{"data": {"source": "overlay_compare", "deltas": {}}}]
    assert "IN-GAME ITEM SWAP COMPARISON (deterministic)\n" in format_overlay_compare_block(with_char)
    assert "from the Item Parser" in format_overlay_compare_block(without_char)

    assert is_equip_statement("equipped it") is True
    assert is_equip_statement("I equipped it") is True
    assert is_equip_statement("what do I have equipped?") is False
    assert is_equip_statement("taktım mı?") is False
    assert is_equip_statement("I equipped it?") is False
    assert is_equip_statement("taktım dps ne kadar arttı?") is True
    assert is_equip_statement("just chatting") is False
