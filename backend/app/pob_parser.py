from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import logging
import re
import sys
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app._pob_xml_icons import apply_resolved_icons, collect_variant_items, fetch_all_icon_urls
from app._pob_xml_icons import reuse_icons as _reuse_icons_impl
from app._pob_xml_local import (
    collect_local_pob2_builds,
    linux_documents_dirs,
    read_existing_file,
    read_limited_response,
    windows_documents_dirs,
)
from app._pob_xml_parse import (
    build_metadata,
    collect_raw_player_stats,
    has_extra_weapon_set,
    parse_items_section,
    parse_skills_section,
    parse_tree_section,
    read_build_header,
)
from app._pob_xml_parse import calculated_weapon_set as _calculated_weapon_set_impl
from app._pob_xml_parse import main_skill_name as _main_skill_name_impl
from app._pob_xml_parse import parse_pob_config as _parse_pob_config_impl
from app._pob_xml_parse import parse_pob_item_block as _parse_pob_item_block_impl
from app._pob_xml_types import (
    BuildDict,
    BuildVariantDict,
    LocalBuildDict,
    as_dict,
    as_dict_list,
    as_float,
    as_mutable_dict_list,
    as_str,
    dict_of_str_lists,
    first_dict_item,
    is_obj_dict,
)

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


def _calculated_weapon_set(
    selected: int, skill_els: list[ET.Element], main_group: str | None, has_third_set: bool
) -> int:
    """The weapon set PoB2 calculates with: the selected one, unless the main skill is not used in it.

    Mirrors PoB2's ``SkillsTab:GetSocketGroupWeaponSet``: a main skill limited to other sets makes
    PoB2 calculate with the first set it allows. Only characters with an additional weapon set have
    the third one; PoB2 puts a skill limited to a set the character lacks back into the selected set.
    """
    return _calculated_weapon_set_impl(selected, skill_els, main_group, has_third_set)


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
                    text = await read_limited_response(resp, MAX_POB_LINK_RESPONSE_BYTES)
            except httpx.HTTPError as exc:
                raise ValueError("Could not fetch the PoB2 link.") from exc
            return text, raw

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
    except (zlib.error, binascii.Error) as exc:
        raise ValueError(f"Invalid Path of Building 2 code: {exc}") from exc
    if decompressor.unconsumed_tail:
        raise ValueError("The PoB2 code is too large and was rejected.")
    return xml_bytes.decode("utf-8", errors="replace")


_parse_pob_item_block = _parse_pob_item_block_impl


