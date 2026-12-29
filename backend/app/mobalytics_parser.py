from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypeGuard
from urllib.parse import ParseResult, urljoin, urlparse

import httpx

from app._mobalytics_html import extract_preloaded_state, strip_html_linear
from app._pob_xml_local import read_limited_response
from app._pob_xml_types import BuildDict, BuildVariantDict
from app.cache import cache
from app.passive_tree import get_passive_tree

logger = logging.getLogger(__name__)
_MAX_MOBALYTICS_BYTES, _MAX_MOBALYTICS_REDIRECTS = 8 * 1024 * 1024, 3

MOBALYTICS_HEADERS: dict[str, str] = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

SLOT_LABELS: dict[str, str] = {
    "mainHand": "Main Hand", "offHand": "Off Hand / Quiver", "helmet": "Helmet", "body": "Body Armour",
    "gloves": "Gloves", "boots": "Boots", "amulet": "Amulet", "belt": "Belt",
    "leftRing": "Left Ring", "rightRing": "Right Ring", "extraRing": "Extra Ring", "flask1": "Flask 1",
    "flask2": "Flask 2", "charm1": "Charm 1", "charm2": "Charm 2", "charm3": "Charm 3",
}

SLOT_ORDER: list[str] = list(SLOT_LABELS.keys())

MOBALYTICS_BLOCKED_MESSAGE = (
    "Mobalytics is blocking automated requests right now, so this link cannot be read. Load your character from "
    "Path of Building 2 (your local PoB2 save, a pobb.in link or a PoB2 share code), then download the guide's .zip "
    'on Mobalytics and add it with "Add guide" in the app\'s Equipment tab.'
)
_CHALLENGE_MARKERS: tuple[str, ...] = (
    "just a moment",
    "cf-chl",
    "challenge-platform",
    "cf-browser-verification",
    "attention required",
)
_IGNORED_SKILL_NAMES: frozenset[str] = frozenset({"punch", "bow shot"})
_MODIFIER_FIELDS: tuple[str, ...] = ("modifiers", "explicitDescriptions", "implicitDescriptions")
_RICH_TEXT_TYPENAME = "NgfDocumentCmWidgetRichTextSimplifiedV2"
_VARIANTS_TYPENAME = "NgfDocumentCmWidgetContentVariantsV1"


class MobalyticsBlockedError(RuntimeError):
    """mobalytics.gg answered with a bot challenge instead of the page. Never worked around."""


@dataclass(frozen=True)
class _VariantContext:
    variant_titles: Mapping[str, str]
    multi: bool
    class_name: str
    ascendancy: str


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _as_str_dict(val: object) -> dict[str, object] | None:
    if not _is_obj_dict(val):
        return None
    return {k: v for k, v in val.items() if isinstance(k, str)}


def _as_dict_list(val: object) -> list[dict[str, object]]:
    if not _is_obj_list(val):
        return []
    out: list[dict[str, object]] = []
    for item in val:
        parsed = _as_str_dict(item)
        if parsed is not None:
            out.append(parsed)
    return out


def _get_dict(mapping: Mapping[str, object], key: str) -> dict[str, object]:
    return _as_str_dict(mapping.get(key)) or {}


def _get_str(mapping: Mapping[str, object], key: str) -> str:
    val = mapping.get(key)
    return val if isinstance(val, str) else ""


def _first_str(mapping: Mapping[str, object], *keys: str) -> str:
    for key in keys:
        val = _get_str(mapping, key)
        if val:
            return val
    return ""


def _is_safe_https_origin(parsed: ParseResult) -> bool:
    return parsed.scheme == "https" and not parsed.username and not parsed.password and parsed.port in (None, 443)


def _validate_mobalytics_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if not _is_safe_https_origin(parsed):
        raise ValueError("Enter a valid https://mobalytics.gg/poe-2/builds/... link.")
    if (parsed.hostname or "").lower() not in {"mobalytics.gg", "www.mobalytics.gg"}:
        raise ValueError("Only mobalytics.gg links are supported.")
    path_lower = parsed.path.lower()
    if ".." in path_lower or not path_lower.startswith("/poe-2/builds/"):
        raise ValueError("The link must point to a Path of Exile 2 (poe-2) build page.")
    return parsed.geturl()


