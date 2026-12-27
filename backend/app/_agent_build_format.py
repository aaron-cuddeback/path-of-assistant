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


def _format_memory_item(raw_item: object) -> str:
    if not is_obj_dict(raw_item):
        return f"  - {raw_item}"
    item = as_obj_dict(raw_item)
    name = dict_str(item, "name") or dict_str(item, "base_type", "Item")
    rarity = dict_str(item, "rarity")
    dps = as_obj_dict(item.get("dps"))
    total_dps = dps.get("total_dps")
    dps_str = f" [DPS: {total_dps}]" if total_dps else ""
    mods = [str(m) for m in as_obj_list(item.get("mods"))[:5]]
    mods_str = (" — " + "; ".join(mods)) if mods else ""
    return f"  - {name} ({rarity}){dps_str}{mods_str}"


def _memory_list_lines(mem: ObjMap) -> StrList:
    lines: StrList = []
    skills = as_obj_list(mem.get("main_skills"))
    if skills:
        lines.append("- **Main Skills:** " + ", ".join(str(s) for s in skills[:12]))
    passives = as_obj_list(mem.get("passive_nodes"))
    if passives:
        lines.append("- **Notable/Keystone Passives:** " + ", ".join(str(n) for n in passives[:25]))
    items = as_obj_list(mem.get("equipped_items"))
    if items:
        lines.append("- **Equipped Items:**")
        lines.extend(_format_memory_item(it) for it in items[:15])
    return lines


def format_character_memory(mem: ObjMap | None, max_chars: int = 5200) -> str:
    if not mem or not _memory_has_content(mem):
        return ""
    lines: StrList = ["## PINNED CHARACTER & BUILD MEMORY (ALWAYS REMEMBER THIS CHARACTER)"]
    identity = _memory_identity_line(mem)
    if identity:
        lines.append(identity)
    # Before the long lists: the player wrote these, and the end of the block is what gets trimmed
    notes = _memory_notes_line(mem)
    if notes:
        lines.append(notes)
    lines.extend(_memory_list_lines(mem))
    block = "\n".join(lines)
    if len(block) > max_chars:
        return block[: max_chars - 20].rstrip() + "\n... [memory trimmed]"
    return block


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


def _format_dps_value(dps: object, dps_source: object) -> str:
    src = f" ({dps_source})" if dps_source else ""
    if isinstance(dps, float):
        return f"DPS: {dps:,.1f}{src}"
    if isinstance(dps, int) and not isinstance(dps, bool):
        return f"DPS: {dps:,}{src}"
    return f"DPS: {dps}{src}"


def _format_crit_multiplier(crit_multi: object) -> str | None:
    if not is_real_number(crit_multi):
        return None
    # PoB2 stores the multiplier itself: 2 means a critical hit deals 200% (+100% Critical Damage Bonus)
    percent = crit_multi * 100 if crit_multi < 20 else crit_multi
    return f"Crit Damage: {percent:g}% of a hit (+{percent - 100:g}% Critical Damage Bonus)"


def _format_offence_parts(off: ObjMap) -> StrList:
    parts: StrList = []
    if off.get("dps") is not None:
        parts.append(_format_dps_value(off.get("dps"), off.get("dps_source")))
    no_barrage = off.get("dps_without_barrage")
    if no_barrage and is_real_number(no_barrage):
        parts.append(
            f"DPS without Barrage: {no_barrage:,.1f} (PoB2 counts Barrage's repeats on every shot and "
            "ignores its cooldown, so the DPS above is an upper bound; sustained DPS lies between the two)"
        )
    if off.get("speed") is not None:
        parts.append(f"Rate: {off['speed']}/s")
    if off.get("crit_chance") is not None:
        parts.append(f"Crit: {off['crit_chance']}%")
    crit_label = _format_crit_multiplier(off.get("crit_multiplier"))
    if crit_label:
        parts.append(crit_label)
    if off.get("hit_chance") is not None:
        parts.append(f"Hit: {off['hit_chance']}%")
    return parts


def _format_defence_parts(defn: ObjMap) -> StrList:
    parts: StrList = []
    for label, key in _DEFENCE_FIELDS:
        val = defn.get(key)
        if val is None or val == 0:
            continue
        suffix = "%" if key == "block_chance" else ""
        is_big = is_real_number(val) and val >= 1000
        fmt = f"{val:,.0f}" if is_big and is_real_number(val) else f"{val}"
        parts.append(f"{label}: {fmt}{suffix}")
    return parts


