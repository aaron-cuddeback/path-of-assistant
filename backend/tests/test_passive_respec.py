"""Passive respec: the search on a small made-up tree, the API / CLI / MCP around it, and the real PoB2."""

from __future__ import annotations

import asyncio
import json
import random
import sys
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
import app.passive_respec as respec
from app.passive_respec import Plan, RespecError, Tree, find_plan, passive_respec
from app.pob_engine import PobEngine, find_pob2_install

BASE = {
    "CombinedDPS": 1000.0, "TotalEHP": 1000.0, "FireResist": 75, "ColdResist": 40, "LightningResist": 75,
    "ChaosResist": 0, "SpiritUnreserved": 10, "ManaUnreserved": 50, "LifeUnreserved": 100,
    "Str": 20, "ReqStr": 10, "Dex": 50, "ReqDex": 45, "Int": 10, "ReqInt": 0,
}


def _add_effect(out, effect, sign):
    for key, value in effect.items():
        out[key] = out.get(key, 0) + sign * value


def _apply_other_set_diff(pob, out, weapon_set):
    for i, n in pob.nodes.items():
        mode = n["mode"]
        if n["alloc"] and mode and mode in (pob.active, weapon_set):
            _add_effect(out, pob.effects.get(i, {}), 1 if mode == weapon_set else -1)


def _apply_variant_changes(pob, out, variant, weapon_set):
    for i in variant["remove"]:
        assert pob.nodes[i]["alloc"]
        if pob.nodes[i]["mode"] in (0, weapon_set):
            _add_effect(out, pob.effects.get(i, {}), -1)
    for entry in variant["add"]:
        assert not pob.nodes[entry["id"]]["alloc"]
        if entry["mode"] in (0, weapon_set):
            effect = pob.effects.get(entry["id"], {})
            picked = effect[entry["attribute"]] if pob.nodes[entry["id"]].get("attribute") else effect
            _add_effect(out, picked, 1)


def _build_apply_side(pob, change, allocated, other_sets):
    stats = pob._stats(change, pob.active)
    return {
        "stats": stats,
        "allocated": allocated,
        "rows": [{"stat": k, "label": k, "value": v, "better": "higher"} for k, v in stats.items()],
        "other_sets": {str(s): pob._stats(change, s) for s in other_sets},
    }


def _after_allocation(nodes, alloc, add, remove):
    after = {k: v for k, v in alloc.items() if int(k) not in remove}
    for e in add:
        after[str(e["id"])] = 0 if nodes[e["id"]].get("global_only") else e["mode"]
    return after


class FakePob:
    """A PoB2 of simple sums: ``effects`` says what each passive adds to BASE while it is active."""

    def __init__(self, nodes, links, effects, *, active=1, other_sets=(), base=None, full_dps=False):
        self.nodes = {
            i: {"id": i, "name": f"N{i}", "type": "Normal", "alloc": False, "mode": 0, "stats": [f"s{i}"], "links": [], **n}
            for i, n in nodes.items()
        }
        for a, b in links:
            self.nodes[a]["links"].append(b)
        self.effects, self.active, self.other_sets = effects, active, list(other_sets)
        self.base = {**BASE, **(base or {})}
        self.full_dps = full_dps
        self.tried: list[dict] = []
        self.applied: list[dict] = []
        self.last_error = ""

    def available(self):
        return True

    def tree_state(self, _xml, _depth):
        has_attr = any(n.get("attribute") for n in self.nodes.values())
        attrs = [{"index": 1, "name": "Strength"}, {"index": 2, "name": "Dexterity"}] if has_attr else []
        return {
            "ok": True, "nodes": list(self.nodes.values()), "active_weapon_set": self.active,
            "other_weapon_sets": self.other_sets, "full_dps": self.full_dps, "main_skill": "Spark",
            "base": dict(self.base), "attribute_options": attrs,
        }

    def _stats(self, variant, weapon_set):
        out = dict(self.base)
        if weapon_set != self.active:
            _apply_other_set_diff(self, out, weapon_set)
        _apply_variant_changes(self, out, variant, weapon_set)
        return out

    def try_tree(self, _xml, variants, _budget, weapon_set=None):
        self.tried += variants
        return [self._stats(v, weapon_set or self.active) for v in variants]

    def apply_tree(self, _xml, add, remove, other_sets):
        variant = {"add": add, "remove": remove}
        self.applied.append(variant)
        alloc = {str(i): n["mode"] for i, n in self.nodes.items() if n["alloc"]}
        after = _after_allocation(self.nodes, alloc, add, remove)
        empty = {"add": [], "remove": []}
        return {
            "ok": True,
            "before": _build_apply_side(self, empty, alloc, other_sets),
            "after": _build_apply_side(self, variant, after, other_sets),
            "without_effect": [i for i in remove if not self.effects.get(i)],
        }


START = {"alloc": True, "start": True, "type": "ClassStart", "lock": "start", "stats": []}
ON = {"alloc": True}


def names(result, side):
    return [n["name"] for n in result[side]]


def test_next_points_walk_to_the_notable_in_order_and_skip_the_dead_end():
    pob = FakePob(
        {1: START, 2: ON, 3: {}, 4: {"type": "Notable"}, 5: {}, 6: {}},
        [(1, 2), (2, 3), (3, 4), (2, 5), (5, 6)],
        {4: {"CombinedDPS": 300}, 5: {"CombinedDPS": 20}},
    )
    result = find_plan("<x/>", pob, goal="dps", points=2, mode="next")
    assert names(result, "add") == ["N3", "N4"] and result["remove"] == []
    assert [n["step"] for n in result["add"]] == [1, 2]
    assert result["dps_pct"] == 30.0 and result["points_left"] == 0
    assert result["after"] == {"dps": 1300.0, "ehp": 1000.0}
    assert "not a proven optimum" in result["summary"] and "free" not in result["summary"].lower()


