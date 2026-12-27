from __future__ import annotations

import collections
import logging
import re
from collections.abc import Callable
from pathlib import Path

from app import passive_tree as _passive_tree_mod
from app._agent_types import (
    DictList,
    ObjDict,
    ObjMap,
    StrList,
    as_dict_list,
    as_int,
    as_obj_dict,
    as_obj_list,
    as_str_list,
    as_str_list_map,
    dict_str,
    is_obj_dict,
    is_obj_mapping,
    is_real_number,
)
from app.passive_tree import PassiveTreeEngine
from app.pob_details import build_details
from app.pob_parser import passives_in_use, weapon_set_node_ids

logger = logging.getLogger(__name__)

# The Build Memory window stops typing at the same length (NOTES_MAX in BuildMemoryModal.tsx)
MEMORY_NOTES_MAX_CHARS = 2000

# PoB2's own pseudo-skills (how it calculates Thorns damage), not skills the character has
INTERNAL_SKILL_IDS = frozenset({"ThornsPlayer"})
_INTERNAL_SKILL_ID_RE = re.compile(r"^[A-Z][A-Za-z0-9]*Player$")

_MEMORY_CONTENT_KEYS = (
    "class_name",
    "ascendancy",
    "level_or_stage",
    "main_skills",
    "equipped_items",
    "passive_nodes",
    "notes",
)
_DEFENCE_FIELDS: tuple[tuple[str, str], ...] = (
    ("Life", "life"),
    ("ES", "energy_shield"),
    ("Mana", "mana"),
    ("Spirit", "spirit"),
    ("Armour", "armour"),
    ("Evasion", "evasion"),
    ("Block", "block_chance"),
    ("EHP", "ehp"),
)
_RES_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("Fire", "fire", "fire_overcap"),
    ("Cold", "cold", "cold_overcap"),
    ("Lightning", "lightning", "lightning_overcap"),
    ("Chaos", "chaos", "chaos_overcap"),
)
_ATTR_FIELDS: tuple[tuple[str, str], ...] = (("Str", "str"), ("Dex", "dex"), ("Int", "int"))
_VARIANT_INDEX_KEYS = ("active_variant_idx", "active_variant_index", "activeVariantIdx")
_SNAPSHOT_ITEM_KEYS = ("modifiers", "runes", "rune_mods", "sockets")
_SNAPSHOT_PASSIVE_KEYS = ("attribute_overrides", "jewels", "weapon_set_nodes", "active_weapon_set")
_EXCLUDED_CONFIG_FLAGS = frozenset({"resistancePenalty", "enemyLevel", "enemyIsBoss"})

# How much of the gear and the guide notes is written, from everything down to item names only:
# (own mods per item, rune mods per item, guide note characters). The first step that fits is used.
BUILD_DETAIL_STEPS: tuple[tuple[int, int, int], ...] = (
    (10, 6, 1200),
    (10, 6, 400),
    (8, 6, 400),
    (6, 4, 0),
    (4, 3, 0),
    (2, 2, 0),
    (0, 0, 0),
)

_TREE_ERRORS = (OSError, ValueError, KeyError, LookupError)


def _memory_has_content(mem: ObjMap) -> bool:
    return any(mem.get(key) for key in _MEMORY_CONTENT_KEYS)


def _memory_identity_line(mem: ObjMap) -> str | None:
    parts = [str(mem[k]) for k in ("class_name", "ascendancy", "level_or_stage") if mem.get(k)]
    return "- **Character:** " + " / ".join(parts) if parts else None


def _memory_notes_line(mem: ObjMap) -> str | None:
    notes = str(mem.get("notes") or "").strip()
    if not notes:
        return None
    cut = " ... [notes trimmed]" if len(notes) > MEMORY_NOTES_MAX_CHARS else ""
    return f"- **Notes:** {notes[:MEMORY_NOTES_MAX_CHARS]}{cut}"


def _append_if_present(lines: StrList, line: str | None) -> None:
    if line:
        lines.append(line)


def _memory_item_name(item: ObjMap) -> str:
    return dict_str(item, "name") or dict_str(item, "base_type", "Item")


def _memory_item_dps(item: ObjMap) -> str:
    total_dps = as_obj_dict(item.get("dps")).get("total_dps")
    return f" [DPS: {total_dps}]" if total_dps else ""


def _memory_item_mods(item: ObjMap) -> str:
    mods = [str(m) for m in as_obj_list(item.get("mods"))[:5]]
    return (" — " + "; ".join(mods)) if mods else ""


def _format_memory_item(raw_item: object) -> str:
    if not is_obj_dict(raw_item):
        return f"  - {raw_item}"
    item = as_obj_dict(raw_item)
    rarity = dict_str(item, "rarity")
    return f"  - {_memory_item_name(item)} ({rarity}){_memory_item_dps(item)}{_memory_item_mods(item)}"


def _memory_joined_line(mem: ObjMap, key: str, label: str, limit: int) -> str | None:
    values = as_obj_list(mem.get(key))
    if not values:
        return None
    return f"- **{label}:** " + ", ".join(str(v) for v in values[:limit])


def _memory_item_lines(mem: ObjMap) -> StrList:
    items = as_obj_list(mem.get("equipped_items"))
    if not items:
        return []
    return ["- **Equipped Items:**", *(_format_memory_item(it) for it in items[:15])]


def _memory_list_lines(mem: ObjMap) -> StrList:
    lines: StrList = []
    _append_if_present(lines, _memory_joined_line(mem, "main_skills", "Main Skills", 12))
    _append_if_present(lines, _memory_joined_line(mem, "passive_nodes", "Notable/Keystone Passives", 25))
    lines.extend(_memory_item_lines(mem))
    return lines


def _trim_memory_block(block: str, max_chars: int) -> str:
    if len(block) > max_chars:
        return block[: max_chars - 20].rstrip() + "\n... [memory trimmed]"
    return block