def _format_resistance_parts(res: ObjMap) -> StrList:
    parts: StrList = []
    for label, key, oc_key in _RES_FIELDS:
        val = res.get(key)
        if val is None:
            continue
        oc = res.get(oc_key)
        has_oc = is_real_number(oc) and oc > 0
        parts.append(f"{label}: {val}% (+{oc}% overcap)" if has_oc else f"{label}: {val}%")
    return parts


def _format_attribute_parts(attrs: ObjMap) -> StrList:
    return [f"{label}: {attrs[key]}" for label, key in _ATTR_FIELDS if attrs.get(key) is not None]


def _format_pob_config_parts(pob_config: ObjMap) -> StrList:
    parts: StrList = []
    if pob_config.get("resistance_penalty") is not None:
        parts.append(f"Res Penalty: {pob_config['resistance_penalty']}%")
    if pob_config.get("enemy_level") is not None:
        parts.append(f"Enemy Lv: {pob_config['enemy_level']}")
    if pob_config.get("enemy_is_boss"):
        parts.append(f"Boss: {pob_config['enemy_is_boss']}")
    inputs = as_obj_dict(pob_config.get("inputs"))
    extra_flags = [k for k, v in inputs.items() if v is True and k not in _EXCLUDED_CONFIG_FLAGS][:8]
    if extra_flags:
        parts.append("Flags: " + ", ".join(extra_flags))
    return parts


def _append_stat_section(lines: StrList, heading: str, parts: StrList) -> None:
    if parts:
        lines.append(f"- **{heading}:** " + " | ".join(parts))


def format_pob_calculated_stats(pob_stats: ObjMap | None, pob_config: ObjMap | None) -> StrList:
    if not pob_stats and not pob_config:
        return []
    lines: StrList = [
        "\n### PoB2 Calculated Stats (Authoritative — datamined & computed by Path of Building 2; use these directly instead of manually summing resistances/DPS)"
    ]
    if pob_stats:
        _append_stat_section(lines, "Offence", _format_offence_parts(as_obj_dict(pob_stats.get("offence"))))
        _append_stat_section(lines, "Defence & Pools", _format_defence_parts(as_obj_dict(pob_stats.get("defence"))))
        _append_stat_section(
            lines,
            "Resistances (incl. PoB2 Act penalty)",
            _format_resistance_parts(as_obj_dict(pob_stats.get("resistances"))),
        )
        _append_stat_section(lines, "Attributes", _format_attribute_parts(as_obj_dict(pob_stats.get("attributes"))))
    if pob_config:
        _append_stat_section(lines, "PoB2 Config", _format_pob_config_parts(pob_config))
    return lines


def _pick_variant_by_index(build: ObjMap, variants: DictList) -> ObjDict | None:
    for key in _VARIANT_INDEX_KEYS:
        idx = build.get(key)
        if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(variants):
            return variants[idx]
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