def _extract_slug_label(slug: object) -> str:
    if not isinstance(slug, str) or not slug:
        return ""
    return slug.replace("-", " ").replace("_", " ").strip().title()


def _unwrap_weapon_set(slot_data: dict[str, object]) -> dict[str, object]:
    # PoE 2 weapons (mainHand / offHand) are nested under weapon sets: set1 / set2
    set1 = _as_str_dict(slot_data.get("set1"))
    if set1 is not None:
        return set1
    set2 = _as_str_dict(slot_data.get("set2"))
    if set2 is not None:
        return set2
    return slot_data


def _format_stat_entry(entry: object) -> str:
    if isinstance(entry, str):
        return entry
    stat = _as_str_dict(entry)
    if stat is None:
        return ""
    sname = str(stat.get("name") or "")
    sval = str(stat.get("value") or "")
    if not sname and not sval:
        return ""
    return f"{sname}: {sval}".strip(": ")


def _extract_stats(common: Mapping[str, object]) -> list[str]:
    raw_stats = common.get("stats")
    if not _is_obj_list(raw_stats):
        return []
    formatted = (_format_stat_entry(st) for st in raw_stats)
    return [line for line in formatted if line]


def _extract_modifier_text(entry: object) -> str:
    if isinstance(entry, str):
        return entry.strip()
    mod = _as_str_dict(entry)
    if mod is None:
        return ""
    txt = mod.get("text") or mod.get("description") or mod.get("name")
    return str(txt).strip() if txt else ""


def _extract_modifiers(common: Mapping[str, object]) -> list[str]:
    modifiers: list[str] = []
    for field in _MODIFIER_FIELDS:
        raw_mods = common.get(field)
        if not _is_obj_list(raw_mods):
            continue
        texts = (_extract_modifier_text(m) for m in raw_mods)
        modifiers.extend(txt for txt in texts if txt)
    return modifiers


def _extract_rune_name(entry: object) -> str:
    if isinstance(entry, str):
        return entry
    rune = _as_str_dict(entry)
    if rune is None:
        return ""
    return _get_str(rune, "name") or _extract_slug_label(rune.get("slug"))


def _extract_runes(slot_data: Mapping[str, object]) -> list[str]:
    raw_runes = slot_data.get("runes")
    if not _is_obj_list(raw_runes):
        return []
    names = (_extract_rune_name(rn) for rn in raw_runes)
    return [name for name in names if name]


def _resolve_item_common(resolved: Mapping[str, object]) -> Mapping[str, object]:
    return _as_str_dict(resolved.get("commonItem")) or _as_str_dict(resolved.get("uniqueItem")) or resolved


def _extract_item(slot: str, slot_data: object) -> dict[str, object] | None:
    parsed_slot = _as_str_dict(slot_data)
    if parsed_slot is None:
        return None
    resolved = _unwrap_weapon_set(parsed_slot)
    common = _resolve_item_common(resolved)
    name = _get_str(common, "name") or _extract_slug_label(common.get("slug"))
    icon_url = _first_str(common, "iconURL", "iconUrl")
    if not name and not icon_url:
        return None

    is_unique = bool(common.get("isUnique"))
    return {
        "slot": slot,
        "slot_label": SLOT_LABELS.get(slot, slot),
        "name": name or "Unknown Item",
        "slug": _get_str(common, "slug"),
        "item_class": _extract_slug_label(common.get("itemClassSlug")),
        "is_unique": is_unique,
        "rarity": "Unique" if is_unique else "Rare / Base",
        "icon_url": icon_url,
        "stats": _extract_stats(common),
        "modifiers": _extract_modifiers(common),
        "runes": _extract_runes(resolved),
    }


