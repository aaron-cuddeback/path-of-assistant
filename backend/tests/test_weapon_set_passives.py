"""Weapon-set passives: PoB2 lists both sets among the allocated nodes, but only one set applies."""

from __future__ import annotations

import json

import pytest

import app.passive_tree as passive_tree_mod
from app.agent import _fill_from_snapshot, _format_passive_tree
from app.main import _character_memory_from_build
from app.passive_tree import PassiveTreeEngine
from app.pob_parser import cache_build_xml, parse_pob_xml, passives_in_use


def _xml(item_set_attrs: str = "") -> str:
    return (
        "<PathOfBuilding2><Build/>"
        f'<Items activeItemSet="1"><ItemSet id="1" {item_set_attrs}/></Items>'
        '<Tree activeSpec="1"><Spec nodes="101,102,103,104,105">'
        '<WeaponSet1 nodes="103,104"/><WeaponSet2 nodes="105"/>'
        "</Spec></Tree></PathOfBuilding2>"
    )


def test_parser_keeps_each_weapon_sets_nodes_and_the_active_set():
    passives = parse_pob_xml(_xml())["variants"][0]["passives"]
    assert passives["selected_ids"] == ["101", "102", "103", "104", "105"]
    assert passives["weapon_set_nodes"] == {"1": ["103", "104"], "2": ["105"]}
    assert passives["active_weapon_set"] == 1


def test_parser_active_set_follows_the_selected_weapon_set():
    passives = parse_pob_xml(_xml('weaponSet="2"'))["variants"][0]["passives"]
    assert passives["active_weapon_set"] == 2


def test_parser_without_weapon_sets_has_no_split():
    xml = '<PathOfBuilding2><Build/><Tree activeSpec="1"><Spec nodes="101,102"/></Tree></PathOfBuilding2>'
    assert parse_pob_xml(xml)["variants"][0]["passives"]["weapon_set_nodes"] == {}


@pytest.fixture
def tiny_tree(tmp_path, monkeypatch):
    nodes = {
        "1": {"name": "Ranger Start", "classesStart": ["Ranger"], "neighbors": ["2"]},
        "2": {"name": "Hub", "stats": ["+5 to Strength"], "neighbors": ["1", "3", "4"]},
        "3": {"name": "Set One Notable", "isNotable": True, "stats": ["+20% Attack Speed"], "neighbors": ["2"]},
        "4": {"name": "Set Two Notable", "isNotable": True, "stats": ["+40% Armour"], "neighbors": ["2"]},
    }
    path = tmp_path / "tree.json"
    path.write_text(
        json.dumps({"version": "test", "classes": [{"name": "Ranger", "ascendancies": []}], "nodes": nodes}),
        encoding="utf-8",
    )
    tree = PassiveTreeEngine(path)
    monkeypatch.setattr(passive_tree_mod, "get_passive_tree", lambda: tree)
    return tree


def _line(lines: list[str], prefix: str) -> str:
    return next((line for line in lines if line.startswith(prefix)), "")


def test_prompt_counts_only_the_active_weapon_set(tiny_tree):
    passives = {
        "selected_ids": ["2", "3", "4"],
        "weapon_set_nodes": {"1": ["3"], "2": ["4"]},
        "active_weapon_set": 1,
    }
    lines = _format_passive_tree(passives, class_name="Ranger")
    notables = _line(lines, "- **Notables:**")
    assert "Set One Notable" in notables
    assert "Set Two Notable" not in notables
    assert "Set 1: 1 nodes (active" in _line(lines, "- **Weapon set passives:**")
    assert "Set Two Notable" in _line(lines, "- **Weapon Set 2 only:**")
    assert not _line(lines, "- **Weapon Set 1 only:**")
    assert "Set 2: 1 nodes (NOT included above" in _line(lines, "- **Weapon set passives:**")
    assert "includes the nodes of every weapon set" in _line(lines, "- **Allocated node ids**")


def test_prompt_follows_the_second_set_when_it_is_active(tiny_tree):
    passives = {
        "selected_ids": ["2", "3", "4"],
        "weapon_set_nodes": {"1": ["3"], "2": ["4"]},
        "active_weapon_set": 2,
    }
    lines = _format_passive_tree(passives, class_name="Ranger")
    assert "Set Two Notable" in _line(lines, "- **Notables:**")
    assert "Set One Notable" in _line(lines, "- **Weapon Set 1 only:**")


def test_prompt_without_weapon_sets_is_unchanged(tiny_tree):
    lines = _format_passive_tree({"selected_ids": ["2", "3", "4"]}, class_name="Ranger")
    notables = _line(lines, "- **Notables:**")
    assert "Set One Notable" in notables and "Set Two Notable" in notables
    assert not _line(lines, "- **Weapon set passives:**")


