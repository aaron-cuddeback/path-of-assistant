from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import JsonValue, TypeAdapter, ValidationError

from app.cache import cache
from app.config import get_settings

_JSON_OBJECT_ADAPTER: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])
_JSON_ROWS_ADAPTER: TypeAdapter[list[dict[str, JsonValue]]] = TypeAdapter(list[dict[str, JsonValue]])

WIKI_API_URL = "https://www.poe2wiki.net/w/api.php"
WIKI_PAGE_BASE = "https://www.poe2wiki.net/wiki/"
HEADERS = {
    "User-Agent": "PoE2BuildAssistant/1.0 (https://poe2wiki.net; contact: admin@poe2-assistant.local)",
    "Accept": "application/json",
}

EXCESS_BLANKS_RE = re.compile(r"\n{3,}")
EDIT_LINK_RE = re.compile(r"\[edit(?:\s*\|\s*edit source)?\]", re.IGNORECASE)


class _WikiHTMLToMarkdown(HTMLParser):
    """Lightweight HTML-to-Markdown converter that preserves MediaWiki tables, headings, and lists."""

    SKIP_TAGS = {"script", "style", "noscript", "sup"}

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self._skip_depth = 0
        self._in_table = False
        self._table_rows: list[list[str]] = []
        self._current_row: list[str] = []
        self._current_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_dict = dict(attrs)
        cls = (attr_dict.get("class") or "").lower()

        if tag in self.SKIP_TAGS or "mw-editsection" in cls or "navbox" in cls or "toc" == attr_dict.get("id"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if tag == "table":
            self._in_table = True
            self._table_rows = []
        elif tag == "tr" and self._in_table:
            self._current_row = []
        elif tag in {"th", "td"} and self._in_table:
            self._current_cell = []
        elif not self._in_table:
            if tag in {"h1", "h2", "h3", "h4"}:
                level = int(tag[1])
                self.out.append(f"\n\n{'#' * level} ")
            elif tag == "li":
                self.out.append("\n- ")
            elif tag in {"p", "br"}:
                self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._skip_depth > 0:
            if tag in self.SKIP_TAGS or tag in {"span", "div", "table"}:
                self._skip_depth = max(0, self._skip_depth - 1)
            return

        if tag in {"th", "td"} and self._in_table and self._current_cell is not None:
            cell_text = " ".join("".join(self._current_cell).split()).replace("|", "/")
            self._current_row.append(cell_text)
            self._current_cell = None
        elif tag == "tr" and self._in_table:
            if any(c for c in self._current_row):
                self._table_rows.append(self._current_row)
            self._current_row = []
        elif tag == "table" and self._in_table:
            self._flush_table()
            self._in_table = False
        elif not self._in_table and tag in {"p", "h1", "h2", "h3", "h4", "ul", "ol"}:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_table:
            if self._current_cell is not None:
                self._current_cell.append(data)
        else:
            self.out.append(data)

    def _flush_table(self) -> None:
        if not self._table_rows:
            return
        max_cols = max(len(r) for r in self._table_rows)
        if max_cols == 0:
            return
        lines = ["\n"]
        for idx, row in enumerate(self._table_rows):
            padded = row + [""] * (max_cols - len(row))
            lines.append("| " + " | ".join(padded) + " |")
            if idx == 0:
                lines.append("| " + " | ".join(["---"] * max_cols) + " |")
        lines.append("\n")
        self.out.append("\n".join(lines))

    def get_markdown(self) -> str:
        raw = "".join(self.out)
        raw = EDIT_LINK_RE.sub("", raw)
        lines = [line.rstrip() for line in raw.splitlines()]
        return EXCESS_BLANKS_RE.sub("\n\n", "\n".join(lines)).strip()


def _html_to_markdown(html: str) -> str:
    parser = _WikiHTMLToMarkdown()
    parser.feed(html)
    parser.close()
    return parser.get_markdown()


async def search_poe2_wiki(query: str, limit: int = 5) -> dict[str, Any]:
    """Search poe2wiki.net using the official MediaWiki API (free, fast, no scraping)."""
    clean_query = query.strip()
    if not clean_query:
        return {"error": "Query cannot be empty.", "results": []}

    limit = max(1, min(limit, 8))
    cache_key = cache.make_key("wiki_search", f"{clean_query.lower()}:{limit}")
    cached = await cache.get(cache_key)
    if isinstance(cached, dict):
        try:
            hit = _JSON_OBJECT_ADAPTER.validate_python(cached)
        except ValidationError:
            hit = None
        if hit is not None:
            hit["cached"] = True
            return hit

    params = {
        "action": "query",
        "list": "search",
        "srsearch": clean_query,
        "srlimit": limit,
        "format": "json",
        "utf8": 1,
    }

    async with httpx.AsyncClient(timeout=15.0, headers=HEADERS, follow_redirects=True) as client:
        resp = await client.get(WIKI_API_URL, params=params)
        resp.raise_for_status()
        data = resp.json()

    raw_results = data.get("query", {}).get("search", [])
    results = []
    for item in raw_results:
        title = item.get("title", "")
        snippet = html.unescape(
            item.get("snippet", "")
            .replace('<span class="searchmatch">', "")
            .replace("</span>", "")
        )
        results.append(
            {
                "title": title,
                "url": f"{WIKI_PAGE_BASE}{quote(title.replace(' ', '_'))}",
                "snippet": snippet,
            }
        )

    payload = {"query": clean_query, "results": results}
    await cache.set(cache_key, payload)
    return {**payload, "cached": False}


async def get_poe2_wiki_page(title: str) -> dict[str, Any]:
    """Fetch a poe2wiki.net article via MediaWiki Parse API, preserving stat tables as Markdown."""
    clean_title = title.strip()
    if not clean_title:
        return {"error": "Title cannot be empty."}

    settings = get_settings()
    cache_key = cache.make_key("wiki_page_v2", clean_title.lower())
    cached = await cache.get(cache_key)
    if isinstance(cached, dict):
        try:
            hit = _JSON_OBJECT_ADAPTER.validate_python(cached)
        except ValidationError:
            hit = None
        if hit is not None:
            hit["cached"] = True
            return hit

    params = {
        "action": "parse",
        "page": clean_title,
        "prop": "text|displaytitle",
        "redirects": 1,
        "disableeditsection": 1,
        "disabletoc": 1,
        "format": "json",
        "formatversion": 2,
    }

    async with httpx.AsyncClient(timeout=15.0, headers=HEADERS, follow_redirects=True) as client:
        resp = await client.get(WIKI_API_URL, params=params)
        resp.raise_for_status()
        data = resp.json()

    if "error" in data:
        return {"error": f"Wiki page '{clean_title}' not found on poe2wiki.net."}

    parsed = data.get("parse", {})
    resolved_title = parsed.get("title", clean_title)
    html_text = parsed.get("text", "")
    full_url = f"{WIKI_PAGE_BASE}{quote(resolved_title.replace(' ', '_'))}"

    markdown = _html_to_markdown(html_text)
    truncated = False
    if len(markdown) > settings.max_page_chars:
        markdown = markdown[: settings.max_page_chars] + "\n\n[...truncated for token budget]"
        truncated = True

    payload = {
        "title": resolved_title,
        "url": full_url,
        "content": markdown,
        "truncated": truncated,
    }
    await cache.set(cache_key, payload)
    return {**payload, "cached": False}


def _escape_cargo(val: str) -> str:
    """Safely escape string literals for MediaWiki Cargo WHERE clauses."""
    return val.replace("\\", "\\\\").replace("'", "\\'").strip()


def _cargo_text(val: Any) -> str:
    """A plain Cargo field (a name): entities decoded ('Atziri&#039;s Disdain' -> "Atziri's Disdain")."""
    return html.unescape(val).strip() if isinstance(val, str) else ""


def _clean_cargo_html(val: str | None) -> str:
    """A Cargo text field as plain text: entities decoded, '<br>' as line breaks, other tags dropped.

    Cargo returns markup escaped ('&lt;br&gt;'), so it is decoded before the tags are handled.
    """
    if not val:
        return ""
    text = html.unescape(val)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    lines = (" ".join(line.split()) for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


async def _run_cargo_query(
    tables: str,
    fields: str,
    where: str,
    limit: int = 8,
    cache_ns: str = "cargo",
) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 15))
    cache_key = cache.make_key(cache_ns, f"{tables}|{fields}|{where}|{limit}")
    cached = await cache.get(cache_key)
    if isinstance(cached, list):
        try:
            return _JSON_ROWS_ADAPTER.validate_python(cached)
        except ValidationError:
            pass

    params: dict[str, Any] = {
        "action": "cargoquery",
        "tables": tables,
        "fields": fields,
        "limit": limit,
        "format": "json",
    }
    if where:
        params["where"] = where

    async with httpx.AsyncClient(timeout=15.0, headers=HEADERS, follow_redirects=True) as client:
        resp = await client.get(WIKI_API_URL, params=params)
        resp.raise_for_status()
        data = resp.json()

    rows = [item.get("title", {}) for item in data.get("cargoquery", [])]
    await cache.set(cache_key, rows)
    return rows


