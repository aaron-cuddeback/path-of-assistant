"""What other runes would do for a build, measured in PoB2 without socketing them.

A socketed rune is lost when another takes its place, so the player has to know before. ``rune_advice``
tries every rune that fits each equipped item; ``try_runes`` answers "what if I put these in".
"""

from __future__ import annotations

import re
from itertools import combinations_with_replacement
from typing import Any

from app.support_advice import _is_conditional, _percent, _wearable

EMPTY = "None"
MIN_PERCENT = 0.5  # smaller differences are not worth a rune
SHOWN = 4
SHORTLIST = 8  # best damage runes that are combined in an item with several sockets
TRY_BUDGET_S = 40.0
_TIER_RE = re.compile(r"^(?:Lesser|Greater|Perfect) ")
_CHANGES = {
    "Life": "life", "EnergyShield": "energy_shield", "Mana": "mana", "Armour": "armour", "Evasion": "evasion",
    "FireResistTotal": "fire_resistance", "ColdResistTotal": "cold_resistance",
    "LightningResistTotal": "lightning_resistance", "ChaosResistTotal": "chaos_resistance",
    "LifeRegen": "life_regen", "ManaRegen": "mana_regen", "Str": "strength", "Dex": "dexterity", "Int": "intelligence",
}
_NOTE = (
    "Whole-character results from PoB2 with the build's main skill and Config. A socketed rune is destroyed when another replaces "
    "it. Resistances are uncapped totals: above the maximum (usually 75) more does nothing."
)


def _dps(stats: dict[str, Any]) -> float:
    return float(stats.get("DPS") or 0) or float(stats.get("MinionDPS") or 0)


