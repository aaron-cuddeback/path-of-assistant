from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import logging
import math
import os
import re
import sys
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.item_parser import parse_single_item
from app.mobalytics_parser import SLOT_LABELS
from app.passive_tree import get_passive_tree
from app.squire import SQUIRE_SLOT_LABELS, find_squire_item_set
from app.weapon_dps import resolve_pob_range

logger = logging.getLogger(__name__)

WIKI_API_URL = "https://www.poe2wiki.net/w/api.php"
WIKI_HEADERS = {
    "User-Agent": "PoE2BuildAssistant/1.0 (https://poe2wiki.net)",
    "Accept": "application/json",
}

POB_SLOT_MAP: dict[str, str] = {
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


# Weapon sets 2 and 3, as PoB2 names their slots -> (slot id, label)
POB_SWAP_SLOT_MAP: dict[str, tuple[str, str]] = {
    "Weapon 1 Swap": ("mainHandSwap", "Weapon Set 2 Main Hand"),
    "Weapon 2 Swap": ("offHandSwap", "Weapon Set 2 Off Hand"),
    "Weapon 1 Set 3": ("mainHandSet3", "Weapon Set 3 Main Hand"),
    "Weapon 2 Set 3": ("offHandSet3", "Weapon Set 3 Off Hand"),
}


def _active_weapon_set(attrib: dict[str, str]) -> int:
    """The weapon set (1-3) selected in an item set; older saves only say whether it is the second."""
    number = attrib.get("weaponSet", "")
    if number in ("1", "2", "3"):
        return int(number)
    return 2 if attrib.get("useSecondWeaponSet") == "true" else 1


def _calculated_weapon_set(
    selected: int, skill_els: list[ET.Element], main_group: str | None, has_third_set: bool
) -> int:
    """The weapon set PoB2 calculates with: the selected one, unless the main skill is not used in it.

    Mirrors PoB2's ``SkillsTab:GetSocketGroupWeaponSet``: a main skill limited to other sets makes
    PoB2 calculate with the first set it allows. Only characters with an additional weapon set have
    the third one; PoB2 puts a skill limited to a set the character lacks back into the selected set.
    """
    if not skill_els:
        return selected
    number = int(main_group) if (main_group or "").isdigit() else 1
    attrib = skill_els[min(max(number, 1), len(skill_els)) - 1].attrib
    allowed = {n: attrib.get(f"set{n}", "true") == "true" for n in (1, 2, 3)}
    saved_before_third_set = "set3" not in attrib and not (allowed[1] and allowed[2])
    if saved_before_third_set or not (has_third_set or selected == 3):
        allowed[3] = False
    if allowed.get(selected):
        return selected
    return next((n for n in (1, 2, 3) if allowed[n]), selected)


ALLOWED_POB_HOSTS = {"pobb.in", "pastebin.com"}
MAX_POB_LINK_RESPONSE_BYTES = 2_000_000


async def _resolve_raw_code(code_or_url: str) -> tuple[str, str]:
    """Resolve a pobb.in / pastebin URL or raw PoB2 base64 code into (raw_code, source_url)."""
    raw = code_or_url.strip()
    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        hostname = (parsed.hostname or "").lower()
        host = hostname[4:] if hostname.startswith("www.") else hostname
        if parsed.scheme != "https" or host not in ALLOWED_POB_HOSTS:
            raise ValueError(
                "Only pobb.in and pastebin.com links are supported."
            )

        # Always rebuild the fetch URL from a fixed scheme+host; never reuse
        # the user-supplied URL, even for an already-allowlisted host.
        if host == "pobb.in":
            path_id = parsed.path.strip("/").split("/")[0]
            if not path_id:
                raise ValueError("Invalid pobb.in link.")
            fetch_url = f"https://pobb.in/{path_id}/raw"
        else:
            path_id = parsed.path.strip("/").split("/")[-1]
            if not path_id:
                raise ValueError("Invalid pastebin.com link.")
            fetch_url = f"https://pastebin.com/raw/{path_id}"

        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=False,
            headers={"User-Agent": "PoE2BuildAssistant/1.0"},
        ) as client:
            try:
                async with client.stream("GET", fetch_url) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        raise ValueError("The PoB2 link returned a redirect and was rejected.")
                    resp.raise_for_status()

                    content_length = resp.headers.get("content-length")
                    if content_length and int(content_length) > MAX_POB_LINK_RESPONSE_BYTES:
                        raise ValueError("The PoB2 link returned an unexpectedly large response.")

                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_POB_LINK_RESPONSE_BYTES:
                            raise ValueError("The PoB2 link returned an unexpectedly large response.")
                        chunks.append(chunk)
            except httpx.HTTPError as exc:
                raise ValueError("Could not fetch the PoB2 link.") from exc

            text = b"".join(chunks).decode("utf-8", errors="replace")
            return text.strip(), raw

    return raw, ""


MAX_DECOMPRESSED_XML_BYTES = 20 * 1024 * 1024  # 20MB is far beyond any real PoB2 build


def decode_pob_xml(raw_code: str) -> str:
    """Decode a Path of Building 2 base64+zlib export string into raw XML."""
    compact = re.sub(r"\s+", "", raw_code.strip())
    if compact.startswith("<PathOfBuilding"):
        return raw_code.strip()

    # Standard PoB encoding uses URL-safe base64 (- and _)
    b64 = compact.replace("-", "+").replace("_", "/")
    pad = len(b64) % 4
    if pad:
        b64 += "=" * (4 - pad)

    try:
        compressed = base64.b64decode(b64)
        decompressor = zlib.decompressobj()
        xml_bytes = decompressor.decompress(compressed, MAX_DECOMPRESSED_XML_BYTES)
        if decompressor.unconsumed_tail:
            raise ValueError("The PoB2 code is too large and was rejected.")
        return xml_bytes.decode("utf-8", errors="replace")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Invalid Path of Building 2 code: {exc}") from exc


def _build_item(item_data: dict[str, Any], slot: str, slot_label: str) -> dict[str, Any]:
    """A parsed PoB2 item block as the build's item dict for one slot."""
    return {
        "slot": slot,
        "slot_label": slot_label,
        "name": item_data["name"],
        "slug": item_data["name"].lower().replace(" ", "-"),
        "item_class": item_data.get("base_type") or "",
        "base_type": item_data.get("base_type") or "",
        "quality": item_data.get("quality") or 0,
        "is_unique": item_data["is_unique"],
        "rarity": item_data["rarity"],
        "icon_url": "",
        "stats": item_data.get("stats") or [],
        "modifiers": item_data.get("modifiers") or [],
        "runes": item_data.get("runes") or [],
        "rune_mods": item_data.get("rune_mods") or [],
        "sockets": item_data.get("sockets") or 0,
    }