def test_points_that_help_nothing_are_not_spent():
    pob = FakePob({1: START, 2: {}, 3: {}}, [(1, 2), (2, 3)], {2: {"TotalEHP": 50}})
    result = find_plan("<x/>", pob, goal="ehp", points=5, mode="next")
    assert names(result, "add") == ["N2"] and result["points_left"] == 4


def test_no_loss_refunds_what_gives_nothing_and_spends_it_again():
    pob = FakePob(
        {1: START, 2: ON, 3: ON, 4: ON, 5: {}}, [(1, 2), (2, 3), (1, 4), (4, 5)],
        {2: {"Mana": 20}, 3: {}, 4: {"CombinedDPS": 100}, 5: {"TotalEHP": 80}},
    )
    result = find_plan("<x/>", pob, goal="no_loss", points=2)
    assert names(result, "remove") == ["N3", "N2"]  # from the outside in
    assert names(result, "add") == ["N5"] and result["points_left"] == 1
    assert result["dps_pct"] == 0 and result["ehp_pct"] == 8.0
    assert result["changes"] == [{"label": "Mana", "before": 0.0, "after": -20.0, "percent": False, "better": False}]
    assert "Lower: Mana." in result["summary"]
    assert [n.get("no_effect", False) for n in result["remove"]] == [True, False]


def test_a_swap_trades_a_weak_passive_for_a_better_one():
    pob = FakePob(
        {1: START, 2: ON, 3: ON, 4: {}}, [(1, 2), (1, 3), (3, 4)],
        {2: {"CombinedDPS": 10}, 3: {"CombinedDPS": 100}, 4: {"CombinedDPS": 90}},
    )
    result = find_plan("<x/>", pob, goal="dps", points=1)
    assert names(result, "remove") == ["N2"] and names(result, "add") == ["N4"]
    assert result["dps_pct"] == 8.0


def test_nothing_found_says_so():
    pob = FakePob({1: START, 2: ON, 3: {}}, [(1, 2), (2, 3)], {2: {"CombinedDPS": 100}, 3: {"FireResist": 5}})
    result = find_plan("<x/>", pob, goal="dps", points=3)
    assert result["ok"] and not result["remove"] and not result["add"]
    assert "No passive change was found" in result["message"] and pob.applied == []


@pytest.mark.parametrize("cost", [
    {"FireResist": 1}, {"ColdResist": 1}, {"SpiritUnreserved": 11}, {"ManaUnreserved": 51}, {"Dex": 6}, {"ReqDex": -6},
])
def test_limits_are_never_broken_for_damage(cost):
    pob = FakePob({1: START, 2: ON, 3: {}}, [(1, 2), (1, 3)], {2: cost, 3: {"CombinedDPS": 500}})
    result = find_plan("<x/>", pob, goal="dps", points=1)
    assert result["remove"] == []


def test_an_already_broken_requirement_may_stay_but_not_get_worse():
    broken = {"SpiritUnreserved": -5, "Str": 5}
    pob = FakePob({1: START, 2: {}, 3: {}}, [(1, 2), (1, 3)], {
        2: {"CombinedDPS": 100}, 3: {"CombinedDPS": 200, "SpiritUnreserved": -1}}, base=broken)
    assert names(find_plan("<x/>", pob, goal="dps", points=2, mode="next"), "add") == ["N2"]


def test_the_other_stat_may_only_fall_a_little():
    def plan(ehp):
        pob = FakePob({1: START, 2: {}}, [(1, 2)], {2: {"CombinedDPS": 100, "TotalEHP": ehp}})
        return names(find_plan("<x/>", pob, goal="dps", points=1, mode="next"), "add")
    assert plan(-19) == ["N2"] and plan(-21) == []


def test_passives_pob2_cannot_calculate_and_other_locked_ones_are_never_refunded():
    pob = FakePob(
        {1: START, 2: {**ON, "lock": "not_calculated", "unsupported": ["Odd line"]}, 3: {**ON, "lock": "keystone"}, 4: ON, 5: {**ON, "lock": "jewel"}},
        [(1, 2), (1, 3), (1, 4), (4, 5)], {},
    )
    result = find_plan("<x/>", pob, points=5)
    assert result["remove"] == []  # N4 carries the socket
    assert result["kept_not_calculated"] == ["N2"]


# --- weapon sets ------------------------------------------------------------

def test_only_shared_and_active_set_passives_change_and_points_stay_in_their_pool():
    pob = FakePob(
        {1: START, 2: {**ON, "mode": 1}, 3: {**ON, "mode": 2}, 4: {}, 5: {}},
        [(1, 2), (1, 3), (1, 4), (3, 5)],
        {3: {"CombinedDPS": 5}, 4: {"CombinedDPS": 50}, 5: {"CombinedDPS": 500}}, other_sets=[2],
    )
    result = find_plan("<x/>", pob, goal="dps", points=3)
    assert names(result, "remove") == ["N2"]  # set 2's passive has no effect now, and is left alone
    assert [(n["name"], n["weapon_set"]) for n in result["add"]] == [("N4", 1)]  # N5 is only behind set 2
    assert [s["weapon_set"] for s in result["other_sets"]] == [2]


