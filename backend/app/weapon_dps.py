"""Weapon DPS from a base type and its local mods.

Gear imported from PoB2 carries only the base type, quality and mods, not the
damage lines a Ctrl+C copy shows, so the overlay works the tooltip DPS out the
same way the game and PoB2 do: base damage plus flat added damage, multiplied by
local increased Physical Damage and then by quality (two separate multipliers, as in
PoB2's ``Item.lua``: ``round(min * (1 + physInc / 100) * (1 + quality / 100))``), times
local attack speed.
Base stats come from ``data/weapon_bases.json`` (``scripts/update_weapon_bases.py``).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TypedDict, TypeGuard

from app.item_text_table import split_trailing_tags

WEAPON_BASES_PATH = Path(__file__).resolve().parent.parent / "data" / "weapon_bases.json"
DAMAGE_TYPES = ("physical", "fire", "cold", "lightning", "chaos")
ELEMENTS = ("fire", "cold", "lightning")

# Only local weapon mods: "with Attacks", "to Spells" and similar global wordings never match.
_ADDS_RE = re.compile(
    r"^Adds (\d+) to (\d+) (Physical|Fire|Cold|Lightning|Chaos) Damage$", re.IGNORECASE
)
_INC_PHYS_RE = re.compile(r"^(\d+)% (increased|reduced) Physical Damage$", re.IGNORECASE)
_INC_SPEED_RE = re.compile(r"^(\d+)% (increased|reduced) Attack Speed$", re.IGNORECASE)
_FLAT_CRIT_RE = re.compile(r"^\+(\d+(?:\.\d+)?)% to Critical Hit Chance$", re.IGNORECASE)
_INC_CRIT_RE = re.compile(r"^(\d+)% (increased|reduced) Critical Hit Chance$", re.IGNORECASE)
_TAG_RE = re.compile(r"\{[^}]*\}")
_RANGE_TAG_RE = re.compile(r"\{range:([^}]*)\}", re.IGNORECASE)
# '(120-160)' but not the roll range of an advanced game copy, which follows its value: '5(4-6)'
_RANGE_VALUE_RE = re.compile(r"(?<![\d.])([+-]?)\((-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)\)")
_NEGATIVE_INC_RE = re.compile(r"-(\d+(?:\.\d+)?%) (increased|reduced|more|less)\b")
_ANTONYMS = {"increased": "reduced", "reduced": "increased", "more": "less", "less": "more"}
# PoB2's main.defaultItemAffixQuality: the roll assumed for a range line that carries no {range:x} tag
DEFAULT_RANGE = 0.5


class WeaponBase(TypedDict, total=False):
    type: str
    attacks_per_second: float
    crit_chance: float
    physical_min: float
    physical_max: float
    fire_min: float
    fire_max: float
    cold_min: float
    cold_max: float
    lightning_min: float
    lightning_max: float
    chaos_min: float
    chaos_max: float


class WeaponDps(TypedDict, total=False):
    physical_dps: float
    elemental_dps: float
    chaos_dps: float
    total_dps: float
    attacks_per_second: float
    critical_hit_chance_pct: float
    source: str
    physical_min: int
    physical_max: int
    fire_min: int
    fire_max: int
    fire_dps: float
    cold_min: int
    cold_max: int
    cold_dps: float
    lightning_min: int
    lightning_max: int
    lightning_dps: float
    chaos_min: int
    chaos_max: int


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _as_num(val: object) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return float(val)


def _parse_base_numbers(raw: dict[object, object], entry: WeaponBase) -> None:
    aps = _as_num(raw.get("attacks_per_second"))
    if aps is not None:
        entry["attacks_per_second"] = aps
    crit = _as_num(raw.get("crit_chance"))
    if crit is not None:
        entry["crit_chance"] = crit
    pmin, pmax = _as_num(raw.get("physical_min")), _as_num(raw.get("physical_max"))
    if pmin is not None:
        entry["physical_min"] = pmin
    if pmax is not None:
        entry["physical_max"] = pmax


def _parse_base_fire_cold(raw: dict[object, object], entry: WeaponBase) -> None:
    fmin, fmax = _as_num(raw.get("fire_min")), _as_num(raw.get("fire_max"))
    if fmin is not None:
        entry["fire_min"] = fmin
    if fmax is not None:
        entry["fire_max"] = fmax
    cmin, cmax = _as_num(raw.get("cold_min")), _as_num(raw.get("cold_max"))
    if cmin is not None:
        entry["cold_min"] = cmin
    if cmax is not None:
        entry["cold_max"] = cmax


def _parse_base_light_chaos(raw: dict[object, object], entry: WeaponBase) -> None:
    lmin, lmax = _as_num(raw.get("lightning_min")), _as_num(raw.get("lightning_max"))
    if lmin is not None:
        entry["lightning_min"] = lmin
    if lmax is not None:
        entry["lightning_max"] = lmax
    chmin, chmax = _as_num(raw.get("chaos_min")), _as_num(raw.get("chaos_max"))
    if chmin is not None:
        entry["chaos_min"] = chmin
    if chmax is not None:
        entry["chaos_max"] = chmax


def _parse_weapon_base(raw: object) -> WeaponBase | None:
    if not _is_obj_dict(raw):
        return None
    entry: WeaponBase = {}
    base_type = raw.get("type")
    if isinstance(base_type, str):
        entry["type"] = base_type
    _parse_base_numbers(raw, entry)
    _parse_base_fire_cold(raw, entry)
    _parse_base_light_chaos(raw, entry)
    return entry


@lru_cache(maxsize=1)
def load_weapon_bases() -> dict[str, WeaponBase]:
    try:
        loaded: object = json.loads(WEAPON_BASES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not _is_obj_dict(loaded):
        return {}
    out: dict[str, WeaponBase] = {}
    for key, val in loaded.items():
        if isinstance(key, str) and (entry := _parse_weapon_base(val)) is not None:
            out[key] = entry
    return out


def _round_half_up_int(value: float) -> int:
    # The tiny epsilon keeps binary noise (1.2 * 1.075 = 1.2899999...) from flipping a .5 case down
    return int(math.floor(value + 0.5 + 1e-9))


def _round_half_up(value: float, decimals: int = 0) -> float:
    """PoB2's ``round()``: ``floor(x * 10^dec + 0.5) / 10^dec`` (Python's round() is half-to-even)."""
    if decimals == 0:
        return _round_half_up_int(value)
    factor = float(10**decimals)
    return math.floor(value * factor + 0.5 + 1e-9) / factor


def _round_symmetric(value: float) -> int:
    """PoB2's ``roundSymmetric()``: half away from zero."""
    if value >= 0:
        return int(math.floor(value + 0.5 + 1e-9))
    return int(math.ceil(value - 0.5 - 1e-9))


