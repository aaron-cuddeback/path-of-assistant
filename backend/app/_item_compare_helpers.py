from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import NotRequired, Required, TypedDict, TypeGuard

from app.item_parser import HIGHLIGHT_PATTERNS, UNCOUNTED_MOD_PREFIXES, ParsedItem, add_mod_resistances
from app.weapon_dps import weapon_dps_from_base


class CharacterUnavailable(TypedDict):
    code: str
    message: str
    detail: NotRequired[str]
    retry_in_s: NotRequired[int]


class EquippedItemEntry(TypedDict, total=False):
    name: Required[str]
    slot: str
    slot_label: str
    slug: str
    item_class: str
    base_type: str
    rarity: str
    is_unique: bool
    icon_url: str
    stats: list[str]
    modifiers: list[str]
    quality: int
    sockets: int
    runes: list[str]
    rune_mods: list[str]
    parsed_full: ParsedItem | dict[str, object]


def is_str_obj_dict(val: object) -> TypeGuard[dict[str, object]]:
    return is_obj_dict(val) and all(isinstance(k, str) for k in val)


def is_equipped_entry(val: object) -> TypeGuard[EquippedItemEntry]:
    if not is_obj_dict(val):
        return False
    mods = val.get("modifiers")
    return mods is None or is_obj_list(mods)

POB_STAT_DPS_RE = re.compile(
    r"Total DPS:\s*([\d.]+)\s*\(pDPS\s*([\d.]+)\s*/\s*eDPS\s*([\d.]+)\)",
    re.IGNORECASE,
)
POB_STAT_NUM_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)")
RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")

CHARACTER_DPS_THRESHOLD_PCT = 2.0
DPS_DISAGREE_MIN_PCT = 5.0
DPS_DISAGREE_GAP_PCT = 30.0

_STAT_DEFENCE_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("armour:",), "armour"),
    (("evasion:", "evasion rating:"), "evasion_rating"),
    (("energy shield:",), "energy_shield"),
    (("block chance:",), "block_chance"),
    (("spirit:",), "spirit"),
)
_RES_SPECS: tuple[tuple[str, str], ...] = (
    ("fire", "Fire"),
    ("cold", "Cold"),
    ("lightning", "Lightning"),
    ("chaos", "Chaos"),
)
DEFENCE_KEYS = ("armour", "evasion_rating", "energy_shield", "block_chance", "spirit")
RES_KEYS = ("fire", "cold", "lightning", "chaos", "total_elemental_res")
HIGHLIGHT_KEYS = ("max_life", "max_es", "max_mana", "spirit", "movement_speed")


def is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def as_float(val: object) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return float(val)


def as_int(val: object) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    return None


def as_str_dict(val: object) -> dict[str, object]:
    if not is_obj_dict(val):
        return {}
    return {k: v for k, v in val.items() if isinstance(k, str)}


def as_str_list(val: object) -> list[str]:
    if not is_obj_list(val):
        return []
    return [str(x) for x in val]


def as_dict_list(val: object) -> list[dict[str, object]]:
    if not is_obj_list(val):
        return []
    return [as_str_dict(x) for x in val if is_obj_dict(x)]


def _sum_range_avgs(line: str) -> float:
    return sum((float(a) + float(b)) / 2.0 for a, b in RANGE_RE.findall(line))


def _first_stat_number(line: str) -> float | None:
    match = POB_STAT_NUM_RE.search(line.split(":", 1)[1])
    return float(match.group(1)) if match else None


def _new_obj_dict() -> dict[str, object]:
    return {}


def _new_float_dict() -> dict[str, float]:
    return {}


@dataclass
class StatAccumulator:
    dps: dict[str, object] = field(default_factory=_new_obj_dict)
    defences: dict[str, float] = field(default_factory=_new_float_dict)
    phys_avg: float = 0.0
    ele_avg: float = 0.0
    chaos_avg: float = 0.0
    aps: float | None = None
    crit: float | None = None


def _apply_stat_dps_line(low: str, line: str, acc: StatAccumulator) -> bool:
    if low.startswith("physical damage:"):
        acc.phys_avg += _sum_range_avgs(line)
        return True
    if low.startswith(("elemental damage:", "fire damage:", "cold damage:", "lightning damage:")):
        acc.ele_avg += _sum_range_avgs(line)
        return True
    if low.startswith("chaos damage:"):
        acc.chaos_avg += _sum_range_avgs(line)
        return True
    return False


