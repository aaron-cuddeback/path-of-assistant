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
import math
import os
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

TRADE_SITE = "https://www.pathofexile.com"
TRADE_DATA_URL = TRADE_SITE + "/api/trade2/data/{kind}"
TRADE_SEARCH_URL = TRADE_SITE + "/trade2/search/poe2/{league}"
# Keep in step with the FastAPI app version in app/main.py (importing it here would be
# circular); tests/test_trade.py fails when the two drift apart.
APP_VERSION = "1.10.3"
# Shape required by GGG's developer docs: {name}/{version} (contact: {contact}).
HEADERS = {
    "User-Agent": (
        f"PathOfAssistant/{APP_VERSION} (contact: https://github.com/ariftahab/path-of-assistant/issues)"
    ),
    "Accept": "application/json",
}
DATA_KINDS = ("leagues", "stats", "items", "filters")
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
_STAT_ID_RE = re.compile(r"^(?:%s)\.\S+" % "|".join(_STAT_ID_PREFIXES))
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

# kind -> (fetched_at as time.time(), result)
_data_cache: dict[str, tuple[float, Any]] = {}
_data_lock = asyncio.Lock()
# True when the last load_trade_data() call had to fall back to an expired disk copy.
last_load_stale = False


# --------------------------------------------------------------------------- #
# Official trade data (cached in memory and on disk)
# --------------------------------------------------------------------------- #
def _read_disk_cache(path: Path) -> tuple[dict[str, tuple[float, Any]], float]:
    """Usable entries of the disk cache plus the time of the last failed fetch (0 if none)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, 0.0
    if not isinstance(raw, dict) or not isinstance(raw.get("kinds"), dict):
        return {}, 0.0
    entries: dict[str, tuple[float, Any]] = {}
    for kind, entry in raw["kinds"].items():
        if not isinstance(entry, dict):
            continue
        stamp, result = entry.get("fetched_at"), entry.get("result")
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool) and isinstance(result, list) and result:
            entries[kind] = (float(stamp), result)
    failed_at = raw.get("failed_at")
    if isinstance(failed_at, bool) or not isinstance(failed_at, (int, float)):
        failed_at = 0.0
    return entries, float(failed_at)


def _write_disk_cache(path: Path, entries: dict[str, tuple[float, Any]], failed_at: float) -> None:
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
        try:
            tmp.unlink()
        except OSError:
            pass


async def load_trade_data(
    kinds: tuple[str, ...] = DATA_KINDS, cache_path: str | Path | None = None
) -> dict[str, Any]:
    """Fetch (and cache) the public trade2 data endpoints needed to build queries.

    Order: memory, then the disk cache, then pathofexile.com. When the fetch fails and an
    expired disk copy exists, that copy is returned and the result carries a
    ``stale_data`` key ({"kinds", "age_hours", "reason"}); ``last_load_stale`` says the same.
    """
    global last_load_stale
    path = Path(cache_path) if cache_path else DATA_CACHE_PATH
    stale: dict[str, tuple[float, Any]] = {}
    reason = ""
    async with _data_lock:
        now = time.time()

        def fresh(stamp: float) -> bool:
            return 0 <= now - stamp <= DATA_TTL_SECONDS

        missing = [k for k in kinds if k not in _data_cache or not fresh(_data_cache[k][0])]
        if missing:
            disk, failed_at = _read_disk_cache(path)
            for kind in list(missing):
                if kind in disk and fresh(disk[kind][0]):
                    _data_cache[kind] = disk[kind]
                    missing.remove(kind)
        if missing:
            fallback = {k: disk.get(k) or _data_cache.get(k) for k in missing}
            fallback = {k: v for k, v in fallback.items() if v}
            error: Exception | None = None
            fetched: dict[str, tuple[float, Any]] = {}
            if 0 <= now - failed_at < DATA_RETRY_SECONDS and len(fallback) == len(missing):
                reason = "the last fetch from pathofexile.com failed a moment ago"
            else:
                try:
                    async with httpx.AsyncClient(headers=HEADERS, timeout=20.0, follow_redirects=True) as client:
                        for kind in missing:
                            resp = await client.get(TRADE_DATA_URL.format(kind=kind))
                            resp.raise_for_status()
                            body = resp.json()
                            result = body.get("result") if isinstance(body, dict) else None
                            if not isinstance(result, list) or not result:
                                # An empty or malformed answer must never replace good data.
                                raise ValueError(f"pathofexile.com returned no '{kind}' trade data")
                            fetched[kind] = (now, result)
                            _data_cache[kind] = fetched[kind]
                except Exception as exc:  # network, Cloudflare, HTTP status, bad JSON
                    error = exc
                    reason = f"{type(exc).__name__}: {exc}"
                merged = {**disk, **fetched}
                if merged:
                    _write_disk_cache(path, merged, now if error else 0.0)
            still_missing = [k for k in missing if k not in fetched]
            if error and any(k not in fallback for k in still_missing):
                raise error
            stale = {k: fallback[k] for k in still_missing}
        out: dict[str, Any] = {k: (stale[k][1] if k in stale else _data_cache[k][1]) for k in kinds}
        last_load_stale = bool(stale)
        if stale:
            oldest = min(stamp for stamp, _ in stale.values())
            out["stale_data"] = {
                "kinds": sorted(stale),
                "age_hours": round(max(0.0, now - oldest) / 3600, 1),
                "reason": reason,
            }
    return out


# --------------------------------------------------------------------------- #
# Game-client text (Turkish) -> English
# --------------------------------------------------------------------------- #
_TURKISH_PLURAL_RE = re.compile(r"(ler|lar)$")


def _game_tables():
    """Every client-language game text table, so a Spanish or Turkish query both translate."""
    from app.item_text_table import available_languages, load_table

    return [t for t in (load_table(lang) for lang in available_languages()) if t is not None]


def _tr_key(text: str) -> str:
    """Case-fold Turkish text so 'İşlenmemiş', 'işlenmemiş' and 'IŞLENMEMIŞ' compare equal.

    Python lowercases 'İ' to 'i' + U+0307 and 'I' to 'i' (not 'ı'), so dotted and
    dotless i are folded to one letter on both sides of the comparison.
    """
    return (text or "").strip().lower().replace("\u0307", "").replace("ı", "i")


@lru_cache(maxsize=None)
def _name_maps(table_ids: tuple[int, ...]) -> dict[str, dict[str, str]]:
    category: dict[str, str] = {}
    item: dict[str, str] = {}
    for table in _game_tables():
        category.update({_tr_key(k): v for k, v in table.item_classes.items()})
        item.update({_tr_key(k): v for k, v in table.base_types.items()})
        item.update({_tr_key(k): v for k, v in table.words.items()})
    return {"category": category, "item": item}


def translate_game_mod(text: str) -> str | None:
    """'Maksimum cana +60' -> '+60 to maximum Life', using the client language's own templates."""
    norm = (text or "").translate(str.maketrans("％＋－", "%+-"))
    # The client writes signed percentages as '%+30'; people often type '+%30'.
    for variant in dict.fromkeys((norm, norm.replace("+%", "%+"), norm.replace("-%", "%-"))):
        for table in _game_tables():
            english = table.mod_line(variant)
            if english and english != variant:
                return english
    return None