def _extract_support_skill(sub: Mapping[str, object]) -> dict[str, str] | None:
    sname = _get_str(sub, "name") or _extract_slug_label(sub.get("gemSlug"))
    if not sname:
        return None
    return {
        "name": sname,
        "icon_url": _first_str(sub, "iconURL", "gemIconURL"),
    }


def _extract_single_skill(gem: Mapping[str, object]) -> dict[str, object] | None:
    active = _as_str_dict(gem.get("activeSkill"))
    if active is None:
        return None
    name = _get_str(active, "name") or _extract_slug_label(active.get("gemSlug"))
    if not name or name.lower() in _IGNORED_SKILL_NAMES:
        return None
    supports = [
        parsed
        for sub in _as_dict_list(gem.get("subSkills"))
        if (parsed := _extract_support_skill(sub)) is not None
    ]
    return {
        "name": name,
        "icon_url": _first_str(active, "iconURL", "gemIconURL"),
        "gem_icon_url": _get_str(active, "gemIconURL"),
        "supports": supports,
    }


def _extract_skills(skill_gems_data: object) -> list[dict[str, object]]:
    parsed_data = _as_str_dict(skill_gems_data)
    if parsed_data is None:
        return []
    return [
        skill
        for gem in _as_dict_list(parsed_data.get("gems"))
        if (skill := _extract_single_skill(gem)) is not None
    ]


def _classify_passive_node(nid: str, raw_node: object) -> tuple[str, dict[str, object]] | None:
    node = _as_str_dict(raw_node)
    if node is None:
        return None
    raw_stats = node.get("stats")
    stats: list[object] = list(raw_stats) if _is_obj_list(raw_stats) else []
    summary: dict[str, object] = {
        "id": nid,
        "name": node.get("name"),
        "stats": stats,
    }
    if node.get("isKeystone"):
        return ("keystone", summary)
    if node.get("isNotable"):
        return ("notable", summary)
    return None


def _resolve_passive_nodes(
    passive_tree_data: object, class_name: str = "", ascendancy: str = ""
) -> dict[str, object]:
    empty: dict[str, object] = {"total_selected": 0, "selected_ids": [], "keystones": [], "notables": []}
    tree_data = _as_str_dict(passive_tree_data)
    if tree_data is None:
        return empty
    slugs = _get_dict(tree_data, "mainTree").get("selectedSlugs")
    if not _is_obj_list(slugs) or not slugs:
        return empty

    tree = get_passive_tree().for_character(class_name, ascendancy)
    nodes: Mapping[str, object] = tree.nodes
    selected_ids: list[str] = []
    keystones: list[dict[str, object]] = []
    notables: list[dict[str, object]] = []
    for slug in slugs:
        nid = tree.canonical_id(str(slug).replace("node-", "").strip())
        selected_ids.append(nid)
        classified = _classify_passive_node(nid, nodes.get(nid))
        if classified is None:
            continue
        target = keystones if classified[0] == "keystone" else notables
        target.append(classified[1])

    return {
        "total_selected": len(slugs),
        "selected_ids": selected_ids,
        "keystones": keystones,
        "notables": notables[:40],
    }


def _format_rich_text_block(blk: Mapping[str, object]) -> str:
    if blk.get("__typename") != _RICH_TEXT_TYPENAME:
        return ""
    data = _get_dict(blk, "data")
    body = _get_str(data, "simplifiedContent")
    if not body.strip():
        return ""
    clean_body = strip_html_linear(body)
    title = _get_str(data, "title")
    return f"**{title}:** {clean_body}" if title else clean_body


def _collect_rich_text(content_blocks: Sequence[object]) -> str:
    snippets = [
        text
        for blk in _as_dict_list(list(content_blocks))
        if (text := _format_rich_text_block(blk))
    ]
    return "\n".join(snippets)[:3500]


def _entry_build_doc(entry: Mapping[str, object]) -> dict[str, object] | None:
    documents = _get_dict(_get_dict(entry, "game"), "documents")
    ug = _as_str_dict(_get_dict(documents, "userGeneratedDocumentBySlug").get("data"))
    if ug is None or not ug.get("data"):
        return None
    return ug