def test_shared_passives_never_path_through_a_weapon_set():
    pob = FakePob({1: START, 2: {**ON, "mode": 1}, 3: {}}, [(1, 2), (2, 3)], {3: {"CombinedDPS": 100}})
    assert find_plan("<x/>", pob, goal="dps", points=2, mode="next")["add"] == []
    in_set = find_plan("<x/>", pob, goal="dps", points=2, mode="next", weapon_set=1)
    assert [(n["name"], n["weapon_set"]) for n in in_set["add"]] == [("N3", 1)]


def test_weapon_set_points_cannot_take_or_cross_a_jewel_socket():
    pob = FakePob(
        {1: START, 2: {"type": "Socket", "global_only": True, "stats": []}, 3: {}}, [(1, 2), (2, 3)], {3: {"CombinedDPS": 100}}
    )
    assert find_plan("<x/>", pob, goal="dps", points=2, mode="next", weapon_set=1)["add"] == []
    assert names(find_plan("<x/>", pob, goal="dps", points=2, mode="next"), "add") == ["N2", "N3"]


def test_a_shared_passive_the_other_set_needs_is_kept():
    class SetTwoNeedsIt(FakePob):
        def _stats(self, variant, weapon_set):
            out = super()._stats(variant, weapon_set)
            if weapon_set == 2 and 2 in variant["remove"]:
                out["CombinedDPS"] -= 200
            return out

    args = ({1: START, 2: ON, 3: {}}, [(1, 2), (1, 3)], {3: {"CombinedDPS": 100}})
    assert names(find_plan("<x/>", FakePob(*args), points=1), "remove") == ["N2"]
    assert find_plan("<x/>", SetTwoNeedsIt(*args, other_sets=[2]), points=1)["remove"] == []


def test_another_weapon_set_than_the_calculated_one_is_refused():
    with pytest.raises(RespecError) as exc:
        find_plan("<x/>", FakePob({1: START}, [], {}, active=2), weapon_set=1)
    assert exc.value.code == "wrong_weapon_set"


# --- the tree and the limits of the search -------------------------------------

def _build_adjacency(nodes, links):
    adjacent = {i: set() for i in nodes}
    for a, b in links:
        adjacent[a].add(b)
        adjacent[b].add(a)
    return adjacent


def _neighbors_for_mode(nodes, adjacent, mode):
    near = []
    for i in nodes:
        if nodes[i].get("alloc"):
            continue
        if any(nodes[j].get("alloc") and nodes[j].get("mode", 0) in (0, mode) for j in adjacent[i]):
            near.append(i)
    return near


def _random_tree(rng):
    nodes = {0: START, **{i: {} for i in range(1, 30)}}
    links = [(rng.randrange(i), i) for i in range(1, 30)]
    links += [(rng.randrange(30), rng.randrange(30)) for _ in range(12)]
    links = [(a, b) for a, b in links if a != b]
    adjacent = _build_adjacency(nodes, links)
    for _ in range(20):
        mode = rng.choice([0, 0, 1, 2])
        near = _neighbors_for_mode(nodes, adjacent, mode)
        if near:
            nodes[rng.choice(near)] = {**ON, "mode": mode}
    return nodes, links, adjacent


def _push_reachable_neighbors(neighbors, allocated, mode, seen, *, stack):
    for other in neighbors:
        if other not in seen and allocated.get(other) in (0, mode):
            seen.add(other)
            stack.append(other)


def _reachable(allocated, adjacent, nid):
    """Walk from one passive to the start over shared passives and those of its own set."""
    seen, stack = {nid}, [nid]
    mode = allocated[nid]
    while stack:
        current = stack.pop()
        if current == 0:
            return True
        _push_reachable_neighbors(adjacent[current], allocated, mode, seen, stack=stack)
    return False


def _verify_plan_connectivity(result, have, adjacent):
    for side in ("remove", "add"):
        for node in result[side]:
            nid = int(node["name"][1:])
            if side == "remove":
                assert have.pop(nid) != 2
            else:
                have[nid] = node["weapon_set"]
            assert all(_reachable(have, adjacent, i) for i in have), (side, node)


def _verify_pool_counts(have, before):
    for pool in (0, 1):  # no pool spends more than it refunded
        assert sum(m == pool for m in have.values()) <= sum(m == pool for m in before.values())
    assert sum(m == 2 for m in have.values()) == sum(m == 2 for m in before.values())


@pytest.mark.parametrize("seed", range(40))
def test_plans_on_random_trees_stay_connected_and_orders_are_playable(seed):
    rng = random.Random(seed)
    nodes, links, adjacent = _random_tree(rng)
    effects = {i: {"CombinedDPS": rng.choice([0, 0, 5, 20, 60]), "TotalEHP": rng.choice([0, 0, 10, 40])} for i in nodes if i}
    goal = rng.choice(["no_loss", "dps", "ehp"])
    result = find_plan("<x/>", FakePob(nodes, links, effects), goal=goal, points=4)
    have = {i: n.get("mode", 0) for i, n in nodes.items() if n.get("alloc")}
    before = dict(have)
    _verify_plan_connectivity(result, have, adjacent)
    _verify_pool_counts(have, before)
    if goal == "no_loss":
        assert result["after"]["dps"] >= result["before"]["dps"] and result["after"]["ehp"] >= result["before"]["ehp"]


def test_passives_only_a_jewel_holds_are_not_judged_by_their_path():
    pob = FakePob({1: START, 2: {**ON, "lock": "special"}, 3: ON}, [(1, 3)], {})
    tree = Tree(pob.tree_state("", 1))
    assert tree.loose == {2} and tree.is_connected(tree.taken(Plan()))
    assert names(find_plan("<x/>", pob, points=3), "remove") == ["N3"]


