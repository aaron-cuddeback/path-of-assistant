from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import logging
import os
import re
import sys
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app._pob_xml_icons import (
    IconQuerySpec,
    apply_resolved_icons,
    build_cargo_params,
    chunk_file_titles,
    collect_lookup_names,
    collect_variant_items,
    parse_cargo_icon_files,
    parse_imageinfo_urls,
)
from app._pob_xml_icons import reuse_icons as _reuse_icons_impl
from app._pob_xml_parse import (
    calculated_weapon_set as _calculated_weapon_set_impl,
)
from app._pob_xml_parse import (
    main_skill_name as _main_skill_name_impl,
)
from app._pob_xml_parse import (
    parse_items_section,
    parse_skills_section,
    parse_tree_section,
)
from app._pob_xml_parse import (
    parse_pob_config as _parse_pob_config_impl,
)
from app._pob_xml_parse import (
    parse_pob_item_block as _parse_pob_item_block_impl,
)
from app._pob_xml_parse import (
    parse_pob_player_stats as _parse_pob_player_stats_impl,
)
from app._pob_xml_types import (
    as_dict,
    as_dict_list,
    as_float,
    as_mutable_dict_list,
    as_str,
    as_str_list,
    dict_of_str_lists,
    first_dict_item,
    is_obj_dict,
    is_obj_tuple,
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

ALLOWED_POB_HOSTS = {"pobb.in", "pastebin.com"}
MAX_POB_LINK_RESPONSE_BYTES = 2_000_000
MAX_DECOMPRESSED_XML_BYTES = 20 * 1024 * 1024  # 20MB is far beyond any real PoB2 build
# PoB2 omits settings left at their default from the XML; its default penalty is "Endgame (-60%)"
POB_DEFAULT_RESISTANCE_PENALTY = -60
# The wait before a failed wiki request is sent once more
WIKI_RETRY_DELAY_S = 1.0
BUILD_XML_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "pob_builds"
# Longest a local equip waits for the wiki icon of the new item before going on without it
LOCAL_CHANGE_ICON_TIMEOUT_S = 4.0
# Session-build keys that are not derived from the XML and survive a local change
_CARRIED_BUILD_KEYS = ("url", "title", "author", "local_file", "pob_character", "auto_main_skill")
_POB_FOLDER_NAMES = ("Path of Building (PoE2)", "Path of Building Community (PoE2)")
_DOC_SUBDIRS = ("Documents", "OneDrive/Documents", "Belgeler", "OneDrive/Belgeler")
_WINREG_SHELL_KEYS = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
)


def _calculated_weapon_set(
    selected: int,
    skill_els: list[ET.Element],
    main_group: str | None,
    has_third_set: bool,
) -> int:
    """The weapon set PoB2 calculates with: the selected one, unless the main skill is not used in it."""
    return _calculated_weapon_set_impl(selected, skill_els, main_group, has_third_set)


def _build_fetch_url(raw: str) -> str:
    parsed = urlparse(raw)
    hostname = (parsed.hostname or "").lower()
    host = hostname[4:] if hostname.startswith("www.") else hostname
    if parsed.scheme != "https" or host not in ALLOWED_POB_HOSTS:
        raise ValueError("Only pobb.in and pastebin.com links are supported.")
    # Always rebuild the fetch URL from a fixed scheme+host; never reuse the user-supplied URL.
    parts = parsed.path.strip("/").split("/")
    if host == "pobb.in":
        if not parts[0]:
            raise ValueError("Invalid pobb.in link.")
        return f"https://pobb.in/{parts[0]}/raw"
    if not parts[-1]:
        raise ValueError("Invalid pastebin.com link.")
    return f"https://pastebin.com/raw/{parts[-1]}"


async def _read_limited_response(resp: httpx.Response) -> str:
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
    return b"".join(chunks).decode("utf-8", errors="replace").strip()


