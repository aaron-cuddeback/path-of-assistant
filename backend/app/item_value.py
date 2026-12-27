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
from collections.abc import Mapping
from dataclasses import dataclass

from app._advice_types import as_dict as _as_dict
from app._advice_types import as_dict_list as _as_dict_list
from app._advice_types import as_float as _as_float
from app._advice_types import as_str_list as _as_str_list
from app._advice_types import opt_float as _opt_float
from app._advice_types import opt_int as _opt_int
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
_UNIQUE_RARITIES = frozenset({"UNIQUE", "RELIC"})
_CASTER_TAGS = frozenset({"wand", "staff", "focus"})
_GEAR_KINDS = frozenset({"gear", "boots"})
_ATTACKS: tuple[str, str] = ("physical_attack", "elemental_attack")
_CORE, _MINOR = 1.0, 0.5

# Mods nobody buys an item for
_FILLER = re.compile(
    r"attribute requirements|light radius|per enemy killed|stun threshold|thorns|stun buildup"
    r"|reduced .*duration|fishing|fish caught|recouped"
)
_ELEMENTS = r"(?:fire|cold|lightning|elemental|chaos)"
_ELEMENT_DAMAGE = re.compile(rf"{_ELEMENTS} damage")
_WEAPON_DAMAGE = re.compile(rf"(?:physical|{_ELEMENTS}) damage")
_INCREASED_ELEMENT = re.compile(rf"increased {_ELEMENTS} damage")
_SPELL = re.compile(
    r"\bspells?\b|cast speed|curse|exposure|infusion|withered|decay|flammability|freeze buildup|chance to shock|power charge"
)
_SPELL_CORE = re.compile(r"spell damage|level of all|cast speed|critical|additional projectiles|spell \w+ damage")
_SPELL_MAIN = re.compile(r"damage|level of all")
_CASTER_DAMAGE = re.compile(r"damage|critical")
_WEAPON_CORE = re.compile(r"attack speed|critical|additional (?:projectile|bolt|arrow)")
_ATTR_LINE = re.compile(r"to (?:strength|dexterity|intelligence)\b")
_ATTACK_CORE = re.compile(r"damage|level of all|attack speed|critical|additional")
_ATTACK_ONLY = re.compile(r"\battacks?\b|melee|projectile|\barrow|\bbow\b|accuracy|pierce")
_MINION_LINE = re.compile(r"minion|allies in your presence|presence area")
_MINION_MINOR = re.compile(r"resistance|regenerate|presence area")
_DEFENCE_LINE = re.compile(r"resistance|armour|evasion|energy shield|block|deflection")
_MINOR_UTILITY = re.compile(r"to (?:strength|dexterity|intelligence|all attributes)|life regeneration|flask|charm")
_TRAPS = re.compile(r"\btraps?\b")
_ANY_CORE_PHRASES = ("maximum life", "spirit", "rarity of items")
_WEAPON_DPS_KEYS: tuple[tuple[str, str], ...] = (("physical_dps", "min_pdps"), ("elemental_dps", "min_edps"))

Use = dict[str, float]


@dataclass(frozen=True)
class _JudgedMod:
    lines: list[str]
    mod_type: object
    tier: int | None
    tiers: int | None
    good: bool
    use: Use
    main: bool
    share: float


def _kind(item: Mapping[str, object]) -> str:
    tags = set(_as_str_list(item.get("tags")))
    if "sceptre" in tags:
        return "sceptre"
    # PoB2 files quarterstaves under the type "Staff" too
    if (tags & _CASTER_TAGS) and "warstaff" not in tags:
        return "caster"
    if item.get("weapon"):
        return "weapon"
    return "boots" if item.get("type") == "Boots" else "gear"


def _attack_use(text: str, weight: float) -> Use:
    """An attack mod, for the damage type it names or for both."""
    if "physical" in text:
        return {"physical_attack": weight}
    if _ELEMENT_DAMAGE.search(text):
        return {"elemental_attack": weight}
    return dict.fromkeys(_ATTACKS, weight)


def _mana_use(text: str, kind: str) -> tuple[Use, bool]:
    if "maximum mana" in text:
        base: Use = {"mana": _CORE, "spell": _MINOR}
        if kind in _GEAR_KINDS:
            base["any"] = _MINOR
        return base, False
    if "leech" in text or "flask" in text:
        return {}, False
    return {"mana": _MINOR, "spell": _MINOR}, False


def _weapon_use(text: str) -> tuple[Use, bool]:
    if "leech" in text or "life" in text:
        return _attack_use("", _MINOR), False
    if _WEAPON_DAMAGE.search(text):
        return _attack_use(text, _CORE), True
    if "level of all" in text:
        return _attack_use("", _CORE), True
    if _ATTR_LINE.search(text):
        return {"any": _MINOR}, False
    core = bool(_WEAPON_CORE.search(text))
    return _attack_use("", _CORE if core else _MINOR), False