def format_character_memory(mem: ObjMap | None, max_chars: int = 5200) -> str:
    if not mem or not _memory_has_content(mem):
        return ""
    lines: StrList = ["## PINNED CHARACTER & BUILD MEMORY (ALWAYS REMEMBER THIS CHARACTER)"]
    _append_if_present(lines, _memory_identity_line(mem))
    # Before the long lists: the player wrote these, and the end of the block is what gets trimmed
    _append_if_present(lines, _memory_notes_line(mem))
    lines.extend(_memory_list_lines(mem))
    return _trim_memory_block("\n".join(lines), max_chars)


def main_skill_note(loaded_build: ObjMap) -> StrList:
    """Which skill every DPS number of this build is about, and that the app chose it when it did."""
    auto = as_obj_dict(loaded_build.get("auto_main_skill"))
    skill = dict_str(auto, "skill")
    if skill:
        selected = dict_str(auto, "selected", "another one")
        return [
            f"- **DPS is for:** {skill}. In PoB2 the main skill is {selected}, which deals "
            f"no damage, so the app calculates every DPS number with {skill}. Work with these numbers; say once, in "
            "one short sentence, which skill they are for, and that selecting another damage skill in PoB2 and syncing changes it."
        ]
    main_skill = dict_str(loaded_build, "main_skill")
    return [f"- **DPS is for:** {main_skill}"] if main_skill else []


def _format_dps_number(dps: object) -> str:
    if isinstance(dps, float):
        return f"{dps:,.1f}"
    if isinstance(dps, int) and not isinstance(dps, bool):
        return f"{dps:,}"
    return str(dps)


def _format_dps_value(dps: object, dps_source: object) -> str:
    src = f" ({dps_source})" if dps_source else ""
    return f"DPS: {_format_dps_number(dps)}{src}"


def _format_crit_multiplier(crit_multi: object) -> str | None:
    if not is_real_number(crit_multi):
        return None
    # PoB2 stores the multiplier itself: 2 means a critical hit deals 200% (+100% Critical Damage Bonus)
    percent = crit_multi * 100 if crit_multi < 20 else crit_multi
    return f"Crit Damage: {percent:g}% of a hit (+{percent - 100:g}% Critical Damage Bonus)"


def _format_barrage_note(no_barrage: object) -> str | None:
    if not (no_barrage and is_real_number(no_barrage)):
        return None
    return (
        f"DPS without Barrage: {no_barrage:,.1f} (PoB2 counts Barrage's repeats on every shot and "
        "ignores its cooldown, so the DPS above is an upper bound; sustained DPS lies between the two)"
    )


def _offence_dps_parts(off: ObjMap) -> StrList:
    parts: StrList = []
    if off.get("dps") is not None:
        parts.append(_format_dps_value(off.get("dps"), off.get("dps_source")))
    _append_if_present(parts, _format_barrage_note(off.get("dps_without_barrage")))
    return parts


def _offence_rate_parts(off: ObjMap) -> StrList:
    parts: StrList = []
    for key, label, suffix in (("speed", "Rate", "/s"), ("crit_chance", "Crit", "%")):
        if off.get(key) is not None:
            parts.append(f"{label}: {off[key]}{suffix}")
    return parts


def _offence_crit_hit_parts(off: ObjMap) -> StrList:
    parts: StrList = []
    _append_if_present(parts, _format_crit_multiplier(off.get("crit_multiplier")))
    if off.get("hit_chance") is not None:
        parts.append(f"Hit: {off['hit_chance']}%")
    return parts


def _format_offence_parts(off: ObjMap) -> StrList:
    return [*_offence_dps_parts(off), *_offence_rate_parts(off), *_offence_crit_hit_parts(off)]


def _format_defence_num(val: object) -> str:
    if is_real_number(val) and val >= 1000:
        return f"{val:,.0f}"
    return f"{val}"


def _format_defence_entry(defn: ObjMap, label: str, key: str) -> str | None:
    val = defn.get(key)
    if val is None or val == 0:
        return None
    suffix = "%" if key == "block_chance" else ""
    return f"{label}: {_format_defence_num(val)}{suffix}"


def _format_defence_parts(defn: ObjMap) -> StrList:
    parts: StrList = []
    for label, key in _DEFENCE_FIELDS:
        _append_if_present(parts, _format_defence_entry(defn, label, key))
    return parts


def _format_resistance_entry(res: ObjMap, label: str, key: str, oc_key: str) -> str | None:
    val = res.get(key)
    if val is None:
        return None
    oc = res.get(oc_key)
    if is_real_number(oc) and oc > 0:
        return f"{label}: {val}% (+{oc}% overcap)"
    return f"{label}: {val}%"


def _format_resistance_parts(res: ObjMap) -> StrList:
    parts: StrList = []
    for label, key, oc_key in _RES_FIELDS:
        _append_if_present(parts, _format_resistance_entry(res, label, key, oc_key))
    return parts


def _format_attribute_parts(attrs: ObjMap) -> StrList:
    return [f"{label}: {attrs[key]}" for label, key in _ATTR_FIELDS if attrs.get(key) is not None]


def _config_scalar_parts(pob_config: ObjMap) -> StrList:
    parts: StrList = []
    if pob_config.get("resistance_penalty") is not None:
        parts.append(f"Res Penalty: {pob_config['resistance_penalty']}%")
    if pob_config.get("enemy_level") is not None:
        parts.append(f"Enemy Lv: {pob_config['enemy_level']}")
    if pob_config.get("enemy_is_boss"):
        parts.append(f"Boss: {pob_config['enemy_is_boss']}")
    return parts


def _is_extra_config_flag(key: str, val: object) -> bool:
    return val is True and key not in _EXCLUDED_CONFIG_FLAGS


def _config_flag_parts(pob_config: ObjMap) -> StrList:
    inputs = as_obj_dict(pob_config.get("inputs"))
    extra_flags = [k for k, v in inputs.items() if _is_extra_config_flag(k, v)][:8]
    return ["Flags: " + ", ".join(extra_flags)] if extra_flags else []