async def _resolve_raw_code(code_or_url: str) -> tuple[str, str]:
    """Resolve a pobb.in / pastebin URL or raw PoB2 base64 code into (raw_code, source_url)."""
    raw = code_or_url.strip()
    if not raw.startswith(("http://", "https://")):
        return raw, ""
    fetch_url = _build_fetch_url(raw)
    headers = {"User-Agent": "PoE2BuildAssistant/1.0"}
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=False, headers=headers) as client:
        try:
            async with client.stream("GET", fetch_url) as resp:
                return await _read_limited_response(resp), raw
        except httpx.HTTPError as exc:
            raise ValueError("Could not fetch the PoB2 link.") from exc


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
    return _parse_pob_player_stats_impl(build_el)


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


def _clean_ascendancy(build_el: ET.Element | None) -> str:
    raw = (build_el.attrib.get("ascendClassName") if build_el is not None else "") or ""
    return "" if raw.lower() in {"none", ""} else raw


def _format_build_title(
    ascendancy: str,
    tree_class_name: str,
    first_skill: str,
    level: str,
) -> str:
    title_parts = [part for part in (ascendancy or tree_class_name, first_skill) if part]
    build_title = " ".join(title_parts) if title_parts else "PoB2 Character"
    return f"{build_title} (Lv {level})" if level else build_title


def _build_metadata(
    build_el: ET.Element | None,
    tree_class_name: str,
    skills_out: Sequence[Mapping[str, object]],
) -> tuple[str, list[str]]:
    ascendancy = _clean_ascendancy(build_el)
    level = (build_el.attrib.get("level") if build_el is not None else "") or ""
    first_skill = as_str(skills_out[0].get("name")) if skills_out else ""
    build_title = _format_build_title(ascendancy, tree_class_name, first_skill, level)
    level_tag = f"Lv {level}" if level else ""
    tags = [t for t in (tree_class_name, ascendancy, level_tag, "PoB2 Import") if t]
    return build_title, tags


def _has_extra_weapon_set(notables: Sequence[Mapping[str, object]]) -> bool:
    return any("additional Weapon Set" in stat for node in notables for stat in as_str_list(node.get("stats")))


def _read_build_header(root: ET.Element) -> tuple[ET.Element | None, str, str, str, str, str]:
    build_el = root.find("Build")
    attrib = build_el.attrib if build_el is not None else {}
    raw_class = attrib.get("className", "")
    ascendancy = _clean_ascendancy(build_el)
    level = attrib.get("level", "")
    import_el = root.find("Import")
    pob_character = import_el.attrib.get("lastCharacterHash", "") if import_el is not None else ""
    notes_el = root.find("Notes")
    notes_text = (notes_el.text or "").strip()[:2000] if notes_el is not None else ""
    return build_el, raw_class, ascendancy, level, pob_character, notes_text


