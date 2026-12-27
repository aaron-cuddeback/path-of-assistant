"""Everything a PoB2 build holds beyond the short build summary, for the chat model.

``build_details`` writes what the summary leaves out: every calculated stat, what each skill deals,
what its gems do, the Config tab, items that are in PoB2 but not equipped, the other item / skill /
tree sets and the notes. ``build_section`` gives the raw PoB2 file part by part, so nothing in it is
out of reach.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence

from app._pob_xml_types import active_child_set, as_dict, as_dict_list, as_str, as_str_list
from app.squire import find_squire_item_set

MAX_NOTES_CHARS = 12000
BUILD_ID_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_ITEM_TAG_RE = re.compile(r"\{[^}]*\}")
_ITEM_FACT_RE = re.compile(r"^(Item Level|Quality|Sockets|Catalyst\w*|Radius|Limited to): ")
# Bookkeeping lines of an item that say nothing about the character
_ITEM_NOISE = ("Unique ID:", "Implicits:", "Prefix:", "Suffix:", "Crafted:", "Selected Variant:", "LevelReq:", "Rune: None")


def _number(raw: object) -> str:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return "" if raw is None else str(raw)
    try:
        value = float(raw)
    except ValueError:
        return str(raw or "")
    return f"{round(value, 2):g}" if abs(value) < 100000 else f"{value:.0f}"


def _active(parent: ET.Element, tag: str, active_id: str | None) -> ET.Element | None:
    return active_child_set(parent, tag, active_id)


def _buff_lines(root: ET.Element) -> list[str]:
    out: list[str] = []
    for buffs in root.findall("Build/Buffs"):
        lists = [f"{key.removesuffix('List')}: {value}" for key, value in buffs.attrib.items() if value]
        if lists:
            out.append("Active in the calculation: " + "; ".join(lists))
    return out


def _stat_pairs(root: ET.Element) -> list[tuple[str, str]]:
    return [(p.get("stat") or "", _number(p.get("value"))) for p in root.findall("Build/PlayerStat") if p.get("stat")]


def _calculated_stats(root: ET.Element) -> list[str]:
    stats = _stat_pairs(root)
    if not stats:
        return []
    shown = ", ".join(f"{name}={value}" for name, value in stats if value not in ("0", "-0"))
    zero = ", ".join(name for name, value in stats if value in ("0", "-0"))
    out: list[str] = ["\n### Every stat PoB2 calculated (main skill selected in PoB2)", shown]
    if zero:
        out.append(f"Zero: {zero}")
    out.extend(_buff_lines(root))
    return out


def _config_values(group: ET.Element, tag: str) -> str:
    return ", ".join(
        f"{e.get('name')}={e.get('boolean') or e.get('number') or e.get('string')}"
        for e in group.findall(tag)
        if e.get("name")
    )


def _custom_mod_lines(group: ET.Element) -> list[str]:
    out: list[str] = []
    for block in group.findall("CustomModifierBlock"):
        mods = "; ".join(ln.strip() for ln in (block.text or "").splitlines() if ln.strip())
        if mods:
            off = "" if block.get("enabled", "true") == "true" else " (switched off)"
            out.append(f"- Custom modifiers{off}: {mods}")
    return out


def _config_group_lines(group: ET.Element, active: ET.Element | None, config: ET.Element) -> list[str]:
    if group is not active and group is not config:
        return [f"- Other config set, not in use: {group.get('title') or group.get('id')}"]
    lines: list[str] = []
    inputs = _config_values(group, "Input")
    if inputs:
        lines.append(
            "- Set by the player (a quest reward set to false is NOT counted in the stats, "
            f"although the character may have it in game): {inputs}"
        )
    defaults = _config_values(group, "Placeholder")
    if defaults:
        lines.append(f"- Defaults PoB2 assumes where nothing is set: {defaults}")
    lines.extend(_custom_mod_lines(group))
    return lines


def _config(root: ET.Element) -> list[str]:
    config = root.find("Config")
    if config is None:
        return []
    active = _active(config, "ConfigSet", config.get("activeConfigSet"))
    groups = config.findall("ConfigSet") or [config]
    out: list[str] = []
    for group in groups:
        out.extend(_config_group_lines(group, active, config))
    return ["\n### PoB2 Config tab", *out] if out else []


def _item_lines(text: str | None) -> list[str]:
    lines = [_ITEM_TAG_RE.sub("", ln).strip() for ln in (text or "").splitlines()]
    return [ln for ln in lines if ln and not ln.startswith(_ITEM_NOISE)]


def _collect_used_item_slots(
    root: ET.Element,
    items_el: ET.Element,
    active: ET.Element | None,
    squire_set: ET.Element | None,
) -> dict[str | None, str]:
    slot_parent = items_el if active is None else active
    used: dict[str | None, str] = {s.get("itemId"): s.get("name") or "" for s in slot_parent.findall("Slot")}
    if squire_set is not None:
        _add_squire_slots(used, squire_set)
    for socket in root.findall("Tree/Spec/Sockets/Socket"):
        used.setdefault(socket.get("itemId"), "Jewel socket")
    return used


def _add_squire_slots(used: dict[str | None, str], squire_set: ET.Element) -> None:
    for slot_el in squire_set.findall("Slot"):
        iid = slot_el.get("itemId")
        if iid and iid != "0":
            used.setdefault(iid, f"Squire {slot_el.get('name') or ''}".strip())


def _is_item_prop(line: str) -> bool:
    return bool(_ITEM_FACT_RE.match(line)) or line in ("Corrupted", "Mirrored")


def _format_one_equipped_fact(slot: str, lines: Sequence[str] | None) -> str | None:
    if not lines or len(lines) < 2:
        return None
    has_base = len(lines) > 2 and ":" not in lines[2] and lines[0].upper().endswith(("RARE", "UNIQUE"))
    props = [ln for ln in lines[2:] if _is_item_prop(ln)]
    base_part = [lines[2]] if has_base else []
    return f"- {slot}: " + "; ".join([lines[1], *base_part, *props])


def _format_equipped_facts(used: dict[str | None, str], by_id: dict[str | None, list[str]]) -> list[str]:
    entries = [_format_one_equipped_fact(slot, by_id.get(iid)) for iid, slot in used.items()]
    facts = [entry for entry in entries if entry is not None]
    return ["\n### Equipped items: base and properties", *facts] if facts else []


def _format_spare_items(used: dict[str | None, str], by_id: dict[str | None, list[str]]) -> list[str]:
    spare = [lines for iid, lines in by_id.items() if iid not in used and lines]
    if not spare:
        return []
    out: list[str] = [
        "\n### Items saved in PoB2 but NOT equipped "
        "(older imports included: the player may no longer own them)"
    ]
    for lines in spare:
        rarity = lines[0].split(":")[-1].strip().title()
        title = lines[1] if len(lines) > 1 else lines[0]
        out.append(f"- {title} ({rarity}): " + "; ".join(lines[2:]))
    return out


def _worn_slot_labels(item_set: ET.Element, by_id: dict[str | None, list[str]]) -> list[str]:
    return [
        f"{s.get('name')}: {by_id[s.get('itemId')][1]}"
        for s in item_set.findall("Slot")
        if len(by_id.get(s.get("itemId")) or []) > 1
    ]


def _format_other_item_sets(
    items_el: ET.Element,
    by_id: dict[str | None, list[str]],
    active: ET.Element | None,
    squire_set: ET.Element | None,
) -> list[str]:
    out: list[str] = []
    for other in items_el.findall("ItemSet"):
        if other is active or other is squire_set:
            continue
        worn = _worn_slot_labels(other, by_id)
        label = other.get("title") or other.get("id")
        out.append(f"- Other item set, not in use ({label}): " + ("; ".join(worn) or "empty"))
    return out


def _items(root: ET.Element) -> list[str]:
    items_el = root.find("Items")
    if items_el is None:
        return []
    by_id: dict[str | None, list[str]] = {i.get("id"): _item_lines(i.text) for i in items_el.findall("Item")}
    active = _active(items_el, "ItemSet", items_el.get("activeItemSet"))
    squire_set = find_squire_item_set(root)
    used = _collect_used_item_slots(root, items_el, active, squire_set)
    return [
        *_format_equipped_facts(used, by_id),
        *_format_spare_items(used, by_id),
        *_format_other_item_sets(items_el, by_id, active, squire_set),
    ]


def _gem_text(gem: ET.Element) -> str:
    name = gem.get("nameSpec") or gem.get("skillId") or "?"
    level = gem.get("level")
    bits: list[str] = [f"Lv {level}"] if level not in (None, "nil") else []
    quality = gem.get("quality")
    if quality not in (None, "nil", "0"):
        bits.append(f"{quality}% quality")
    if gem.get("corrupted") == "true":
        bits.append("corrupted")
    if gem.get("enabled") == "false":
        bits.append("switched off")
    return f"{name} ({', '.join(bits)})" if bits else name


def _inactive_skill_label(group: ET.Element, in_use: bool, off: bool) -> str:
    if not in_use:
        return f"in skill set '{group.get('title') or group.get('id')}', not in use"
    return "switched off" if off else "some gems switched off"


def _format_inactive_skill(group: ET.Element, skill: ET.Element, in_use: bool) -> str | None:
    gems = skill.findall("Gem")
    if not gems:
        return None
    off = skill.get("enabled") == "false"
    all_enabled = all(g.get("enabled") != "false" for g in gems)
    if in_use and not off and all_enabled:
        return None
    where = _inactive_skill_label(group, in_use, off)
    return f"- {where}: " + ", ".join(_gem_text(g) for g in gems)


def _group_inactive_skills(group: ET.Element, in_use: bool) -> list[str]:
    entries = [_format_inactive_skill(group, sk, in_use) for sk in group.findall("Skill")]
    return [entry for entry in entries if entry is not None]


def _skill_sets(root: ET.Element) -> list[str]:
    """Skill groups the summary does not show in full: switched off, or in another skill set."""
    skills_el = root.find("Skills")
    if skills_el is None:
        return []
    out: list[str] = []
    active = _active(skills_el, "SkillSet", skills_el.get("activeSkillSet"))
    for group in skills_el.findall("SkillSet") or [skills_el]:
        in_use = group is active or group is skills_el
        out.extend(_group_inactive_skills(group, in_use))
    return ["\n### Skills in PoB2 that are not in use", *out] if out else []


def _record_gem_effect(gem: dict[str, object], effects: dict[str, str]) -> None:
    # The same support in several skills is explained once
    quality_val = gem.get("quality")
    quality = f", {quality_val}% quality" if quality_val else ""
    desc = as_str(gem.get("description"))
    gem_effects = "; ".join(as_str_list(gem.get("effects")))
    text = " ".join(p for p in (desc, gem_effects) if p)
    if text:
        label = f"{as_str(gem.get('name'))} (Lv {gem.get('level')}{quality})"
        effects.setdefault(label, " ".join(text.split()))


def _skill_flags(skill: Mapping[str, object]) -> str:
    main = " [main skill in PoB2]" if skill.get("main") else ""
    off = "" if skill.get("enabled") else " [switched off]"
    return f"{main}{off}"


def _format_single_skill(skill: Mapping[str, object], effects: dict[str, str]) -> str | None:
    gems = [g for g in as_dict_list(skill.get("gems")) if g.get("name")]
    if not gems:
        return None
    raw_stats = as_dict(skill.get("stats"))
    stats = ", ".join(f"{k}={_number(v)}" for k, v in raw_stats.items()) or "no stats calculated"
    gem_names = " + ".join(as_str(g.get("name")) for g in gems)
    for gem in gems:
        _record_gem_effect(gem, effects)
    return f"- **{gem_names}**{_skill_flags(skill)}: {stats}"


def _skills(details: Sequence[Mapping[str, object]] | None) -> list[str]:
    if not details:
        return []
    out: list[str] = ["\n### What each skill does (PoB2 calculates each one as if it were the main skill; do not add them up)"]
    effects: dict[str, str] = {}
    for skill in details:
        line = _format_single_skill(skill, effects)
        if line is not None:
            out.append(line)
    if effects:
        out.append("\n### What each equipped gem does, at its own level and quality")
        out.extend(f"- **{name}**: {text}" for name, text in effects.items())
    return out


def _format_other_spec(spec: ET.Element, number: int) -> str:
    nodes = [n for n in (spec.get("nodes") or "").split(",") if n]
    title = spec.get("title") or f"Tree {number}"
    return f"- {title}: {len(nodes)} nodes: {','.join(nodes)}"


def _tree(root: ET.Element) -> list[str]:
    tree = root.find("Tree")
    if tree is None:
        return []
    active = tree.get("activeSpec") or "1"
    out = [_format_other_spec(spec, number) for number, spec in enumerate(tree.findall("Spec"), 1) if str(number) != active]
    return ["\n### Other passive trees saved in PoB2, not in use", *out] if out else []


def _footer_lines(root: ET.Element, build_id: str) -> list[str]:
    lines: list[str] = []
    notes = (root.findtext("Notes") or "").strip()
    if notes:
        cut = " ... [cut: read the rest with pob-build --section Notes]" if len(notes) > MAX_NOTES_CHARS else ""
        lines.extend(["\n### Notes written in PoB2", notes[:MAX_NOTES_CHARS] + cut])
    imported = root.find("Import")
    if imported is not None and imported.get("lastLeague"):
        lines.append(f"\n- **League of the imported character:** {imported.get('lastLeague')}")
    if build_id:
        lines.append(f"- **PoB2 build id** (the `--id` of `support-gems`, `runes`, `trade-link` and `pob-build`): {build_id}")
    return lines


def build_details(
    xml_text: str,
    skills: Sequence[Mapping[str, object]] | None = None,
    build_id: str = "",
) -> str:
    """The PoB2 data the build summary leaves out; ``skills`` is ``PobEngine.skill_details``."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ""
    lines = [
        *_calculated_stats(root),
        *_skills(skills),
        *_config(root),
        *_items(root),
        *_skill_sets(root),
        *_tree(root),
        *_footer_lines(root, build_id),
    ]
    return "\n".join(lines).strip()