def _format_pob_config_parts(pob_config: ObjMap) -> StrList:
    return [*_config_scalar_parts(pob_config), *_config_flag_parts(pob_config)]


def _append_stat_section(lines: StrList, heading: str, parts: StrList) -> None:
    if parts:
        lines.append(f"- **{heading}:** " + " | ".join(parts))


def _append_pob_stats_sections(lines: StrList, pob_stats: ObjMap | None) -> None:
    if not pob_stats:
        return
    _append_stat_section(lines, "Offence", _format_offence_parts(as_obj_dict(pob_stats.get("offence"))))
    _append_stat_section(lines, "Defence & Pools", _format_defence_parts(as_obj_dict(pob_stats.get("defence"))))
    _append_stat_section(
        lines,
        "Resistances (incl. PoB2 Act penalty)",
        _format_resistance_parts(as_obj_dict(pob_stats.get("resistances"))),
    )
    _append_stat_section(lines, "Attributes", _format_attribute_parts(as_obj_dict(pob_stats.get("attributes"))))


def _append_pob_config_section(lines: StrList, pob_config: ObjMap | None) -> None:
    if pob_config:
        _append_stat_section(lines, "PoB2 Config", _format_pob_config_parts(pob_config))


def format_pob_calculated_stats(pob_stats: ObjMap | None, pob_config: ObjMap | None) -> StrList:
    if not pob_stats and not pob_config:
        return []
    lines: StrList = [
        "\n### PoB2 Calculated Stats (Authoritative — datamined & computed by Path of Building 2; use these directly instead of manually summing resistances/DPS)"
    ]
    _append_pob_stats_sections(lines, pob_stats)
    _append_pob_config_section(lines, pob_config)
    return lines


def _is_plain_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _variant_at(variants: DictList, idx: object) -> ObjDict | None:
    if isinstance(idx, int) and _is_plain_int(idx) and 0 <= idx < len(variants):
        return variants[idx]
    return None


def _pick_variant_by_index(build: ObjMap, variants: DictList) -> ObjDict | None:
    for key in _VARIANT_INDEX_KEYS:
        picked = _variant_at(variants, build.get(key))
        if picked is not None:
            return picked
    return None


def _pick_variant_by_key(variants: DictList, field: str, wanted: object) -> ObjDict | None:
    if not wanted:
        return None
    return next((v for v in variants if v.get(field) == wanted), None)


def _select_active_variant(base: ObjMap, variants: DictList) -> ObjDict:
    by_idx = _pick_variant_by_index(base, variants)
    if by_idx is not None:
        return by_idx
    by_id = _pick_variant_by_key(variants, "id", base.get("active_variant_id"))
    if by_id is not None:
        return by_id
    by_title = _pick_variant_by_key(variants, "title", base.get("active_variant_title"))
    return by_title if by_title is not None else variants[0]


def _or_empty_list(val: object) -> object:
    return val if val else []


def _or_empty_dict(val: object) -> object:
    return val if val else {}


def _flattened_variant_payload(base: ObjDict, active: ObjDict) -> ObjDict:
    title = dict_str(base, "active_variant_title") or dict_str(active, "title")
    return {
        **base,
        "active_variant_title": title,
        "items": _or_empty_list(active.get("items")),
        "skills": _or_empty_list(active.get("skills")),
        "passives": _or_empty_dict(active.get("passives")),
        "swap_items": _or_empty_list(active.get("swap_items")),
    }


def flatten_loaded_build(loaded_build: ObjMap) -> ObjDict:
    """Accept both build shapes a client can send (flattened or variants[n])."""
    base = dict(loaded_build)
    if any(base.get(key) for key in ("items", "skills", "passives")):
        return base
    variants = as_dict_list(base.get("variants"))
    if not variants:
        return base
    return _flattened_variant_payload(base, _select_active_variant(base, variants))


def skill_name(raw: object) -> str:
    """A skill's display name; builds stored before naming granted skills hold ids like 'ManaDrainPlayer'."""
    name = str(raw or "").strip()[:80]
    if _INTERNAL_SKILL_ID_RE.match(name):
        name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name[: -len("Player")]).strip() or name
    return name


def _gem_level_bit(gem: ObjMap) -> str | None:
    level = gem.get("level")
    if is_real_number(level) and level > 1:
        return f"Lv {int(level)}"
    return None


def _gem_quality_bit(gem: ObjMap) -> str | None:
    quality = gem.get("quality")
    if is_real_number(quality) and quality > 0:
        return f"{int(quality)}% quality"
    return None


def gem_label(gem: ObjMap, fallback: str) -> str:
    """'Lightning Arrow (Lv 7, 12% quality)'. Level 1 with no quality adds nothing, so it is left out."""
    name = skill_name(gem.get("name")) or fallback
    bits: StrList = []
    _append_if_present(bits, _gem_level_bit(gem))
    _append_if_present(bits, _gem_quality_bit(gem))
    return f"{name} ({', '.join(bits)})" if bits else name


def _skill_source_suffix(sk: ObjMap) -> str:
    source = str(sk.get("source") or "")
    if source.startswith("Item:"):
        return f" (granted by {source.rsplit(':', 1)[-1][:60]})"
    return ""


def _skill_support_labels(sk: ObjMap) -> StrList:
    return [gem_label(sub, "") for sub in as_dict_list(sk.get("supports"))[:8] if sub.get("name")]


def _format_single_skill(sk: ObjMap) -> str:
    label = gem_label(sk, "Skill") + _skill_source_suffix(sk)
    supports = _skill_support_labels(sk)
    return f"- **{label}**: {', '.join(supports)}" if supports else f"- **{label}**"


def _visible_skills(skills: object) -> DictList:
    return [sk for sk in as_dict_list(skills) if str(sk.get("name") or "") not in INTERNAL_SKILL_IDS][:14]