def _maybe_float(line: str, current: float | None) -> float | None:
    num = _first_stat_number(line)
    return current if num is None else num


def _apply_stat_speed_or_crit(low: str, line: str, acc: StatAccumulator) -> bool:
    if low.startswith("attacks per second:"):
        acc.aps = _maybe_float(line, acc.aps)
        return True
    if low.startswith(("critical hit chance:", "critical strike chance:")):
        acc.crit = _maybe_float(line, acc.crit)
        return True
    return False


def _apply_stat_defence_line(low: str, line: str, acc: StatAccumulator) -> None:
    for prefixes, key in _STAT_DEFENCE_RULES:
        if not low.startswith(prefixes):
            continue
        num = _first_stat_number(line)
        if num is not None:
            acc.defences[key] = num
        return


def _consume_stat_line(line: str, acc: StatAccumulator) -> None:
    m_pre = POB_STAT_DPS_RE.search(line)
    if m_pre:
        acc.dps["total_dps"] = round(float(m_pre.group(1)), 2)
        acc.dps["physical_dps"] = round(float(m_pre.group(2)), 2)
        acc.dps["elemental_dps"] = round(float(m_pre.group(3)), 2)
        return
    low = line.lower()
    if _apply_stat_dps_line(low, line, acc):
        return
    if _apply_stat_speed_or_crit(low, line, acc):
        return
    _apply_stat_defence_line(low, line, acc)


def _dps_from_stat_avgs(acc: StatAccumulator) -> dict[str, object]:
    if not acc.aps or max(acc.phys_avg, acc.ele_avg, acc.chaos_avg) <= 0:
        return {}
    pdps = round(acc.phys_avg * acc.aps, 2)
    edps = round(acc.ele_avg * acc.aps, 2)
    cdps = round(acc.chaos_avg * acc.aps, 2)
    dps: dict[str, object] = {
        "physical_dps": pdps,
        "elemental_dps": edps,
        "chaos_dps": cdps,
        "total_dps": round(pdps + edps + cdps, 2),
        "attacks_per_second": acc.aps,
    }
    if acc.crit is not None:
        dps["critical_hit_chance_pct"] = acc.crit
    return dps


def _weapon_dps_fallback(equipped: Mapping[str, object], mods: Sequence[str]) -> dict[str, object]:
    # PoB2 imports carry no damage lines: work the weapon DPS out from its base type and mods
    quality = as_float(equipped.get("quality"))
    for key in ("base_type", "item_class"):
        raw_base = equipped.get(key)
        base_name = raw_base if isinstance(raw_base, str) else None
        computed = weapon_dps_from_base(base_name, mods, quality)
        if computed:
            return dict(computed)
    return {}


def _accumulate_single_mod(
    mod: str, res_totals: dict[str, int], highlights: dict[str, int]
) -> None:
    if mod.startswith(UNCOUNTED_MOD_PREFIXES):
        return  # a rune's Bonded stat (only PoB2 knows whether it works) or a minion's stat
    add_mod_resistances(mod, res_totals)
    _add_mod_highlights(mod, highlights)


def _finalize_res_totals(res_totals: dict[str, int]) -> dict[str, int]:
    non_zero_res = {k: v for k, v in res_totals.items() if v}
    if non_zero_res:
        non_zero_res["total_elemental_res"] = (
            res_totals["fire"] + res_totals["cold"] + res_totals["lightning"]
        )
    return non_zero_res


def _collect_mod_resistances_and_highlights(
    mods: Sequence[str],
) -> tuple[dict[str, int], dict[str, int]]:
    res_totals = {"fire": 0, "cold": 0, "lightning": 0, "chaos": 0}
    highlights: dict[str, int] = {}
    for mod in mods:
        _accumulate_single_mod(mod, res_totals, highlights)
    return _finalize_res_totals(res_totals), highlights


def _add_mod_highlights(mod: str, highlights: dict[str, int]) -> None:
    for stat_key, pat in HIGHLIGHT_PATTERNS.items():
        match = pat.search(mod)
        if match:
            highlights[stat_key] = highlights.get(stat_key, 0) + int(match.group(1))


