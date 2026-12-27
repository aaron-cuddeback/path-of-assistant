from __future__ import annotations

import functools
from collections.abc import Mapping, Sequence

from app._main_types import (
    JsonDict,
    as_bool,
    as_dict,
    as_dict_list,
    as_list,
    as_opt_dict,
    as_str,
    as_str_list,
    get_bool,
    get_str,
)
from app.item_text_table import (
    GemLocalizationTable,
    PassiveLocalizationTable,
    ReverseItemTextTable,
    load_gem_table,
    load_passive_table,
    load_reverse_table,
    localize_class_name,
    localize_item_name,
)
from app.passive_tree import get_passive_tree
from app.pob_gems import load_gems
from app.squire import (
    has_squire_build,
    is_two_handed_weapon,
    merge_squire_gear,
    merge_squire_skills,
    ordered_squire_items,
    squire_gear_from_build,
)

_ROMAN_TIERS = frozenset({"I", "II", "III", "IV", "V"})
_PASSIVE_NODE_FLAGS: tuple[tuple[str, str], ...] = (
    ("isKeystone", "keystone"),
    ("isNotable", "notable"),
    ("isJewelSocket", "jewel"),
    ("classesStart", "start"),
)


def _localize_exact_name(
    lang: str,
    name: str,
    rev: ReverseItemTextTable,
    gems: GemLocalizationTable | None,
) -> str | None:
    hit = localize_class_name(lang, name) or rev.localize_exact_name(name)
    if hit:
        return hit
    return gems.localize_exact_name(name) if gems is not None else None


def _localize_fallback_name(
    lang: str,
    name: str,
    rev: ReverseItemTextTable,
    passives: PassiveLocalizationTable,
) -> str | None:
    hit = passives.localize_name(name) or localize_item_name(lang, name)
    return hit if hit else rev.localize_name(name)


def _localize_single_name(
    lang: str,
    name: str,
    *,
    rev: ReverseItemTextTable,
    passives: PassiveLocalizationTable,
    gems: GemLocalizationTable | None,
) -> str | None:
    exact = _localize_exact_name(lang, name, rev, gems)
    if exact:
        return exact
    return _localize_fallback_name(lang, name, rev, passives)


def _differs(candidate: str | None, original: str) -> str | None:
    if candidate and candidate != original:
        return candidate
    return None


def _localize_single_stat(
    stat: str,
    *,
    rev: ReverseItemTextTable,
    passives: PassiveLocalizationTable,
) -> str | None:
    primary = _differs(rev.localize_stat(stat), stat)
    if primary is not None:
        return primary
    return _differs(passives.localize_stat(stat), stat)


def _localize_name_batch(
    lang: str,
    names: Sequence[str],
    *,
    rev: ReverseItemTextTable,
    passives: PassiveLocalizationTable,
    gems: GemLocalizationTable | None,
) -> dict[str, str]:
    unique_names = list(dict.fromkeys(names[:400]))
    localized_names = list(
        map(
            functools.partial(_localize_single_name, lang, rev=rev, passives=passives, gems=gems),
            unique_names,
        )
    )
    out: dict[str, str] = {}
    for name, localized in zip(unique_names, localized_names, strict=True):
        kept = _differs(localized, name)
        if kept is not None:
            out[name] = kept
    return out


def _localize_stat_batch(
    stats: Sequence[str],
    *,
    rev: ReverseItemTextTable,
    passives: PassiveLocalizationTable,
) -> dict[str, str]:
    out: dict[str, str] = {}
    for stat in dict.fromkeys(stats[:600]):
        localized = _localize_single_stat(stat, rev=rev, passives=passives)
        if localized is not None:
            out[stat] = localized
    return out


def localize_game_text(*, lang: str, names: Sequence[str], stats: Sequence[str]) -> JsonDict:
    """Translate English PoE 2 names and stat lines with the game's own text."""
    rev = load_reverse_table(lang)
    passives = load_passive_table(lang)
    if not rev or not passives:
        return {"names": {}, "stats": {}}
    gems = load_gem_table(lang)
    return {
        "names": _localize_name_batch(lang, names, rev=rev, passives=passives, gems=gems),
        "stats": _localize_stat_batch(stats, rev=rev, passives=passives),
    }


def _indexable_gem_key(gem: JsonDict) -> str:
    if gem.get("legacy") or gem.get("hidden"):
        return ""
    return get_str(gem, "name").strip().lower()


def _index_gems_by_lower(gems: object) -> dict[str, JsonDict]:
    by_lower: dict[str, JsonDict] = {}
    for gem in as_dict_list(gems):
        key = _indexable_gem_key(gem)
        if key:
            by_lower.setdefault(key, gem)
    return by_lower


