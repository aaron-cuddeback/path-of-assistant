"""Decomposed PoB2 XML section parsers with strict annotations."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app._pob_xml_types import (
    active_child_set,
    as_dict,
    as_dict_list,
    as_opt_dict,
    as_opt_number,
    as_str,
    as_str_list,
    csv_digit_ids,
    to_number,
)
from app.item_parser import parse_single_item
from app.mobalytics_parser import SLOT_LABELS
from app.passive_tree import PassiveTreeEngine, get_passive_tree
from app.squire import SQUIRE_SLOT_LABELS, find_squire_item_set
from app.weapon_dps import resolve_pob_range

_STAT_PREFIXES: tuple[str, ...] = (
    "Armour:",
    "Evasion:",
    "Energy Shield:",
    "Physical Damage:",
    "Elemental Damage:",
    "Critical Hit Chance:",
    "Attacks per Second:",
)
_META_PREFIXES: tuple[str, ...] = (
    "Rarity:",
    "Unique ID:",
    "Item Level:",
    "Quality:",
    "Sockets:",
    "LevelReq:",
    "Implicits:",
    "Prefix:",
    "Suffix:",
    "Crafted:",
    "Armour:",
    "Evasion:",
    "Energy Shield:",
    "Physical Damage:",
    "Elemental Damage:",
    "Critical Hit Chance:",
    "Attacks per Second:",
    "Variant:",
    "Selected Variant:",
    "Has Alt Variant:",
    "League:",
    "Radius:",
)
_TAG_RE = re.compile(r"\{[^}]+\}")
_WS_TAG_RE = re.compile(r"WeaponSet(\d)")
_DPS_KEYS: tuple[str, ...] = ("FullDPS", "CombinedDPS", "TotalDPS", "AverageDamage")
_ATTR_OVERRIDE_MAP: tuple[tuple[str, str], ...] = (
    ("str", "strNodes"),
    ("dex", "dexNodes"),
    ("int", "intNodes"),
)


def _new_str_list() -> list[str]:
    return []


@dataclass
class _ItemParseState:
    rarity: str = "Rare"
    quality: int | float = 0
    stats: list[str] = field(default_factory=_new_str_list)
    runes: list[str] = field(default_factory=_new_str_list)
    rune_mods: list[str] = field(default_factory=_new_str_list)
    sockets: int = 0
    header_lines: list[str] = field(default_factory=_new_str_list)
    mods: list[str] = field(default_factory=_new_str_list)
    in_mods: bool = False


@dataclass(frozen=True)
class ItemsSection:
    items_by_id: dict[str, dict[str, object]]
    equipped_items: list[dict[str, object]]
    swap_items: list[dict[str, object]]
    squire_items: list[dict[str, object]]
    weapon_set: int


@dataclass(frozen=True)
class TreeSection:
    class_name: str
    selected_ids: list[str]
    keystones: list[dict[str, object]]
    notables: list[dict[str, object]]
    attribute_overrides: dict[str, list[str]]
    jewels: list[dict[str, object]]
    weapon_set_nodes: dict[str, list[str]]


@dataclass(frozen=True)
class _SkillParseState:
    active_name: str = ""
    active_level: int | float | None = None
    active_quality: int | float | None = None


def active_weapon_set(attrib: Mapping[str, str]) -> int:
    """The weapon set (1-3) selected in an item set; older saves only say whether it is the second."""
    number = attrib.get("weaponSet", "")
    if number in ("1", "2", "3"):
        return int(number)
    return 2 if attrib.get("useSecondWeaponSet") == "true" else 1


def _skill_group_index(main_group: str | None, count: int) -> int:
    raw = main_group or ""
    number = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 9 else 1
    return min(max(number, 1), count) - 1


def _saved_before_third_set(attrib: Mapping[str, str], allowed: Mapping[int, bool]) -> bool:
    if "set3" in attrib:
        return False
    return not (allowed[1] and allowed[2])


def _can_use_third_set(selected: int, has_third_set: bool) -> bool:
    return has_third_set or selected == 3


def _allowed_weapon_sets(
    attrib: Mapping[str, str],
    selected: int,
    has_third_set: bool,
) -> dict[int, bool]:
    allowed: dict[int, bool] = {n: attrib.get(f"set{n}", "true") == "true" for n in (1, 2, 3)}
    if _saved_before_third_set(attrib, allowed) or not _can_use_third_set(selected, has_third_set):
        allowed[3] = False
    return allowed


def _pick_allowed_set(allowed: Mapping[int, bool], selected: int) -> int:
    if allowed.get(selected):
        return selected
    return next((n for n in (1, 2, 3) if allowed[n]), selected)


def calculated_weapon_set(
    selected: int,
    skill_els: Sequence[ET.Element],
    main_group: str | None,
    has_third_set: bool,
) -> int:
    """The weapon set PoB2 calculates with: the selected one, unless the main skill is not used in it."""
    if not skill_els:
        return selected
    attrib = skill_els[_skill_group_index(main_group, len(skill_els))].attrib
    return _pick_allowed_set(_allowed_weapon_sets(attrib, selected, has_third_set), selected)


def _list_field(item_data: Mapping[str, object], key: str) -> list[str]:
    return as_str_list(item_data.get(key))


def _num_field(item_data: Mapping[str, object], key: str) -> int | float:
    val = as_opt_number(item_data.get(key))
    return val if val is not None else 0


def build_item(item_data: Mapping[str, object], slot: str, slot_label: str) -> dict[str, object]:
    """A parsed PoB2 item block as the build's item dict for one slot."""
    name = as_str(item_data.get("name"))
    base_type = as_str(item_data.get("base_type"))
    return {
        "slot": slot,
        "slot_label": slot_label,
        "name": name,
        "slug": name.lower().replace(" ", "-"),
        "item_class": base_type,
        "base_type": base_type,
        "quality": _num_field(item_data, "quality"),
        "is_unique": bool(item_data.get("is_unique")),
        "rarity": as_str(item_data.get("rarity")),
        "icon_url": "",
        "stats": _list_field(item_data, "stats"),
        "modifiers": _list_field(item_data, "modifiers"),
        "runes": _list_field(item_data, "runes"),
        "rune_mods": _list_field(item_data, "rune_mods"),
        "sockets": _num_field(item_data, "sockets"),
    }