def test_the_search_stops_at_its_limit_and_reports_what_it_had():
    nodes = {0: START, **{i: {} for i in range(1, 200)}}
    pob = FakePob(nodes, [(i - 1 if i < 8 else 0, i) for i in range(1, 200)], {i: {"CombinedDPS": i} for i in nodes})
    result = find_plan("<x/>", pob, goal="dps", points=5, mode="next", max_evaluations=300)
    assert result["evaluations"] <= 300 and result["search_complete"] is False
    assert result["add"] and result["after"]["dps"] > 1000
    timed_out = find_plan("<x/>", pob, goal="dps", points=5, mode="next", seconds=0)
    assert timed_out["search_complete"] is False and timed_out["add"] == []


def test_travel_passives_take_the_attribute_that_helps_most():
    pob = FakePob(
        {1: START, 2: {"attribute": True, "name": "Attribute"}, 3: {"type": "Notable"}}, [(1, 2), (2, 3)],
        {2: {1: {"Str": 5}, 2: {"Dex": 5, "CombinedDPS": 10}}, 3: {"CombinedDPS": 100}},
    )
    result = find_plan("<x/>", pob, goal="dps", points=2, mode="next")
    assert names(result, "add") == ["Dexterity", "N3"]
    assert result["add"][0]["attribute"] == "Dexterity" and result["dps_pct"] == 11.0


def test_a_plan_pob2_disagrees_with_after_a_fresh_calculation_is_dropped():
    class Pruned(FakePob):
        def apply_tree(self, *args):
            out = super().apply_tree(*args)
            out["after"]["allocated"].popitem()  # PoB2 dropped a passive as unconnected
            return out

    result = find_plan("<x/>", Pruned({1: START, 2: {}}, [(1, 2)], {2: {"CombinedDPS": 100}}), goal="dps", points=1, mode="next")
    assert result["add"] == [] and result["message"]


def test_builds_without_dps_are_not_told_that_damage_is_useless():
    pob = FakePob({1: START, 2: {}}, [(1, 2)], {2: {"TotalEHP": 50}}, base={"CombinedDPS": 0})
    assert passive_respec("<x/>", pob)["error"] == "no_dps"
    assert names(find_plan("<x/>", pob, goal="ehp", points=1, mode="next"), "add") == ["N2"]


def test_minion_builds_use_the_minions_dps_and_keep_their_life():
    pob = FakePob(
        {1: START, 2: ON, 3: ON}, [(1, 2), (1, 3)], {2: {"MinionLife": 10}},
        base={"CombinedDPS": 0, "MinionDPS": 500.0, "MinionLife": 100.0},
    )
    result = find_plan("<x/>", pob, points=2)
    assert result["dps_stat"] == "MinionDPS" and names(result, "remove") == ["N3"]


def test_bad_options_are_refused():
    pob = FakePob({1: START}, [], {})
    for bad in ({"goal": "best"}, {"points": 0}, {"points": 99}, {"mode": "all"}):
        assert passive_respec("<x/>", pob, **bad)["error"] == "bad_request"


# --- engine client --------------------------------------------------------------

@pytest.mark.parametrize("restored", [True, False])
def test_engine_knows_whether_the_original_build_is_loaded_again(monkeypatch, restored):
    engine = PobEngine()
    monkeypatch.setattr(engine, "available", lambda: True)
    monkeypatch.setattr(engine, "_ensure_started", lambda: None)
    sent = []

    def request(payload, _timeout):
        sent.append(payload["op"])
        if payload["op"] == "tree_apply":
            assert payload["xml"] == "<a/>" and engine._loaded_key is None
            return {"ok": True, "restored": restored}
        return {"ok": True, "results": [{"Life": 1}, "skipped", False]}

    monkeypatch.setattr(engine, "_request", request)
    assert engine.apply_tree("<a/>", [], [], [])["ok"]
    assert engine.try_tree("<a/>", [{}, {}, {}], 1.0) == [{"Life": 1}, None, None]
    assert sent == ["load", "tree_apply", "try_tree"] if restored else ["load", "tree_apply", "load", "try_tree"]


# --- API, command line, MCP -------------------------------------------------------

@pytest.fixture
def session_build(monkeypatch, tmp_path):
    from app import pob_parser as _pp

    monkeypatch.setattr(_pp, "BUILD_XML_CACHE_DIR", tmp_path)
    xml = tmp_path / "build.xml"
    xml.write_text("<PathOfBuilding2/>", encoding="utf-8")
    build = {"url": "PoB2 Share Code", "pob_xml_path": str(xml)}
    monkeypatch.setattr(
        main_mod.session_store, "get_session",
        lambda sid, **_k: {"id": sid, "loaded_build": build or None} if sid == "s1" else None,
    )
    return build


def test_api_returns_the_plan_and_keeps_it_for_the_chat_only_when_asked(monkeypatch, session_build):
    seen = {}
    monkeypatch.setattr(main_mod, "passive_respec", lambda xml, _e, **o: seen.update(xml=xml, **o) or {"ok": True, "add": []})
    client = TestClient(main_mod.app)
    body = {"session_id": "s1", "goal": "dps", "points": 3, "mode": "next"}
    assert client.post("/api/passive-respec", json=body).json() == {"ok": True, "add": [], "build_id": "build"}
    assert seen == {"xml": "<PathOfBuilding2/>", "goal": "dps", "points": 3, "mode": "next", "weapon_set": None}
    assert respec.take_chat_result("s1") is None
    client.post("/api/passive-respec", json={**body, "from_chat": True})
    assert respec.take_chat_result("s1") == {"ok": True, "add": [], "build_id": "build"}
    assert respec.take_chat_result("s1") is None