def _parse_pob_player_stats(build_el: ET.Element | None) -> dict[str, object]:
    """Extract PoB2's datamined/calculated <PlayerStat> values directly from <Build>."""
    collected = collect_raw_player_stats(build_el)
    if collected is None:
        return {}
    raw_stats, dps, dps_source = collected

    def pick(*keys: str) -> int | float | None:
        for k in keys:
            if k in raw_stats:
                return raw_stats[k]
        return None

    structured: dict[str, object] = {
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


def _parse_pob_config(root: ET.Element) -> dict[str, object]:
    """Extract active PoB2 <Config> settings (Act/resistance penalty, enemy level, boss, charges, etc.)."""
    return _parse_pob_config_impl(root, POB_DEFAULT_RESISTANCE_PENALTY)


def weapon_set_node_ids(passives: Mapping[str, object]) -> tuple[dict[str, list[str]], str]:
    """The nodes that belong to one weapon set only, by set number, and the set PoB2 calculates with."""
    nodes = dict_of_str_lists(passives.get("weapon_set_nodes"))
    return nodes, str(passives.get("active_weapon_set") or 1)


def passives_in_use(passives: Mapping[str, object], kind: str) -> list[dict[str, object]]:
    """The build's "keystones" or "notables" without those of a weapon set that is not active."""
    ws_nodes, active_set = weapon_set_node_ids(passives)
    inactive = {nid for key, ids in ws_nodes.items() if key != active_set for nid in ids}
    return [n for n in as_dict_list(passives.get(kind)) if str(n.get("id")) not in inactive]


def parse_pob_xml(xml_text: str, source_url: str = "") -> BuildDict:
    """Parse PoB2 XML into the exact same visual build schema used by MobalyticsPaperdoll/Skills/Tree."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Could not parse PoB2 XML: {exc}") from exc

    build_el, raw_class, ascendancy, level, pob_character, notes_text = read_build_header(root)
    pob_stats = _parse_pob_player_stats(build_el)
    pob_config = _parse_pob_config(root)
    items = parse_items_section(root, POB_SLOT_MAP, POB_SWAP_SLOT_MAP)
    equipped_items, swap_items, squire_items = items.equipped_items, items.swap_items, items.squire_items
    skills_out, main_skill_candidates = parse_skills_section(root)
    tree = parse_tree_section(root, items.items_by_id, raw_class, ascendancy)
    class_name, selected_ids = tree.class_name, tree.selected_ids
    keystones, notables, jewels = tree.keystones, tree.notables, tree.jewels
    attribute_overrides, weapon_set_nodes = tree.attribute_overrides, tree.weapon_set_nodes
    main_group = build_el.attrib.get("mainSocketGroup") if build_el is not None else None
    weapon_set = _calculated_weapon_set(
        items.weapon_set, main_skill_candidates, main_group, has_extra_weapon_set(notables)
    )
    build_title, tags = build_metadata(build_el, class_name, skills_out)

    return BuildDict({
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
            BuildVariantDict({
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
            })
        ],
    })


# The wait before a failed wiki request is sent once more
WIKI_RETRY_DELAY_S = 1.0


async def _wiki_query(client: httpx.AsyncClient, params: Mapping[str, str]) -> dict[str, object]:
    """The wiki's answer, {} when it has none.

    A server error or a lost connection gets a second try, a timeout does not: the import waits for this.
    """
    problem = "unknown"
    for last_try in (False, True):
        try:
            resp = await client.get(WIKI_API_URL, params={**params, "format": "json"})
            if resp.status_code == 200:
                return as_dict(resp.json())
            problem, retry = f"HTTP {resp.status_code}", resp.status_code >= 500
        except (httpx.TransportError, ValueError) as exc:
            problem, retry = type(exc).__name__, not isinstance(exc, httpx.TimeoutException)
        if last_try or not retry:
            break
        await asyncio.sleep(WIKI_RETRY_DELAY_S)
    logger.warning("PoE 2 wiki gave no item pictures: %s", problem)
    return {}


async def _enrich_pob_icons(build: Mapping[str, object]) -> None:
    """Batch-fetch real PoE 2 item, active skill, and support gem icons from poe2wiki.net."""
    v0 = first_dict_item(build.get("variants"))
    if not v0:
        return
    items = collect_variant_items(v0)
    skills = as_mutable_dict_list(v0.get("skills"))
    try:
        async with httpx.AsyncClient(timeout=15.0, headers=WIKI_HEADERS, follow_redirects=True) as client:

            async def _query(params: Mapping[str, str]) -> dict[str, object]:
                return await _wiki_query(client, params)

            item_files, skill_files, file_to_url = await fetch_all_icon_urls(_query, items, skills)
    except (httpx.HTTPError, ValueError, RuntimeError, OSError) as exc:
        logger.warning("PoB2 wiki icon enrichment failed (non-fatal): %s", exc)
        return
    if file_to_url:
        apply_resolved_icons(items, skills, (item_files, skill_files), file_to_url)


def _get_windows_documents_dirs() -> list[Path]:
    """Resolve the real Windows Documents directory regardless of OS language or OneDrive redirection."""
    return windows_documents_dirs(sys.platform)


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


def _xml_matches_build(xml_text: str, loaded_build: Mapping[str, object]) -> bool:
    """True when a PoB2 save still holds the build that was imported (same saved DPS and Life)."""
    try:
        build_el = ET.fromstring(xml_text).find("Build")
    except ET.ParseError:
        return False
    if build_el is None:
        return False
    saved = _parse_pob_player_stats(build_el)
    known = as_dict(loaded_build.get("pob_stats"))

    def _key(stats: Mapping[str, object]) -> tuple[object, object]:
        offence = as_dict(stats.get("offence"))
        return (
            # The character's own damage: older imports have no minion damage
            0 if offence.get("dps_source") == "MinionDPS" else offence.get("dps") or 0,
            as_dict(stats.get("defence")).get("life"),
        )

    return bool(known) and _key(saved) == _key(known)


def read_build_xml(loaded_build: Mapping[str, object] | None) -> str | None:
    """Return the PoB2 XML behind a loaded build.

    Prefers the snapshot taken at import. Builds imported before snapshots existed fall
    back to the local PoB2 save, but only while it still matches the imported build, so
    the overlay never mixes stats from two different versions of a character.
    """
    if not loaded_build:
        return None
    snapshot = read_existing_file(loaded_build.get("pob_xml_path"))
    if snapshot is not None:
        return snapshot
    local = read_existing_file(loaded_build.get("local_file"))
    if local is None:
        return None
    return local if _xml_matches_build(local, loaded_build) else None


def _get_linux_documents_dirs() -> list[Path]:
    """Read XDG_DOCUMENTS_DIR from ~/.config/user-dirs.dirs (handles localized Linux Documents folders)."""
    return linux_documents_dirs(sys.platform)


def find_local_pob2_builds() -> list[LocalBuildDict]:
    """Find saved Path of Building 2 .xml build files across OS-localized Documents and PoB2 folders."""
    return collect_local_pob2_builds(
        sys.platform,
        _get_windows_documents_dirs(),
        _get_linux_documents_dirs(),
    )


def main_skill_name(root: ET.Element) -> str:
    """The skill PoB2 has selected as the main skill (what all its DPS numbers are about), "" when unknown."""
    return _main_skill_name_impl(root)


def main_skill_of(loaded_build: Mapping[str, object] | None) -> str:
    """``main_skill_name`` of a session's build, also for one imported before ``main_skill`` was stored."""
    if not loaded_build:
        return ""
    if "main_skill" in loaded_build:
        return str(loaded_build["main_skill"] or "")
    try:
        return main_skill_name(ET.fromstring(read_build_xml(loaded_build) or ""))
    except ET.ParseError:
        return ""


def _add_dps_without_barrage(xml_text: str, parsed: BuildDict) -> None:
    """Add ``offence.dps_without_barrage`` when PoB2's DPS counts Barrage's repeats on every shot."""
    from app.item_compare import barrage_matters
    from app.pob_engine import pob_engine

    pob_stats = parsed.get("pob_stats")
    offence = pob_stats.get("offence") if is_obj_dict(pob_stats) else None
    if not is_obj_dict(offence):
        return
    base_dps = as_float(offence.get("dps"))
    if not base_dps:
        return
    off = as_dict(pob_engine.dps_without_barrage(xml_text))
    off_dps = as_float(off.get("dps"))
    if off and off.get("dps_stat") == offence.get("dps_source") and barrage_matters(base_dps, off_dps) and off_dps is not None:
        offence["dps_without_barrage"] = round(off_dps, 1)


def _parse_import(xml_text: str, source_url: str, prefer: str = "") -> tuple[str, BuildDict]:
    """What every PoB2 import goes through: a main skill that deals damage, and its DPS without Barrage."""
    xml_text, parsed = _with_damage_skill(xml_text, source_url, prefer)
    _add_dps_without_barrage(xml_text, parsed)
    return xml_text, parsed


def _with_damage_skill(xml_text: str, source_url: str, prefer: str = "") -> tuple[str, BuildDict]:
    """Parse an import; when its main skill deals no damage, let PoB2 calculate with one that does:
    ``prefer`` (the skill used before) or else the one that deals the most.

    Someone who last looked at Wind Dancer or an aura in PoB2 saves that as the main skill, and then no
    item or passive changes any DPS. Only the app's copy changes, never the PoB2 save. ``auto_main_skill``
    names both skills, so the app can say so. The import is kept as it is when PoB2 cannot help.
    """
    from app.pob_engine import pob_engine

    parsed = parse_pob_xml(xml_text, source_url=source_url)
    offence = as_dict(as_dict(parsed.get("pob_stats")).get("offence"))
    # An average hit alone (a herald) is no DPS: every comparison would still be 0 to 0
    if offence.get("dps") and offence.get("dps_source") != "AverageDamage":
        return xml_text, parsed
    picked = as_dict(pob_engine.pick_damage_skill(xml_text, prefer))
    picked_xml = picked.get("xml")
    if not picked.get("changed") or not isinstance(picked_xml, str):
        return xml_text, parsed
    try:
        changed = parse_pob_xml(picked_xml, source_url=source_url)
    except ValueError:
        return xml_text, parsed
    changed["auto_main_skill"] = {"skill": as_str(picked.get("skill")), "selected": as_str(picked.get("selected"))}
    return picked_xml, changed


async def import_local_pob2_xml(file_path: str | None = None, prefer_skill: str = "") -> BuildDict:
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


def reuse_icons(build: Mapping[str, object], previous: Mapping[str, object] | None) -> list[dict[str, object]]:
    """Fill empty pictures from another build that has them, matched by name. Returns the items still without one."""
    return _reuse_icons_impl(build, previous)


async def rebuild_build_from_xml(xml_text: str, previous: Mapping[str, object]) -> BuildDict:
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
        except (TimeoutError, httpx.HTTPError, ValueError, OSError, RuntimeError):
            logger.debug("Skipping local change icon enrichment", exc_info=True)
    return parsed


async def import_pob2_build(code_or_url: str) -> BuildDict:
    raw_code, source_url = await _resolve_raw_code(code_or_url)
    xml_text, parsed = await asyncio.to_thread(_parse_import, decode_pob_xml(raw_code), source_url)
    parsed["pob_xml_path"] = cache_build_xml(xml_text)
    await _enrich_pob_icons(parsed)
    return parsed