def _find_gem_entry(clean_name: str, by_lower: Mapping[str, JsonDict]) -> JsonDict | None:
    found = by_lower.get(clean_name.lower())
    if found is not None:
        return found
    parts = clean_name.rsplit(" ", 1)
    if len(parts) == 2 and parts[1] in _ROMAN_TIERS:
        return by_lower.get(parts[0].lower())
    return None


def _localize_gem_texts(
    clean_name: str,
    raw_desc: str,
    raw_effects: list[str],
    gtable: GemLocalizationTable | None,
) -> tuple[str | None, str, list[str]]:
    if gtable is None:
        return None, raw_desc, raw_effects
    effects = list(map(gtable.localize_stat, raw_effects))
    desc = gtable.localize_description(raw_desc)
    return _differs(gtable.localize_name(clean_name), clean_name), desc, effects


def _format_gem_entry(
    clean_name: str,
    gem: JsonDict,
    gtable: GemLocalizationTable | None,
) -> JsonDict:
    raw_effects = as_str_list(gem.get("effects"))[:10]
    shown_loc, desc, effects = _localize_gem_texts(clean_name, get_str(gem, "description"), raw_effects, gtable)
    return {
        "name": clean_name,
        "localized_name": shown_loc,
        "support": get_bool(gem, "support"),
        "tags": get_str(gem, "tags"),
        "weapon": get_str(gem, "weapon"),
        "description": desc,
        "effects": effects,
    }


def _resolve_single_gem(
    raw_name: str,
    *,
    by_lower: Mapping[str, JsonDict],
    gtable: GemLocalizationTable | None,
) -> JsonDict | None:
    clean = (raw_name or "").strip()
    gem = _find_gem_entry(clean, by_lower) if clean else None
    return _format_gem_entry(clean, gem, gtable) if gem is not None else None


def _optional_gem_table(lang: str) -> GemLocalizationTable | None:
    if lang and lang.lower() != "en":
        return load_gem_table(lang)
    return None


def _collect_resolved_gems(
    names: Sequence[str],
    by_lower: Mapping[str, JsonDict],
    gtable: GemLocalizationTable | None,
) -> dict[str, JsonDict]:
    out: dict[str, JsonDict] = {}
    for raw_name in dict.fromkeys(names[:120]):
        entry = _resolve_single_gem(raw_name, by_lower=by_lower, gtable=gtable)
        if entry is not None:
            out[raw_name] = entry
    return out


def fetch_gem_details(*, names: Sequence[str], lang: str) -> JsonDict:
    """Return PoB2 gem descriptions & effects with optional localization."""
    gems = load_gems()
    if not gems:
        return {"gems": {}}
    by_lower = _index_gems_by_lower(gems)
    gtable = _optional_gem_table(lang)
    return {"gems": _collect_resolved_gems(names, by_lower, gtable)}


def _passive_node_type(node: JsonDict) -> str:
    for flag, label in _PASSIVE_NODE_FLAGS:
        if node.get(flag):
            return label
    return "small"


def _localize_passive_fields(
    en_name: str,
    raw_stats: list[str],
    ptable: PassiveLocalizationTable | None,
) -> tuple[list[str], str | None]:
    if ptable is None:
        return raw_stats, None
    loc_stats = list(map(ptable.localize_stat, raw_stats))
    return loc_stats, _differs(ptable.localize_name(en_name), en_name)


def _is_drawable_passive_node(node: JsonDict) -> bool:
    if node.get("isOnlyImage") or node.get("ascendancyName"):
        return False
    return node.get("x") is not None and node.get("y") is not None


def _format_passive_node(
    nid: str,
    node: JsonDict,
    ptable: PassiveLocalizationTable | None,
) -> JsonDict | None:
    if not _is_drawable_passive_node(node):
        return None
    en_name = get_str(node, "name")
    loc_stats, loc_name = _localize_passive_fields(en_name, as_str_list(node.get("stats"))[:4], ptable)
    entry: JsonDict = {
        "id": nid,
        "x": node.get("x"),
        "y": node.get("y"),
        "t": _passive_node_type(node),
        "n": en_name,
        "s": loc_stats,
    }
    if loc_name:
        entry["ln"] = loc_name
    return entry


def _record_passive_edge(
    nid: str,
    nb: str,
    *,
    valid_ids: set[str],
    seen: set[tuple[str, str]],
    out: list[list[str]],
) -> None:
    if nb not in valid_ids:
        return
    edge = (nid, nb) if nid < nb else (nb, nid)
    if edge not in seen:
        seen.add(edge)
        out.append([edge[0], edge[1]])


