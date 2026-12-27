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

from app.tools import _trade_query as _tq
from app.tools import _trade_stats as _ts
from app.tools import _trade_types as _tt
from app.tools._trade_types import CacheMap, Number

if TYPE_CHECKING:
    from app.item_text_table import ItemTextTable

TRADE_SITE = "https://www.pathofexile.com"
TRADE_DATA_URL = TRADE_SITE + "/api/trade2/data/{kind}"
TRADE_SEARCH_URL = TRADE_SITE + "/trade2/search/poe2/{league}"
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

# Friendly aliases on top of the official category labels from /data/filters.
CATEGORY_ALIASES = {
    "2h sword": "weapon.twosword",
    "two handed sword": "weapon.twosword",
    "two-handed sword": "weapon.twosword",
    "greatsword": "weapon.twosword",
    "1h sword": "weapon.onesword",
    "one handed sword": "weapon.onesword",
    "one-handed sword": "weapon.onesword",
    "2h axe": "weapon.twoaxe",
    "2h mace": "weapon.twomace",
    "1h axe": "weapon.oneaxe",
    "1h mace": "weapon.onemace",
    "staves": "weapon.staff",
    "quarterstaves": "weapon.warstaff",
    "foci": "armour.focus",
    "helm": "armour.helmet",
    "helmet": "armour.helmet",
    "body armour": "armour.chest",
    "body armor": "armour.chest",
    "chest": "armour.chest",
    "gloves": "armour.gloves",
    "boots": "armour.boots",
    "shield": "armour.shield",
    "amulet": "accessory.amulet",
    "ring": "accessory.ring",
    "belt": "accessory.belt",
    "charm": "flask.charm",
    "life flask": "flask.life",
    "mana flask": "flask.mana",
    "jewel": "jewel",
    "waystone": "map.waystone",
}

# Item properties the trade site exposes as numeric equipment filters.
EQUIPMENT_FILTERS = {
    "pdps": "pdps",
    "edps": "edps",
    "dps": "dps",
    "aps": "aps",
    "crit": "crit",
    "armour": "ar",
    "evasion": "ev",
    "energy_shield": "es",
    "spirit": "spirit",
    "block": "block",
    "rune_sockets": "rune_sockets",
}

STATUS_OPTIONS = {"available", "securable", "onlineleague", "online", "any"}
PRICE_CURRENCIES = {
    "exalted_divine", "aug", "transmute", "exalted", "regal", "chaos",
    "vaal", "alch", "divine", "annul", "mirror",
}
CURRENCY_ALIASES = {
    "ex": "exalted", "exalt": "exalted", "exalts": "exalted", "exalted orb": "exalted",
    "div": "divine", "divines": "divine", "divine orb": "divine",
    "c": "chaos", "chaos orb": "chaos",
}
# The `type` the trade site gives the entries of each stat group, in order of preference.
STAT_TYPES = (
    "explicit", "implicit", "pseudo", "fractured", "crafted", "enchant", "augment", "desecrated", "sanctum", "skill",
)
# Rune and soul core mods: the group id and the stat IDs say 'rune' ('rune.stat_...'), the site labels
# the group "Augment" and types its entries 'augment'. Both names mean the same stats here.
STAT_TYPE_ALIASES = {"rune": "augment", "runes": "augment", "augments": "augment", "soul core": "augment"}
_STAT_ID_PREFIXES = STAT_TYPES + ("rune",)