def _spell_use(text: str) -> tuple[Use, bool]:
    core = bool(_SPELL_CORE.search(text))
    is_main = bool(_SPELL_MAIN.search(text)) and "critical" not in text
    return {"spell": _CORE if core else _MINOR}, is_main


def _general_use(text: str) -> tuple[Use, bool]:
    if "leech" in text:
        return _attack_use("", _MINOR), False
    if _ATTACK_ONLY.search(text):
        core = bool(_ATTACK_CORE.search(text))
        return _attack_use(text, _CORE if core else _MINOR), False
    if "hits against you" in text:
        return {"any": _MINOR}, False
    if "critical" in text:
        return dict.fromkeys(("spell", *_ATTACKS), _CORE), False
    if _INCREASED_ELEMENT.search(text):
        use: Use = {"spell": _CORE} if "chaos" in text else {"spell": _CORE, "elemental_attack": _CORE}
        return use, False
    return _defence_use(text)


def _is_any_core(text: str) -> bool:
    if any(phrase in text for phrase in _ANY_CORE_PHRASES):
        return True
    return "to maximum" in text and "resistance" in text


def _defence_use(text: str) -> tuple[Use, bool]:
    if "movement speed" in text:
        return {"any": _CORE}, True
    if _is_any_core(text):
        return {"any": _CORE}, False
    if _DEFENCE_LINE.search(text):
        return {"any": 0.75}, False
    if _MINOR_UTILITY.search(text):
        return {"any": _MINOR}, False
    return {}, False


def _is_minion_line(text: str, kind: str) -> bool:
    return bool(_MINION_LINE.search(text)) or (kind == "sceptre" and "spirit" in text)


def _minion_use(text: str) -> tuple[Use, bool]:
    minor = bool(_MINION_MINOR.search(text))
    return {"minion": _MINOR if minor else _CORE}, not minor


def _line_use(line: str, kind: str) -> tuple[Use, bool]:
    """``({build: weight}, is it the main thing this kind of item is bought for)`` of one mod line."""
    text = line.lower()
    if _FILLER.search(text):
        return {}, False
    if _is_minion_line(text, kind):
        return _minion_use(text)
    if _TRAPS.search(text):
        return {"trap": _CORE}, "level of all" in text
    if "mana" in text:
        return _mana_use(text, kind)
    if _SPELL.search(text):
        return _spell_use(text)
    return _kind_fallback_use(text, kind)


def _kind_fallback_use(text: str, kind: str) -> tuple[Use, bool]:
    if kind == "caster" and _CASTER_DAMAGE.search(text):
        return {"spell": _CORE}, "critical" not in text
    if kind == "weapon":
        return _weapon_use(text)
    return _general_use(text)


def _mod_use(lines: list[str], kind: str) -> tuple[Use, bool]:
    use: Use = {}
    main = False
    for line in lines:
        line_use, line_main = _line_use(line, kind)
        main = main or line_main
        for build, weight in line_use.items():
            use[build] = max(use.get(build, 0.0), weight)
    return use, main


def _judge_mod(mod: Mapping[str, object], kind: str) -> _JudgedMod:
    lines = _as_str_list(mod.get("lines"))
    use, main = _mod_use(lines, kind)
    tier = _opt_int(mod.get("tier"))
    quality = _opt_float(mod.get("quality"))
    good = tier is not None and tier <= _GOOD_TIER and quality is not None and quality >= _GOOD_QUALITY
    share = 1.0 if good else _UNKNOWN_TIER_SHARE if tier is None else 0.0
    return _JudgedMod(
        lines=lines,
        mod_type=mod.get("type"),
        tier=tier,
        tiers=_opt_int(mod.get("tiers")),
        good=good,
        use=use,
        main=main,
        share=share,
    )


def _judged_mods(item: Mapping[str, object]) -> list[_JudgedMod]:
    kind = _kind(item)
    explicits = _as_str_list(item.get("explicits"))
    raw_mods = _as_dict_list(item.get("mods"))
    return [_judge_mod(mod, kind) for mod in match_mods(explicits, raw_mods, _MAX_LEVEL)]


def _score_for_build(mods: list[_JudgedMod], build: str) -> float:
    return sum(max(m.use.get(build, 0.0), m.use.get("any", 0.0)) * m.share for m in mods)


def _build_scores(mods: list[_JudgedMod]) -> dict[str, float]:
    """Good mods per build; a mod any build wants counts for each of them."""
    builds = {build for m in mods for build in m.use} | {"any"}
    return {b: _score_for_build(mods, b) for b in builds}


def _add_mod_core_builds(mod: _JudgedMod, own: set[str]) -> None:
    for build, weight in mod.use.items():
        if build != "any" and weight >= _CORE:
            own.add(build)


def _own_core_builds(mods: list[_JudgedMod]) -> set[str]:
    own: set[str] = set()
    for mod in mods:
        if mod.share:
            _add_mod_core_builds(mod, own)
    return own