def _parse_range_factors(text: str, default_range: float) -> list[float]:
    match = _RANGE_TAG_RE.search(text)
    if not match:
        return []
    factors: list[float] = []
    for part in match.group(1).split(","):
        try:
            factors.append(float(part))
        except ValueError:
            factors.append(default_range)
    return factors


def _pick_range_factor(factors: list[float], index: int, default_range: float) -> float:
    if index < len(factors):
        return factors[index]
    return factors[0] if len(factors) == 1 else default_range


def _format_rolled_match(match: re.Match[str], factor: float) -> str:
    sign, lo_str, hi_str = match.group(1), match.group(2), match.group(3)
    lo, hi = float(lo_str), float(hi_str)
    value = lo + factor * (hi - lo)
    if sign == "-":
        value = -value
    if "." in lo_str or "." in hi_str:
        shown = f"{_round_symmetric(value * 100) / 100:g}"  # the game shows at most 2 decimals
    else:
        shown = str(_round_symmetric(value))
    return ("+" + shown) if sign == "+" and value > 0 else shown


def resolve_pob_range(line: str, default_range: float = DEFAULT_RANGE) -> str:
    """Turn a PoB2 range line into its rolled value, like PoB2's ``itemLib.applyRange``.

    ``{range:0.5}(120-160)% increased Physical Damage`` -> ``140% increased Physical Damage``
    (``min + range * (max - min)``, rounded half away from zero; one factor per range when the
    tag lists several). Other ``{tags}`` are kept; a line without a ``(a-b)`` range is returned as is.
    """
    text = str(line)
    if "(" not in text:
        return text
    factors = _parse_range_factors(text, default_range)
    index = 0

    def roll(match: re.Match[str]) -> str:
        nonlocal index
        factor = _pick_range_factor(factors, index, default_range)
        index += 1
        return _format_rolled_match(match, factor)

    resolved, count = _RANGE_VALUE_RE.subn(roll, text)
    if not count:
        return text
    resolved = _RANGE_TAG_RE.sub("", resolved)
    # '-5% increased' reads as '5% reduced', as in PoB2
    return _NEGATIVE_INC_RE.sub(lambda m: f"{m.group(1)} {_ANTONYMS[m.group(2)]}", resolved)


def _signed(amount: str, direction: str) -> float:
    return float(amount) * (-1 if direction.lower() == "reduced" else 1)


@dataclass
class _WeaponMods:
    added: dict[str, list[float]] = field(default_factory=lambda: {t: [0.0, 0.0] for t in DAMAGE_TYPES})
    inc_phys: float = 0.0
    inc_speed: float = 0.0
    flat_crit: float = 0.0
    inc_crit: float = 0.0