_NUMBER_RE = re.compile(r"[+-]?\(?\d+(?:\.\d+)?(?:\s*[-–]\s*\d+(?:\.\d+)?)?\)?")
# A sign only counts at the start of a number: the hyphen in '5-8' is a range, not a minus.
_FIRST_NUMBER_RE = re.compile(r"(?:(?<![\w.)])[+-])?\d+(?:\.\d+)?")
_RANGE = r"\(\s*([+-]?\d+(?:\.\d+)?)\s*[-–—]\s*[+-]?\d+(?:\.\d+)?\s*\)"
# Advanced copy: '10(8-12)' is a rolled 10 followed by its possible range.
_ROLLED_RANGE_RE = re.compile(r"(?<=\d)" + _RANGE)
_BARE_RANGE_RE = re.compile(_RANGE)
# Ctrl+C marks where a mod comes from: '+30 to maximum Life (implicit)'.
_MOD_SUFFIX_RE = re.compile(
    r"\s*\((implicit|rune|augment|enchant|fractured|desecrated|crafted)\)\s*$", re.IGNORECASE
)
_STAT_ID_RE = re.compile(rf"^(?:{'|'.join(_STAT_ID_PREFIXES)})\.\S+")
# One match per '#' of a normalised mod line, or a '#' of a stat template.
_SLOT_RE = re.compile("#|" + _NUMBER_RE.pattern)
_WORD_RE = re.compile(r"\w+")
# "(Local)" stats that belong to armour pieces; every other local stat is a weapon stat.
_ARMOUR_LOCAL_RE = re.compile(r"\b(armour|evasion|energy shield|block|ward)\b", re.IGNORECASE)
_SPACES_RE = re.compile(r"\s+")

# Loose shorthand ('fire res 30', 'movement speed'). A stat is "close" to it when it holds every
# word of the query and nothing else but these grammar words.
# Words are compared folded (see _fold_word): 'adds' is 'add'.
_FILLER_WORDS = frozenset({"to", "of", "increased", "maximum", "total", "add", "all", "rating", "local"})
# 'maximum' is grammar in '# to maximum Life' but the point of '#% to Maximum Fire Resistance'.
_CAP_WORDS = frozenset({"resistance", "block"})
# Never implied: '#% less Movement Speed' is not what 'movement speed' means.
_DIRECTION_WORDS = frozenset({"increased", "reduced", "more", "less"})
_ABBREVIATIONS = {
    "res": "resistance", "resist": "resistance", "resists": "resistance",
    "ms": "movement speed", "movespeed": "movement speed",
    "crit": "critical", "es": "energy shield", "hp": "life",
    "str": "strength", "dex": "dexterity", "int": "intelligence",
    "phys": "physical", "ele": "elemental", "dmg": "damage", "max": "maximum", "inc": "increased",
    "proj": "projectile", "atk": "attack", "acc": "accuracy", "regen": "regeneration", "aoe": "area of effect",
}
MAX_CANDIDATES = 6
_LOOSE_TYPES = ("explicit", "pseudo")
_FETCH_ERRORS = (httpx.HTTPError, OSError, ValueError, RuntimeError, TypeError)

# kind -> (fetched_at as time.time(), result)
_data_cache: CacheMap = {}
_data_lock = asyncio.Lock()
# True when the last load_trade_data() call had to fall back to an expired disk copy.
last_load_stale = False


# --------------------------------------------------------------------------- #
# Official trade data (cached in memory and on disk)
# --------------------------------------------------------------------------- #
def _read_disk_cache(path: Path) -> tuple[CacheMap, float]:
    """Usable entries of the disk cache plus the time of the last failed fetch (0 if none)."""
    try:
        raw_obj: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, 0.0
    return _tt.parse_disk_cache(raw_obj)


