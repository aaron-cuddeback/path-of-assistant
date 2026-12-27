"""Direct unit tests for pure helpers in _passive_respec_ops and _passive_tree_ops."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import _passive_respec_ops as respec_ops
from app import _passive_tree_ops as tree_ops


def test_respec_scalar_coercions() -> None:
    assert respec_ops.as_int(True) == 1
    assert respec_ops.as_int(False) == 0
    assert respec_ops.as_int(7) == 7
    assert respec_ops.as_int(3.9) == 3
    assert respec_ops.as_int("42") == 42
    assert respec_ops.as_int("", default=-5) == -5
    assert respec_ops.as_int(None, default=-1) == -1
    assert respec_ops.as_float("12.5") == 12.5
    assert respec_ops.as_float(None) == 0.0
    assert respec_ops.as_str("ok") == "ok"
    assert respec_ops.as_str(123, "fallback") == "fallback"


def test_respec_collection_coercions() -> None:
    assert respec_ops.as_str_dict({1: "a"}) == {"1": "a"}
    assert respec_ops.as_str_dict(["not-a-dict"]) == {}
    assert respec_ops.as_dict_list([{"a": 1}, "skip"]) == [{"a": 1}]
    assert respec_ops.as_int_list(["1", 2]) == [1, 2]
    assert respec_ops.as_int_set(["1", 2, 2]) == {1, 2}
    assert respec_ops.as_str_int_dict({1: "3"}) == {"1": 3}
    assert respec_ops.as_stats_map({1: {"dps": 10}, 2: "bad"}) == {"1": {"dps": 10}}
    assert respec_ops.as_str_list([1, "x"]) == ["1", "x"]
    assert respec_ops.as_str_list("bad") == []


def test_respec_limits_and_dps_stat() -> None:
    base = {
        "FireResist": 75,
        "ColdResist": 75,
        "LightningResist": 75,
        "ChaosResist": 0,
        "SpiritUnreserved": 10,
        "ManaUnreserved": 50,
        "LifeUnreserved": 100,
        "Str": 20,
        "ReqStr": 10,
        "Dex": 20,
        "ReqDex": 20,
        "Int": 10,
        "ReqInt": 10,
    }
    assert respec_ops.keeps_limits(base, dict(base)) is True
    assert respec_ops.keeps_limits(base, {**base, "FireResist": 74}) is False
    assert respec_ops.keeps_limits(base, {**base, "ManaUnreserved": -1}) is False
    assert respec_ops.keeps_limits(base, {**base, "Str": 9}) is False
    assert respec_ops.dps_stat({"full_dps": True, "base": {"CombinedDPS": 10}}) == "FullDPS"
    assert respec_ops.dps_stat({"base": {"CombinedDPS": 0, "MinionDPS": 50}}) == "MinionDPS"
    assert respec_ops.dps_stat({"base": {"CombinedDPS": 100, "MinionDPS": 50}}) == "CombinedDPS"


def test_respec_connectivity_and_can_step_to() -> None:
    nodes: dict[int, dict[str, object]] = {
        1: {"links": [2, 3]},
        2: {"links": [4], "global_only": True},
        3: {"links": [5], "alloc": True},
        4: {"links": []},
        5: {"links": []},
    }
    links = respec_ops.build_links(nodes)
    assert links[2] == {1, 4}
    taken = {1: 0, 2: 1, 3: 0}
    assert respec_ops.connected_for_mode({1}, links, taken, 0) == {1, 3}
    assert respec_ops.connected_for_mode({1}, links, taken, 1) == {2}
    assert respec_ops.connected_nodes({1}, links, taken) == {1, 2, 3}
    assert respec_ops.is_path_source(1, 0, 1, loose=set(), node={"type": "Normal"}) is True
    assert respec_ops.is_path_source(1, 0, 1, loose={1}, node={"type": "Normal"}) is False
    assert respec_ops.is_path_source(1, 0, 1, loose=set(), node={"lock": "ascendancy"}) is False
    assert respec_ops.is_path_source(1, 0, 1, loose=set(), node={"type": "AscendClassStart"}) is False

    assert respec_ops.can_step_to(4, {"alloc": False}, {}, taken=taken, mode=1) is True
    assert respec_ops.can_step_to(2, {"global_only": True}, {}, taken={}, mode=1) is False
    assert respec_ops.can_step_to(2, {"global_only": True}, {}, taken={}, mode=0) is True
    assert respec_ops.can_step_to(3, {"alloc": True}, {}, taken={}, mode=0) is False
    assert respec_ops.can_step_to(4, {}, {4: (4,)}, taken={}, mode=0) is False


def test_respec_compute_changes_ordering_and_filtering() -> None:
    before = [
        {"stat": "Armour", "label": "Armour", "value": 100, "better": "higher"},
        {"stat": "CastTime", "label": "Cast Time", "value": 1.0, "better": "lower"},
        {"stat": "HiddenStat", "label": "Hidden", "value": 10, "hidden": True},
        {"stat": "ReqStr", "label": "Req Str", "value": 10},
        {"stat": "Skip", "label": "Skip", "value": 5},
    ]
    after = [
        {"stat": "Armour", "label": "Armour", "value": 120, "better": "higher"},
        {"stat": "CastTime", "label": "Cast Time", "value": 1.2, "better": "lower"},
        {"stat": "HiddenStat", "label": "Hidden", "value": 20, "hidden": True},
        {"stat": "ReqStr", "label": "Req Str", "value": 20},
        {"stat": "Skip", "label": "Skip", "value": 99},
    ]
    changes = respec_ops.compute_changes(before, after, {"Skip"})
    assert [c["label"] for c in changes] == ["Cast Time", "Armour"]
    assert changes[0]["better"] is False
    assert changes[1]["better"] is True


def test_respec_summary_and_entry_formatting() -> None:
    empty = {"remove": [], "add": [], "message": "Nothing found."}
    assert respec_ops.build_summary(empty) == "Nothing found."

    result = {
        "mode": "respec",
        "main_skill": "Spark",
        "dps_stat": "CombinedDPS",
        "remove": [{"name": "OldNode", "no_effect": True}],
        "add": [{"name": "StepA"}, {"name": "StepB"}],
        "before": {"dps": 1000, "ehp": 2000},
        "after": {"dps": 1100, "ehp": 1950},
        "dps_pct": 10.0,
        "ehp_pct": -2.5,
        "changes": [{"label": "Armour", "better": False}],
        "kept_condition_off": [
            {"name": "CondNode"},
            {"name": "RageNode", "rage_below_maximum": {"now": 10, "maximum": 30}},
        ],
    }
    summary = respec_ops.build_summary(result)
    assert "refund 1: OldNode" in summary
    assert "take 2: StepA -> StepB" in summary
    assert "Lower: Armour." in summary
    assert "no change at all without OldNode" in summary
    assert "CondNode." in summary
    assert "Rage at 10 of 30" in summary
    assert "RageNode." in summary

    node = {
        "name": "Travel",
        "type": "Normal",
        "attribute": True,
        "global_only": True,
        "stats": ["+5 any Attribute"],
        "unsupported": "jewel",
    }
    entry = respec_ops.format_plan_entry(
        node, "100", 2, 1, added=True, choice="Dexterity", no_effect=True
    )
    assert entry == {
        "id": "100",
        "name": "Dexterity",
        "type": "Normal",
        "weapon_set": 0,
        "step": 1,
        "stats": [],
        "attribute": "Dexterity",
        "no_effect": True,
        "not_calculated": "jewel",
    }
    state = {"attribute_options": [{"index": 1, "name": "Strength"}, {"index": 2, "name": ""}]}
    assert respec_ops.attribute_choice_name(state, 1) == "Strength"
    assert respec_ops.attribute_choice_name(state, 2) is None
    assert respec_ops.attribute_choice_name(state, None) is None
    assert respec_ops.attribute_choice_name(state, 99) is None


def test_respec_check_allowed_stats_and_pools() -> None:
    base = {"CombinedDPS": 100.0, "MinionDPS": 100.0, "MinionLife": 100.0, "TotalEHP": 100.0}
    assert respec_ops.check_allowed_stats(
        base,
        {"CombinedDPS": 110.0, "TotalEHP": 98.5},
        "CombinedDPS",
        "dps",
        other_stat_floor_pct=-2.0,
        other_set=False,
    ) is True
    assert respec_ops.check_allowed_stats(
        base,
        {"CombinedDPS": 110.0, "TotalEHP": 97.5},
        "CombinedDPS",
        "dps",
        other_stat_floor_pct=-2.0,
        other_set=False,
    ) is False
    assert respec_ops.check_allowed_stats(
        base,
        {"MinionDPS": 100.0, "MinionLife": 99.0, "TotalEHP": 100.0},
        "MinionDPS",
        "no_loss",
        other_stat_floor_pct=-2.0,
        other_set=False,
    ) is False
    assert respec_ops.check_allowed_stats(
        base,
        {"CombinedDPS": 98.5, "TotalEHP": 98.5},
        "CombinedDPS",
        "dps",
        other_stat_floor_pct=-2.0,
        other_set=True,
    ) is True
    assert respec_ops.compute_pools(2, "next", 1) == {2}
    assert respec_ops.compute_pools(None, "next", 1) == {0}
    assert respec_ops.compute_pools(None, "respec", 1) == {0, 1}


def test_respec_other_sets_and_kept_condition_off() -> None:
    applied = {
        "before": {"other_sets": {"2": {"CombinedDPS": 10, "TotalEHP": 20}}},
        "after": {"other_sets": {"2": {"CombinedDPS": 15, "TotalEHP": 25}}},
    }
    assert respec_ops.format_other_sets(None, [2], "CombinedDPS") == []
    assert respec_ops.format_other_sets(applied, [2], "CombinedDPS") == [
        {"weapon_set": 2, "before": {"dps": 10.0, "ehp": 20.0}, "after": {"dps": 15.0, "ehp": 25.0}}
    ]
    kept = respec_ops.format_kept_condition_off([
        {"name": "Skip", "lock": "keystone"},
        {"name": "Keep", "lock": "condition_off", "stats": ["+1"], "rage_below_maximum": {"now": 5, "maximum": 30}},
    ])
    assert kept == [{"name": "Keep", "stats": ["+1"], "rage_below_maximum": {"now": 5, "maximum": 30}}]


def test_tree_load_index_and_character_options(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    with pytest.raises(FileNotFoundError):
        tree_ops.load_tree_data(missing)

    bad_path = tmp_path / "bad.json"
    bad_path.write_text("[]", encoding="utf-8")
    assert tree_ops.load_tree_data(bad_path) == ("unknown", [], {})

    tree_path = tmp_path / "tree.json"
    payload = {
        "version": "1.0",
        "classes": [{"name": "Ranger", "ascendancies": ["Deadeye"]}],
        "nodes": {
            "1": {"name": "Start", "classesStart": ["Ranger"], "neighbors": ["2"]},
            "2": {
                "name": "Dual Node",
                "isNotable": True,
                "options": {
                    "ranger": {"id": "20", "stats": ["+10% Damage"]},
                    "deadeye": {"id": "21", "stats": ["+15% Damage"]},
                },
            },
            "3": {"name": "Image", "isOnlyImage": True},
        },
    }
    tree_path.write_text(json.dumps(payload), encoding="utf-8")
    version, classes, nodes = tree_ops.load_tree_data(tree_path)
    assert version == "1.0"
    assert tree_ops.build_ascendancy_map(classes) == {"deadeye": "ranger"}
    assert tree_ops.build_option_ids(nodes) == {"20": "2", "21": "2"}
    starts, names = tree_ops.index_nodes(nodes)
    assert starts == {"ranger": "1"}
    assert names == {"start": ["1"], "dual node": ["2"]}
    applied = tree_ops.apply_character_options(nodes, "ranger", "deadeye")
    assert applied["2"]["id"] == "2"
    assert applied["2"]["stats"] == ["+15% Damage"]
    applied_base = tree_ops.apply_character_options(nodes, "ranger", "other")
    assert applied_base["2"]["stats"] == ["+10% Damage"]


def test_tree_stats_node_types_and_candidates() -> None:
    lines = ["+10 to Strength", "+15 to Strength", "12.5% increased Life", "0.5% increased Life", "Immune to Stun"]
    assert tree_ops.aggregate_stats(lines) == [
        "+25 to Strength",
        "13% increased Life",
        "Immune to Stun",
    ]
    assert tree_ops.node_type({"ascendancyName": "Deadeye"}) == "ascendancy"
    assert tree_ops.node_type({"isKeystone": True}) == "keystone"
    assert tree_ops.node_type({"isNotable": True}) == "notable"
    assert tree_ops.node_type({"isJewelSocket": True}) == "jewel_socket"
    assert tree_ops.node_type({"classesStart": ["Ranger"]}) == "class_start"
    assert tree_ops.node_type({"isQuestReward": True}) == "quest_reward"
    assert tree_ops.node_type({}) == "small"

    nodes: dict[str, dict[str, object]] = {
        "1": {"name": "Fire Walk", "isNotable": True},
        "2": {"name": "Fire Keystone", "isKeystone": True},
        "3": {"name": "Fire Asc", "ascendancyName": "Deadeye"},
    }
    _, names = tree_ops.index_nodes(nodes)
    assert tree_ops.candidate_ids(nodes, names, "fire", main_tree_only=True) == ["2", "1"]
    assert tree_ops.candidate_ids(nodes, names, "fire", main_tree_only=False) == ["2", "1", "3"]


def test_tree_paths_search_routing_and_nearby() -> None:
    nodes: dict[str, dict[str, object]] = {
        "1": {"name": "Start", "classesStart": ["Ranger"], "neighbors": ["2"]},
        "2": {"name": "Life Step", "stats": ["+5% maximum Life"], "neighbors": ["1", "3", "4"]},
        "3": {
            "name": "Big Life",
            "isNotable": True,
            "stats": ["+15% maximum Life"],
            "reminderText": ["Reminded"],
            "neighbors": ["2"],
        },
        "4": {"name": "Asc Notable", "isNotable": True, "ascendancyName": "Deadeye", "stats": ["+10% Speed"]},
        "5": {"name": "Island", "isKeystone": True, "stats": ["+1% Life"], "neighbors": []},
        "6": {"name": "Socket", "isJewelSocket": True, "stats": [], "neighbors": []},
    }
    dists = tree_ops.bfs_distances_from_set(nodes, {"1"})
    assert dists == {"1": 0, "2": 1, "3": 2}
    assert tree_ops.shortest_path_from_set(nodes, {"1"}, "1") == ["1"]
    assert tree_ops.shortest_path_from_set(nodes, {"1"}, "3") == ["1", "2", "3"]
    assert tree_ops.shortest_path_from_set(nodes, {"1"}, "5") is None

    search = tree_ops.run_search(
        nodes,
        "1.0",
        dists,
        query="life",
        node_type_filter="all",
        class_origin="ranger",
        ascendancy=None,
        limit=5,
        has_origin=True,
    )
    assert search["total_matches"] == 3
    first = search["results"]
    assert isinstance(first, list) and first[0]["name"] == "Big Life"
    assert first[0]["points_from_start"] == 2
    assert first[0]["reminder"] == ["Reminded"]

    asc_search = tree_ops.run_search(
        nodes,
        "1.0",
        {},
        query=None,
        node_type_filter="all",
        class_origin=None,
        ascendancy="Deadeye",
        limit=5,
        has_origin=False,
    )
    assert asc_search["total_matches"] == 1

    steps, ordered, unreachable = tree_ops.route_to_targets(nodes, {"1"}, [("Big Life", "3"), ("Island", "5")])
    assert ordered == ["2", "3"]
    assert unreachable == ["Island (unreachable)"]
    assert len(steps) == 1
    assert tree_ops.route_stats(nodes, ["2", "3", "6"])["jewel_sockets_on_path"] == 1

    nearby = tree_ops.nearby_from(nodes, dists, 3, "life")
    assert [n["name"] for n in nearby] == ["Big Life"]

    summary = tree_ops.summarize_allocated_nodes(
        nodes, {"20": "2"}, ["1", "20", "3", "4", "6", "999", "20"], {"str": ["20"]}
    )
    assert summary["total"] == 6
    assert summary["unknown"] == 1
    assert summary["jewel_sockets"] == 1
    assert summary["ascendancy_points"] == 1
