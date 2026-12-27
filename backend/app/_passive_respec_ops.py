from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from typing import Protocol, TypeGuard

Stats = dict[str, object]
NodeDict = dict[str, object]
RowDict = dict[str, object]

SHARED = 0
_NO_LOSS_PCT = -0.001
_RESISTS = ("FireResist", "ColdResist", "LightningResist", "ChaosResist")
_POOLS = ("SpiritUnreserved", "ManaUnreserved", "LifeUnreserved")
_ATTRIBUTES = (("Str", "ReqStr"), ("Dex", "ReqDex"), ("Int", "ReqInt"))


class TreeEngine(Protocol):
    last_error: str

    def tree_state(self, build_xml: str, depth: int) -> dict[str, object] | None: ...

    def try_tree(
        self,
        build_xml: str,
        variants: list[dict[str, object]],
        budget_s: float,
        weapon_set: int | None = None,
    ) -> list[Stats | None] | None: ...

    def apply_tree(
        self,
        build_xml: str,
        add: list[dict[str, object]],
        remove: list[int],
        other_sets: list[int],
    ) -> dict[str, object] | None: ...


class RespecEngine(TreeEngine, Protocol):
    def available(self) -> bool: ...

    def unavailable_reason(self) -> dict[str, object] | None: ...


def is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def as_float(val: object) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str) and val:
        return float(val)
    return 0.0


def as_int(val: object, default: int = 0) -> int:
    if isinstance(val, (bool, int, float)):
        return int(val)
    if isinstance(val, str) and val:
        return int(val)
    return default


def as_str(val: object, default: str = "") -> str:
    return val if isinstance(val, str) else default


def as_str_dict(raw: object) -> dict[str, object]:
    if not is_obj_dict(raw):
        return {}
    return {str(k): v for k, v in raw.items()}


def as_dict_list(raw: object) -> list[dict[str, object]]:
    if not is_obj_list(raw):
        return []
    return [as_str_dict(item) for item in raw if is_obj_dict(item)]


def as_int_list(raw: object) -> list[int]:
    if not is_obj_list(raw):
        return []
    return [as_int(item) for item in raw]


def as_int_set(raw: object) -> set[int]:
    if not is_obj_list(raw):
        return set()
    return {as_int(item) for item in raw}


def as_str_int_dict(raw: object) -> dict[str, int]:
    if not is_obj_dict(raw):
        return {}
    return {str(k): as_int(v) for k, v in raw.items()}


def as_stats_map(raw: object) -> dict[str, Stats]:
    if not is_obj_dict(raw):
        return {}
    return {str(k): as_str_dict(v) for k, v in raw.items() if is_obj_dict(v)}


def as_str_list(raw: object) -> list[str]:
    if not is_obj_list(raw):
        return []
    return [str(item) for item in raw]


def pct(before: object, after: object) -> float:
    before_f, after_f = as_float(before), as_float(after)
    return (after_f / before_f - 1) * 100 if before_f > 0 else 0.0


def _stat_num(source: Stats, key: str) -> float:
    return as_float(source.get(key))


def _resists_ok(base: Stats, stats: Stats) -> bool:
    return all(_stat_num(stats, key) >= _stat_num(base, key) - 1e-6 for key in _RESISTS)


def _pools_ok(base: Stats, stats: Stats) -> bool:
    return all(_stat_num(stats, key) >= min(0.0, _stat_num(base, key)) - 1e-6 for key in _POOLS)


def _attributes_ok(base: Stats, stats: Stats) -> bool:
    for have, need in _ATTRIBUTES:
        deficit_after = _stat_num(stats, need) - _stat_num(stats, have)
        deficit_before = max(0.0, _stat_num(base, need) - _stat_num(base, have))
        if deficit_after > deficit_before + 1e-6:
            return False
    return True


def keeps_limits(base: Stats, stats: Stats) -> bool:
    """No resistance falls, nothing becomes over-reserved, no attribute requirement breaks."""
    return _resists_ok(base, stats) and _pools_ok(base, stats) and _attributes_ok(base, stats)


def dps_stat(state: dict[str, object]) -> str:
    """The damage number that describes this build: Full DPS, the main skill's, or its minions'."""
    if state.get("full_dps"):
        return "FullDPS"
    base = as_str_dict(state.get("base"))
    if not base.get("CombinedDPS") and base.get("MinionDPS"):
        return "MinionDPS"
    return "CombinedDPS"


def build_links(nodes: dict[int, NodeDict]) -> dict[int, set[int]]:
    links: dict[int, set[int]] = {nid: set() for nid in nodes}
    for nid, node in nodes.items():
        _add_node_links(nid, node, nodes, links)
    return links