def _write_disk_cache(path: Path, entries: CacheMap, failed_at: float) -> None:
    """Atomic write (temp file + rename); a cache that cannot be written is not an error."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    body: dict[str, object] = {
        "failed_at": failed_at,
        "kinds": {k: {"fetched_at": stamp, "result": result} for k, (stamp, result) in entries.items()},
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(body, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


async def _fetch_one_kind(client: httpx.AsyncClient, kind: str) -> list[object]:
    resp = await client.get(TRADE_DATA_URL.format(kind=kind))
    resp.raise_for_status()
    raw_body: object = resp.json()
    body = _tt.as_str_dict(raw_body)
    result = body.get("result") if body is not None else None
    if not _tt.is_obj_list(result) or not result:
        raise ValueError(f"pathofexile.com returned no '{kind}' trade data")
    return result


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


async def _resolve_missing_kinds(missing: list[str], path: Path, now: float) -> tuple[CacheMap, str]:
    disk, failed_at = _read_disk_cache(path)
    missing = _tt.hydrate_cache_from_disk(_data_cache, missing, disk, now=now, ttl_seconds=DATA_TTL_SECONDS)
    if not missing:
        return {}, ""
    fallback = _tt.collect_cache_fallbacks(_data_cache, missing, disk)
    if _tt.is_retry_blocked(now, failed_at, missing, fallback=fallback, retry_seconds=DATA_RETRY_SECONDS):
        return _tt.select_fallback_entries(missing, fallback), "the last fetch from pathofexile.com failed a moment ago"
    fetched, error = await _fetch_kinds(missing, now)
    merged = {**disk, **fetched}
    if merged:
        _write_disk_cache(path, merged, now if error else 0.0)
    return _tt.finish_missing_kinds(missing, fetched, fallback, error)


async def load_trade_data(
    kinds: tuple[str, ...] = DATA_KINDS, cache_path: str | Path | None = None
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
        missing = _tt.missing_cache_kinds(_data_cache, kinds, now, DATA_TTL_SECONDS)
        stale, reason = await _resolve_missing_kinds(missing, path, now) if missing else ({}, "")
        out = _tt.select_loaded_cache(_data_cache, kinds, stale)
        last_load_stale = bool(stale)
        if stale:
            out["stale_data"] = _tt.stale_cache_summary(stale, now, reason)
    return out


# --------------------------------------------------------------------------- #
# Game-client text (Turkish) -> English
# --------------------------------------------------------------------------- #
_TURKISH_PLURAL_RE = re.compile(r"(ler|lar)$")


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
    """Case-fold Turkish text so 'İşlenmemiş', 'işlenmemiş' and 'IŞLENMEMIŞ' compare equal.

    Python lowercases 'İ' to 'i' + U+0307 and 'I' to 'i' (not 'ı'), so dotted and
    dotless i are folded to one letter on both sides of the comparison.
    """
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
    norm = (text or "").translate(str.maketrans("％＋－", "%+-"))
    tables = _game_tables()
    # The client writes signed percentages as '%+30'; people often type '+%30'.
    for variant in _tt.dedupe_strs((norm, norm.replace("+%", "%+"), norm.replace("-%", "%-"))):
        hit = _match_mod_variant(variant, tables)
        if hit is not None:
            return hit
    return None


def translate_game_name(text: str, kind: str) -> str | None:
    """Item class ('Yüzük', 'Anillo'), unique name or base type in any known client language -> English."""
    tables = _game_tables()
    if not tables:
        return None
    mapping: dict[str, str] = _name_maps(tuple(id(t) for t in tables))["category" if kind == "category" else "item"]
    key = _tr_key(text)
    candidates = [key, _TURKISH_PLURAL_RE.sub("", key)]
    if kind == "category":
        plain = key.translate(str.maketrans("áéíóú", "aeiou"))
        candidates.extend((f"{key}s", f"{key}es", f"{plain}s", f"{plain}es"))
        if key.endswith("el"):
            candidates.append(f"{key[:-2]}éis")
    for candidate in _tt.dedupe_strs(candidates):
        if candidate in mapping:
            return mapping[candidate]
    return None


# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested without network)
# --------------------------------------------------------------------------- #
def normalize_mod_text(text: str) -> str:
    """Turn '+85 to maximum Life' / '# to maximum Life' into one comparable template."""
    t = _plain_numbers(text or "").strip().lower()
    t = _NUMBER_RE.sub("#", t)
    t = t.replace("+#", "#").replace("-#", "#")
    t = t.replace("+", "")
    t = _SPACES_RE.sub(" ", t)
    return t.strip(" .")


def _plain_numbers(text: str) -> str:
    """'10(8-12)' -> '10' (the rolled value) and a bare '(5-8)' -> '5' (its lower bound)."""
    return _BARE_RANGE_RE.sub(r"\1", _ROLLED_RANGE_RE.sub("", text))


def first_number(text: str, template: str | None = None) -> Number | None:
    """Minimum value implied by mod text; 'Adds 10 to 20 ...' uses the average (how trade compares it).

    With the matched stat's ``template`` the value is read at its '#': a number the stat text
    itself holds is not a value ('Every 3 seconds, ... Recover 20% of maximum Life' against
    'Every 3 seconds, ... Recover #% of maximum Life' is 20), and a template without '#' has none.
    """
    return _ts.first_number(text, template)


def canonical_stat_type(stat_type: str | None) -> str | None:
    """'Rune' -> 'augment' (the type the trade site gives rune mods); unknown names pass through."""
    key = (stat_type or "").strip().lower()
    return STAT_TYPE_ALIASES.get(key, key) or None


def split_mod_suffix(text: str) -> tuple[str, str | None]:
    """'+30 to maximum Life (implicit)' -> ('+30 to maximum Life', 'implicit')."""
    match = _MOD_SUFFIX_RE.search(text or "")
    if not match:
        return text, None
    return text[: match.start()].rstrip(), canonical_stat_type(match.group(1))


def is_stat_id(text: str) -> bool:
    """True for 'explicit.stat_3299347043' / 'pseudo.pseudo_total_life' style input."""
    return bool(_STAT_ID_RE.match(text or ""))


def item_class(category: str | None, base_type: str | None, items_data: object) -> str | None:
    """'weapon', 'armour' or 'other' for the searched item; None when nothing identifies it.

    The trade category decides when there is one; otherwise the group the base type
    belongs to in the official item data does. Quivers sit with armour on the trade
    site but have no local defences.
    """
    return _tq.item_class(category, base_type, items_data)


def resolve_stat(
    text: str,
    stats_data: object,
    stat_type: str | None = None,
    *,
    prefer_local: bool = False,
    item_class: str | None = None,
) -> dict[str, object]:
    """Resolve human mod text to an official trade stat ID.

    Returns ``{"id", "ids", "text", "type", "exact", "alternatives"}`` or ``{"error", ...}``.

    * Exact template matches win (``exact`` True). Explicit mods are preferred unless
      ``stat_type`` says otherwise ('rune' is accepted for the site's 'augment' type).
    * ``ids`` holds every stat of that type with the very same text: the trade site lists a few
      mods twice ('# to Spirit') and nothing in its data tells the twins apart, so a search
      has to accept either one.
    * Loose shorthand ('fire res 30') is matched only when it is unambiguous (``exact`` False),
      among explicit and pseudo stats unless ``stat_type`` names another type:
      every word of the query (abbreviations expanded, plurals folded) must be a whole word of
      the stat, the stat may add nothing but grammar words (to, of, increased, maximum, total,
      adds, all, rating; 'maximum' too, except on resistance and block stats, where it names
      the cap), a query with '%' needs a '%' stat, a query with a plain number takes
      the flat stat when there is one, a query without a number must not have both kinds to
      choose from, and exactly one stat text may be left with the fewest words. A single stat
      that holds every query word also counts when the query is at least half of it.
      Anything else returns ``{"error", "ambiguous": True, "candidates": [{id, text, type}]}``
      so the caller can ask again with the exact text of the one that is meant.

    ``item_class`` ('weapon' / 'armour') picks the "(Local)" twin of a stat where that
    twin can exist: '12% increased Attack Speed' on a bow is the local mod, while on
    gloves it is the global one; '+50 to Armour' is local on armour only. Which stats
    have a twin comes from the trade data; a twin naming a defence belongs to armour,
    any other twin to weapons. ``prefer_local`` (older callers) takes any twin.
    """
    return _ts.resolve_stat(text, stats_data, stat_type, prefer_local=prefer_local, item_class=item_class)


def _fold_word(word: str) -> str:
    """'resistances' -> 'resistance', so singular and plural compare equal ('less' stays)."""
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _stat_words(norm: str) -> frozenset[str]:
    return frozenset(_fold_word(w) for w in _WORD_RE.findall(norm))


def _query_words(norm: str) -> frozenset[str]:
    words: list[str] = []
    for word in _WORD_RE.findall(norm):
        words.extend(_ABBREVIATIONS.get(word, word).split())
    return frozenset(_fold_word(w) for w in words)


def resolve_category(category: str, filters_data: object) -> str | None:
    """Map 'Two Hand Sword', '2h sword' or 'weapon.twosword' to a trade category option."""
    return _tq.resolve_category(category, filters_data)


def resolve_item_name(name: str, items_data: object) -> dict[str, object]:
    """Look up a unique name ('Greentusk') or base type ('Corroded Blade') in trade item data."""
    return _tq.resolve_item_name(name, items_data)


def pick_default_league(leagues_data: object) -> str:
    """Current softcore trade league (e.g. 'Conquerors of Wraeclast'), else Standard."""
    return _tq.pick_default_league(leagues_data)


def cached_league() -> str:
    """The current league from trade data already on this computer, '' if there is none. Never fetches."""
    entry = _data_cache.get("leagues") or _read_disk_cache(DATA_CACHE_PATH)[0].get("leagues")
    league = pick_default_league(entry[1]) if entry else "Standard"
    return "" if league == "Standard" else league


def _num(value: Number) -> Number:
    """Keep URLs tidy: 12.0 -> 12."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _range(min_value: Number | None = None, max_value: Number | None = None) -> dict[str, Number] | None:
    value: dict[str, Number] = {}
    if min_value is not None:
        value["min"] = _num(min_value)
    if max_value is not None:
        value["max"] = _num(max_value)
    return value or None


def _has_non_ascii_letter(text: str) -> bool:
    return any(ord(ch) > 127 and ch.isalpha() for ch in text)


def build_trade_query(spec: Mapping[str, object], data: Mapping[str, object]) -> dict[str, object]:
    """Build the trade2 query JSON + URL from a friendly spec and official trade data.

    Bad input never raises: a filter that cannot be applied is left out and named in
    ``unresolved`` (and explained in ``warnings``). A mod that does not name one trade stat
    is left out the same way, and ``stat_candidates`` lists the stats it could mean
    ({requested, candidates: [{id, text, type}]}) for a second call with exact text.

    ``spec["weighted_sum"]`` ({min, mods: [{id, text, weight}], max_filters}, best mod first; made by
    ``app.weighted_trade``) puts a "weight" group in front of the others and sorts by it; ``weights``
    in the result lists the mods it uses.

    ``spec["min_matches"]`` asks for at least that many of the ``stats`` instead of all of them, and
    ``spec["roll_share"]`` (made by ``app.item_upgrades``) lowers their minimums, e.g. 0.8 for 80%.

    ``query.stats`` is a list of groups: one "and" group with the ordinary mod filters, then
    one "count" group (at least 1) for each mod the trade site lists under several stat IDs.
    """
    state = _tt.build_initial_state(spec, data, STATUS_OPTIONS)
    league = _tq.resolve_league(state)
    _tq.apply_item_filters(state, translate_game_name)
    _tq.apply_type_and_misc_filters(state, translate_game_name)
    _tq.apply_stat_filters(state, translate_game_mod)
    weights = _tq.apply_weighted_sum(state)
    return _tq.finalize_result(state, league, weights)


async def build_trade_search_link(spec: Mapping[str, object]) -> dict[str, object]:
    """Async entry point used by the CLI tool, the MCP server and the web agent."""
    try:
        data = await load_trade_data()
    except _FETCH_ERRORS as exc:  # network / Cloudflare problems
        return {"error": f"Could not load official trade data from pathofexile.com: {exc}"}
    return withhold_unknown_league(build_trade_query(spec, data), data)


def withhold_unknown_league(result: dict[str, object], data: Mapping[str, object]) -> dict[str, object]:
    """An error result without a link when the league is not one the trade site lists.

    A link to an unknown league opens the site's own error page. When no league list could be
    read the result is returned as it is (it carries a warning and ``unresolved``).
    """
    data_dict = _tt.as_str_dict(data)
    leagues = _tt.to_dict_list(data_dict.get("leagues")) if data_dict is not None else []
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
