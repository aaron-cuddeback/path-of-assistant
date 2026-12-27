"""Squire companion inventory parsing, ordering, socketed gems, and AI context formatting for PoE 2 Knight builds."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from typing import TypeGuard

from app.item_parser import NOT_AN_ITEM_MESSAGE, looks_like_item_copy, parse_single_item
from app.item_translate import english_text_for_metrics
from app.weapon_dps import load_weapon_bases

SQUIRE_SLOTS: tuple[tuple[str, str], ...] = (
    ("mainHand", "Main Hand"),
    ("offHand", "Off Hand"),
    ("helmet", "Helmet"),
    ("body", "Body Armour"),
    ("gloves", "Gloves"),
    ("boots", "Boots"),
)
SQUIRE_SLOT_LABELS: dict[str, str] = dict(SQUIRE_SLOTS)

MAX_SQUIRE_SKILLS = 5
_RUNE_TAG_RE = re.compile(r"\s*\((?:rune|r[uü]n)\)\s*$", re.IGNORECASE)
_ROMAN_TIER_RE = re.compile(r"\s+(?:I|II|III|IV|V)$")
_TWO_HAND_BASE_TYPES = {"Two Hand Sword", "Two Hand Axe", "Two Hand Mace", "Warstaff Staff"}
_RESISTANCE_ORDER = ("fire", "cold", "lightning", "chaos")
_DPS_BREAKDOWN = (("physical_dps", "Phys"), ("elemental_dps", "Ele"), ("chaos_dps", "Chaos"))

_ONE_HAND_MELEE = {
    "one hand swords",
    "one hand axes",
    "one hand maces",
    "spears",
    "daggers",
    "claws",
    "flails",
}
_TWO_HAND_MELEE = {
    "two hand swords",
    "two hand axes",
    "two hand maces",
    "quarterstaves",
}
_OFFHAND_SHIELDS = {"shields", "bucklers"}
_ARMOR_SLOT_MAP = {
    "helmets": "helmet",
    "body armours": "body",
    "gloves": "gloves",
    "boots": "boots",
}


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _as_str_dict(val: object) -> dict[str, object] | None:
    if not _is_obj_dict(val):
        return None
    return {k: v for k, v in val.items() if isinstance(k, str)}


def _as_dict_list(val: object) -> list[dict[str, object]]:
    if not _is_obj_list(val):
        return []
    out: list[dict[str, object]] = []
    for item in val:
        parsed = _as_str_dict(item)
        if parsed is not None:
            out.append(parsed)
    return out


def _safe_int(val: object, default: int = 0) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        return default
    try:
        return int(val)
    except ValueError:
        return default


def _clamped_round(val: object, low: int, high: int, default: int) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        return default
    try:
        return max(low, min(high, int(round(float(val)))))
    except ValueError:
        return default


def is_two_handed_weapon(item: Mapping[str, object] | None) -> bool:
    if not item:
        return False
    item_class = str(item.get("item_class") or "").strip().lower()
    if item_class in _TWO_HAND_MELEE:
        return True
    bases: Mapping[str, object] = load_weapon_bases()
    base_key = str(item.get("base_type") or item.get("item_class") or "").strip()
    base = _as_str_dict(bases.get(base_key))
    return base is not None and base.get("type") in _TWO_HAND_BASE_TYPES


def _compatible_slots(item_class: str) -> set[str]:
    if item_class in _ARMOR_SLOT_MAP:
        return {_ARMOR_SLOT_MAP[item_class]}
    if item_class in _OFFHAND_SHIELDS:
        return {"offHand"}
    if item_class in _ONE_HAND_MELEE:
        return {"mainHand", "offHand"}
    if item_class in _TWO_HAND_MELEE:
        return {"mainHand"}
    return set()


def _format_dps_summary(raw_dps: object) -> str | None:
    dps = _as_str_dict(raw_dps)
    if dps is None or not dps.get("total_dps"):
        return None
    parts = [f"DPS: {dps['total_dps']}"]
    parts.extend(f"{label} {dps[key]}" for key, label in _DPS_BREAKDOWN if dps.get(key))
    return " | ".join(parts)


def _format_defences_summary(raw_defences: object) -> list[str]:
    defences = _as_str_dict(raw_defences)
    if defences is None:
        return []
    return [f"{k.replace('_', ' ').title()}: {v}" for k, v in defences.items() if v]


def _format_summary_stats(parsed: Mapping[str, object]) -> list[str]:
    stats: list[str] = []
    dps_line = _format_dps_summary(parsed.get("dps"))
    if dps_line is not None:
        stats.append(dps_line)
    stats.extend(_format_defences_summary(parsed.get("defences")))
    return stats


def _validate_explicit_slot(parsed: Mapping[str, object], slot: str, compatible: set[str]) -> str:
    target = slot.strip()
    if target not in SQUIRE_SLOT_LABELS:
        raise ValueError(f"Unknown Squire slot: {target}.")
    if target not in compatible:
        allowed = ", ".join(SQUIRE_SLOT_LABELS[s] for s in sorted(compatible))
        raise ValueError(
            f"{parsed.get('item_class') or 'This item'} cannot be equipped in "
            f"Squire {SQUIRE_SLOT_LABELS[target]} (valid: {allowed})."
        )
    return target


def _resolve_target_slot(parsed: Mapping[str, object], item_class: str, slot: str | None) -> str:
    compatible = _compatible_slots(item_class)
    if not compatible:
        raise ValueError(
            "Squire can only equip non-Talisman melee martial weapons, shields, "
            "helmet, body armour, gloves, and boots."
        )
    if slot:
        return _validate_explicit_slot(parsed, slot, compatible)
    if item_class in _ARMOR_SLOT_MAP:
        return _ARMOR_SLOT_MAP[item_class]
    return "offHand" if item_class in _OFFHAND_SHIELDS else "mainHand"


def _extract_squire_modifiers(parsed: Mapping[str, object]) -> list[str]:
    raw_mods = parsed.get("mods")
    if not _is_obj_list(raw_mods):
        return []
    return [txt for m in raw_mods if not _RUNE_TAG_RE.search(txt := str(m))]


def _attach_extra_item_fields(item: dict[str, object], parsed: Mapping[str, object]) -> None:
    for extra in ("dps", "defences", "resistances"):
        val = parsed.get(extra)
        if val:
            item[extra] = val


def _build_squire_item_dict(parsed: Mapping[str, object], resolved_slot: str) -> dict[str, object]:
    name = str(parsed.get("name") or parsed.get("base_type") or "Unknown Item").strip()
    base_type = str(parsed.get("base_type") or parsed.get("item_class") or "").strip()
    rarity = str(parsed.get("rarity") or "").strip()
    raw_runes = parsed.get("rune_mods")
    item: dict[str, object] = {
        "slot": resolved_slot,
        "slot_label": SQUIRE_SLOT_LABELS[resolved_slot],
        "name": name,
        "slug": name.lower().replace(" ", "-"),
        "item_class": str(parsed.get("item_class") or ""),
        "base_type": base_type,
        "quality": _safe_int(parsed.get("quality")),
        "is_unique": rarity.lower() == "unique",
        "rarity": rarity,
        "icon_url": "",
        "stats": _format_summary_stats(parsed),
        "modifiers": _extract_squire_modifiers(parsed),
        "runes": [],
        "rune_mods": list(raw_runes) if _is_obj_list(raw_runes) else [],
        "sockets": _safe_int(parsed.get("sockets")),
    }
    _attach_extra_item_fields(item, parsed)
    return item


def parse_squire_item(raw_text: str, slot: str | None = None) -> tuple[str, dict[str, object]]:
    """Parse a PoE 2 Ctrl+C item copy into a Squire slot and UI-compatible item dict."""
    text = (raw_text or "").strip()
    if not looks_like_item_copy(text):
        raise ValueError(NOT_AN_ITEM_MESSAGE)

    translated = english_text_for_metrics(text)
    raw_parsed: object = parse_single_item(translated or text)
    parsed = _as_str_dict(raw_parsed)
    if parsed is None:
        raise ValueError(NOT_AN_ITEM_MESSAGE)
    if "error" in parsed:
        raise ValueError(str(parsed["error"]))

    item_class = str(parsed.get("item_class") or "").strip().lower()
    resolved_slot = _resolve_target_slot(parsed, item_class, slot)
    return resolved_slot, _build_squire_item_dict(parsed, resolved_slot)


def ordered_squire_items(gear: Mapping[str, object] | None) -> list[dict[str, object]]:
    """Return equipped Squire items in canonical slot order."""
    if not gear:
        return []
    out: list[dict[str, object]] = []
    for slot_id, label in SQUIRE_SLOTS:
        item = _as_str_dict(gear.get(slot_id))
        if item is not None:
            out.append({**item, "slot": slot_id, "slot_label": label})
    return out


def _active_build_source(loaded_build: Mapping[str, object] | None) -> Mapping[str, object]:
    if not loaded_build:
        return {}
    variants = _as_dict_list(loaded_build.get("variants"))
    if not variants:
        return loaded_build
    idx = loaded_build.get("active_variant_idx")
    if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(variants):
        return variants[idx]
    return variants[0]


def _is_squire_gem(gem: ET.Element) -> bool:
    skill_minion = (gem.attrib.get("skillMinion") or "").strip().lower()
    skill_id = (gem.attrib.get("skillId") or "").strip()
    name_spec = (gem.attrib.get("nameSpec") or "").strip().lower()
    return skill_minion == "squire" or skill_id == "SquireCompanionPlayer" or "summon squire" in name_spec


def _active_skill_set(skills_el: ET.Element) -> ET.Element:
    active_ss_id = skills_el.attrib.get("activeSkillSet")
    skill_sets = skills_el.findall("SkillSet")
    if not skill_sets:
        return skills_el
    return next((ss for ss in skill_sets if active_ss_id and ss.attrib.get("id") == active_ss_id), skill_sets[0])


def _find_linked_item_set(
    root: ET.Element,
    by_id: Mapping[str, ET.Element],
    active_set: ET.Element,
) -> ET.Element | None:
    skills_el = root.find("Skills")
    if skills_el is None:
        return None
    for gem in _active_skill_set(skills_el).findall("Skill/Gem"):
        if not _is_squire_gem(gem):
            continue
        ref = gem.attrib.get("skillMinionItemSet") or gem.attrib.get("skillMinionItemSetCalcs")
        candidate = by_id.get(ref) if ref else None
        if candidate is not None and candidate is not active_set:
            return candidate
    return None


def _pick_active_item_set(items_el: ET.Element, item_sets: Sequence[ET.Element]) -> ET.Element:
    active_set_id = items_el.attrib.get("activeItemSet")
    return next((s for s in item_sets if active_set_id and s.attrib.get("id") == active_set_id), item_sets[0])


def _find_titled_squire_set(item_sets: Sequence[ET.Element], active_set: ET.Element) -> ET.Element | None:
    return next(
        (iset for iset in item_sets if iset is not active_set and (iset.attrib.get("title") or "").strip().lower() == "squire"),
        None,
    )


def find_squire_item_set(root: ET.Element) -> ET.Element | None:
    """Locate the PoB2 <ItemSet> linked to Summon Squire (skillMinionItemSet or title='Squire')."""
    items_el = root.find("Items")
    if items_el is None:
        return None
    item_sets = items_el.findall("ItemSet")
    if not item_sets:
        return None
    active_set = _pick_active_item_set(items_el, item_sets)
    by_id = {set_id: s for s in item_sets if (set_id := s.attrib.get("id"))}
    linked = _find_linked_item_set(root, by_id, active_set)
    return linked if linked is not None else _find_titled_squire_set(item_sets, active_set)


def _extract_gear_from_source(src: Mapping[str, object]) -> dict[str, dict[str, object]]:
    gear: dict[str, dict[str, object]] = {}
    for item in _as_dict_list(src.get("squire_items")):
        slot = str(item.get("slot") or "")
        if slot in SQUIRE_SLOT_LABELS and slot not in gear:
            gear[slot] = item
    return gear


def squire_gear_from_build(loaded_build: Mapping[str, object] | None) -> dict[str, dict[str, object]]:
    """Extract Squire items imported from PoB2 on the loaded build or its active variant."""
    if not loaded_build:
        return {}
    gear = _extract_gear_from_source(_active_build_source(loaded_build))
    return gear if gear else _extract_gear_from_source(loaded_build)


def _apply_stored_slot(merged: dict[str, dict[str, object]], slot: str, item: object) -> None:
    if slot not in SQUIRE_SLOT_LABELS:
        return
    if item is None:
        merged.pop(slot, None)
        return
    parsed = _as_str_dict(item)
    if parsed is not None:
        merged[slot] = parsed


def merge_squire_gear(
    loaded_build: Mapping[str, object] | None,
    stored_gear: Mapping[str, object] | None,
) -> dict[str, dict[str, object]]:
    """Merge PoB2-imported Squire items with manual overrides and removal tombstones (value None)."""
    merged = dict(squire_gear_from_build(loaded_build))
    if not stored_gear:
        return merged
    for slot, item in stored_gear.items():
        _apply_stored_slot(merged, slot, item)
    return merged


def _skill_mentions_squire(skill: Mapping[str, object]) -> bool:
    if "summon squire" in str(skill.get("name") or "").lower():
        return True
    return any("summon squire" in str(sup.get("name") or "").lower() for sup in _as_dict_list(skill.get("supports")))


def _source_has_squire(src: Mapping[str, object]) -> bool:
    if str(src.get("ascendancy") or "").strip().lower() == "knight":
        return True
    return any(_skill_mentions_squire(skill) for skill in _as_dict_list(src.get("skills")))


def has_squire_build(loaded_build: Mapping[str, object] | None) -> bool:
    """True when the loaded build is a Knight or uses Summon Squire."""
    if not loaded_build:
        return False
    return _source_has_squire(loaded_build) or _source_has_squire(_active_build_source(loaded_build))


def _normalize_one_skill(entry: object) -> dict[str, object] | None:
    skill = _as_str_dict(entry)
    if skill is None:
        return None
    name = str(skill.get("name") or "").strip()[:60]
    if not name:
        return None
    kind = "support" if str(skill.get("kind") or "").strip().lower() == "support" else "skill"
    return {
        "name": name,
        "kind": kind,
        "level": _clamped_round(skill.get("level", 20), 1, 40, 20),
        "quality": _clamped_round(skill.get("quality", 0), 0, 30, 0),
    }


def normalize_squire_skills(raw: object) -> list[dict[str, object]]:
    if not _is_obj_list(raw):
        return []
    out: list[dict[str, object]] = []
    for entry in raw:
        normalized = _normalize_one_skill(entry)
        if normalized is None:
            continue
        out.append(normalized)
        if len(out) >= MAX_SQUIRE_SKILLS:
            break
    return out


def _is_selectable_gem(gem: Mapping[str, object]) -> bool:
    if not gem.get("name"):
        return False
    return not any(gem.get(flag) for flag in ("legacy", "hidden", "from_item", "from_tree"))


def _gem_index() -> dict[str, dict[str, object]]:
    """Lookup table of non-legacy, non-hidden PoB2 gems by lowercase name."""
    try:
        from app.pob_gems import load_gems

        raw_gems: object = load_gems()
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
        return {}
    return {
        str(g.get("name") or "").strip().lower(): g
        for g in _as_dict_list(raw_gems)
        if _is_selectable_gem(g)
    }


def _validate_one_skill(
    entry: Mapping[str, object],
    gem_idx: Mapping[str, dict[str, object]],
    accepted_names: set[str],
) -> dict[str, object]:
    name = str(entry.get("name") or "")
    low = name.lower()
    gem = gem_idx.get(low)
    if gem is None:
        if low in accepted_names:
            return dict(entry)
        raise ValueError(f"Unknown PoB2 gem: '{name}'.")
    return {
        **entry,
        "name": str(gem["name"]),
        "kind": "support" if gem.get("support") else "skill",
    }


def validate_squire_skills(
    raw: object,
    accepted: Sequence[Mapping[str, object]] | None = None,
) -> list[dict[str, object]]:
    """Normalize Squire gems and validate names against PoB2's gem list when available.

    ``accepted`` gems (imported or saved before) are kept even when PoB2's list does not know them.
    """
    skills = normalize_squire_skills(raw)
    if not skills:
        return []
    gem_idx = _gem_index()
    if not gem_idx:
        return skills
    accepted_names = {str(s["name"]).lower() for s in (accepted or ())}
    return [_validate_one_skill(entry, gem_idx, accepted_names) for entry in skills]


def _extract_squire_support(
    sub: Mapping[str, object],
    gem_idx: Mapping[str, dict[str, object]],
) -> dict[str, object] | None:
    name = str(sub.get("name") or "").strip()
    if not name:
        return None
    low = name.lower()
    known = gem_idx.get(low)
    if known is not None:
        is_support = bool(known.get("support"))
    else:
        is_support = bool(_ROMAN_TIER_RE.search(name)) or "support" in low
    return {
        "name": name,
        "kind": "support" if is_support else "skill",
        "level": sub.get("level") or 20,
        "quality": sub.get("quality") or 0,
    }


def _squire_entries_from_skill(
    skill: Mapping[str, object],
    gem_idx: Mapping[str, dict[str, object]],
) -> list[dict[str, object]]:
    return [
        entry
        for sub in _as_dict_list(skill.get("supports"))
        if (entry := _extract_squire_support(sub, gem_idx)) is not None
    ]


def squire_skills_from_build(loaded_build: Mapping[str, object] | None) -> list[dict[str, object]]:
    """Extract skills/supports socketed inside the Summon Squire group of a PoB2 build."""
    active = _active_build_source(loaded_build)
    gem_idx = _gem_index()
    for skill in _as_dict_list(active.get("skills")):
        if "summon squire" in str(skill.get("name") or "").lower():
            return normalize_squire_skills(_squire_entries_from_skill(skill, gem_idx))
    return []


def merge_squire_skills(
    loaded_build: Mapping[str, object] | None,
    stored: Mapping[str, object] | None,
) -> list[dict[str, object]]:
    if stored and "_skills" in stored:
        return normalize_squire_skills(stored.get("_skills"))
    return squire_skills_from_build(loaded_build)


def _format_item_defences(raw_defences: object) -> str | None:
    defences = _as_str_dict(raw_defences)
    if defences is None:
        return None
    parts = [f"{k.replace('_', ' ').title()} {v}" for k, v in defences.items() if v]
    return ", ".join(parts) if parts else None


def _format_item_resistances(raw_resistances: object) -> str | None:
    resistances = _as_str_dict(raw_resistances)
    if resistances is None:
        return None
    parts = [f"{k.capitalize()} {v}%" for k, v in resistances.items() if k in _RESISTANCE_ORDER and v]
    return "Res: " + ", ".join(parts) if parts else None


def _format_item_mod_list(raw_mods: object, prefix: str, limit: int) -> str | None:
    if not _is_obj_list(raw_mods):
        return None
    mods = [txt for m in raw_mods if (txt := str(m).strip())]
    return prefix + "; ".join(mods[:limit]) if mods else None


def _format_item_meta(item: Mapping[str, object], name: object) -> str:
    meta_parts = [str(p) for p in (item.get("base_type"), item.get("rarity")) if p and p != name]
    return f" ({', '.join(meta_parts)})" if meta_parts else ""


def _format_item_header(item: Mapping[str, object]) -> str:
    label = item.get("slot_label") or SQUIRE_SLOT_LABELS.get(str(item.get("slot") or ""), "Slot")
    name = item.get("name") or item.get("base_type") or "Item"
    return f"- **{label}:** {name}{_format_item_meta(item, name)}"


def _format_squire_item_line(item: Mapping[str, object]) -> str:
    chunks = [_format_item_header(item)]
    dps = _as_str_dict(item.get("dps"))
    if dps is not None and dps.get("total_dps"):
        chunks.append(f"DPS {dps['total_dps']}")
    optional_chunks = (
        _format_item_defences(item.get("defences")),
        _format_item_resistances(item.get("resistances")),
        _format_item_mod_list(item.get("rune_mods"), "Runes: ", 4),
        _format_item_mod_list(item.get("modifiers"), "Mods: ", 10),
    )
    chunks.extend(chunk for chunk in optional_chunks if chunk is not None)
    return " | ".join(chunks)


def _format_squire_gem(entry: Mapping[str, object]) -> str:
    bits = [f"Lv {entry.get('level')}"]
    if entry.get("quality"):
        bits.append(f"{entry['quality']}%")
    return f"{entry.get('name')} ({'/'.join(bits)})"


def _format_squire_gems_line(norm_skills: Sequence[Mapping[str, object]]) -> str | None:
    if not norm_skills:
        return None
    active_list = [_format_squire_gem(s) for s in norm_skills if s.get("kind") == "skill"]
    support_list = [_format_squire_gem(s) for s in norm_skills if s.get("kind") == "support"]
    gem_parts: list[str] = []
    if active_list:
        gem_parts.append("Active: " + ", ".join(active_list))
    if support_list:
        gem_parts.append("Supports: " + ", ".join(support_list))
    return "- **Socketed in Summon Squire:** " + " | ".join(gem_parts)


def _format_squire_gear_lines(items: Sequence[Mapping[str, object]]) -> list[str]:
    if not items:
        return ["No Squire items have been added to the Squire inventory panel yet."]
    lines = [_format_squire_item_line(item) for item in items]
    filled = {str(item.get("slot") or "") for item in items}
    empty = [label for slot_id, label in SQUIRE_SLOTS if slot_id not in filled]
    if empty:
        lines.append("Empty Squire slots: " + ", ".join(empty))
    return lines


def format_squire_context(
    gear: Mapping[str, object] | None,
    loaded_build: Mapping[str, object] | None = None,
    skills: Sequence[Mapping[str, object]] | None = None,
) -> str:
    """Format Squire gear, socketed gems, and Summon Squire rules for the AI prompt."""
    items = ordered_squire_items(gear)
    norm_skills = normalize_squire_skills(list(skills) if skills is not None else None)
    if not items and not norm_skills and not has_squire_build(loaded_build):
        return ""

    lines = [
        "## SQUIRE COMPANION INVENTORY",
        "- Summon Squire mechanics: 6 slots only (Main Hand, Off Hand, Helmet, Body Armour, Gloves, Boots; no rings, amulet, belt, flasks, or charms). "
        "Non-Talisman melee martial weapons and shields only (2H encourages direct skill use; dual-wield/shield adds blocking/parrying). "
        "Uses only Melee Attacks, Warcries, and Marks socketed into Summon Squire (cannot use skills granted by items). "
        "Gains 20% more damage for each different skill used in the past 8 seconds. "
        "PoB2's exported stats may omit this Squire gear, so treat this inventory as authoritative for what the Squire wears.",
    ]
    gems_line = _format_squire_gems_line(norm_skills)
    if gems_line is not None:
        lines.append(gems_line)
    lines.extend(_format_squire_gear_lines(items))
    return "\n".join(lines)