def skill_display_name(skill_id: str) -> str:
    """'ManaDrainPlayer' -> 'Mana Drain': a readable name for a granted skill PoB2 stores by id only."""
    name = re.sub(r"Player$", "", skill_id.strip())
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).strip() or skill_id


def _extract_rune_name(ln: str) -> str | None:
    rune_name = ln.split(":", 1)[1].strip()
    if rune_name and rune_name.lower() != "none":
        return rune_name
    return None


def _record_socket_or_rune(ln: str, runes: list[str], sockets: int) -> int:
    if ln.startswith("Sockets:"):
        return len(ln.split(":", 1)[1].split())
    if ln.startswith("Rune:"):
        rune_name = _extract_rune_name(ln)
        if rune_name is not None:
            runes.append(rune_name)
    return sockets


def _extract_runes_and_sockets(lines: Sequence[str]) -> tuple[list[str], int]:
    runes: list[str] = []
    sockets = 0
    for ln in lines:
        sockets = _record_socket_or_rune(ln, runes, sockets)
    return runes, sockets


def _format_ctrl_c_stats(parsed: Mapping[str, object]) -> list[str]:
    stats: list[str] = []
    dps = as_opt_dict(parsed.get("dps"))
    if dps:
        stats.append(
            f"Total DPS: {dps.get('total_dps')} "
            f"(pDPS {dps.get('physical_dps')} / eDPS {dps.get('elemental_dps')})"
        )
    for k, v in as_dict(parsed.get("defences")).items():
        stats.append(f"{k.replace('_', ' ').title()}: {v}")
    return stats


def _ctrl_c_name(parsed: Mapping[str, object], base_type: str) -> str:
    raw_name = as_str(parsed.get("name"))
    if raw_name:
        return raw_name
    return base_type if base_type else "Item"


def _filter_rune_mods(mods: Sequence[str]) -> list[str]:
    return [m for m in mods if "(rune)" in m.lower()]


def _parse_ctrl_c_item(raw_text: str, lines: Sequence[str]) -> dict[str, object] | None:
    parsed = as_dict(parse_single_item(raw_text))
    if "error" in parsed:
        return None
    rarity = as_str(parsed.get("rarity"), "Rare") or "Rare"
    base_type = as_str(parsed.get("base_type"))
    mods = as_str_list(parsed.get("mods"))
    runes, sockets = _extract_runes_and_sockets(lines)
    return {
        "name": _ctrl_c_name(parsed, base_type),
        "base_type": base_type,
        "rarity": rarity,
        "is_unique": rarity.lower() == "unique",
        "stats": _format_ctrl_c_stats(parsed),
        "modifiers": mods,
        "quality": _num_field(parsed, "quality"),
        "runes": runes,
        "rune_mods": _filter_rune_mods(mods),
        "sockets": sockets,
        "parsed_full": parsed,
    }


