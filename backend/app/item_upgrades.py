"""Find the mods that help a PoB2 build most in each slot, and whether to buy now or wait.

Every number is a PoB2 calculation (``pob_engine.try_mods``). The only judgement is ``score``,
which weighs damage, survival, missing resistances and movement speed against each other.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import NotRequired, TypedDict

from app._advice_types import as_dict as _as_dict
from app._advice_types import as_dict_list as _as_dict_list
from app._advice_types import as_float as _as_float
from app._advice_types import as_int as _as_int
from app._advice_types import as_str_list as _as_str_list
from app.item_compare import POB_TO_PAPERDOLL_ALL_SETS
from app.item_ratings import RANGE, SKIP_TYPES, best_first, mod_families, required_level

TryMods = Callable[[str, list[list[str]]], Sequence[Mapping[str, object] | None] | None]


class UpgradeEntry(TypedDict):
    slot: str
    pob_slot: str
    current: str
    gain: float
    mods: list[dict[str, object]]
    compare: list[dict[str, object]]
    advice: dict[str, object]
    trade_spec: NotRequired[dict[str, object]]
    trade_url: NotRequired[str | None]
    weighted_trade_url: NotRequired[str | None]
    weighted_unavailable: NotRequired[object]

RESIST_CAP = 75
_RESISTS: tuple[tuple[str, float], ...] = (
    ("FireResist", 0.3),
    ("ColdResist", 0.3),
    ("LightningResist", 0.3),
    ("ChaosResist", 0.15),
)
_MOD_TYPES = frozenset({"Prefix", "Suffix"})
_MOVE_SPEED_WEIGHT = 1.0
# A target a player can really find: four good mods, one tier below the best they can wear
_TARGET_MODS = 4
_MAX_PER_TYPE = 3
_CANDIDATES_KEPT = 15
# An item with every mod of the target is rare: the search takes any that has most of them, at a slightly lower roll
_LOOSE_MATCH: dict[str, int | float] = {"min_matches": 3, "roll_share": 0.8}
_MIN_GAIN = 3.0
_LOOKAHEAD_LEVELS = 5
# Waiting is only worth it when it clearly beats buying now
_WAIT_FACTOR = 1.25
_WAIT_MIN_EXTRA = 4.0

_COMPARE_STATS: tuple[tuple[str, str], ...] = (
    ("TotalEHP", "Effective HP"),
    ("Life", "Life"),
    ("EnergyShield", "Energy Shield"),
    ("FireResist", "Fire res"),
    ("ColdResist", "Cold res"),
    ("LightningResist", "Lightning res"),
    ("ChaosResist", "Chaos res"),
)
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_ADDS_RE = re.compile(r"Adds \S+ to \S+ ")


@dataclass(frozen=True)
class _UpgradeContext:
    base: Mapping[str, object]
    level: int
    dps_stat: str
    try_mods: TryMods


@dataclass(frozen=True)
class _TargetState:
    picked: list[dict[str, object]]
    left: list[dict[str, object]]
    stats: Mapping[str, object]
    current: float


def _num(source: Mapping[str, object], key: str) -> float:
    return _as_float(source.get(key), 0.0)


def _ignored(stats: Mapping[str, object], key: str) -> bool:
    """Whether PoB2 says this resistance does not matter to the character (Chaos Inoculation, Doryani's Prototype)."""
    ignored = stats.get("IgnoredResists")
    if isinstance(ignored, (list, tuple, set, frozenset)):
        return key in ignored
    return False


def _res(source: Mapping[str, object], key: str) -> float:
    # As good as capped, so giving up the item that has the effect still costs something
    return float(RESIST_CAP) if _ignored(source, key) else min(_num(source, key), float(RESIST_CAP))


def score(base: Mapping[str, object], stats: Mapping[str, object], dps_stat: str) -> float:
    """How much better ``stats`` is than ``base``: % DPS + % effective HP + missing resistance + speed."""
    total = 0.0
    for key in (dps_stat, "TotalEHP"):
        base_val = _num(base, key)
        if base_val > 0:
            total += (_num(stats, key) / base_val - 1) * 100
    for key, weight in _RESISTS:
        total += (_res(stats, key) - _res(base, key)) * weight
    return total + (_num(stats, "MovementSpeedMod") - _num(base, "MovementSpeedMod")) * 100 * _MOVE_SPEED_WEIGHT


def _wearable_mods(mods: Sequence[Mapping[str, object]], level: int, below_best: int) -> list[dict[str, object]]:
    """One tier of every mod: ``below_best`` tiers under the best a level ``level`` character can wear."""
    out: list[dict[str, object]] = []
    for family in mod_families(mods).values():
        wearable = [m for m in best_first(family) if required_level(m) <= level]
        if wearable:
            out.append(wearable[min(below_best, len(wearable) - 1)])
    return out


def _rolled(mod: Mapping[str, object]) -> list[str]:
    return ["{range:0.5}" + line for line in _as_str_list(mod.get("lines"))]


def _rank_candidates(
    results: Sequence[Mapping[str, object] | None],
    count: int,
    current: float,
    ctx: _UpgradeContext,
) -> list[tuple[float, int]]:
    scored = [
        (score(ctx.base, result, ctx.dps_stat) - current, i)
        for i, result in enumerate(results[:count])
        if result
    ]
    ranked = sorted(scored, key=lambda pair: (-pair[0], pair[1]))
    return [(gain, i) for gain, i in ranked if gain > 0.05]


def _remaining_candidates(
    left: list[dict[str, object]],
    ranked: list[tuple[float, int]],
    picked: list[dict[str, object]],
) -> list[dict[str, object]]:
    full = {t for t in _MOD_TYPES if sum(m.get("type") == t for m in picked) >= _MAX_PER_TYPE}
    last_group = picked[-1].get("group")
    kept: list[dict[str, object]] = []
    for _, idx in ranked[: _CANDIDATES_KEPT + 1]:
        cand = left[idx]
        if cand.get("group") != last_group and cand.get("type") not in full:
            kept.append(cand)
    return kept


def _initial_target_state(
    slot: str,
    mods: list[dict[str, object]],
    ctx: _UpgradeContext,
) -> tuple[_TargetState | None, Sequence[Mapping[str, object] | None] | None]:
    variants = [_rolled(m) for m in mods] + [[]]
    results = ctx.try_mods(slot, variants)
    if not results or not results[-1]:
        return None, None
    bare = results[-1]
    return _TargetState(picked=[], left=mods, stats=bare, current=score(ctx.base, bare, ctx.dps_stat)), results


def _advance_target(
    state: _TargetState,
    results: Sequence[Mapping[str, object] | None],
    ctx: _UpgradeContext,
) -> _TargetState | None:
    ranked = _rank_candidates(results, len(state.left), state.current, ctx)
    if not ranked:
        return None
    gain, best = ranked[0]
    next_stats = results[best]
    if not next_stats:
        return None
    picked = [*state.picked, {**state.left[best], "gain": round(gain, 1)}]
    left = _remaining_candidates(state.left, ranked, picked)
    return _TargetState(picked=picked, left=left, stats=next_stats, current=state.current + gain)


def _next_results(slot: str, state: _TargetState, ctx: _UpgradeContext) -> Sequence[Mapping[str, object] | None] | None:
    chosen_lines = [line for m in state.picked for line in _rolled(m)]
    return ctx.try_mods(slot, [chosen_lines + _rolled(m) for m in state.left])


def _should_continue(state: _TargetState) -> bool:
    return bool(state.left) and len(state.picked) < _TARGET_MODS


def _can_step(
    state: _TargetState | None,
    results: Sequence[Mapping[str, object] | None] | None,
) -> bool:
    return state is not None and results is not None and _should_continue(state)


def _build_target(
    slot: str,
    mods: list[dict[str, object]],
    ctx: _UpgradeContext,
) -> tuple[list[dict[str, object]], Mapping[str, object]] | None:
    """Add the most helpful mod again and again, so mods that strengthen each other are counted."""
    if not mods:
        return None
    state, results = _initial_target_state(slot, mods, ctx)
    while _can_step(state, results):
        assert state is not None and results is not None
        next_state = _advance_target(state, results, ctx)
        if next_state is None:
            break
        state = next_state
        results = _next_results(slot, state, ctx) if _should_continue(state) else None
    if state is None or not state.picked:
        return None
    return state.picked, state.stats


def _compare_row(
    base: Mapping[str, object],
    stats: Mapping[str, object],
    key: str,
    label: str,
) -> dict[str, object] | None:
    now, then = round(_num(base, key)), round(_num(stats, key))
    if now == then or (_ignored(base, key) and _ignored(stats, key)):
        return None
    return {"label": label, "now": now, "target": then}


def _compare(base: Mapping[str, object], stats: Mapping[str, object], dps_stat: str) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for key, label in ((dps_stat, "DPS"), *_COMPARE_STATS):
        row = _compare_row(base, stats, key, label)
        if row is not None:
            rows.append(row)
    now_spd = round(_num(base, "MovementSpeedMod") * 100)
    then_spd = round(_num(stats, "MovementSpeedMod") * 100)
    if now_spd != then_spd:
        rows.append({"label": "Move speed %", "now": now_spd, "target": then_spd})
    return rows


def _wait_text(at: int, first_line: str, best_now: float, best_later: float) -> str:
    text = f"Wait for level {at} if you can: {first_line} can be worn from then on."
    if best_now > 0:
        pct = (best_later / best_now - 1) * 100
        text += f" The best upgrade here is about {pct:.0f}% bigger then."
    return text


def _advice(
    level: int,
    best_now: float | None,
    later: tuple[Sequence[Mapping[str, object]], float] | None,
) -> dict[str, object]:
    """Compare the best item wearable now with the best one a few levels later."""
    if later and best_now is not None:
        mods, best_later = later
        new = [m for m in mods if required_level(m) > level]
        beats_now = best_later >= best_now * _WAIT_FACTOR and best_later - best_now >= _WAIT_MIN_EXTRA
        if new and beats_now:
            last = max(new, key=required_level)
            at = required_level(last)
            first_line = _as_str_list(last.get("lines"))[0]
            return {"action": "wait", "level": at, "text": _wait_text(at, first_line, best_now, best_later)}
    return {
        "action": "now",
        "level": level,
        "text": f"Worth buying now: no clearly better tier opens up in the next {_LOOKAHEAD_LEVELS} levels.",
    }


def _stat_filter(line: str) -> dict[str, object]:
    lowest = RANGE.sub(lambda m: m[1] + str(min((m[2], m[3]), key=lambda v: abs(float(v)))), line)
    numbers = [float(n) for n in _NUM_RE.findall(lowest)]
    stat: dict[str, object] = {"text": lowest}
    if _ADDS_RE.match(lowest) and len(numbers) >= 2:
        # The trade site compares "Adds # to #" by the average of the two
        stat["min"] = (numbers[0] + numbers[1]) / 2
    return stat


def trade_spec(item_type: str, mods: Sequence[Mapping[str, object]], level: int) -> dict[str, object]:
    """Trade search for items with most of the target's mods, around the lowest roll of their tier."""
    stats = [_stat_filter(line) for mod in mods for line in _as_str_list(mod.get("lines"))]
    return {"category": item_type, "rarity": "nonunique", "max_level": level, "stats": stats, **_LOOSE_MATCH}


def _slot_advice(slot: str, all_mods: list[dict[str, object]], ctx: _UpgradeContext) -> dict[str, object]:
    mods_now = _wearable_mods(all_mods, ctx.level, 0)
    mods_later = _wearable_mods(all_mods, ctx.level + _LOOKAHEAD_LEVELS, 0)
    if mods_later == mods_now:
        return _advice(ctx.level, None, None)
    top_now = _build_target(slot, mods_now, ctx)
    top_later = _build_target(slot, mods_later, ctx)
    if not top_now or not top_later:
        return _advice(ctx.level, None, None)
    best_now = score(ctx.base, top_now[1], ctx.dps_stat)
    later = (top_later[0], score(ctx.base, top_later[1], ctx.dps_stat))
    return _advice(ctx.level, best_now, later)


def _eligible_paperdoll(entry: Mapping[str, object], only: str | None) -> tuple[str, str, str] | None:
    slot = str(entry.get("slot"))
    item_type = str(entry.get("type") or "")
    paperdoll = POB_TO_PAPERDOLL_ALL_SETS.get(slot)
    if not paperdoll or item_type in SKIP_TYPES:
        return None
    if only and paperdoll != only:
        return None
    return slot, item_type, paperdoll


def _format_upgrade_entry(
    slot_info: tuple[str, str, str],
    entry: Mapping[str, object],
    target: tuple[list[dict[str, object]], Mapping[str, object]],
    ctx: _UpgradeContext,
) -> UpgradeEntry:
    slot, item_type, paperdoll = slot_info
    mods, stats = target
    all_mods = _as_dict_list(entry.get("mods"))
    return {
        "slot": paperdoll,
        "pob_slot": slot,
        "current": str(entry.get("name") or ""),
        "gain": round(score(ctx.base, stats, ctx.dps_stat), 1),
        "mods": [{"type": m.get("type"), "lines": _as_str_list(m.get("lines")), "gain": m.get("gain")} for m in mods],
        "compare": _compare(ctx.base, stats, ctx.dps_stat),
        "advice": _slot_advice(slot, all_mods, ctx),
        "trade_spec": trade_spec(item_type, mods, ctx.level),
    }


def _evaluate_slot(entry: Mapping[str, object], only: str | None, ctx: _UpgradeContext) -> UpgradeEntry | None:
    slot_info = _eligible_paperdoll(entry, only)
    all_mods = _as_dict_list(entry.get("mods"))
    if slot_info is None or not all_mods:
        return None
    target = _build_target(slot_info[0], _wearable_mods(all_mods, ctx.level, 1), ctx)
    if not target or score(ctx.base, target[1], ctx.dps_stat) < _MIN_GAIN:
        return None
    return _format_upgrade_entry(slot_info, entry, target, ctx)


def _upgrade_sort_key(item: UpgradeEntry) -> float:
    return -item["gain"]


def find_upgrades(
    audit: Mapping[str, object],
    try_mods: TryMods,
    only: str | None = None,
) -> list[UpgradeEntry]:
    """Upgrade target of every slot that has a worthwhile one (or of paperdoll slot ``only``), biggest gain first."""
    ctx = _UpgradeContext(
        base=_as_dict(audit.get("base")),
        level=_as_int(audit.get("level"), 1) or 1,
        dps_stat=str(audit.get("dps_stat") or "CombinedDPS"),
        try_mods=try_mods,
    )
    found = [_evaluate_slot(entry, only, ctx) for entry in _as_dict_list(audit.get("slots"))]
    return sorted((item for item in found if item is not None), key=_upgrade_sort_key)