def _skill_display_name(skill_id: str) -> str:
    """'ManaDrainPlayer' -> 'Mana Drain': a readable name for a granted skill PoB2 stores by id only."""
    name = re.sub(r"Player$", "", skill_id.strip())
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).strip() or skill_id


def _parse_pob_item_block(raw_text: str) -> dict[str, Any]:
    """Parse PoB XML <Item> text into our standard item dict."""
    lines = [ln.strip() for ln in raw_text.strip().splitlines() if ln.strip()]
    rarity = "Rare"
    name = ""
    base_type = ""
    mods: list[str] = []
    stats: list[str] = []
    quality = 0
    runes: list[str] = []
    rune_mods: list[str] = []
    sockets = 0

    # Try our deterministic Ctrl+C parser first if it has section separators
    if "--------" in raw_text:
        parsed = parse_single_item(raw_text)
        if "error" not in parsed:
            rarity = parsed.get("rarity") or "Rare"
            name = parsed.get("name") or parsed.get("base_type") or "Item"
            base_type = parsed.get("base_type") or ""
            mods = parsed.get("mods") or []
            if parsed.get("dps"):
                d = parsed["dps"]
                stats.append(f"Total DPS: {d.get('total_dps')} (pDPS {d.get('physical_dps')} / eDPS {d.get('elemental_dps')})")
            for k, v in (parsed.get("defences") or {}).items():
                stats.append(f"{k.replace('_', ' ').title()}: {v}")
            for ln in lines:
                # A game copy lists no rune names, only what they grant: '... (rune)' mod lines
                if ln.startswith("Sockets:"):
                    sockets = len(ln.split(":", 1)[1].split())
                elif ln.startswith("Rune:"):
                    rune_name = ln.split(":", 1)[1].strip()
                    if rune_name and rune_name.lower() != "none":
                        runes.append(rune_name)
            rune_mods = [str(m) for m in mods if "(rune)" in str(m).lower()]
            return {
                "name": name,
                "base_type": base_type,
                "rarity": rarity,
                "is_unique": rarity.lower() == "unique",
                "stats": stats,
                "modifiers": mods,
                "quality": parsed.get("quality") or 0,
                "runes": runes,
                "rune_mods": rune_mods,
                "sockets": sockets,
                "parsed_full": parsed,
            }

    # Standard PoB XML item format (no -------- separators)
    header_lines: list[str] = []
    in_mods = False
    meta_prefixes = (
        "Rarity:", "Unique ID:", "Item Level:", "Quality:", "Sockets:",
        "LevelReq:", "Implicits:", "Prefix:", "Suffix:", "Crafted:", "Armour:",
        "Evasion:", "Energy Shield:", "Physical Damage:", "Elemental Damage:",
        "Critical Hit Chance:", "Attacks per Second:", "Variant:", "Selected Variant:",
        "Has Alt Variant:", "League:", "Radius:",
    )

    for ln in lines:
        if ln.startswith("Rarity:"):
            rarity = ln.split(":", 1)[1].strip().title()
        elif ln.startswith("Quality:"):
            q = _to_number(ln.split(":", 1)[1].strip().lstrip("+").rstrip("%"))
            quality = q if isinstance(q, (int, float)) else 0
        elif ln.startswith(("Armour:", "Evasion:", "Energy Shield:", "Physical Damage:", "Elemental Damage:", "Critical Hit Chance:", "Attacks per Second:")):
            stats.append(ln)
            in_mods = True
        elif ln.startswith("Rune:"):
            # The socketed rune's name; what it grants follows as {rune}-tagged mod lines
            rune_name = ln.split(":", 1)[1].strip()
            if rune_name and rune_name.lower() != "none":
                runes.append(rune_name)
        elif ln.startswith("Sockets:"):
            sockets = len(ln.split(":", 1)[1].split())
        elif ln.startswith("Implicits:"):
            in_mods = True
        elif ln.startswith(meta_prefixes):
            continue
        elif not in_mods and len(header_lines) < 2:
            header_lines.append(ln)
        else:
            # '{range:0.5}(120-160)% increased Physical Damage' -> '140% increased Physical Damage',
            # the rolled value PoB2 shows; then strip the remaining PoB tags like {crafted}
            clean_mod = re.sub(r"\{[^}]+\}", "", resolve_pob_range(ln)).strip()
            if clean_mod:
                mods.append(clean_mod)
                if "{rune}" in ln:
                    rune_mods.append(clean_mod)

    if len(header_lines) >= 2:
        name, base_type = header_lines[0], header_lines[1]
    elif len(header_lines) == 1:
        name = base_type = header_lines[0]
    else:
        name = "PoB Item"

    return {
        "name": name,
        "base_type": base_type,
        "rarity": rarity,
        "is_unique": rarity.lower() == "unique",
        "stats": stats[:6],
        "modifiers": mods,
        "quality": quality,
        "runes": runes,
        "rune_mods": rune_mods,
        "sockets": sockets,
    }


def _to_number(raw: str | None) -> int | float | None:
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        val = float(s)
        # PoB2 writes "inf" for e.g. the max chaos hit of an immune build; JSON has no inf or NaN
        if not math.isfinite(val):
            return None
        return int(val) if val.is_integer() else round(val, 2)
    except ValueError:
        return None