def _metrics_from_parsed_full(parsed_full: object) -> dict[str, object] | None:
    if not is_obj_dict(parsed_full) or "error" in parsed_full:
        return None
    pf = as_str_dict(parsed_full)
    return {
        "dps": as_str_dict(pf.get("dps")),
        "defences": as_str_dict(pf.get("defences")),
        "resistances": as_str_dict(pf.get("resistances")),
        "highlights": as_str_dict(pf.get("highlights")),
    }


def _consume_all_stat_lines(stats_lines: Sequence[str]) -> StatAccumulator:
    acc = StatAccumulator()
    for line in stats_lines:
        _consume_stat_line(line, acc)
    return acc


def extract_metrics_from_equipped(equipped: Mapping[str, object]) -> dict[str, object]:
    """Normalize an equipped PoB2 / Mobalytics item into comparable dps/defences/resistances/highlights."""
    from_full = _metrics_from_parsed_full(equipped.get("parsed_full"))
    if from_full is not None:
        return from_full
    mods = as_str_list(equipped.get("modifiers"))
    acc = _consume_all_stat_lines(as_str_list(equipped.get("stats")))
    dps = acc.dps or _dps_from_stat_avgs(acc) or _weapon_dps_fallback(equipped, mods)
    non_zero_res, highlights = _collect_mod_resistances_and_highlights(mods)
    return {
        "dps": dps,
        "defences": acc.defences,
        "resistances": non_zero_res,
        "highlights": highlights,
    }


def _cap_transition_status(current: int, projected: int) -> str | None:
    cap = 75
    if current >= cap > projected:
        return "drops_below_cap"
    if current < cap <= projected:
        return "reaches_cap"
    return None


def _delta_res_status(delta: int) -> str:
    if delta > 0:
        return "gain"
    return "loss" if delta < 0 else "neutral"


def _elem_res_status(current: int, projected: int, delta: int) -> str:
    return _cap_transition_status(current, projected) or _delta_res_status(delta)


def _res_status(elem: str, current: int, projected: int, delta: int) -> str:
    if elem == "chaos":
        return "gain" if delta > 0 else "loss"
    return _elem_res_status(current, projected, delta)


def _one_res_impact(
    spec: tuple[str, str], delta: int, pob_res: Mapping[str, object]
) -> tuple[dict[str, object], str | None] | None:
    elem, label = spec
    current_val = as_int(pob_res.get(elem))
    if current_val is None:
        return None
    overcap = as_int(pob_res.get(f"{elem}_overcap")) or 0
    projected_uncapped = current_val + overcap + delta
    projected_effective = min(75, projected_uncapped)
    status = _res_status(elem, current_val, projected_effective, delta)
    warning = (
        f"{label} Res drops below cap ({current_val}% -> {projected_effective}%)"
        if status == "drops_below_cap"
        else None
    )
    entry: dict[str, object] = {
        "element": elem,
        "label": label,
        "current": current_val,
        "overcap": overcap,
        "delta": delta,
        "projected": projected_effective,
        "projected_uncapped": projected_uncapped,
        "status": status,
    }
    return entry, warning


def _record_res_spec(
    spec: tuple[str, str],
    res_deltas: Mapping[str, int],
    pob_res: Mapping[str, object],
    out: tuple[list[dict[str, object]], list[str]],
) -> None:
    delta = res_deltas.get(spec[0], 0)
    if delta == 0:
        return
    outcome = _one_res_impact(spec, delta, pob_res)
    if outcome is None:
        return
    impacts, warnings = out
    impacts.append(outcome[0])
    if outcome[1] is not None:
        warnings.append(outcome[1])


def compute_resistance_impact(
    res_deltas: Mapping[str, int],
    pob_resistances: object,
) -> tuple[list[dict[str, object]], list[str]]:
    """Project live PoB2 resistance caps after swapping the candidate item."""
    if not is_obj_dict(pob_resistances):
        return [], []
    pob_res = as_str_dict(pob_resistances)
    impacts: list[dict[str, object]] = []
    warnings: list[str] = []
    for spec in _RES_SPECS:
        _record_res_spec(spec, res_deltas, pob_res, (impacts, warnings))
    return impacts, warnings


def _num_or_zero(mapping: Mapping[str, object], key: str) -> float:
    return as_float(mapping.get(key)) or 0.0