def _fits(mods: list[_JudgedMod], scores: dict[str, float]) -> list[str]:
    """The builds the item suits best. One with no mod of its own is just "any"."""
    own = _own_core_builds(mods)
    if own:
        best = max(scores[b] for b in own)
        close = [b for b in own if scores[b] >= best - 0.25]
        return sorted(close, key=lambda b: (-scores[b], b))[:_MAX_FITS]
    return ["any"] if scores["any"] else []


def _is_unique(item: Mapping[str, object]) -> bool:
    return str(item.get("rarity") or "").upper() in _UNIQUE_RARITIES


def _has_top_level_mod(mods: list[_JudgedMod]) -> bool:
    return any(m.tier == 1 and any("level of all" in ln.lower() for ln in m.lines) for m in mods)


def _low_score_verdict(score: float, mods: list[_JudgedMod], lacking_reason: str) -> tuple[str, str]:
    if _has_top_level_mod(mods):
        return "check", "top_level"
    if sum(m.good for m in mods) >= _SCATTERED_MODS:
        return "sell", "scattered"
    return "sell", lacking_reason if score >= _CHECK_SCORE else "few_good"


def _is_lacking(kind: str, mods: list[_JudgedMod]) -> bool:
    return kind != "gear" and not any(m.main and m.share for m in mods)


def _verdict(score: float, kind: str, mods: list[_JudgedMod]) -> tuple[str, str]:
    # A weapon without damage, or boots without movement speed, is worth a step less
    lacking = _is_lacking(kind, mods)
    lacking_reason = "no_speed" if kind == "boots" else "no_damage"
    if score >= _KEEP_SCORE:
        return ("check", lacking_reason) if lacking else ("keep", "together")
    if score >= _CHECK_SCORE and not lacking:
        return "check", "some"
    return _low_score_verdict(score, mods, lacking_reason)


def _mod_output(mod: _JudgedMod, fit_builds: frozenset[str]) -> dict[str, object]:
    return {
        "lines": mod.lines,
        "type": mod.mod_type,
        "tier": mod.tier,
        "tiers": mod.tiers,
        "good": mod.good,
        "fits": any(b in mod.use for b in fit_builds),
    }


def assess_item(item: Mapping[str, object] | None) -> dict[str, object] | None:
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
    verdict, reason = _verdict(max(scores.values()), _kind(item), mods)
    fit_builds = frozenset((*fits, "any"))
    return {
        "verdict": verdict,
        "reason": reason,
        "fits": fits,
        "mods": [_mod_output(m, fit_builds) for m in mods],
    }


# ---------------------------------------------------------------------------------------------
# Price check (only after a click, and only while the user has the live price check on)
# ---------------------------------------------------------------------------------------------
_PRICE_SHARE = 0.9
_MAX_PRICE_MODS = 4


def _loosened(line: str) -> str:
    """The line with its rolls 10% lower. Small numbers stay: +4 to skill levels is another item than +5."""
    return re.sub(r"\d+", lambda n: str(math.floor(int(n[0]) * _PRICE_SHARE)) if int(n[0]) >= 10 else n[0], line)


def _weapon_price_spec(spec: dict[str, object], parsed: Mapping[str, object]) -> dict[str, object] | None:
    dps = _as_dict(parsed.get("dps"))
    total = _as_float(dps.get("total_dps"))
    if not total:
        return None
    for key, name in _WEAPON_DPS_KEYS:
        part = _as_float(dps.get(key))
        if part >= total * 0.8:
            return {**spec, name: math.floor(part * _PRICE_SHARE)}
    return {**spec, "min_dps": math.floor(total * _PRICE_SHARE)}


def _mod_price_stats(item: Mapping[str, object], fits: list[str]) -> list[str]:
    mods = _judged_mods(item)
    builds = (*fits, "any")
    scored = [(max(m.use.get(b, 0.0) for b in builds), m) for m in mods if m.share]
    wanted = sorted((pair for pair in scored if pair[0]), key=lambda pair: -pair[0])[:_MAX_PRICE_MODS]
    return [_loosened(line) for _, m in wanted for line in m.lines]


def price_spec(item: Mapping[str, object], parsed: Mapping[str, object]) -> dict[str, object] | None:
    """A trade search for items like this one: the mods that suit its best build, or an attack weapon's DPS.

    ``parsed`` is the item parser's result for the same (English) text.
    """
    if _is_unique(item):
        name = parsed.get("name")
        return {"item_name": name, "rarity": "unique"} if name else None
    category = parsed.get("item_class")
    if not category:
        return None
    spec: dict[str, object] = {"category": category, "rarity": "nonunique"}
    if _kind(item) == "weapon":
        weapon_spec = _weapon_price_spec(spec, parsed)
        if weapon_spec is not None:
            return weapon_spec
    value = assess_item(item)
    if not value:
        return None
    stats = _mod_price_stats(item, _as_str_list(value.get("fits")))
    return {**spec, "stats": stats} if stats else None