def _apply_rarity_meta(state: _ItemParseState, value: str) -> None:
    state.rarity = value.strip().title()


def _apply_quality_meta(state: _ItemParseState, value: str) -> None:
    q = to_number(value.strip().lstrip("+").rstrip("%"))
    state.quality = q if q is not None else 0


def _apply_rune_meta(state: _ItemParseState, value: str) -> None:
    rune_name = _extract_rune_name(f"Rune:{value}")
    if rune_name is not None:
        state.runes.append(rune_name)


def _apply_sockets_meta(state: _ItemParseState, value: str) -> None:
    state.sockets = len(value.split())


_ITEM_META_HANDLERS = {
    "Rarity": _apply_rarity_meta,
    "Quality": _apply_quality_meta,
    "Rune": _apply_rune_meta,
    "Sockets": _apply_sockets_meta,
}


def _apply_item_meta_line(state: _ItemParseState, ln: str) -> bool:
    if ":" not in ln:
        return False
    prefix, value = ln.split(":", 1)
    handler = _ITEM_META_HANDLERS.get(prefix)
    if handler is None:
        return False
    handler(state, value)
    return True


def _append_item_mod(state: _ItemParseState, ln: str) -> None:
    # '{range:0.5}(120-160)% increased Physical Damage' -> '140% increased Physical Damage'
    clean_mod = _TAG_RE.sub("", resolve_pob_range(ln)).strip()
    if clean_mod:
        state.mods.append(clean_mod)
        if "{rune}" in ln:
            state.rune_mods.append(clean_mod)


def _apply_item_section_line(state: _ItemParseState, ln: str) -> bool:
    if ln.startswith(_STAT_PREFIXES):
        state.stats.append(ln)
        state.in_mods = True
        return True
    if ln.startswith("Implicits:"):
        state.in_mods = True
        return True
    return ln.startswith(_META_PREFIXES)


def _try_header_line(state: _ItemParseState, ln: str) -> bool:
    if state.in_mods or len(state.header_lines) >= 2:
        return False
    state.header_lines.append(ln)
    return True


def _apply_pob_item_line(state: _ItemParseState, ln: str) -> None:
    if _apply_item_meta_line(state, ln) or _apply_item_section_line(state, ln):
        return
    if not _try_header_line(state, ln):
        _append_item_mod(state, ln)


def _resolve_item_header(header_lines: Sequence[str]) -> tuple[str, str]:
    if len(header_lines) >= 2:
        return header_lines[0], header_lines[1]
    if len(header_lines) == 1:
        return header_lines[0], header_lines[0]
    return "PoB Item", ""


def _try_ctrl_c_item(raw_text: str, lines: Sequence[str]) -> dict[str, object] | None:
    if "--------" not in raw_text:
        return None
    return _parse_ctrl_c_item(raw_text, lines)


def _item_block_lines(raw_text: str) -> list[str]:
    return [ln.strip() for ln in raw_text.strip().splitlines() if ln.strip()]


def parse_pob_item_block(raw_text: str) -> dict[str, object]:
    """Parse PoB XML <Item> text into our standard item dict."""
    lines = _item_block_lines(raw_text)
    ctrl_c = _try_ctrl_c_item(raw_text, lines)
    if ctrl_c is not None:
        return ctrl_c
    state = _ItemParseState()
    for ln in lines:
        _apply_pob_item_line(state, ln)
    name, base_type = _resolve_item_header(state.header_lines)
    return {
        "name": name,
        "base_type": base_type,
        "rarity": state.rarity,
        "is_unique": state.rarity.lower() == "unique",
        "stats": state.stats[:6],
        "modifiers": state.mods,
        "quality": state.quality,
        "runes": state.runes,
        "rune_mods": state.rune_mods,
        "sockets": state.sockets,
    }


def _pick_stat(raw_stats: Mapping[str, int | float], *keys: str) -> int | float | None:
    for key in keys:
        if key in raw_stats:
            return raw_stats[key]
    return None


def _pick_positive_stat(raw_stats: Mapping[str, int | float], keys: tuple[str, ...]) -> tuple[int | float | None, str]:
    for key in keys:
        val = raw_stats.get(key)
        if val is not None and val > 0:
            return val, key
    return _pick_stat(raw_stats, *keys), ""