def _parse_pob_player_stats(build_el: ET.Element | None) -> dict[str, Any]:
    """Extract PoB2's datamined/calculated <PlayerStat> values directly from <Build>."""
    if build_el is None:
        return {}

    raw_stats: dict[str, int | float] = {}
    for ps in build_el.findall("PlayerStat"):
        stat_name = (ps.attrib.get("stat") or "").strip()
        num = _to_number(ps.attrib.get("value"))
        if stat_name and num is not None:
            raw_stats[stat_name] = num

    if not raw_stats:
        return {}

    def pick(*keys: str) -> int | float | None:
        for k in keys:
            if k in raw_stats:
                return raw_stats[k]
        return None

    def pick_positive(*keys: str) -> int | float | None:
        for k in keys:
            v = raw_stats.get(k)
            if v is not None and v > 0:
                return v
        return pick(*keys)

    dps = pick_positive("FullDPS", "CombinedDPS", "TotalDPS", "AverageDamage")
    dps_source = next(
        (k for k in ("FullDPS", "CombinedDPS", "TotalDPS", "AverageDamage") if raw_stats.get(k, 0) > 0),
        "",
    )
    if not dps_source:
        # What minions deal is saved apart, in <MinionStat>: the character's own DPS is 0 then
        minion_dps = next(
            (_to_number(ms.attrib.get("value")) for ms in build_el.findall("MinionStat") if ms.attrib.get("stat") == "CombinedDPS"),
            None,
        )
        if minion_dps and minion_dps > 0:
            dps, dps_source = minion_dps, "MinionDPS"

    structured: dict[str, Any] = {
        "offence": {
            "dps": dps,
            "dps_source": dps_source,
            "full_dps": pick("FullDPS"),
            "combined_dps": pick("CombinedDPS"),
            "total_dps": pick("TotalDPS"),
            "average_hit": pick("AverageDamage", "AverageHit"),
            "speed": pick("Speed"),
            "crit_chance": pick("CritChance"),
            "crit_multiplier": pick("CritMultiplier"),
            "hit_chance": pick("HitChance"),
        },
        "defence": {
            "life": pick("Life"),
            "life_unreserved": pick("LifeUnreserved"),
            "energy_shield": pick("EnergyShield"),
            "mana": pick("Mana"),
            "mana_unreserved": pick("ManaUnreserved"),
            "spirit": pick("Spirit"),
            "spirit_unreserved": pick("SpiritUnreserved"),
            "armour": pick("Armour"),
            "evasion": pick("Evasion"),
            "block_chance": pick("BlockChance", "EffectiveBlockChance"),
            "ehp": pick("TotalEHP"),
            "phys_max_hit": pick("PhysicalMaximumHitTaken"),
            "fire_max_hit": pick("FireMaximumHitTaken"),
            "cold_max_hit": pick("ColdMaximumHitTaken"),
            "lightning_max_hit": pick("LightningMaximumHitTaken"),
            "chaos_max_hit": pick("ChaosMaximumHitTaken"),
        },
        "resistances": {
            "fire": pick("FireResist"),
            "fire_overcap": pick("FireResistOverCap"),
            "cold": pick("ColdResist"),
            "cold_overcap": pick("ColdResistOverCap"),
            "lightning": pick("LightningResist"),
            "lightning_overcap": pick("LightningResistOverCap"),
            "chaos": pick("ChaosResist"),
            "chaos_overcap": pick("ChaosResistOverCap"),
        },
        "attributes": {
            "str": pick("Str"),
            "dex": pick("Dex"),
            "int": pick("Int"),
        },
        "movement_speed_mod": pick("EffectiveMovementSpeedMod"),
        "raw": raw_stats,
    }
    return structured


# PoB2 omits settings left at their default from the XML; its default penalty is "Endgame (-60%)"
POB_DEFAULT_RESISTANCE_PENALTY = -60


def _parse_pob_config(root: ET.Element) -> dict[str, Any]:
    """Extract active PoB2 <Config> settings (Act/resistance penalty, enemy level, boss, charges, etc.)."""
    config_el = root.find("Config")
    if config_el is None:
        return {}

    active_id = config_el.attrib.get("activeConfigSet")
    config_sets = config_el.findall("ConfigSet")
    target_set = None
    for cset in config_sets:
        if active_id and cset.attrib.get("id") == active_id:
            target_set = cset
            break
    if target_set is None and config_sets:
        target_set = config_sets[0]

    input_parent = target_set if target_set is not None else config_el
    inputs: dict[str, Any] = {}
    for inp in input_parent.findall("Input"):
        name = (inp.attrib.get("name") or "").strip()
        if not name:
            continue
        if "boolean" in inp.attrib:
            val = inp.attrib["boolean"].strip().lower() == "true"
            if val:
                inputs[name] = True
        elif "number" in inp.attrib:
            num = _to_number(inp.attrib["number"])
            if num is not None:
                inputs[name] = num
        elif "string" in inp.attrib:
            sval = inp.attrib["string"].strip()
            if sval:
                inputs[name] = sval

    summary: dict[str, Any] = {
        "title": (target_set.attrib.get("title") if target_set is not None else "") or "Default",
        "resistance_penalty": inputs.get("resistancePenalty", POB_DEFAULT_RESISTANCE_PENALTY),
        "enemy_level": inputs.get("enemyLevel"),
        "enemy_is_boss": inputs.get("enemyIsBoss"),
        "inputs": inputs,
    }
    return summary


def weapon_set_node_ids(passives: dict[str, Any]) -> tuple[dict[str, list[str]], str]:
    """The nodes that belong to one weapon set only, by set number, and the set PoB2 calculates with."""
    stored = passives.get("weapon_set_nodes")
    nodes = {
        str(key): [str(n) for n in ids]
        for key, ids in (stored.items() if isinstance(stored, dict) else ())
        if isinstance(ids, list) and ids
    }
    return nodes, str(passives.get("active_weapon_set") or 1)