def _collect_passive_edges(
    nodes: Mapping[str, object],
    valid_ids: set[str],
) -> list[list[str]]:
    seen_edges: set[tuple[str, str]] = set()
    edges_out: list[list[str]] = []
    for nid in valid_ids:
        neighbors = as_str_list(as_dict(nodes.get(nid)).get("neighbors"))
        for nb in neighbors:
            _record_passive_edge(nid, nb, valid_ids=valid_ids, seen=seen_edges, out=edges_out)
    return edges_out


def _optional_passive_table(lang: str) -> PassiveLocalizationTable | None:
    if lang and lang.lower() != "en":
        return load_passive_table(lang)
    return None


def _collect_passive_nodes(
    tree_nodes: Mapping[str, object],
    ptable: PassiveLocalizationTable | None,
) -> tuple[list[JsonDict], set[str], dict[str, object]]:
    nodes_out: list[JsonDict] = []
    valid_ids: set[str] = set()
    raw_nodes: dict[str, object] = {}
    for nid_obj, node_obj in tree_nodes.items():
        nid = as_str(nid_obj)
        raw_nodes[nid] = node_obj
        entry = _format_passive_node(nid, as_dict(node_obj), ptable)
        if entry is not None:
            valid_ids.add(nid)
            nodes_out.append(entry)
    return nodes_out, valid_ids, raw_nodes


def build_passive_tree_layout(*, class_name: str, ascendancy: str, lang: str) -> JsonDict:
    """Return compact x/y coordinates, types, and edges for the interactive Passive Skill Tree."""
    tree = get_passive_tree().for_character(class_name, ascendancy)
    ptable = _optional_passive_table(lang)
    nodes_out, valid_ids, raw_nodes = _collect_passive_nodes(tree.nodes, ptable)
    return {
        "version": tree.version,
        "nodes": nodes_out,
        "edges": _collect_passive_edges(raw_nodes, valid_ids),
    }


def _clear_slot_override(gear: JsonDict, build_gear: Mapping[str, object], slot_name: str) -> None:
    if slot_name in build_gear:
        gear[slot_name] = None
    else:
        gear.pop(slot_name, None)


def _clear_main_if_two_handed(gear: JsonDict, build_gear: Mapping[str, object], loaded_build: JsonDict | None) -> None:
    current_main = as_opt_dict(as_dict(merge_squire_gear(loaded_build, gear)).get("mainHand"))
    if is_two_handed_weapon(current_main):
        _clear_slot_override(gear, build_gear, "mainHand")


def apply_squire_weapon_rules(
    gear: JsonDict,
    *,
    loaded_build: JsonDict | None,
    resolved_slot: str,
    item: object,
) -> None:
    """Keep 2H weapon and off-hand mutually exclusive on Squire."""
    build_gear = as_dict(squire_gear_from_build(loaded_build))
    if resolved_slot == "mainHand":
        if is_two_handed_weapon(as_opt_dict(item)):
            _clear_slot_override(gear, build_gear, "offHand")
    elif resolved_slot == "offHand":
        _clear_main_if_two_handed(gear, build_gear, loaded_build)


def apply_squire_delete(
    gear: JsonDict,
    *,
    loaded_build: JsonDict | None,
    slot: str | None,
) -> JsonDict:
    build_gear = as_dict(squire_gear_from_build(loaded_build))
    if slot:
        updated = dict(gear)
        _clear_slot_override(updated, build_gear, slot.strip())
        return updated
    cleared: JsonDict = {name: None for name in build_gear}
    if "_skills" in gear:
        cleared["_skills"] = gear.get("_skills")
    return cleared


def _is_squire_available(
    loaded_build: JsonDict | None,
    items: list[object],
    skills: list[object],
    has_overrides: bool,
) -> bool:
    if as_bool(has_squire_build(loaded_build)) or bool(items):
        return True
    return bool(skills) or has_overrides


def build_squire_payload(loaded_build: JsonDict | None, raw_stored: JsonDict) -> JsonDict:
    merged = merge_squire_gear(loaded_build, raw_stored)
    skills = as_list(merge_squire_skills(loaded_build, raw_stored))
    items = as_list(ordered_squire_items(merged))
    has_overrides = bool(raw_stored)
    return {
        "items": items,
        "skills": skills,
        "has_overrides": has_overrides,
        "available": _is_squire_available(loaded_build, items, skills, has_overrides),
    }
