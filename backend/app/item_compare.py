from __future__ import annotations

import re
from typing import Any

from app.item_parser import (
    HIGHLIGHT_PATTERNS,
    NOT_AN_ITEM_MESSAGE,
    UNCOUNTED_MOD_PREFIXES,
    add_mod_resistances,
    looks_like_item_copy,
    parse_poe2_items,
    parse_single_item,
)
from app.item_text_table import available_languages, load_table
from app.item_translate import english_text_for_metrics
from app.weapon_dps import weapon_dps_from_base

# Maps PoE 2 Item Class strings (case-insensitive, English + Turkish) to PoB2 / Mobalytics paperdoll slot keys.
WEAPON_CLASSES = {
    # English
    "bows",
    "crossbows",
    "quarterstaves",
    "staves",
    "two hand swords",
    "two hand axes",
    "two hand maces",
    "one hand swords",
    "one hand axes",
    "one hand maces",
    "wands",
    "sceptres",
    "spears",
    "daggers",
    "claws",
    "flails",
    "talismans",
    "traps",
    # Turkish
    "yay",
    "yaylar",
    "arbalet",
    "arbaletler",
    "tatar yayı",
    "çeyrek asa",
    "çeyrek asalar",
    "asa",
    "asalar",
    "değnek",
    "değnekler",
    "asa-değnek",
    "tek elli kılıç",
    "tek elli kılıçlar",
    "iki elli kılıç",
    "iki elli kılıçlar",
    "tek elli balta",
    "tek elli baltalar",
    "iki elli balta",
    "iki elli baltalar",
    "tek elli gürz",
    "tek elli gürzler",
    "iki elli gürz",
    "iki elli gürzler",
    "mızrak",
    "mızraklar",
    "hançer",
    "hançerler",
    "pençe",
    "pençeler",
    "topuz",
    "gürz",
    "kılıç",
    "balta",
}

OFFHAND_CLASSES = {
    # English
    "quivers",
    "shields",
    "foci",
    "bucklers",
    # Turkish
    "okluk",
    "okluklar",
    "kalkan",
    "kalkanlar",
    "odak",
    "odaklar",
    "küçük kalkan",
}

SLOT_CLASS_MAP: dict[str, list[str]] = {
    # English
    "helmets": ["helmet"],
    "body armours": ["body"],
    "gloves": ["gloves"],
    "boots": ["boots"],
    "amulets": ["amulet"],
    "belts": ["belt"],
    "rings": ["leftRing", "rightRing"],
    "life flasks": ["flask1", "flask2"],
    "mana flasks": ["flask2", "flask1"],
    "charms": ["charm1", "charm2", "charm3"],
    # Turkish
    "miğfer": ["helmet"],
    "miğferler": ["helmet"],
    "kask": ["helmet"],
    "kasklar": ["helmet"],
    "başlık": ["helmet"],
    "gövde zırhı": ["body"],
    "gövde zırhları": ["body"],
    "zırh": ["body"],
    "eldiven": ["gloves"],
    "eldivenler": ["gloves"],
    "çizme": ["boots"],
    "çizmeler": ["boots"],
    "bot": ["boots"],
    "botlar": ["boots"],
    "muska": ["amulet"],
    "muskalar": ["amulet"],
    "kolye": ["amulet"],
    "kolyeler": ["amulet"],
    "kemer": ["belt"],
    "kemerler": ["belt"],
    "yüzük": ["leftRing", "rightRing"],
    "yüzükler": ["leftRing", "rightRing"],
    "can şişesi": ["flask1", "flask2"],
    "can şişeleri": ["flask1", "flask2"],
    "mana şişesi": ["flask2", "flask1"],
    "mana şişeleri": ["flask2", "flask1"],
    "tılsım": ["charm1", "charm2", "charm3"],
    "tılsımlar": ["charm1", "charm2", "charm3"],
}

SLOT_LABELS: dict[str, str] = {
    "mainHand": "Main Hand",
    "offHand": "Off Hand",
    "helmet": "Helmet",
    "body": "Body Armour",
    "gloves": "Gloves",
    "boots": "Boots",
    "amulet": "Amulet",
    "belt": "Belt",
    "leftRing": "Left Ring",
    "rightRing": "Right Ring",
    "extraRing": "Ring 3",
    "flask1": "Flask 1",
    "flask2": "Flask 2",
    "charm1": "Charm 1",
    "charm2": "Charm 2",
    "charm3": "Charm 3",
}