def passives_in_use(passives: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    """The build's "keystones" or "notables" without those of a weapon set that is not active."""
    ws_nodes, active_set = weapon_set_node_ids(passives)
    inactive = {nid for key, ids in ws_nodes.items() if key != active_set for nid in ids}
    return [n for n in passives.get(kind) or [] if isinstance(n, dict) and str(n.get("id")) not in inactive]


def parse_pob_xml(xml_text: str, source_url: str = "") -> dict[str, Any]:
    """Parse PoB2 XML into the exact same visual build schema used by MobalyticsPaperdoll/Skills/Tree."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Could not parse PoB2 XML: {exc}") from exc

    build_el = root.find("Build")
    class_name = (build_el.attrib.get("className") if build_el is not None else "") or ""
    ascendancy = (build_el.attrib.get("ascendClassName") if build_el is not None else "") or ""
    level = (build_el.attrib.get("level") if build_el is not None else "") or ""
    if ascendancy.lower() in {"none", ""}:
        ascendancy = ""

    pob_stats = _parse_pob_player_stats(build_el)
    pob_config = _parse_pob_config(root)
    # Set by PoB2 when the build was imported from a character; the same in every save of it
    import_el = root.find("Import")
    pob_character = (import_el.attrib.get("lastCharacterHash") if import_el is not None else "") or ""

    # 1. Parse Items & Active ItemSet slots
    items_by_id: dict[str, dict[str, Any]] = {}
    items_el = root.find("Items")
    if items_el is not None:
        for it_el in items_el.findall("Item"):
            iid = it_el.attrib.get("id")
            if iid and it_el.text:
                items_by_id[iid] = _parse_pob_item_block(it_el.text)

    equipped_items: list[dict[str, Any]] = []
    swap_items: list[dict[str, Any]] = []
    squire_items: list[dict[str, Any]] = []
    weapon_set = 1
    if items_el is not None:
        active_set_id = items_el.attrib.get("activeItemSet")
        item_sets = items_el.findall("ItemSet")
        target_set = None
        for iset in item_sets:
            if active_set_id and iset.attrib.get("id") == active_set_id:
                target_set = iset
                break
        if target_set is None and item_sets:
            target_set = item_sets[0]

        slot_parent = target_set if target_set is not None else items_el
        weapon_set = _active_weapon_set(slot_parent.attrib)
        for slot_el in slot_parent.findall("Slot"):
            pob_slot = slot_el.attrib.get("name", "")
            iid = slot_el.attrib.get("itemId", "")
            mapped_slot = POB_SLOT_MAP.get(pob_slot)
            if not mapped_slot or not iid or iid == "0" or iid not in items_by_id:
                continue
            equipped_items.append(_build_item(items_by_id[iid], mapped_slot, SLOT_LABELS.get(mapped_slot, pob_slot)))

        # The other weapon sets are kept apart from ``items``: the overlay's slot matching only
        # knows the first set's slots.
        for slot_el in slot_parent.findall("Slot"):
            pob_slot = slot_el.attrib.get("name", "")
            iid = slot_el.attrib.get("itemId", "")
            swap_slot = POB_SWAP_SLOT_MAP.get(pob_slot)
            if swap_slot and iid and iid != "0" and iid in items_by_id:
                swap_items.append(_build_item(items_by_id[iid], swap_slot[0], swap_slot[1]))

        squire_set = find_squire_item_set(root)
        if squire_set is not None:
            for slot_el in squire_set.findall("Slot"):
                pob_slot = slot_el.attrib.get("name", "")
                iid = slot_el.attrib.get("itemId", "")
                mapped_slot = POB_SLOT_MAP.get(pob_slot)
                if not mapped_slot or mapped_slot not in SQUIRE_SLOT_LABELS:
                    continue
                if not iid or iid == "0" or iid not in items_by_id:
                    continue
                squire_items.append(
                    _build_item(items_by_id[iid], mapped_slot, SQUIRE_SLOT_LABELS[mapped_slot])
                )

    # 2. Parse Skills & Support Gems
    skills_out: list[dict[str, Any]] = []
    main_skill_candidates: list[ET.Element] = []
    skills_el = root.find("Skills")
    if skills_el is not None:
        active_skill_set = skills_el.attrib.get("activeSkillSet")
        skill_sets = skills_el.findall("SkillSet")
        target_ss = None
        for ss in skill_sets:
            if active_skill_set and ss.attrib.get("id") == active_skill_set:
                target_ss = ss
                break
        if target_ss is None and skill_sets:
            target_ss = skill_sets[0]

        skill_parent = target_ss if target_ss is not None else skills_el
        main_skill_candidates = skill_parent.findall("Skill")
        for sk_el in skill_parent.findall("Skill"):
            if sk_el.attrib.get("enabled", "true").lower() == "false":
                continue
            source = (sk_el.attrib.get("source") or "").strip()
            if source == "Thorns":
                # PoB2's own pseudo-skill for calculating Thorns damage, not a skill the character has
                continue
            gems = [
                g
                for g in sk_el.findall("Gem")
                if g.attrib.get("enabled", "true").lower() != "false"
            ]
            if not gems:
                continue

            active_name = ""
            active_level: int | float | None = None
            active_quality: int | float | None = None
            supports: list[dict[str, Any]] = []
            for idx, g in enumerate(gems):
                gname = (g.attrib.get("nameSpec") or "").strip()
                if not gname:
                    # No gem behind it: a skill granted by an item or passive, stored by internal id
                    gname = (sk_el.attrib.get("label") or "").strip() or _skill_display_name(
                        g.attrib.get("skillId") or ""
                    )
                if not gname:
                    continue
                is_support = (
                    "support" in (g.attrib.get("gemId") or "").lower()
                    or "support" in (g.attrib.get("skillId") or "").lower()
                    or (idx > 0 and bool(active_name))
                )
                glevel = _to_number(g.attrib.get("level"))
                gquality = _to_number(g.attrib.get("quality"))
                if not active_name and not is_support:
                    active_name, active_level, active_quality = gname, glevel, gquality
                else:
                    supports.append({"name": gname, "icon_url": "", "level": glevel, "quality": gquality})

            if not active_name and supports:
                first = supports.pop(0)
                active_name, active_level, active_quality = first["name"], first.get("level"), first.get("quality")
            if active_name:
                skills_out.append(
                    {
                        "name": active_name,
                        "icon_url": "",
                        "gem_icon_url": "",
                        "level": active_level,
                        "quality": active_quality,
                        "supports": supports,
                        # "Default Attack", "Item:6:Name", ...: where PoB2 says a gemless skill comes from
                        "source": source,
                    }
                )

    # 3. Parse Passive Tree Selected Nodes & Resolve Against Local tree.json
    selected_ids: list[str] = []
    weapon_set_nodes: dict[str, list[str]] = {}
    attribute_overrides: dict[str, list[str]] = {}
    jewels: list[dict[str, Any]] = []
    tree = get_passive_tree()
    tree_el = root.find("Tree")
    if tree_el is not None:
        active_spec = int(tree_el.attrib.get("activeSpec") or 1)
        specs = tree_el.findall("Spec")
        spec = specs[active_spec - 1] if 0 < active_spec <= len(specs) else (specs[0] if specs else None)
        if spec is not None:
            internal_id = spec.get("classInternalId")
            if internal_id:
                class_name = next(
                    (c["name"] for c in tree.classes if str(c.get("integerId")) == internal_id),
                    class_name,
                )
            raw_nodes = spec.attrib.get("nodes") or ""
            selected_ids = [n.strip() for n in raw_nodes.split(",") if n.strip().isdigit()]
            # ``nodes`` also lists every weapon-set passive; PoB2 keeps which set each belongs to in
            # <WeaponSet1> / <WeaponSet2> (and 3) children. Only one set applies at a time.
            for child in spec:
                ws_match = re.fullmatch(r"WeaponSet(\d)", child.tag)
                if ws_match:
                    ws_ids = [n.strip() for n in (child.attrib.get("nodes") or "").split(",") if n.strip().isdigit()]
                    if ws_ids:
                        weapon_set_nodes[ws_match.group(1)] = ws_ids
            override_el = spec.find("Overrides/AttributeOverride")
            if override_el is not None:
                for key, attr in (("str", "strNodes"), ("dex", "dexNodes"), ("int", "intNodes")):
                    ids = [n.strip() for n in (override_el.attrib.get(attr) or "").split(",") if n.strip().isdigit()]
                    if ids:
                        attribute_overrides[key] = ids
            for socket_el in spec.findall("Sockets/Socket"):
                jewel = items_by_id.get(socket_el.attrib.get("itemId") or "")
                if jewel:
                    node_id = (socket_el.attrib.get("nodeId") or "").strip()
                    jewels.append({**_build_item(jewel, "jewel", "Jewel"), "node_id": node_id})

    tree = tree.for_character(class_name, ascendancy)
    selected_ids = [tree.canonical_id(nid) for nid in selected_ids]
    weapon_set_nodes = {key: [tree.canonical_id(nid) for nid in ids] for key, ids in weapon_set_nodes.items()}
    keystones: list[dict[str, Any]] = []
    notables: list[dict[str, Any]] = []
    for nid in selected_ids:
        node = tree.nodes.get(nid)
        if not node:
            continue
        if node.get("isKeystone"):
            keystones.append({"id": nid, "name": node["name"], "stats": node.get("stats", [])})
        elif node.get("isNotable"):
            notables.append({"id": nid, "name": node["name"], "stats": node.get("stats", [])})

    weapon_set = _calculated_weapon_set(
        weapon_set,
        main_skill_candidates,
        build_el.attrib.get("mainSocketGroup") if build_el is not None else None,
        any("additional Weapon Set" in stat for node in notables for stat in node["stats"]),
    )

    # Notes
    notes_el = root.find("Notes")
    notes_text = (notes_el.text or "").strip()[:2000] if notes_el is not None else ""

    title_parts = [p for p in [ascendancy or class_name, skills_out[0]["name"] if skills_out else ""] if p]
    build_title = " ".join(title_parts) if title_parts else "PoB2 Character"
    if level:
        build_title = f"{build_title} (Lv {level})"

    tags = [t for t in [class_name, ascendancy, f"Lv {level}" if level else "", "PoB2 Import"] if t]

    return {
        "url": source_url or f"pob2://{build_title.lower().replace(' ', '-')}",
        "title": build_title,
        "author": "PoB2 Import",
        "tags": tags,
        "guide_notes": notes_text,
        "class_name": class_name,
        "ascendancy": ascendancy,
        "level": level,
        "pob_stats": pob_stats,
        "pob_config": pob_config,
        "pob_character": pob_character,
        "main_skill": main_skill_name(root),
        "variants": [
            {
                "id": "pob-main",
                "title": "PoB2 Character",
                "items": equipped_items,
                "skills": skills_out,
                "gem_requirements": {},
                "passives": {
                    "total_selected": len(selected_ids),
                    "selected_ids": selected_ids,
                    "keystones": keystones,
                    "notables": notables[:40],
                    "attribute_overrides": attribute_overrides,
                    "jewels": jewels,
                    "weapon_set_nodes": weapon_set_nodes,
                    "active_weapon_set": weapon_set,
                },
                "swap_items": swap_items,
                "squire_items": squire_items,
                "weapon_set": weapon_set,
            }
        ],
    }


def _candidate_wiki_names(name: str) -> list[str]:
    """Generate clean lookup variants for PoE 2 items/gems (handles Magic affixes, tier prefixes & Roman numerals)."""
    clean = " ".join(name.strip().split())
    if not clean:
        return []
    out = [clean]

    # Strip trailing "of <Suffix>" (e.g. "Heated Iron Ring of the Lynx" -> "Heated Iron Ring")
    no_of = re.sub(r"\s+of\s+.*$", "", clean, flags=re.I).strip()
    if no_of and no_of != clean:
        out.append(no_of)

    # Strip Advanced / Expert / Superior / Exceptional prefixes
    for base in list(out):
        stripped_prefix = re.sub(
            r"^(?:Advanced|Expert|Superior|Exceptional)\s+", "", base, flags=re.I
        ).strip()
        if stripped_prefix and stripped_prefix not in out:
            out.append(stripped_prefix)

    # Strip Magic item prefix words (e.g. "Simmering Lesser Life Flask" -> "Lesser Life Flask" -> "Life Flask")
    words = no_of.split()
    if len(words) >= 3:
        for drop in (1, 2):
            if len(words) - drop >= 2:
                tail = " ".join(words[drop:])
                if tail not in out:
                    out.append(tail)

    # Strip trailing Roman numeral tiers on PoE 2 support gems (e.g. "Rapid Attacks I" -> "Rapid Attacks")
    stripped_roman = re.sub(r"\s+(?:I|II|III|IV|V)$", "", clean)
    if stripped_roman and stripped_roman not in out:
        out.append(stripped_roman)

    return list(dict.fromkeys(out))


# The wait before a failed wiki request is sent once more
WIKI_RETRY_DELAY_S = 1.0


async def _wiki_query(client: httpx.AsyncClient, params: dict[str, Any]) -> dict[str, Any]:
    """The wiki's answer, {} when it has none.

    A server error or a lost connection gets a second try, a timeout does not: the import waits for this.
    """
    for last_try in (False, True):
        try:
            resp = await client.get(WIKI_API_URL, params={**params, "format": "json"})
            if resp.status_code == 200:
                return resp.json()
            problem, retry = f"HTTP {resp.status_code}", resp.status_code >= 500
        except (httpx.TransportError, ValueError) as exc:
            problem, retry = type(exc).__name__, not isinstance(exc, httpx.TimeoutException)
        if last_try or not retry:
            break
        await asyncio.sleep(WIKI_RETRY_DELAY_S)
    logger.warning("PoE 2 wiki gave no item pictures: %s", problem)
    return {}


async def _enrich_pob_icons(build: dict[str, Any]) -> None:
    """Batch-fetch real PoE 2 item, active skill, and support gem icons from poe2wiki.net."""
    if not build.get("variants"):
        return
    v0 = build["variants"][0]
    items = [*(v0.get("items") or []), *(v0.get("swap_items") or []), *(v0.get("squire_items") or [])]
    skills = v0.get("skills") or []

    item_lookup_names: set[str] = set()
    for it in items:
        for field in ("name", "item_class"):
            val = it.get(field) or ""
            for cand in _candidate_wiki_names(val):
                item_lookup_names.add(cand)
    for sk in skills:
        for cand in _candidate_wiki_names(sk.get("name") or ""):
            item_lookup_names.add(cand)
        for sub in sk.get("supports") or []:
            for cand in _candidate_wiki_names(sub.get("name") or ""):
                item_lookup_names.add(cand)

    skill_lookup_names: set[str] = set()
    for sk in skills:
        for cand in _candidate_wiki_names(sk.get("name") or ""):
            skill_lookup_names.add(cand)

    def _sql_in(names: set[str]) -> str:
        escaped = [n.replace("\\", "\\\\").replace("'", "\\'") for n in list(names)[:120]]
        return ",".join(f"'{n}'" for n in escaped)

    try:
        async with httpx.AsyncClient(timeout=15.0, headers=WIKI_HEADERS, follow_redirects=True) as client:

            async def _icon_files(table: str, name_field: str, icon_field: str, names: set[str], limit: int) -> dict[str, str]:
                """Lower-case name -> "File:..." title."""
                if not names:
                    return {}
                answer = await _wiki_query(
                    client,
                    {
                        "action": "cargoquery",
                        "tables": table,
                        "fields": f"{name_field},{icon_field}",
                        "where": f"{name_field} IN ({_sql_in(names)})",
                        "limit": limit,
                    },
                )
                files: dict[str, str] = {}
                for row in answer.get("cargoquery", []):
                    # Cargo answers with HTML entities (Beira&#039;s Anguish) and spaces in the field names
                    title = {k.replace(" ", "_"): html.unescape(v or "") for k, v in (row.get("title") or {}).items()}
                    if title.get(name_field) and title.get(icon_field):
                        files[title[name_field].lower()] = title[icon_field]
                return files

            item_name_to_file, skill_name_to_file = await asyncio.gather(
                _icon_files("items", "name", "inventory_icon", item_lookup_names, 100),
                _icon_files("skill", "active_skill_name", "skill_icon", skill_lookup_names, 60),
            )

            all_files = list(
                dict.fromkeys(
                    list(item_name_to_file.values()) + list(skill_name_to_file.values())
                )
            )
            if not all_files:
                return

            # Resolve all File:... titles to real PNG URLs in batches of 45
            file_to_url: dict[str, str] = {}
            for i in range(0, len(all_files), 45):
                batch = all_files[i : i + 45]
                answer = await _wiki_query(
                    client, {"action": "query", "titles": "|".join(batch), "prop": "imageinfo", "iiprop": "url"}
                )
                for page in answer.get("query", {}).get("pages", {}).values():
                    title = page.get("title")
                    infos = page.get("imageinfo") or []
                    if title and infos and infos[0].get("url"):
                        file_to_url[title] = infos[0]["url"]

            def _resolve(name_list: list[str], mapping: dict[str, str]) -> str:
                for raw_nm in name_list:
                    for cand in _candidate_wiki_names(raw_nm):
                        f = mapping.get(cand.lower())
                        if f and f in file_to_url:
                            return file_to_url[f]
                return ""

            for it in items:
                # For Unique items match by name first; for Rare items match by base_type (item_class)
                order = [it.get("name") or "", it.get("item_class") or ""]
                if not it.get("is_unique"):
                    order = [it.get("item_class") or "", it.get("name") or ""]
                url = _resolve(order, item_name_to_file)
                if url:
                    it["icon_url"] = url

            for sk in skills:
                sname = sk.get("name") or ""
                surl = _resolve([sname], skill_name_to_file) or _resolve([sname], item_name_to_file)
                if surl:
                    sk["icon_url"] = surl
                for sub in sk.get("supports") or []:
                    sub_url = _resolve([sub.get("name") or ""], item_name_to_file)
                    if sub_url:
                        sub["icon_url"] = sub_url
    except Exception as exc:
        logger.warning("PoB2 wiki icon enrichment failed (non-fatal): %s", exc)


def _get_windows_documents_dirs() -> list[Path]:
    """Resolve the real Windows Documents directory regardless of OS language or OneDrive redirection."""
    dirs: list[Path] = []
    if sys.platform != "win32":
        return dirs

    # 1. Windows Shell API (CSIDL_PERSONAL = 5) — handles localized folders (Belgeler, Dokumente, etc.) & OneDrive
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            dirs.append(Path(buf.value))
    except Exception:
        pass

    # 2. Windows Registry User Shell Folders / Shell Folders ("Personal")
    try:
        import winreg

        for subkey in (
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
        ):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "Personal")
                    if val:
                        dirs.append(Path(os.path.expandvars(str(val))))
            except OSError:
                continue
    except Exception:
        pass

    return dirs


BUILD_XML_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "pob_builds"


def cache_build_xml(xml_text: str, cache_dir: Path | None = None) -> str | None:
    """Keep an imported build's raw PoB2 XML so the PoB2 calc engine can re-run it later."""
    target_dir = cache_dir or BUILD_XML_CACHE_DIR
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / f"{hashlib.sha1(xml_text.encode('utf-8')).hexdigest()}.xml"
        if not path.exists():
            path.write_text(xml_text, encoding="utf-8")
        return str(path)
    except OSError:
        return None


def _xml_matches_build(xml_text: str, loaded_build: dict[str, Any]) -> bool:
    """True when a PoB2 save still holds the build that was imported (same saved DPS and Life)."""
    try:
        build_el = ET.fromstring(xml_text).find("Build")
    except ET.ParseError:
        return False
    if build_el is None:
        return False
    saved = _parse_pob_player_stats(build_el)
    known = loaded_build.get("pob_stats") or {}

    def _key(stats: dict[str, Any]) -> tuple[Any, Any]:
        offence = stats.get("offence") or {}
        return (
            # The character's own damage: older imports have no minion damage
            0 if offence.get("dps_source") == "MinionDPS" else offence.get("dps") or 0,
            (stats.get("defence") or {}).get("life"),
        )

    return bool(known) and _key(saved) == _key(known)


def read_build_xml(loaded_build: dict[str, Any] | None) -> str | None:
    """Return the PoB2 XML behind a loaded build.

    Prefers the snapshot taken at import. Builds imported before snapshots existed fall
    back to the local PoB2 save, but only while it still matches the imported build, so
    the overlay never mixes stats from two different versions of a character.
    """
    if not loaded_build:
        return None
    snapshot = loaded_build.get("pob_xml_path")
    if snapshot and Path(str(snapshot)).is_file():
        try:
            return Path(str(snapshot)).read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    local = loaded_build.get("local_file")
    if local and Path(str(local)).is_file():
        try:
            xml_text = Path(str(local)).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return xml_text if _xml_matches_build(xml_text, loaded_build) else None
    return None


def _get_linux_documents_dirs() -> list[Path]:
    """Read XDG_DOCUMENTS_DIR from ~/.config/user-dirs.dirs (handles localized Linux Documents folders)."""
    if sys.platform == "win32":
        return []
    home = Path.home()
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    user_dirs = xdg_config / "user-dirs.dirs"
    if not user_dirs.is_file():
        return []
    dirs: list[Path] = []
    try:
        for line in user_dirs.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if not stripped.startswith("XDG_DOCUMENTS_DIR="):
                continue
            raw = stripped.split("=", 1)[1].strip().strip('"').strip("'")
            if raw.startswith("$HOME/"):
                dirs.append(home / raw[len("$HOME/"):])
            elif raw == "$HOME":
                dirs.append(home)
            elif raw:
                dirs.append(Path(os.path.expandvars(raw)).expanduser())
    except OSError:
        pass
    return dirs


def find_local_pob2_builds() -> list[dict[str, Any]]:
    """Find saved Path of Building 2 .xml build files across OS-localized Documents and PoB2 folders."""
    home = Path.home()
    candidate_dirs: list[Path] = []

    # Optional explicit override via env var
    custom_dir = os.environ.get("POB2_BUILDS_DIR", "").strip()
    if custom_dir:
        candidate_dirs.append(Path(os.path.expandvars(custom_dir)).expanduser())

    # Native PoB2 on macOS stores saves in Application Support, not Documents or the app bundle.
    if sys.platform == "darwin":
        candidate_dirs.append(home / "Library" / "Application Support" / "Path of Building (PoE2)" / "Builds")

    # Real Windows Documents folder(s) (handles Turkish 'Belgeler', German 'Dokumente', OneDrive, etc.)
    for docs_dir in _get_windows_documents_dirs():
        candidate_dirs.append(docs_dir / "Path of Building (PoE2)" / "Builds")
        candidate_dirs.append(docs_dir / "Path of Building Community (PoE2)" / "Builds")

    # Localized Linux XDG Documents folder(s)
    for docs_dir in _get_linux_documents_dirs():
        candidate_dirs.append(docs_dir / "Path of Building (PoE2)" / "Builds")
        candidate_dirs.append(docs_dir / "Path of Building Community (PoE2)" / "Builds")

    # Standard fallbacks (English Windows, macOS, Linux, OneDrive, AppData)
    base_homes = [home]
    userprofile = os.environ.get("USERPROFILE")
    if userprofile:
        base_homes.append(Path(userprofile))

    for base in base_homes:
        for docs_sub in ("Documents", "OneDrive/Documents", "Belgeler", "OneDrive/Belgeler"):
            candidate_dirs.append(base / docs_sub / "Path of Building (PoE2)" / "Builds")
            candidate_dirs.append(base / docs_sub / "Path of Building Community (PoE2)" / "Builds")

    appdata = os.environ.get("APPDATA")
    if appdata:
        candidate_dirs.append(Path(appdata) / "Path of Building Community (PoE2)" / "Builds")
        candidate_dirs.append(Path(appdata) / "Path of Building (PoE2)" / "Builds")

    # Linux Flatpak / Rusty Path of Building / Wine default prefix paths
    if sys.platform != "win32":
        xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
        flatpak_data = home / ".var" / "app" / "community.pathofbuilding.PathOfBuilding" / "data"
        user = os.environ.get("USER") or home.name
        # Rusty Path of Building saves in userdata/ beside its program files. The install the calc engine
        # uses comes last: it covers POB2_INSTALL_DIR and macOS
        from app.pob_engine import find_pob2_install

        program_dirs = [d / "RustyPathOfBuilding2" for d in (flatpak_data, xdg_data, home / ".local" / "share")]
        program_dirs.extend(filter(None, [find_pob2_install()]))
        for program_dir in program_dirs:
            candidate_dirs.append(program_dir / "userdata" / "Path of Building (PoE2)" / "Builds")
            candidate_dirs.append(program_dir / "Builds")
        candidate_dirs.extend(
            [
                flatpak_data / "Path of Building (PoE2)" / "Builds",
                flatpak_data / "Path of Building Community (PoE2)" / "Builds",
                home / ".wine" / "drive_c" / "users" / user / "Documents" / "Path of Building (PoE2)" / "Builds",
                home / ".wine" / "drive_c" / "users" / user / "Documents" / "Path of Building Community (PoE2)" / "Builds",
            ]
        )

    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for d in candidate_dirs:
        if not d.exists() or not d.is_dir():
            continue
        for xml_file in d.rglob("*.xml"):
            resolved = str(xml_file.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            stat = xml_file.stat()
            found.append(
                {
                    "name": xml_file.stem,
                    "path": resolved,
                    "modified_at": stat.st_mtime,
                }
            )

    found.sort(key=lambda x: x["modified_at"], reverse=True)
    return found


def main_skill_name(root: ET.Element) -> str:
    """The skill PoB2 has selected as the main skill (what all its DPS numbers are about), "" when unknown."""
    build_el, skills_el = root.find("Build"), root.find("Skills")
    if build_el is None or skills_el is None:
        return ""
    sets = skills_el.findall("SkillSet")
    active = skills_el.attrib.get("activeSkillSet")
    parent = next((ss for ss in sets if active and ss.attrib.get("id") == active), sets[0] if sets else skills_el)
    groups, index = parent.findall("Skill"), _to_number(build_el.attrib.get("mainSocketGroup"))
    if not isinstance(index, int) or not 1 <= index <= len(groups):
        return ""
    gem = groups[index - 1].find("Gem")
    if gem is None:
        return ""
    return (gem.attrib.get("nameSpec") or "").strip() or _skill_display_name(gem.attrib.get("skillId") or "")


def main_skill_of(loaded_build: dict[str, Any] | None) -> str:
    """``main_skill_name`` of a session's build, also for one imported before ``main_skill`` was stored."""
    if not loaded_build:
        return ""
    if "main_skill" in loaded_build:
        return str(loaded_build["main_skill"] or "")
    try:
        return main_skill_name(ET.fromstring(read_build_xml(loaded_build) or ""))
    except ET.ParseError:
        return ""


def _add_dps_without_barrage(xml_text: str, parsed: dict[str, Any]) -> None:
    """Add ``offence.dps_without_barrage`` when PoB2's DPS counts Barrage's repeats on every shot."""
    from app.item_compare import barrage_matters
    from app.pob_engine import pob_engine

    offence = (parsed.get("pob_stats") or {}).get("offence") or {}
    if not offence.get("dps"):
        return
    off = pob_engine.dps_without_barrage(xml_text)
    if off and off.get("dps_stat") == offence.get("dps_source") and barrage_matters(offence["dps"], off.get("dps")):
        offence["dps_without_barrage"] = round(float(off["dps"]), 1)


def _parse_import(xml_text: str, source_url: str, prefer: str = "") -> tuple[str, dict[str, Any]]:
    """What every PoB2 import goes through: a main skill that deals damage, and its DPS without Barrage."""
    xml_text, parsed = _with_damage_skill(xml_text, source_url, prefer)
    _add_dps_without_barrage(xml_text, parsed)
    return xml_text, parsed


def _with_damage_skill(xml_text: str, source_url: str, prefer: str = "") -> tuple[str, dict[str, Any]]:
    """Parse an import; when its main skill deals no damage, let PoB2 calculate with one that does:
    ``prefer`` (the skill used before) or else the one that deals the most.

    Someone who last looked at Wind Dancer or an aura in PoB2 saves that as the main skill, and then no
    item or passive changes any DPS. Only the app's copy changes, never the PoB2 save. ``auto_main_skill``
    names both skills, so the app can say so. The import is kept as it is when PoB2 cannot help.
    """
    from app.pob_engine import pob_engine

    parsed = parse_pob_xml(xml_text, source_url=source_url)
    offence = (parsed.get("pob_stats") or {}).get("offence") or {}
    # An average hit alone (a herald) is no DPS: every comparison would still be 0 to 0
    if offence.get("dps") and offence.get("dps_source") != "AverageDamage":
        return xml_text, parsed
    picked = pob_engine.pick_damage_skill(xml_text, prefer)
    if not picked or not picked.get("changed"):
        return xml_text, parsed
    try:
        changed = parse_pob_xml(picked["xml"], source_url=source_url)
    except ValueError:
        return xml_text, parsed
    changed["auto_main_skill"] = {"skill": picked.get("skill") or "", "selected": picked.get("selected") or ""}
    return picked["xml"], changed


async def import_local_pob2_xml(file_path: str | None = None, prefer_skill: str = "") -> dict[str, Any]:
    """Read and parse the latest (or specified) local PoB2 XML build file with full wiki icon enrichment.

    ``prefer_skill``: the main skill used so far, for a save whose own main skill deals no damage.
    """
    local_builds = find_local_pob2_builds()
    if not local_builds:
        where = (
            r"Documents\Path of Building (PoE2)\Builds"
            if sys.platform == "win32"
            else "the folders Path of Building 2 uses (the environment variable POB2_BUILDS_DIR adds another one)"
        )
        raise ValueError(
            f"No saved builds found in {where}. "
            "Import your character in Path of Building 2 and press Ctrl+S to save it first."
        )

    chosen = local_builds[0]
    if file_path:
        match = next((b for b in local_builds if b["path"] == file_path), None)
        if not match:
            raise ValueError("Selected PoB2 build file could not be found.")
        chosen = match

    xml_text = Path(chosen["path"]).read_text(encoding="utf-8", errors="replace")
    xml_text, parsed = await asyncio.to_thread(_parse_import, xml_text, f"pob2-local://{chosen['name']}", prefer_skill)
    parsed["local_file"] = chosen["path"]
    # Snapshot the XML so PoB2 calcs match this import even after the file is re-saved
    parsed["pob_xml_path"] = cache_build_xml(xml_text)
    await _enrich_pob_icons(parsed)
    return parsed


# Longest a local equip waits for the wiki icon of the new item before going on without it
LOCAL_CHANGE_ICON_TIMEOUT_S = 4.0
# Session-build keys that are not derived from the XML and survive a local change
_CARRIED_BUILD_KEYS = ("url", "title", "author", "local_file", "pob_character", "auto_main_skill")


def reuse_icons(build: dict[str, Any], previous: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Fill empty pictures from another build that has them, matched by name. Returns the items still without one."""
    old_v0 = ((previous or {}).get("variants") or [{}])[0] or {}
    old_items = [
        *(old_v0.get("items") or []),
        *(old_v0.get("swap_items") or []),
        *(old_v0.get("squire_items") or []),
    ]
    item_icons = {str(it.get("name")): it["icon_url"] for it in old_items if it.get("icon_url")}
    skill_icons: dict[str, dict[str, Any]] = {}
    for sk in old_v0.get("skills") or []:
        skill_icons[str(sk.get("name"))] = sk
        for sub in sk.get("supports") or []:
            skill_icons.setdefault(str(sub.get("name")), sub)
    v0 = (build.get("variants") or [{}])[0] or {}
    missing: list[dict[str, Any]] = []
    for it in [*(v0.get("items") or []), *(v0.get("swap_items") or []), *(v0.get("squire_items") or [])]:
        if not it.get("icon_url"):
            it["icon_url"] = item_icons.get(str(it.get("name"))) or ""
        if not it["icon_url"]:
            missing.append(it)
    for sk in v0.get("skills") or []:
        known = skill_icons.get(str(sk.get("name"))) or {}
        for key in ("icon_url", "gem_icon_url"):
            sk[key] = sk.get(key) or known.get(key) or ""
        for sub in sk.get("supports") or []:
            sub["icon_url"] = sub.get("icon_url") or (skill_icons.get(str(sub.get("name"))) or {}).get("icon_url") or ""
    return missing


async def rebuild_build_from_xml(xml_text: str, previous: dict[str, Any]) -> dict[str, Any]:
    """Re-derive a session build (items, pob_stats, skills, passives) from changed PoB2 XML.

    Used when the app itself changes the build (an item equipped from the overlay, or that change
    undone). Identity (``url``, ``title``, ``local_file``) is kept from ``previous``; the XML is
    snapshotted like an import, and icons already known are reused so only a new item needs the wiki.
    """
    parsed = parse_pob_xml(xml_text, source_url=str(previous.get("url") or ""))
    for key in _CARRIED_BUILD_KEYS:
        if previous.get(key):
            parsed[key] = previous[key]
    await asyncio.to_thread(_add_dps_without_barrage, xml_text, parsed)
    parsed["pob_xml_path"] = cache_build_xml(xml_text)

    missing = reuse_icons(parsed, previous)
    if missing:
        try:
            await asyncio.wait_for(
                _enrich_pob_icons({"variants": [{"items": missing, "skills": []}]}),
                timeout=LOCAL_CHANGE_ICON_TIMEOUT_S,
            )
        except Exception:  # noqa: BLE001 - an icon is cosmetic; the equip must not fail on it
            pass
    return parsed


async def import_pob2_build(code_or_url: str) -> dict[str, Any]:
    raw_code, source_url = await _resolve_raw_code(code_or_url)
    xml_text, parsed = await asyncio.to_thread(_parse_import, decode_pob_xml(raw_code), source_url)
    parsed["pob_xml_path"] = cache_build_xml(xml_text)
    await _enrich_pob_icons(parsed)
    return parsed
