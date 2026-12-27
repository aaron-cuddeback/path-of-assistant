from __future__ import annotations

import html
import re
from collections.abc import Mapping
from html.parser import HTMLParser
from typing import TypeGuard
from urllib.parse import quote

import httpx

from app.cache import JsonValue, cache
from app.config import get_settings

WIKI_API_URL = "https://www.poe2wiki.net/w/api.php"
WIKI_PAGE_BASE = "https://www.poe2wiki.net/wiki/"
HEADERS = {
    "User-Agent": "PoE2BuildAssistant/1.0 (https://poe2wiki.net; contact: admin@poe2-assistant.local)",
    "Accept": "application/json",
}

EXCESS_BLANKS_RE = re.compile(r"\n{3,}")
EDIT_LINK_RE = re.compile(r"\[edit(?:\s*\|\s*edit source)?\]", re.IGNORECASE)
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4"})
_END_BLOCK_TAGS = frozenset({"p", "h1", "h2", "h3", "h4", "ul", "ol"})
_SKIP_CLOSE_TAGS = frozenset({"script", "style", "noscript", "sup", "span", "div", "table"})
_CARGO_QUERY_ERRORS = (httpx.HTTPError, OSError, ValueError, TypeError)


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _as_str_dict(val: object) -> dict[str, object]:
    if not _is_obj_dict(val):
        return {}
    return {str(k): v for k, v in val.items()}


def _should_skip_element(tag: str, attrs: list[tuple[str, str | None]], skip_tags: set[str]) -> bool:
    if tag in skip_tags:
        return True
    attr_dict = dict(attrs)
    if attr_dict.get("id") == "toc":
        return True
    cls = (attr_dict.get("class") or "").lower()
    return "mw-editsection" in cls or "navbox" in cls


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

    def _handle_table_start(self, tag: str) -> None:
        if tag == "tr":
            self._current_row = []
        elif tag in {"th", "td"}:
            self._current_cell = []

    def _handle_prose_start(self, tag: str) -> None:
        if tag in _HEADING_TAGS:
            level = int(tag[1])
            self.out.append(f"\n\n{'#' * level} ")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in {"p", "br"}:
            self.out.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low_tag = tag.lower()
        if _should_skip_element(low_tag, attrs, self.SKIP_TAGS):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if low_tag == "table":
            self._in_table = True
            self._table_rows = []
        elif self._in_table:
            self._handle_table_start(low_tag)
        else:
            self._handle_prose_start(low_tag)

    def _handle_table_end(self, tag: str) -> None:
        if tag in {"th", "td"} and self._current_cell is not None:
            cell_text = " ".join("".join(self._current_cell).split()).replace("|", "/")
            self._current_row.append(cell_text)
            self._current_cell = None
        elif tag == "tr":
            if any(self._current_row):
                self._table_rows.append(self._current_row)
            self._current_row = []
        elif tag == "table":
            self._flush_table()
            self._in_table = False

    def handle_endtag(self, tag: str) -> None:
        low_tag = tag.lower()
        if self._skip_depth > 0:
            if low_tag in _SKIP_CLOSE_TAGS:
                self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._in_table:
            self._handle_table_end(low_tag)
        elif low_tag in _END_BLOCK_TAGS:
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


def _html_to_markdown(raw_html: str) -> str:
    parser = _WikiHTMLToMarkdown()
    parser.feed(raw_html)
    parser.close()
    return parser.get_markdown()


async def _fetch_wiki_json(params: Mapping[str, str | int]) -> dict[str, object]:
    async with httpx.AsyncClient(timeout=15.0, headers=HEADERS, follow_redirects=True) as client:
        resp = await client.get(WIKI_API_URL, params=params)
        resp.raise_for_status()
        parsed: object = resp.json()
    return _as_str_dict(parsed)


def _parse_search_item(raw_item: object) -> dict[str, str] | None:
    item = _as_str_dict(raw_item)
    if not item:
        return None
    title = str(item.get("title") or "")
    raw_snippet = str(item.get("snippet") or "")
    snippet = html.unescape(raw_snippet.replace('<span class="searchmatch">', "").replace("</span>", ""))
    return {
        "title": title,
        "url": f"{WIKI_PAGE_BASE}{quote(title.replace(' ', '_'))}",
        "snippet": snippet,
    }