def _add_node_links(
    nid: int, node: NodeDict, nodes: dict[int, NodeDict], links: dict[int, set[int]]
) -> None:
    for other in as_int_list(node.get("links")):
        if other in nodes:
            links[nid].add(other)
            links[other].add(nid)


def _collect_mode_nodes(seen: set[int], taken: dict[int, int], mode: int) -> set[int]:
    return {nid for nid in seen if taken[nid] == mode}


def connected_for_mode(
    starts: set[int],
    links: dict[int, set[int]],
    taken: dict[int, int],
    mode: int,
) -> set[int]:
    seen = set(starts & taken.keys())
    queue: deque[int] = deque(seen)
    allowed_modes = (SHARED, mode)
    while queue:
        curr = queue.popleft()
        _visit_mode_neighbors(links[curr], taken, allowed_modes, seen=seen, queue=queue)
    return _collect_mode_nodes(seen, taken, mode)


def _visit_mode_neighbors(
    neighbors: set[int],
    taken: dict[int, int],
    allowed_modes: tuple[int, int],
    *,
    seen: set[int],
    queue: deque[int],
) -> None:
    for other in neighbors:
        if other not in seen and taken.get(other) in allowed_modes:
            seen.add(other)
            queue.append(other)


def connected_nodes(
    starts: set[int], links: dict[int, set[int]], taken: dict[int, int]
) -> set[int]:
    out = set(starts & taken.keys())
    for mode in sorted(set(taken.values()) | {SHARED}):
        out |= connected_for_mode(starts, links, taken, mode)
    return out


def is_path_source(
    nid: int, mode_val: int, target_mode: int, *, loose: set[int], node: NodeDict
) -> bool:
    if mode_val not in (SHARED, target_mode) or nid in loose:
        return False
    if node.get("lock") == "ascendancy":
        return False
    return node.get("type") != "AscendClassStart"


def _is_available_node(
    other: int, node: NodeDict, found: dict[int, tuple[int, ...]], taken: dict[int, int]
) -> bool:
    if other in found or other in taken:
        return False
    return not node.get("alloc")


def can_step_to(
    other: int,
    node: NodeDict,
    found: dict[int, tuple[int, ...]],
    *,
    taken: dict[int, int],
    mode: int,
) -> bool:
    if not _is_available_node(other, node, found, taken):
        return False
    # Keystones and jewel sockets are always shared: a weapon set cannot path through them
    return mode == SHARED or not node.get("global_only")


def _row_key(row: RowDict) -> tuple[str, str]:
    return (as_str(row.get("stat")), as_str(row.get("label")))


def _present_sides(
    key: tuple[str, str], old: dict[tuple[str, str], RowDict], new: dict[tuple[str, str], RowDict]
) -> list[RowDict]:
    return [side[key] for side in (old, new) if key in side]


def _both_hidden(
    key: tuple[str, str], old: dict[tuple[str, str], RowDict], new: dict[tuple[str, str], RowDict]
) -> bool:
    sides = _present_sides(key, old, new)
    if not sides:
        return False
    return all(bool(item.get("hidden")) for item in sides)


def _skip_change(stat_name: str, label: str, diff: float, *, hidden: set[str], seen: set[str]) -> bool:
    if stat_name in hidden or stat_name.startswith("Req"):
        return True
    return abs(diff) <= 0.001 or label in seen


def _side_value(mapping: dict[tuple[str, str], RowDict], key: tuple[str, str]) -> float:
    row = mapping.get(key)
    return as_float(row.get("value")) if row else 0.0


def _make_change_item(row: RowDict, label: str, was: float, now: float) -> dict[str, object]:
    better = (now > was) == (row.get("better") != "lower")
    return {
        "label": label,
        "before": round(was, 2),
        "after": round(now, 2),
        "percent": bool(row.get("percent")),
        "better": better,
    }


def _row_change_entry(
    key: tuple[str, str],
    old: dict[tuple[str, str], RowDict],
    new: dict[tuple[str, str], RowDict],
    *,
    hidden: set[str],
    seen: set[str],
) -> dict[str, object] | None:
    if _both_hidden(key, old, new):
        return None
    row = old.get(key) or new[key]
    was, now = _side_value(old, key), _side_value(new, key)
    label = as_str(row.get("label"))
    if _skip_change(key[0], label, now - was, hidden=hidden, seen=seen):
        return None
    seen.add(label)
    return _make_change_item(row, label, was, now)


def _row_map(rows: Sequence[RowDict]) -> dict[tuple[str, str], RowDict]:
    return {_row_key(r): r for r in rows}