async def query_poe2_items(
    name: str | None = None,
    item_class: str | None = None,
    rarity: str | None = None,
    stat_contains: str | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """Query structured PoE 2 items (uniques, base bows, armour, jewels, etc.) via poe2wiki Cargo."""
    clauses: list[str] = ["is_in_game=1"]
    if name:
        clauses.append(f"name LIKE '%{_escape_cargo(name)}%'")
    if item_class:
        clauses.append(f"class LIKE '%{_escape_cargo(item_class)}%'")
    if rarity:
        clauses.append(f"rarity='{_escape_cargo(rarity)}'")
    if stat_contains:
        escaped = _escape_cargo(stat_contains)
        clauses.append(
            f"(explicit_stat_text LIKE '%{escaped}%' OR implicit_stat_text LIKE '%{escaped}%' OR stat_text LIKE '%{escaped}%')"
        )

    where = " AND ".join(clauses)
    fields = (
        "name,class,rarity,base_item,required_level,drop_level,"
        "implicit_stat_text,explicit_stat_text,stat_text,drop_text"
    )
    try:
        raw_rows = await _run_cargo_query("items", fields, where, limit=limit, cache_ns="cargo_items")
    except Exception as exc:
        return {"error": f"Cargo items query failed: {exc}", "items": []}

    items = []
    for r in raw_rows:
        item_name = _cargo_text(r.get("name"))
        items.append(
            {
                "name": item_name,
                "url": f"{WIKI_PAGE_BASE}{quote(item_name.replace(' ', '_'))}",
                "class": _cargo_text(r.get("class")) or None,
                "rarity": r.get("rarity"),
                "base_item": _cargo_text(r.get("base_item")) or None,
                "required_level": r.get("required level") or r.get("required_level"),
                "implicit": _clean_cargo_html(r.get("implicit stat text") or r.get("implicit_stat_text")),
                "explicit": _clean_cargo_html(r.get("explicit stat text") or r.get("explicit_stat_text")),
                "stats": _clean_cargo_html(r.get("stat text") or r.get("stat_text")),
                "drop_info": _clean_cargo_html(r.get("drop text") or r.get("drop_text")),
            }
        )
    return {"count": len(items), "items": items}


async def query_poe2_skills(
    name: str | None = None,
    item_class_restriction: str | None = None,
    stat_contains: str | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """Query structured PoE 2 active skills & descriptions via poe2wiki Cargo."""
    clauses: list[str] = []
    if name:
        clauses.append(f"active_skill_name LIKE '%{_escape_cargo(name)}%'")
    if item_class_restriction:
        clauses.append(f"item_class_restriction LIKE '%{_escape_cargo(item_class_restriction)}%'")
    if stat_contains:
        escaped = _escape_cargo(stat_contains)
        clauses.append(f"(description LIKE '%{escaped}%' OR stat_text LIKE '%{escaped}%')")

    where = " AND ".join(clauses)
    fields = "active_skill_name,description,stat_text,cast_time,item_class_restriction,max_level"
    try:
        raw_rows = await _run_cargo_query("skill", fields, where, limit=limit, cache_ns="cargo_skill")
    except Exception as exc:
        return {"error": f"Cargo skills query failed: {exc}", "skills": []}

    skills = []
    for r in raw_rows:
        sname = _cargo_text(r.get("active skill name") or r.get("active_skill_name"))
        skills.append(
            {
                "name": sname,
                "url": f"{WIKI_PAGE_BASE}{quote(sname.replace(' ', '_'))}",
                "description": _clean_cargo_html(r.get("description")),
                "stats": _clean_cargo_html(r.get("stat text") or r.get("stat_text")),
                "cast_time": r.get("cast time") or r.get("cast_time"),
                "weapon_restriction": r.get("item class restriction") or r.get("item_class_restriction"),
            }
        )
    return {"count": len(skills), "skills": skills}


async def query_poe2_passives(
    name: str | None = None,
    ascendancy_class: str | None = None,
    stat_contains: str | None = None,
    keystones_only: bool = False,
    notables_only: bool = False,
    limit: int = 10,
) -> dict[str, Any]:
    """Query structured PoE 2 passive tree notables, keystones, and ascendancy nodes via poe2wiki Cargo."""
    clauses: list[str] = ["is_in_game=1"]
    if name:
        clauses.append(f"name LIKE '%{_escape_cargo(name)}%'")
    if ascendancy_class:
        clauses.append(f"ascendancy_class LIKE '%{_escape_cargo(ascendancy_class)}%'")
    if stat_contains:
        clauses.append(f"stat_text LIKE '%{_escape_cargo(stat_contains)}%'")
    if keystones_only:
        clauses.append("is_keystone=1")
    if notables_only:
        clauses.append("is_notable=1")

    where = " AND ".join(clauses)
    fields = "name,ascendancy_class,is_keystone,is_notable,stat_text,reminder_text"
    try:
        raw_rows = await _run_cargo_query(
            "passive_skills", fields, where, limit=limit, cache_ns="cargo_passives"
        )
    except Exception as exc:
        return {"error": f"Cargo passives query failed: {exc}", "passives": []}

    passives = []
    for r in raw_rows:
        pname = _cargo_text(r.get("name"))
        passives.append(
            {
                "name": pname,
                "url": f"{WIKI_PAGE_BASE}{quote(pname.replace(' ', '_'))}",
                "ascendancy_class": r.get("ascendancy class") or r.get("ascendancy_class"),
                "is_keystone": str(r.get("is keystone") or r.get("is_keystone")) == "1",
                "is_notable": str(r.get("is notable") or r.get("is_notable")) == "1",
                "stats": _clean_cargo_html(r.get("stat text") or r.get("stat_text")),
                "reminder": _clean_cargo_html(r.get("reminder text") or r.get("reminder_text")),
            }
        )
    return {"count": len(passives), "passives": passives}