def _find_minion_combined_dps(build_el: ET.Element) -> int | float | None:
    for ms in build_el.findall("MinionStat"):
        if ms.attrib.get("stat") == "CombinedDPS":
            return to_number(ms.attrib.get("value"))
    return None


def _resolve_dps_stat(build_el: ET.Element, raw_stats: Mapping[str, int | float]) -> tuple[int | float | None, str]:
    dps, dps_source = _pick_positive_stat(raw_stats, _DPS_KEYS)
    if dps_source:
        return dps, dps_source
    # What minions deal is saved apart, in <MinionStat>: the character's own DPS is 0 then
    minion_dps = _find_minion_combined_dps(build_el)
    if minion_dps and minion_dps > 0:
        return minion_dps, "MinionDPS"
    return dps, dps_source


def _build_player_stats_dict(
    raw_stats: dict[str, int | float],
    dps: int | float | None,
    dps_source: str,
) -> dict[str, object]:
    return {
        "offence": {
            "dps": dps,
            "dps_source": dps_source,
            "full_dps": _pick_stat(raw_stats, "FullDPS"),
            "combined_dps": _pick_stat(raw_stats, "CombinedDPS"),
            "total_dps": _pick_stat(raw_stats, "TotalDPS"),
            "average_hit": _pick_stat(raw_stats, "AverageDamage", "AverageHit"),
            "speed": _pick_stat(raw_stats, "Speed"),
            "crit_chance": _pick_stat(raw_stats, "CritChance"),
            "crit_multiplier": _pick_stat(raw_stats, "CritMultiplier"),
            "hit_chance": _pick_stat(raw_stats, "HitChance"),
        },
        "defence": {
            "life": _pick_stat(raw_stats, "Life"),
            "life_unreserved": _pick_stat(raw_stats, "LifeUnreserved"),
            "energy_shield": _pick_stat(raw_stats, "EnergyShield"),
            "mana": _pick_stat(raw_stats, "Mana"),
            "mana_unreserved": _pick_stat(raw_stats, "ManaUnreserved"),
            "spirit": _pick_stat(raw_stats, "Spirit"),
            "spirit_unreserved": _pick_stat(raw_stats, "SpiritUnreserved"),
            "armour": _pick_stat(raw_stats, "Armour"),
            "evasion": _pick_stat(raw_stats, "Evasion"),
            "block_chance": _pick_stat(raw_stats, "BlockChance", "EffectiveBlockChance"),
            "ehp": _pick_stat(raw_stats, "TotalEHP"),
            "phys_max_hit": _pick_stat(raw_stats, "PhysicalMaximumHitTaken"),
            "fire_max_hit": _pick_stat(raw_stats, "FireMaximumHitTaken"),
            "cold_max_hit": _pick_stat(raw_stats, "ColdMaximumHitTaken"),
            "lightning_max_hit": _pick_stat(raw_stats, "LightningMaximumHitTaken"),
            "chaos_max_hit": _pick_stat(raw_stats, "ChaosMaximumHitTaken"),
        },
        "resistances": {
            "fire": _pick_stat(raw_stats, "FireResist"),
            "fire_overcap": _pick_stat(raw_stats, "FireResistOverCap"),
            "cold": _pick_stat(raw_stats, "ColdResist"),
            "cold_overcap": _pick_stat(raw_stats, "ColdResistOverCap"),
            "lightning": _pick_stat(raw_stats, "LightningResist"),
            "lightning_overcap": _pick_stat(raw_stats, "LightningResistOverCap"),
            "chaos": _pick_stat(raw_stats, "ChaosResist"),
            "chaos_overcap": _pick_stat(raw_stats, "ChaosResistOverCap"),
        },
        "attributes": {
            "str": _pick_stat(raw_stats, "Str"),
            "dex": _pick_stat(raw_stats, "Dex"),
            "int": _pick_stat(raw_stats, "Int"),
        },
        "movement_speed_mod": _pick_stat(raw_stats, "EffectiveMovementSpeedMod"),
        "raw": raw_stats,
    }


def _record_player_stat(raw_stats: dict[str, int | float], ps: ET.Element) -> None:
    stat_name = ps.attrib.get("stat", "").strip()
    num = to_number(ps.attrib.get("value"))
    if stat_name and num is not None:
        raw_stats[stat_name] = num


def collect_raw_player_stats(
    build_el: ET.Element | None,
) -> tuple[dict[str, int | float], int | float | None, str] | None:
    if build_el is None:
        return None
    raw_stats: dict[str, int | float] = {}
    for ps in build_el.findall("PlayerStat"):
        _record_player_stat(raw_stats, ps)
    if not raw_stats:
        return None
    dps, dps_source = _resolve_dps_stat(build_el, raw_stats)
    return raw_stats, dps, dps_source