def translate_game_name(text: str, kind: str) -> str | None:
    """Item class ('Yüzük', 'Anillo'), unique name or base type in any known client language -> English."""
    tables = _game_tables()
    if not tables:
        return None
    mapping = _name_maps(tuple(id(t) for t in tables))["category" if kind == "category" else "item"]
    key = _tr_key(text)
    candidates = [key, _TURKISH_PLURAL_RE.sub("", key)]
    if kind == "category":
        plain = key.translate(str.maketrans("áéíóú", "aeiou"))
        candidates.extend((f"{key}s", f"{key}es", f"{plain}s", f"{plain}es"))
        if key.endswith("el"):
            candidates.append(f"{key[:-2]}éis")
    for candidate in dict.fromkeys(candidates):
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


def first_number(text: str, template: str | None = None) -> float | None:
    """Minimum value implied by mod text; 'Adds 10 to 20 ...' uses the average (how trade compares it).

    With the matched stat's ``template`` the value is read at its '#': a number the stat text
    itself holds is not a value ('Every 3 seconds, ... Recover 20% of maximum Life' against
    'Every 3 seconds, ... Recover #% of maximum Life' is 20), and a template without '#' has none.
    """
    plain = _plain_numbers(text or "")
    if template is None:
        picked = [float(n) for n in _FIRST_NUMBER_RE.findall(plain)]
        average = "# to #" in normalize_mod_text(plain)
    else:
        # One value per '#' of the normalised text, so text and template line up slot by slot.
        values = []
        for match in _NUMBER_RE.finditer(plain):
            first = _FIRST_NUMBER_RE.search(plain, match.start(), match.end())
            if first:
                values.append(float(first.group()))
        slots = _SLOT_RE.findall(template)
        holes = [i for i, slot in enumerate(slots) if slot == "#"]
        literals = [slot for slot in slots if slot != "#"]
        if not holes:
            return None
        if len(values) == len(slots):
            picked = [values[i] for i in holes]
        elif not literals:
            picked = values  # shorthand such as 'movement speed 30': every number is a value
        else:
            # Some numbers are missing: drop the ones the stat text itself holds, keep the rest.
            picked = list(values)
            for literal in literals:
                number = _FIRST_NUMBER_RE.search(literal)
                if number and float(number.group()) in picked:
                    picked.remove(float(number.group()))
        average = "# to #" in normalize_mod_text(template)
    if not picked:
        return None
    value = (picked[0] + picked[1]) / 2 if len(picked) >= 2 and average else picked[0]
    # Keep the sign: '-10% to Fire Resistance' really means a minimum of -10.
    value = round(value, 2)
    return int(value) if float(value).is_integer() else value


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


