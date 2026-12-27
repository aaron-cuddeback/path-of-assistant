"""Rate the equipped items of a PoB2 build by their own mods and by what PoB2 says they give.

Works for every build: no guide or class rules. ``pob_engine.audit_items`` supplies the stats of
the build without each item and the prefixes/suffixes the item's base can roll.

Based on the Item Analyzer contributed by homiz400-tech (pull request 14).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from app._advice_types import as_dict as _as_dict
from app._advice_types import as_dict_list as _as_dict_list
from app._advice_types import as_float as _as_float
from app._advice_types import as_int as _as_int
from app._advice_types import as_str_list as _as_str_list
from app._advice_types import is_obj_mapping as _is_obj_mapping
from app._advice_types import opt_float as _opt_float
from app._advice_types import opt_int as _opt_int
from app.item_compare import POB_TO_PAPERDOLL_ALL_SETS

TryMods = Callable[[str, list[list[str]]], Sequence[Mapping[str, object] | None] | None]
ModFamilyKey = tuple[str, str, tuple[str, ...]]

_NUMBER = r"\d+(?:\.\d+)?"
RANGE = re.compile(rf"(-?)\((-?{_NUMBER})-(-?{_NUMBER})\)")
_VALUE = re.compile(rf"-?\(-?{_NUMBER}--?{_NUMBER}\)|-?{_NUMBER}")

# Most prefixes + suffixes a finished item can have: flasks and charms are magic at best
_MAX_MODS: dict[str, int] = {"Flask": 2, "Charm": 2}
# PoB2 does not count flasks and charms as always on, so it cannot tell what their mods give
SKIP_TYPES = frozenset(_MAX_MODS)
_UNIQUE_RARITIES = frozenset({"UNIQUE", "RELIC"})
_STRONG_RATINGS = frozenset({"Excellent", "Good"})
_DEFAULT_MAX_MODS = 6
# How many good mods make a full score: few items found while levelling have more than 4, so the
# bar starts there and rises to a finished item by the endgame
_LEVELING_MODS = 4
_LEVELING_UNTIL = 40
_ENDGAME_FROM = 80
# PoB2 cannot see what some mods give (life per kill, light radius), so they count for a little
_UNMEASURED_WEIGHT = 0.25
# A mod whose tier PoB2's data cannot tell (crafted, or two mods added together) counts as average
_UNKNOWN_QUALITY = 0.5
_RATINGS: tuple[tuple[float, str], ...] = (
    (0.7, "Excellent"),
    (0.5, "Good"),
    (0.33, "OK"),
    (0.17, "Weak"),
    (0.0, "Very weak"),
)

# (stat, label, decimals, suffix); DPS is added separately because its stat depends on the build
_IMPACT_STATS: tuple[tuple[str, str, int, str], ...] = (
    ("TotalEHP", "Effective HP", 0, ""),
    ("Life", "Life", 0, ""),
    ("EnergyShield", "Energy Shield", 0, ""),
    ("Mana", "Mana", 0, ""),
    ("Spirit", "Spirit", 0, ""),
    ("Armour", "Armour", 0, ""),
    ("Evasion", "Evasion", 0, ""),
    ("FireResist", "Fire res", 0, "%"),
    ("ColdResist", "Cold res", 0, "%"),
    ("LightningResist", "Lightning res", 0, "%"),
    ("ChaosResist", "Chaos res", 0, "%"),
    ("LifeRegen", "Life regen/s", 1, ""),
    ("ManaRegen", "Mana regen/s", 1, ""),
)


@dataclass(frozen=True)
class _RateContext:
    base: Mapping[str, object]
    level: int
    dps_stat: str
    try_mods: TryMods | None


def _signature(line: str) -> str:
    return re.sub(r"\s+", " ", _VALUE.sub("#", line.replace(",", ""))).strip().lower()


def _roll_bounds(part: str) -> tuple[float, float]:
    roll = RANGE.fullmatch(part)
    if not roll:
        exact = float(part)
        return (exact, exact)
    sign = -1.0 if roll[1] else 1.0
    a, b = sign * float(roll[2]), sign * float(roll[3])
    return (a, b) if a <= b else (b, a)


def _fits(line: str, template: str) -> bool:
    """True when ``line`` is ``template`` with every roll inside its range."""
    if _signature(line) != _signature(template):
        return False
    values = _VALUE.findall(line.replace(",", ""))
    parts = _VALUE.findall(template)
    for value, part in zip(values, parts, strict=False):
        low, high = _roll_bounds(part)
        if not low <= float(value) <= high:
            return False
    return True


def required_level(mod: Mapping[str, object]) -> int:
    """Character level needed to wear an item with this mod: 80% of the mod's level, as in PoB2."""
    return _as_int(mod.get("level")) * 4 // 5


