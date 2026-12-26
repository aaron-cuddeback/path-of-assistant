"""Squire companion inventory parsing, ordering, socketed gems, and AI context formatting for PoE 2 Knight builds."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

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
_MELEE_WEAPONS = _ONE_HAND_MELEE | _TWO_HAND_MELEE
_OFFHAND_SHIELDS = {"shields", "bucklers"}
_ARMOR_SLOT_MAP = {
    "helmets": "helmet",
    "body armours": "body",
    "gloves": "gloves",
    "boots": "boots",
}


def is_two_handed_weapon(item: dict[str, Any] | None) -> bool:
    if not isinstance(item, dict):
        return False
    item_class = str(item.get("item_class") or "").strip().lower()
    if item_class in _TWO_HAND_MELEE:
        return True
    base = load_weapon_bases().get(str(item.get("base_type") or item.get("item_class") or "").strip())
    return bool(isinstance(base, dict) and base.get("type") in _TWO_HAND_BASE_TYPES)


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


def _format_summary_stats(parsed: dict[str, Any]) -> list[str]:
    stats: list[str] = []
    dps = parsed.get("dps")
    if isinstance(dps, dict) and dps.get("total_dps"):
        parts = [f"DPS: {dps['total_dps']}"]
        if dps.get("physical_dps"):
            parts.append(f"Phys {dps['physical_dps']}")
        if dps.get("elemental_dps"):
            parts.append(f"Ele {dps['elemental_dps']}")
        if dps.get("chaos_dps"):
            parts.append(f"Chaos {dps['chaos_dps']}")
        stats.append(" | ".join(parts))
    defences = parsed.get("defences")
    if isinstance(defences, dict):
        for key, value in defences.items():
            if value:
                stats.append(f"{key.replace('_', ' ').title()}: {value}")
    return stats


def parse_squire_item(raw_text: str, slot: str | None = None) -> tuple[str, dict[str, Any]]:
    """Parse a PoE 2 Ctrl+C item copy into a Squire slot and UI-compatible item dict."""
    text = (raw_text or "").strip()
    if not looks_like_item_copy(text):
        raise ValueError(NOT_AN_ITEM_MESSAGE)

    translated = english_text_for_metrics(text)
    parsed = parse_single_item(translated or text)
    if "error" in parsed:
        raise ValueError(str(parsed["error"]))

    item_class = str(parsed.get("item_class") or "").strip().lower()
    compatible = _compatible_slots(item_class)
    if not compatible:
        raise ValueError(
            "Squire can only equip non-Talisman melee martial weapons, shields, "
            "helmet, body armour, gloves, and boots."
        )

    if slot:
        target = slot.strip()
        if target not in SQUIRE_SLOT_LABELS:
            raise ValueError(f"Unknown Squire slot: {target}.")
        if target not in compatible:
            allowed = ", ".join(SQUIRE_SLOT_LABELS[s] for s in sorted(compatible))
            raise ValueError(
                f"{parsed.get('item_class') or 'This item'} cannot be equipped in "
                f"Squire {SQUIRE_SLOT_LABELS[target]} (valid: {allowed})."
            )
        resolved_slot = target
    else:
        if item_class in _ARMOR_SLOT_MAP:
            resolved_slot = _ARMOR_SLOT_MAP[item_class]
        elif item_class in _OFFHAND_SHIELDS:
            resolved_slot = "offHand"
        else:
            resolved_slot = "mainHand"

    name = str(parsed.get("name") or parsed.get("base_type") or "Unknown Item").strip()
    base_type = str(parsed.get("base_type") or parsed.get("item_class") or "").strip()
    rarity = str(parsed.get("rarity") or "").strip()

    item: dict[str, Any] = {
        "slot": resolved_slot,
        "slot_label": SQUIRE_SLOT_LABELS[resolved_slot],
        "name": name,
        "slug": name.lower().replace(" ", "-"),
        "item_class": str(parsed.get("item_class") or ""),
        "base_type": base_type,
        "quality": int(parsed.get("quality") or 0),
        "is_unique": rarity.lower() == "unique",
        "rarity": rarity,
        "icon_url": "",
        "stats": _format_summary_stats(parsed),
        "modifiers": [
            str(m)
            for m in (parsed.get("mods") or [])
            if not _RUNE_TAG_RE.search(str(m))
        ],
        "runes": [],
        "rune_mods": list(parsed.get("rune_mods") or []),
        "sockets": int(parsed.get("sockets") or 0),
    }
    for extra in ("dps", "defences", "resistances"):
        if parsed.get(extra):
            item[extra] = parsed[extra]
    return resolved_slot, item


def ordered_squire_items(gear: dict[str, dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return equipped Squire items in canonical slot order."""
    if not isinstance(gear, dict):
        return []
    out: list[dict[str, Any]] = []
    for slot_id, label in SQUIRE_SLOTS:
        item = gear.get(slot_id)
        if isinstance(item, dict):
            out.append({**item, "slot": slot_id, "slot_label": label})
    return out


