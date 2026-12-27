"""Deterministic Path of Exile 2 trade search link builder.

Builds ready-to-open ``pathofexile.com/trade2`` search URLs with filters already
applied (category, rarity, unique/base name, weapon & armour minimums, level
requirement caps, price caps and explicit/pseudo stat filters).

The trade site identifies every modifier by an internal stat ID
(``explicit.stat_3299347043`` for ``# to maximum Life``), so guessing IDs from
memory produces broken searches. This module resolves human-readable mod text
against the official public trade data endpoints
(``/api/trade2/data/{leagues,stats,items,filters}``), which are cached in memory and
on disk (``backend/data/trade_data_cache.json``, 6 h) because the web app runs every
tool call in a fresh process.

This module only builds URLs: it never calls the trade *search* API, never logs
in and never sends anything to the game. Live searches (price checks) live in
``trade_price.py``, behind a rate-limit guard shared by every process.
The query is embedded in the URL (``?q=<json>``), which the trade site reads on
page load.

Names and mod lines from the Turkish client ('Yüzük', 'Yeşildiş', 'Maksimum cana +60')
are translated with the game's own text table (``app.item_text_table``) when the
English lookup finds nothing. Anything still unmatched is listed in ``unresolved``;
loose mod text that could mean several stats is never guessed: it is left out and its
candidates are returned (``stat_candidates``).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from app.tools._trade_query import (
    CATEGORY_ALIASES,
    CURRENCY_ALIASES,
    EQUIPMENT_FILTERS,
    PRICE_CURRENCIES,
    STATUS_OPTIONS,
    TRADE_SEARCH_URL,
    TRADE_SITE,
    apply_item_filters,
    apply_stat_filters,
    apply_type_and_misc_filters,
    apply_weighted_sum,
    finalize_result,
    item_class,
    pick_default_league,
    resolve_category,
    resolve_item_name,
    resolve_league,
)
from app.tools._trade_stats import (
    MAX_CANDIDATES,
    STAT_TYPE_ALIASES,
    STAT_TYPES,
    canonical_stat_type,
    first_number,
    is_stat_id,
    normalize_mod_text,
    resolve_stat,
    split_mod_suffix,
)
from app.tools._trade_types import (
    CacheEntry,
    CacheMap,
    QueryState,
    as_str_dict,
    is_finite_number,
    is_obj_list,
    to_dict_list,
)

if TYPE_CHECKING:
    from app.item_text_table import ItemTextTable

__all__ = [
    "APP_VERSION",
    "CATEGORY_ALIASES",
    "CURRENCY_ALIASES",
    "DATA_CACHE_PATH",
    "DATA_KINDS",
    "DATA_RETRY_SECONDS",
    "DATA_TTL_SECONDS",
    "EQUIPMENT_FILTERS",
    "HEADERS",
    "MAX_CANDIDATES",
    "PRICE_CURRENCIES",
    "STAT_TYPES",
    "STAT_TYPE_ALIASES",
    "STATUS_OPTIONS",
    "TRADE_DATA_URL",
    "TRADE_SEARCH_URL",
    "TRADE_SITE",
    "build_trade_query",
    "build_trade_search_link",
    "cached_league",
    "canonical_stat_type",
    "first_number",
    "is_stat_id",
    "item_class",
    "last_load_stale",
    "load_trade_data",
    "normalize_mod_text",
    "pick_default_league",
    "resolve_category",
    "resolve_item_name",
    "resolve_stat",
    "split_mod_suffix",
    "translate_game_mod",
    "translate_game_name",
    "withhold_unknown_league",
]

TRADE_DATA_URL = TRADE_SITE + "/api/trade2/data/{kind}"
# Keep in step with the FastAPI app version in app/main.py (importing it here would be
# circular); tests/test_trade.py fails when the two drift apart.
APP_VERSION = "1.10.3"
# Shape required by GGG's developer docs: {name}/{version} (contact: {contact}).
HEADERS: dict[str, str] = {
    "User-Agent": (
        f"PathOfAssistant/{APP_VERSION} (contact: https://github.com/ariftahab/path-of-assistant/issues)"
    ),
    "Accept": "application/json",
}
DATA_KINDS: tuple[str, ...] = ("leagues", "stats", "items", "filters")
DATA_TTL_SECONDS = 6 * 60 * 60
# After a failed fetch, serve the stale disk copy for this long before asking again.
DATA_RETRY_SECONDS = 5 * 60
DATA_CACHE_PATH = Path(__file__).resolve().parents[2] / "data" / "trade_data_cache.json"

_FETCH_ERRORS = (httpx.HTTPError, OSError, ValueError, RuntimeError, TypeError)
_TURKISH_PLURAL_RE = re.compile(r"(ler|lar)$")
_MOD_SIGN_TABLE = str.maketrans("％＋－", "%+-")
_ACCENT_TABLE = str.maketrans("áéíóú", "aeiou")

# kind -> (fetched_at as time.time(), result)
_data_cache: CacheMap = {}
_data_lock = asyncio.Lock()
# True when the last load_trade_data() call had to fall back to an expired disk copy.
last_load_stale = False


# --------------------------------------------------------------------------- #
# Official trade data (cached in memory and on disk)
# --------------------------------------------------------------------------- #
def _parse_cache_entry(entry: object) -> CacheEntry | None:
    parsed = as_str_dict(entry)
    if parsed is None:
        return None
    stamp = parsed.get("fetched_at")
    result = parsed.get("result")
    if is_finite_number(stamp) and is_obj_list(result) and result:
        return (float(stamp), result)
    return None


def _read_disk_cache(path: Path) -> tuple[CacheMap, float]:
    """Usable entries of the disk cache plus the time of the last failed fetch (0 if none)."""
    try:
        raw_obj: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, 0.0
    raw = as_str_dict(raw_obj)
    kinds = as_str_dict(raw.get("kinds")) if raw is not None else None
    if raw is None or kinds is None:
        return {}, 0.0
    entries: CacheMap = {}
    for kind, raw_entry in kinds.items():
        parsed = _parse_cache_entry(raw_entry)
        if parsed is not None:
            entries[kind] = parsed
    raw_failed = raw.get("failed_at")
    failed_at = float(raw_failed) if is_finite_number(raw_failed) else 0.0
    return entries, failed_at


def _write_disk_cache(path: Path, entries: CacheMap, failed_at: float) -> None:
    """Atomic write (temp file + rename); a cache that cannot be written is not an error."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    body = {
        "failed_at": failed_at,
        "kinds": {k: {"fetched_at": stamp, "result": result} for k, (stamp, result) in entries.items()},
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(body, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        _remove_quietly(tmp)


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _is_fresh(stamp: float, now: float) -> bool:
    return 0 <= now - stamp <= DATA_TTL_SECONDS


def _hydrate_from_disk(missing: list[str], path: Path, now: float) -> tuple[list[str], CacheMap, float]:
    disk, failed_at = _read_disk_cache(path)
    still_missing: list[str] = []
    for kind in missing:
        cached = disk.get(kind)
        if cached is not None and _is_fresh(cached[0], now):
            _data_cache[kind] = cached
        else:
            still_missing.append(kind)
    return still_missing, disk, failed_at


def _collect_fallbacks(missing: list[str], disk: CacheMap) -> CacheMap:
    fallback: CacheMap = {}
    for kind in missing:
        entry = disk.get(kind) or _data_cache.get(kind)
        if entry is not None:
            fallback[kind] = entry
    return fallback


async def _fetch_kinds(missing: list[str], now: float) -> tuple[CacheMap, Exception | None]:
    fetched: CacheMap = {}
    try:
        async with httpx.AsyncClient(headers=HEADERS, timeout=20.0, follow_redirects=True) as client:
            for kind in missing:
                result = await _fetch_one_kind(client, kind)
                fetched[kind] = (now, result)
                _data_cache[kind] = fetched[kind]
    except _FETCH_ERRORS as exc:  # network, Cloudflare, HTTP status, bad JSON
        return fetched, exc
    return fetched, None


async def _fetch_one_kind(client: httpx.AsyncClient, kind: str) -> list[object]:
    resp = await client.get(TRADE_DATA_URL.format(kind=kind))
    resp.raise_for_status()
    body = as_str_dict(resp.json())
    result = body.get("result") if body is not None else None
    if not is_obj_list(result) or not result:
        # An empty or malformed answer must never replace good data.
        raise ValueError(f"pathofexile.com returned no '{kind}' trade data")
    return result


def _stale_slice(keys: list[str], fallback: CacheMap) -> CacheMap:
    return {k: fallback[k] for k in keys}


def _stale_summary(stale: CacheMap, now: float, reason: str) -> dict[str, object]:
    oldest = min(stamp for stamp, _ in stale.values())
    return {
        "kinds": sorted(stale),
        "age_hours": round(max(0.0, now - oldest) / 3600, 1),
        "reason": reason,
    }


def _select_loaded_data(kinds: tuple[str, ...], stale: CacheMap) -> dict[str, object]:
    out: dict[str, object] = {}
    for kind in kinds:
        entry = stale.get(kind) or _data_cache[kind]
        out[kind] = entry[1]
    return out


def _recent_failure_blocked(now: float, failed_at: float, missing: list[str], fallback: CacheMap) -> bool:
    if not (0 <= now - failed_at < DATA_RETRY_SECONDS):
        return False
    return len(fallback) == len(missing)


def _check_missing_fallback(still_missing: list[str], fallback: CacheMap, error: Exception | None) -> None:
    if error is None:
        return
    if any(k not in fallback for k in still_missing):
        raise error


async def _resolve_missing_kinds(missing: list[str], path: Path, now: float) -> tuple[CacheMap, str]:
    missing, disk, failed_at = _hydrate_from_disk(missing, path, now)
    if not missing:
        return {}, ""
    fallback = _collect_fallbacks(missing, disk)
    if _recent_failure_blocked(now, failed_at, missing, fallback):
        return _stale_slice(missing, fallback), "the last fetch from pathofexile.com failed a moment ago"
    fetched, error = await _fetch_kinds(missing, now)
    merged = {**disk, **fetched}
    if merged:
        _write_disk_cache(path, merged, now if error else 0.0)
    still_missing = [k for k in missing if k not in fetched]
    _check_missing_fallback(still_missing, fallback, error)
    reason = f"{type(error).__name__}: {error}" if error is not None else ""
    return _stale_slice(still_missing, fallback), reason


def _find_missing_kinds(kinds: tuple[str, ...], now: float) -> list[str]:
    missing: list[str] = []
    for kind in kinds:
        cached = _data_cache.get(kind)
        if cached is None or not _is_fresh(cached[0], now):
            missing.append(kind)
    return missing


async def load_trade_data(
    kinds: tuple[str, ...] = DATA_KINDS,
    cache_path: str | Path | None = None,
) -> dict[str, object]:
    """Fetch (and cache) the public trade2 data endpoints needed to build queries.

    Order: memory, then the disk cache, then pathofexile.com. When the fetch fails and an
    expired disk copy exists, that copy is returned and the result carries a
    ``stale_data`` key ({"kinds", "age_hours", "reason"}); ``last_load_stale`` says the same.
    """
    global last_load_stale
    path = Path(cache_path) if cache_path else DATA_CACHE_PATH
    async with _data_lock:
        now = time.time()
        missing = _find_missing_kinds(kinds, now)
        stale, reason = await _resolve_missing_kinds(missing, path, now) if missing else ({}, "")
        out = _select_loaded_data(kinds, stale)
        last_load_stale = bool(stale)
        if stale:
            out["stale_data"] = _stale_summary(stale, now, reason)
    return out


# --------------------------------------------------------------------------- #
# Game-client text (Turkish / Spanish / etc.) -> English
# --------------------------------------------------------------------------- #
def _game_tables() -> list[ItemTextTable]:
    """Every client-language game text table, so a Spanish or Turkish query both translate."""
    from app.item_text_table import available_languages, load_table

    tables: list[ItemTextTable] = []
    for lang in available_languages():
        table = load_table(lang)
        if table is not None:
            tables.append(table)
    return tables


def _tr_key(text: str) -> str:
    """Case-fold Turkish text so 'İşlenmemiş', 'işlenmemiş' and 'IŞLENMEMIŞ' compare equal."""
    return (text or "").strip().lower().replace("\u0307", "").replace("ı", "i")


@cache
def _name_maps(table_ids: tuple[int, ...]) -> dict[str, dict[str, str]]:
    _ = table_ids
    category: dict[str, str] = {}
    item: dict[str, str] = {}
    for table in _game_tables():
        category.update({_tr_key(k): v for k, v in table.item_classes.items()})
        item.update({_tr_key(k): v for k, v in table.base_types.items()})
        item.update({_tr_key(k): v for k, v in table.words.items()})
    return {"category": category, "item": item}


def _match_mod_variant(variant: str, tables: list[ItemTextTable]) -> str | None:
    for table in tables:
        english = table.mod_line(variant)
        if english and english != variant:
            return english
    return None


def translate_game_mod(text: str) -> str | None:
    """'Maksimum cana +60' -> '+60 to maximum Life', using the client language's own templates."""
    norm = (text or "").translate(_MOD_SIGN_TABLE)
    tables = _game_tables()
    # The client writes signed percentages as '%+30'; people often type '+%30'.
    for variant in dict.fromkeys((norm, norm.replace("+%", "%+"), norm.replace("-%", "%-"))):
        hit = _match_mod_variant(variant, tables)
        if hit is not None:
            return hit
    return None


def _name_candidates(key: str, kind: str) -> list[str]:
    candidates = [key, _TURKISH_PLURAL_RE.sub("", key)]
    if kind == "category":
        plain = key.translate(_ACCENT_TABLE)
        candidates.extend((f"{key}s", f"{key}es", f"{plain}s", f"{plain}es"))
        if key.endswith("el"):
            candidates.append(f"{key[:-2]}éis")
    return list(dict.fromkeys(candidates))


def translate_game_name(text: str, kind: str) -> str | None:
    """Item class ('Yüzük', 'Anillo'), unique name or base type in any known client language -> English."""
    tables = _game_tables()
    if not tables:
        return None
    mapping = _name_maps(tuple(id(t) for t in tables))["category" if kind == "category" else "item"]
    for candidate in _name_candidates(_tr_key(text), kind):
        if candidate in mapping:
            return mapping[candidate]
    return None


def cached_league() -> str:
    """The current league from trade data already on this computer, '' if there is none. Never fetches."""
    entry = _data_cache.get("leagues") or _read_disk_cache(DATA_CACHE_PATH)[0].get("leagues")
    league = pick_default_league(entry[1]) if entry else "Standard"
    return "" if league == "Standard" else league


# --------------------------------------------------------------------------- #
# Public query & link builders
# --------------------------------------------------------------------------- #
def _initial_state(spec: Mapping[str, object], data: Mapping[str, object]) -> QueryState:
    spec_dict = as_str_dict(spec)
    data_dict = as_str_dict(data)
    valid_spec = spec_dict if spec_dict is not None else {}
    valid_data = data_dict if data_dict is not None else {}
    status = valid_spec.get("status")
    option = status if isinstance(status, str) and status in STATUS_OPTIONS else "available"
    filters: dict[str, dict[str, object]] = {}
    query: dict[str, object] = {"status": {"option": option}, "stats": [], "filters": filters}
    state = QueryState(spec=valid_spec, data=valid_data, query=query, filters=filters)
    if spec_dict is None:
        state.reject("spec", spec, "expected an object of filters")
    return state


def build_trade_query(spec: Mapping[str, object], data: Mapping[str, object]) -> dict[str, object]:
    """Build the trade2 query JSON + URL from a friendly spec and official trade data.

    Bad input never raises: a filter that cannot be applied is left out and named in
    ``unresolved`` (and explained in ``warnings``). A mod that does not name one trade stat
    is left out the same way, and ``stat_candidates`` lists the stats it could mean
    ({requested, candidates: [{id, text, type}]}) for a second call with exact text.
    """
    state = _initial_state(spec, data)
    league = resolve_league(state)
    apply_item_filters(state, translate_game_name)
    apply_type_and_misc_filters(state, translate_game_name)
    apply_stat_filters(state, translate_game_mod)
    weights = apply_weighted_sum(state)
    return finalize_result(state, league, weights)


async def build_trade_search_link(spec: Mapping[str, object]) -> dict[str, object]:
    """Async entry point used by the CLI tool, the MCP server and the web agent."""
    try:
        data = await load_trade_data()
    except _FETCH_ERRORS as exc:  # network / Cloudflare problems
        return {"error": f"Could not load official trade data from pathofexile.com: {exc}"}
    return withhold_unknown_league(build_trade_query(spec, data), data)


def withhold_unknown_league(result: dict[str, object], data: Mapping[str, object]) -> dict[str, object]:
    """An error result without a link when the league is not one the trade site lists."""
    data_dict = as_str_dict(data)
    leagues = to_dict_list(data_dict.get("leagues")) if data_dict is not None else []
    valid = sorted(str(lg["id"]) for lg in leagues if lg.get("id"))
    league = result.get("league")
    if not valid or league in valid:
        return result
    out: dict[str, object] = {
        "error": "unknown_league",
        "league": league,
        "valid_leagues": valid,
        "message": (
            f"No trade link was built because '{league}' is not a trade league the site lists. "
            f"Valid leagues: {', '.join(valid)}."
        ),
        "unresolved": result.get("unresolved", []),
        "warnings": result.get("warnings", []),
    }
    stale = result.get("stale_data")
    if stale:
        out["stale_data"] = stale
    return out
