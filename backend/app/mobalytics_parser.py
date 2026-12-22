from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import JsonValue, TypeAdapter, ValidationError

from app.cache import cache
from app.passive_tree import get_passive_tree

_JSON_OBJECT_ADAPTER: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])

logger = logging.getLogger(__name__)

MOBALYTICS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

SLOT_LABELS: dict[str, str] = {
    "mainHand": "Main Hand",
    "offHand": "Off Hand / Quiver",
    "helmet": "Helmet",
    "body": "Body Armour",
    "gloves": "Gloves",
    "boots": "Boots",
    "amulet": "Amulet",
    "belt": "Belt",
    "leftRing": "Left Ring",
    "rightRing": "Right Ring",
    "extraRing": "Extra Ring",
    "flask1": "Flask 1",
    "flask2": "Flask 2",
    "charm1": "Charm 1",
    "charm2": "Charm 2",
    "charm3": "Charm 3",
}

SLOT_ORDER = list(SLOT_LABELS.keys())

PRELOADED_RE = re.compile(
    r"window\.__PRELOADED_STATE__\s*=\s*(\{.*?\});?\s*</script>", re.S
)


def _validate_mobalytics_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Enter a valid https://mobalytics.gg/poe-2/builds/... link.")
    host = (parsed.hostname or "").lower()
    if host not in {"mobalytics.gg", "www.mobalytics.gg"}:
        raise ValueError("Only mobalytics.gg links are supported.")
    if "/poe-2/" not in parsed.path.lower():
        raise ValueError("The link must point to a Path of Exile 2 (poe-2) build page.")
    return parsed.geturl()


def _extract_slug_label(slug: str | None) -> str:
    if not slug:
        return ""
    return slug.replace("-", " ").replace("_", " ").strip().title()