def parse_pob_player_stats(build_el: ET.Element | None) -> dict[str, object]:
    """Extract PoB2's datamined/calculated <PlayerStat> values directly from <Build>."""
    collected = collect_raw_player_stats(build_el)
    if collected is None:
        return {}
    return _build_player_stats_dict(*collected)


def _parse_bool_input(raw: str) -> object | None:
    return True if raw.strip().lower() == "true" else None


def _parse_str_input(raw: str) -> object | None:
    sval = raw.strip()
    return sval if sval else None


_CONFIG_INPUT_PARSERS = {
    "boolean": _parse_bool_input,
    "number": to_number,
    "string": _parse_str_input,
}


def _parse_config_input_value(attrib: Mapping[str, str]) -> object | None:
    for key, parser in _CONFIG_INPUT_PARSERS.items():
        if key in attrib:
            return parser(attrib[key])
    return None


def _record_config_input(inputs: dict[str, object], inp: ET.Element) -> None:
    name = inp.attrib.get("name", "").strip()
    if not name:
        return
    val = _parse_config_input_value(inp.attrib)
    if val is not None:
        inputs[name] = val


def _config_title(target_set: ET.Element | None) -> str:
    raw = target_set.attrib.get("title", "") if target_set is not None else ""
    return raw if raw else "Default"


def parse_pob_config(root: ET.Element, default_penalty: int) -> dict[str, object]:
    """Extract active PoB2 <Config> settings (Act/resistance penalty, enemy level, boss, charges, etc.)."""
    config_el = root.find("Config")
    if config_el is None:
        return {}
    target_set = active_child_set(config_el, "ConfigSet", config_el.attrib.get("activeConfigSet"))
    input_parent = target_set if target_set is not None else config_el
    inputs: dict[str, object] = {}
    for inp in input_parent.findall("Input"):
        _record_config_input(inputs, inp)
    return {
        "title": _config_title(target_set),
        "resistance_penalty": inputs.get("resistancePenalty", default_penalty),
        "enemy_level": inputs.get("enemyLevel"),
        "enemy_is_boss": inputs.get("enemyIsBoss"),
        "inputs": inputs,
    }


def _index_items(items_el: ET.Element) -> dict[str, dict[str, object]]:
    items_by_id: dict[str, dict[str, object]] = {}
    for it_el in items_el.findall("Item"):
        iid = it_el.attrib.get("id")
        if iid and it_el.text:
            items_by_id[iid] = parse_pob_item_block(it_el.text)
    return items_by_id


def _lookup_slot_item(
    slot_el: ET.Element, items_by_id: Mapping[str, dict[str, object]]
) -> tuple[str, dict[str, object]] | None:
    pob_slot = slot_el.attrib.get("name", "")
    iid = slot_el.attrib.get("itemId", "")
    if not iid or iid == "0":
        return None
    item = items_by_id.get(iid)
    return (pob_slot, item) if item is not None else None