def _find_build_doc(state: Mapping[str, object]) -> dict[str, object]:
    apollo = _get_dict(_get_dict(state, "poe2State"), "apollo")
    queries = _as_dict_list(_get_dict(apollo, "graphqlV2").get("queries"))
    for query in queries:
        data_list = _get_dict(query, "state").get("data")
        for entry in _as_dict_list(data_list):
            doc = _entry_build_doc(entry)
            if doc is not None:
                return doc
    raise ValueError("No valid PoE 2 Mobalytics build document was found at this URL (404 or empty page).")


def _record_variant_titles(blk: Mapping[str, object], variant_titles: dict[str, str]) -> None:
    if blk.get("__typename") != _VARIANTS_TYPENAME:
        return
    children = _as_dict_list(_get_dict(blk, "data").get("childrenVariants"))
    for child in children:
        cid = child.get("id")
        if cid:
            variant_titles[str(cid)] = _get_str(child, "title") or "Default"


def _extract_variant_titles(content_blocks: Sequence[object]) -> dict[str, str]:
    variant_titles: dict[str, str] = {}
    for blk in _as_dict_list(list(content_blocks)):
        _record_variant_titles(blk, variant_titles)
    return variant_titles


def _extract_tags(doc: Mapping[str, object]) -> list[str]:
    raw_tags = _as_dict_list(_get_dict(doc, "tags").get("data"))
    return [name for tag in raw_tags if (name := _get_str(tag, "name"))]


def _infer_class_and_ascendancy(tags: Sequence[str]) -> tuple[str, str]:
    tree = get_passive_tree()
    class_name = next((t for t in tags if t.lower() in tree.class_start_ids), "")
    ascendancy = next((t for t in tags if t.lower() in tree.ascendancy_to_class), "")
    if not class_name and ascendancy:
        class_name = tree.ascendancy_to_class[ascendancy.lower()].title()
    return class_name, ascendancy


def _parse_variant_items(raw_equipment: object) -> list[dict[str, object]]:
    equipment = _as_str_dict(raw_equipment)
    if equipment is None:
        return []
    items: list[dict[str, object]] = []
    for slot in SLOT_ORDER:
        slot_val = equipment.get(slot)
        if not slot_val:
            continue
        extracted = _extract_item(slot, slot_val)
        if extracted is not None:
            items.append(extracted)
    return items


def _parse_variant(idx: int, raw_variant: Mapping[str, object], ctx: _VariantContext) -> BuildVariantDict:
    vid = str(raw_variant.get("id") or f"v{idx}")
    default_title = f"Variant {idx + 1}" if ctx.multi else "Main Build"
    vtitle = ctx.variant_titles.get(vid) or default_title
    skill_gems = _get_dict(raw_variant, "skillGems")
    variant: dict[str, object] = {
        "id": vid,
        "title": vtitle,
        "items": _parse_variant_items(raw_variant.get("equipment")),
        "skills": _extract_skills(skill_gems),
        "gem_requirements": _get_dict(skill_gems, "gemRequirements"),
        "passives": _resolve_passive_nodes(raw_variant.get("passiveTree"), ctx.class_name, ctx.ascendancy),
    }
    return BuildVariantDict(variant)


def _extract_build_title(doc: Mapping[str, object], doc_data: Mapping[str, object]) -> str:
    return (
        _get_str(doc_data, "name")
        or _get_str(_get_dict(doc, "seo"), "title")
        or _extract_slug_label(doc.get("slugifiedName"))
        or "Mobalytics PoE 2 Build"
    )