def _extract_item(slot: str, slot_data: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(slot_data, dict):
        return None
    # PoE 2 weapons (mainHand / offHand) are nested under weapon sets: set1 / set2
    if "set1" in slot_data and isinstance(slot_data["set1"], dict):
        slot_data = slot_data["set1"]
    elif "set2" in slot_data and isinstance(slot_data["set2"], dict):
        slot_data = slot_data["set2"]
    common = slot_data.get("commonItem") or slot_data.get("uniqueItem") or slot_data
    if not isinstance(common, dict):
        return None

    name = common.get("name") or _extract_slug_label(common.get("slug"))
    icon_url = common.get("iconURL") or common.get("iconUrl") or ""
    if not name and not icon_url:
        return None

    is_unique = bool(common.get("isUnique"))
    stats: list[str] = []
    for st in common.get("stats") or []:
        if isinstance(st, dict):
            sname = st.get("name") or ""
            sval = st.get("value") or ""
            if sname or sval:
                stats.append(f"{sname}: {sval}".strip(": "))
        elif isinstance(st, str):
            stats.append(st)

    modifiers: list[str] = []
    for field in ("modifiers", "explicitDescriptions", "implicitDescriptions"):
        raw_mods = common.get(field) or []
        for m in raw_mods:
            if isinstance(m, str) and m.strip():
                modifiers.append(m.strip())
            elif isinstance(m, dict):
                txt = m.get("text") or m.get("description") or m.get("name")
                if txt:
                    modifiers.append(str(txt).strip())

    runes: list[str] = []
    for rn in slot_data.get("runes") or []:
        if isinstance(rn, dict):
            rname = rn.get("name") or _extract_slug_label(rn.get("slug"))
            if rname:
                runes.append(rname)
        elif isinstance(rn, str):
            runes.append(rn)

    return {
        "slot": slot,
        "slot_label": SLOT_LABELS.get(slot, slot),
        "name": name or "Unknown Item",
        "slug": common.get("slug") or "",
        "item_class": _extract_slug_label(common.get("itemClassSlug")),
        "is_unique": is_unique,
        "rarity": "Unique" if is_unique else "Rare / Base",
        "icon_url": icon_url,
        "stats": stats,
        "modifiers": modifiers,
        "runes": runes,
    }


def _extract_skills(skill_gems_data: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(skill_gems_data, dict):
        return []
    out: list[dict[str, Any]] = []
    for g in skill_gems_data.get("gems") or []:
        if not isinstance(g, dict):
            continue
        active = g.get("activeSkill") or {}
        if not isinstance(active, dict):
            continue
        name = active.get("name") or _extract_slug_label(active.get("gemSlug"))
        if not name or name.lower() in {"punch", "bow shot"}:
            continue
        icon_url = active.get("iconURL") or active.get("gemIconURL") or ""
        supports: list[dict[str, str]] = []
        for sub in g.get("subSkills") or []:
            if not isinstance(sub, dict):
                continue
            sname = sub.get("name") or _extract_slug_label(sub.get("gemSlug"))
            if sname:
                supports.append(
                    {
                        "name": sname,
                        "icon_url": sub.get("iconURL") or sub.get("gemIconURL") or "",
                    }
                )
        out.append(
            {
                "name": name,
                "icon_url": icon_url,
                "gem_icon_url": active.get("gemIconURL") or "",
                "supports": supports,
            }
        )
    return out


def _resolve_passive_nodes(
    passive_tree_data: dict[str, Any] | None, class_name: str = "", ascendancy: str = ""
) -> dict[str, Any]:
    if not isinstance(passive_tree_data, dict):
        return {"total_selected": 0, "selected_ids": [], "keystones": [], "notables": []}
    main_tree = passive_tree_data.get("mainTree") or {}
    slugs = main_tree.get("selectedSlugs") or []
    if not isinstance(slugs, list) or not slugs:
        return {"total_selected": 0, "selected_ids": [], "keystones": [], "notables": []}

    tree = get_passive_tree().for_character(class_name, ascendancy)
    selected_ids: list[str] = []
    keystones: list[dict[str, Any]] = []
    notables: list[dict[str, Any]] = []

    for slug in slugs:
        nid = tree.canonical_id(str(slug).replace("node-", "").strip())
        selected_ids.append(nid)
        node = tree.nodes.get(nid)
        if not node:
            continue
        if node.get("isKeystone"):
            keystones.append({"id": nid, "name": node["name"], "stats": node.get("stats", [])})
        elif node.get("isNotable"):
            notables.append({"id": nid, "name": node["name"], "stats": node.get("stats", [])})

    return {
        "total_selected": len(slugs),
        "selected_ids": selected_ids,
        "keystones": keystones,
        "notables": notables[:40],
    }


def _collect_rich_text(content_blocks: list[Any]) -> str:
    snippets: list[str] = []
    for blk in content_blocks:
        if not isinstance(blk, dict):
            continue
        if blk.get("__typename") == "NgfDocumentCmWidgetRichTextSimplifiedV2":
            d = blk.get("data") or {}
            title = d.get("title") or ""
            body = d.get("simplifiedContent") or ""
            if isinstance(body, str) and body.strip():
                clean_body = re.sub(r"<[^>]+>", " ", body)
                clean_body = " ".join(clean_body.split())[:800]
                snippets.append(f"**{title}:** {clean_body}" if title else clean_body)
    return "\n".join(snippets)[:3500]


def parse_mobalytics_html(html: str, url: str) -> dict[str, Any]:
    """Parse structured PoE 2 build, equipment artwork, skill gems, and passives from Mobalytics HTML."""
    match = PRELOADED_RE.search(html)
    if not match:
        raise ValueError("Could not find build data (__PRELOADED_STATE__) on this Mobalytics page.")

    state = json.loads(match.group(1))
    queries = (
        state.get("poe2State", {})
        .get("apollo", {})
        .get("graphqlV2", {})
        .get("queries", [])
    )

    doc: dict[str, Any] | None = None
    for q in queries:
        data_list = (q.get("state") or {}).get("data") or []
        if isinstance(data_list, list):
            for entry in data_list:
                if not isinstance(entry, dict):
                    continue
                ug = (
                    entry.get("game", {})
                    .get("documents", {})
                    .get("userGeneratedDocumentBySlug", {})
                    .get("data")
                )
                if isinstance(ug, dict) and ug.get("data"):
                    doc = ug
                    break
        if doc:
            break

    if not doc:
        raise ValueError("No valid PoE 2 Mobalytics build document was found at this URL (404 or empty page).")

    doc_data = doc.get("data") or {}
    content_blocks = doc.get("content") or []

    # Map variant IDs to titles from NgfDocumentCmWidgetContentVariantsV1
    variant_titles: dict[str, str] = {}
    for blk in content_blocks:
        if isinstance(blk, dict) and blk.get("__typename") == "NgfDocumentCmWidgetContentVariantsV1":
            for cv in (blk.get("data") or {}).get("childrenVariants") or []:
                if isinstance(cv, dict) and cv.get("id"):
                    variant_titles[str(cv["id"])] = cv.get("title") or "Default"

    tags = [
        t.get("name")
        for t in (doc.get("tags") or {}).get("data", [])
        if isinstance(t, dict) and t.get("name")
    ]
    tree = get_passive_tree()
    class_name = next((t for t in tags if t.lower() in tree.class_start_ids), "")
    ascendancy = next((t for t in tags if t.lower() in tree.ascendancy_to_class), "")
    if not class_name and ascendancy:
        class_name = tree.ascendancy_to_class[ascendancy.lower()].title()

    raw_variants = (doc_data.get("buildVariants") or {}).get("values") or []
    variants: list[dict[str, Any]] = []
    for idx, v in enumerate(raw_variants):
        if not isinstance(v, dict):
            continue
        vid = str(v.get("id") or f"v{idx}")
        vtitle = variant_titles.get(vid) or (f"Variant {idx + 1}" if len(raw_variants) > 1 else "Main Build")

        eq = v.get("equipment") or {}
        items: list[dict[str, Any]] = []
        if isinstance(eq, dict):
            for slot in SLOT_ORDER:
                if eq.get(slot):
                    extracted = _extract_item(slot, eq[slot])
                    if extracted:
                        items.append(extracted)

        skills = _extract_skills(v.get("skillGems"))
        gem_reqs = (v.get("skillGems") or {}).get("gemRequirements") or {}
        passives = _resolve_passive_nodes(v.get("passiveTree"), class_name, ascendancy)

        variants.append(
            {
                "id": vid,
                "title": vtitle,
                "items": items,
                "skills": skills,
                "gem_requirements": gem_reqs,
                "passives": passives,
            }
        )

    author = (doc.get("author") or {}).get("name") or ""
    build_title = (
        doc_data.get("name")
        or (doc.get("seo") or {}).get("title")
        or _extract_slug_label(doc.get("slugifiedName"))
        or "Mobalytics PoE 2 Build"
    )

    return {
        "url": url,
        "title": build_title,
        "author": author,
        "tags": tags,
        "class_name": class_name,
        "ascendancy": ascendancy,
        "guide_notes": _collect_rich_text(content_blocks),
        "variants": variants,
    }


MOBALYTICS_BLOCKED_MESSAGE = (
    "Mobalytics is blocking automated requests right now (its Cloudflare check answered instead of the "
    "build page), so this guide cannot be read. Import the build from Path of Building 2 instead: a "
    "pobb.in link, a PoB2 share code or your local PoB2 save."
)
_CHALLENGE_MARKERS = ("just a moment", "cf-chl", "challenge-platform", "cf-browser-verification", "attention required")


class MobalyticsBlockedError(RuntimeError):
    """mobalytics.gg answered with a bot challenge instead of the page. Never worked around."""


def _is_bot_challenge(resp: httpx.Response) -> bool:
    """True for a Cloudflare challenge / block page (HTTP 403, 429 or 503), not for an ordinary error."""
    if resp.status_code not in (403, 429, 503):
        return False
    if (resp.headers.get("cf-mitigated") or "").lower() == "challenge":
        return True
    try:
        body = (resp.text or "")[:20000].lower()
    except Exception:
        body = ""
    if any(marker in body for marker in _CHALLENGE_MARKERS):
        return True
    return resp.status_code == 403 and "cloudflare" in (resp.headers.get("server") or "").lower()


async def fetch_and_parse_mobalytics_build(url: str) -> dict[str, Any]:
    """Fetch a Mobalytics PoE 2 build URL directly over HTTP (with 12h TTL cache) and parse structured items/skills/passives."""
    validated_url = _validate_mobalytics_url(url)
    cache_key = cache.make_key("moba_build_v1", validated_url)
    cached = await cache.get(cache_key)
    if isinstance(cached, dict):
        try:
            hit = _JSON_OBJECT_ADAPTER.validate_python(cached)
        except ValidationError:
            hit = None
        if hit is not None:
            hit["cached"] = True
            return hit

    async with httpx.AsyncClient(
        timeout=30.0,
        follow_redirects=True,
        headers=MOBALYTICS_HEADERS,
    ) as client:
        resp = await client.get(validated_url)
        if _is_bot_challenge(resp):
            raise MobalyticsBlockedError(MOBALYTICS_BLOCKED_MESSAGE)
        resp.raise_for_status()
        html = resp.text or ""

    if not html:
        raise ValueError("Could not fetch HTML from the Mobalytics page.")

    parsed = parse_mobalytics_html(html, validated_url)
    await cache.set(cache_key, parsed)
    return {**parsed, "cached": False}