_MIXED = {
    "selected_ids": ["2", "3", "4"],
    "keystones": [{"id": "3", "name": "Set One Keystone"}, {"id": "4", "name": "Set Two Keystone"}],
    "notables": [{"id": "3", "name": "Set One Notable"}, {"id": "4", "name": "Set Two Notable"}],
    "weapon_set_nodes": {"1": ["3"], "2": ["4"]},
    "active_weapon_set": 2,
}


def test_character_memory_lists_only_the_active_sets_notables():
    memory = _character_memory_from_build({"variants": [{"passives": _MIXED}]})
    assert memory["passive_nodes"] == ["Set Two Keystone", "Set Two Notable"]


def test_passives_in_use_keeps_everything_without_weapon_sets():
    passives = {k: v for k, v in _MIXED.items() if k not in ("weapon_set_nodes", "active_weapon_set")}
    assert [n["name"] for n in passives_in_use(passives, "notables")] == ["Set One Notable", "Set Two Notable"]


def test_partial_tree_lists_only_the_active_sets_notables():
    lines = _format_passive_tree({**_MIXED, "selected_ids": []})
    assert "Set Two Notable" in _line(lines, "- **Notables:**")
    assert "Set One Notable" not in _line(lines, "- **Notables:**")
    assert "Set Two Keystone" in _line(lines, "- **Keystones:**")
    assert "Set One Keystone" not in _line(lines, "- **Keystones:**")


@pytest.mark.parametrize("active", [1, 2])
def test_points_spent_count_the_larger_weapon_set_like_pob2(tiny_tree, active):
    passives = {
        "selected_ids": ["2", "3", "4"],
        "weapon_set_nodes": {"1": ["3", "2"], "2": ["4"]},
        "active_weapon_set": active,
    }
    assert "(2 passive points spent" in "\n".join(_format_passive_tree(passives, class_name="Ranger"))


def test_build_stored_before_the_split_gets_it_from_its_snapshot(tmp_path, monkeypatch):
    from app import pob_parser

    monkeypatch.setattr(pob_parser, "BUILD_XML_CACHE_DIR", tmp_path)
    path = cache_build_xml(_xml('weaponSet="2"'))
    passives = parse_pob_xml(_xml())["variants"][0]["passives"]
    old = {k: v for k, v in passives.items() if k not in ("weapon_set_nodes", "active_weapon_set")}
    build = {"items": [], "skills": [], "swap_items": [], "passives": old, "pob_xml_path": path}
    snap = {**parse_pob_xml(_xml('weaponSet="2"'))["variants"][0], "swap_items": [{"name": "Old Bow"}]}
    monkeypatch.setattr("app.agent._snapshot_variant", lambda _path: snap)
    out = _fill_from_snapshot(build)
    assert out["swap_items"] == []  # a build with current gear keeps its own
    filled = out["passives"]
    assert filled["weapon_set_nodes"] == {"1": ["103", "104"], "2": ["105"]}
    assert filled["active_weapon_set"] == 2


def test_overlay_shows_only_the_active_sets_passives(monkeypatch):
    import asyncio

    from app import main

    session = {
        "id": "s", "title": "t", "env_key": "k", "env_title": "e", "character_memory": {},
        "loaded_build": {"variants": [{"passives": _MIXED}]},
    }
    monkeypatch.setattr(main, "_resolve_active_overlay_session", lambda _sid: session)
    monkeypatch.setattr(main.overlay_hub, "poll_client_log", lambda: {})
    build = asyncio.run(main.overlay_state_endpoint(session_id="s"))["build"]
    assert [n["name"] for n in build["keystones"]] == ["Set Two Keystone"]
    assert [n["name"] for n in build["notables"]] == ["Set Two Notable"]


def test_first_set_is_active_when_the_build_does_not_say(tiny_tree):
    passives = {k: v for k, v in _MIXED.items() if k != "active_weapon_set"}
    assert [n["name"] for n in passives_in_use(passives, "notables")] == ["Set One Notable"]


def test_empty_weapon_set_is_not_listed(tiny_tree):
    passives = {"selected_ids": ["2", "3"], "weapon_set_nodes": {"1": ["3"], "2": []}, "active_weapon_set": 1}
    line = _line(_format_passive_tree(passives, class_name="Ranger"), "- **Weapon set passives:**")
    assert "Set 1" in line and "Set 2" not in line


def test_points_spent_use_the_largest_of_three_sets(tiny_tree):
    passives = {
        "selected_ids": ["1", "2", "3", "4"],
        "weapon_set_nodes": {"2": ["3"], "3": ["2", "4"]},
        "active_weapon_set": 1,
    }
    assert "(2 passive points spent" in "\n".join(_format_passive_tree(passives, class_name="Ranger"))


def test_weapon_set_nodes_use_the_trees_own_ids(monkeypatch):
    monkeypatch.setattr(PassiveTreeEngine, "canonical_id", lambda _self, nid: {"105": "9105"}.get(str(nid), str(nid)))
    passives = parse_pob_xml(_xml())["variants"][0]["passives"]
    assert "9105" in passives["selected_ids"] and passives["weapon_set_nodes"]["2"] == ["9105"]