def format_skills(skills: object) -> StrList:
    out = [_format_single_skill(sk) for sk in _visible_skills(skills)]
    return ["\n### Skills & Supports (gem level shown when above 1)", *out] if out else []


_BLOCKED_MAIN_NODE_FLAGS = ("isOnlyImage", "ascendancyName", "isQuestReward")


def _is_blocked_main_node(node: ObjMap) -> bool:
    return any(node.get(flag) for flag in _BLOCKED_MAIN_NODE_FLAGS)


def is_traversable_main(tree: PassiveTreeEngine, nid: str) -> bool:
    """Public-attribute equivalent of PassiveTreeEngine._is_traversable_main."""
    node = tree.nodes.get(nid)
    if not node:
        return False
    return not _is_blocked_main_node(node)


def _load_passive_tree() -> PassiveTreeEngine | None:
    try:
        return _passive_tree_mod.get_passive_tree()
    except _TREE_ERRORS as exc:
        logger.warning("Passive tree unavailable: %s", exc)
        return None


def _filter_traversable_main(tree: PassiveTreeEngine, ids: StrList) -> StrList:
    canonical_ids = [tree.canonical_id(nid) for nid in ids]
    return [nid for nid in dict.fromkeys(canonical_ids) if is_traversable_main(tree, nid)]


def main_tree_node_ids(selected_ids: object) -> StrList:
    """The allocated ids a passive route can start from (main tree, known to the local tree data)."""
    ids = as_str_list(selected_ids)
    if not ids:
        return []
    tree = _load_passive_tree()
    if tree is None:
        return []
    return _filter_traversable_main(tree, ids)


def _format_single_named_node(node: ObjMap) -> str:
    name = str(node.get("name") or "")[:80]
    stats = "; ".join(str(st)[:160] for st in as_obj_list(node.get("stats"))[:5])
    return f"{name} [{stats}]" if stats else name


def _format_named_nodes(nodes: DictList, limit: int) -> str:
    parts = [_format_single_named_node(node) for node in nodes[:limit]]
    if len(nodes) > limit:
        parts.append(f"(+{len(nodes) - limit} more)")
    return " | ".join(parts)


def _append_named_section(out: StrList, label: str, nodes: DictList, limit: int) -> None:
    if nodes:
        out.append(f"- **{label}:** " + _format_named_nodes(nodes, limit))


def _named_passives_in_use(passives: ObjDict, kind: str) -> DictList:
    return [as_obj_dict(node) for node in passives_in_use(passives, kind) if node.get("name")]


def _format_partial_passive_tree(passives: ObjDict) -> StrList:
    keystones = _named_passives_in_use(passives, "keystones")
    notables = _named_passives_in_use(passives, "notables")
    if not keystones and not notables:
        return []
    out: StrList = ["\n### Passive Tree (partial: only keystones and notables are known for this build)"]
    _append_named_section(out, "Keystones", keystones, 12)
    _append_named_section(out, "Notables", notables, 40)
    return out


def _summarize_inactive_sets(
    tree: PassiveTreeEngine,
    ws_ids: dict[str, StrList],
    overrides: dict[str, StrList] | None,
    *,
    active_set: str,
) -> dict[str, ObjDict]:
    inactive: dict[str, ObjDict] = {}
    for key, ids in sorted(ws_ids.items()):
        if key != active_set:
            inactive[key] = as_obj_dict(tree.summarize_allocated(ids, overrides))
    return inactive


def _summary_all_unknown(summary: ObjDict | None) -> bool:
    return summary is not None and as_int(summary.get("unknown")) >= as_int(summary.get("total"))


def _summarize_tree_passives(
    counted_ids: StrList,
    ws_ids: dict[str, StrList],
    overrides: dict[str, StrList] | None,
    *,
    active_set: str,
    class_name: str,
    ascendancy: str,
) -> tuple[PassiveTreeEngine | None, ObjDict | None, dict[str, ObjDict]]:
    tree: PassiveTreeEngine | None = None
    summary: ObjDict | None = None
    inactive: dict[str, ObjDict] = {}
    try:
        tree = _passive_tree_mod.get_passive_tree().for_character(class_name, ascendancy)
        summary = as_obj_dict(tree.summarize_allocated(counted_ids, overrides))
        inactive = _summarize_inactive_sets(tree, ws_ids, overrides, active_set=active_set)
    except _TREE_ERRORS as exc:
        logger.warning("Passive tree summary failed: %s", exc)
    return tree, summary, inactive


def _compute_passive_summaries(
    passives: ObjMap,
    counted_ids: StrList,
    ws_ids: dict[str, StrList],
    *,
    active_set: str,
    class_name: str,
    ascendancy: str,
) -> tuple[PassiveTreeEngine | None, ObjDict | None, dict[str, ObjDict]]:
    if not passives.get("selected_ids"):
        return None, None, {}
    overrides = as_str_list_map(passives.get("attribute_overrides")) or None
    tree, summary, inactive = _summarize_tree_passives(
        counted_ids,
        ws_ids,
        overrides,
        active_set=active_set,
        class_name=class_name,
        ascendancy=ascendancy,
    )
    return tree, (None if _summary_all_unknown(summary) else summary), inactive


def _inactive_ws_overhead(
    tree: PassiveTreeEngine,
    ws_ids: dict[str, StrList],
    inactive_summaries: dict[str, ObjDict],
    *,
    active_set: str,
) -> int:
    # Like PoB2: the sets are paid for side by side, so the larger one decides the points spent
    active_points = as_int(tree.summarize_allocated(ws_ids.get(active_set) or []).get("passive_points"))
    max_inactive = max(as_int(s.get("passive_points")) for s in inactive_summaries.values())
    return max(0, max_inactive - active_points)