def test_api_says_why_there_is_no_result(monkeypatch, session_build):
    client = TestClient(main_mod.app)
    ask = {"session_id": "s1"}
    assert client.post("/api/passive-respec", json={"session_id": "nope"}).status_code == 404
    assert client.post("/api/passive-respec", json={**ask, "points": 99}).status_code == 422
    assert client.post("/api/passive-respec", json=ask).json()["error"] == "calculation_failed"
    monkeypatch.setattr(main_mod.pob_engine, "available", lambda: False)
    monkeypatch.setattr(main_mod.pob_engine, "unavailable_reason", lambda: {"code": "pob2_not_installed"})
    missing = client.post("/api/passive-respec", json=ask).json()
    assert missing["error"] == "pob2_not_installed" and "not found on this PC" in missing["message"]
    session_build.update(url="https://mobalytics.gg/poe-2/x")
    session_build.pop("pob_xml_path")
    assert client.post("/api/passive-respec", json=ask).json()["error"] == "not_pob2_build"
    session_build.clear()
    assert client.post("/api/passive-respec", json=ask).json()["error"] == "no_build"


def test_cli_asks_the_app_for_a_session_and_calculates_a_stored_build_itself(monkeypatch, tmp_path, capsys):
    from app import pob_parser
    from app.tools import passive_respec_tool
    from scripts import poe2_tool

    calls = []
    monkeypatch.setattr(passive_respec_tool, "post_to_app", lambda *a: calls.append(a) or {"ok": True})
    monkeypatch.setattr(passive_respec_tool, "passive_respec", lambda xml, _e, **o: calls.append((xml, o)) or {"ok": True})
    monkeypatch.setattr(pob_parser, "BUILD_XML_CACHE_DIR", tmp_path)
    (tmp_path / f"{'a' * 40}.xml").write_text("<b/>", encoding="utf-8")

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["poe2_tool.py", "passive-respec", *args])
        poe2_tool.main()
        return json.loads(capsys.readouterr().out)

    assert run("--session", "s1", "--goal", "ehp", "--points", "2") == {"ok": True}
    assert calls[-1][:3] == (
        "/api/passive-respec",
        {"session_id": "s1", "from_chat": True, "goal": "ehp", "points": 2, "mode": "respec", "weapon_set": None}, None,
    )
    assert run("--build", "a" * 40, "--mode", "next") == {"ok": True}
    assert calls[-1] == ("<b/>", {"goal": "no_loss", "points": 5, "mode": "next", "weapon_set": None})
    assert run("--build", "b" * 40)["error"] == "unknown_build"
    assert run("--build", "../secret")["error"] == "unknown_build"


def test_mcp_tool_calculates_an_imported_build(monkeypatch):
    import mcp_server

    seen = {}
    monkeypatch.setattr(mcp_server, "respec_for_build", lambda build, options: seen.update(build=build, **options) or {"ok": True})
    assert asyncio.run(mcp_server.poe2_passive_respec(build="x.xml", goal="dps"))["ok"] is True
    assert seen == {"build": "x.xml", "goal": "dps", "points": 5, "mode": "respec", "weapon_set": None}


def test_mcp_tool_accepts_session_id_and_rejects_missing_target(monkeypatch):
    import mcp_server

    session_calls = []
    build_calls = []
    monkeypatch.setattr(
        mcp_server,
        "respec_for_session",
        lambda session_id, options: session_calls.append((session_id, options)) or {"ok": True},
    )
    monkeypatch.setattr(
        mcp_server,
        "respec_for_build",
        lambda build, options: build_calls.append((build, options)) or {"ok": True},
    )
    res = asyncio.run(
        mcp_server.poe2_passive_respec(session_id=" sess-1 ", goal="ehp", points=3, mode="next", weapon_set=1)
    )
    assert res["ok"] is True
    assert session_calls == [("sess-1", {"goal": "ehp", "points": 3, "mode": "next", "weapon_set": 1})]
    assert build_calls == []

    missing_default = asyncio.run(mcp_server.poe2_passive_respec())
    missing_blank = asyncio.run(mcp_server.poe2_passive_respec(build="  ", session_id="  "))
    assert missing_default["ok"] is False and missing_default["error"] == "invalid_input"
    assert missing_blank["ok"] is False and missing_blank["error"] == "invalid_input"
    assert len(session_calls) == 1 and build_calls == []


# --- chat ---------------------------------------------------------------------------

PLAN = {"ok": True, "remove": [{"id": "1", "name": "N1"}], "add": [], "summary": "refund 1"}


def _chat_turn(monkeypatch, tmp_path, text, tool, *, build=True, leftover=None):
    from app import agent
    from app.config import Settings
    from app.sessions import SessionStore

    store = SessionStore(db_path=tmp_path / "sessions.db")
    xml = {"pob_xml_path": str(tmp_path / "b.xml")} if build else {}
    sid = store.create_session(loaded_build={"title": "B", "url": "pob2-local://x", "variants": [], **xml})["id"]
    prompts = []

    async def cli_turn(**kw):
        prompts.append(kw["prompt"])
        if tool:
            respec.remember_for_chat(sid, tool)
        yield {"type": "token", "text": "Answer."}
        yield {"type": "_turn_result", "conversation_id": "c", "response": "Answer.", "streamed_any_delta": True}

    async def run():
        return [e async for e in agent.stream_poe2_chat(
            history=[{"role": "user", "content": text}], session_id=sid, api_base_url="http://127.0.0.1:8793",
            loaded_build={"title": "B", "url": "pob2-local://x", "items": [], **xml},
        )]

    monkeypatch.setattr(agent, "session_store", store)
    monkeypatch.setattr(agent, "get_settings", lambda: Settings(_env_file=None, cli_provider="gemini"))
    monkeypatch.setattr(agent, "resolve_gemini_api_key", lambda: ("test-key", "env"))
    monkeypatch.setattr(agent, "_run_ai_turn", cli_turn)
    if leftover:
        respec.remember_for_chat(sid, leftover)
    events = asyncio.run(run())
    assert respec.take_chat_result(sid) is None
    return sid, prompts[0], [e["plan"] for e in events if e["type"] == "passive_plan"], store.get_session(sid)["messages"][-1]