# Every spelling of a slot that is not its paperdoll key: PoB2's own slot names and short forms.
# (PoB2's names are also in ``pob_parser.POB_SLOT_MAP``; tests keep the two in step.)
_SLOT_ALIASES: dict[str, str] = {
    "weapon 1": "mainHand",
    "weapon 2": "offHand",
    "ring 1": "leftRing",
    "ring 2": "rightRing",
    "left": "leftRing",
    "right": "rightRing",
}
_SLOT_BY_NAME: dict[str, str] = {
    **{key.lower(): key for key in SLOT_LABELS},
    **{label.lower(): key for key, label in SLOT_LABELS.items()},
    **_SLOT_ALIASES,
}


def normalise_slot(slot: str | None) -> str | None:
    """The paperdoll slot key for any spelling of a slot: 'rightRing', 'Ring 2', 'Right Ring', 'right'.

    None when the text names no equipment slot. Compare and equip both go through this.
    """
    return _SLOT_BY_NAME.get(" ".join((slot or "").split()).lower())


_POB_STAT_DPS_RE = re.compile(
    r"Total DPS:\s*([\d.]+)\s*\(pDPS\s*([\d.]+)\s*/\s*eDPS\s*([\d.]+)\)",
    re.IGNORECASE,
)
_POB_STAT_NUM_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)")
_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")


def infer_candidate_slots(item: dict[str, Any]) -> list[str]:
    """Determine which equipped PoB2 slot(s) a parsed Ctrl+C item corresponds to."""
    raw_class = (item.get("item_class") or "").strip().lower()
    # The game's own name of the class first ('Ayakkabı' -> 'Boots', 'Casco' -> 'Helmet'): every
    # client language with a game text table is tried, so the slot matches the equipped build item
    for language in available_languages():
        table = load_table(language)
        if table is not None:
            english_class = table.item_classes.get(raw_class, "").lower()
            if english_class:
                raw_class = english_class
                break
    if raw_class in WEAPON_CLASSES:
        return ["mainHand"]
    if raw_class in OFFHAND_CLASSES:
        return ["offHand"]
    if raw_class in SLOT_CLASS_MAP:
        return list(SLOT_CLASS_MAP[raw_class])

    # Fallback: infer from base_type when Item Class header was omitted or unknown locale
    base = (item.get("base_type") or item.get("name") or "").lower()
    if any(k in base for k in ("bow", "crossbow", "quarterstaff", "staff", "wand", "sceptre", "mace", "sword", "axe", "spear", "flail", "yay", "arbalet", "asa", "değnek", "kılıç", "balta", "gürz", "mızrak")):
        return ["mainHand"]
    if any(k in base for k in ("quiver", "shield", "focus", "buckler", "okluk", "kalkan", "odak")):
        return ["offHand"]
    if any(k in base for k in ("helm", "hood", "circlet", "mask", "crown", "cap", "tiara", "miğfer", "kask", "başlık")):
        return ["helmet"]
    if any(k in base for k in ("armour", "robe", "vest", "plate", "coat", "brigandine", "tunic", "jacket", "raiment", "garb", "zırh", "cübbe")):
        return ["body"]
    if any(k in base for k in ("gloves", "gauntlets", "mitts", "wraps", "bracers", "eldiven", "kolluk")):
        return ["gloves"]
    if any(k in base for k in ("boots", "greaves", "slippers", "shoes", "sandals", "çizme", "bot")):
        return ["boots"]
    if any(k in base for k in ("amulet", "muska", "kolye")):
        return ["amulet"]
    if any(k in base for k in ("belt", "sash", "kemer", "kuşak")):
        return ["belt"]
    if any(k in base for k in ("ring", "yüzük")):
        return ["leftRing", "rightRing"]
    if any(k in base for k in ("charm", "tılsım")):
        return ["charm1", "charm2", "charm3"]
    if any(k in base for k in ("flask", "şişe")):
        return ["flask1", "flask2"]
    return []