def _total_passive_points(
    tree: PassiveTreeEngine | None,
    summary: ObjMap,
    ws_ids: dict[str, StrList],
    inactive_summaries: dict[str, ObjDict],
    *,
    active_set: str,
) -> int:
    points = as_int(summary.get("passive_points"))
    if inactive_summaries and tree is not None:
        points += _inactive_ws_overhead(tree, ws_ids, inactive_summaries, active_set=active_set)
    return points


def _format_passive_header(points: int, asc_points: int) -> str:
    spent = f"{points} passive point{'' if points == 1 else 's'}"
    if asc_points:
        spent += f" + {asc_points} ascendancy point{'' if asc_points == 1 else 's'}"
    return (
        f"\n### Passive Tree ({spent} spent; the free class and ascendancy start nodes are not counted. "
        "This is the complete list, anything not listed here is NOT allocated)"
    )


def _small_passive_label(entry: ObjMap) -> str:
    count = as_int(entry.get("count"))
    if count > 1:
        return f"{entry.get('name')} x{count}"
    return str(entry.get("name"))


def _small_entries_line(summary: ObjMap) -> str | None:
    small_entries = as_dict_list(summary.get("small"))
    if not small_entries:
        return None
    return "- **Small passives:** " + ", ".join(_small_passive_label(e) for e in small_entries[:40])


def _small_totals_line(summary: ObjMap) -> str | None:
    small_totals = as_str_list(summary.get("small_totals"))
    if not small_totals:
        return None
    return "- **Small passives add up to:** " + "; ".join(small_totals[:40])


def _format_small_passives(summary: ObjMap) -> StrList:
    out: StrList = []
    _append_if_present(out, _small_entries_line(summary))
    _append_if_present(out, _small_totals_line(summary))
    return out


def _format_inactive_ws_line(key: str, ws_summary: ObjMap) -> str | None:
    named_nodes = as_dict_list(ws_summary.get("keystones")) + as_dict_list(ws_summary.get("notables"))
    details: StrList = []
    if named_nodes:
        details.append(_format_named_nodes(named_nodes, 20))
    totals = as_str_list(ws_summary.get("small_totals"))
    if totals:
        details.append("small passives add up to: " + "; ".join(totals[:20]))
    if not details:
        return None
    return f"- **Weapon Set {key} only:** " + " — ".join(details)


def _ws_status_part(key: str, count: int, active_set: str) -> str:
    status = "active, included above" if key == active_set else "NOT included above; they apply after a weapon swap"
    return f"Set {key}: {count} nodes ({status})"


def _append_inactive_ws_lines(out: StrList, inactive_summaries: dict[str, ObjDict]) -> None:
    for key, ws_summary in inactive_summaries.items():
        _append_if_present(out, _format_inactive_ws_line(key, ws_summary))


def _format_weapon_set_lines(
    ws_ids: dict[str, StrList],
    inactive_summaries: dict[str, ObjDict],
    active_set: str,
) -> StrList:
    if not ws_ids:
        return []
    parts = [_ws_status_part(key, len(ws_ids[key]), active_set) for key in sorted(ws_ids)]
    out: StrList = ["- **Weapon set passives:** " + " | ".join(parts)]
    _append_inactive_ws_lines(out, inactive_summaries)
    return out


def _jewel_sockets_line(passives: ObjMap, summary: ObjMap) -> str | None:
    jewel_sockets = as_int(summary.get("jewel_sockets"))
    if not jewel_sockets:
        return None
    socketed = len(as_dict_list(passives.get("jewels")))
    filled = f" ({socketed} with a jewel, listed under Gear)" if socketed else ""
    return f"- **Jewel sockets allocated:** {jewel_sockets}{filled}"


def _allocated_ids_line(selected_ids: StrList, *, has_inactive: bool) -> str | None:
    main_ids = main_tree_node_ids(selected_ids)
    if not main_ids:
        return None
    extra = "; includes the nodes of every weapon set" if has_inactive else ""
    return (
        "- **Allocated node ids** (main tree; pass as they are to `tree-path --allocated` / "
        f"`tree-nearby --allocated`{extra}): " + ",".join(main_ids)
    )


def _unknown_nodes_line(summary: ObjMap) -> str | None:
    unknown = as_int(summary.get("unknown"))
    if not unknown:
        return None
    return f"- ({unknown} allocated node ids are not in the local tree data; update the tree data to see them)"


def _format_passive_footer(
    passives: ObjMap,
    summary: ObjMap,
    selected_ids: StrList,
    *,
    has_inactive: bool,
) -> StrList:
    out: StrList = []
    _append_if_present(out, _jewel_sockets_line(passives, summary))
    _append_if_present(out, _allocated_ids_line(selected_ids, has_inactive=has_inactive))
    _append_if_present(out, _unknown_nodes_line(summary))
    return out


def _first_ascendancy_name(asc_nodes: DictList) -> str:
    for node in asc_nodes:
        name = dict_str(node, "ascendancy")
        if name:
            return name
    return ""


def _ascendancy_section_line(summary: ObjMap) -> str | None:
    asc_nodes = as_dict_list(summary.get("ascendancy"))
    if not asc_nodes:
        return None
    asc_name = _first_ascendancy_name(asc_nodes)
    label = f"Ascendancy ({asc_name})" if asc_name else "Ascendancy"
    return f"- **{label}:** " + _format_named_nodes(asc_nodes, 16)


def _format_named_passive_sections(summary: ObjMap) -> StrList:
    out: StrList = []
    _append_if_present(out, _ascendancy_section_line(summary))
    _append_named_section(out, "Keystones", as_dict_list(summary.get("keystones")), 12)
    _append_named_section(out, "Notables", as_dict_list(summary.get("notables")), 60)
    return out


def _inactive_ws_node_ids(ws_ids: dict[str, StrList], active_set: str) -> set[str]:
    inactive_ids: set[str] = set()
    for key, ids in ws_ids.items():
        if key != active_set:
            inactive_ids.update(ids)
    return inactive_ids