def _apply_weapon_mod(acc: _WeaponMods, raw: str) -> None:
    mod = _TAG_RE.sub("", resolve_pob_range(str(raw))).strip()
    mod = split_trailing_tags(mod)[0].strip()  # '12% increased Attack Speed (rune)' from a game copy
    if m := _ADDS_RE.match(mod):
        pair = acc.added[m.group(3).lower()]
        pair[0] += float(m.group(1))
        pair[1] += float(m.group(2))
        return
    if m := _INC_PHYS_RE.match(mod):
        acc.inc_phys += _signed(m.group(1), m.group(2))
        return
    if m := _INC_SPEED_RE.match(mod):
        acc.inc_speed += _signed(m.group(1), m.group(2))
        return
    if m := _FLAT_CRIT_RE.match(mod):
        acc.flat_crit += float(m.group(1))
        return
    if m := _INC_CRIT_RE.match(mod):
        acc.inc_crit += _signed(m.group(1), m.group(2))


def _f0(val: float | None) -> float:
    return 0.0 if val is None else float(val)


def _base_damage_pair(base: WeaponBase, dtype: str) -> tuple[float, float]:
    pairs: dict[str, tuple[float, float]] = {
        "physical": (_f0(base.get("physical_min")), _f0(base.get("physical_max"))),
        "fire": (_f0(base.get("fire_min")), _f0(base.get("fire_max"))),
        "cold": (_f0(base.get("cold_min")), _f0(base.get("cold_max"))),
        "lightning": (_f0(base.get("lightning_min")), _f0(base.get("lightning_max"))),
        "chaos": (_f0(base.get("chaos_min")), _f0(base.get("chaos_max"))),
    }
    return pairs[dtype]


def _compute_ranges(
    base: WeaponBase, acc: _WeaponMods, quality: float | None
) -> dict[str, tuple[int, int]]:
    # Quality is its own multiplier on top of local increased Physical Damage, not added to it
    phys_scale = (1 + acc.inc_phys / 100.0) * (1 + _f0(quality) / 100.0)
    ranges: dict[str, tuple[int, int]] = {}
    for dtype in DAMAGE_TYPES:
        base_lo, base_hi = _base_damage_pair(base, dtype)
        lo = base_lo + acc.added[dtype][0]
        hi = base_hi + acc.added[dtype][1]
        if dtype == "physical":
            lo, hi = lo * phys_scale, hi * phys_scale
        if hi > 0:
            ranges[dtype] = (_round_half_up_int(lo), _round_half_up_int(hi))
    return ranges


def _range_dps(ranges: dict[str, tuple[int, int]], dtype: str, aps: float) -> float:
    lo, hi = ranges.get(dtype, (0, 0))
    return round((lo + hi) / 2.0 * aps, 2)


def _set_elemental_range(
    result: WeaponDps, dtype: str, bounds: tuple[int, int], dps: float
) -> None:
    lo, hi = bounds
    if dtype == "fire":
        result["fire_min"], result["fire_max"], result["fire_dps"] = lo, hi, dps
        return
    if dtype == "cold":
        result["cold_min"], result["cold_max"], result["cold_dps"] = lo, hi, dps
        return
    result["lightning_min"], result["lightning_max"], result["lightning_dps"] = lo, hi, dps


def _set_range_entry(
    result: WeaponDps, dtype: str, bounds: tuple[int, int], aps: float
) -> None:
    lo, hi = bounds
    if dtype == "physical":
        result["physical_min"], result["physical_max"] = lo, hi
        return
    if dtype == "chaos":
        result["chaos_min"], result["chaos_max"] = lo, hi
        return
    _set_elemental_range(result, dtype, bounds, round((lo + hi) / 2.0 * aps, 2))


def _build_dps_result(
    base: WeaponBase,
    acc: _WeaponMods,
    aps: float,
    ranges: dict[str, tuple[int, int]],
) -> WeaponDps:
    physical = _range_dps(ranges, "physical", aps)
    elemental = round(sum(_range_dps(ranges, e, aps) for e in ELEMENTS), 2)
    chaos = _range_dps(ranges, "chaos", aps)
    crit = _round_half_up((_f0(base.get("crit_chance")) + acc.flat_crit) * (1 + acc.inc_crit / 100.0), 2)
    result: WeaponDps = {
        "physical_dps": physical,
        "elemental_dps": elemental,
        "chaos_dps": chaos,
        "total_dps": round(physical + elemental + chaos, 2),
        "attacks_per_second": aps,
        "critical_hit_chance_pct": crit,
        "source": "base_type",
    }
    for dtype, bounds in ranges.items():
        _set_range_entry(result, dtype, bounds, aps)
    return result


def weapon_dps_from_base(
    base_type: str | None, modifiers: Sequence[str], quality: float | None = 0
) -> WeaponDps | None:
    """Return the tooltip DPS of a weapon, or None when ``base_type`` is not a known weapon base."""
    base = load_weapon_bases().get((base_type or "").strip())
    if not base:
        return None
    acc = _WeaponMods()
    for raw in modifiers:
        _apply_weapon_mod(acc, raw)
    aps = _round_half_up(_f0(base.get("attacks_per_second")) * (1 + acc.inc_speed / 100.0), 2)
    return _build_dps_result(base, acc, aps, _compute_ranges(base, acc, quality))