def _collect_equipped_items(
    slot_parent: ET.Element,
    items_by_id: Mapping[str, dict[str, object]],
    slot_map: Mapping[str, str],
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for slot_el in slot_parent.findall("Slot"):
        found = _lookup_slot_item(slot_el, items_by_id)
        if found is None:
            continue
        pob_slot, item = found
        mapped_slot = slot_map.get(pob_slot)
        if mapped_slot:
            out.append(build_item(item, mapped_slot, SLOT_LABELS.get(mapped_slot, pob_slot)))
    return out


def _collect_swap_items(
    slot_parent: ET.Element,
    items_by_id: Mapping[str, dict[str, object]],
    swap_map: Mapping[str, tuple[str, str]],
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for slot_el in slot_parent.findall("Slot"):
        found = _lookup_slot_item(slot_el, items_by_id)
        if found is None:
            continue
        pob_slot, item = found
        swap_slot = swap_map.get(pob_slot)
        if swap_slot:
            out.append(build_item(item, swap_slot[0], swap_slot[1]))
    return out


def _squire_item_for_slot(
    slot_el: ET.Element,
    items_by_id: Mapping[str, dict[str, object]],
    slot_map: Mapping[str, str],
) -> dict[str, object] | None:
    found = _lookup_slot_item(slot_el, items_by_id)
    if found is None:
        return None
    mapped_slot = slot_map.get(found[0])
    if not mapped_slot or mapped_slot not in SQUIRE_SLOT_LABELS:
        return None
    return build_item(found[1], mapped_slot, SQUIRE_SLOT_LABELS[mapped_slot])


def _squire_items_from_set(
    squire_set: ET.Element,
    items_by_id: Mapping[str, dict[str, object]],
    slot_map: Mapping[str, str],
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for slot_el in squire_set.findall("Slot"):
        item = _squire_item_for_slot(slot_el, items_by_id, slot_map)
        if item is not None:
            out.append(item)
    return out


def _collect_squire_items(
    root: ET.Element,
    items_by_id: Mapping[str, dict[str, object]],
    slot_map: Mapping[str, str],
) -> list[dict[str, object]]:
    squire_set = find_squire_item_set(root)
    if squire_set is None:
        return []
    return _squire_items_from_set(squire_set, items_by_id, slot_map)


def parse_items_section(
    root: ET.Element,
    slot_map: Mapping[str, str],
    swap_map: Mapping[str, tuple[str, str]],
) -> ItemsSection:
    items_el = root.find("Items")
    if items_el is None:
        return ItemsSection({}, [], [], [], 1)
    items_by_id = _index_items(items_el)
    target_set = active_child_set(items_el, "ItemSet", items_el.attrib.get("activeItemSet"))
    slot_parent = target_set if target_set is not None else items_el
    return ItemsSection(
        items_by_id=items_by_id,
        equipped_items=_collect_equipped_items(slot_parent, items_by_id, slot_map),
        swap_items=_collect_swap_items(slot_parent, items_by_id, swap_map),
        squire_items=_collect_squire_items(root, items_by_id, slot_map),
        weapon_set=active_weapon_set(slot_parent.attrib),
    )


def _gem_name(gem: ET.Element, skill_label: str) -> str:
    gname = gem.attrib.get("nameSpec", "").strip()
    if gname:
        return gname
    if skill_label:
        return skill_label
    # No gem behind it: a skill granted by an item or passive, stored by internal id
    return skill_display_name(gem.attrib.get("skillId", ""))


def _has_support_id(gem: ET.Element) -> bool:
    if "support" in gem.attrib.get("gemId", "").lower():
        return True
    return "support" in gem.attrib.get("skillId", "").lower()


def _is_support_gem(gem: ET.Element, idx: int, active_name: str) -> bool:
    if _has_support_id(gem):
        return True
    return idx > 0 and bool(active_name)


def _enabled_gems(sk_el: ET.Element) -> list[ET.Element]:
    return [g for g in sk_el.findall("Gem") if g.attrib.get("enabled", "true").lower() != "false"]


def _parse_single_skill_el(sk_el: ET.Element) -> dict[str, object] | None:
    if sk_el.attrib.get("enabled", "true").lower() == "false":
        return None
    source = sk_el.attrib.get("source", "").strip()
    if source == "Thorns":
        return None
    gems = _enabled_gems(sk_el)
    return _assemble_skill_dict(gems, sk_el.attrib.get("label", "").strip(), source) if gems else None


def _consume_gem_element(
    idx: int,
    gem: ET.Element,
    skill_label: str,
    state: _SkillParseState,
    *,
    supports: list[dict[str, object]],
) -> _SkillParseState:
    gname = _gem_name(gem, skill_label)
    if not gname:
        return state
    glevel = to_number(gem.attrib.get("level"))
    gquality = to_number(gem.attrib.get("quality"))
    if not state.active_name and not _is_support_gem(gem, idx, state.active_name):
        return _SkillParseState(gname, glevel, gquality)
    supports.append({"name": gname, "icon_url": "", "level": glevel, "quality": gquality})
    return state


def _ensure_active_skill(state: _SkillParseState, supports: list[dict[str, object]]) -> _SkillParseState:
    if state.active_name or not supports:
        return state
    first = supports.pop(0)
    return _SkillParseState(
        as_str(first.get("name")),
        as_opt_number(first.get("level")),
        as_opt_number(first.get("quality")),
    )


def _assemble_skill_dict(gems: Sequence[ET.Element], skill_label: str, source: str) -> dict[str, object] | None:
    state = _SkillParseState()
    supports: list[dict[str, object]] = []
    for idx, gem in enumerate(gems):
        state = _consume_gem_element(idx, gem, skill_label, state, supports=supports)
    state = _ensure_active_skill(state, supports)
    if not state.active_name:
        return None
    return {
        "name": state.active_name,
        "icon_url": "",
        "gem_icon_url": "",
        "level": state.active_level,
        "quality": state.active_quality,
        "supports": supports,
        "source": source,
    }


def _parse_skill_candidates(candidates: Sequence[ET.Element]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for sk_el in candidates:
        item = _parse_single_skill_el(sk_el)
        if item is not None:
            out.append(item)
    return out


def parse_skills_section(root: ET.Element) -> tuple[list[dict[str, object]], list[ET.Element]]:
    skills_el = root.find("Skills")
    if skills_el is None:
        return [], []
    target_ss = active_child_set(skills_el, "SkillSet", skills_el.attrib.get("activeSkillSet"))
    skill_parent = target_ss if target_ss is not None else skills_el
    candidates = skill_parent.findall("Skill")
    return _parse_skill_candidates(candidates), candidates


def _resolve_active_spec(tree_el: ET.Element) -> ET.Element | None:
    raw_spec = tree_el.attrib.get("activeSpec", "1")
    active_spec = int(raw_spec) if raw_spec.isascii() and raw_spec.isdigit() and len(raw_spec) <= 9 else 1
    specs = tree_el.findall("Spec")
    if 0 < active_spec <= len(specs):
        return specs[active_spec - 1]
    return specs[0] if specs else None


def _resolve_class_from_spec(spec: ET.Element, tree: PassiveTreeEngine, fallback: str) -> str:
    internal_id = spec.get("classInternalId")
    if not internal_id:
        return fallback
    for entry in as_dict_list(tree.classes):
        if str(entry.get("integerId")) == internal_id:
            return as_str(entry.get("name"), fallback)
    return fallback


def _extract_weapon_set_nodes(spec: ET.Element) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for child in spec:
        match = _WS_TAG_RE.fullmatch(child.tag)
        if not match:
            continue
        ws_ids = csv_digit_ids(child.attrib.get("nodes"))
        if ws_ids:
            out[match.group(1)] = ws_ids
    return out


def _extract_attribute_overrides(spec: ET.Element) -> dict[str, list[str]]:
    override_el = spec.find("Overrides/AttributeOverride")
    if override_el is None:
        return {}
    out: dict[str, list[str]] = {}
    for key, attr in _ATTR_OVERRIDE_MAP:
        ids = csv_digit_ids(override_el.attrib.get(attr))
        if ids:
            out[key] = ids
    return out


def _jewel_from_socket(
    socket_el: ET.Element, items_by_id: Mapping[str, dict[str, object]]
) -> dict[str, object] | None:
    jewel = items_by_id.get(socket_el.attrib.get("itemId", ""))
    if not jewel:
        return None
    node_id = socket_el.attrib.get("nodeId", "").strip()
    return {**build_item(jewel, "jewel", "Jewel"), "node_id": node_id}


def _extract_jewels(spec: ET.Element, items_by_id: Mapping[str, dict[str, object]]) -> list[dict[str, object]]:
    parsed = [_jewel_from_socket(s, items_by_id) for s in spec.findall("Sockets/Socket")]
    return [j for j in parsed if j is not None]


def _classify_one_node(
    nid: str,
    node: Mapping[str, object],
    keystones: list[dict[str, object]],
    notables: list[dict[str, object]],
) -> None:
    entry: dict[str, object] = {
        "id": nid,
        "name": node.get("name"),
        "stats": as_str_list(node.get("stats")),
    }
    if node.get("isKeystone"):
        keystones.append(entry)
    elif node.get("isNotable"):
        notables.append(entry)


def _classify_passive_nodes(
    selected_ids: Sequence[str],
    tree: PassiveTreeEngine,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    keystones: list[dict[str, object]] = []
    notables: list[dict[str, object]] = []
    for nid in selected_ids:
        node = as_opt_dict(tree.nodes.get(nid))
        if node:
            _classify_one_node(nid, node, keystones, notables)
    return keystones, notables


def _extract_spec_data(
    root: ET.Element,
    tree: PassiveTreeEngine,
    items_by_id: Mapping[str, dict[str, object]],
    class_name: str,
) -> tuple[str, list[str], dict[str, list[str]], dict[str, list[str]], list[dict[str, object]]]:
    tree_el = root.find("Tree")
    spec = _resolve_active_spec(tree_el) if tree_el is not None else None
    if spec is None:
        return class_name, [], {}, {}, []
    resolved_class = _resolve_class_from_spec(spec, tree, class_name)
    selected_ids = csv_digit_ids(spec.attrib.get("nodes"))
    ws_nodes = _extract_weapon_set_nodes(spec)
    overrides = _extract_attribute_overrides(spec)
    jewels = _extract_jewels(spec, items_by_id)
    return resolved_class, selected_ids, ws_nodes, overrides, jewels


def parse_tree_section(
    root: ET.Element,
    items_by_id: Mapping[str, dict[str, object]],
    class_name: str,
    ascendancy: str,
) -> TreeSection:
    tree = get_passive_tree()
    resolved_class, raw_selected, raw_ws, overrides, jewels = _extract_spec_data(
        root, tree, items_by_id, class_name
    )
    char_tree = tree.for_character(resolved_class, ascendancy)
    selected_ids = [char_tree.canonical_id(nid) for nid in raw_selected]
    ws_nodes = {key: [char_tree.canonical_id(nid) for nid in ids] for key, ids in raw_ws.items()}
    keystones, notables = _classify_passive_nodes(selected_ids, char_tree)
    return TreeSection(
        class_name=resolved_class,
        selected_ids=selected_ids,
        keystones=keystones,
        notables=notables,
        attribute_overrides=overrides,
        jewels=jewels,
        weapon_set_nodes=ws_nodes,
    )


def _elem_attr(el: ET.Element | None, key: str) -> str:
    return el.attrib.get(key, "") if el is not None else ""


def clean_ascendancy(build_el: ET.Element | None) -> str:
    raw = _elem_attr(build_el, "ascendClassName")
    return "" if raw.lower() in {"none", ""} else raw


def _base_build_title(lead: str, first_skill: str) -> str:
    parts = [part for part in (lead, first_skill) if part]
    return " ".join(parts) if parts else "PoB2 Character"


def _format_build_title(
    ascendancy: str,
    tree_class_name: str,
    first_skill: str,
    level: str,
) -> str:
    lead = ascendancy if ascendancy else tree_class_name
    build_title = _base_build_title(lead, first_skill)
    return f"{build_title} (Lv {level})" if level else build_title


def _build_tags(tree_class_name: str, ascendancy: str, level: str) -> list[str]:
    level_tag = f"Lv {level}" if level else ""
    return [t for t in (tree_class_name, ascendancy, level_tag, "PoB2 Import") if t]


def build_metadata(
    build_el: ET.Element | None,
    tree_class_name: str,
    skills_out: Sequence[Mapping[str, object]],
) -> tuple[str, list[str]]:
    ascendancy = clean_ascendancy(build_el)
    level = _elem_attr(build_el, "level")
    first_skill = as_str(skills_out[0].get("name")) if skills_out else ""
    return _format_build_title(ascendancy, tree_class_name, first_skill, level), _build_tags(
        tree_class_name, ascendancy, level
    )


def has_extra_weapon_set(notables: Sequence[Mapping[str, object]]) -> bool:
    return any("additional Weapon Set" in stat for node in notables for stat in as_str_list(node.get("stats")))


def _read_notes_text(root: ET.Element) -> str:
    notes_el = root.find("Notes")
    if notes_el is None:
        return ""
    return (notes_el.text or "").strip()[:2000]


def read_build_header(root: ET.Element) -> tuple[ET.Element | None, str, str, str, str, str]:
    build_el = root.find("Build")
    pob_character = _elem_attr(root.find("Import"), "lastCharacterHash")
    return (
        build_el,
        _elem_attr(build_el, "className"),
        clean_ascendancy(build_el),
        _elem_attr(build_el, "level"),
        pob_character,
        _read_notes_text(root),
    )


def _active_skill_groups(skills_el: ET.Element) -> list[ET.Element]:
    active = active_child_set(skills_el, "SkillSet", skills_el.attrib.get("activeSkillSet"))
    parent = active if active is not None else skills_el
    return parent.findall("Skill")


def _valid_group_index(raw_index: str | None, count: int) -> int | None:
    index = to_number(raw_index)
    if not isinstance(index, int):
        return None
    return index if 1 <= index <= count else None


def _main_skill_gem(root: ET.Element) -> ET.Element | None:
    build_el = root.find("Build")
    skills_el = root.find("Skills")
    if build_el is None or skills_el is None:
        return None
    groups = _active_skill_groups(skills_el)
    index = _valid_group_index(build_el.attrib.get("mainSocketGroup"), len(groups))
    return groups[index - 1].find("Gem") if index is not None else None


def main_skill_name(root: ET.Element) -> str:
    """The skill PoB2 has selected as the main skill (what all its DPS numbers are about), "" when unknown."""
    gem = _main_skill_gem(root)
    return _gem_name(gem, "") if gem is not None else ""