async def search_poe2_wiki(query: str, limit: int = 5) -> dict[str, object]:
    """Search poe2wiki.net using the official MediaWiki API (free, fast, no scraping)."""
    clean_query = query.strip()
    if not clean_query:
        return {"error": "Query cannot be empty.", "results": []}

    clamped_limit = max(1, min(limit, 8))
    cache_key = cache.make_key("wiki_search", f"{clean_query.lower()}:{clamped_limit}")
    cached = await cache.get(cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    params: dict[str, str | int] = {
        "action": "query",
        "list": "search",
        "srsearch": clean_query,
        "srlimit": clamped_limit,
        "format": "json",
        "utf8": 1,
    }
    data = await _fetch_wiki_json(params)
    query_obj = _as_str_dict(data.get("query"))
    raw_results = query_obj.get("search")
    items_list = raw_results if _is_obj_list(raw_results) else []
    results = [parsed for entry in items_list if (parsed := _parse_search_item(entry)) is not None]

    payload: dict[str, object] = {"query": clean_query, "results": results}
    await cache.set(cache_key, payload)
    return {**payload, "cached": False}


async def get_poe2_wiki_page(title: str) -> dict[str, object]:
    """Fetch a poe2wiki.net article via MediaWiki Parse API, preserving stat tables as Markdown."""
    clean_title = title.strip()
    if not clean_title:
        return {"error": "Title cannot be empty."}

    settings = get_settings()
    cache_key = cache.make_key("wiki_page_v2", clean_title.lower())
    cached = await cache.get(cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    params: dict[str, str | int] = {
        "action": "parse",
        "page": clean_title,
        "prop": "text|displaytitle",
        "redirects": 1,
        "disableeditsection": 1,
        "disabletoc": 1,
        "format": "json",
        "formatversion": 2,
    }
    data = await _fetch_wiki_json(params)
    if "error" in data:
        return {"error": f"Wiki page '{clean_title}' not found on poe2wiki.net."}

    parsed = _as_str_dict(data.get("parse"))
    resolved_title = str(parsed.get("title") or clean_title)
    html_text = str(parsed.get("text") or "")
    full_url = f"{WIKI_PAGE_BASE}{quote(resolved_title.replace(' ', '_'))}"

    markdown = _html_to_markdown(html_text)
    truncated = len(markdown) > settings.max_page_chars
    if truncated:
        markdown = markdown[: settings.max_page_chars] + "\n\n[...truncated for token budget]"

    payload: dict[str, object] = {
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


def _cargo_text(val: object) -> str:
    """A plain Cargo field (a name): entities decoded ('Atziri&#039;s Disdain' -> "Atziri's Disdain")."""
    return html.unescape(val).strip() if isinstance(val, str) else ""


def _clean_cargo_html(val: object) -> str:
    """A Cargo text field as plain text: entities decoded, '<br>' as line breaks, other tags dropped.

    Cargo returns markup escaped ('&lt;br&gt;'), so it is decoded before the tags are handled.
    """
    if not isinstance(val, str) or not val:
        return ""
    text = html.unescape(val)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    lines = (" ".join(line.split()) for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def _coerce_cargo_rows(raw: JsonValue | object) -> list[dict[str, object]] | None:
    if not _is_obj_list(raw):
        return None
    return [_as_str_dict(entry) for entry in raw if _is_obj_dict(entry)]


async def _run_cargo_query(
    tables: str,
    fields: str,
    where: str,
    *,
    limit: int = 8,
    cache_ns: str = "cargo",
) -> list[dict[str, object]]:
    clamped_limit = max(1, min(limit, 15))
    cache_key = cache.make_key(cache_ns, f"{tables}|{fields}|{where}|{clamped_limit}")
    cached_rows = _coerce_cargo_rows(await cache.get_json(cache_key))
    if cached_rows is not None:
        return cached_rows

    params: dict[str, str | int] = {
        "action": "cargoquery",
        "tables": tables,
        "fields": fields,
        "limit": clamped_limit,
        "format": "json",
    }
    if where:
        params["where"] = where

    data = await _fetch_wiki_json(params)
    raw_cargo = data.get("cargoquery")
    cargo_items = raw_cargo if _is_obj_list(raw_cargo) else []
    rows = [_as_str_dict(_as_str_dict(item).get("title")) for item in cargo_items]
    await cache.set(cache_key, rows)
    return rows


def _first_present(row: Mapping[str, object], primary: str, fallback: str) -> object:
    val = row.get(primary)
    return val if val else row.get(fallback)


def _build_item_where(
    name: str | None,
    item_class: str | None,
    rarity: str | None,
    stat_contains: str | None,
) -> str:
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
    return " AND ".join(clauses)


def _format_cargo_item(row: Mapping[str, object]) -> dict[str, object]:
    item_name = _cargo_text(row.get("name"))
    return {
        "name": item_name,
        "url": f"{WIKI_PAGE_BASE}{quote(item_name.replace(' ', '_'))}",
        "class": _cargo_text(row.get("class")) or None,
        "rarity": row.get("rarity"),
        "base_item": _cargo_text(_first_present(row, "base item", "base_item")) or None,
        "required_level": _first_present(row, "required level", "required_level"),
        "implicit": _clean_cargo_html(_first_present(row, "implicit stat text", "implicit_stat_text")),
        "explicit": _clean_cargo_html(_first_present(row, "explicit stat text", "explicit_stat_text")),
        "stats": _clean_cargo_html(_first_present(row, "stat text", "stat_text")),
        "drop_info": _clean_cargo_html(_first_present(row, "drop text", "drop_text")),
    }


async def query_poe2_items(
    name: str | None = None,
    item_class: str | None = None,
    *,
    rarity: str | None = None,
    stat_contains: str | None = None,
    limit: int = 8,
) -> dict[str, object]:
    """Query structured PoE 2 items (uniques, base bows, armour, jewels, etc.) via poe2wiki Cargo."""
    where = _build_item_where(name, item_class, rarity, stat_contains)
    fields = (
        "name,class,rarity,base_item,required_level,drop_level,"
        "implicit_stat_text,explicit_stat_text,stat_text,drop_text"
    )
    try:
        raw_rows = await _run_cargo_query("items", fields, where, limit=limit, cache_ns="cargo_items")
    except _CARGO_QUERY_ERRORS as exc:
        return {"error": f"Cargo items query failed: {exc}", "items": []}

    items = [_format_cargo_item(r) for r in raw_rows]
    return {"count": len(items), "items": items}


def _build_skill_where(
    name: str | None,
    item_class_restriction: str | None,
    stat_contains: str | None,
) -> str:
    clauses: list[str] = []
    if name:
        clauses.append(f"active_skill_name LIKE '%{_escape_cargo(name)}%'")
    if item_class_restriction:
        clauses.append(f"item_class_restriction LIKE '%{_escape_cargo(item_class_restriction)}%'")
    if stat_contains:
        escaped = _escape_cargo(stat_contains)
        clauses.append(f"(description LIKE '%{escaped}%' OR stat_text LIKE '%{escaped}%')")
    return " AND ".join(clauses)


def _format_cargo_skill(row: Mapping[str, object]) -> dict[str, object]:
    sname = _cargo_text(_first_present(row, "active skill name", "active_skill_name"))
    return {
        "name": sname,
        "url": f"{WIKI_PAGE_BASE}{quote(sname.replace(' ', '_'))}",
        "description": _clean_cargo_html(row.get("description")),
        "stats": _clean_cargo_html(_first_present(row, "stat text", "stat_text")),
        "cast_time": _first_present(row, "cast time", "cast_time"),
        "weapon_restriction": _first_present(row, "item class restriction", "item_class_restriction"),
    }


async def query_poe2_skills(
    name: str | None = None,
    item_class_restriction: str | None = None,
    stat_contains: str | None = None,
    limit: int = 8,
) -> dict[str, object]:
    """Query structured PoE 2 active skills & descriptions via poe2wiki Cargo."""
    where = _build_skill_where(name, item_class_restriction, stat_contains)
    fields = "active_skill_name,description,stat_text,cast_time,item_class_restriction,max_level"
    try:
        raw_rows = await _run_cargo_query("skill", fields, where, limit=limit, cache_ns="cargo_skill")
    except _CARGO_QUERY_ERRORS as exc:
        return {"error": f"Cargo skills query failed: {exc}", "skills": []}

    skills = [_format_cargo_skill(r) for r in raw_rows]
    return {"count": len(skills), "skills": skills}