def _counted_passive_ids(selected_ids: StrList, ws_ids: dict[str, StrList], active_set: str) -> StrList:
    inactive_ids = _inactive_ws_node_ids(ws_ids, active_set)
    return [nid for nid in selected_ids if nid not in inactive_ids]


def format_passive_tree(
    passives: ObjMap,
    class_name: str | None = None,
    ascendancy: str | None = None,
) -> StrList:
    """Every allocated passive: named nodes with their stats, small nodes counted and summed."""
    passives_dict = as_obj_dict(passives)
    selected_ids = as_str_list(passives_dict.get("selected_ids"))
    ws_ids, active_set = weapon_set_node_ids(passives_dict)
    counted_ids = _counted_passive_ids(selected_ids, ws_ids, active_set)
    tree, summary, inactive = _compute_passive_summaries(
        passives_dict,
        counted_ids,
        ws_ids,
        active_set=active_set,
        class_name=class_name or "",
        ascendancy=ascendancy or "",
    )
    if summary is None:
        return _format_partial_passive_tree(passives_dict)
    points = _total_passive_points(tree, summary, ws_ids, inactive, active_set=active_set)
    out: StrList = [_format_passive_header(points, as_int(summary.get("ascendancy_points")))]
    out.extend(_format_named_passive_sections(summary))
    out.extend(_format_small_passives(summary))
    out.extend(_format_weapon_set_lines(ws_ids, inactive, active_set))
    out.extend(_format_passive_footer(passives_dict, summary, selected_ids, has_inactive=bool(inactive)))
    return out


def _strip_rune_mods(mods: StrList, rune_mods: StrList) -> StrList:
    left = collections.Counter(rune_mods)
    own: StrList = []
    for mod in mods:
        if mod.startswith("Rune:"):
            continue
        if left[mod] > 0:
            left[mod] -= 1
            continue
        own.append(mod)
    return own


def _parse_legacy_rune(mod: str) -> str | None:
    if not mod.startswith("Rune:"):
        return None
    name = mod.split(":", 1)[1].strip()
    if not name or name.lower() == "none":
        return None
    return name


def _legacy_runes_from_mods(mods: StrList) -> StrList:
    out: StrList = []
    for mod in mods:
        _append_if_present(out, _parse_legacy_rune(mod))
    return out


def _resolve_runes(item: ObjMap, mods: StrList) -> StrList:
    explicit_runes = [str(r) for r in as_obj_list(item.get("runes")) if r]
    if explicit_runes:
        return explicit_runes
    return _legacy_runes_from_mods(mods)


def split_item_mods(item: ObjMap) -> tuple[StrList, StrList, StrList]:
    """An item's own mods, the names of its runes and what the runes grant."""
    mods = as_str_list(item.get("modifiers"))
    runes = _resolve_runes(item, mods)
    rune_mods = as_str_list(item.get("rune_mods"))
    return _strip_rune_mods(mods, rune_mods), runes, rune_mods


def _format_rune_names(runes: StrList) -> str:
    return ", ".join(r[:60] for r in runes[:6]) if runes else "socketed"


def _format_rune_mod_suffix(rune_mods: StrList, rune_mod_limit: int) -> str:
    if not (rune_mods and rune_mod_limit):
        return ""
    return " -> " + "; ".join(m[:200] for m in rune_mods[:rune_mod_limit])


def _format_socketed_runes(runes: StrList, rune_mods: StrList, rune_mod_limit: int) -> str:
    return f"Runes: {_format_rune_names(runes)}{_format_rune_mod_suffix(rune_mods, rune_mod_limit)}"


def _format_rune_detail(item: ObjMap, runes: StrList, rune_mods: StrList, rune_mod_limit: int) -> str | None:
    if runes or rune_mods:
        return _format_socketed_runes(runes, rune_mods, rune_mod_limit)
    if item.get("sockets"):
        return f"Rune sockets: {item.get('sockets')} (empty)"
    return None


def _own_mod_details(own: StrList, mod_limit: int) -> StrList:
    details = [m[:200] for m in own[:mod_limit]]
    if len(own) > mod_limit:
        details.append(f"(+{len(own) - mod_limit} more mods)")
    return details


def _format_gear_details(
    item: ObjMap,
    own: StrList,
    runes: StrList,
    rune_mods: StrList,
    *,
    mod_limit: int,
    rune_mod_limit: int,
) -> str:
    details = [str(st)[:120] for st in as_obj_list(item.get("stats"))[:3]]
    details.extend(_own_mod_details(own, mod_limit))
    _append_if_present(details, _format_rune_detail(item, runes, rune_mods, rune_mod_limit))
    return (" | " + "; ".join(details)) if details else ""


def format_gear_line(item: ObjMap, mod_limit: int, rune_mod_limit: int) -> str:
    slot = dict_str(item, "slot_label") or dict_str(item, "slot", "Slot")
    if item.get("node_id"):
        slot = f"{slot} (tree socket {item['node_id']})"
    name = dict_str(item, "name", "Unknown")[:80]
    rarity = dict_str(item, "rarity")
    own, runes, rune_mods = split_item_mods(item)
    detail_str = _format_gear_details(item, own, runes, rune_mods, mod_limit=mod_limit, rune_mod_limit=rune_mod_limit)
    return f"- **{slot}**: {name}" + (f" ({rarity})" if rarity else "") + detail_str


def _set_if_nonempty(out: ObjDict, key: str, value: StrList) -> None:
    if value:
        out[key] = value


def _build_rune_summary(runes: StrList, rune_mods: StrList, sockets: int) -> ObjDict | None:
    filled = len(runes) if runes else len(rune_mods)
    total = max(sockets, filled)
    if total <= 0:
        return None
    out: ObjDict = {"sockets": total, "empty_sockets": max(0, total - filled)}
    _set_if_nonempty(out, "runes", runes)
    _set_if_nonempty(out, "rune_mods", rune_mods)
    return out


