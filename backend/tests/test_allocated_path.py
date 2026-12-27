"""Passive advice starts from what the character has allocated, and prompts say what they should."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import mcp_server
from app import agent
from app.passive_tree import get_passive_tree

_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
poe2_tool = importlib.import_module("poe2_tool")


def _ranger_with_first_notable() -> tuple[list[str], str, str]:
    """Allocated ids (class start + route to the nearest notable) and two further notable names."""
    tree = get_passive_tree()
    start = tree.class_start_ids["ranger"]
    near = tree.find_nearby_notables(anchor="Ranger", max_distance=12, limit=8)["nearby_nodes"]
    first = tree.resolve_node_id(near[0]["name"], prefer_near=start)
    allocated = tree._shortest_path_from_set({start}, first)
    names = [n["name"] for n in near[1:] if tree.resolve_node_id(n["name"], prefer_near=start) not in allocated]
    return list(allocated), names[0], names[1]


def test_plan_from_allocated_returns_ordered_new_nodes():
    tree = get_passive_tree()
    allocated, target, _ = _ranger_with_first_notable()
    plan = tree.plan_from_allocated(allocated, [target])

    assert "error" not in plan
    path = plan["path"]
    assert plan["new_points"] == len(path) > 0
    assert path[-1]["name"] == target
    assert all({"id", "name", "type", "stats"} <= set(step) for step in path)
    # Ordered from the allocated tree outward: every step touches something already taken
    taken = set(allocated)
    for step in path:
        assert step["id"] not in taken
        assert taken & set(tree.nodes[step["id"]]["neighbors"])
        taken.add(step["id"])
    assert not any(tree.nodes[step["id"]].get("ascendancyName") for step in path)
    # Never dearer than walking from the class start, which is what was reported before
    assert plan["new_points"] <= tree.plan_path("Ranger", [target])["total_passive_points"]
    assert plan["targets_reached"][0]["additional_points"] == plan["new_points"]


def test_plan_from_allocated_handles_two_targets_allocated_targets_and_bad_input():
    tree = get_passive_tree()
    allocated, t1, t2 = _ranger_with_first_notable()
    both = tree.plan_from_allocated(allocated, [t1, t2])
    assert [t["target"] for t in both["targets_reached"]] and len(both["targets_reached"]) == 2
    assert sum(t["additional_points"] for t in both["targets_reached"]) == both["new_points"]
    assert len({step["id"] for step in both["path"]}) == both["new_points"]

    owned = tree.nodes[allocated[-1]]["name"]
    again = tree.plan_from_allocated(allocated, [owned])
    assert again["new_points"] == 0 and again["path"] == []
    assert again["targets_reached"][0]["already_allocated"] is True

    # Ascendancy ids and ids of another tree version are ignored, not walked from
    asc = next(nid for nid, n in tree.nodes.items() if n.get("ascendancyName") == "Deadeye")
    assert tree.plan_from_allocated([*allocated, asc, "999999999"], [t1])["new_points"] == tree.plan_from_allocated(
        allocated, [t1]
    )["new_points"]
    assert "error" in tree.plan_from_allocated(["999999999"], [t1])
    assert "error" in tree.plan_from_allocated(allocated, ["No Such Node Xyz"])


def test_plan_path_from_a_class_also_lists_the_ordered_path():
    tree = get_passive_tree()
    _, target, _ = _ranger_with_first_notable()
    plan = tree.plan_path("Ranger", [target])
    assert len(plan["path"]) == plan["total_passive_points"]
    assert plan["path"][-1]["name"] == target


def test_nearby_unallocated_measures_from_the_allocated_set():
    tree = get_passive_tree()
    allocated, target, _ = _ranger_with_first_notable()
    owned = tree.nodes[allocated[-1]]["name"]
    res = tree.find_nearby_unallocated(allocated, max_distance=12, limit=25)
    names = [n["name"] for n in res["nearby_nodes"]]
    assert owned not in names and target in names
    hit = next(n for n in res["nearby_nodes"] if n["name"] == target)
    assert hit["distance_points"] == tree.plan_from_allocated(allocated, [target])["new_points"]
    assert [n["distance_points"] for n in res["nearby_nodes"]] == sorted(n["distance_points"] for n in res["nearby_nodes"])
    assert "error" in tree.find_nearby_unallocated([], max_distance=5)


def _run_cli(monkeypatch, capsys, *argv: str) -> dict:
    monkeypatch.setattr(sys, "argv", ["poe2_tool.py", *argv])
    poe2_tool.main()
    return json.loads(capsys.readouterr().out)


def test_cli_tree_path_and_nearby_accept_the_allocated_set(monkeypatch, capsys):
    tree = get_passive_tree()
    allocated, target, _ = _ranger_with_first_notable()
    ids = ",".join(allocated)
    out = _run_cli(monkeypatch, capsys, "tree-path", "--allocated", ids, "--targets", target)
    assert out["new_points"] == tree.plan_from_allocated(allocated, [target])["new_points"]
    assert out["path"][-1]["name"] == target

    old = _run_cli(monkeypatch, capsys, "tree-path", "--start", "Ranger", "--targets", target)
    assert old["total_passive_points"] >= out["new_points"] and old["path"]

    neither = _run_cli(monkeypatch, capsys, "tree-path", "--targets", target)
    assert "error" in neither

    near = _run_cli(monkeypatch, capsys, "tree-nearby", "--allocated", ids, "--max-distance", "12", "--limit", "25")
    assert target in [n["name"] for n in near["nearby_nodes"]]


def test_mcp_tree_path_accepts_the_allocated_set():
    allocated, target, _ = _ranger_with_first_notable()
    out = mcp_server.poe2_tree_path(targets=[target], allocated=allocated)
    assert out["path"][-1]["name"] == target and out["new_points"] == len(out["path"])
    assert "error" in mcp_server.poe2_tree_path(targets=[target])
    assert mcp_server.poe2_tree_path(start="Ranger", targets=[target])["total_passive_points"] > 0


def test_allocated_path_and_nearby_resolve_class_variants_in_engine():
    tree = get_passive_tree()
    shadow_start = tree.class_start_ids["shadow"]

    plan = tree.plan_from_allocated([shadow_start], ["Weak Points"], class_name="Shadow")
    assert "error" not in plan
    assert plan["path"][-1]["name"] == "Weak Points"
    assert plan["path"][-1]["id"] == "36479"

    plan_asc = tree.plan_from_allocated([shadow_start], ["Weak Points"], ascendancy="Assassin")
    assert plan_asc["new_points"] == plan["new_points"]
    assert "error" in tree.plan_from_allocated([shadow_start], ["Weak Points"], class_name="Monk")

    nearby = tree.find_nearby_unallocated(
        [shadow_start], max_distance=8, stat_filter="Impale", class_name="Shadow"
    )
    assert any(n["name"] == "Weak Points" for n in nearby["nearby_nodes"])
    nearby_monk = tree.find_nearby_unallocated(
        [shadow_start], max_distance=8, stat_filter="Impale", class_name="Monk"
    )
    assert not any(n["name"] == "Weak Points" for n in nearby_monk["nearby_nodes"])


def test_allocated_path_and_nearby_resolve_class_variants_in_cli_and_mcp(monkeypatch, capsys):
    tree = get_passive_tree()
    shadow_start = tree.class_start_ids["shadow"]
    expected_points = tree.plan_from_allocated([shadow_start], ["Weak Points"], class_name="Shadow")["new_points"]

    cli_path = _run_cli(
        monkeypatch,
        capsys,
        "tree-path",
        "--allocated",
        shadow_start,
        "--targets",
        "Weak Points",
        "--class",
        "Shadow",
    )
    assert cli_path["path"][-1]["name"] == "Weak Points"
    assert cli_path["new_points"] == expected_points

    cli_nearby = _run_cli(
        monkeypatch,
        capsys,
        "tree-nearby",
        "--allocated",
        shadow_start,
        "--max-distance",
        "8",
        "--filter",
        "Impale",
        "--ascendancy",
        "Assassin",
    )
    assert any(n["name"] == "Weak Points" for n in cli_nearby["nearby_nodes"])

    mcp_path = mcp_server.poe2_tree_path(targets=["Weak Points"], allocated=[shadow_start], class_name="Shadow")
    assert mcp_path["path"][-1]["name"] == "Weak Points"
    assert mcp_path["new_points"] == expected_points

    mcp_nearby = mcp_server.poe2_tree_nearby(
        allocated=[shadow_start], max_distance=8, stat_filter="Impale", ascendancy="Assassin"
    )
    assert any(n["name"] == "Weak Points" for n in mcp_nearby["nearby_nodes"])


# --- server-side precompute -----------------------------------------------------------------


def test_precompute_starts_from_the_loaded_builds_allocated_nodes():
    tree = get_passive_tree()
    allocated, target, _ = _ranger_with_first_notable()
    build = {"title": "Mine", "passives": {"selected_ids": allocated}}
    question = f"How many points to reach {target}?"

    block = agent._passive_plan_block(question, {"class_name": "Ranger"}, build)
    plan = tree.plan_from_allocated(allocated, [target])
    names = " -> ".join(step["name"] or step["type"] for step in plan["path"])
    assert f"from your allocated tree: {plan['new_points']} new points: {names}" in block

    # Variants (a PoB2 import) are read too, and no class is needed when the tree is known
    nested = {"title": "Mine", "variants": [{"title": "v", "passives": {"selected_ids": allocated}}]}
    assert "from your allocated tree:" in agent._passive_plan_block(question, None, nested)

    plain = agent._passive_plan_block(question, {"class_name": "Ranger"}, None)
    assert "from your allocated tree" not in plain and '"total_passive_points"' in plain
    assert agent._passive_plan_block(question, None, None) is None
    assert agent._passive_plan_block("hello there", {"class_name": "Ranger"}, build) is None


def test_build_context_gives_the_ids_and_the_prompt_says_how_to_pass_them():
    allocated, _, _ = _ranger_with_first_notable()
    text = agent._format_compact_build({"title": "Mine", "passives": {"selected_ids": allocated}})
    assert "Allocated node ids" in text and ",".join(allocated) in text
    prompt = agent._build_system_prompt("wiki_only", "claude")
    assert "--allocated" in prompt and "Allocated node ids" in prompt
    assert "ordered" in prompt.split("tree-path")[1].split("\n")[0]


def test_header_counts_points_spent_not_start_nodes():
    tree = get_passive_tree()
    allocated, _, _ = _ranger_with_first_notable()
    asc_start = next(
        nid for nid, n in tree.nodes.items() if n.get("isAscendancyStart") and n.get("ascendancyName") == "Deadeye"
    )
    asc_node = next(
        nid for nid, n in tree.nodes.items()
        if n.get("ascendancyName") == "Deadeye" and n.get("stats") and not n.get("isAscendancyStart")
    )
    summary = tree.summarize_allocated([*allocated, asc_start, asc_node])
    assert summary["passive_points"] == len(allocated) - 1  # the class start is free
    assert summary["ascendancy_points"] == 1  # so is the ascendancy start
    assert summary["total"] == len(allocated) + 2  # raw ids, as before

    text = agent._format_compact_build(
        {"title": "Mine", "passives": {"selected_ids": [*allocated, asc_start, asc_node]}}
    )
    assert f"{len(allocated) - 1} passive points + 1 ascendancy point spent" in text
    assert "nodes allocated" not in text


# --- trade instructions -----------------------------------------------------------------


def test_trade_instructions_cover_warnings_and_unasked_filters():
    prompt = agent._build_system_prompt("wiki_only", "claude")
    assert "pass each of its `warnings` on to the user in one line" in prompt
    assert "Do not add filters the user did not ask for" in prompt