def compute_changes(
    before: Sequence[RowDict], after: Sequence[RowDict], hidden: set[str]
) -> list[dict[str, object]]:
    """Every other stat of PoB2's side bar the plan changes, what gets worse first."""
    old, new = _row_map(before), _row_map(after)
    out: list[dict[str, object]] = []
    seen: set[str] = set()
    for key in {**old, **new}:
        entry = _row_change_entry(key, old, new, hidden=hidden, seen=seen)
        if entry is not None:
            out.append(entry)
    return sorted(out, key=lambda item: bool(item["better"]))


def _format_summary_group(result: dict[str, object], key: str, verb: str, sep: str) -> str | None:
    items = as_dict_list(result.get(key))
    if not items:
        return None
    names = sep.join(as_str(n.get("name")) for n in items)
    return f"{verb} {len(items)}: {names}"


def _summary_parts(result: dict[str, object]) -> list[str]:
    parts = [
        _format_summary_group(result, "remove", "refund", ", "),
        _format_summary_group(result, "add", "take", " -> "),
    ]
    return [part for part in parts if part is not None]


def _summary_metrics(result: dict[str, object]) -> str:
    main_skill = as_str(result.get("main_skill"))
    skill = f" of {main_skill}" if main_skill and result.get("dps_stat") != "FullDPS" else ""
    before = as_str_dict(result.get("before"))
    after = as_str_dict(result.get("after"))
    b_dps, a_dps = as_float(before.get("dps")), as_float(after.get("dps"))
    b_ehp, a_ehp = as_float(before.get("ehp")), as_float(after.get("ehp"))
    dps_pct, ehp_pct = as_float(result.get("dps_pct")), as_float(result.get("ehp_pct"))
    return (
        f". DPS{skill} {b_dps:,.0f} -> {a_dps:,.0f} ({dps_pct:+.2f}%), "
        f"EHP {b_ehp:,.0f} -> {a_ehp:,.0f} ({ehp_pct:+.2f}%)."
    )


def _joined_names(items: Iterable[dict[str, object]]) -> str:
    return ", ".join(as_str(n.get("name")) for n in items)


def _worse_note(result: dict[str, object]) -> str:
    worse = [as_str(c.get("label")) for c in as_dict_list(result.get("changes")) if not c.get("better")]
    return " Lower: " + ", ".join(worse) + "." if worse else ""


def _silent_note(result: dict[str, object]) -> str:
    silent = [as_str(n.get("name")) for n in as_dict_list(result.get("remove")) if n.get("no_effect")]
    if not silent:
        return ""
    return (
        " PoB2 shows no change at all without " + ", ".join(silent)
        + ": check whether its condition is only switched off in PoB2's Config."
    )


def _summary_notes(result: dict[str, object]) -> str:
    text = _worse_note(result) + _silent_note(result)
    if result.get("mode") == "respec":
        text += _summary_kept_notes(as_dict_list(result.get("kept_condition_off")))
    return text


def _waiting_kept_note(kept: list[dict[str, object]]) -> str:
    waiting = [as_str(n.get("name")) for n in kept if not n.get("rage_below_maximum")]
    if not waiting:
        return ""
    return (
        " Kept, because their condition is off in PoB2's Config and PoB2 shows less than they give: "
        + ", ".join(waiting) + "."
    )


def _rage_kept_note(kept: list[dict[str, object]]) -> str:
    for_rage = [n for n in kept if n.get("rage_below_maximum")]
    if not for_rage:
        return ""
    rage = as_str_dict(for_rage[0].get("rage_below_maximum"))
    return (
        f" Kept, because PoB2's Config has Rage at {as_float(rage.get('now')):g} "
        f"of {as_float(rage.get('maximum')):g} and PoB2 shows less than they give at maximum Rage: "
        f"{_joined_names(for_rage)}."
    )


def _summary_kept_notes(kept: list[dict[str, object]]) -> str:
    return _waiting_kept_note(kept) + _rage_kept_note(kept)


def build_summary(result: dict[str, object]) -> str:
    """The result in plain English, for the chat model and the command line."""
    if not result.get("remove") and not result.get("add"):
        return as_str(result.get("message"))
    text = "; ".join(_summary_parts(result)) + _summary_metrics(result) + _summary_notes(result)
    return text + " Best result found, not a proven optimum."


def format_other_sets(
    applied: dict[str, object] | None, other_set_ids: list[int], dps_key: str
) -> list[dict[str, object]]:
    if applied is None:
        return []
    before_sets = as_stats_map(as_str_dict(applied.get("before")).get("other_sets"))
    after_sets = as_stats_map(as_str_dict(applied.get("after")).get("other_sets"))
    return [
        {
            "weapon_set": number,
            "before": _dps_ehp_pair(before_sets.get(str(number), {}), dps_key),
            "after": _dps_ehp_pair(after_sets.get(str(number), {}), dps_key),
        }
        for number in other_set_ids
    ]


