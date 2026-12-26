"""Find the mods that help a PoB2 build most in each slot, and whether to buy now or wait.

Every number is a PoB2 calculation (``pob_engine.try_mods``). The only judgement is ``score``,
which weighs damage, survival, missing resistances and movement speed against each other.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from app.item_compare import POB_TO_PAPERDOLL_ALL_SETS
from app.item_ratings import RANGE, SKIP_TYPES, best_first, mod_families, required_level

TryMods = Callable[[str, list[list[str]]], "list[dict[str, Any] | None] | None"]

RESIST_CAP = 75
_RESISTS = (("FireResist", 0.3), ("ColdResist", 0.3), ("LightningResist", 0.3), ("ChaosResist", 0.15))
_MOVE_SPEED_WEIGHT = 1.0
# A target a player can really find: four good mods, one tier below the best they can wear
_TARGET_MODS = 4
_MAX_PER_TYPE = 3
_CANDIDATES_KEPT = 15
# An item with every mod of the target is rare: the search takes any that has most of them, at a slightly lower roll
_LOOSE_MATCH = {"min_matches": 3, "roll_share": 0.8}
_MIN_GAIN = 3.0
_LOOKAHEAD_LEVELS = 5
# Waiting is only worth it when it clearly beats buying now
_WAIT_FACTOR = 1.25
_WAIT_MIN_EXTRA = 4.0

_COMPARE_STATS = (
    ("TotalEHP", "Effective HP"), ("Life", "Life"), ("EnergyShield", "Energy Shield"),
    ("FireResist", "Fire res"), ("ColdResist", "Cold res"), ("LightningResist", "Lightning res"),
    ("ChaosResist", "Chaos res"),
)


def _ignored(stats: dict[str, Any], key: str) -> bool:
    """Whether PoB2 says this resistance does not matter to the character (Chaos Inoculation, Doryani's Prototype)."""
    return key in (stats.get("IgnoredResists") or ())


def score(base: dict[str, Any], stats: dict[str, Any], dps_stat: str) -> float:
    """How much better ``stats`` is than ``base``: % DPS + % effective HP + missing resistance + speed."""
    def num(source: dict[str, Any], key: str) -> float:
        return float(source.get(key) or 0)

    def res(source: dict[str, Any], key: str) -> float:
        # As good as capped, so giving up the item that has the effect still costs something
        return RESIST_CAP if _ignored(source, key) else min(num(source, key), RESIST_CAP)

    total = 0.0
    for key in (dps_stat, "TotalEHP"):
        if num(base, key) > 0:
            total += (num(stats, key) / num(base, key) - 1) * 100
    for key, weight in _RESISTS:
        total += (res(stats, key) - res(base, key)) * weight
    return total + (num(stats, "MovementSpeedMod") - num(base, "MovementSpeedMod")) * 100 * _MOVE_SPEED_WEIGHT


def _wearable_mods(mods: list[dict[str, Any]], level: int, below_best: int) -> list[dict[str, Any]]:
    """One tier of every mod: ``below_best`` tiers under the best a level ``level`` character can wear."""
    out = []
    for family in mod_families(mods).values():
        wearable = [m for m in best_first(family) if required_level(m) <= level]
        if wearable:
            out.append(wearable[min(below_best, len(wearable) - 1)])
    return out


def _rolled(mod: dict[str, Any]) -> list[str]:
    return ["{range:0.5}" + line for line in mod["lines"]]


def _build_target(
    slot: str, mods: list[dict[str, Any]], base: dict[str, Any], dps_stat: str, try_mods: TryMods
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """Add the most helpful mod again and again, so mods that strengthen each other are counted."""
    picked: list[dict[str, Any]] = []
    stats: dict[str, Any] | None = None
    current: float | None = None
    left = mods
    while left and len(picked) < _TARGET_MODS:
        chosen_lines = [line for m in picked for line in _rolled(m)]
        variants = [chosen_lines + _rolled(m) for m in left]
        if current is None:
            variants.append([])
        results = try_mods(slot, variants)
        if not results:
            return None
        if current is None:
            bare = results[-1]
            if not bare:
                return None
            current, stats = score(base, bare, dps_stat), bare
        ranked = sorted(
            ((score(base, r, dps_stat) - current, i) for i, r in enumerate(results[: len(left)]) if r),
            key=lambda pair: (-pair[0], pair[1]),
        )
        ranked = [(gain, i) for gain, i in ranked if gain > 0.05]
        if not ranked:
            break
        gain, best = ranked[0]
        picked.append({**left[best], "gain": round(gain, 1)})
        current, stats = current + gain, results[best]
        full = {t for t in ("Prefix", "Suffix") if sum(m["type"] == t for m in picked) >= _MAX_PER_TYPE}
        left = [
            left[i] for _, i in ranked[:_CANDIDATES_KEPT + 1]
            if left[i].get("group") != picked[-1].get("group") and left[i]["type"] not in full
        ]
    return (picked, stats) if picked and stats else None


def _compare(base: dict[str, Any], stats: dict[str, Any], dps_stat: str) -> list[dict[str, Any]]:
    rows = []
    for key, label in ((dps_stat, "DPS"), *_COMPARE_STATS):
        now, then = round(float(base.get(key) or 0)), round(float(stats.get(key) or 0))
        if now != then and not (_ignored(base, key) and _ignored(stats, key)):
            rows.append({"label": label, "now": now, "target": then})
    now, then = (round(float(s.get("MovementSpeedMod") or 0) * 100) for s in (base, stats))
    if now != then:
        rows.append({"label": "Move speed %", "now": now, "target": then})
    return rows


def _advice(level: int, best_now: float | None, later: tuple[list[dict[str, Any]], float] | None) -> dict[str, Any]:
    """Compare the best item wearable now with the best one a few levels later."""
    if later and best_now is not None:
        mods, best_later = later
        new = [m for m in mods if required_level(m) > level]
        if new and best_later >= best_now * _WAIT_FACTOR and best_later - best_now >= _WAIT_MIN_EXTRA:
            last = max(new, key=required_level)
            at = required_level(last)
            return {
                "action": "wait", "level": at,
                "text": f"Wait for level {at} if you can: {last['lines'][0]} can be worn from then on."
                        + (f" The best upgrade here is about {(best_later / best_now - 1) * 100:.0f}% bigger then."
                           if best_now > 0 else ""),
            }
    return {
        "action": "now", "level": level,
        "text": f"Worth buying now: no clearly better tier opens up in the next {_LOOKAHEAD_LEVELS} levels.",
    }


def trade_spec(item_type: str, mods: list[dict[str, Any]], level: int) -> dict[str, Any]:
    """Trade search for items with most of the target's mods, around the lowest roll of their tier."""
    stats = []
    for mod in mods:
        for line in mod["lines"]:
            lowest = RANGE.sub(lambda m: m[1] + str(min((m[2], m[3]), key=lambda v: abs(float(v)))), line)
            numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", lowest)]
            stat: dict[str, Any] = {"text": lowest}
            if re.match(r"Adds \S+ to \S+ ", lowest) and len(numbers) >= 2:
                # The trade site compares "Adds # to #" by the average of the two
                stat["min"] = (numbers[0] + numbers[1]) / 2
            stats.append(stat)
    return {"category": item_type, "rarity": "nonunique", "max_level": level, "stats": stats, **_LOOSE_MATCH}


def find_upgrades(audit: dict[str, Any], try_mods: TryMods, only: str | None = None) -> list[dict[str, Any]]:
    """Upgrade target of every slot that has a worthwhile one (or of paperdoll slot ``only``), biggest gain first."""
    base = audit.get("base") or {}
    level = int(audit.get("level") or 1)
    dps_stat = str(audit.get("dps_stat") or "CombinedDPS")
    out = []
    for entry in audit.get("slots") or []:
        slot, item_type = str(entry.get("slot")), str(entry.get("type") or "")
        all_mods = list(entry.get("mods") or [])
        if only and POB_TO_PAPERDOLL_ALL_SETS.get(slot) != only:
            continue
        if slot not in POB_TO_PAPERDOLL_ALL_SETS or item_type in SKIP_TYPES or not all_mods:
            continue
        target = _build_target(slot, _wearable_mods(all_mods, level, 1), base, dps_stat, try_mods)
        if not target:
            continue
        mods, stats = target
        gain = score(base, stats, dps_stat)
        if gain < _MIN_GAIN:
            continue
        best_now = later = None
        mods_now = _wearable_mods(all_mods, level, 0)
        mods_later = _wearable_mods(all_mods, level + _LOOKAHEAD_LEVELS, 0)
        if mods_later != mods_now:
            top_now = _build_target(slot, mods_now, base, dps_stat, try_mods)
            top_later = _build_target(slot, mods_later, base, dps_stat, try_mods)
            if top_now and top_later:
                best_now = score(base, top_now[1], dps_stat)
                later = (top_later[0], score(base, top_later[1], dps_stat))
        out.append({
            "slot": POB_TO_PAPERDOLL_ALL_SETS[slot],
            "pob_slot": slot,
            "current": entry.get("name") or "",
            "gain": round(gain, 1),
            "mods": [{"type": m["type"], "lines": m["lines"], "gain": m["gain"]} for m in mods],
            "compare": _compare(base, stats, dps_stat),
            "advice": _advice(level, best_now, later),
            "trade_spec": trade_spec(item_type, mods, level),
        })
    return sorted(out, key=lambda u: -u["gain"])
