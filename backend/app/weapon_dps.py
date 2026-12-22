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
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from app.item_text_table import split_trailing_tags

WEAPON_BASES_PATH = Path(__file__).resolve().parent.parent / "data" / "weapon_bases.json"
_WEAPON_BASES_ADAPTER: TypeAdapter[dict[str, dict[str, object]]] = TypeAdapter(dict[str, dict[str, object]])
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


@lru_cache(maxsize=1)
def load_weapon_bases() -> dict[str, dict[str, Any]]:
    try:
        parsed: object = json.loads(WEAPON_BASES_PATH.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            return {}
        try:
            validated = _WEAPON_BASES_ADAPTER.validate_python(parsed)
        except ValidationError:
            return {}
        return {key: dict(value) for key, value in validated.items()}
    except (OSError, ValueError):
        return {}


def _round_half_up(value: float, decimals: int = 0) -> float:
    """PoB2's ``round()``: ``floor(x * 10^dec + 0.5) / 10^dec`` (Python's round() is half-to-even)."""
    factor = 10 ** decimals
    # The tiny epsilon keeps binary noise (1.2 * 1.075 = 1.2899999...) from flipping a .5 case down
    out = math.floor(value * factor + 0.5 + 1e-9) / factor
    return int(out) if decimals == 0 else out


def _round_symmetric(value: float) -> int:
    """PoB2's ``roundSymmetric()``: half away from zero."""
    return int(math.floor(value + 0.5 + 1e-9)) if value >= 0 else int(math.ceil(value - 0.5 - 1e-9))


def resolve_pob_range(line: str, default_range: float = DEFAULT_RANGE) -> str:
    """Turn a PoB2 range line into its rolled value, like PoB2's ``itemLib.applyRange``.

    ``{range:0.5}(120-160)% increased Physical Damage`` -> ``140% increased Physical Damage``
    (``min + range * (max - min)``, rounded half away from zero; one factor per range when the
    tag lists several). Other ``{tags}`` are kept; a line without a ``(a-b)`` range is returned as is.
    """
    text = str(line)
    if "(" not in text:
        return text
    factors: list[float] = []
    if m := _RANGE_TAG_RE.search(text):
        for part in m.group(1).split(","):
            try:
                factors.append(float(part))
            except ValueError:
                factors.append(default_range)
    index = 0

    def roll(m: re.Match) -> str:
        nonlocal index
        factor = factors[index] if index < len(factors) else (factors[0] if len(factors) == 1 else default_range)
        index += 1
        sign, lo, hi = m.group(1), float(m.group(2)), float(m.group(3))
        value = lo + factor * (hi - lo)
        if sign == "-":
            value = -value
        if "." in m.group(2) or "." in m.group(3):
            shown = f"{_round_symmetric(value * 100) / 100:g}"  # the game shows at most 2 decimals
        else:
            shown = str(_round_symmetric(value))
        return ("+" + shown) if sign == "+" and value > 0 else shown

    resolved, count = _RANGE_VALUE_RE.subn(roll, text)
    if not count:
        return text
    resolved = _RANGE_TAG_RE.sub("", resolved)
    # '-5% increased' reads as '5% reduced', as in PoB2
    return _NEGATIVE_INC_RE.sub(lambda m: f"{m.group(1)} {_ANTONYMS[m.group(2)]}", resolved)


def _signed(amount: str, direction: str) -> float:
    return float(amount) * (-1 if direction.lower() == "reduced" else 1)


def weapon_dps_from_base(
    base_type: str | None, modifiers: list[str], quality: float | None = 0
) -> dict[str, Any] | None:
    """Return the tooltip DPS of a weapon, or None when ``base_type`` is not a known weapon base."""
    base = load_weapon_bases().get((base_type or "").strip())
    if not base:
        return None

    added = {t: [0.0, 0.0] for t in DAMAGE_TYPES}
    inc_phys = 0.0
    inc_speed = 0.0
    flat_crit = 0.0
    inc_crit = 0.0
    for raw in modifiers:
        mod = _TAG_RE.sub("", resolve_pob_range(str(raw))).strip()
        mod = split_trailing_tags(mod)[0].strip()  # '12% increased Attack Speed (rune)' from a game copy
        if m := _ADDS_RE.match(mod):
            pair = added[m.group(3).lower()]
            pair[0] += float(m.group(1))
            pair[1] += float(m.group(2))
        elif m := _INC_PHYS_RE.match(mod):
            inc_phys += _signed(m.group(1), m.group(2))
        elif m := _INC_SPEED_RE.match(mod):
            inc_speed += _signed(m.group(1), m.group(2))
        elif m := _FLAT_CRIT_RE.match(mod):
            flat_crit += float(m.group(1))
        elif m := _INC_CRIT_RE.match(mod):
            inc_crit += _signed(m.group(1), m.group(2))

    aps = _round_half_up(float(base["attacks_per_second"]) * (1 + inc_speed / 100.0), 2)
    # Quality is its own multiplier on top of local increased Physical Damage, not added to it
    phys_scale = (1 + inc_phys / 100.0) * (1 + float(quality or 0) / 100.0)
    ranges: dict[str, tuple[int, int]] = {}
    for dtype in DAMAGE_TYPES:
        lo = float(base.get(f"{dtype}_min") or 0) + added[dtype][0]
        hi = float(base.get(f"{dtype}_max") or 0) + added[dtype][1]
        if dtype == "physical":
            lo, hi = lo * phys_scale, hi * phys_scale
        if hi > 0:
            ranges[dtype] = (_round_half_up(lo), _round_half_up(hi))

    def _dps(dtype: str) -> float:
        lo, hi = ranges.get(dtype, (0, 0))
        return round((lo + hi) / 2.0 * aps, 2)

    physical = _dps("physical")
    elemental = round(sum(_dps(e) for e in ELEMENTS), 2)
    chaos = _dps("chaos")
    result: dict[str, Any] = {
        "physical_dps": physical,
        "elemental_dps": elemental,
        "chaos_dps": chaos,
        "total_dps": round(physical + elemental + chaos, 2),
        "attacks_per_second": aps,
        "critical_hit_chance_pct": _round_half_up(
            (float(base.get("crit_chance") or 0) + flat_crit) * (1 + inc_crit / 100.0), 2
        ),
        "source": "base_type",
    }
    for dtype, (lo, hi) in ranges.items():
        result[f"{dtype}_min"] = lo
        result[f"{dtype}_max"] = hi
        if dtype in ELEMENTS:
            result[f"{dtype}_dps"] = _dps(dtype)
    return result
