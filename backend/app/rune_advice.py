"""What other runes would do for a build, measured in PoB2 without socketing them.

A socketed rune is lost when another takes its place, so the player has to know before. ``rune_advice``
tries every rune that fits each equipped item; ``try_runes`` answers "what if I put these in".
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations_with_replacement
from typing import Protocol

from app._advice_types import as_dict as _as_dict
from app._advice_types import as_dict_list as _as_dict_list
from app._advice_types import as_float as _as_float
from app._advice_types import as_int as _as_int
from app._advice_types import as_str_list as _as_str_list
from app._advice_types import is_obj_mapping as _is_obj_mapping
from app._advice_types import is_obj_seq as _is_obj_seq
from app.support_advice import is_conditional, percent, wearable

SlotDict = dict[str, object]
RuneDict = dict[str, object]
StatsDict = dict[str, object]


class RuneEngine(Protocol):
    def rune_slots(self, build_xml: str) -> Mapping[str, object] | None: ...

    def try_runes(
        self,
        build_xml: str,
        variants: list[dict[str, list[str]]],
        budget_s: float,
    ) -> Mapping[str, object] | None: ...


EMPTY = "None"
MIN_PERCENT = 0.5  # smaller differences are not worth a rune
SHOWN = 4
SHORTLIST = 8  # best damage runes that are combined in an item with several sockets
TRY_BUDGET_S = 40.0
_TIER_RE = re.compile(r"^(?:Lesser|Greater|Perfect) ")
_NOW_KEYS: tuple[str, ...] = ("Life", "FireResist", "ColdResist", "LightningResist", "ChaosResist")
_CHANGES: dict[str, str] = {
    "Life": "life",
    "EnergyShield": "energy_shield",
    "Mana": "mana",
    "Armour": "armour",
    "Evasion": "evasion",
    "FireResistTotal": "fire_resistance",
    "ColdResistTotal": "cold_resistance",
    "LightningResistTotal": "lightning_resistance",
    "ChaosResistTotal": "chaos_resistance",
    "LifeRegen": "life_regen",
    "ManaRegen": "mana_regen",
    "Str": "strength",
    "Dex": "dexterity",
    "Int": "intelligence",
}
_NOTE = (
    "Whole-character results from PoB2 with the build's main skill and Config. A socketed rune is destroyed when another replaces "
    "it. Resistances are uncapped totals: above the maximum (usually 75) more does nothing."
)


@dataclass(frozen=True)
class _SingleTry:
    item: SlotDict
    old: str
    rune: RuneDict
    runes: list[str]


@dataclass(frozen=True)
class _ComboTry:
    item: SlotDict
    entry: dict[str, object]
    combo: list[str]


def _results_list(answer: Mapping[str, object] | None) -> list[StatsDict | None]:
    if not answer:
        return []
    raw = answer.get("results")
    if not _is_obj_seq(raw):
        return []
    return [_as_dict(r) if _is_obj_mapping(r) else None for r in raw]


def _dps(stats: Mapping[str, object]) -> float:
    return _as_float(stats.get("DPS")) or _as_float(stats.get("MinionDPS"))


def _effect(stats: Mapping[str, object], base: Mapping[str, object]) -> dict[str, object]:
    changes: dict[str, float] = {}
    for key, label in _CHANGES.items():
        diff = _as_float(stats.get(key)) - _as_float(base.get(key))
        if abs(diff) >= 0.1:
            changes[label] = round(diff, 1)
    return {
        "dps_percent": percent(_dps(stats), _dps(base)),
        "ehp_percent": percent(_as_float(stats.get("TotalEHP")), _as_float(base.get("TotalEHP"))),
        "changes": changes,
    }


def _now(stats: Mapping[str, object]) -> dict[str, object]:
    out: dict[str, object] = {"dps": round(_dps(stats)), "ehp": round(_as_float(stats.get("TotalEHP")))}
    for key in _NOW_KEYS:
        if key in stats:
            out[key] = stats[key]
    return out


def _failed() -> dict[str, object]:
    return {"ok": False, "error": "not_available", "message": "Path of Building 2 could not calculate this build."}


def _find_slot(state: Mapping[str, object], name: str) -> SlotDict | None:
    target = name.strip().lower()
    for slot in _as_dict_list(state.get("slots")):
        if str(slot.get("slot") or "").lower() == target:
            return slot
    return None


def _unknown_slot_error(state: Mapping[str, object], slot_name: str) -> dict[str, object]:
    names = [str(s.get("slot") or "") for s in _as_dict_list(state.get("slots"))]
    return {"ok": False, "error": "unknown_slot", "message": f"No item with sockets in '{slot_name}'.", "slots": names}


def _read(engine: RuneEngine, build_xml: str, slot: str | None) -> tuple[SlotDict | None, dict[str, object] | None]:
    """The sockets of the build, or the answer that says why there are none to work with."""
    raw = engine.rune_slots(build_xml)
    if not raw:
        return None, _failed()
    state = _as_dict(raw)
    if not _as_dict_list(state.get("slots")):
        return None, {"ok": False, "error": "no_sockets", "message": "No equipped item of this build has a rune socket."}
    if slot and not _find_slot(state, slot):
        return None, _unknown_slot_error(state, slot)
    return state, None


def _over_limit(rune: Mapping[str, object], count: int, slot: Mapping[str, object], state: Mapping[str, object]) -> bool:
    """True when ``count`` of this rune in ``slot`` are more than the character may wear."""
    limit = _as_int(rune.get("limit"))
    if not limit:
        return False
    rune_name = str(rune.get("name") or "")
    slot_key = slot.get("slot")
    elsewhere = sum(
        _as_str_list(s.get("runes")).count(rune_name)
        for s in _as_dict_list(state.get("slots"))
        if s.get("slot") != slot_key
    )
    return elsewhere + count > limit


def _usable_option(
    rune: Mapping[str, object],
    old: str,
    runes: list[str],
    item: Mapping[str, object],
) -> tuple[bool, str]:
    rune_name = str(rune.get("name") or "")
    if rune_name == old or rune.get("bound") or rune.get("blocked"):
        return False, rune_name
    _ = item
    return True, rune_name


def _single_try_candidates(item: SlotDict, old: str, state: Mapping[str, object]) -> list[_SingleTry]:
    item_runes = _as_str_list(item.get("runes"))
    level = _as_int(state.get("level"))
    out: list[_SingleTry] = []
    for rune in _as_dict_list(item.get("options")):
        runes = list(item_runes)
        runes[runes.index(old)] = str(rune.get("name") or "")
        ok, rune_name = _usable_option(rune, old, runes, item)
        if not ok or _as_int(rune.get("level")) > level:
            continue
        if _over_limit(rune, runes.count(rune_name), item, state):
            continue
        out.append(_SingleTry(item=item, old=old, rune=rune, runes=runes))
    return out


def _build_single_tries(chosen: Sequence[SlotDict], state: Mapping[str, object]) -> list[_SingleTry]:
    tries: list[_SingleTry] = []
    for item in chosen:
        known = {str(o.get("name") or ""): o for o in _as_dict_list(item.get("options"))}
        for old in dict.fromkeys(_as_str_list(item.get("runes"))):
            if known.get(old, {}).get("bound"):
                continue
            tries.extend(_single_try_candidates(item, old, state))
    return tries


def _single_try_row(old: str, rune: Mapping[str, object], stats: Mapping[str, object], base: Mapping[str, object]) -> dict[str, object]:
    effect_lines = [line for line in _as_str_list(rune.get("lines")) if not line.startswith("Bonded:")]
    row: dict[str, object] = {
        "take_out": old,
        "put_in": str(rune.get("name") or ""),
        "effect": effect_lines,
        **_effect(stats, base),
    }
    if rune.get("limit"):
        row["limited_to"] = rune["limit"]
    if is_conditional({"effects": effect_lines}):
        row["conditional"] = True
    return row


def _score_slot_rows(
    item: SlotDict,
    tries: Sequence[_SingleTry],
    results: Sequence[StatsDict | None],
    base: Mapping[str, object],
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for candidate, stats in zip(tries, results, strict=False):
        if candidate.item is item and stats and wearable(stats, base):
            rows.append(_single_try_row(candidate.old, candidate.rune, stats, base))
    return rows


def _record_cheaper_tier(top: dict[str, object], row: Mapping[str, object], key: str) -> None:
    if row["take_out"] != top["take_out"]:
        return
    cheaper = top.setdefault("cheaper_tiers", {})
    if isinstance(cheaper, dict):
        cheaper[row["put_in"]] = row[key]


def _best_rows(rows: Sequence[dict[str, object]], key: str) -> list[dict[str, object]]:
    """The best runes for one number, each kind once, those with a condition after the steady ones."""
    shown: list[dict[str, object]] = []
    kinds: dict[str, dict[str, object]] = {}
    ordered = sorted(rows, key=lambda r: (bool(r.get("conditional")), -_as_float(r.get(key))))
    for row in ordered:
        kind = _TIER_RE.sub("", str(row.get("put_in") or ""))
        if kind in kinds:
            _record_cheaper_tier(kinds[kind], row, key)
        elif _as_float(row.get(key)) >= MIN_PERCENT:
            copied = dict(row)
            kinds[kind] = copied
            shown.append(copied)
    return shown[:SHOWN]


def _can_combine_item(item: Mapping[str, object]) -> bool:
    item_runes = _as_str_list(item.get("runes"))
    if len(item_runes) <= 1:
        return False
    rune_set = set(item_runes)
    return all(not o.get("bound") for o in _as_dict_list(item.get("options")) if str(o.get("name") or "") in rune_set)


def _combo_rune_names(
    item_runes: list[str],
    rows: Sequence[dict[str, object]],
    known: Mapping[str, RuneDict],
) -> list[str]:
    steady = sorted((r for r in rows if not r.get("conditional")), key=lambda r: -_as_float(r.get("dps_percent")))
    names = list(dict.fromkeys(str(r.get("put_in") or "") for r in steady))[:SHORTLIST]
    names.extend(name for name in item_runes if name in known and name not in names)
    return names


def _combo_allowed(
    combo: tuple[str, ...],
    item: SlotDict,
    known: Mapping[str, RuneDict],
    state: Mapping[str, object],
) -> bool:
    if sorted(combo) == sorted(_as_str_list(item.get("runes"))):
        return False
    return not any(_over_limit(known[n], combo.count(n), item, state) for n in combo)


def _item_combos(
    item: SlotDict,
    entry: dict[str, object],
    rows: Sequence[dict[str, object]],
    state: Mapping[str, object],
) -> list[_ComboTry]:
    known = {str(o.get("name") or ""): o for o in _as_dict_list(item.get("options"))}
    item_runes = _as_str_list(item.get("runes"))
    names = _combo_rune_names(item_runes, rows, known)
    return [
        _ComboTry(item=item, entry=entry, combo=list(combo))
        for combo in combinations_with_replacement(names, len(item_runes))
        if _combo_allowed(combo, item, known, state)
    ]


def _apply_combo_results(
    combos: Sequence[_ComboTry],
    results: Sequence[StatsDict | None],
    base: Mapping[str, object],
) -> None:
    for combo_try, stats in zip(combos, results, strict=False):
        if not stats or not wearable(stats, base):
            continue
        effect = _effect(stats, base)
        prev = combo_try.entry.get("best_damage_set")
        prev_dps = _as_float(_as_dict(prev).get("dps_percent")) if _is_obj_mapping(prev) else 0.0
        if _as_float(effect.get("dps_percent")) >= max(MIN_PERCENT, prev_dps + 0.1):
            combo_try.entry["best_damage_set"] = {"runes": combo_try.combo, **effect}


def _choose_slots(state: Mapping[str, object], slot: str | None) -> list[SlotDict]:
    slots = _as_dict_list(state.get("slots"))
    if not slot:
        return [s for s in slots if not s.get("inactive")]
    target = _find_slot(state, slot)
    target_slot = target.get("slot") if target else None
    return [s for s in slots if s.get("slot") == target_slot and not s.get("inactive")]


def _collect_slot_entries(
    chosen: Sequence[SlotDict],
    tries: Sequence[_SingleTry],
    results: Sequence[StatsDict | None],
    base: Mapping[str, object],
) -> tuple[list[dict[str, object]], list[tuple[SlotDict, dict[str, object], list[dict[str, object]]]]]:
    out_slots: list[dict[str, object]] = []
    sets: list[tuple[SlotDict, dict[str, object], list[dict[str, object]]]] = []
    for item in chosen:
        rows = _score_slot_rows(item, tries, results, base)
        entry: dict[str, object] = {
            "slot": item.get("slot"),
            "item": item.get("item"),
            "runes": _as_str_list(item.get("runes")),
            "for_damage": _best_rows(rows, "dps_percent"),
            "for_survival": _best_rows(rows, "ehp_percent"),
        }
        out_slots.append(entry)
        if _can_combine_item(item):
            sets.append((item, entry, rows))
    return out_slots, sets


def _run_combo_pass(
    build_xml: str,
    engine: RuneEngine,
    sets: Sequence[tuple[SlotDict, dict[str, object], list[dict[str, object]]]],
    state: Mapping[str, object],
    *,
    base: Mapping[str, object],
) -> None:
    combos = [c for item, entry, rows in sets for c in _item_combos(item, entry, rows, state)]
    if not combos:
        return
    variants = [{str(c.item.get("slot") or ""): c.combo} for c in combos]
    combined = engine.try_runes(build_xml, variants, TRY_BUDGET_S)
    _apply_combo_results(combos, _results_list(combined), base)


def _run_single_tries(
    build_xml: str,
    engine: RuneEngine,
    tries: Sequence[_SingleTry],
    state: Mapping[str, object],
) -> tuple[StatsDict | None, list[StatsDict | None]]:
    if not tries:
        return _as_dict(state.get("base")), []
    variants = [{str(t.item.get("slot") or ""): t.runes} for t in tries]
    answer = engine.try_runes(build_xml, variants, TRY_BUDGET_S)
    if not answer:
        return None, []
    return _as_dict(answer.get("base")), _results_list(answer)


def rune_advice(build_xml: str, engine: RuneEngine, slot: str | None = None) -> dict[str, object]:
    state, problem = _read(engine, build_xml, slot)
    if problem or state is None:
        return problem or _failed()
    chosen = _choose_slots(state, slot)
    tries = _build_single_tries(chosen, state)
    base, results = _run_single_tries(build_xml, engine, tries, state)
    if base is None:
        return _failed()
    out_slots, sets = _collect_slot_entries(chosen, tries, results, base)
    _run_combo_pass(build_xml, engine, sets, state, base=base)
    return {"ok": True, "source": "Path of Building 2", "now": _now(base), "slots": out_slots, "note": _NOTE}


def _similar_runes(name: str, item: Mapping[str, object]) -> list[str]:
    parts = name.lower().split()
    word = parts[-2 if name.lower().endswith(" rune") and len(parts) > 1 else -1]
    return [
        str(o.get("name") or "")
        for o in _as_dict_list(item.get("options"))
        if word in str(o.get("name") or "").lower() and not o.get("blocked")
    ][:8]


def _resolve_one_rune(
    name: str,
    known: Mapping[str, RuneDict],
    item: Mapping[str, object],
    state: Mapping[str, object],
) -> tuple[str | None, str | None, dict[str, object] | None]:
    item_runes = _as_str_list(item.get("runes"))
    if name.lower() == EMPTY.lower() or name in item_runes:
        return (name if name in item_runes else EMPTY), None, None
    rune = known.get(name.lower())
    if not rune or rune.get("blocked"):
        error: dict[str, object] = {
            "ok": False,
            "error": "unknown_rune",
            "message": f"'{name}' does not fit {item.get('slot')}.",
            "similar": _similar_runes(name, item),
        }
        return None, None, error
    warning: str | None = None
    needed = _as_int(rune.get("level"))
    have = _as_int(state.get("level"))
    if needed > have:
        warning = f"{rune.get('name')} needs level {needed}; the character is level {have}."
    return str(rune.get("name") or ""), warning, None


def _limit_warnings(
    runes: list[str],
    known: Mapping[str, RuneDict],
    item: Mapping[str, object],
    state: Mapping[str, object],
) -> list[str]:
    warnings: list[str] = []
    for name in dict.fromkeys(runes):
        key = name.lower()
        if key in known and _over_limit(known[key], runes.count(name), item, state):
            warnings.append(f"{name} is limited to {known[key].get('limit')} on the character.")
    return warnings


def _wrong_count_error(item: Mapping[str, object], item_runes: list[str]) -> dict[str, object]:
    return {
        "ok": False,
        "error": "wrong_count",
        "runes": item_runes,
        "message": f"{item.get('slot')} has {len(item_runes)} socket(s): name the rune of each, unchanged ones too, or None.",
    }


def _parse_named_runes(
    names: list[str],
    known: Mapping[str, RuneDict],
    item: Mapping[str, object],
    state: Mapping[str, object],
) -> tuple[list[str], list[str], dict[str, object] | None]:
    runes: list[str] = []
    warnings: list[str] = []
    for name in names:
        resolved, warning, err = _resolve_one_rune(name, known, item, state)
        if err is not None or resolved is None:
            return [], [], err
        if warning:
            warnings.append(warning)
        runes.append(resolved)
    warnings.extend(_limit_warnings(runes, known, item, state))
    return runes, warnings, None


def _known_options(item: Mapping[str, object]) -> dict[str, RuneDict]:
    return {str(o.get("name") or "").lower(): o for o in _as_dict_list(item.get("options"))}


def _parse_one_change(
    change: str,
    state: Mapping[str, object],
) -> tuple[str | None, list[str], list[str], dict[str, object] | None]:
    slot_name, _, listed = change.partition("=")
    item = _find_slot(state, slot_name)
    if not item:
        return None, [], [], _unknown_slot_error(state, slot_name or "?")
    item_runes = _as_str_list(item.get("runes"))
    names = [name.strip() for name in listed.split(",") if name.strip()]
    if len(names) != len(item_runes):
        return None, [], [], _wrong_count_error(item, item_runes)
    runes, warnings, err = _parse_named_runes(names, _known_options(item), item, state)
    if err is not None:
        return None, [], [], err
    return str(item.get("slot") or ""), runes, warnings, None


def _collect_changes(
    changes: Sequence[str],
    state: Mapping[str, object],
) -> tuple[dict[str, list[str]], list[str], dict[str, object] | None]:
    variant: dict[str, list[str]] = {}
    warnings: list[str] = []
    for change in changes:
        slot_key, runes, item_warnings, err = _parse_one_change(change, state)
        if err is not None or slot_key is None:
            return {}, [], err or _failed()
        variant[slot_key] = runes
        warnings.extend(item_warnings)
    return variant, warnings, None


def _format_try_result(
    state: Mapping[str, object],
    variant: dict[str, list[str]],
    answer: Mapping[str, object],
    warnings: list[str],
) -> dict[str, object]:
    results = _results_list(answer)
    stats = results[0] if results else None
    if not stats:
        return _failed()
    base = _as_dict(answer.get("base"))
    if not wearable(stats, base):
        warnings.append("An attribute requirement or the Spirit would no longer be met.")
    before = {
        str(s.get("slot") or ""): _as_str_list(s.get("runes"))
        for s in _as_dict_list(state.get("slots"))
        if str(s.get("slot") or "") in variant
    }
    return {
        "ok": True,
        "source": "Path of Building 2",
        "runes_before": before,
        "runes_after": variant,
        "before": _now(base),
        "after": _now(stats),
        **_effect(stats, base),
        "warnings": warnings,
        "note": _NOTE,
    }


def try_runes(build_xml: str, engine: RuneEngine, changes: Sequence[str]) -> dict[str, object]:
    """The build with exactly these runes; ``changes`` are ``"<slot>=<rune>, <rune>"`` with every socket named."""
    state, problem = _read(engine, build_xml, None)
    if problem or state is None:
        return problem or _failed()
    variant, warnings, err = _collect_changes(changes, state)
    if err is not None:
        return err
    answer = engine.try_runes(build_xml, [variant], TRY_BUDGET_S)
    if not answer:
        return _failed()
    return _format_try_result(state, variant, answer, warnings)