def compute_dps_delta(
    cand_dps: Mapping[str, object], eq_dps: Mapping[str, object]
) -> dict[str, object] | None:
    cand_total = as_float(cand_dps.get("total_dps"))
    eq_total = as_float(eq_dps.get("total_dps"))
    if cand_total is None or eq_total is None or eq_total <= 0:
        return None
    return {
        "candidate_total": cand_total,
        "equipped_total": eq_total,
        "diff": round(cand_total - eq_total, 2),
        "pct": round(((cand_total - eq_total) / eq_total) * 100.0, 1),
        "pdps_diff": round(_num_or_zero(cand_dps, "physical_dps") - _num_or_zero(eq_dps, "physical_dps"), 2),
        "edps_diff": round(_num_or_zero(cand_dps, "elemental_dps") - _num_or_zero(eq_dps, "elemental_dps"), 2),
        "cdps_diff": round(_num_or_zero(cand_dps, "chaos_dps") - _num_or_zero(eq_dps, "chaos_dps"), 2),
    }


def _opt_float_val(val: float | None) -> float:
    return 0.0 if val is None else val


def _single_defence_delta(
    cand_def: Mapping[str, object], eq_def: Mapping[str, object], key: str
) -> float | None:
    c_val, e_val = as_float(cand_def.get(key)), as_float(eq_def.get(key))
    if c_val is None and e_val is None:
        return None
    diff = round(_opt_float_val(c_val) - _opt_float_val(e_val), 1)
    return diff if diff != 0 else None


def compute_defences_delta(
    cand_def: Mapping[str, object], eq_def: Mapping[str, object]
) -> dict[str, float]:
    def_deltas: dict[str, float] = {}
    for key in DEFENCE_KEYS:
        diff = _single_defence_delta(cand_def, eq_def, key)
        if diff is not None:
            def_deltas[key] = diff
    return def_deltas


def _int_or_zero(mapping: Mapping[str, object], key: str) -> int:
    return as_int(mapping.get(key)) or 0


def compute_int_deltas(
    cand_map: Mapping[str, object],
    eq_map: Mapping[str, object],
    keys: Sequence[str],
) -> dict[str, int]:
    out: dict[str, int] = {}
    for key in keys:
        diff = _int_or_zero(cand_map, key) - _int_or_zero(eq_map, key)
        if diff != 0:
            out[key] = diff
    return out


def _signed_pct(val: float) -> str:
    return f"{'+' if val > 0 else ''}{val}%"


def _dps_disagrees(pct: float, char_pct: float, dps_after: float | None) -> bool:
    if dps_after == 0 or pct * char_pct >= 0:
        return False
    return min(abs(pct), abs(char_pct)) >= DPS_DISAGREE_MIN_PCT and abs(pct - char_pct) >= DPS_DISAGREE_GAP_PCT


def _maybe_warn_zero_dps(
    character: Mapping[str, object], dps_after: float | None, warnings: list[str]
) -> None:
    dps_before = as_float(character.get("dps_before")) or 0.0
    if dps_after == 0 and dps_before > 0:
        warnings.insert(0, "Your main skill cannot use this item (PoB2: 0 DPS).")


def _append_char_dps_note(
    parts: list[str], character: Mapping[str, object] | None, warnings: list[str]
) -> tuple[float | None, float | None]:
    if character is None:
        return None, None
    char_pct = as_float(character.get("dps_pct"))
    dps_after = as_float(character.get("dps_after"))
    if char_pct is not None:
        parts.append(f"{_signed_pct(char_pct)} Character DPS (PoB2)")
        _maybe_warn_zero_dps(character, dps_after, warnings)
    return char_pct, dps_after


def _maybe_warn_dps_disagreement(
    pct: float, char_pct: float | None, dps_after: float | None, warnings: list[str]
) -> None:
    if char_pct is not None and _dps_disagrees(pct, char_pct, dps_after):
        warnings.append(
            f"Weapon DPS ({_signed_pct(pct)}) and character DPS "
            f"({_signed_pct(char_pct)}) disagree: PoB2 recalculates the weapon from its "
            "base type and mods, not from the damage in the item's header."
        )


def collect_dps_summary(
    dps_delta: Mapping[str, object] | None,
    character: Mapping[str, object] | None,
    warnings: list[str],
) -> list[str]:
    parts: list[str] = []
    char_pct, dps_after = _append_char_dps_note(parts, character, warnings)
    if dps_delta is None:
        return parts
    pct = as_float(dps_delta.get("pct")) or 0.0
    parts.append(f"{_signed_pct(pct)} Weapon DPS")
    _maybe_warn_dps_disagreement(pct, char_pct, dps_after, warnings)
    return parts