def parse_pob_xml(xml_text: str, source_url: str = "") -> dict[str, object]:
    """Parse PoB2 XML into the exact same visual build schema used by MobalyticsPaperdoll/Skills/Tree."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Could not parse PoB2 XML: {exc}") from exc
    build_el, raw_class, ascendancy, level, pob_character, notes_text = _read_build_header(root)
    items = parse_items_section(root, POB_SLOT_MAP, POB_SWAP_SLOT_MAP)
    skills_out, main_skill_candidates = parse_skills_section(root)
    tree = parse_tree_section(root, items.items_by_id, raw_class, ascendancy)
    main_group = build_el.attrib.get("mainSocketGroup") if build_el is not None else None
    weapon_set = _calculated_weapon_set(
        items.weapon_set, main_skill_candidates, main_group, _has_extra_weapon_set(tree.notables)
    )
    build_title, tags = _build_metadata(build_el, tree.class_name, skills_out)
    return {
        "url": source_url or f"pob2://{build_title.lower().replace(' ', '-')}",
        "title": build_title,
        "author": "PoB2 Import",
        "tags": tags,
        "guide_notes": notes_text,
        "class_name": tree.class_name,
        "ascendancy": ascendancy,
        "level": level,
        "pob_stats": _parse_pob_player_stats(build_el),
        "pob_config": _parse_pob_config(root),
        "pob_character": pob_character,
        "main_skill": main_skill_name(root),
        "variants": [
            {
                "id": "pob-main",
                "title": "PoB2 Character",
                "items": items.equipped_items,
                "skills": skills_out,
                "gem_requirements": {},
                "passives": {
                    "total_selected": len(tree.selected_ids),
                    "selected_ids": tree.selected_ids,
                    "keystones": tree.keystones,
                    "notables": tree.notables[:40],
                    "attribute_overrides": tree.attribute_overrides,
                    "jewels": tree.jewels,
                    "weapon_set_nodes": tree.weapon_set_nodes,
                    "active_weapon_set": weapon_set,
                },
                "swap_items": items.swap_items,
                "squire_items": items.squire_items,
                "weapon_set": weapon_set,
            }
        ],
    }


async def _wiki_request_once(
    client: httpx.AsyncClient,
    params: Mapping[str, str],
) -> tuple[dict[str, object] | None, str, bool]:
    try:
        resp = await client.get(WIKI_API_URL, params={**params, "format": "json"})
    except (httpx.TransportError, ValueError) as exc:
        return None, type(exc).__name__, not isinstance(exc, httpx.TimeoutException)
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code}", resp.status_code >= 500
    try:
        raw: object = resp.json()
    except ValueError as exc:
        return None, type(exc).__name__, True
    return as_dict(raw), "", False


async def _wiki_query(client: httpx.AsyncClient, params: Mapping[str, str]) -> dict[str, object]:
    """The wiki's answer, {} when it has none.

    A server error or a lost connection gets a second try, a timeout does not: the import waits for this.
    """
    data, problem, retry = await _wiki_request_once(client, params)
    if data is not None:
        return data
    if retry:
        await asyncio.sleep(WIKI_RETRY_DELAY_S)
        data, problem, _ = await _wiki_request_once(client, params)
        if data is not None:
            return data
    logger.warning("PoE 2 wiki gave no item pictures: %s", problem)
    return {}


async def _fetch_icon_files(client: httpx.AsyncClient, spec: IconQuerySpec) -> dict[str, str]:
    if not spec.names:
        return {}
    answer = await _wiki_query(client, build_cargo_params(spec))
    return parse_cargo_icon_files(answer, spec.name_field, spec.icon_field)


async def _fetch_imageinfo_batch(client: httpx.AsyncClient, batch: Sequence[str]) -> dict[str, str]:
    params = {"action": "query", "titles": "|".join(batch), "prop": "imageinfo", "iiprop": "url"}
    return parse_imageinfo_urls(await _wiki_query(client, params))


async def _fetch_all_icon_urls(
    client: httpx.AsyncClient,
    items: Sequence[Mapping[str, object]],
    skills: Sequence[Mapping[str, object]],
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    item_names, skill_names = collect_lookup_names(items, skills)
    item_spec = IconQuerySpec("items", "name", "inventory_icon", item_names, 100)
    skill_spec = IconQuerySpec("skill", "active_skill_name", "skill_icon", skill_names, 60)
    item_files, skill_files = await asyncio.gather(
        _fetch_icon_files(client, item_spec),
        _fetch_icon_files(client, skill_spec),
    )
    all_files = list(dict.fromkeys([*item_files.values(), *skill_files.values()]))
    if not all_files:
        return item_files, skill_files, {}
    batches = await asyncio.gather(*(_fetch_imageinfo_batch(client, b) for b in chunk_file_titles(all_files)))
    merged: dict[str, str] = {}
    for batch_map in batches:
        merged.update(batch_map)
    return item_files, skill_files, merged


async def _enrich_pob_icons(build: Mapping[str, object]) -> None:
    """Batch-fetch real PoE 2 item, active skill, and support gem icons from poe2wiki.net."""
    v0 = first_dict_item(build.get("variants"))
    if not v0:
        return
    items = collect_variant_items(v0)
    skills = as_mutable_dict_list(v0.get("skills"))
    try:
        async with httpx.AsyncClient(timeout=15.0, headers=WIKI_HEADERS, follow_redirects=True) as client:
            item_files, skill_files, file_to_url = await _fetch_all_icon_urls(client, items, skills)
    except (httpx.HTTPError, ValueError, RuntimeError, OSError) as exc:
        logger.warning("PoB2 wiki icon enrichment failed (non-fatal): %s", exc)
        return
    if file_to_url:
        apply_resolved_icons(items, skills, (item_files, skill_files), file_to_url)


def _query_windows_shell_docs() -> Path | None:
    # Windows Shell API (CSIDL_PERSONAL = 5) handles localized folders & OneDrive redirection.
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        windll: object = getattr(ctypes, "windll", None)
        shell32: object = getattr(windll, "shell32", None)
        sh_get: object = getattr(shell32, "SHGetFolderPathW", None)
        if callable(sh_get) and sh_get(None, 5, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except (ImportError, OSError, AttributeError, ValueError):
        return None
    return None


def _read_winreg_value(key_ctx: object, query_val: object) -> object:
    enter: object = getattr(key_ctx, "__enter__", None)
    exit_fn: object = getattr(key_ctx, "__exit__", None)
    if not callable(enter) or not callable(exit_fn) or not callable(query_val):
        return None
    key = enter()
    try:
        raw_pair: object = query_val(key, "Personal")
    finally:
        exit_fn(None, None, None)
    return raw_pair[0] if is_obj_tuple(raw_pair) and raw_pair else None


def _query_winreg_personal(subkey: str) -> Path | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        open_key: object = getattr(winreg, "OpenKey", None)
        hkcu: object = getattr(winreg, "HKEY_CURRENT_USER", None)
        query_val: object = getattr(winreg, "QueryValueEx", None)
        if not callable(open_key) or hkcu is None:
            return None
        val = _read_winreg_value(open_key(hkcu, subkey), query_val)
        return Path(os.path.expandvars(str(val))) if val else None
    except (ImportError, OSError, AttributeError, ValueError):
        return None


def _get_windows_documents_dirs() -> list[Path]:
    """Resolve the real Windows Documents directory regardless of OS language or OneDrive redirection."""
    if sys.platform != "win32":
        return []
    dirs: list[Path] = []
    shell_dir = _query_windows_shell_docs()
    if shell_dir is not None:
        dirs.append(shell_dir)
    for subkey in _WINREG_SHELL_KEYS:
        reg_dir = _query_winreg_personal(subkey)
        if reg_dir is not None:
            dirs.append(reg_dir)
    return dirs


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


def _build_match_key(stats: Mapping[str, object]) -> tuple[object, object]:
    offence = as_dict(stats.get("offence"))
    # The character's own damage: older imports have no minion damage
    dps: object = 0 if offence.get("dps_source") == "MinionDPS" else (offence.get("dps") or 0)
    return dps, as_dict(stats.get("defence")).get("life")


def _xml_matches_build(xml_text: str, loaded_build: Mapping[str, object]) -> bool:
    """True when a PoB2 save still holds the build that was imported (same saved DPS and Life)."""
    try:
        build_el = ET.fromstring(xml_text).find("Build")
    except ET.ParseError:
        return False
    if build_el is None:
        return False
    known = as_dict(loaded_build.get("pob_stats"))
    return bool(known) and _build_match_key(_parse_pob_player_stats(build_el)) == _build_match_key(known)


def _read_existing_file(raw_path: object) -> str | None:
    if not raw_path:
        return None
    path = Path(str(raw_path))
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def read_build_xml(loaded_build: Mapping[str, object] | None) -> str | None:
    """Return the PoB2 XML behind a loaded build."""
    if not loaded_build:
        return None
    snapshot = _read_existing_file(loaded_build.get("pob_xml_path"))
    if snapshot is not None:
        return snapshot
    local = _read_existing_file(loaded_build.get("local_file"))
    if local is None:
        return None
    return local if _xml_matches_build(local, loaded_build) else None


def _parse_xdg_docs_line(line: str, home: Path) -> Path | None:
    stripped = line.strip()
    if not stripped.startswith("XDG_DOCUMENTS_DIR="):
        return None
    raw = stripped.split("=", 1)[1].strip().strip('"').strip("'")
    if raw.startswith("$HOME/"):
        return home / raw[len("$HOME/") :]
    if raw == "$HOME":
        return home
    return Path(os.path.expandvars(raw)).expanduser() if raw else None


def _get_linux_documents_dirs() -> list[Path]:
    """Read XDG_DOCUMENTS_DIR from ~/.config/user-dirs.dirs (handles localized Linux Documents folders)."""
    if sys.platform == "win32":
        return []
    home = Path.home()
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    user_dirs = xdg_config / "user-dirs.dirs"
    if not user_dirs.is_file():
        return []
    try:
        lines = user_dirs.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    parsed = [_parse_xdg_docs_line(line, home) for line in lines]
    return [path for path in parsed if path is not None]


def _append_pob_folders(target: list[Path], docs_dir: Path) -> None:
    for folder in _POB_FOLDER_NAMES:
        target.append(docs_dir / folder / "Builds")


def _base_home_build_dirs(home: Path) -> list[Path]:
    dirs: list[Path] = []
    base_homes = [home]
    userprofile = os.environ.get("USERPROFILE")
    if userprofile:
        base_homes.append(Path(userprofile))
    for base in base_homes:
        for docs_sub in _DOC_SUBDIRS:
            _append_pob_folders(dirs, base / docs_sub)
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs.append(Path(appdata) / "Path of Building Community (PoE2)" / "Builds")
        dirs.append(Path(appdata) / "Path of Building (PoE2)" / "Builds")
    return dirs


def _unix_build_dirs(home: Path) -> list[Path]:
    if sys.platform == "win32":
        return []
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
    flatpak_data = home / ".var" / "app" / "community.pathofbuilding.PathOfBuilding" / "data"
    user = os.environ.get("USER") or home.name
    from app.pob_engine import find_pob2_install

    program_dirs = [d / "RustyPathOfBuilding2" for d in (flatpak_data, xdg_data, home / ".local" / "share")]
    installed = find_pob2_install()
    if installed is not None:
        program_dirs.append(installed)
    dirs: list[Path] = []
    for program_dir in program_dirs:
        dirs.append(program_dir / "userdata" / "Path of Building (PoE2)" / "Builds")
        dirs.append(program_dir / "Builds")
    _append_pob_folders(dirs, flatpak_data)
    _append_pob_folders(dirs, home / ".wine" / "drive_c" / "users" / user / "Documents")
    return dirs


def _collect_candidate_build_dirs() -> list[Path]:
    home = Path.home()
    dirs: list[Path] = []
    custom_dir = os.environ.get("POB2_BUILDS_DIR", "").strip()
    if custom_dir:
        dirs.append(Path(os.path.expandvars(custom_dir)).expanduser())
    if sys.platform == "darwin":
        dirs.append(home / "Library" / "Application Support" / "Path of Building (PoE2)" / "Builds")
    for docs_dir in _get_windows_documents_dirs():
        _append_pob_folders(dirs, docs_dir)
    for docs_dir in _get_linux_documents_dirs():
        _append_pob_folders(dirs, docs_dir)
    dirs.extend(_base_home_build_dirs(home))
    dirs.extend(_unix_build_dirs(home))
    return dirs


def _list_xml_files(directory: Path) -> list[Path]:
    if not directory.exists() or not directory.is_dir():
        return []
    return list(directory.rglob("*.xml"))


def _build_file_entry(xml_file: Path, seen: set[str]) -> dict[str, object] | None:
    resolved = str(xml_file.resolve())
    if resolved in seen:
        return None
    seen.add(resolved)
    return {
        "name": xml_file.stem,
        "path": resolved,
        "modified_at": xml_file.stat().st_mtime,
    }


def find_local_pob2_builds() -> list[dict[str, object]]:
    """Find saved Path of Building 2 .xml build files across OS-localized Documents and PoB2 folders."""
    xml_files: list[Path] = []
    for directory in _collect_candidate_build_dirs():
        xml_files.extend(_list_xml_files(directory))
    seen: set[str] = set()
    entries = [entry for f in xml_files if (entry := _build_file_entry(f, seen)) is not None]
    entries.sort(key=lambda x: as_float(x.get("modified_at")) or 0.0, reverse=True)
    return entries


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


def _add_dps_without_barrage(xml_text: str, parsed: dict[str, object]) -> None:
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
    off_raw: object = pob_engine.dps_without_barrage(xml_text)
    off = as_dict(off_raw)
    off_dps = as_float(off.get("dps"))
    if off and off.get("dps_stat") == offence.get("dps_source") and barrage_matters(base_dps, off_dps) and off_dps is not None:
        offence["dps_without_barrage"] = round(off_dps, 1)


def _parse_import(xml_text: str, source_url: str, prefer: str = "") -> tuple[str, dict[str, object]]:
    """What every PoB2 import goes through: a main skill that deals damage, and its DPS without Barrage."""
    xml_text, parsed = _with_damage_skill(xml_text, source_url, prefer)
    _add_dps_without_barrage(xml_text, parsed)
    return xml_text, parsed


def _with_damage_skill(xml_text: str, source_url: str, prefer: str = "") -> tuple[str, dict[str, object]]:
    """Parse an import; when its main skill deals no damage, let PoB2 calculate with one that does."""
    from app.pob_engine import pob_engine

    parsed = parse_pob_xml(xml_text, source_url=source_url)
    offence = as_dict(as_dict(parsed.get("pob_stats")).get("offence"))
    # An average hit alone (a herald) is no DPS: every comparison would still be 0 to 0
    if offence.get("dps") and offence.get("dps_source") != "AverageDamage":
        return xml_text, parsed
    picked_raw: object = pob_engine.pick_damage_skill(xml_text, prefer)
    picked = as_dict(picked_raw)
    picked_xml = picked.get("xml")
    if not picked.get("changed") or not isinstance(picked_xml, str):
        return xml_text, parsed
    try:
        changed = parse_pob_xml(picked_xml, source_url=source_url)
    except ValueError:
        return xml_text, parsed
    changed["auto_main_skill"] = {"skill": as_str(picked.get("skill")), "selected": as_str(picked.get("selected"))}
    return picked_xml, changed


def _select_local_build(local_builds: Sequence[dict[str, object]], file_path: str | None) -> dict[str, object]:
    if not file_path:
        return local_builds[0]
    match = next((b for b in local_builds if b.get("path") == file_path), None)
    if match is None:
        raise ValueError("Selected PoB2 build file could not be found.")
    return match


async def import_local_pob2_xml(file_path: str | None = None, prefer_skill: str = "") -> dict[str, object]:
    """Read and parse the latest (or specified) local PoB2 XML build file with full wiki icon enrichment."""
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
    chosen = _select_local_build(local_builds, file_path)
    chosen_path = as_str(chosen.get("path"))
    xml_text = Path(chosen_path).read_text(encoding="utf-8", errors="replace")
    xml_text, parsed = await asyncio.to_thread(
        _parse_import, xml_text, f"pob2-local://{as_str(chosen.get('name'))}", prefer_skill
    )
    parsed["local_file"] = chosen_path
    # Snapshot the XML so PoB2 calcs match this import even after the file is re-saved
    parsed["pob_xml_path"] = cache_build_xml(xml_text)
    await _enrich_pob_icons(parsed)
    return parsed


def reuse_icons(build: Mapping[str, object], previous: Mapping[str, object] | None) -> list[dict[str, object]]:
    """Fill empty pictures from another build that has them, matched by name. Returns the items still without one."""
    return _reuse_icons_impl(build, previous)


async def rebuild_build_from_xml(xml_text: str, previous: Mapping[str, object]) -> dict[str, object]:
    """Re-derive a session build (items, pob_stats, skills, passives) from changed PoB2 XML."""
    parsed = parse_pob_xml(xml_text, source_url=as_str(previous.get("url")))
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
            pass
    return parsed


async def import_pob2_build(code_or_url: str) -> dict[str, object]:
    raw_code, source_url = await _resolve_raw_code(code_or_url)
    xml_text, parsed = await asyncio.to_thread(_parse_import, decode_pob_xml(raw_code), source_url)
    parsed["pob_xml_path"] = cache_build_xml(xml_text)
    await _enrich_pob_icons(parsed)
    return parsed