def _family(mod: Mapping[str, object]) -> ModFamilyKey:
    lines = _as_str_list(mod.get("lines"))
    group = mod.get("group")
    group_key = "" if group is None else str(group)
    return (str(mod.get("type") or ""), group_key, tuple(_signature(t) for t in lines))


def mod_families(mods: Sequence[Mapping[str, object]]) -> dict[ModFamilyKey, list[dict[str, object]]]:
    """The tiers of each mod: same prefix/suffix, group and text."""
    families: dict[ModFamilyKey, list[dict[str, object]]] = {}
    for mod in mods:
        entry = dict(mod)
        families.setdefault(_family(entry), []).append(entry)
    return families


def best_first(family: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    return sorted((dict(m) for m in family), key=lambda m: -_as_int(m.get("level")))


def _take_mod_lines(mod_lines: list[str], left: list[str]) -> list[str] | None:
    taken: list[str] = []
    for template in mod_lines:
        hit = next((ln for ln in left if ln not in taken and _fits(ln, template)), None)
        if hit is None:
            return None
        taken.append(hit)
    return taken


def _build_matched_entry(
    mod: Mapping[str, object],
    taken: list[str],
    family: Sequence[Mapping[str, object]],
    level: int,
) -> dict[str, object]:
    levels = sorted({_as_int(m.get("level")) for m in family}, reverse=True)
    mod_level = _as_int(mod.get("level"))
    wearable = {_as_int(m.get("level")) for m in family if required_level(m) <= level}
    reachable = [lv for lv in levels if lv in wearable or lv <= mod_level]
    return {
        "type": mod.get("type"),
        "affix": str(mod.get("affix") or ""),
        "lines": taken,
        "tier": levels.index(mod_level) + 1,
        "tiers": len(levels),
        "best_tier": levels.index(reachable[0]) + 1,
        "quality": round(1 - reachable.index(mod_level) / len(reachable), 3),
    }


def _unmatched_entry(line: str) -> dict[str, object]:
    return {
        "type": None,
        "affix": "",
        "lines": [line],
        "tier": None,
        "tiers": None,
        "best_tier": None,
        "quality": None,
    }


def _mod_sort_key(mod: Mapping[str, object]) -> tuple[int, int, str]:
    lines = _as_str_list(mod.get("lines"))
    return (-len(lines), -_as_int(mod.get("level")), str(mod.get("id")))


def _match_one(
    mod: Mapping[str, object],
    left: list[str],
    used_groups: set[object],
) -> list[str] | None:
    mod_lines = _as_str_list(mod.get("lines"))
    group = mod.get("group")
    if not mod_lines or group in used_groups:
        return None
    return _take_mod_lines(mod_lines, left)


def match_mods(lines: list[str], mods: Sequence[Mapping[str, object]], level: int) -> list[dict[str, object]]:
    """Find the prefix/suffix and tier of each explicit line.

    Tier 1 is the best tier of that mod on this base. ``best_tier`` is the best one a character of
    ``level`` can wear. A hybrid mod needs all its lines, and is tried before single-line mods.
    """
    families = mod_families(mods)
    left = list(lines)
    found: list[tuple[int, dict[str, object]]] = []
    used_groups: set[object] = set()
    for mod in sorted(mods, key=_mod_sort_key):
        taken = _match_one(mod, left, used_groups)
        if taken is None:
            continue
        entry = _build_matched_entry(mod, taken, families[_family(mod)], level)
        found.append((lines.index(taken[0]), entry))
        used_groups.add(mod.get("group"))
        for line in taken:
            left.remove(line)
    for line in left:
        found.append((lines.index(line), _unmatched_entry(line)))
    return [entry for _, entry in sorted(found, key=lambda pair: pair[0])]


def _stat_diff(base: Mapping[str, object], without: Mapping[str, object], key: str) -> float:
    return _as_float(without.get(key)) - _as_float(base.get(key))


def _append_dps_impact(
    out: list[dict[str, str]],
    base: Mapping[str, object],
    without: Mapping[str, object],
    dps_stat: str,
) -> None:
    dps_before = _as_float(base.get(dps_stat))
    delta = _stat_diff(base, without, dps_stat)
    if dps_before and abs(delta) / dps_before >= 0.0005:
        out.append({"label": "DPS", "text": f"{delta / dps_before * 100:+.1f}%"})


def _append_stat_impacts(
    out: list[dict[str, str]],
    base: Mapping[str, object],
    without: Mapping[str, object],
) -> None:
    for key, label, decimals, suffix in _IMPACT_STATS:
        diff = round(_stat_diff(base, without, key), decimals)
        if diff:
            out.append({"label": label, "text": f"{diff:+,.{decimals}f}{suffix}"})


def removal_impact(
    base: Mapping[str, object],
    without: Mapping[str, object] | None,
    dps_stat: str,
) -> list[dict[str, str]] | None:
    """What the character loses (or gains) without the item; None when PoB2 could not calculate it."""
    if not without:
        return None
    out: list[dict[str, str]] = []
    _append_dps_impact(out, base, without, dps_stat)
    _append_stat_impacts(out, base, without)
    speed = round(_stat_diff(base, without, "MovementSpeedMod") * 100)
    if speed:
        out.append({"label": "Move speed", "text": f"{speed:+d}%"})
    return out


def expected_mods(item_type: str, level: int) -> float:
    """Number of best-tier mods that makes a full score for a character of ``level``."""
    if item_type in _MAX_MODS:
        return _MAX_MODS[item_type]
    progress = (level - _LEVELING_UNTIL) / (_ENDGAME_FROM - _LEVELING_UNTIL)
    return _LEVELING_MODS + (_DEFAULT_MAX_MODS - _LEVELING_MODS) * min(1.0, max(0.0, progress))


def _mod_score(mod: Mapping[str, object]) -> float:
    quality_opt = _opt_float(mod.get("quality"))
    quality = _UNKNOWN_QUALITY if quality_opt is None else quality_opt
    used = mod.get("used", True)
    return quality if bool(used) else quality * _UNMEASURED_WEIGHT


def _build_removal_variants(lines: list[str], mods: Sequence[Mapping[str, object]]) -> list[list[str]]:
    variants: list[list[str]] = [lines]
    for mod in mods:
        mod_lines = frozenset(_as_str_list(mod.get("lines")))
        variants.append([ln for ln in lines if ln not in mod_lines])
    return variants


def _mark_unused_mods(mods: list[dict[str, object]], lines: list[str], slot: str, ctx: _RateContext) -> None:
    """Set ``used`` to False on each mod whose removal changes nothing PoB2 tracks."""
    if not ctx.try_mods or not mods:
        return
    results = ctx.try_mods(slot, _build_removal_variants(lines, mods))
    # Only trust the rebuilt item when it gives the same character as the real one
    if not results or not results[0] or removal_impact(ctx.base, results[0], ctx.dps_stat):
        return
    for mod, without in zip(mods, results[1:], strict=False):
        mod["used"] = removal_impact(ctx.base, without, ctx.dps_stat) != []


def _base_item_result(entry: Mapping[str, object], impact: list[dict[str, str]] | None) -> dict[str, object]:
    pob_slot = entry.get("slot")
    rarity = str(entry.get("rarity") or "").upper()
    return {
        "slot": POB_TO_PAPERDOLL_ALL_SETS.get(str(pob_slot)),
        "pob_slot": pob_slot,
        "name": entry.get("name") or "",
        "rarity": rarity,
        "rating": None,
        "reasons": [],
        "mods": [],
        "impact": impact,
    }


def _weakest_mod_reason(mods: Sequence[Mapping[str, object]]) -> str | None:
    known = [m for m in mods if bool(m.get("used", True)) and _opt_float(m.get("quality")) is not None]
    if not known:
        return None
    weakest = min(known, key=lambda m: _as_float(m.get("quality")))
    tier = _opt_int(weakest.get("tier")) or 0
    best_tier = _opt_int(weakest.get("best_tier")) or 0
    if tier > best_tier:
        first_line = _as_str_list(weakest.get("lines"))[0]
        return f"Weakest roll: {first_line} (T{tier}, T{best_tier} can be worn at your level)"
    return "Every mod with a known tier is the best one you can wear at your level"


def _build_reasons(
    mods: Sequence[Mapping[str, object]],
    limit: int,
    impact: list[dict[str, str]] | None,
    item_type: str,
) -> list[str]:
    reasons = [f"{min(len(mods), limit)} of {limit} possible mods"]
    unused = sum(not bool(m.get("used", True)) for m in mods)
    if unused:
        reasons.append(f"{unused} of them change no DPS, defence or resistance in PoB2, so they count for little")
    weakest_reason = _weakest_mod_reason(mods)
    if weakest_reason:
        reasons.append(weakest_reason)
    if impact == [] and item_type not in SKIP_TYPES:
        reasons.append("PoB2 sees no change to DPS, defences or resistances without it")
    return reasons


def _compute_rating(
    mods: Sequence[Mapping[str, object]],
    item_type: str,
    level: int,
    impact: list[dict[str, str]] | None,
) -> str:
    score = min(1.0, sum(map(_mod_score, mods)) / expected_mods(item_type, level))
    rating = next(name for floor, name in _RATINGS if score >= floor)
    if impact == [] and item_type not in SKIP_TYPES and rating in _STRONG_RATINGS:
        return "OK"
    return rating


def _rate_item_with_ctx(entry: Mapping[str, object], ctx: _RateContext) -> dict[str, object]:
    without_raw = entry.get("without")
    without = _as_dict(without_raw) if _is_obj_mapping(without_raw) else None
    impact = removal_impact(ctx.base, without, ctx.dps_stat)
    result = _base_item_result(entry, impact)
    if result["rarity"] in _UNIQUE_RARITIES:
        result["reasons"] = [
            "Uniques have fixed mods, so there are no tiers to rate. Judge it by what removing it costs."
        ]
        return result

    lines = _as_str_list(entry.get("explicits"))
    item_type = str(entry.get("type"))
    mods = match_mods(lines, _as_dict_list(entry.get("mods")), ctx.level)
    if item_type not in SKIP_TYPES:
        _mark_unused_mods(mods, lines, str(entry.get("slot")), ctx)
    result["mods"] = mods
    result["rating"] = _compute_rating(mods, item_type, ctx.level, impact)
    result["reasons"] = _build_reasons(mods, _MAX_MODS.get(item_type, _DEFAULT_MAX_MODS), impact, item_type)
    return result


def rate_item(
    entry: Mapping[str, object],
    base: Mapping[str, object],
    level: int,
    dps_stat: str,
    *,
    try_mods: TryMods | None = None,
) -> dict[str, object]:
    return _rate_item_with_ctx(entry, _RateContext(base=base, level=level, dps_stat=dps_stat, try_mods=try_mods))


def rate_equipped_items(audit: Mapping[str, object], try_mods: TryMods | None = None) -> dict[str, object]:
    """Turn a ``pob_engine.audit_items`` result into one rating per paperdoll slot.

    ``try_mods(slot, variants)`` lets PoB2 tell which mods do nothing for this build.
    """
    base = _as_dict(audit.get("base"))
    level = _as_int(audit.get("level"), 1) or 1
    dps_stat = str(audit.get("dps_stat") or "CombinedDPS")
    items = [rate_item(s, base, level, dps_stat, try_mods=try_mods) for s in _as_dict_list(audit.get("slots"))]
    return {"level": level, "items": [i for i in items if i["slot"]]}