def _flattened_variant_payload(base: ObjDict, active: ObjDict) -> ObjDict:
    return {
        **base,
        "active_variant_title": base.get("active_variant_title") or active.get("title") or "",
        "items": active.get("items") or [],
        "skills": active.get("skills") or [],
        "passives": active.get("passives") or {},
        "swap_items": active.get("swap_items") or [],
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


def gem_label(gem: ObjMap, fallback: str) -> str:
    """'Lightning Arrow (Lv 7, 12% quality)'. Level 1 with no quality adds nothing, so it is left out."""
    name = skill_name(gem.get("name")) or fallback
    bits: StrList = []
    level = gem.get("level")
    if is_real_number(level) and level > 1:
        bits.append(f"Lv {int(level)}")
    quality = gem.get("quality")
    if is_real_number(quality) and quality > 0:
        bits.append(f"{int(quality)}% quality")
    return f"{name} ({', '.join(bits)})" if bits else name


def _format_single_skill(sk: ObjMap) -> str:
    label = gem_label(sk, "Skill")
    source = str(sk.get("source") or "")
    if source.startswith("Item:"):
        label += f" (granted by {source.rsplit(':', 1)[-1][:60]})"
    supports = [gem_label(sub, "") for sub in as_dict_list(sk.get("supports"))[:8] if sub.get("name")]
    return f"- **{label}**: {', '.join(supports)}" if supports else f"- **{label}**"


def format_skills(skills: object) -> StrList:
    out: StrList = []
    for sk in as_dict_list(skills):
        if str(sk.get("name") or "") in INTERNAL_SKILL_IDS:
            continue
        out.append(_format_single_skill(sk))
        if len(out) >= 14:
            break
    return ["\n### Skills & Supports (gem level shown when above 1)", *out] if out else []


def is_traversable_main(tree: PassiveTreeEngine, nid: str) -> bool:
    """Public-attribute equivalent of PassiveTreeEngine._is_traversable_main."""
    node = tree.nodes.get(nid)
    if not node:
        return False
    if node.get("isOnlyImage") or node.get("ascendancyName") or node.get("isQuestReward"):
        return False
    return True


def main_tree_node_ids(selected_ids: object) -> StrList:
    """The allocated ids a passive route can start from (main tree, known to the local tree data)."""
    ids = as_str_list(selected_ids)
    if not ids:
        return []
    try:
        tree = _passive_tree_mod.get_passive_tree()
    except _TREE_ERRORS as exc:
        logger.warning("Passive tree unavailable: %s", exc)
        return []
    canonical_ids = [tree.canonical_id(nid) for nid in ids]
    return [nid for nid in dict.fromkeys(canonical_ids) if is_traversable_main(tree, nid)]


def _format_named_nodes(nodes: DictList, limit: int) -> str:
    parts: StrList = []
    for node in nodes[:limit]:
        name = str(node.get("name") or "")[:80]
        stats = "; ".join(str(st)[:160] for st in as_obj_list(node.get("stats"))[:5])
        parts.append(f"{name} [{stats}]" if stats else name)
    if len(nodes) > limit:
        parts.append(f"(+{len(nodes) - limit} more)")
    return " | ".join(parts)


def _named_passives_in_use(passives: ObjDict, kind: str) -> DictList:
    return [as_obj_dict(node) for node in passives_in_use(passives, kind) if node.get("name")]


def _format_partial_passive_tree(passives: ObjDict) -> StrList:
    keystones = _named_passives_in_use(passives, "keystones")
    notables = _named_passives_in_use(passives, "notables")
    if not keystones and not notables:
        return []
    out: StrList = ["\n### Passive Tree (partial: only keystones and notables are known for this build)"]
    if keystones:
        out.append("- **Keystones:** " + _format_named_nodes(keystones, 12))
    if notables:
        out.append("- **Notables:** " + _format_named_nodes(notables, 40))
    return out


def _compute_passive_summaries(
    passives: ObjMap,
    counted_ids: StrList,
    ws_ids: dict[str, StrList],
    *,
    active_set: str,
    class_name: str,
    ascendancy: str,
) -> tuple[PassiveTreeEngine | None, ObjDict | None, dict[str, ObjDict]]:
    inactive: dict[str, ObjDict] = {}
    if not passives.get("selected_ids"):
        return None, None, inactive
    overrides = as_str_list_map(passives.get("attribute_overrides")) or None
    tree: PassiveTreeEngine | None = None
    summary: ObjDict | None = None
    try:
        tree = _passive_tree_mod.get_passive_tree().for_character(class_name, ascendancy)
        summary = as_obj_dict(tree.summarize_allocated(counted_ids, overrides))
        for key, ids in sorted(ws_ids.items()):
            if key != active_set:
                inactive[key] = as_obj_dict(tree.summarize_allocated(ids, overrides))
    except _TREE_ERRORS as exc:
        logger.warning("Passive tree summary failed: %s", exc)
    if summary is not None and as_int(summary.get("unknown")) >= as_int(summary.get("total")):
        return tree, None, inactive
    return tree, summary, inactive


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
        # Like PoB2: the sets are paid for side by side, so the larger one decides the points spent
        active_points = as_int(tree.summarize_allocated(ws_ids.get(active_set) or []).get("passive_points"))
        max_inactive = max(as_int(s.get("passive_points")) for s in inactive_summaries.values())
        points += max(0, max_inactive - active_points)
    return points


def _format_passive_header(points: int, asc_points: int) -> str:
    spent = f"{points} passive point{'' if points == 1 else 's'}"
    if asc_points:
        spent += f" + {asc_points} ascendancy point{'' if asc_points == 1 else 's'}"
    return (
        f"\n### Passive Tree ({spent} spent; the free class and ascendancy start nodes are not counted. "
        "This is the complete list, anything not listed here is NOT allocated)"
    )


def _format_small_passives(summary: ObjMap) -> StrList:
    out: StrList = []
    small_entries = as_dict_list(summary.get("small"))
    if small_entries:
        labels = [
            f"{e.get('name')} x{as_int(e.get('count'))}" if as_int(e.get("count")) > 1 else str(e.get("name"))
            for e in small_entries[:40]
        ]
        out.append("- **Small passives:** " + ", ".join(labels))
    small_totals = as_str_list(summary.get("small_totals"))
    if small_totals:
        out.append("- **Small passives add up to:** " + "; ".join(small_totals[:40]))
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


def _format_weapon_set_lines(
    ws_ids: dict[str, StrList],
    inactive_summaries: dict[str, ObjDict],
    active_set: str,
) -> StrList:
    if not ws_ids:
        return []
    parts: StrList = []
    for key in sorted(ws_ids):
        count = len(ws_ids[key])
        status = "active, included above" if key == active_set else "NOT included above; they apply after a weapon swap"
        parts.append(f"Set {key}: {count} nodes ({status})")
    out: StrList = ["- **Weapon set passives:** " + " | ".join(parts)]
    for key, ws_summary in inactive_summaries.items():
        line = _format_inactive_ws_line(key, ws_summary)
        if line:
            out.append(line)
    return out


def _format_passive_footer(
    passives: ObjMap,
    summary: ObjMap,
    selected_ids: StrList,
    *,
    has_inactive: bool,
) -> StrList:
    out: StrList = []
    jewel_sockets = as_int(summary.get("jewel_sockets"))
    if jewel_sockets:
        socketed = len(as_dict_list(passives.get("jewels")))
        filled = f" ({socketed} with a jewel, listed under Gear)" if socketed else ""
        out.append(f"- **Jewel sockets allocated:** {jewel_sockets}{filled}")
    main_ids = main_tree_node_ids(selected_ids)
    if main_ids:
        extra = "; includes the nodes of every weapon set" if has_inactive else ""
        out.append(
            "- **Allocated node ids** (main tree; pass as they are to `tree-path --allocated` / "
            f"`tree-nearby --allocated`{extra}): " + ",".join(main_ids)
        )
    unknown = as_int(summary.get("unknown"))
    if unknown:
        out.append(
            f"- ({unknown} allocated node ids are not in the local tree data; update the tree data to see them)"
        )
    return out


def _format_named_passive_sections(summary: ObjMap) -> StrList:
    out: StrList = []
    asc_nodes = as_dict_list(summary.get("ascendancy"))
    if asc_nodes:
        asc_name = next((dict_str(n, "ascendancy") for n in asc_nodes if n.get("ascendancy")), "")
        label = f"Ascendancy ({asc_name})" if asc_name else "Ascendancy"
        out.append(f"- **{label}:** " + _format_named_nodes(asc_nodes, 16))
    keystones = as_dict_list(summary.get("keystones"))
    if keystones:
        out.append("- **Keystones:** " + _format_named_nodes(keystones, 12))
    notables = as_dict_list(summary.get("notables"))
    if notables:
        out.append("- **Notables:** " + _format_named_nodes(notables, 60))
    return out


def _counted_passive_ids(selected_ids: StrList, ws_ids: dict[str, StrList], active_set: str) -> StrList:
    inactive_ids = {nid for key, ids in ws_ids.items() if key != active_set for nid in ids}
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


def _legacy_runes_from_mods(mods: StrList) -> StrList:
    parsed = [m.split(":", 1)[1].strip() for m in mods if m.startswith("Rune:")]
    return [r for r in parsed if r and r.lower() != "none"]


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


def _format_socketed_runes(runes: StrList, rune_mods: StrList, rune_mod_limit: int) -> str:
    rune_text = ", ".join(r[:60] for r in runes[:6]) if runes else "socketed"
    if rune_mods and rune_mod_limit:
        rune_text += " -> " + "; ".join(m[:200] for m in rune_mods[:rune_mod_limit])
    return f"Runes: {rune_text}"


def _format_rune_detail(item: ObjMap, runes: StrList, rune_mods: StrList, rune_mod_limit: int) -> str | None:
    if runes or rune_mods:
        return _format_socketed_runes(runes, rune_mods, rune_mod_limit)
    if item.get("sockets"):
        return f"Rune sockets: {item.get('sockets')} (empty)"
    return None


def _format_gear_details(item: ObjMap, own: StrList, runes: StrList, rune_mods: StrList, *, mod_limit: int, rune_mod_limit: int) -> str:
    details = [str(st)[:120] for st in as_obj_list(item.get("stats"))[:3]]
    details.extend(m[:200] for m in own[:mod_limit])
    if len(own) > mod_limit:
        details.append(f"(+{len(own) - mod_limit} more mods)")
    rune_detail = _format_rune_detail(item, runes, rune_mods, rune_mod_limit)
    if rune_detail:
        details.append(rune_detail)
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


def item_rune_summary(item: ObjMap) -> ObjDict | None:
    runes = [str(r) for r in as_obj_list(item.get("runes")) if r]
    rune_mods = as_str_list(item.get("rune_mods"))
    sockets = as_int(item.get("sockets"))
    filled = len(runes) if runes else len(rune_mods)
    total = max(sockets, filled)
    if total <= 0:
        return None
    out: ObjDict = {"sockets": total, "empty_sockets": max(0, total - filled)}
    if runes:
        out["runes"] = runes
    if rune_mods:
        out["rune_mods"] = rune_mods
    return out


def _snapshot_fill_flags(build: ObjMap, passives: ObjMap) -> tuple[bool, bool, bool]:
    items = as_dict_list(build.get("items"))
    skills = as_dict_list(build.get("skills"))
    old_passives = bool(passives.get("selected_ids")) and "weapon_set_nodes" not in passives
    old_gear = any("rune_mods" not in it for it in items) or any("level" not in sk for sk in skills)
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


def _fill_snapshot_items(build: ObjMap, snap: ObjMap) -> list[object]:
    # The player's own spelling of an item name replaces PoB2's after an equip from the overlay
    local_names = as_obj_dict(build.get("local_item_names"))
    snap_items = {str(it.get("slot")): it for it in as_dict_list(snap.get("items"))}
    new_items: list[object] = []
    for raw in as_obj_list(build.get("items")):
        if not is_obj_mapping(raw):
            new_items.append(raw)
            continue
        item = as_obj_dict(raw)
        fresh = snap_items.get(str(item.get("slot"))) if "rune_mods" not in item else None
        if fresh and _item_matches_snapshot(item, fresh, local_names):
            item = {**item, **{k: fresh.get(k) for k in _SNAPSHOT_ITEM_KEYS}}
        new_items.append(item)
    return new_items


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


def _fill_snapshot_skills(build: ObjMap, snap: ObjMap) -> list[object]:
    snap_skills: dict[str, DictList] = {}
    for sk in as_dict_list(snap.get("skills")):
        snap_skills.setdefault(str(sk.get("name")), []).append(sk)
    new_skills: list[object] = []
    for raw in as_obj_list(build.get("skills")):
        if not is_obj_mapping(raw):
            new_skills.append(raw)
            continue
        sk = as_obj_dict(raw)
        queue = snap_skills.get(str(sk.get("name"))) if "level" not in sk else None
        new_skills.append(_merge_snapshot_skill(sk, queue.pop(0)) if queue else sk)
    return new_skills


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


def _build_header_lines(build: ObjMap) -> StrList:
    title = dict_str(build, "title", "Loaded Build")
    variant = dict_str(build, "active_variant_title")
    url = dict_str(build, "url")
    tags = as_obj_list(build.get("tags"))
    head: StrList = ["## LOADED BUILD CONTEXT", f"**{title}**" + (f" ({variant})" if variant else "")]
    if url:
        head.append(f"- **Source:** {url}")
    if tags:
        head.append("- **Tags:** " + ", ".join(str(t) for t in tags[:10]))
    stats_raw = build.get("pob_stats")
    cfg_raw = build.get("pob_config")
    head.extend(
        format_pob_calculated_stats(
            as_obj_dict(stats_raw) if is_obj_mapping(stats_raw) else None,
            as_obj_dict(cfg_raw) if is_obj_mapping(cfg_raw) else None,
        )
    )
    head.extend(main_skill_note(build))
    return head


def _collect_gear_items(build: ObjMap, passives: ObjMap) -> DictList:
    gear = as_dict_list(build.get("items"))[:18]
    gear.extend(as_dict_list(build.get("swap_items"))[:4])
    gear.extend(as_dict_list(passives.get("jewels"))[:12])
    return gear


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
    lines = list(head)
    if gear:
        lines.append("\n### Gear")
        lines.extend(format_gear_line(item, mod_limit, rune_mod_limit) for item in gear)
    lines.extend(protected)
    if guide_notes and notes_limit:
        cut = " ... [notes trimmed]" if len(guide_notes) > notes_limit else ""
        lines.append(f"\n### Guide Notes\n{guide_notes[:notes_limit]}{cut}")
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
    head = _build_header_lines(build)
    passives = as_obj_dict(build.get("passives"))
    gear = _collect_gear_items(build, passives)
    protected = format_skills(build.get("skills")) + format_passive_tree(
        passives,
        class_name=dict_str(build, "class_name"),
        ascendancy=dict_str(build, "ascendancy"),
    )
    guide_notes = str(build.get("guide_notes") or "").strip()
    details = format_pob_details(build, snapshot_path_fn=snapshot_path_fn)
    if "### Notes written in PoB2" in details:
        guide_notes = ""  # the same notes, there in full
    block = _fit_build_budget(head, gear, protected, guide_notes=guide_notes, max_chars=max_chars)
    return f"{block}\n\n{details}" if details else block