def _extract_metrics_from_equipped(equipped: dict[str, Any]) -> dict[str, Any]:
    """Normalize an equipped PoB2 / Mobalytics item into comparable dps/defences/resistances/highlights."""
    if isinstance(equipped.get("parsed_full"), dict) and "error" not in equipped["parsed_full"]:
        pf = equipped["parsed_full"]
        return {
            "dps": dict(pf.get("dps") or {}),
            "defences": dict(pf.get("defences") or {}),
            "resistances": dict(pf.get("resistances") or {}),
            "highlights": dict(pf.get("highlights") or {}),
        }

    # Reconstruct metrics from PoB XML item's stats + modifiers arrays
    stats_lines = [str(s) for s in (equipped.get("stats") or [])]
    mods = [str(m) for m in (equipped.get("modifiers") or [])]

    dps: dict[str, float] = {}
    defences: dict[str, float] = {}

    phys_avg = 0.0
    ele_avg = 0.0
    chaos_avg = 0.0
    aps: float | None = None
    crit: float | None = None

    for line in stats_lines:
        m_pre = _POB_STAT_DPS_RE.search(line)
        if m_pre:
            dps["total_dps"] = round(float(m_pre.group(1)), 2)
            dps["physical_dps"] = round(float(m_pre.group(2)), 2)
            dps["elemental_dps"] = round(float(m_pre.group(3)), 2)
            continue

        low = line.lower()
        if low.startswith("physical damage:"):
            phys_avg += sum((float(a) + float(b)) / 2.0 for a, b in _RANGE_RE.findall(line))
        elif low.startswith(("elemental damage:", "fire damage:", "cold damage:", "lightning damage:")):
            ele_avg += sum((float(a) + float(b)) / 2.0 for a, b in _RANGE_RE.findall(line))
        elif low.startswith("chaos damage:"):
            chaos_avg += sum((float(a) + float(b)) / 2.0 for a, b in _RANGE_RE.findall(line))
        elif low.startswith("attacks per second:"):
            m = _POB_STAT_NUM_RE.search(line.split(":", 1)[1])
            if m:
                aps = float(m.group(1))
        elif low.startswith(("critical hit chance:", "critical strike chance:")):
            m = _POB_STAT_NUM_RE.search(line.split(":", 1)[1])
            if m:
                crit = float(m.group(1))
        elif low.startswith("armour:"):
            m = _POB_STAT_NUM_RE.search(line.split(":", 1)[1])
            if m:
                defences["armour"] = float(m.group(1))
        elif low.startswith(("evasion:", "evasion rating:")):
            m = _POB_STAT_NUM_RE.search(line.split(":", 1)[1])
            if m:
                defences["evasion_rating"] = float(m.group(1))
        elif low.startswith("energy shield:"):
            m = _POB_STAT_NUM_RE.search(line.split(":", 1)[1])
            if m:
                defences["energy_shield"] = float(m.group(1))
        elif low.startswith("block chance:"):
            m = _POB_STAT_NUM_RE.search(line.split(":", 1)[1])
            if m:
                defences["block_chance"] = float(m.group(1))
        elif low.startswith("spirit:"):
            m = _POB_STAT_NUM_RE.search(line.split(":", 1)[1])
            if m:
                defences["spirit"] = float(m.group(1))

    if not dps and aps and (phys_avg > 0 or ele_avg > 0 or chaos_avg > 0):
        pdps = round(phys_avg * aps, 2)
        edps = round(ele_avg * aps, 2)
        cdps = round(chaos_avg * aps, 2)
        dps = {
            "physical_dps": pdps,
            "elemental_dps": edps,
            "chaos_dps": cdps,
            "total_dps": round(pdps + edps + cdps, 2),
            "attacks_per_second": aps,
        }
        if crit is not None:
            dps["critical_hit_chance_pct"] = crit

    if not dps:
        # PoB2 imports carry no damage lines: work the weapon DPS out from its base type and mods
        for base_name in (equipped.get("base_type"), equipped.get("item_class")):
            computed = weapon_dps_from_base(base_name, mods, equipped.get("quality"))
            if computed:
                dps = computed
                break

    res_totals = {"fire": 0, "cold": 0, "lightning": 0, "chaos": 0}
    highlights: dict[str, int] = {}

    for mod in mods:
        if mod.startswith(UNCOUNTED_MOD_PREFIXES):
            continue  # a rune's Bonded stat (only PoB2 knows whether it works) or a minion's stat
        add_mod_resistances(mod, res_totals)

        for stat_key, pat in HIGHLIGHT_PATTERNS.items():
            m = pat.search(mod)
            if m:
                highlights[stat_key] = highlights.get(stat_key, 0) + int(m.group(1))

    non_zero_res = {k: v for k, v in res_totals.items() if v}
    if non_zero_res:
        non_zero_res["total_elemental_res"] = (
            res_totals["fire"] + res_totals["cold"] + res_totals["lightning"]
        )

    return {
        "dps": dps,
        "defences": defences,
        "resistances": non_zero_res,
        "highlights": highlights,
    }