def _active_build_source(loaded_build: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(loaded_build, dict):
        return {}
    variants = loaded_build.get("variants")
    if isinstance(variants, list):
        idx = loaded_build.get("active_variant_idx")
        if isinstance(idx, int) and 0 <= idx < len(variants) and isinstance(variants[idx], dict):
            return variants[idx]
        if variants and isinstance(variants[0], dict):
            return variants[0]
    return loaded_build


def find_squire_item_set(root: ET.Element) -> ET.Element | None:
    """Locate the PoB2 <ItemSet> linked to Summon Squire (skillMinionItemSet or title='Squire')."""
    items_el = root.find("Items")
    if items_el is None:
        return None
    item_sets = items_el.findall("ItemSet")
    if not item_sets:
        return None
    active_set_id = items_el.attrib.get("activeItemSet")
    active_set = next(
        (s for s in item_sets if active_set_id and s.attrib.get("id") == active_set_id),
        item_sets[0],
    )
    by_id = {s.attrib.get("id"): s for s in item_sets if s.attrib.get("id")}

    skills_el = root.find("Skills")
    if skills_el is not None:
        active_ss_id = skills_el.attrib.get("activeSkillSet")
        skill_sets = skills_el.findall("SkillSet")
        target_ss = next(
            (ss for ss in skill_sets if active_ss_id and ss.attrib.get("id") == active_ss_id),
            skill_sets[0] if skill_sets else skills_el,
        )
        for gem in target_ss.findall("Skill/Gem"):
            skill_minion = (gem.attrib.get("skillMinion") or "").strip().lower()
            skill_id = (gem.attrib.get("skillId") or "").strip()
            name_spec = (gem.attrib.get("nameSpec") or "").strip().lower()
            if skill_minion == "squire" or skill_id == "SquireCompanionPlayer" or "summon squire" in name_spec:
                ref = gem.attrib.get("skillMinionItemSet") or gem.attrib.get("skillMinionItemSetCalcs")
                candidate = by_id.get(ref) if ref else None
                if candidate is not None and candidate is not active_set:
                    return candidate

    for iset in item_sets:
        if iset is not active_set and (iset.attrib.get("title") or "").strip().lower() == "squire":
            return iset
    return None


def squire_gear_from_build(loaded_build: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Extract Squire items imported from PoB2 on the loaded build or its active variant."""
    if not isinstance(loaded_build, dict):
        return {}
    gear: dict[str, dict[str, Any]] = {}
    for src in (_active_build_source(loaded_build), loaded_build):
        for item in src.get("squire_items") or []:
            if not isinstance(item, dict):
                continue
            slot = str(item.get("slot") or "")
            if slot in SQUIRE_SLOT_LABELS and slot not in gear:
                gear[slot] = item
        if gear:
            break
    return gear


def merge_squire_gear(
    loaded_build: dict[str, Any] | None,
    stored_gear: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    """Merge PoB2-imported Squire items with manual overrides and removal tombstones (value None)."""
    merged = dict(squire_gear_from_build(loaded_build))
    if isinstance(stored_gear, dict):
        for slot, item in stored_gear.items():
            if slot not in SQUIRE_SLOT_LABELS:
                continue
            if item is None:
                merged.pop(slot, None)
            elif isinstance(item, dict):
                merged[slot] = item
    return merged


def has_squire_build(loaded_build: dict[str, Any] | None) -> bool:
    """True when the loaded build is a Knight or uses Summon Squire."""
    if not isinstance(loaded_build, dict):
        return False

    for src in (loaded_build, _active_build_source(loaded_build)):
        if str(src.get("ascendancy") or "").strip().lower() == "knight":
            return True
        for skill in src.get("skills") or []:
            if not isinstance(skill, dict):
                continue
            if "summon squire" in str(skill.get("name") or "").lower():
                return True
            for support in skill.get("supports") or []:
                if isinstance(support, dict) and "summon squire" in str(support.get("name") or "").lower():
                    return True
    return False


def normalize_squire_skills(raw: list[Any] | None) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()[:60]
        if not name:
            continue
        kind = "support" if str(entry.get("kind") or "").strip().lower() == "support" else "skill"
        try:
            level = max(1, min(40, int(round(float(entry.get("level", 20))))))
        except (TypeError, ValueError):
            level = 20
        try:
            quality = max(0, min(30, int(round(float(entry.get("quality", 0))))))
        except (TypeError, ValueError):
            quality = 0
        out.append({"name": name, "kind": kind, "level": level, "quality": quality})
        if len(out) >= MAX_SQUIRE_SKILLS:
            break
    return out


def _gem_index() -> dict[str, dict[str, Any]]:
    """Lookup table of non-legacy, non-hidden PoB2 gems by lowercase name."""
    try:
        from app.pob_gems import load_gems

        gems = load_gems() or []
    except Exception:
        return {}
    return {
        str(g.get("name") or "").strip().lower(): g
        for g in gems
        if (
            isinstance(g, dict)
            and g.get("name")
            and not g.get("legacy")
            and not g.get("hidden")
            and not g.get("from_item")
            and not g.get("from_tree")
        )
    }


def validate_squire_skills(
    raw: list[Any] | None,
    accepted: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Normalize Squire gems and validate names against PoB2's gem list when available.

    ``accepted`` gems (imported or saved before) are kept even when PoB2's list does not know them.
    """
    skills = normalize_squire_skills(raw)
    if not skills:
        return []
    gem_idx = _gem_index()
    if not gem_idx:
        return skills
    accepted_names = {str(s["name"]).lower() for s in accepted or []}
    validated: list[dict[str, Any]] = []
    for entry in skills:
        gem = gem_idx.get(entry["name"].lower())
        if gem is None:
            if entry["name"].lower() in accepted_names:
                validated.append(entry)
                continue
            raise ValueError(f"Unknown PoB2 gem: '{entry['name']}'.")
        validated.append(
            {
                **entry,
                "name": str(gem["name"]),
                "kind": "support" if gem.get("support") else "skill",
            }
        )
    return validated


def squire_skills_from_build(loaded_build: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Extract skills/supports socketed inside the Summon Squire group of a PoB2 build."""
    active = _active_build_source(loaded_build)
    gem_idx = _gem_index()
    for skill in active.get("skills") or []:
        if not isinstance(skill, dict):
            continue
        if "summon squire" not in str(skill.get("name") or "").lower():
            continue
        raw_entries: list[dict[str, Any]] = []
        for sub in skill.get("supports") or []:
            if not isinstance(sub, dict):
                continue
            name = str(sub.get("name") or "").strip()
            if not name:
                continue
            low = name.lower()
            known = gem_idx.get(low)
            if known is not None:
                is_support = bool(known.get("support"))
            else:
                is_support = bool(_ROMAN_TIER_RE.search(name)) or "support" in low
            raw_entries.append(
                {
                    "name": name,
                    "kind": "support" if is_support else "skill",
                    "level": sub.get("level") or 20,
                    "quality": sub.get("quality") or 0,
                }
            )
        return normalize_squire_skills(raw_entries)
    return []


def merge_squire_skills(
    loaded_build: dict[str, Any] | None,
    stored: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if isinstance(stored, dict) and "_skills" in stored:
        return normalize_squire_skills(stored.get("_skills"))
    return squire_skills_from_build(loaded_build)


def _format_squire_item_line(item: dict[str, Any]) -> str:
    label = item.get("slot_label") or SQUIRE_SLOT_LABELS.get(str(item.get("slot") or ""), "Slot")
    name = item.get("name") or item.get("base_type") or "Item"
    meta_parts = [p for p in (item.get("base_type"), item.get("rarity")) if p and p != name]
    meta = f" ({', '.join(meta_parts)})" if meta_parts else ""
    chunks = [f"- **{label}:** {name}{meta}"]

    dps = item.get("dps")
    if isinstance(dps, dict) and dps.get("total_dps"):
        chunks.append(f"DPS {dps['total_dps']}")
    defences = item.get("defences")
    if isinstance(defences, dict):
        d_parts = [f"{k.replace('_', ' ').title()} {v}" for k, v in defences.items() if v]
        if d_parts:
            chunks.append(", ".join(d_parts))
    resistances = item.get("resistances")
    if isinstance(resistances, dict):
        r_parts = [
            f"{k.capitalize()} {v}%"
            for k, v in resistances.items()
            if k in ("fire", "cold", "lightning", "chaos") and v
        ]
        if r_parts:
            chunks.append("Res: " + ", ".join(r_parts))
    rune_mods = [str(m).strip() for m in (item.get("rune_mods") or []) if str(m).strip()]
    if rune_mods:
        chunks.append("Runes: " + "; ".join(rune_mods[:4]))
    mods = [str(m).strip() for m in (item.get("modifiers") or []) if str(m).strip()]
    if mods:
        chunks.append("Mods: " + "; ".join(mods[:10]))
    return " | ".join(chunks)


def _format_squire_gem(entry: dict[str, Any]) -> str:
    bits = [f"Lv {entry['level']}"]
    if entry.get("quality"):
        bits.append(f"{entry['quality']}%")
    return f"{entry['name']} ({'/'.join(bits)})"


def format_squire_context(
    gear: dict[str, dict[str, Any]] | None,
    loaded_build: dict[str, Any] | None = None,
    skills: list[dict[str, Any]] | None = None,
) -> str:
    """Format Squire gear, socketed gems, and Summon Squire rules for the AI prompt."""
    items = ordered_squire_items(gear)
    norm_skills = normalize_squire_skills(skills)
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

    if norm_skills:
        active_list = [_format_squire_gem(s) for s in norm_skills if s["kind"] == "skill"]
        support_list = [_format_squire_gem(s) for s in norm_skills if s["kind"] == "support"]
        gem_parts: list[str] = []
        if active_list:
            gem_parts.append("Active: " + ", ".join(active_list))
        if support_list:
            gem_parts.append("Supports: " + ", ".join(support_list))
        lines.append("- **Socketed in Summon Squire:** " + " | ".join(gem_parts))

    if items:
        for item in items:
            lines.append(_format_squire_item_line(item))
        filled = {item["slot"] for item in items}
        empty = [label for slot_id, label in SQUIRE_SLOTS if slot_id not in filled]
        if empty:
            lines.append("Empty Squire slots: " + ", ".join(empty))
    else:
        lines.append("No Squire items have been added to the Squire inventory panel yet.")

    return "\n".join(lines)
