"""Would a copied item help some other build? Mod tiers, the builds they suit, and keep or sell.

Two kinds of statement, kept apart on the card:

* Tiers are facts: PoB2's own mod data for the item's base (``pob_engine.item_mods``, ``match_mods``).
* Which mods work together is a rule of thumb written here (``_line_use``). It reads the mod text, because
  PoB2 leaves the tags of many current mods empty ("more Spell Damage" on staves). It is not a price.

Needs no loaded build: the question is about every character except the one being played.
"""
from __future__ import annotations

import math
import re
from typing import Any

from app.item_ratings import match_mods

# Tiers are judged for a finished character, not for the level of the build that happens to be loaded
_MAX_LEVEL = 100
# A good mod is one of the four best tiers, and not near the bottom of a mod with few tiers
_GOOD_TIER = 4
_GOOD_QUALITY = 0.6
_UNKNOWN_TIER_SHARE = 0.5
_KEEP_SCORE = 3.0
_CHECK_SCORE = 2.0
_SCATTERED_MODS = 3
_MAX_FITS = 3

_SKIP_TYPES = frozenset({"Flask", "Charm", "Jewel"})
_ATTACKS = ("physical_attack", "elemental_attack")
_CORE, _MINOR = 1.0, 0.5

# Mods nobody buys an item for
_FILLER = re.compile(
    r"attribute requirements|light radius|per enemy killed|stun threshold|thorns|stun buildup"
    r"|reduced .*duration|fishing|fish caught|recouped"
)
_ELEMENTS = r"(?:fire|cold|lightning|elemental|chaos)"
_SPELL = re.compile(
    r"\bspells?\b|cast speed|curse|exposure|infusion|withered|decay|flammability|freeze buildup|chance to shock|power charge"
)
_SPELL_CORE = re.compile(r"spell damage|level of all|cast speed|critical|additional projectiles|spell \w+ damage")
_ATTACK_ONLY = re.compile(r"\battacks?\b|melee|projectile|\barrow|\bbow\b|accuracy|pierce")

Use = dict[str, float]


def _kind(item: dict[str, Any]) -> str:
    tags = set(item.get("tags") or [])
    if "sceptre" in tags:
        return "sceptre"
    # PoB2 files quarterstaves under the type "Staff" too
    if tags & {"wand", "staff", "focus"} and "warstaff" not in tags:
        return "caster"
    if item.get("weapon"):
        return "weapon"
    return "boots" if item.get("type") == "Boots" else "gear"


def _attack_use(text: str, weight: float) -> Use:
    """An attack mod, for the damage type it names or for both."""
    if "physical" in text:
        return {"physical_attack": weight}
    if re.search(rf"{_ELEMENTS} damage", text):
        return {"elemental_attack": weight}
    return dict.fromkeys(_ATTACKS, weight)