def _dps_ehp_pair(stats: Stats, dps_key: str) -> dict[str, float]:
    return {"dps": as_float(stats.get(dps_key)), "ehp": as_float(stats.get("TotalEHP"))}


def format_kept_condition_off(nodes: Iterable[NodeDict]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for node in nodes:
        if node.get("lock") != "condition_off":
            continue
        item: dict[str, object] = {"name": as_str(node.get("name")), "stats": as_str_list(node.get("stats"))}
        if node.get("rage_below_maximum"):
            item["rage_below_maximum"] = node["rage_below_maximum"]
        out.append(item)
    return out


def _apply_optional_flag(entry: dict[str, object], key: str, value: object) -> None:
    if value:
        entry[key] = value


def _apply_entry_flags(
    entry: dict[str, object],
    node: NodeDict,
    *,
    picks_attribute: bool,
    choice: str | None,
    no_effect: bool,
) -> dict[str, object]:
    _apply_optional_flag(entry, "attribute", choice if picks_attribute else None)
    _apply_optional_flag(entry, "no_effect", True if no_effect else None)
    _apply_optional_flag(entry, "not_calculated", node.get("unsupported"))
    return entry


def _picks_attribute(node: NodeDict, *, added: bool, choice: str | None) -> bool:
    return bool(added and choice and node.get("attribute"))


def _entry_display(node: NodeDict, *, added: bool, choice: str | None) -> tuple[bool, str, list[str]]:
    if _picks_attribute(node, added=added, choice=choice) and choice is not None:
        return True, choice, []
    return False, as_str(node.get("name")), as_str_list(node.get("stats"))


def format_plan_entry(
    node: NodeDict,
    canonical_id: str,
    node_mode: int,
    step: int,
    *,
    added: bool,
    choice: str | None,
    no_effect: bool,
) -> dict[str, object]:
    picks_attribute, name, stats = _entry_display(node, added=added, choice=choice)
    entry: dict[str, object] = {
        "id": canonical_id,
        "name": name,
        "type": as_str(node.get("type")),
        "weapon_set": SHARED if node.get("global_only") else node_mode,
        "step": step,
        "stats": stats,
    }
    return _apply_entry_flags(entry, node, picks_attribute=picks_attribute, choice=choice, no_effect=no_effect)


def _find_attribute_option(
    options: list[dict[str, object]], chosen_index: int
) -> dict[str, object] | None:
    for option in options:
        if as_int(option.get("index"), -1) == chosen_index:
            return option
    return None


def attribute_choice_name(state: dict[str, object], chosen_index: int | None) -> str | None:
    if chosen_index is None:
        return None
    option = _find_attribute_option(as_dict_list(state.get("attribute_options")), chosen_index)
    return (as_str(option.get("name")) or None) if option is not None else None


def compute_pools(weapon_set: int | None, mode: str, active: int) -> set[int]:
    if weapon_set is not None:
        return {weapon_set}
    return {SHARED} if mode == "next" else {SHARED, active}


def _stat_floor(goal: str, target_goal: str, other_stat_floor_pct: float, *, other_set: bool) -> float:
    if goal == "no_loss":
        return _NO_LOSS_PCT
    may_fall = other_set or goal == target_goal
    return other_stat_floor_pct if may_fall else _NO_LOSS_PCT


def _minion_life_ok(base: Stats, stats: Stats, dps_key: str, goal: str) -> bool:
    if dps_key != "MinionDPS" or goal != "no_loss":
        return True
    # EHP is the player's: minions that die sooner are a loss too
    return pct(base.get("MinionLife"), stats.get("MinionLife")) >= _NO_LOSS_PCT


def _floors_ok(
    base: Stats,
    stats: Stats,
    dps_key: str,
    goal: str,
    *,
    other_stat_floor_pct: float,
    other_set: bool,
) -> bool:
    dps_floor = _stat_floor(goal, "ehp", other_stat_floor_pct, other_set=other_set)
    ehp_floor = _stat_floor(goal, "dps", other_stat_floor_pct, other_set=other_set)
    dps_ok = pct(base.get(dps_key), stats.get(dps_key)) >= dps_floor
    ehp_ok = pct(base.get("TotalEHP"), stats.get("TotalEHP")) >= ehp_floor
    return dps_ok and ehp_ok


def check_allowed_stats(
    base: Stats,
    stats: Stats,
    dps_key: str,
    goal: str,
    *,
    other_stat_floor_pct: float,
    other_set: bool,
) -> bool:
    if not keeps_limits(base, stats):
        return False
    if not _minion_life_ok(base, stats, dps_key, goal):
        return False
    return _floors_ok(
        base, stats, dps_key, goal, other_stat_floor_pct=other_stat_floor_pct, other_set=other_set
    )