def stored_build_xml(build_id: str) -> tuple[str, dict[str, object] | None]:
    """The PoB2 XML stored under a build id, or an error result."""
    from app import pob_parser

    clean_id = (build_id or "").strip().lower()
    if not BUILD_ID_RE.match(clean_id):
        return "", {"error": "Copy the build id from the 'PoB2 build id' line of the build context."}
    try:
        text = (pob_parser.BUILD_XML_CACHE_DIR / f"{clean_id}.xml").read_text(encoding="utf-8", errors="replace")
        return text, None
    except OSError:
        return "", {"error": "That PoB2 build is not stored here."}


def _find_section_name(parts: Mapping[str, str], section: str) -> str | None:
    target = section.strip().lower()
    return next((name for name in parts if name.lower() == target), None)


def build_section(build_id: str, section: str | None = None) -> dict[str, object]:
    """One top-level part of a stored PoB2 build file as it is, or the list of parts."""
    xml_text, error = stored_build_xml(build_id)
    if error:
        return error
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {"error": "That PoB2 build is not stored here."}
    parts = {el.tag: ET.tostring(el, encoding="unicode").strip() for el in root}
    if not section:
        return {"sections": {name: len(text) for name, text in parts.items()}}
    wanted = _find_section_name(parts, section)
    if not wanted:
        return {"error": f"No section '{section}'.", "sections": list(parts)}
    return {"section": wanted, "xml": parts[wanted]}