def _line_use(line: str, kind: str) -> tuple[Use, bool]:
    """``({build: weight}, is it the main thing this kind of item is bought for)`` of one mod line."""
    text = line.lower()
    if _FILLER.search(text):
        return {}, False
    if "minion" in text or "allies in your presence" in text or "presence area" in text or (
        kind == "sceptre" and "spirit" in text
    ):
        minor = re.search(r"resistance|regenerate|presence area", text)
        return {"minion": _MINOR if minor else _CORE}, not minor
    if re.search(r"\btraps?\b", text):
        return {"trap": _CORE}, "level of all" in text
    if "mana" in text:
        if "maximum mana" in text:
            return {"mana": _CORE, "spell": _MINOR, **({"any": _MINOR} if kind in ("gear", "boots") else {})}, False
        return ({}, False) if "leech" in text or "flask" in text else ({"mana": _MINOR, "spell": _MINOR}, False)
    if _SPELL.search(text):
        core = bool(_SPELL_CORE.search(text))
        return {"spell": _CORE if core else _MINOR}, bool(re.search(r"damage|level of all", text)) and "critical" not in text
    if kind == "caster" and re.search(r"damage|critical", text):
        return {"spell": _CORE}, "critical" not in text
    if kind == "weapon":
        if "leech" in text or "life" in text:
            return _attack_use("", _MINOR), False
        if re.search(rf"(?:physical|{_ELEMENTS}) damage", text):
            return _attack_use(text, _CORE), True
        if "level of all" in text:
            return _attack_use("", _CORE), True
        core = re.search(r"attack speed|critical|additional (?:projectile|bolt|arrow)", text)
        if "to strength" in text or "to dexterity" in text or "to intelligence" in text:
            return {"any": _MINOR}, False
        return _attack_use("", _CORE if core else _MINOR), False
    if "leech" in text:
        return _attack_use("", _MINOR), False
    if _ATTACK_ONLY.search(text):
        core = re.search(r"damage|level of all|attack speed|critical|additional", text)
        return _attack_use(text, _CORE if core else _MINOR), False
    if "hits against you" in text:
        return {"any": _MINOR}, False
    if "critical" in text:
        return dict.fromkeys(("spell", *_ATTACKS), _CORE), False
    if re.search(rf"increased {_ELEMENTS} damage", text):
        return ({"spell": _CORE} if "chaos" in text else {"spell": _CORE, "elemental_attack": _CORE}), False
    if "movement speed" in text:
        return {"any": _CORE}, True
    if "maximum life" in text or "spirit" in text or "rarity of items" in text or "to maximum" in text and "resistance" in text:
        return {"any": _CORE}, False
    if re.search(r"resistance|armour|evasion|energy shield|block|deflection", text):
        return {"any": 0.75}, False
    if re.search(r"to (?:strength|dexterity|intelligence|all attributes)|life regeneration|flask|charm", text):
        return {"any": _MINOR}, False
    return {}, False


def _mod_use(lines: list[str], kind: str) -> tuple[Use, bool]:
    use: Use = {}
    main = False
    for line in lines:
        line_use, line_main = _line_use(line, kind)
        main = main or line_main
        for build, weight in line_use.items():
            use[build] = max(use.get(build, 0.0), weight)
    return use, main


def _judged_mods(item: dict[str, Any]) -> list[dict[str, Any]]:
    kind = _kind(item)
    out = []
    for mod in match_mods(list(item.get("explicits") or []), list(item.get("mods") or []), _MAX_LEVEL):
        use, main = _mod_use(mod["lines"], kind)
        good = mod["tier"] is not None and mod["tier"] <= _GOOD_TIER and mod["quality"] >= _GOOD_QUALITY
        share = 1.0 if good else _UNKNOWN_TIER_SHARE if mod["tier"] is None else 0.0
        out.append({**mod, "good": good, "use": use, "main": main, "share": share})
    return out


def _build_scores(mods: list[dict[str, Any]]) -> dict[str, float]:
    """Good mods per build; a mod any build wants counts for each of them."""
    builds = {build for m in mods for build in m["use"]} | {"any"}
    return {b: sum(max(m["use"].get(b, 0.0), m["use"].get("any", 0.0)) * m["share"] for m in mods) for b in builds}


def _fits(mods: list[dict[str, Any]], scores: dict[str, float]) -> list[str]:
    """The builds the item suits best. One with no mod of its own is just "any"."""
    own = {b for m in mods if m["share"] for b, weight in m["use"].items() if b != "any" and weight >= _CORE}
    if own:
        best = max(scores[b] for b in own)
        return sorted((b for b in own if scores[b] >= best - 0.25), key=lambda b: (-scores[b], b))[:_MAX_FITS]
    return ["any"] if scores["any"] else []


def _is_unique(item: dict[str, Any]) -> bool:
    return str(item.get("rarity") or "").upper() in ("UNIQUE", "RELIC")


