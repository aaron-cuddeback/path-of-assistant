from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache

from app._item_compare_helpers import (
    HIGHLIGHT_KEYS,
    RES_KEYS,
    CharacterUnavailable,
    EquippedItemEntry,
    VerdictInputs,
    append_stat_summary,
    as_dict_list,
    as_float,
    as_str_dict,
    build_equipped_summary,
    collect_dps_summary,
    compute_defences_delta,
    compute_dps_delta,
    compute_int_deltas,
    compute_resistance_impact,
    decide_verdict,
    extract_metrics_from_equipped,
    is_equipped_entry,
    is_obj_dict,
    is_obj_list,
    is_str_obj_dict,
    resolve_char_vitals,
)
from app.item_parser import (
    NOT_AN_ITEM_MESSAGE,
    ParsedItem,
    looks_like_item_copy,
    parse_poe2_items,
    parse_single_item,
)
from app.item_text_table import available_languages, load_table
from app.item_translate import english_text_for_metrics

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

_BASE_KEYWORD_SLOTS: tuple[tuple[tuple[str, ...], list[str]], ...] = (
    (("bow", "crossbow", "quarterstaff", "staff", "wand", "sceptre", "mace", "sword", "axe", "spear", "flail", "yay", "arbalet", "asa", "değnek", "kılıç", "balta", "gürz", "mızrak"), ["mainHand"]),
    (("quiver", "shield", "focus", "buckler", "okluk", "kalkan", "odak"), ["offHand"]),
    (("helm", "hood", "circlet", "mask", "crown", "cap", "tiara", "miğfer", "kask", "başlık"), ["helmet"]),
    (("armour", "robe", "vest", "plate", "coat", "brigandine", "tunic", "jacket", "raiment", "garb", "zırh", "cübbe"), ["body"]),
    (("gloves", "gauntlets", "mitts", "wraps", "bracers", "eldiven", "kolluk"), ["gloves"]),
    (("boots", "greaves", "slippers", "shoes", "sandals", "çizme", "bot"), ["boots"]),
    (("amulet", "muska", "kolye"), ["amulet"]),
    (("belt", "sash", "kemer", "kuşak"), ["belt"]),
    (("ring", "yüzük"), ["leftRing", "rightRing"]),
    (("charm", "tılsım"), ["charm1", "charm2", "charm3"]),
    (("flask", "şişe"), ["flask1", "flask2"]),
)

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

# Weapon set -> (suffix of the build's slot ids, suffix of PoB2's slot names)
_WEAPON_SET_SUFFIXES = {2: ("Swap", " Swap"), 3: ("Set3", " Set 3")}
_WEAPON_SLOTS = ("mainHand", "offHand")
# The attribute lines under "Requirements:" of a copied item, which PoB2 reports as unread mods
_REQUIREMENT_LINE_RE = re.compile(r"^(?:Str|Dex|Int|Level): \d+\b")
# A smaller gap than this between the DPS with and without Barrage is not worth a second number
BARRAGE_MIN_SHARE = 0.02
_DPS_LABELS = {"FullDPS": "Full DPS", "MinionDPS": "Minion DPS"}
_VITAL_SPECS = (("Life", "life"), ("EnergyShield", "energy_shield"), ("TotalEHP", "ehp"))
_RES_KEY_SPECS = (
    ("FireResist", "fire"),
    ("ColdResist", "cold"),
    ("LightningResist", "lightning"),
    ("ChaosResist", "chaos"),
)
_RES_TOTAL_SPECS = (
    ("FireResistTotal", "fire"),
    ("ColdResistTotal", "cold"),
    ("LightningResistTotal", "lightning"),
    ("ChaosResistTotal", "chaos"),
)
_ENGLISH_SCALAR_KEYS = ("item_class", "rarity", "base_type", "item_level", "quality", "sockets", "empty_sockets")
_ENGLISH_DICT_KEYS = ("properties", "dps", "defences", "resistances", "highlights", "rune_mods")


class SlotOverrideError(ValueError):
    """The requested slot is one this item cannot go into."""


def normalise_slot(slot: str | None) -> str | None:
    """The paperdoll slot key for any spelling of a slot: 'rightRing', 'Ring 2', 'Right Ring', 'right'.

    None when the text names no equipment slot. Compare and equip both go through this.
    """
    return _SLOT_BY_NAME.get(" ".join((slot or "").split()).lower())