@pytest.mark.parametrize("text", ["where do my next 5 points go?", "\u6b21\u306e\u30dd\u30a4\u30f3\u30c8\u306f\uff1f", "hello"])
def test_chat_model_gets_the_tool_in_every_language_and_its_result_is_shown_and_saved(monkeypatch, tmp_path, text):
    sid, prompt, plans, saved = _chat_turn(monkeypatch, tmp_path, text, PLAN)
    assert f'poe2_passive_respec(session_id="{sid}", goal=' in prompt
    assert "scripts/poe2_tool.py" not in prompt
    assert plans == [PLAN] and saved["passive_plan"] == PLAN and saved["content"] == "Answer."


def test_chat_shows_no_result_of_another_answer_and_no_empty_one(monkeypatch, tmp_path):
    *_, plans, saved = _chat_turn(monkeypatch, tmp_path, "hi", None, leftover=PLAN)
    assert plans == [] and saved["passive_plan"] is None
    *_, plans, saved = _chat_turn(monkeypatch, tmp_path, "hi", {**PLAN, "remove": []})
    assert plans == [] and saved["passive_plan"] is None


def test_chat_without_a_pob2_build_does_not_offer_the_tool(monkeypatch, tmp_path):
    _, prompt, plans, _ = _chat_turn(monkeypatch, tmp_path, "where do my next 5 points go?", None, build=False)
    assert "PASSIVE RESPEC TOOL" not in prompt and plans == []


# --- the real PoB2 ----------------------------------------------------------------

real_pob2 = pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
_SKILL = (
    '<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1" set1="true" set2="true" set3="true">'
    '<Gem enabled="true" count="1" level="10" quality="0" nameSpec="Lightning Arrow" skillId="LightningArrowPlayer" '
    'gemId="Metadata/Items/Gems/SkillGemLightningArrow" variantId="LightningArrow" enableGlobal1="true" enableGlobal2="true"/>'
    "</Skill></SkillSet></Skills>"
)
_RANGER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
    '<Build level="60" className="Ranger" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1"/>'
    f"<Items/>{_SKILL}<Tree/><Config/></PathOfBuilding2>"
)


def _change_nodes_attr(el: ET.Element, key: str, gone: set[str], extra: list[object]) -> None:
    ids = [n for n in (el.get(key) or "").split(",") if n and n not in gone]
    el.set(key, ",".join(ids + [str(i) for i in extra]))


def _ensure_subelement(parent: ET.Element, tag: str) -> ET.Element:
    found = parent.find(tag)
    return found if found is not None else ET.SubElement(parent, tag)


def _update_weapon_sets(spec: ET.Element, add: list[dict[str, object]], gone: set[str]) -> None:
    for number in (1, 2, 3):
        el = spec.find(f"WeaponSet{number}")
        extra = [e["id"] for e in add if e["mode"] == number]
        if el is None and extra:
            el = ET.SubElement(spec, f"WeaponSet{number}")
        if el is not None:
            _change_nodes_attr(el, "nodes", gone, extra)


def _update_attribute_overrides(
    spec: ET.Element, add: list[dict[str, object]], gone: set[str], attribute_lists: dict[int, str]
) -> None:
    chosen = _ensure_subelement(_ensure_subelement(spec, "Overrides"), "AttributeOverride")
    for index, key in attribute_lists.items():
        extra = [e["id"] for e in add if e.get("attribute") == index]
        _change_nodes_attr(chosen, key, gone, extra)


def edited_xml(xml: str, add: list[dict[str, object]], remove: list[int], attribute_lists: dict[int, str]) -> str:
    """The build XML with the passives changed by hand, without any of the engine's own code."""
    root = ET.fromstring(xml)
    tree = root.find("Tree")
    assert tree is not None
    spec = tree.findall("Spec")[int(tree.get("activeSpec") or 1) - 1]
    gone = {str(i) for i in remove}
    _change_nodes_attr(spec, "nodes", gone, [e["id"] for e in add])
    _update_weapon_sets(spec, add, gone)
    _update_attribute_overrides(spec, add, gone, attribute_lists)
    url = spec.find("URL")
    if url is not None:
        spec.remove(url)
    return ET.tostring(root, encoding="unicode")


class Spy:
    """The real engine, remembering the change the reported numbers belong to."""

    def __init__(self, engine):
        self._engine = engine
        self.applied = None

    def __getattr__(self, name):
        return getattr(self._engine, name)

    def apply_tree(self, xml, add, remove, other_sets):
        result = self._engine.apply_tree(xml, add, remove, other_sets)
        self.applied = (add, remove, result)
        return result


_ATTR_LIST_NAMES = {"Strength": "strNodes", "Dexterity": "dexNodes", "Intelligence": "intNodes"}