def _score_term(value: float, threshold: float) -> int:
    if value >= threshold:
        return 1
    return -1 if value <= -threshold else 0


@dataclass(frozen=True)
class VerdictInputs:
    char_pct: float | None
    weapon_dps_pct: float | None
    life_delta: int
    ele_res_delta: int
    move_delta: int
    def_total: float
    has_warnings: bool


def _weapon_verdict(pct: float) -> str:
    if pct >= 3.0:
        return "upgrade"
    return "downgrade" if pct <= -3.0 else "sidegrade"


def _non_upgrade_verdict(score: int, has_warnings: bool) -> str:
    if score <= -1:
        return "downgrade"
    if score <= 0 and has_warnings:
        return "downgrade"
    return "sidegrade"


def _score_verdict(score: int, has_warnings: bool) -> str:
    if score >= 1 and not has_warnings:
        return "upgrade"
    return _non_upgrade_verdict(score, has_warnings)


def _char_dps_verdict(char_pct: float | None) -> str | None:
    if char_pct is None or abs(char_pct) < CHARACTER_DPS_THRESHOLD_PCT:
        return None
    return "upgrade" if char_pct > 0 else "downgrade"


def decide_verdict(ctx: VerdictInputs) -> str:
    char_verdict = _char_dps_verdict(ctx.char_pct)
    if char_verdict is not None:
        return char_verdict
    if ctx.weapon_dps_pct is not None and ctx.char_pct is None:
        return _weapon_verdict(ctx.weapon_dps_pct)
    score = (
        _score_term(ctx.life_delta, 20)
        + _score_term(ctx.ele_res_delta, 15)
        + _score_term(ctx.move_delta, 5)
        + _score_term(ctx.def_total, 40)
    )
    return _score_verdict(score, ctx.has_warnings)


def _fmt_signed(value: int, suffix: str) -> str:
    return f"{'+' if value > 0 else ''}{value}{suffix}"


def _append_vital_summary(parts: list[str], ctx: VerdictInputs) -> None:
    if ctx.life_delta:
        parts.append(_fmt_signed(ctx.life_delta, " Life"))
    if ctx.ele_res_delta:
        parts.append(_fmt_signed(ctx.ele_res_delta, "% Ele Res"))


def append_stat_summary(
    parts: list[str],
    ctx: VerdictInputs,
    warnings: Sequence[str],
) -> None:
    _append_vital_summary(parts, ctx)
    if ctx.move_delta:
        parts.append(_fmt_signed(ctx.move_delta, "% Move Speed"))
    if warnings:
        parts.append(warnings[0])


def _list_or_empty(value: object) -> object:
    return value if value else []


def build_equipped_summary(
    matched_slot: str | None,
    equipped: Mapping[str, object],
    eq_metrics: Mapping[str, object],
) -> dict[str, object]:
    return {
        "slot": matched_slot,
        "name": equipped.get("name"),
        "rarity": equipped.get("rarity"),
        "item_class": equipped.get("item_class"),
        "icon_url": equipped.get("icon_url") or "",
        "stats": _list_or_empty(equipped.get("stats")),
        "modifiers": _list_or_empty(equipped.get("modifiers")),
        "sockets": equipped.get("sockets"),
        "runes": _list_or_empty(equipped.get("runes")),
        "rune_mods": _list_or_empty(equipped.get("rune_mods")),
        "metrics": eq_metrics,
    }


def resolve_char_vitals(
    character: Mapping[str, object] | None,
    hi_deltas: Mapping[str, int],
    res_deltas: Mapping[str, int],
) -> tuple[int, int]:
    # Life and resistances as PoB2 calculates them for this character (Bonded rune stats, % life,
    # attributes...); the figures parsed from the mod lines are only the fallback.
    life_delta = hi_deltas.get("max_life", 0)
    ele_res_delta = res_deltas.get("total_elemental_res", 0)
    if character is None:
        return life_delta, ele_res_delta
    char_life = as_int(character.get("life_delta"))
    char_ele = as_int(character.get("ele_res_delta"))
    return (
        char_life if char_life is not None else life_delta,
        char_ele if char_ele is not None else ele_res_delta,
    )