def _compute_resistance_impact(
    res_deltas: dict[str, int],
    pob_resistances: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Project live PoB2 resistance caps after swapping the candidate item."""
    if not pob_resistances:
        return [], []

    impacts: list[dict[str, Any]] = []
    warnings: list[str] = []

    for elem, label in (
        ("fire", "Fire"),
        ("cold", "Cold"),
        ("lightning", "Lightning"),
        ("chaos", "Chaos"),
    ):
        delta = res_deltas.get(elem, 0)
        if delta == 0:
            continue
        current = pob_resistances.get(elem)
        overcap = pob_resistances.get(f"{elem}_overcap")
        if current is None:
            continue
        cap = 75
        uncapped = int(current) + int(overcap or 0)
        projected_uncapped = uncapped + delta
        projected_effective = min(cap, projected_uncapped)
        status = "neutral"

        if elem != "chaos":
            if int(current) >= cap and projected_effective < cap:
                status = "drops_below_cap"
                warnings.append(
                    f"{label} Res drops below cap ({int(current)}% -> {projected_effective}%)"
                )
            elif int(current) < cap and projected_effective >= cap:
                status = "reaches_cap"
            elif delta > 0:
                status = "gain"
            elif delta < 0:
                status = "loss"
        else:
            status = "gain" if delta > 0 else "loss"

        impacts.append(
            {
                "element": elem,
                "label": label,
                "current": int(current),
                "overcap": int(overcap or 0),
                "delta": delta,
                "projected": projected_effective,
                "projected_uncapped": projected_uncapped,
                "status": status,
            }
        )

    return impacts, warnings


_POB_TO_PAPERDOLL = {
    "Weapon 1": "mainHand",
    "Weapon 2": "offHand",
    "Helmet": "helmet",
    "Body Armour": "body",
    "Gloves": "gloves",
    "Boots": "boots",
    "Amulet": "amulet",
    "Belt": "belt",
    "Ring 1": "leftRing",
    "Ring 2": "rightRing",
    "Ring 3": "extraRing",
    "Flask 1": "flask1",
    "Flask 2": "flask2",
    "Charm 1": "charm1",
    "Charm 2": "charm2",
    "Charm 3": "charm3",
}
# For ratings and upgrade suggestions, which work on whichever weapon set is active in PoB2
POB_TO_PAPERDOLL_ALL_SETS = {
    **_POB_TO_PAPERDOLL,
    "Weapon 1 Swap": "mainHandSwap",
    "Weapon 2 Swap": "offHandSwap",
    "Weapon 1 Set 3": "mainHandSet3",
    "Weapon 2 Set 3": "offHandSet3",
}
_CHARACTER_DPS_THRESHOLD_PCT = 2.0
# Weapon DPS and character DPS pointing in opposite directions by at least this much get a note
_DPS_DISAGREE_MIN_PCT = 5.0
_DPS_DISAGREE_GAP_PCT = 30.0


class SlotOverrideError(ValueError):
    """The requested slot is one this item cannot go into."""

# Why a comparison carries no PoB2 character result. The overlay card shows ``message`` under the
# weapon block; ``code`` is the machine-readable part.
CHARACTER_UNAVAILABLE_MESSAGES: dict[str, str] = {
    "pob2_not_installed": "Path of Building 2 was not found on this PC, so character DPS cannot be calculated.",
    "luajit_not_installed": (
        "Path of Building 2 was found, but LuaJIT (libluajit-5.1) is not installed on this system. "
        "Install libluajit-5.1 (e.g. apt install libluajit-5.1-2, pacman -S luajit, or dnf install luajit) "
        "to calculate character DPS."
    ),
    "no_build": "No build is loaded in this session, so there is no character to calculate.",
    "not_pob2_build": (
        "This session's build is not a PoB2 build (for example a Mobalytics guide), so PoB2 cannot "
        "calculate character DPS. Import your character from PoB2 to see it."
    ),
    "no_pob2_snapshot": (
        "This session has no PoB2 snapshot. Import the build from PoB2 again or press Refresh PoB2 "
        "to see character DPS."
    ),
    "pob2_build_unreadable": "PoB2 could not load this session's build.",
    "pob2_item_unreadable": "PoB2 could not read this item.",
    "pob2_slot_mismatch": "PoB2 found no matching slot for this item in this build.",
    "engine_paused": "The PoB2 engine is paused after repeated failures.",
    "translation_failed": "The item could not be translated to English for PoB2.",
}


def character_unavailable(
    code: str, detail: str | None = None, retry_in_s: float | None = None, message: str | None = None
) -> dict[str, Any]:
    """Build the ``character_unavailable`` entry of a comparison (see CHARACTER_UNAVAILABLE_MESSAGES)."""
    text = message or CHARACTER_UNAVAILABLE_MESSAGES.get(code, "Character DPS is not available.")
    out: dict[str, Any] = {"code": code, "message": text}
    if retry_in_s is not None:
        minutes = max(1, int((float(retry_in_s) + 59) // 60))
        out["retry_in_s"] = int(retry_in_s)
        out["message"] = (
            f"The PoB2 engine is paused for about {minutes} more minute{'s' if minutes != 1 else ''} "
            "after repeated failures."
        )
    detail = (detail or "").strip()
    if detail and detail.rstrip(".") not in out["message"]:
        out["detail"] = detail[:300]
    return out


# Weapon set -> (suffix of the build's slot ids, suffix of PoB2's slot names)
_WEAPON_SET_SUFFIXES = {2: ("Swap", " Swap"), 3: ("Set3", " Set 3")}
_WEAPON_SLOTS = ("mainHand", "offHand")


def active_weapon_slot(variant: dict[str, Any], slot: str, pob_slot: str) -> tuple[str, str]:
    """Where a hand slot really is: ``(slot id in the build, PoB2 slot name)`` in the active weapon set."""
    suffixes = _WEAPON_SET_SUFFIXES.get(variant.get("weapon_set") or 1)
    if not suffixes or slot not in _WEAPON_SLOTS:
        return slot, pob_slot
    return slot + suffixes[0], pob_slot + suffixes[1]


def items_in_use(variant: dict[str, Any]) -> list[dict[str, Any]]:
    """The equipped items with the weapons of the set PoB2 calculates with as mainHand / offHand."""
    items = list(variant.get("items") or [])
    suffixes = _WEAPON_SET_SUFFIXES.get(variant.get("weapon_set") or 1)
    if not suffixes:
        return items
    hands = {slot + suffixes[0]: slot for slot in _WEAPON_SLOTS}
    weapons = [
        {**it, "slot": hands[it["slot"]]} for it in variant.get("swap_items") or [] if it.get("slot") in hands
    ]
    return weapons + [it for it in items if it.get("slot") not in _WEAPON_SLOTS]


def _paperdoll_slot_in_use(pob_slot: Any) -> str | None:
    """The paperdoll slot of a PoB2 slot. The engine only offers weapon slots of the active set."""
    return _POB_TO_PAPERDOLL.get(re.sub(r"^(Weapon \d)(?: Swap| Set 3)$", r"\1", str(pob_slot)))


# The attribute lines under "Requirements:" of a copied item, which PoB2 reports as unread mods
_REQUIREMENT_LINE_RE = re.compile(r"^(?:Str|Dex|Int|Level): \d+\b")


# A smaller gap than this between the DPS with and without Barrage is not worth a second number
BARRAGE_MIN_SHARE = 0.02


def barrage_matters(dps: float | None, without: float | None) -> bool:
    """Whether ``without`` (the DPS with Barrage off) is a real number clearly below ``dps``."""
    return bool(dps and without and without < dps * (1 - BARRAGE_MIN_SHARE))


def character_impact_from_pob(
    pob_calc: dict[str, Any] | None, matched_slot: str | None
) -> dict[str, Any] | None:
    """Turn a PoB2 engine result into before/after character stats for the matched paperdoll slot.

    None when PoB2 has no result for exactly that slot: numbers for an unrelated slot (the item
    swapped in somewhere else) would be shown as if they were this comparison.
    """
    if not pob_calc or not pob_calc.get("ok"):
        return None
    slots = pob_calc.get("slots") or []
    chosen = next(
        (s for s in slots if matched_slot and _paperdoll_slot_in_use(s.get("slot")) == matched_slot),
        None,
    )
    if chosen is None:
        return None
    base = pob_calc.get("base") or {}
    after = chosen.get("stats") or {}
    dps_stat = str(pob_calc.get("dps_stat") or "CombinedDPS")

    def _num(stats: dict[str, Any], key: str) -> float | None:
        v = stats.get(key)
        return float(v) if isinstance(v, (int, float)) else None

    dps_before = _num(base, dps_stat)
    dps_after = _num(after, dps_stat)
    if dps_before is None or dps_after is None:
        dps_before, dps_after = _num(base, "TotalDPS"), _num(after, "TotalDPS")
    impact: dict[str, Any] = {
        "source": "PoB2",
        "pob_slot": chosen.get("slot"),
        "slot": matched_slot,
        "dps_stat": dps_stat,
        "dps_label": {"FullDPS": "Full DPS", "MinionDPS": "Minion DPS"}.get(dps_stat, "Combined DPS"),
        "dps_before": round(dps_before, 1) if dps_before is not None else None,
        "dps_after": round(dps_after, 1) if dps_after is not None else None,
        "dps_pct": None,
        # Mod lines PoB2 could not read: they are left out of the numbers above
        "unsupported": [str(x) for x in (pob_calc.get("unsupported") or []) if x and not _REQUIREMENT_LINE_RE.match(str(x))],
    }
    if dps_before and dps_after is not None and dps_before > 0:
        impact["dps_pct"] = round((dps_after - dps_before) / dps_before * 100.0, 1)
    # PoB2's DPS counts Barrage on every shot; these are the shots it does not empower
    off = pob_calc.get("without_barrage") or {}
    off_before, off_after = off.get("before"), (off.get("after") or {}).get(chosen.get("slot"))
    if off_after is not None and (barrage_matters(dps_before, off_before) or barrage_matters(dps_after, off_after)):
        impact["dps_before_without_barrage"] = round(float(off_before or 0), 1)
        impact["dps_after_without_barrage"] = round(float(off_after), 1)

    for key, label in (("Life", "life"), ("EnergyShield", "energy_shield"), ("TotalEHP", "ehp")):
        b, a = _num(base, key), _num(after, key)
        if b is not None and a is not None:
            impact[f"{label}_before"] = round(b, 1)
            impact[f"{label}_after"] = round(a, 1)
    res: dict[str, dict[str, float]] = {}
    for key, label in (("FireResist", "fire"), ("ColdResist", "cold"), ("LightningResist", "lightning"), ("ChaosResist", "chaos")):
        b, a = _num(base, key), _num(after, key)
        if b is not None and a is not None and b != a:
            res[label] = {"before": b, "after": a}
    impact["resistances"] = res
    # Uncapped totals: what the swap really adds or removes, also above the 75% cap
    totals: dict[str, dict[str, float]] = {}
    ele_delta = 0.0
    have_totals = True
    for key, label in (("FireResistTotal", "fire"), ("ColdResistTotal", "cold"), ("LightningResistTotal", "lightning"), ("ChaosResistTotal", "chaos")):
        b, a = _num(base, key), _num(after, key)
        if b is None or a is None:
            have_totals = have_totals and label == "chaos"
            continue
        if b != a:
            totals[label] = {"before": b, "after": a}
        if label != "chaos":
            ele_delta += a - b
    if have_totals:
        impact["resistance_totals"] = totals
        impact["ele_res_delta"] = int(round(ele_delta))
    if "life_before" in impact:
        impact["life_delta"] = int(round(impact["life_after"] - impact["life_before"]))
    return impact


def apply_english_metrics(item: dict[str, Any], english_text: str) -> None:
    """Populate a parsed non-English item's structural fields and metrics from its English text."""
    english_item = (parse_poe2_items(english_text) or [parse_single_item(english_text)])[0]
    if "error" in english_item:
        return
    if not item.get("name") and english_item.get("name"):
        item["name"] = english_item["name"]
    for key in ("item_class", "rarity", "base_type", "item_level", "quality", "sockets", "empty_sockets"):
        val = english_item.get(key)
        if val is not None and (key != "quality" or val != 0):
            item[key] = val
    for key in ("properties", "dps", "defences", "resistances", "highlights", "rune_mods"):
        if english_item.get(key):
            item[key] = english_item[key]
        elif key in ("resistances", "highlights"):
            item.pop(key, None)


def compare_item_against_build(
    raw_text: str,
    loaded_build: dict[str, Any] | None = None,
    slot_override: str | None = None,
    pob_calc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse a PoE 2 Ctrl+C item and compare it deterministically against the equipped slot in loaded_build.

    ``pob_calc`` is the optional result of equipping the item in the user's own PoB2
    (see ``app.pob_engine``); when present the verdict follows PoB2's character DPS.
    """
    if not looks_like_item_copy(raw_text):
        raise ValueError(NOT_AN_ITEM_MESSAGE)
    parsed_list = parse_poe2_items(raw_text)
    if not parsed_list:
        single = parse_single_item(raw_text)
        if "error" in single:
            raise ValueError(NOT_AN_ITEM_MESSAGE)
        candidate = single
    else:
        candidate = parsed_list[0]

    # A non-English copy: read life / resistance mods from its English text, so the same item
    # gives the same numbers in every client language.
    english = english_text_for_metrics(raw_text) if len(parsed_list) <= 1 else None
    if english:
        apply_english_metrics(candidate, english)

    candidate_slots = infer_candidate_slots(candidate)
    slot_override = normalise_slot(slot_override) or slot_override
    if slot_override and candidate_slots:
        allowed = set(candidate_slots)
        if "leftRing" in allowed:
            allowed.add("extraRing")
        if slot_override not in allowed:
            fits = ", ".join(SLOT_LABELS.get(s, s) for s in candidate_slots)
            raise SlotOverrideError(
                f"This item cannot go in {SLOT_LABELS.get(slot_override, slot_override)} (it fits: {fits})."
            )
    build_items: list[dict[str, Any]] = []
    if loaded_build and loaded_build.get("variants"):
        build_items = items_in_use(loaded_build["variants"][0] or {})

    items_by_slot = {
        str(it.get("slot")): it for it in build_items if it.get("slot")
    }

    # Allow user to toggle between matching slots (e.g., Left Ring vs Right Ring)
    available_slots = [s for s in candidate_slots if s in items_by_slot]
    matched_slot: str | None = None
    if slot_override and slot_override in items_by_slot:
        matched_slot = slot_override
    elif available_slots:
        matched_slot = available_slots[0]
    elif candidate_slots:
        matched_slot = candidate_slots[0]

    equipped = items_by_slot.get(matched_slot) if matched_slot else None
    if not equipped:
        return {
            "verdict": "inspect",
            "matched_slot": matched_slot,
            "matched_slot_label": SLOT_LABELS.get(matched_slot or "", matched_slot or "Unmatched"),
            "available_slots": [
                {"slot": s, "label": SLOT_LABELS.get(s, s)} for s in available_slots
            ],
            "candidate": candidate,
            "equipped": None,
            "deltas": {},
            "resistance_impact": [],
            "warnings": [],
            "summary": (
                f"Parsed {candidate.get('name') or candidate.get('base_type') or 'Item'} "
                "(no equipped item in this slot to compare)."
            ),
        }

    eq_metrics = _extract_metrics_from_equipped(equipped)
    cand_dps = candidate.get("dps") or {}
    eq_dps = eq_metrics.get("dps") or {}

    deltas: dict[str, Any] = {}

    # 1. Weapon DPS delta
    cand_total = cand_dps.get("total_dps")
    eq_total = eq_dps.get("total_dps")
    if cand_total is not None and eq_total is not None and eq_total > 0:
        diff = round(cand_total - eq_total, 2)
        pct = round(((cand_total - eq_total) / eq_total) * 100.0, 1)
        deltas["dps"] = {
            "candidate_total": cand_total,
            "equipped_total": eq_total,
            "diff": diff,
            "pct": pct,
            "pdps_diff": round(
                (cand_dps.get("physical_dps") or 0.0) - (eq_dps.get("physical_dps") or 0.0),
                2,
            ),
            "edps_diff": round(
                (cand_dps.get("elemental_dps") or 0.0) - (eq_dps.get("elemental_dps") or 0.0),
                2,
            ),
            "cdps_diff": round(
                (cand_dps.get("chaos_dps") or 0.0) - (eq_dps.get("chaos_dps") or 0.0),
                2,
            ),
        }

    # 2. Defences delta
    cand_def = candidate.get("defences") or {}
    eq_def = eq_metrics.get("defences") or {}
    def_deltas: dict[str, float] = {}
    for key in ("armour", "evasion_rating", "energy_shield", "block_chance", "spirit"):
        c_val = cand_def.get(key)
        e_val = eq_def.get(key)
        if c_val is not None or e_val is not None:
            diff = round(float(c_val or 0.0) - float(e_val or 0.0), 1)
            if diff != 0:
                def_deltas[key] = diff
    if def_deltas:
        deltas["defences"] = def_deltas

    # 3. Resistance deltas
    cand_res = candidate.get("resistances") or {}
    eq_res = eq_metrics.get("resistances") or {}
    res_deltas: dict[str, int] = {}
    for elem in ("fire", "cold", "lightning", "chaos", "total_elemental_res"):
        diff = int(cand_res.get(elem, 0)) - int(eq_res.get(elem, 0))
        if diff != 0:
            res_deltas[elem] = diff
    if res_deltas:
        deltas["resistances"] = res_deltas

    # 4. Highlights deltas (Life, ES, Mana, Spirit, Movement Speed)
    cand_hi = candidate.get("highlights") or {}
    eq_hi = eq_metrics.get("highlights") or {}
    hi_deltas: dict[str, int] = {}
    for key in ("max_life", "max_es", "max_mana", "spirit", "movement_speed"):
        diff = int(cand_hi.get(key, 0)) - int(eq_hi.get(key, 0))
        if diff != 0:
            hi_deltas[key] = diff
    if hi_deltas:
        deltas["highlights"] = hi_deltas

    # 5. Live PoB2 resistance cap impact
    pob_res = ((loaded_build or {}).get("pob_stats") or {}).get("resistances")
    res_impact, warnings = _compute_resistance_impact(res_deltas, pob_res)

    # 6. Character impact from the user's own PoB2 (exact, when available)
    character = character_impact_from_pob(pob_calc, matched_slot)
    character_missing: dict[str, Any] | None = None
    if character:
        deltas["character"] = character
    elif pob_calc and pob_calc.get("ok"):
        offered = [str(s.get("slot")) for s in (pob_calc.get("slots") or []) if s.get("slot")]
        wanted = SLOT_LABELS.get(matched_slot or "", matched_slot or "this")
        character_missing = character_unavailable(
            "pob2_slot_mismatch",
            message=(
                f"PoB2 has no {wanted} slot for this item in this build"
                + (f" (it fits: {', '.join(offered)})" if offered else "")
                + ", so no character DPS is shown."
            ),
        )

    # 7. Verdict heuristic (transparent, deterministic)
    verdict = "sidegrade"
    summary_parts: list[str] = []

    char_pct = character.get("dps_pct") if character else None
    if char_pct is not None:
        sign = "+" if char_pct > 0 else ""
        summary_parts.append(f"{sign}{char_pct}% Character DPS (PoB2)")
        if character.get("dps_after") == 0 and (character.get("dps_before") or 0) > 0:
            warnings.insert(0, "Your main skill cannot use this item (PoB2: 0 DPS).")
    if "dps" in deltas:
        pct = deltas["dps"]["pct"]
        summary_parts.append(f"{'+' if pct > 0 else ''}{pct}% Weapon DPS")
        if (
            char_pct is not None
            and character.get("dps_after") != 0
            and pct * char_pct < 0
            and min(abs(pct), abs(char_pct)) >= _DPS_DISAGREE_MIN_PCT
            and abs(pct - char_pct) >= _DPS_DISAGREE_GAP_PCT
        ):
            warnings.append(
                f"Weapon DPS ({'+' if pct > 0 else ''}{pct}%) and character DPS "
                f"({'+' if char_pct > 0 else ''}{char_pct}%) disagree: PoB2 recalculates the weapon from its "
                "base type and mods, not from the damage in the item's header."
            )

    # Life and resistances as PoB2 calculates them for this character (Bonded rune stats, % life,
    # attributes...); the figures parsed from the mod lines are only the fallback.
    life_delta = hi_deltas.get("max_life", 0)
    ele_res_delta = res_deltas.get("total_elemental_res", 0)
    if character:
        if character.get("life_delta") is not None:
            life_delta = character["life_delta"]
        if character.get("ele_res_delta") is not None:
            ele_res_delta = character["ele_res_delta"]

    if char_pct is not None and abs(char_pct) >= _CHARACTER_DPS_THRESHOLD_PCT:
        verdict = "upgrade" if char_pct > 0 else "downgrade"
    elif "dps" in deltas and char_pct is None:
        pct = deltas["dps"]["pct"]
        if pct >= 3.0:
            verdict = "upgrade"
        elif pct <= -3.0:
            verdict = "downgrade"
    else:
        score = 0
        if life_delta >= 20:
            score += 1
        elif life_delta <= -20:
            score -= 1
        if ele_res_delta >= 15:
            score += 1
        elif ele_res_delta <= -15:
            score -= 1
        if hi_deltas.get("movement_speed", 0) >= 5:
            score += 1
        elif hi_deltas.get("movement_speed", 0) <= -5:
            score -= 1
        if sum(def_deltas.values()) >= 40:
            score += 1
        elif sum(def_deltas.values()) <= -40:
            score -= 1
        if score >= 1 and not warnings:
            verdict = "upgrade"
        elif score <= -1 or (warnings and score <= 0):
            verdict = "downgrade"

    if life_delta:
        summary_parts.append(f"{'+' if life_delta > 0 else ''}{life_delta} Life")
    if ele_res_delta:
        summary_parts.append(f"{'+' if ele_res_delta > 0 else ''}{ele_res_delta}% Ele Res")
    if hi_deltas.get("movement_speed"):
        v = hi_deltas["movement_speed"]
        summary_parts.append(f"{'+' if v > 0 else ''}{v}% Move Speed")
    if warnings:
        summary_parts.append(warnings[0])

    slot_label = SLOT_LABELS.get(matched_slot or "", matched_slot or "Equipped")
    summary = (
        f"vs. {slot_label} ({equipped.get('name')}): " + " · ".join(summary_parts)
        if summary_parts
        else f"Compared against {slot_label} ({equipped.get('name')})."
    )

    return {
        "verdict": verdict,
        "matched_slot": matched_slot,
        "matched_slot_label": slot_label,
        "available_slots": [
            {"slot": s, "label": SLOT_LABELS.get(s, s)} for s in available_slots
        ],
        "candidate": candidate,
        "equipped": {
            "slot": matched_slot,
            "name": equipped.get("name"),
            "rarity": equipped.get("rarity"),
            "item_class": equipped.get("item_class"),
            "icon_url": equipped.get("icon_url") or "",
            "stats": equipped.get("stats") or [],
            "modifiers": equipped.get("modifiers") or [],
            "sockets": equipped.get("sockets"),
            "runes": equipped.get("runes") or [],
            "rune_mods": equipped.get("rune_mods") or [],
            "metrics": eq_metrics,
        },
        "deltas": deltas,
        "resistance_impact": res_impact,
        "warnings": warnings,
        "summary": summary,
        **({"character_unavailable": character_missing} if character_missing else {}),
    }