def parse_mobalytics_html(html: str, url: str) -> BuildDict:
    """Parse structured PoE 2 build, equipment artwork, skill gems, and passives from Mobalytics HTML."""
    raw_state: object = extract_preloaded_state(html)
    doc = _find_build_doc(_as_str_dict(raw_state) or {})
    doc_data = _get_dict(doc, "data")
    raw_content = doc.get("content")
    content_blocks: list[object] = list(raw_content) if _is_obj_list(raw_content) else []

    tags = _extract_tags(doc)
    class_name, ascendancy = _infer_class_and_ascendancy(tags)
    raw_variants = _as_dict_list(_get_dict(doc_data, "buildVariants").get("values"))
    ctx = _VariantContext(
        variant_titles=_extract_variant_titles(content_blocks),
        multi=len(raw_variants) > 1,
        class_name=class_name,
        ascendancy=ascendancy,
    )
    variants = [_parse_variant(idx, v, ctx) for idx, v in enumerate(raw_variants)]

    build: dict[str, object] = {
        "url": url,
        "title": _extract_build_title(doc, doc_data),
        "author": _get_str(_get_dict(doc, "author"), "name"),
        "tags": tags,
        "class_name": class_name,
        "ascendancy": ascendancy,
        "guide_notes": _collect_rich_text(content_blocks),
        "variants": variants,
    }
    return BuildDict(build)


def _read_challenge_body(resp: httpx.Response) -> str:
    try:
        return (resp.text or "")[:20000].lower()
    except (httpx.ResponseNotRead, UnicodeDecodeError, LookupError):
        return ""


def _is_bot_challenge(resp: httpx.Response) -> bool:
    """True for a Cloudflare challenge / block page (HTTP 403, 429 or 503), not for an ordinary error."""
    if resp.status_code not in (403, 429, 503):
        return False
    mitigated: object = resp.headers.get("cf-mitigated")
    if str(mitigated or "").lower() == "challenge":
        return True
    body = _read_challenge_body(resp)
    if any(marker in body for marker in _CHALLENGE_MARKERS):
        return True
    server: object = resp.headers.get("server")
    return resp.status_code == 403 and "cloudflare" in str(server or "").lower()


async def _read_mobalytics_stream(resp: httpx.Response) -> str:
    if resp.status_code in (403, 429, 503):
        await resp.aread()
        if _is_bot_challenge(resp):
            raise MobalyticsBlockedError(MOBALYTICS_BLOCKED_MESSAGE)
    return await read_limited_response(resp, _MAX_MOBALYTICS_BYTES)


async def _fetch_one_hop(client: httpx.AsyncClient, current: str, hop: int) -> tuple[str | None, str]:
    async with client.stream("GET", current) as resp:
        if resp.status_code not in (301, 302, 303, 307, 308):
            return await _read_mobalytics_stream(resp), current
        location = resp.headers.get("location")
        if not location or hop >= _MAX_MOBALYTICS_REDIRECTS:
            raise ValueError("The Mobalytics link returned an invalid redirect.")
        return None, _validate_mobalytics_url(urljoin(current, location))


async def _fetch_mobalytics_html(validated_url: str) -> str:
    current = validated_url
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=False, headers=MOBALYTICS_HEADERS) as client:
        for hop in range(_MAX_MOBALYTICS_REDIRECTS + 1):
            html, current = await _fetch_one_hop(client, current, hop)
            if html is not None:
                return html
    raise ValueError("The Mobalytics link returned an invalid redirect.")


async def fetch_and_parse_mobalytics_build(url: str) -> BuildDict:
    """Fetch a Mobalytics PoE 2 build URL directly over HTTP (with 12h TTL cache) and parse structured items/skills/passives."""
    validated_url = _validate_mobalytics_url(url)
    cache_key = cache.make_key("moba_build_v1", validated_url)
    cached_raw: object = await cache.get(cache_key)
    cached = _as_str_dict(cached_raw)
    if cached is not None:
        cached_build: dict[str, object] = {**cached, "cached": True}
        return BuildDict(cached_build)
    html = await _fetch_mobalytics_html(validated_url)
    if not html:
        raise ValueError("Could not fetch HTML from the Mobalytics page.")
    parsed = parse_mobalytics_html(html, validated_url)
    await cache.set(cache_key, parsed)
    fresh_build: dict[str, object] = dict(parsed)
    fresh_build["cached"] = False
    return BuildDict(fresh_build)
