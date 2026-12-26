"""Everything a PoB2 build holds beyond the short build summary, for the chat model.

``build_details`` writes what the summary leaves out: every calculated stat, what each skill deals,
what its gems do, the Config tab, items that are in PoB2 but not equipped, the other item / skill /
tree sets and the notes. ``build_section`` gives the raw PoB2 file part by part, so nothing in it is
out of reach.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

from app.squire import find_squire_item_set

MAX_NOTES_CHARS = 12000
BUILD_ID_RE = re.compile(r"^[0-9a-f]{40}$")
_ITEM_TAG_RE = re.compile(r"\{[^}]*\}")
_ITEM_FACT_RE = re.compile(r"^(Item Level|Quality|Sockets|Catalyst\w*|Radius|Limited to): ")
# Bookkeeping lines of an item that say nothing about the character
_ITEM_NOISE = ("Unique ID:", "Implicits:", "Prefix:", "Suffix:", "Crafted:", "Selected Variant:", "LevelReq:", "Rune: None")


def _number(raw: Any) -> str:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return str(raw or "")
    return f"{round(value, 2):g}" if abs(value) < 100000 else f"{value:.0f}"


def _active(parent: ET.Element, tag: str, active_id: str | None) -> ET.Element | None:
    sets = parent.findall(tag)
    return next((s for s in sets if active_id and s.get("id") == active_id), sets[0] if sets else None)


def _calculated_stats(root: ET.Element) -> list[str]:
    stats = [(p.get("stat") or "", _number(p.get("value"))) for p in root.findall("Build/PlayerStat") if p.get("stat")]
    if not stats:
        return []
    shown = ", ".join(f"{name}={value}" for name, value in stats if value not in ("0", "-0"))
    zero = ", ".join(name for name, value in stats if value in ("0", "-0"))
    out = ["\n### Every stat PoB2 calculated (main skill selected in PoB2)", shown]
    if zero:
        out.append(f"Zero: {zero}")
    for buffs in root.findall("Build/Buffs"):
        lists = [f"{key.removesuffix('List')}: {value}" for key, value in buffs.attrib.items() if value]
        if lists:
            out.append("Active in the calculation: " + "; ".join(lists))
    return out


def _config_values(group: ET.Element, tag: str) -> str:
    return ", ".join(
        f"{e.get('name')}={e.get('boolean') or e.get('number') or e.get('string')}"
        for e in group.findall(tag)
        if e.get("name")
    )


def _config(root: ET.Element) -> list[str]:
    config = root.find("Config")
    if config is None:
        return []
    out: list[str] = []
    active = _active(config, "ConfigSet", config.get("activeConfigSet"))
    for group in config.findall("ConfigSet") or [config]:
        if group is not active and group is not config:
            out.append(f"- Other config set, not in use: {group.get('title') or group.get('id')}")
            continue
        if inputs := _config_values(group, "Input"):
            out.append(
                "- Set by the player (a quest reward set to false is NOT counted in the stats, "
                f"although the character may have it in game): {inputs}"
            )
        if defaults := _config_values(group, "Placeholder"):
            out.append(f"- Defaults PoB2 assumes where nothing is set: {defaults}")
        for block in group.findall("CustomModifierBlock"):
            mods = "; ".join(ln.strip() for ln in (block.text or "").splitlines() if ln.strip())
            if mods:
                off = "" if block.get("enabled", "true") == "true" else " (switched off)"
                out.append(f"- Custom modifiers{off}: {mods}")
    return ["\n### PoB2 Config tab", *out] if out else []


def _item_lines(text: str | None) -> list[str]:
    lines = [_ITEM_TAG_RE.sub("", ln).strip() for ln in (text or "").splitlines()]
    return [ln for ln in lines if ln and not ln.startswith(_ITEM_NOISE)]


def _items(root: ET.Element) -> list[str]:
    items_el = root.find("Items")
    if items_el is None:
        return []
    by_id = {i.get("id"): _item_lines(i.text) for i in items_el.findall("Item")}
    active = _active(items_el, "ItemSet", items_el.get("activeItemSet"))
    squire_set = find_squire_item_set(root)
    used = {s.get("itemId"): s.get("name") or "" for s in (items_el if active is None else active).findall("Slot")}
    if squire_set is not None:
        for s in squire_set.findall("Slot"):
            iid = s.get("itemId")
            if iid and iid != "0":
                used.setdefault(iid, f"Squire {s.get('name') or ''}".strip())
    for socket in root.findall("Tree/Spec/Sockets/Socket"):
        used.setdefault(socket.get("itemId"), "Jewel socket")

    out: list[str] = []
    # The gear list has the mods; base type, item level, quality and the like are only here
    facts = []
    for iid, slot in used.items():
        lines = by_id.get(iid)
        if not lines or len(lines) < 2:
            continue
        has_base = len(lines) > 2 and ":" not in lines[2] and lines[0].upper().endswith(("RARE", "UNIQUE"))
        props = [ln for ln in lines[2:] if _ITEM_FACT_RE.match(ln) or ln in ("Corrupted", "Mirrored")]
        facts.append(f"- {slot}: " + "; ".join([lines[1], *([lines[2]] if has_base else []), *props]))
    if facts:
        out += ["\n### Equipped items: base and properties", *facts]

    spare = [lines for iid, lines in by_id.items() if iid not in used and lines]
    if spare:
        out.append(
            "\n### Items saved in PoB2 but NOT equipped "
            "(older imports included: the player may no longer own them)"
        )
        for lines in spare:
            rarity = lines[0].split(":")[-1].strip().title()
            out.append(f"- {lines[1] if len(lines) > 1 else lines[0]} ({rarity}): " + "; ".join(lines[2:]))
    for other in items_el.findall("ItemSet"):
        if other is active or other is squire_set:
            continue
        worn = [
            f"{s.get('name')}: {by_id[s.get('itemId')][1]}"
            for s in other.findall("Slot")
            if len(by_id.get(s.get("itemId")) or []) > 1
        ]
        out.append(
            f"- Other item set, not in use ({other.get('title') or other.get('id')}): " + ("; ".join(worn) or "empty")
        )
    return out


def _gem_text(gem: ET.Element) -> str:
    name = gem.get("nameSpec") or gem.get("skillId") or "?"
    bits = [f"Lv {gem.get('level')}"] if gem.get("level") not in (None, "nil") else []
    if gem.get("quality") not in (None, "nil", "0"):
        bits.append(f"{gem.get('quality')}% quality")
    if gem.get("corrupted") == "true":
        bits.append("corrupted")
    if gem.get("enabled") == "false":
        bits.append("switched off")
    return f"{name} ({', '.join(bits)})" if bits else name


def _skill_sets(root: ET.Element) -> list[str]:
    """Skill groups the summary does not show in full: switched off, or in another skill set."""
    skills_el = root.find("Skills")
    if skills_el is None:
        return []
    out: list[str] = []
    active = _active(skills_el, "SkillSet", skills_el.get("activeSkillSet"))
    for group in skills_el.findall("SkillSet") or [skills_el]:
        in_use = group is active or group is skills_el
        for skill in group.findall("Skill"):
            gems = skill.findall("Gem")
            off = skill.get("enabled") == "false"
            if not gems or (in_use and not off and all(g.get("enabled") != "false" for g in gems)):
                continue
            if not in_use:
                where = f"in skill set '{group.get('title') or group.get('id')}', not in use"
            else:
                where = "switched off" if off else "some gems switched off"
            out.append(f"- {where}: " + ", ".join(_gem_text(g) for g in gems))
    return ["\n### Skills in PoB2 that are not in use", *out] if out else []


def _skills(details: list[dict[str, Any]] | None) -> list[str]:
    if not details:
        return []
    out = ["\n### What each skill does (PoB2 calculates each one as if it were the main skill; do not add them up)"]
    effects: dict[str, str] = {}
    for skill in details:
        gems = [g for g in skill.get("gems") or [] if g.get("name")]
        if not gems:
            continue
        stats = ", ".join(f"{k}={_number(v)}" for k, v in (skill.get("stats") or {}).items())
        main = " [main skill in PoB2]" if skill.get("main") else ""
        off = "" if skill.get("enabled") else " [switched off]"
        out.append(f"- **{' + '.join(str(g['name']) for g in gems)}**{main}{off}: {stats or 'no stats calculated'}")
        for gem in gems:
            # The same support in several skills is explained once
            quality = f", {gem['quality']}% quality" if gem.get("quality") else ""
            text = " ".join(p for p in (gem.get("description"), "; ".join(gem.get("effects") or [])) if p)
            if text:
                effects.setdefault(f"{gem['name']} (Lv {gem.get('level')}{quality})", " ".join(text.split()))
    if effects:
        out.append("\n### What each equipped gem does, at its own level and quality")
        out += [f"- **{name}**: {text}" for name, text in effects.items()]
    return out


def _tree(root: ET.Element) -> list[str]:
    tree = root.find("Tree")
    if tree is None:
        return []
    active = tree.get("activeSpec") or "1"
    out = []
    for number, spec in enumerate(tree.findall("Spec"), 1):
        if str(number) != active:
            nodes = [n for n in (spec.get("nodes") or "").split(",") if n]
            out.append(f"- {spec.get('title') or f'Tree {number}'}: {len(nodes)} nodes: {','.join(nodes)}")
    return ["\n### Other passive trees saved in PoB2, not in use", *out] if out else []


def build_details(xml_text: str, skills: list[dict[str, Any]] | None = None, build_id: str = "") -> str:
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
    ]
    if notes := (root.findtext("Notes") or "").strip():
        cut = " ... [cut: read the rest with pob-build --section Notes]" if len(notes) > MAX_NOTES_CHARS else ""
        lines += ["\n### Notes written in PoB2", notes[:MAX_NOTES_CHARS] + cut]
    imported = root.find("Import")
    if imported is not None and imported.get("lastLeague"):
        lines.append(f"\n- **League of the imported character:** {imported.get('lastLeague')}")
    if build_id:
        lines.append(f"- **PoB2 build id** (the `--id` of `support-gems`, `runes`, `trade-link` and `pob-build`): {build_id}")
    return "\n".join(lines).strip()


def stored_build_xml(build_id: str) -> tuple[str, dict[str, Any] | None]:
    """The PoB2 XML stored under a build id, or an error result."""
    from app import pob_parser

    build_id = (build_id or "").strip().lower()
    if not BUILD_ID_RE.match(build_id):
        return "", {"error": "Copy the build id from the 'PoB2 build id' line of the build context."}
    try:
        return (pob_parser.BUILD_XML_CACHE_DIR / f"{build_id}.xml").read_text(encoding="utf-8", errors="replace"), None
    except OSError:
        return "", {"error": "That PoB2 build is not stored here."}


def build_section(build_id: str, section: str | None = None) -> dict[str, Any]:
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
    wanted = next((name for name in parts if name.lower() == section.strip().lower()), None)
    if not wanted:
        return {"error": f"No section '{section}'.", "sections": list(parts)}
    return {"section": wanted, "xml": parts[wanted]}