def _effect(stats: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    changes = {
        label: round(stats.get(key, 0) - base.get(key, 0), 1)
        for key, label in _CHANGES.items()
        if abs(stats.get(key, 0) - base.get(key, 0)) >= 0.1
    }
    return {
        "dps_percent": _percent(_dps(stats), _dps(base)),
        "ehp_percent": _percent(stats.get("TotalEHP", 0), base.get("TotalEHP", 0)),
        "changes": changes,
    }


def _now(stats: dict[str, Any]) -> dict[str, Any]:
    keys = ("Life", "FireResist", "ColdResist", "LightningResist", "ChaosResist")
    return {"dps": round(_dps(stats)), "ehp": round(stats.get("TotalEHP", 0)), **{k: stats[k] for k in keys if k in stats}}


def _failed() -> dict[str, Any]:
    return {"ok": False, "error": "not_available", "message": "Path of Building 2 could not calculate this build."}


def _read(engine: Any, build_xml: str, slot: str | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The sockets of the build, or the answer that says why there are none to work with."""
    state = engine.rune_slots(build_xml)
    if not state:
        return None, _failed()
    if not state["slots"]:
        return None, {"ok": False, "error": "no_sockets", "message": "No equipped item of this build has a rune socket."}
    if slot and not _find_slot(state, slot):
        names = [s["slot"] for s in state["slots"]]
        return None, {"ok": False, "error": "unknown_slot", "message": f"No item with sockets in '{slot}'.", "slots": names}
    return state, None


def _find_slot(state: dict[str, Any], name: str) -> dict[str, Any] | None:
    return next((s for s in state["slots"] if s["slot"].lower() == name.strip().lower()), None)


def _over_limit(rune: dict[str, Any], count: int, slot: dict[str, Any], state: dict[str, Any]) -> bool:
    """True when ``count`` of this rune in ``slot`` are more than the character may wear."""
    elsewhere = sum(s["runes"].count(rune["name"]) for s in state["slots"] if s is not slot)
    return bool(rune.get("limit")) and elsewhere + count > rune["limit"]


def rune_advice(build_xml: str, engine: Any, slot: str | None = None) -> dict[str, Any]:
    state, problem = _read(engine, build_xml, slot)
    if problem or state is None:
        return problem or _failed()
    chosen = [s for s in state["slots"] if (not slot or s is _find_slot(state, slot)) and not s.get("inactive")]
    # One variant per rune and per different rune it can replace
    tries: list[tuple[dict[str, Any], str, dict[str, Any], list[str]]] = []
    for item in chosen:
        known = {o["name"]: o for o in item["options"]}
        for old in dict.fromkeys(item["runes"]):
            if known.get(old, {}).get("bound"):
                continue
            for rune in item["options"]:
                runes = list(item["runes"])
                runes[runes.index(old)] = rune["name"]
                if (
                    rune["name"] == old or rune.get("bound") or rune.get("blocked") or (rune.get("level") or 0) > state["level"]
                    or _over_limit(rune, runes.count(rune["name"]), item, state)
                ):
                    continue
                tries.append((item, old, rune, runes))
    answer = engine.try_runes(build_xml, [{item["slot"]: runes} for item, _, _, runes in tries], TRY_BUDGET_S) if tries else None
    if tries and not answer:
        return _failed()
    base = answer["base"] if answer else state["base"]

    out_slots, sets = [], []
    for item in chosen:
        rows = []
        for (at, old, rune, _), stats in zip(tries, answer["results"] if answer else []):
            if at is item and stats and _wearable(stats, base):
                row = {"take_out": old, "put_in": rune["name"], "effect": [x for x in rune["lines"] if not x.startswith("Bonded:")]}
                row.update(_effect(stats, base))
                if rune.get("limit"):
                    row["limited_to"] = rune["limit"]
                if _is_conditional({"effects": row["effect"]}):
                    row["conditional"] = True
                rows.append(row)

        def best(key: str) -> list[dict[str, Any]]:
            """The best runes for one number, each kind once, those with a condition after the steady ones."""
            shown: list[dict[str, Any]] = []
            kinds: dict[str, dict[str, Any]] = {}
            for row in sorted(rows, key=lambda r: (bool(r.get("conditional")), -r[key])):
                kind = _TIER_RE.sub("", row["put_in"])
                if kind in kinds:
                    top = kinds[kind]
                    if row["take_out"] == top["take_out"]:
                        top.setdefault("cheaper_tiers", {})[row["put_in"]] = row[key]
                elif row[key] >= MIN_PERCENT:
                    kinds[kind] = {**row}
                    shown.append(kinds[kind])
            return shown[:SHOWN]

        entry = {"slot": item["slot"], "item": item["item"], "runes": item["runes"], "for_damage": best("dps_percent"),
                 "for_survival": best("ehp_percent")}
        out_slots.append(entry)
        if len(item["runes"]) > 1 and all(not o.get("bound") for o in item["options"] if o["name"] in item["runes"]):
            sets.append((item, entry, rows))

    # Items with several sockets: the best damage runes together, as their effects do not simply add up
    combos = []
    for item, entry, rows in sets:
        known = {o["name"]: o for o in item["options"]}
        steady = sorted((r for r in rows if not r.get("conditional")), key=lambda r: -r["dps_percent"])
        names = list(dict.fromkeys(r["put_in"] for r in steady))[:SHORTLIST]
        names += [name for name in item["runes"] if name in known and name not in names]
        for combo in combinations_with_replacement(names, len(item["runes"])):
            if sorted(combo) != sorted(item["runes"]) and not any(_over_limit(known[n], combo.count(n), item, state) for n in combo):
                combos.append((item, entry, list(combo)))
    combined = engine.try_runes(build_xml, [{item["slot"]: combo} for item, _, combo in combos], TRY_BUDGET_S) if combos else None
    for (_, entry, combo), stats in zip(combos, (combined or {}).get("results") or []):
        if stats and _wearable(stats, base):
            effect = _effect(stats, base)
            if effect["dps_percent"] >= max(MIN_PERCENT, entry.get("best_damage_set", {}).get("dps_percent", 0) + 0.1):
                entry["best_damage_set"] = {"runes": combo, **effect}
    return {"ok": True, "source": "Path of Building 2", "now": _now(base), "slots": out_slots, "note": _NOTE}


def try_runes(build_xml: str, engine: Any, changes: list[str]) -> dict[str, Any]:
    """The build with exactly these runes; ``changes`` are ``"<slot>=<rune>, <rune>"`` with every socket named."""
    state, problem = _read(engine, build_xml, None)
    if problem or state is None:
        return problem or _failed()
    variant: dict[str, list[str]] = {}
    warnings = []
    for change in changes:
        slot_name, _, listed = change.partition("=")
        item = _find_slot(state, slot_name)
        if not item:
            return _read(engine, build_xml, slot_name or "?")[1] or _failed()
        known = {o["name"].lower(): o for o in item["options"]}
        names = [name.strip() for name in listed.split(",") if name.strip()]
        if len(names) != len(item["runes"]):
            return {"ok": False, "error": "wrong_count", "runes": item["runes"],
                    "message": f"{item['slot']} has {len(item['runes'])} socket(s): name the rune of each, unchanged ones too, or None."}
        runes = []
        for name in names:
            rune = known.get(name.lower())
            if name.lower() == EMPTY.lower() or name in item["runes"]:
                runes.append(name if name in item["runes"] else EMPTY)
                continue
            if not rune or rune.get("blocked"):
                word = name.lower().split()[-2 if name.lower().endswith(" rune") and " " in name else -1]
                near = [o["name"] for o in item["options"] if word in o["name"].lower() and not o.get("blocked")]
                return {"ok": False, "error": "unknown_rune", "message": f"'{name}' does not fit {item['slot']}.", "similar": near[:8]}
            if (rune.get("level") or 0) > state["level"]:
                warnings.append(f"{rune['name']} needs level {rune['level']}; the character is level {state['level']}.")
            runes.append(rune["name"])
        for name in dict.fromkeys(runes):
            if name.lower() in known and _over_limit(known[name.lower()], runes.count(name), item, state):
                warnings.append(f"{name} is limited to {known[name.lower()]['limit']} on the character.")
        variant[item["slot"]] = runes
    answer = engine.try_runes(build_xml, [variant], TRY_BUDGET_S)
    stats = answer["results"][0] if answer else None
    if not answer or not stats:
        return _failed()
    if not _wearable(stats, answer["base"]):
        warnings.append("An attribute requirement or the Spirit would no longer be met.")
    before = {s["slot"]: s["runes"] for s in state["slots"] if s["slot"] in variant}
    return {"ok": True, "source": "Path of Building 2", "runes_before": before, "runes_after": variant, "before": _now(answer["base"]),
            "after": _now(stats), **_effect(stats, answer["base"]), "warnings": warnings, "note": _NOTE}