def assess_item(item: dict[str, Any] | None) -> dict[str, Any] | None:
    """The ``item_value`` of a comparison, from ``pob_engine.item_mods``; None when there is nothing to judge.

    ``verdict`` is keep, check or sell; ``reason`` and ``fits`` are codes the card translates.
    """
    if not item or not item.get("ok") or item.get("type") in _SKIP_TYPES:
        return None
    if _is_unique(item):
        return {"verdict": "check", "reason": "unique", "fits": [], "mods": []}
    if not item.get("explicits") or not item.get("mods"):
        return None

    mods = _judged_mods(item)
    scores = _build_scores(mods)
    fits = _fits(mods, scores)
    score = max(scores.values())
    kind = _kind(item)
    # A weapon without damage, or boots without movement speed, is worth a step less
    lacking = kind != "gear" and not any(m["main"] and m["share"] for m in mods)
    lacking_reason = "no_speed" if kind == "boots" else "no_damage"
    if score >= _KEEP_SCORE:
        verdict, reason = ("check", lacking_reason) if lacking else ("keep", "together")
    elif score >= _CHECK_SCORE and not lacking:
        verdict, reason = "check", "some"
    elif any(m["tier"] == 1 and any("level of all" in ln.lower() for ln in m["lines"]) for m in mods):
        verdict, reason = "check", "top_level"
    elif sum(m["good"] for m in mods) >= _SCATTERED_MODS:
        verdict, reason = "sell", "scattered"
    else:
        verdict, reason = "sell", lacking_reason if score >= _CHECK_SCORE else "few_good"
    return {
        "verdict": verdict,
        "reason": reason,
        "fits": fits,
        "mods": [
            {
                "lines": m["lines"], "type": m["type"], "tier": m["tier"], "tiers": m["tiers"], "good": m["good"],
                "fits": any(b in m["use"] for b in (*fits, "any")),
            }
            for m in mods
        ],
    }


# ---------------------------------------------------------------------------------------------
# Price check (only after a click, and only while the user has the live price check on)
# ---------------------------------------------------------------------------------------------
_PRICE_SHARE = 0.9
_MAX_PRICE_MODS = 4


def _loosened(line: str) -> str:
    """The line with its rolls 10% lower. Small numbers stay: +4 to skill levels is another item than +5."""
    return re.sub(r"\d+", lambda n: str(math.floor(int(n[0]) * _PRICE_SHARE)) if int(n[0]) >= 10 else n[0], line)


def price_spec(item: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any] | None:
    """A trade search for items like this one: the mods that suit its best build, or an attack weapon's DPS.

    ``parsed`` is the item parser's result for the same (English) text.
    """
    if _is_unique(item):
        name = parsed.get("name")
        return {"item_name": name, "rarity": "unique"} if name else None
    category = parsed.get("item_class")
    if not category:
        return None
    spec: dict[str, Any] = {"category": category, "rarity": "nonunique"}
    if _kind(item) == "weapon":
        dps = parsed.get("dps") or {}
        total = float(dps.get("total_dps") or 0)
        for key, name in (("physical_dps", "min_pdps"), ("elemental_dps", "min_edps")):
            if total and float(dps.get(key) or 0) >= total * 0.8:
                return {**spec, name: math.floor(float(dps[key]) * _PRICE_SHARE)}
        if total:
            return {**spec, "min_dps": math.floor(total * _PRICE_SHARE)}
    value = assess_item(item)
    if not value:
        return None
    mods = _judged_mods(item)
    builds = (*value["fits"], "any")
    wanted = [(max(m["use"].get(b, 0.0) for b in builds), m) for m in mods if m["share"]]
    wanted = sorted((w for w in wanted if w[0]), key=lambda w: -w[0])[:_MAX_PRICE_MODS]
    stats = [_loosened(line) for _, m in wanted for line in m["lines"]]
    return {**spec, "stats": stats} if stats else None