def _merge_item_classes(class_map: dict[str, str], target: dict[str, str]) -> None:
    for local, english in class_map.items():
        if english:
            target.setdefault(local, english.lower())


@lru_cache(maxsize=4)
def _english_item_class_map(languages: tuple[str, ...]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    tables = tuple(map(load_table, languages))
    for table in tables:
        if table is not None:
            _merge_item_classes(table.item_classes, mapping)
    return mapping


def _slots_from_base_type(base: str) -> list[str]:
    for keywords, slots in _BASE_KEYWORD_SLOTS:
        if any(k in base for k in keywords):
            return list(slots)
    return []


def infer_candidate_slots(item: Mapping[str, object]) -> list[str]:
    """Determine which equipped PoB2 slot(s) a parsed Ctrl+C item corresponds to."""
    raw_class = str(item.get("item_class") or "").strip().lower()
    # The game's own name of the class first ('Ayakkabı' -> 'Boots', 'Casco' -> 'Helmet'): every
    # client language with a game text table is tried, so the slot matches the equipped build item
    class_map = _english_item_class_map(tuple(available_languages()))
    raw_class = class_map.get(raw_class, raw_class)
    if raw_class in WEAPON_CLASSES:
        return ["mainHand"]
    if raw_class in OFFHAND_CLASSES:
        return ["offHand"]
    if raw_class in SLOT_CLASS_MAP:
        return list(SLOT_CLASS_MAP[raw_class])
    # Fallback: infer from base_type when Item Class header was omitted or unknown locale
    base = str(item.get("base_type") or item.get("name") or "").lower()
    return _slots_from_base_type(base)


def _extract_metrics_from_equipped(equipped: Mapping[str, object]) -> dict[str, object]:
    """Normalize an equipped PoB2 / Mobalytics item into comparable dps/defences/resistances/highlights."""
    return extract_metrics_from_equipped(equipped)


def _compute_resistance_impact(
    res_deltas: Mapping[str, int],
    pob_resistances: object,
) -> tuple[list[dict[str, object]], list[str]]:
    """Project live PoB2 resistance caps after swapping the candidate item."""
    return compute_resistance_impact(res_deltas, pob_resistances)


def character_unavailable(
    code: str,
    detail: str | None = None,
    retry_in_s: float | None = None,
    message: str | None = None,
) -> CharacterUnavailable:
    """Build the ``character_unavailable`` entry of a comparison (see CHARACTER_UNAVAILABLE_MESSAGES)."""
    text = message or CHARACTER_UNAVAILABLE_MESSAGES.get(code, "Character DPS is not available.")
    out: CharacterUnavailable = {"code": code, "message": text}
    if retry_in_s is not None:
        minutes = max(1, int((float(retry_in_s) + 59) // 60))
        out["retry_in_s"] = int(retry_in_s)
        plural = "s" if minutes != 1 else ""
        text = f"The PoB2 engine is paused for about {minutes} more minute{plural} after repeated failures."
        out["message"] = text
    cleaned = (detail or "").strip()
    if cleaned and cleaned.rstrip(".") not in text:
        out["detail"] = cleaned[:300]
    return out


def active_weapon_slot(variant: Mapping[str, object], slot: str, pob_slot: str) -> tuple[str, str]:
    """Where a hand slot really is: ``(slot id in the build, PoB2 slot name)`` in the active weapon set."""
    raw_set = variant.get("weapon_set")
    set_id = raw_set if isinstance(raw_set, int) and not isinstance(raw_set, bool) else 1
    suffixes = _WEAPON_SET_SUFFIXES.get(set_id)
    if not suffixes or slot not in _WEAPON_SLOTS:
        return slot, pob_slot
    return slot + suffixes[0], pob_slot + suffixes[1]


def _swap_weapons_for_set(
    variant: Mapping[str, object], suffixes: tuple[str, str]
) -> list[EquippedItemEntry]:
    hands = {slot + suffixes[0]: slot for slot in _WEAPON_SLOTS}
    out: list[EquippedItemEntry] = []
    for item in as_dict_list(variant.get("swap_items")):
        slot = item.get("slot")
        if isinstance(slot, str) and slot in hands:
            swapped = {**item, "slot": hands[slot]}
            if is_equipped_entry(swapped):
                out.append(swapped)
    return out


def items_in_use(variant: Mapping[str, object]) -> list[EquippedItemEntry]:
    """The equipped items with the weapons of the set PoB2 calculates with as mainHand / offHand."""
    items = [it for it in as_dict_list(variant.get("items")) if is_equipped_entry(it)]
    raw_set = variant.get("weapon_set")
    set_id = raw_set if isinstance(raw_set, int) and not isinstance(raw_set, bool) else 1
    suffixes = _WEAPON_SET_SUFFIXES.get(set_id)
    if not suffixes:
        return items
    weapons = _swap_weapons_for_set(variant, suffixes)
    return weapons + [it for it in items if it.get("slot") not in _WEAPON_SLOTS]


def _paperdoll_slot_in_use(pob_slot: object) -> str | None:
    """The paperdoll slot of a PoB2 slot. The engine only offers weapon slots of the active set."""
    return _POB_TO_PAPERDOLL.get(re.sub(r"^(Weapon \d)(?: Swap| Set 3)$", r"\1", str(pob_slot)))


def barrage_matters(dps: float | None, without: float | None) -> bool:
    """Whether ``without`` (the DPS with Barrage off) is a real number clearly below ``dps``."""
    return bool(dps and without and without < dps * (1 - BARRAGE_MIN_SHARE))


def _find_matching_pob_slot(
    pob_calc: Mapping[str, object], matched_slot: str | None
) -> dict[str, object] | None:
    if not matched_slot:
        return None
    for slot_entry in as_dict_list(pob_calc.get("slots")):
        if _paperdoll_slot_in_use(slot_entry.get("slot")) == matched_slot:
            return slot_entry
    return None


def _resolve_pob_dps_pair(
    base: Mapping[str, object], after: Mapping[str, object], dps_stat: str
) -> tuple[float | None, float | None]:
    before = as_float(base.get(dps_stat))
    after_val = as_float(after.get(dps_stat))
    if before is None or after_val is None:
        return as_float(base.get("TotalDPS")), as_float(after.get("TotalDPS"))
    return before, after_val


def _attach_barrage_stats(
    impact: dict[str, object],
    pob_calc: Mapping[str, object],
    slot_name: object,
    dps_pair: tuple[float | None, float | None],
) -> None:
    # PoB2's DPS counts Barrage on every shot; these are the shots it does not empower
    off = as_str_dict(pob_calc.get("without_barrage"))
    off_before = as_float(off.get("before"))
    off_after_map = as_str_dict(off.get("after"))
    off_after = as_float(off_after_map.get(str(slot_name))) if slot_name is not None else None
    if off_after is None:
        return
    if barrage_matters(dps_pair[0], off_before) or barrage_matters(dps_pair[1], off_after):
        impact["dps_before_without_barrage"] = round(off_before or 0.0, 1)
        impact["dps_after_without_barrage"] = round(off_after, 1)


def _attach_vitals_and_res(
    impact: dict[str, object], base: Mapping[str, object], after: Mapping[str, object]
) -> None:
    for key, label in _VITAL_SPECS:
        b, a = as_float(base.get(key)), as_float(after.get(key))
        if b is not None and a is not None:
            impact[f"{label}_before"] = round(b, 1)
            impact[f"{label}_after"] = round(a, 1)
    res: dict[str, dict[str, float]] = {}
    for key, label in _RES_KEY_SPECS:
        b, a = as_float(base.get(key)), as_float(after.get(key))
        if b is not None and a is not None and b != a:
            res[label] = {"before": b, "after": a}
    impact["resistances"] = res


def _step_res_total(
    spec: tuple[str, str],
    base: Mapping[str, object],
    after: Mapping[str, object],
    totals: dict[str, dict[str, float]],
) -> tuple[bool, float]:
    key, label = spec
    b, a = as_float(base.get(key)), as_float(after.get(key))
    if b is None or a is None:
        return label == "chaos", 0.0
    if b != a:
        totals[label] = {"before": b, "after": a}
    return True, (0.0 if label == "chaos" else a - b)


def _attach_life_delta(impact: dict[str, object]) -> None:
    life_before = as_float(impact.get("life_before"))
    life_after = as_float(impact.get("life_after"))
    if life_before is not None and life_after is not None:
        impact["life_delta"] = int(round(life_after - life_before))


def _attach_res_totals_and_life_delta(
    impact: dict[str, object], base: Mapping[str, object], after: Mapping[str, object]
) -> None:
    # Uncapped totals: what the swap really adds or removes, also above the 75% cap
    totals: dict[str, dict[str, float]] = {}
    ele_delta = 0.0
    have_totals = True
    for spec in _RES_TOTAL_SPECS:
        ok, delta = _step_res_total(spec, base, after, totals)
        have_totals = have_totals and ok
        ele_delta += delta
    if have_totals:
        impact["resistance_totals"] = totals
        impact["ele_res_delta"] = int(round(ele_delta))
    _attach_life_delta(impact)


def _filter_unsupported(raw_unsupported: object) -> list[str]:
    if not is_obj_list(raw_unsupported):
        return []
    return [str(x) for x in raw_unsupported if x and not _REQUIREMENT_LINE_RE.match(str(x))]


def _compute_dps_pct(dps_before: float | None, dps_after: float | None) -> float | None:
    if dps_before is None or dps_after is None or dps_before <= 0:
        return None
    return round((dps_after - dps_before) / dps_before * 100.0, 1)


def _round_opt(val: float | None) -> float | None:
    return round(val, 1) if val is not None else None


def character_impact_from_pob(
    pob_calc: Mapping[str, object] | None, matched_slot: str | None
) -> dict[str, object] | None:
    """Turn a PoB2 engine result into before/after character stats for the matched paperdoll slot.

    None when PoB2 has no result for exactly that slot: numbers for an unrelated slot (the item
    swapped in somewhere else) would be shown as if they were this comparison.
    """
    if not pob_calc or not pob_calc.get("ok"):
        return None
    chosen = _find_matching_pob_slot(pob_calc, matched_slot)
    if chosen is None:
        return None
    base, after = as_str_dict(pob_calc.get("base")), as_str_dict(chosen.get("stats"))
    dps_stat = str(pob_calc.get("dps_stat") or "CombinedDPS")
    dps_before, dps_after = _resolve_pob_dps_pair(base, after, dps_stat)
    impact: dict[str, object] = {
        "source": "PoB2",
        "pob_slot": chosen.get("slot"),
        "slot": matched_slot,
        "dps_stat": dps_stat,
        "dps_label": _DPS_LABELS.get(dps_stat, "Combined DPS"),
        "dps_before": _round_opt(dps_before),
        "dps_after": _round_opt(dps_after),
        "dps_pct": _compute_dps_pct(dps_before, dps_after),
        # Mod lines PoB2 could not read: they are left out of the numbers above
        "unsupported": _filter_unsupported(pob_calc.get("unsupported")),
    }
    _attach_barrage_stats(impact, pob_calc, chosen.get("slot"), (dps_before, dps_after))
    _attach_vitals_and_res(impact, base, after)
    _attach_res_totals_and_life_delta(impact, base, after)
    return impact


def _copy_english_scalars(item: dict[str, object], english_item: Mapping[str, object]) -> None:
    for key in _ENGLISH_SCALAR_KEYS:
        val = english_item.get(key)
        if val is None or (key == "quality" and val == 0):
            continue
        item[key] = val


def _copy_english_dicts(item: dict[str, object], english_item: Mapping[str, object]) -> None:
    for key in _ENGLISH_DICT_KEYS:
        val = english_item.get(key)
        if val:
            item[key] = val
        elif key in ("resistances", "highlights"):
            item.pop(key, None)


def apply_english_metrics(item: dict[str, object], english_text: str) -> None:
    """Populate a parsed non-English item's structural fields and metrics from its English text."""
    english_item = (parse_poe2_items(english_text) or [parse_single_item(english_text)])[0]
    if "error" in english_item:
        return
    if not item.get("name") and english_item.get("name"):
        item["name"] = english_item["name"]
    _copy_english_scalars(item, english_item)
    _copy_english_dicts(item, english_item)


def _parse_candidate_item(raw_text: str) -> dict[str, object]:
    if not looks_like_item_copy(raw_text):
        raise ValueError(NOT_AN_ITEM_MESSAGE)
    parsed_list = parse_poe2_items(raw_text)
    if parsed_list:
        candidate = parsed_list[0]
    else:
        candidate = parse_single_item(raw_text)
        if "error" in candidate:
            raise ValueError(NOT_AN_ITEM_MESSAGE)
    # A non-English copy: read life / resistance mods from its English text, so the same item
    # gives the same numbers in every client language.
    english = english_text_for_metrics(raw_text) if len(parsed_list) <= 1 else None
    if english:
        apply_english_metrics(candidate, english)
    return candidate


def _validate_slot_override(slot_override: str | None, candidate_slots: list[str]) -> str | None:
    normalised = normalise_slot(slot_override) or slot_override
    if not normalised or not candidate_slots:
        return normalised
    allowed = set(candidate_slots)
    if "leftRing" in allowed:
        allowed.add("extraRing")
    if normalised not in allowed:
        fits = ", ".join(SLOT_LABELS.get(s, s) for s in candidate_slots)
        raise SlotOverrideError(
            f"This item cannot go in {SLOT_LABELS.get(normalised, normalised)} (it fits: {fits})."
        )
    return normalised


def _build_items_by_slot(loaded_build: Mapping[str, object] | None) -> dict[str, dict[str, object]]:
    if not loaded_build:
        return {}
    variants = as_dict_list(loaded_build.get("variants"))
    if not variants:
        return {}
    return {str(it["slot"]): it for it in items_in_use(variants[0]) if it.get("slot")}


def _pick_matched_slot(
    slot_override: str | None,
    candidate_slots: list[str],
    available_slots: list[str],
    items_by_slot: Mapping[str, dict[str, object]],
) -> str | None:
    if slot_override and slot_override in items_by_slot:
        return slot_override
    if available_slots:
        return available_slots[0]
    return candidate_slots[0] if candidate_slots else None


def _inspect_result(
    candidate: dict[str, object],
    matched_slot: str | None,
    available_slots: list[str],
) -> dict[str, object]:
    return {
        "verdict": "inspect",
        "matched_slot": matched_slot,
        "matched_slot_label": SLOT_LABELS.get(matched_slot or "", matched_slot or "Unmatched"),
        "available_slots": [{"slot": s, "label": SLOT_LABELS.get(s, s)} for s in available_slots],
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


def _slot_mismatch_unavailable(
    pob_calc: Mapping[str, object] | None,
    matched_slot: str | None,
) -> dict[str, object] | None:
    if not pob_calc or not pob_calc.get("ok"):
        return None
    offered = [str(s["slot"]) for s in as_dict_list(pob_calc.get("slots")) if s.get("slot")]
    wanted = SLOT_LABELS.get(matched_slot or "", matched_slot or "this")
    suffix = f" (it fits: {', '.join(offered)})" if offered else ""
    return character_unavailable(
        "pob2_slot_mismatch",
        message=f"PoB2 has no {wanted} slot for this item in this build{suffix}, so no character DPS is shown.",
    )


def _compute_all_deltas(
    candidate: Mapping[str, object],
    eq_metrics: Mapping[str, object],
) -> tuple[dict[str, object], dict[str, float], dict[str, int], dict[str, int]]:
    deltas: dict[str, object] = {}
    dps_delta = compute_dps_delta(as_str_dict(candidate.get("dps")), as_str_dict(eq_metrics.get("dps")))
    if dps_delta is not None:
        deltas["dps"] = dps_delta
    def_deltas = compute_defences_delta(as_str_dict(candidate.get("defences")), as_str_dict(eq_metrics.get("defences")))
    if def_deltas:
        deltas["defences"] = def_deltas
    res_deltas = compute_int_deltas(as_str_dict(candidate.get("resistances")), as_str_dict(eq_metrics.get("resistances")), RES_KEYS)
    if res_deltas:
        deltas["resistances"] = res_deltas
    hi_deltas = compute_int_deltas(as_str_dict(candidate.get("highlights")), as_str_dict(eq_metrics.get("highlights")), HIGHLIGHT_KEYS)
    if hi_deltas:
        deltas["highlights"] = hi_deltas
    return deltas, def_deltas, res_deltas, hi_deltas


def _pob_resistances(loaded_build: Mapping[str, object] | None) -> object:
    if not loaded_build:
        return None
    pob_stats = loaded_build.get("pob_stats")
    return pob_stats.get("resistances") if is_obj_dict(pob_stats) else None


def _build_verdict_and_summary(
    deltas: Mapping[str, object],
    character: Mapping[str, object] | None,
    slot_header: str,
    stats_ctx: tuple[dict[str, float], dict[str, int], dict[str, int], list[str]],
) -> tuple[str, str]:
    def_deltas, res_deltas, hi_deltas, warnings = stats_ctx
    dps_raw = deltas.get("dps")
    dps_delta = as_str_dict(dps_raw) if is_obj_dict(dps_raw) else None
    summary_parts = collect_dps_summary(dps_delta, character, warnings)
    life_delta, ele_res_delta = resolve_char_vitals(character, hi_deltas, res_deltas)
    ctx = VerdictInputs(
        char_pct=as_float(character.get("dps_pct")) if character else None,
        weapon_dps_pct=as_float(dps_delta.get("pct")) if dps_delta else None,
        life_delta=life_delta,
        ele_res_delta=ele_res_delta,
        move_delta=hi_deltas.get("movement_speed", 0),
        def_total=sum(def_deltas.values()),
        has_warnings=bool(warnings),
    )
    verdict = decide_verdict(ctx)
    append_stat_summary(summary_parts, ctx, warnings)
    summary = (
        f"vs. {slot_header}: " + " · ".join(summary_parts)
        if summary_parts
        else f"Compared against {slot_header}."
    )
    return verdict, summary


def _resolve_comparison_target(
    raw_text: str,
    loaded_build: Mapping[str, object] | None,
    slot_override: str | None,
) -> tuple[dict[str, object], str | None, list[str], dict[str, object] | None]:
    candidate = _parse_candidate_item(raw_text)
    candidate_slots = infer_candidate_slots(candidate)
    resolved_override = _validate_slot_override(slot_override, candidate_slots)
    items_by_slot = _build_items_by_slot(loaded_build)
    available_slots = [s for s in candidate_slots if s in items_by_slot]
    matched_slot = _pick_matched_slot(resolved_override, candidate_slots, available_slots, items_by_slot)
    equipped = items_by_slot.get(matched_slot) if matched_slot else None
    return candidate, matched_slot, available_slots, equipped


def _assemble_comparison(
    candidate: dict[str, object],
    equipped: dict[str, object],
    slot_info: tuple[str | None, list[str]],
    eval_ctx: tuple[Mapping[str, object] | None, Mapping[str, object] | None],
) -> dict[str, object]:
    matched_slot, available_slots = slot_info
    loaded_build, pob_calc = eval_ctx
    eq_metrics = _extract_metrics_from_equipped(equipped)
    deltas, def_deltas, res_deltas, hi_deltas = _compute_all_deltas(candidate, eq_metrics)
    res_impact, warnings = _compute_resistance_impact(res_deltas, _pob_resistances(loaded_build))
    character = character_impact_from_pob(pob_calc, matched_slot)
    character_missing = None if character else _slot_mismatch_unavailable(pob_calc, matched_slot)
    if character is not None:
        deltas["character"] = character
    slot_label = SLOT_LABELS.get(matched_slot or "", matched_slot or "Equipped")
    verdict, summary = _build_verdict_and_summary(
        deltas, character, f"{slot_label} ({equipped.get('name')})", (def_deltas, res_deltas, hi_deltas, warnings)
    )
    out: dict[str, object] = {
        "verdict": verdict,
        "matched_slot": matched_slot,
        "matched_slot_label": slot_label,
        "available_slots": [{"slot": s, "label": SLOT_LABELS.get(s, s)} for s in available_slots],
        "candidate": candidate,
        "equipped": build_equipped_summary(matched_slot, equipped, eq_metrics),
        "deltas": deltas,
        "resistance_impact": res_impact,
        "warnings": warnings,
        "summary": summary,
    }
    if character_missing:
        out["character_unavailable"] = character_missing
    return out


def compare_item_against_build(
    raw_text: str,
    loaded_build: Mapping[str, object] | None = None,
    slot_override: str | None = None,
    pob_calc: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Parse a PoE 2 Ctrl+C item and compare it deterministically against the equipped slot in loaded_build.

    ``pob_calc`` is the optional result of equipping the item in the user's own PoB2
    (see ``app.pob_engine``); when present the verdict follows PoB2's character DPS.
    """
    candidate, matched_slot, available_slots, equipped = _resolve_comparison_target(
        raw_text, loaded_build, slot_override
    )
    if equipped is None:
        return _inspect_result(candidate, matched_slot, available_slots)
    return _assemble_comparison(candidate, equipped, (matched_slot, available_slots), (loaded_build, pob_calc))