def item_rune_summary(item: ObjMap) -> ObjDict | None:
    runes = [str(r) for r in as_obj_list(item.get("runes")) if r]
    rune_mods = as_str_list(item.get("rune_mods"))
    return _build_rune_summary(runes, rune_mods, as_int(item.get("sockets")))


def _items_missing_runes(build: ObjMap) -> bool:
    return any("rune_mods" not in it for it in as_dict_list(build.get("items")))


def _skills_missing_levels(build: ObjMap) -> bool:
    return any("level" not in sk for sk in as_dict_list(build.get("skills")))


def _snapshot_fill_flags(build: ObjMap, passives: ObjMap) -> tuple[bool, bool, bool]:
    old_passives = bool(passives.get("selected_ids")) and "weapon_set_nodes" not in passives
    old_gear = _items_missing_runes(build) or _skills_missing_levels(build)
    offence = as_obj_dict(as_obj_dict(build.get("pob_stats")).get("offence"))
    no_dps = bool(offence) and not offence.get("dps")
    return old_gear, old_passives, no_dps


def _item_matches_snapshot(item: ObjMap, fresh: ObjMap, local_names: ObjMap) -> bool:
    slot = str(item.get("slot"))
    pob_name = as_obj_dict(local_names.get(slot)).get("pob_name")
    if fresh.get("name") in (item.get("name"), pob_name):
        return True
    base_type = fresh.get("base_type")
    return bool(base_type) and base_type == (item.get("base_type") or item.get("item_class"))


def _fresh_snapshot_item(item: ObjMap, snap_items: dict[str, ObjDict]) -> ObjDict | None:
    if "rune_mods" in item:
        return None
    return snap_items.get(str(item.get("slot")))


def _apply_snapshot_item_keys(item: ObjDict, fresh: ObjDict) -> ObjDict:
    return {**item, **{k: fresh.get(k) for k in _SNAPSHOT_ITEM_KEYS}}


def _merge_snapshot_item(raw: object, snap_items: dict[str, ObjDict], local_names: ObjMap) -> object:
    if not is_obj_mapping(raw):
        return raw
    item = as_obj_dict(raw)
    fresh = _fresh_snapshot_item(item, snap_items)
    if fresh and _item_matches_snapshot(item, fresh, local_names):
        return _apply_snapshot_item_keys(item, fresh)
    return item


def _fill_snapshot_items(build: ObjMap, snap: ObjMap) -> list[object]:
    # The player's own spelling of an item name replaces PoB2's after an equip from the overlay
    local_names = as_obj_dict(build.get("local_item_names"))
    snap_items = {str(it.get("slot")): it for it in as_dict_list(snap.get("items"))}
    return [_merge_snapshot_item(raw, snap_items, local_names) for raw in as_obj_list(build.get("items"))]


def _merge_snapshot_support(raw_sub: object, fresh_supports: dict[str, ObjDict]) -> object:
    if not is_obj_mapping(raw_sub):
        return raw_sub
    sub = as_obj_dict(raw_sub)
    match = fresh_supports.get(str(sub.get("name")))
    if not match:
        return sub
    return {**sub, "level": match.get("level"), "quality": match.get("quality")}


def _merge_snapshot_skill(skill: ObjMap, fresh: ObjMap) -> ObjDict:
    fresh_supports = {str(sub.get("name")): sub for sub in as_dict_list(fresh.get("supports"))}
    supports = [_merge_snapshot_support(raw_sub, fresh_supports) for raw_sub in as_obj_list(skill.get("supports"))]
    return {**skill, "level": fresh.get("level"), "quality": fresh.get("quality"), "supports": supports}


def _index_snapshot_skills(snap: ObjMap) -> dict[str, DictList]:
    snap_skills: dict[str, DictList] = {}
    for sk in as_dict_list(snap.get("skills")):
        snap_skills.setdefault(str(sk.get("name")), []).append(sk)
    return snap_skills


def _merge_queued_skill(raw: object, snap_skills: dict[str, DictList]) -> object:
    if not is_obj_mapping(raw):
        return raw
    sk = as_obj_dict(raw)
    queue = snap_skills.get(str(sk.get("name"))) if "level" not in sk else None
    return _merge_snapshot_skill(sk, queue.pop(0)) if queue else sk


def _fill_snapshot_skills(build: ObjMap, snap: ObjMap) -> list[object]:
    snap_skills = _index_snapshot_skills(snap)
    return [_merge_queued_skill(raw, snap_skills) for raw in as_obj_list(build.get("skills"))]


def _fill_snapshot_passives(passives: ObjDict, snap: ObjMap) -> ObjDict:
    snap_passives = as_obj_dict(snap.get("passives"))
    if as_obj_list(passives.get("selected_ids")) != as_obj_list(snap_passives.get("selected_ids")):
        return passives
    additions = {k: snap_passives.get(k) for k in _SNAPSHOT_PASSIVE_KEYS if k not in passives}
    return {**passives, **additions}


def _fill_snapshot_dps(out: ObjDict, build: ObjMap, snap: ObjMap, *, no_dps: bool) -> None:
    fresh_offence = as_obj_dict(as_obj_dict(snap.get("pob_stats")).get("offence"))
    if not (no_dps and fresh_offence.get("dps")):
        return
    pob_stats = as_obj_dict(build.get("pob_stats"))
    offence = as_obj_dict(pob_stats.get("offence"))
    out["pob_stats"] = {
        **pob_stats,
        "offence": {**offence, "dps": fresh_offence.get("dps"), "dps_source": fresh_offence.get("dps_source")},
    }


def _needs_snapshot_fill(old_gear: bool, old_passives: bool, *, no_dps: bool) -> bool:
    return old_gear or old_passives or no_dps