def _assert_fresh_stats(result, before, after):
    key = result["dps_stat"]
    for side, fresh in (("before", before), ("after", after)):
        assert result[side]["dps"] == pytest.approx(fresh["base"].get(key) or 0, rel=1e-9)
        assert result[side]["ehp"] == pytest.approx(fresh["base"]["TotalEHP"], rel=1e-9)


def _wanted_modes(state, add, remove):
    wanted = {n["id"]: n["mode"] for n in state["nodes"] if n["alloc"] and n["id"] not in remove}
    for e in add:
        wanted[e["id"]] = e["mode"]
    return wanted


def _expected_modes(state, after, add, remove):
    wanted = _wanted_modes(state, add, remove)
    sockets = {n["id"] for n in after["nodes"] if n.get("global_only")}
    return {i: 0 if i in sockets else m for i, m in wanted.items()}


def _assert_fresh_allocation(state, after, add, remove):
    got = {n["id"]: n["mode"] for n in after["nodes"] if n["alloc"]}
    assert got == _expected_modes(state, after, add, remove)  # PoB2 prunes what is not connected
    tree = Tree(after)
    assert tree.is_connected(tree.taken(Plan())) and tree.loose <= Tree(state).loose


def assert_matches_an_independent_calculation(engine, xml, **options):
    """Reported before / after == PoB2 loading a hand-edited XML, and that tree keeps every passive."""
    spy = Spy(engine)
    state = engine.tree_state(xml, 1)
    result = find_plan(xml, spy, **options)
    if not (result["add"] or result["remove"]):
        return result
    add, remove, _ = spy.applied
    lists = {o["index"]: _ATTR_LIST_NAMES[o["name"]] for o in state["attribute_options"]}
    after = engine.tree_state(edited_xml(xml, add, remove, lists), 1)
    before = engine.tree_state(xml, 1)
    assert after, engine.last_error
    _assert_fresh_stats(result, before, after)
    _assert_fresh_allocation(state, after, add, remove)
    return result


def _is_plain_path(tree, path, taken):
    if len(path) != 3 or (taken & set(path)):
        return False
    return not any(tree.nodes[i].get("attribute") or tree.nodes[i].get("global_only") for i in path)


def _build_dual_set_xml(engine, xml):
    spy = Spy(engine)
    find_plan(xml, spy, goal="ehp", points=8, mode="next")
    xml = spy.applied[2]["xml"]
    find_plan(xml, spy, goal="dps", points=3, mode="next", weapon_set=1)
    in_set_one = spy.applied[0]
    xml = spy.applied[2]["xml"]
    taken = {e["id"] for e in in_set_one}
    tree = Tree(engine.tree_state(xml, 3))
    path = next(p for p in tree.paths(Plan(), 2, 3).values() if _is_plain_path(tree, p, taken))
    return engine.apply_tree(xml, [{"id": i, "mode": 2} for i in path], [], [])["xml"], taken, path


def _assert_dual_set_modes(state, taken, path):
    modes = {n["id"]: n["mode"] for n in state["nodes"] if n["alloc"]}
    assert state["active_weapon_set"] == 1 and state["other_weapon_sets"] == [2]
    assert {i for i, m in modes.items() if m == 1} == taken
    assert {i for i, m in modes.items() if m == 2} == set(path)


def _assert_dual_set_goals(engine, xml):
    for goal in ("no_loss", "dps", "ehp"):
        result = assert_matches_an_independent_calculation(engine, xml, goal=goal, points=4)
        assert all(n["weapon_set"] in (0, 1) for n in result["remove"] + result["add"])
        expected = [2] if (result["add"] or result["remove"]) else []
        assert [s["weapon_set"] for s in result["other_sets"]] == expected


@real_pob2
def test_real_pob2_install_plans_match_a_fresh_calculation():
    from tests.test_overlay import SAMPLE_BOW_NEW

    engine = PobEngine()
    try:
        xml = engine.equip_item(_RANGER, SAMPLE_BOW_NEW, "Weapon 1")["xml"]
        assert engine.tree_state(xml, 1)["base"]["CombinedDPS"] > 0
        first = assert_matches_an_independent_calculation(engine, xml, goal="dps", points=6, mode="next")
        assert first["dps_pct"] > 0 and 1 <= len(first["add"]) <= 6

        xml, taken, path = _build_dual_set_xml(engine, xml)
        state = engine.tree_state(xml, 1)
        _assert_dual_set_modes(state, taken, path)
        _assert_dual_set_goals(engine, xml)
        assert engine.tree_state(xml, 1) == state
    finally:
        engine.shutdown()


@real_pob2
def test_real_pob2_install_tries_passives_without_changing_the_build():
    engine = PobEngine()
    try:
        state = engine.tree_state(_RANGER, 3)
        near = [n for n in state["nodes"] if not n["alloc"]][:20]
        variants = [{"add": [{"id": n["id"], "mode": m, "attribute": 1}], "remove": []} for n in near for m in (0, 1, 2)]
        first = engine.try_tree(_RANGER, variants, 20)
        assert len(first) == len(variants) and all(first)
        # A passive of set 2 does nothing while PoB2 calculates with set 1
        assert all(s == state["base"] for s in first[2::3])
        assert any(s != state["base"] for s in first[0::3])
        assert engine.try_tree(_RANGER, variants, 20) == first
        assert engine.tree_state(_RANGER, 3) == state
        assert engine.try_tree(_RANGER, [{"add": [{"id": 1, "mode": 0}], "remove": []}], 5) == [None]
    finally:
        engine.shutdown()