def item_class(category: str | None, base_type: str | None, items_data: list[dict[str, Any]]) -> str | None:
    """'weapon', 'armour' or 'other' for the searched item; None when nothing identifies it.

    The trade category decides when there is one; otherwise the group the base type
    belongs to in the official item data does. Quivers sit with armour on the trade
    site but have no local defences.
    """
    cat = str(category or "").lower()
    if cat:
        head = cat.split(".")[0]
        return head if head in ("weapon", "armour") and cat != "armour.quiver" else "other"
    wanted = str(base_type or "").strip().lower()
    if not wanted:
        return None
    for group in items_data or []:
        for entry in group.get("entries", []):
            if str(entry.get("type", "")).lower() == wanted:
                gid = str(group.get("id", "")).lower()
                for cls in ("weapon", "armour"):
                    if gid.startswith(cls):
                        return cls
                return "other"
    return None


# (the stats list last indexed, its entries): the live list has ~9,500 stats and one search
# resolves several mods against it. Holding the list itself keeps the identity check valid.
_entries_cache: tuple[Any, list[dict[str, Any]]] | None = None


def _stat_entries(stats_data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    global _entries_cache
    if _entries_cache is not None and _entries_cache[0] is stats_data:
        return _entries_cache[1]
    entries = []
    for group in stats_data or []:
        for entry in group.get("entries", []):
            norm = normalize_mod_text(entry["text"])
            words = _stat_words(norm)
            entries.append(
                {
                    "id": entry["id"],
                    "text": entry["text"],
                    "type": canonical_stat_type(entry.get("type") or group.get("id", "")) or "",
                    "norm": norm,
                    "words": words,
                    # what a loose query may leave unsaid
                    "filler": _FILLER_WORDS - {"maximum"} if words & _CAP_WORDS else _FILLER_WORDS,
                }
            )
    if isinstance(stats_data, list):
        _entries_cache = (stats_data, entries)
    return entries


def resolve_stat(
    text: str,
    stats_data: list[dict[str, Any]],
    stat_type: str | None = None,
    prefer_local: bool = False,
    item_class: str | None = None,
) -> dict[str, Any]:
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
    hit = _resolve_stat(text, stats_data, stat_type)
    if "error" in hit or hit["text"].endswith("(Local)"):
        return hit
    if not prefer_local and item_class not in ("weapon", "armour"):
        return hit
    twin = f"{hit['text']} (Local)"
    if item_class in ("weapon", "armour"):
        twin_class = "armour" if _ARMOUR_LOCAL_RE.search(hit["text"]) else "weapon"
        if twin_class != item_class:
            return hit
    twins = [e for e in _stat_entries(stats_data) if e["text"] == twin and e["type"] == hit["type"]]
    if twins:
        return {**hit, "id": twins[0]["id"], "ids": list(dict.fromkeys(e["id"] for e in twins)), "text": twin}
    return hit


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


def _resolve_stat(
    text: str,
    stats_data: list[dict[str, Any]],
    stat_type: str | None = None,
) -> dict[str, Any]:
    if is_stat_id(text):
        # Already a stat ID such as 'explicit.stat_3299347043' or 'pseudo.pseudo_total_life'.
        sid = text.split()[0]
        for entry in _stat_entries(stats_data):
            if entry["id"] == sid:
                return {"id": sid, "ids": [sid], "text": entry["text"], "type": entry["type"],
                        "exact": True, "alternatives": []}
        return {"error": f"Unknown stat ID '{sid}'."}

    query = normalize_mod_text(text)
    wanted_type = canonical_stat_type(stat_type)
    entries = _stat_entries(stats_data)
    if wanted_type:
        entries = [e for e in entries if e["type"] == wanted_type]
    type_rank = {t: i for i, t in enumerate(STAT_TYPES)}

    def rank(e: dict[str, Any]) -> tuple[int, int]:
        return (type_rank.get(e["type"], 99), len(e["norm"]))

    def wording(norm: str) -> str:
        # Same words, number placement ignored: 'total maximum life #' == '# total maximum life'.
        # The '%' count stays: '#% to spirit' and '# to spirit' are different stats.
        return f"{_SPACES_RE.sub(' ', norm.replace('#', ' ').replace('%', ' ')).strip()} {norm.count('%')}"

    def brief(e: dict[str, Any]) -> dict[str, str]:
        return {"id": e["id"], "text": e["text"], "type": e["type"]}

    def found(best: dict[str, Any], pool: list[dict[str, Any]], exact: bool) -> dict[str, Any]:
        # Stats with the very same text and type are one filter (see `ids` in resolve_stat).
        same = [e for e in pool if e["text"] == best["text"] and e["type"] == best["type"]]
        others = [e for e in pool if e not in same]
        return {
            "id": best["id"], "ids": list(dict.fromkeys(e["id"] for e in same)),
            "text": best["text"], "type": best["type"], "exact": exact,
            "alternatives": [brief(e) for e in others[:4]],
        }

    exact = sorted((e for e in entries if e["norm"] == query), key=rank)
    if not exact:
        exact = sorted((e for e in entries if wording(e["norm"]) == wording(query)), key=rank)
    if exact:
        return found(exact[0], exact, True)

    # Whole words only ('life' is not in 'lifetime'), Unicode-aware ('güce' is one word,
    # not 'g' + 'ce'), and every word of the query has to be there.
    words = _query_words(query)
    if not words:
        return {"error": f"Could not understand stat text '{text}'."}
    has_number, percent = "#" in query, "%" in query

    def extras(e: dict[str, Any]) -> int:
        return len(e["words"] - words - e["filler"])

    def mismatch(e: dict[str, Any]) -> bool:
        return (percent or has_number) and ("%" in e["norm"]) != percent

    def shortlist(pool: list[dict[str, Any]]) -> list[dict[str, str]]:
        ordered = sorted(
            pool, key=lambda e: (extras(e), mismatch(e), type_rank.get(e["type"], 99), len(e["words"]), e["text"])
        )
        seen: dict[str, dict[str, str]] = {}
        for e in ordered:
            seen.setdefault(e["text"], brief(e))
        return list(seen.values())[:MAX_CANDIDATES]

    def ambiguous(pool: list[dict[str, Any]], why: str) -> dict[str, Any]:
        return {
            "error": (
                f"'{text}' was left out of the search: {why}. Repeat it with the exact text (or id) "
                "of the candidate that is meant."
            ),
            "ambiguous": True,
            "candidates": shortlist(pool),
        }

    # Shorthand without a type means an ordinary mod or a pseudo total, never a relic, skill or
    # enchant stat that happens to share the words; those need the type or the exact text.
    pool = entries if wanted_type else [e for e in entries if e["type"] in _LOOSE_TYPES]
    candidates = [e for e in pool if words <= e["words"]]
    if not candidates:
        elsewhere = [e for e in entries if words <= e["words"]]
        if elsewhere:
            return ambiguous(elsewhere, "only stats of another type (give the type or exact text) match it")
        # 'reduced attack speed': the site only lists the 'increased' stat. Suggest, never guess.
        loose = words - _DIRECTION_WORDS
        near = [e for e in pool if loose <= e["words"]] if loose and loose != words else []
        if near:
            return ambiguous(near, "no trade stat has exactly these words")
        return {"error": f"No trade stat matches '{text}'."}

    close = [e for e in candidates if not extras(e)]
    if close:
        if percent:
            close = [e for e in close if "%" in e["norm"]]
            if not close:
                return ambiguous(candidates, "it has a '%' but the closest trade stats are flat values")
        elif has_number:
            close = [e for e in close if "%" not in e["norm"]] or close
        elif len({"%" in e["norm"] for e in close}) > 1:
            return ambiguous(candidates, "it could be the flat or the percentage stat")
        best_type = min(type_rank.get(e["type"], 99) for e in close)
        close = [e for e in close if type_rank.get(e["type"], 99) == best_type]
        fewest = min(len(e["words"]) for e in close)
        top = [e for e in close if len(e["words"]) == fewest]
        if len({e["text"] for e in top}) == 1:
            return found(top[0], top + [e for e in sorted(candidates, key=rank) if e not in top], False)
        return ambiguous(candidates, "several trade stats match it equally well")

    if len({e["text"] for e in candidates}) == 1 and 2 * len(words) >= len(candidates[0]["words"]):
        # The only stat with these words, and the query is most of it.
        best = sorted(candidates, key=rank)[0]
        return found(best, sorted(candidates, key=rank), False)
    return ambiguous(candidates, "it is only part of longer trade stats")


def resolve_category(category: str, filters_data: list[dict[str, Any]]) -> str | None:
    """Map 'Two Hand Sword', '2h sword' or 'weapon.twosword' to a trade category option."""
    def key(text: str) -> str:
        # 'Two-Handed Sword', 'two hand sword' and 'twohandedsword' all compare equal.
        return re.sub(r"[^a-z0-9.]", "", text.lower()).replace("handed", "hand")

    wanted = key(category or "")
    if not wanted:
        return None
    options: dict[str, str] = {}
    for group in filters_data or []:
        for flt in group.get("filters", []):
            if flt.get("id") != "category":
                continue
            for opt in (flt.get("option") or {}).get("options", []):
                if opt.get("id"):
                    options[key(opt["id"])] = opt["id"]
                    options[key(str(opt.get("text", "")))] = opt["id"]
    # An alias only counts when its target is a real category in the live data,
    # so a stale alias never produces a silently broken filter.
    official = set(options.values())
    for alias, cat in CATEGORY_ALIASES.items():
        if cat in official:
            options.setdefault(key(alias), cat)
    for candidate in (wanted, wanted.rstrip("s")):
        if candidate in options:
            return options[candidate]
    return None


def resolve_item_name(name: str, items_data: list[dict[str, Any]]) -> dict[str, Any]:
    """Look up a unique name ('Greentusk') or base type ('Corroded Blade') in trade item data."""
    wanted = (name or "").strip().lower()
    uniques: list[dict[str, Any]] = []
    bases: list[str] = []
    for group in items_data or []:
        for entry in group.get("entries", []):
            if entry.get("name") and entry["name"].lower() == wanted:
                uniques.append({"name": entry["name"], "type": entry.get("type", "")})
            elif not entry.get("name") and str(entry.get("type", "")).lower() == wanted:
                bases.append(entry["type"])
    if uniques:
        return {"kind": "unique", "name": uniques[0]["name"], "types": [u["type"] for u in uniques]}
    if bases:
        return {"kind": "base", "type": bases[0]}
    return {"kind": "unknown"}


def pick_default_league(leagues_data: list[dict[str, Any]]) -> str:
    """Current softcore trade league (e.g. 'Conquerors of Wraeclast'), else Standard."""
    for league in leagues_data or []:
        lid = str(league.get("id", ""))
        if league.get("realm", "poe2") != "poe2":
            continue
        low = lid.lower()
        if lid in {"Standard", "Hardcore"} or low.startswith("hc ") or "hardcore" in low or "ssf" in low:
            continue
        return lid
    return "Standard"


def cached_league() -> str:
    """The current league from trade data already on this computer, '' if there is none. Never fetches."""
    entry = _data_cache.get("leagues") or _read_disk_cache(DATA_CACHE_PATH)[0].get("leagues")
    league = pick_default_league(entry[1]) if entry else "Standard"
    return "" if league == "Standard" else league


def _num(value: Any) -> Any:
    """Keep URLs tidy: 12.0 -> 12."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _range(min_value: Any = None, max_value: Any = None) -> dict[str, Any] | None:
    value = {}
    if min_value is not None:
        value["min"] = _num(min_value)
    if max_value is not None:
        value["max"] = _num(max_value)
    return value or None


def _has_non_ascii_letter(text: str) -> bool:
    return any(ord(ch) > 127 and ch.isalpha() for ch in text)


def build_trade_query(spec: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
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
    warnings: list[str] = []
    unresolved: list[str] = []
    translations: list[dict[str, str]] = []

    def reject(label: str, value: Any, why: str) -> None:
        shown = repr(value)
        warnings.append(f"{label} {shown} ignored: {why}.")
        unresolved.append(f"{label}: {shown}")

    if not isinstance(spec, dict):
        reject("spec", spec, "expected an object of filters")
        spec = {}
    if not isinstance(data, dict):
        data = {}

    def text_field(key: str) -> str:
        """A name-like filter as stripped text; anything that is not text is rejected."""
        value = spec.get(key)
        if value is None or value == "":
            return ""
        if not isinstance(value, str):
            reject(key, value, "expected text")
            return ""
        return value.strip()

    def number(value: Any, label: str) -> Any:
        """A finite number (numeric strings are accepted), else None plus an `unresolved` entry."""
        if value is None:
            return None
        parsed: Any = None
        if isinstance(value, bool):
            pass
        elif isinstance(value, (int, float)):
            parsed = value
        elif isinstance(value, str):
            try:
                parsed = float(value.strip().replace(",", "."))
            except ValueError:
                pass
        if parsed is None or not math.isfinite(parsed):
            reject(label, value, "expected a finite number")
            return None
        return _num(parsed)

    def amount(key: str, why: str = "this filter cannot be negative") -> Any:
        """A numeric filter of the spec that is never below zero (mod values may be: see `number`)."""
        parsed = number(spec.get(key), key)
        if parsed is not None and parsed < 0:
            reject(key, spec.get(key), why)
            return None
        return parsed

    def find_item(name: str) -> dict[str, Any]:
        found = resolve_item_name(name, data.get("items", []))
        if found["kind"] == "unknown":
            english = translate_game_name(name, "item")
            if english:
                found = resolve_item_name(english, data.get("items", []))
                if found["kind"] != "unknown":
                    translations.append({"from": name, "to": english})
        return found

    status = spec.get("status")
    query: dict[str, Any] = {
        "status": {"option": status if isinstance(status, str) and status in STATUS_OPTIONS else "available"},
        "stats": [{"type": "and", "filters": [], "disabled": False}],
        "filters": {},
    }
    filters = query["filters"]

    def put(group: str, key: str, value: Any) -> None:
        filters.setdefault(group, {"filters": {}, "disabled": False})["filters"][key] = value

    leagues_data = [lg for lg in data.get("leagues") or [] if isinstance(lg, dict)]
    default_league = pick_default_league(leagues_data)
    league = text_field("league") or default_league
    valid_leagues = {str(lg["id"]) for lg in leagues_data if lg.get("id")}
    # 'standard' is the league 'Standard': the site's ids are case-sensitive, people are not.
    league = {lid.lower(): lid for lid in sorted(valid_leagues)}.get(league.lower(), league)
    if valid_leagues and league not in valid_leagues:
        # build_trade_search_link gives no link for this; other callers must know.
        warnings.append(f"League '{league}' is not an active trade league; valid: {sorted(valid_leagues)}.")
        unresolved.append(f"league: {league}")
    elif not valid_leagues and text_field("league"):
        # No league list to check against: the link is built as asked (the site shows its own error).
        warnings.append(f"League '{league}' could not be checked: the trade league list is not available.")
        unresolved.append(f"league: {league}")

    item_name = text_field("item_name")
    base_type = text_field("base_type")
    base_used = False
    if item_name:
        found = find_item(item_name)
        if found["kind"] == "unique":
            base_used = True
            query["name"] = found["name"]
            base = (translate_game_name(base_type, "item") or base_type).lower() if base_type else ""
            by_lower = {t.lower(): t for t in found["types"]}
            if base and base in by_lower:
                query["type"] = by_lower[base]
            else:
                if base:
                    warnings.append(
                        f"'{found['name']}' does not exist on base '{base_type}'; bases: {found['types']}."
                    )
                query["type"] = found["types"][0]
                if len(found["types"]) > 1:
                    warnings.append(
                        f"'{found['name']}' exists on several bases {found['types']}; using '{query['type']}'. "
                        "Pass base_type to pick another."
                    )
            if spec.get("rarity") and str(spec["rarity"]).lower() != "unique":
                # A unique name with any other rarity can never match a listing.
                warnings.append(
                    f"'{found['name']}' is a unique; rarity '{spec['rarity']}' was replaced with 'unique'."
                )
            spec = {**spec, "rarity": "unique"}
        elif found["kind"] == "base":
            query["type"] = found["type"]
            if base_type and base_type.lower() != found["type"].lower():
                warnings.append(f"item_name '{item_name}' is itself a base type; base_type '{base_type}' ignored.")
                unresolved.append(f"base_type: {base_type}")
            base_used = True
        else:
            warnings.append(f"Item '{item_name}' was not found in trade item data; ignored.")
            unresolved.append(f"item_name: {item_name}")
    if base_type and not base_used:
        # Also reached when item_name was unknown: a valid base in the same spec still applies.
        found = find_item(base_type)
        if found["kind"] == "base":
            query["type"] = found["type"]
        else:
            warnings.append(f"Base type '{base_type}' was not found in trade item data; ignored.")
            unresolved.append(f"base_type: {base_type}")

    category = text_field("category")
    if category:
        cat = resolve_category(category, data.get("filters", []))
        if not cat:
            english = translate_game_name(category, "category")
            cat = resolve_category(english, data.get("filters", [])) if english else None
            if cat:
                translations.append({"from": category, "to": english})
        if cat:
            put("type_filters", "category", {"option": cat})
        else:
            warnings.append(f"Unknown item category '{category}'; ignored.")
            unresolved.append(f"category: {category}")
    if spec.get("rarity"):
        rarity = str(spec["rarity"]).lower()
        if rarity in {"normal", "magic", "rare", "unique", "nonunique"}:
            put("type_filters", "rarity", {"option": rarity})
        else:
            warnings.append(f"Unknown rarity '{spec['rarity']}'; ignored.")
            unresolved.append(f"rarity: {spec['rarity']}")
    min_ilvl = amount("min_item_level")
    if min_ilvl is not None:
        put("type_filters", "ilvl", {"min": min_ilvl})

    for key, trade_key in EQUIPMENT_FILTERS.items():
        rng = _range(amount(f"min_{key}"), amount(f"max_{key}"))
        if rng:
            put("equipment_filters", trade_key, rng)

    max_level = amount("max_level")
    if max_level is not None:
        put("req_filters", "lvl", {"max": max_level})

    corrupted = spec.get("corrupted")
    if corrupted is not None:
        if isinstance(corrupted, str):
            corrupted = corrupted.strip().lower() not in {"", "false", "no", "0"}
        put("misc_filters", "corrupted", {"option": "true" if corrupted else "false"})

    max_price = amount("max_price", "a price cannot be negative")
    if max_price is not None:
        currency = str(spec.get("price_currency") or "exalted").lower()
        currency = CURRENCY_ALIASES.get(currency, currency)
        if currency not in PRICE_CURRENCIES:
            warnings.append(f"Unknown currency '{currency}'; using exalted.")
            unresolved.append(f"price_currency: {currency}")
            currency = "exalted"
        put("trade_filters", "price", {"max": max_price, "option": currency})

    # Mods on a weapon or armour piece can be local ("(Local)" stats on the trade site).
    # What the item is comes from the category, else from the base type (or the unique's base).
    category_opt = (filters.get("type_filters", {}).get("filters", {}).get("category") or {}).get("option", "")
    searched_class = item_class(category_opt, query.get("type"), data.get("items", []))
    stats_data = data.get("stats", [])
    resolved_stats: list[dict[str, Any]] = []
    stat_candidates: list[dict[str, Any]] = []
    # One 'count' group (at least 1 of N) per mod the trade site lists under several IDs.
    either_groups: list[dict[str, Any]] = []
    min_matches = amount("min_matches")
    roll_share = spec.get("roll_share") or 1
    raw_stats = spec.get("stats")
    if raw_stats is None:
        raw_stats = []
    elif isinstance(raw_stats, (str, dict)):
        raw_stats = [raw_stats]
    elif not isinstance(raw_stats, (list, tuple)):
        reject("stats", raw_stats, "expected a list of mod lines")
        raw_stats = []
    for raw in raw_stats:
        if isinstance(raw, str):
            item = {"text": raw}
        elif isinstance(raw, dict):
            item = dict(raw)
        else:
            reject("stat", raw, "expected mod text or an object")
            continue
        raw_text = item.get("text") or item.get("id")
        if raw_text is None or raw_text == "":
            continue
        if not isinstance(raw_text, str):
            reject("stat", raw_text, "expected mod text")
            continue
        text = raw_text.strip()
        if not text:
            continue
        stat_type = item.get("type")
        if stat_type is not None and not isinstance(stat_type, str):
            warnings.append(f"Stat type {stat_type!r} for '{text}' is not text; ignored.")
            stat_type = None
        by_id = is_stat_id(text)
        # '+30 to maximum Life (implicit)': the suffix is the stat type, not part of the mod.
        lookup, suffix_type = (text, None) if by_id else split_mod_suffix(text)
        stat_type = stat_type or suffix_type

        def resolve(mod_text: str) -> dict[str, Any]:
            return resolve_stat(mod_text, stats_data, stat_type, item_class=searched_class)

        hit = resolve(lookup)
        english = None
        if not by_id and ("error" in hit or not hit["exact"]):
            # A line from the Turkish client: translate it with the game's text, then resolve that.
            english = translate_game_mod(lookup)
            if english:
                translated_hit = resolve(english)
                if "error" not in translated_hit or (translated_hit.get("candidates") and "error" in hit):
                    hit = translated_hit
                else:
                    english = None
        if "error" not in hit and not hit["exact"] and not english and _has_non_ascii_letter(lookup):
            # Not English and not in the game's text table: a word-overlap guess would be wrong.
            hit = {"error": f"'{text}' is not English mod text and has no known translation."}
        if "error" in hit:
            # Also every loose match that is not unambiguous: a guessed mod would be a different search.
            warnings.append(hit["error"])
            unresolved.append(f"stat: {text}")
            if hit.get("candidates"):
                stat_candidates.append({
                    "requested": text,
                    **({"translated": english} if english else {}),
                    "candidates": hit["candidates"],
                })
                shown = "; ".join(f"'{c['text']}' ({c['id']})" for c in hit["candidates"])
                warnings.append(f"Candidates for '{text}': {shown}.")
            continue
        min_value = number(item.get("min"), f"stat min ({text})")
        max_value = number(item.get("max"), f"stat max ({text})")
        if min_value is None and "max" not in item:
            # '+85 to maximum Life' means "at least 85". A stat ID carries no value:
            # its digits are an identifier, so only text after the ID is read.
            # The value sits where the matched stat has its '#', not at the first number of the
            # line: 'Every 3 seconds, ... Recover 20% of maximum Life' means 20.
            if by_id:
                min_value = first_number(text.partition(" ")[2])
            else:
                min_value = first_number(english or lookup, hit["text"])
        if roll_share != 1 and min_value is not None and min_value > 0:
            min_value = _num(round(min_value * roll_share, 1))
        value = _range(min_value, max_value)
        ids = hit.get("ids") or [hit["id"]]
        members = [{"id": sid, "disabled": False, **({"value": value} if value else {})} for sid in ids]
        if len(members) == 1:
            query["stats"][0]["filters"].append(members[0])
        else:
            either_groups.append({"type": "count", "value": {"min": 1}, "filters": members, "disabled": False})
        resolved_stats.append(
            {
                "requested": text,
                **({"translated": english} if english else {}),
                "matched": hit["text"],
                "id": hit["id"],
                "type": hit["type"],
                "exact": hit["exact"],
                **({"value": value} if value else {}),
                **({"alternatives": hit["alternatives"]} if hit["alternatives"] and not hit["exact"] else {}),
                **(
                    {
                        "ids": ids,
                        "same_text_stats": len(ids),
                        "note": (
                            f"The trade site lists {len(ids)} stats with exactly this text; the filter "
                            "matches an item that has any one of them."
                        ),
                    }
                    if len(ids) > 1 else {}
                ),
            }
        )
        if not hit["exact"]:
            warnings.append(
                f"'{text}' is not exact stat text; it was matched to '{hit['text']}' ({hit['id']}), "
                "the only trade stat it can mean. Check that this is the mod that is meant."
            )

    if not query["stats"][0]["filters"]:
        query["stats"] = []
    query["stats"].extend(either_groups)
    if min_matches and len(resolved_stats) > min_matches:
        # One group for all mods: the stats of a mod that the site lists several times count as they are
        members = [member for group in query["stats"] for member in group["filters"]]
        query["stats"] = [{"type": "count", "value": {"min": max(1, int(min_matches))}, "filters": members, "disabled": False}]
    weights: list[dict[str, Any]] = []
    weighted_sum = spec.get("weighted_sum")
    if weighted_sum:
        # An ID the site does not know makes it refuse the whole search
        known = {e.get("id") for group in stats_data for e in group.get("entries") or []}
        room = weighted_sum["max_filters"] - sum(len(group["filters"]) for group in query["stats"])
        weights = [
            {"id": mod["id"], "text": mod["text"], "weight": float(f"{mod['weight']:.3g}")}
            for mod in weighted_sum["mods"] if not known or mod["id"] in known
        ][:max(0, room)]
    if weights:
        # First, because the sort names its group by position
        query["stats"].insert(0, {
            "type": "weight",
            "value": {"min": _num(round(weighted_sum["min"], 1))},
            "filters": [{"id": w["id"], "value": {"weight": _num(w["weight"])}} for w in weights],
        })
        put("misc_filters", "mirrored", {"option": "false"})
    if not filters:
        del query["filters"]

    stale = data.get("stale_data")
    if stale:
        warnings.append(
            "pathofexile.com could not be reached, so this link was built from saved trade data "
            f"about {stale.get('age_hours', '?')} h old; a mod or league added since then may be missing."
        )

    payload = {"query": query, "sort": {"statgroup.0": "desc"} if weights else {"price": "asc"}}
    url = TRADE_SEARCH_URL.format(league=quote(league, safe="")) + "?q=" + quote(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    )
    return {
        "url": url,
        "league": league,
        "query": payload,
        "resolved_stats": resolved_stats,
        **({"weights": weights} if weights else {}),
        "translations": translations,
        "unresolved": unresolved,
        **({"stat_candidates": stat_candidates} if stat_candidates else {}),
        "warnings": warnings,
        **({"stale_data": stale} if stale else {}),
        "note": (
            "Open the URL in a browser; the trade site applies every filter on load. "
            + (
                "Results are sorted by the PoB2-weighted sum (the most helpful items for this build first). "
                "The player must be logged in on the trade site: without a login it refuses a weighted search "
                "as too complex."
                if weights else "Results are sorted by price (cheapest first)."
            )
        ),
    }


async def build_trade_search_link(spec: dict[str, Any]) -> dict[str, Any]:
    """Async entry point used by the CLI tool, the MCP server and the web agent."""
    try:
        data = await load_trade_data()
    except Exception as exc:  # network / Cloudflare problems
        return {"error": f"Could not load official trade data from pathofexile.com: {exc}"}
    return withhold_unknown_league(build_trade_query(spec, data), data)


def withhold_unknown_league(result: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """An error result without a link when the league is not one the trade site lists.

    A link to an unknown league opens the site's own error page. When no league list could be
    read the result is returned as it is (it carries a warning and ``unresolved``).
    """
    leagues = data.get("leagues") if isinstance(data, dict) else None
    valid = sorted(str(lg["id"]) for lg in leagues or [] if isinstance(lg, dict) and lg.get("id"))
    league = result.get("league")
    if not valid or league in valid:
        return result
    return {
        "error": "unknown_league",
        "league": league,
        "valid_leagues": valid,
        "message": (
            f"No trade link was built because '{league}' is not a trade league the site lists. "
            f"Valid leagues: {', '.join(valid)}."
        ),
        "unresolved": result.get("unresolved", []),
        "warnings": result.get("warnings", []),
        **({"stale_data": result["stale_data"]} if result.get("stale_data") else {}),
    }