def _apply_snapshot(
    build: ObjMap,
    passives: ObjDict,
    snap: ObjDict,
    *,
    old_gear: bool,
    no_dps: bool,
) -> ObjDict:
    out: ObjDict = {
        **build,
        "items": _fill_snapshot_items(build, snap),
        "skills": _fill_snapshot_skills(build, snap),
        "passives": _fill_snapshot_passives(passives, snap),
    }
    if old_gear and not build.get("swap_items"):
        out["swap_items"] = snap.get("swap_items") or []
    _fill_snapshot_dps(out, build, snap, no_dps=no_dps)
    return out


def fill_from_snapshot(
    build: ObjMap,
    *,
    snapshot_loader: Callable[[object], ObjDict | None],
) -> ObjDict:
    """Runes, gem levels, attribute choices, jewels and minion DPS for older stored builds."""
    passives = as_obj_dict(build.get("passives"))
    old_gear, old_passives, no_dps = _snapshot_fill_flags(build, passives)
    xml_path = build.get("pob_xml_path")
    if not xml_path or not _needs_snapshot_fill(old_gear, old_passives, no_dps=no_dps):
        return dict(build)
    snap = snapshot_loader(xml_path)
    if not snap:
        return dict(build)
    return _apply_snapshot(build, passives, snap, old_gear=old_gear, no_dps=no_dps)


def format_pob_details(
    loaded_build: ObjMap,
    *,
    snapshot_path_fn: Callable[[object], Path | None],
) -> str:
    """All further PoB2 data of a build that has its XML snapshot (see ``app.pob_details``)."""
    path = snapshot_path_fn(loaded_build.get("pob_xml_path"))
    if path is None:
        return ""
    try:
        xml_text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    raw_skills = loaded_build.get("pob_skill_details")
    skill_details = as_dict_list(raw_skills) if raw_skills is not None else None
    return build_details(xml_text, skill_details, path.stem)


def _optional_mapping(val: object) -> ObjDict | None:
    return as_obj_dict(val) if is_obj_mapping(val) else None


def _header_meta_lines(build: ObjMap) -> StrList:
    lines: StrList = []
    url = dict_str(build, "url")
    if url:
        lines.append(f"- **Source:** {url}")
    tags = as_obj_list(build.get("tags"))
    if tags:
        lines.append("- **Tags:** " + ", ".join(str(t) for t in tags[:10]))
    return lines


def _build_header_lines(build: ObjMap) -> StrList:
    title = dict_str(build, "title", "Loaded Build")
    variant = dict_str(build, "active_variant_title")
    head: StrList = ["## LOADED BUILD CONTEXT", f"**{title}**" + (f" ({variant})" if variant else "")]
    head.extend(_header_meta_lines(build))
    head.extend(
        format_pob_calculated_stats(
            _optional_mapping(build.get("pob_stats")),
            _optional_mapping(build.get("pob_config")),
        )
    )
    head.extend(main_skill_note(build))
    return head


def _collect_gear_items(build: ObjMap, passives: ObjMap) -> DictList:
    gear = as_dict_list(build.get("items"))[:18]
    gear.extend(as_dict_list(build.get("swap_items"))[:4])
    gear.extend(as_dict_list(passives.get("jewels"))[:12])
    return gear


def _gear_section_lines(gear: DictList, mod_limit: int, rune_mod_limit: int) -> StrList:
    if not gear:
        return []
    return ["\n### Gear", *(format_gear_line(item, mod_limit, rune_mod_limit) for item in gear)]


def _guide_notes_section_lines(guide_notes: str, notes_limit: int) -> StrList:
    if not (guide_notes and notes_limit):
        return []
    cut = " ... [notes trimmed]" if len(guide_notes) > notes_limit else ""
    return [f"\n### Guide Notes\n{guide_notes[:notes_limit]}{cut}"]


def _render_build_step(
    head: StrList,
    gear: DictList,
    protected: StrList,
    *,
    mod_limit: int,
    rune_mod_limit: int,
    guide_notes: str,
    notes_limit: int,
) -> str:
    lines = [*head, *_gear_section_lines(gear, mod_limit, rune_mod_limit), *protected]
    lines.extend(_guide_notes_section_lines(guide_notes, notes_limit))
    return "\n".join(lines)


def _fit_build_budget(
    head: StrList,
    gear: DictList,
    protected: StrList,
    *,
    guide_notes: str,
    max_chars: int,
) -> str:
    block = ""
    for mod_limit, rune_mod_limit, notes_limit in BUILD_DETAIL_STEPS:
        block = _render_build_step(
            head,
            gear,
            protected,
            mod_limit=mod_limit,
            rune_mod_limit=rune_mod_limit,
            guide_notes=guide_notes,
            notes_limit=notes_limit,
        )
        if len(block) <= max_chars:
            break
    return block


def _build_protected_lines(build: ObjMap, passives: ObjMap) -> StrList:
    return format_skills(build.get("skills")) + format_passive_tree(
        passives,
        class_name=dict_str(build, "class_name"),
        ascendancy=dict_str(build, "ascendancy"),
    )


def _effective_guide_notes(build: ObjMap, details: str) -> str:
    if "### Notes written in PoB2" in details:
        return ""  # the same notes, there in full
    return str(build.get("guide_notes") or "").strip()


def format_compact_build(
    loaded_build: ObjMap | None,
    max_chars: int = 30000,
    *,
    snapshot_loader: Callable[[object], ObjDict | None],
    snapshot_path_fn: Callable[[object], Path | None],
) -> str:
    """The loaded build as the chat model reads it, keeping skills and passive tree intact."""
    if not loaded_build:
        return ""
    build = fill_from_snapshot(flatten_loaded_build(loaded_build), snapshot_loader=snapshot_loader)
    passives = as_obj_dict(build.get("passives"))
    details = format_pob_details(build, snapshot_path_fn=snapshot_path_fn)
    block = _fit_build_budget(
        _build_header_lines(build),
        _collect_gear_items(build, passives),
        _build_protected_lines(build, passives),
        guide_notes=_effective_guide_notes(build, details),
        max_chars=max_chars,
    )
    return f"{block}\n\n{details}" if details else block