def test_a_stat_that_leaves_pob2s_side_bar_is_not_reported_as_zero():
    """PoB2 hides Effective Crit Chance at 100% hit chance, where it equals Crit Chance."""
    from app.passive_respec import _changes

    def row(stat, value, **extra):
        return {"stat": stat, "label": stat, "value": value, "better": "higher", **extra}

    before = [row("CritChance", 6.71), row("Ward", 5, hidden=True), row("Leech", 3)]
    after = [row("CritChance", 6.85, hidden=True), row("Ward", 9, hidden=True)]
    assert [(c["label"], c["before"], c["after"]) for c in _changes(before, after, set())] == [
        ("Leech", 3, 0), ("CritChance", 6.71, 6.85),
    ]


# --- passives whose condition is off in PoB2's Config -------------------------


def test_a_passive_that_waits_for_a_condition_is_kept_and_named():
    pob = FakePob({1: START, 2: {**ON, "lock": "condition_off"}, 3: ON}, [(1, 2), (1, 3)], {})
    result = find_plan("<x/>", pob, points=5)
    assert names(result, "remove") == ["N3"]
    assert result["kept_condition_off"] == [{"name": "N2", "stats": ["s2"]}]
    assert "N2" in result["summary"].split("Kept, because")[1]


@real_pob2
def test_real_pob2_harness_the_elements_is_no_free_refund():
    from tests.test_overlay import SAMPLE_BOW_NEW

    harness = 12611
    engine = PobEngine()

    def look(xml: str) -> tuple[str | None, dict]:
        state = engine.tree_state(xml, 1)
        return next(n for n in state["nodes"] if n["id"] == harness).get("lock"), state["base"]

    try:
        xml = engine.equip_item(_RANGER, SAMPLE_BOW_NEW, "Weapon 1")["xml"]
        path = Tree(engine.tree_state(xml, 40)).paths(Plan(), 0, 40)[harness]
        xml = engine.apply_tree(xml, [{"id": i, "mode": 0} for i in path], [], [])["xml"]
        lock, base = look(xml)
        assert lock == "condition_off"
        # Trying its conditions left nothing behind
        assert engine.try_tree(xml, [{"add": [], "remove": []}], 10, None)[0]["CombinedDPS"] == base["CombinedDPS"]

        root = ET.fromstring(xml)
        config = root.find("Config/ConfigSet")
        for ailment in ("Shocked", "Electrocuted", "Frozen", "Chilled", "Ignited"):
            ET.SubElement(config, "Input", name=f"conditionEnemy{ailment}", boolean="true")
        # With the ailments on in the Config PoB2 shows what it gives, so its number decides
        assert look(ET.tostring(root, encoding="unicode"))[0] is None
    finally:
        engine.shutdown()


# --- passives that raise maximum Rage while the Config holds less -------------


def test_a_passive_that_needs_more_rage_than_the_config_has_is_kept_and_said_so():
    rage = {"now": 30, "maximum": 48}
    pob = FakePob({1: START, 2: {**ON, "lock": "condition_off", "rage_below_maximum": rage}, 3: ON}, [(1, 2), (1, 3)], {})
    result = find_plan("<x/>", pob, points=5)
    assert names(result, "remove") == ["N3"]
    assert result["kept_condition_off"] == [{"name": "N2", "stats": ["s2"], "rage_below_maximum": rage}]
    assert "N2" in result["summary"].split("Rage at 30 of 48")[1]
    assert "their condition is off" not in result["summary"]


def _with_rage_config(xml: str, rage: int | None, *, gains_rage: bool = True) -> str:
    root = ET.fromstring(xml)
    config = root.find("Config/ConfigSet")
    assert config is not None
    if gains_rage:
        ET.SubElement(config, "Input", name="customMods", string="Gain 1 Rage on Melee Hit")
    if rage is not None:
        ET.SubElement(config, "Input", name="multiplierRage", number=str(rage))
    return ET.tostring(root, encoding="unicode")


def _find_nearest_rage_node(tree: Tree) -> tuple[int, tuple[int, ...]]:
    gives_rage = {i for i, n in tree.nodes.items() if any("to Maximum Rage" in str(s) for s in (n.get("stats") or []))}
    return min(
        ((i, p) for i, p in tree.paths(Plan(), 0, 40).items() if i in gives_rage),
        key=lambda found: len(found[1]),
    )


@real_pob2
def test_real_pob2_maximum_rage_is_no_free_refund_below_full_rage():
    from tests.test_overlay import SAMPLE_BOW_NEW

    engine = PobEngine()
    try:
        xml = engine.equip_item(_RANGER, SAMPLE_BOW_NEW, "Weapon 1")["xml"]
        node, path = _find_nearest_rage_node(Tree(engine.tree_state(xml, 40)))
        xml = engine.apply_tree(xml, [{"id": i, "mode": 0} for i in path], [], [])["xml"]

        def look(**config) -> tuple[str | None, dict | None]:
            state = engine.tree_state(_with_rage_config(xml, **config), 1)
            found = next(n for n in state["nodes"] if n["id"] == node)
            return found.get("lock"), found.get("rage_below_maximum")

        lock, rage = look(rage=30)
        assert lock == "condition_off" and rage["now"] == 30 < rage["maximum"]
        assert look(rage=None) == ("condition_off", {"now": 0, "maximum": rage["maximum"]})
        # At full Rage PoB2 shows what the passive gives, so its number decides
        assert look(rage=200) == (None, None)
        # Without any source of Rage it gives nothing in play either
        assert look(rage=30, gains_rage=False) == (None, None)
    finally:
        engine.shutdown()
