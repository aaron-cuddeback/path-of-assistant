"""Pure stat normalization, number extraction, and official stat ID resolution."""

from __future__ import annotations

import re
from collections import Counter

from app.tools._trade_types import (
    Number,
    StatBrief,
    StatEntry,
    StatSearchCtx,
    clean_num,
    is_obj_list,
    to_dict_list,
)

STAT_TYPES: tuple[str, ...] = (
    "explicit",
    "implicit",
    "pseudo",
    "fractured",
    "crafted",
    "enchant",
    "augment",
    "desecrated",
    "sanctum",
    "skill",
)
# Rune and soul core mods: the group id and the stat IDs say 'rune' ('rune.stat_...'), the site labels
# the group "Augment" and types its entries 'augment'. Both names mean the same stats here.
STAT_TYPE_ALIASES: dict[str, str] = {
    "rune": "augment",
    "runes": "augment",
    "augments": "augment",
    "soul core": "augment",
}
_STAT_ID_PREFIXES: tuple[str, ...] = (*STAT_TYPES, "rune")
_TYPE_RANK: dict[str, int] = {t: i for i, t in enumerate(STAT_TYPES)}
_WEAPON_ARMOUR_CLASSES: frozenset[str] = frozenset({"weapon", "armour"})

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

# Words are compared folded (see _fold_word): 'adds' is 'add'.
_FILLER_WORDS: frozenset[str] = frozenset({"to", "of", "increased", "maximum", "total", "add", "all", "rating", "local"})
# 'maximum' is grammar in '# to maximum Life' but the point of '#% to Maximum Fire Resistance'.
_CAP_WORDS: frozenset[str] = frozenset({"resistance", "block"})
# Never implied: '#% less Movement Speed' is not what 'movement speed' means.
_DIRECTION_WORDS: frozenset[str] = frozenset({"increased", "reduced", "more", "less"})
_ABBREVIATIONS: dict[str, str] = {
    "res": "resistance",
    "resist": "resistance",
    "resists": "resistance",
    "ms": "movement speed",
    "movespeed": "movement speed",
    "crit": "critical",
    "es": "energy shield",
    "hp": "life",
    "str": "strength",
    "dex": "dexterity",
    "int": "intelligence",
    "phys": "physical",
    "ele": "elemental",
    "dmg": "damage",
    "max": "maximum",
    "inc": "increased",
    "proj": "projectile",
    "atk": "attack",
    "acc": "accuracy",
    "regen": "regeneration",
    "aoe": "area of effect",
}
MAX_CANDIDATES = 6
_LOOSE_TYPES: frozenset[str] = frozenset({"explicit", "pseudo"})

# (the stats list last indexed, its entries): holding the list keeps the identity check valid.
_entries_cache: tuple[object, list[StatEntry]] | None = None


def _plain_numbers(text: str) -> str:
    """'10(8-12)' -> '10' (the rolled value) and a bare '(5-8)' -> '5' (its lower bound)."""
    return _BARE_RANGE_RE.sub(r"\1", _ROLLED_RANGE_RE.sub("", text))


def normalize_mod_text(text: str) -> str:
    """Turn '+85 to maximum Life' / '# to maximum Life' into one comparable template."""
    t = _plain_numbers(text or "").strip().lower()
    t = _NUMBER_RE.sub("#", t)
    t = t.replace("+#", "#").replace("-#", "#")
    t = t.replace("+", "")
    t = _SPACES_RE.sub(" ", t)
    return t.strip(" .")


def _extract_slot_values(plain: str) -> list[float]:
    values: list[float] = []
    for match in _NUMBER_RE.finditer(plain):
        first = _FIRST_NUMBER_RE.search(plain, match.start(), match.end())
        if first:
            values.append(float(first.group()))
    return values


def _drop_literal_numbers(values: list[float], literals: list[str]) -> list[float]:
    to_drop: Counter[float] = Counter()
    for literal in literals:
        number = _FIRST_NUMBER_RE.search(literal)
        if number:
            to_drop[float(number.group())] += 1
    kept: list[float] = []
    for val in values:
        if to_drop[val] > 0:
            to_drop[val] -= 1
        else:
            kept.append(val)
    return kept


def _pick_template_values(plain: str, template: str) -> list[float] | None:
    values = _extract_slot_values(plain)
    slots = _SLOT_RE.findall(template)
    holes = [i for i, slot in enumerate(slots) if slot == "#"]
    if not holes:
        return None
    literals = [slot for slot in slots if slot != "#"]
    if len(values) == len(slots):
        return [values[i] for i in holes]
    if not literals:
        return values
    return _drop_literal_numbers(values, literals)


def first_number(text: str, template: str | None = None) -> Number | None:
    """Minimum value implied by mod text; 'Adds 10 to 20 ...' uses the average (how trade compares it)."""
    plain = _plain_numbers(text or "")
    picked: list[float] | None
    if template is None:
        picked = [float(n) for n in _FIRST_NUMBER_RE.findall(plain)]
        average = "# to #" in normalize_mod_text(plain)
    else:
        picked = _pick_template_values(plain, template)
        average = "# to #" in normalize_mod_text(template)
    if not picked:
        return None
    value = (picked[0] + picked[1]) / 2 if len(picked) >= 2 and average else picked[0]
    return clean_num(round(value, 2))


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


def _fold_word(word: str) -> str:
    """'resistances' -> 'resistance', so singular and plural compare equal ('less' stays)."""
    is_plural = len(word) > 3 and word.endswith("s") and not word.endswith("ss")
    return word[:-1] if is_plural else word


def _stat_words(norm: str) -> frozenset[str]:
    return frozenset(_fold_word(m.group(0)) for m in _WORD_RE.finditer(norm))


def _query_words(norm: str) -> frozenset[str]:
    words: list[str] = []
    for match in _WORD_RE.finditer(norm):
        word = match.group(0)
        words.extend(_ABBREVIATIONS.get(word, word).split())
    return frozenset(_fold_word(w) for w in words)


def _build_stat_entry(raw_entry: dict[str, object], group_id: str) -> StatEntry:
    raw_id = str(raw_entry["id"])
    raw_text = str(raw_entry["text"])
    raw_type = str(raw_entry.get("type") or group_id)
    norm = normalize_mod_text(raw_text)
    words = _stat_words(norm)
    filler = _FILLER_WORDS - {"maximum"} if words & _CAP_WORDS else _FILLER_WORDS
    return {
        "id": raw_id,
        "text": raw_text,
        "type": canonical_stat_type(raw_type) or "",
        "norm": norm,
        "words": words,
        "filler": filler,
    }


def _stat_entries(stats_data: object) -> list[StatEntry]:
    global _entries_cache
    if _entries_cache is not None and _entries_cache[0] is stats_data:
        return _entries_cache[1]
    entries: list[StatEntry] = []
    for group in to_dict_list(stats_data):
        group_id = str(group.get("id", ""))
        for entry in to_dict_list(group.get("entries")):
            entries.append(_build_stat_entry(entry, group_id))
    if is_obj_list(stats_data):
        _entries_cache = (stats_data, entries)
    return entries


def _stat_rank(entry: StatEntry) -> tuple[int, int]:
    return (_TYPE_RANK.get(entry["type"], 99), len(entry["norm"]))


def _stat_wording(norm: str) -> str:
    stripped = _SPACES_RE.sub(" ", norm.replace("#", " ").replace("%", " ")).strip()
    return f"{stripped} {norm.count('%')}"


def _stat_brief(entry: StatEntry) -> StatBrief:
    return {"id": entry["id"], "text": entry["text"], "type": entry["type"]}


def _entry_key(entry: StatEntry) -> tuple[str, str, str]:
    return (entry["id"], entry["text"], entry["type"])


def _format_found(best: StatEntry, pool: list[StatEntry], exact: bool) -> dict[str, object]:
    same = [e for e in pool if e["text"] == best["text"] and e["type"] == best["type"]]
    same_keys = frozenset(_entry_key(e) for e in same)
    others = [e for e in pool if _entry_key(e) not in same_keys]
    return {
        "id": best["id"],
        "ids": list(dict.fromkeys(e["id"] for e in same)),
        "text": best["text"],
        "type": best["type"],
        "exact": exact,
        "alternatives": [_stat_brief(e) for e in others[:4]],
    }


def _resolve_by_id(text: str, entries: list[StatEntry]) -> dict[str, object]:
    sid = text.split()[0]
    for entry in entries:
        if entry["id"] == sid:
            return {
                "id": sid,
                "ids": [sid],
                "text": entry["text"],
                "type": entry["type"],
                "exact": True,
                "alternatives": [],
            }
    return {"error": f"Unknown stat ID '{sid}'."}


def _resolve_exact(query: str, entries: list[StatEntry]) -> dict[str, object] | None:
    exact = sorted((e for e in entries if e["norm"] == query), key=_stat_rank)
    if not exact:
        target = _stat_wording(query)
        exact = sorted((e for e in entries if _stat_wording(e["norm"]) == target), key=_stat_rank)
    if exact:
        return _format_found(exact[0], exact, True)
    return None


def _extras(entry: StatEntry, words: frozenset[str]) -> int:
    return len(entry["words"] - words - entry["filler"])


def _has_pct_mismatch(entry: StatEntry, ctx: StatSearchCtx) -> bool:
    if not (ctx.percent or ctx.has_number):
        return False
    return ("%" in entry["norm"]) != ctx.percent


def _shortlist(pool: list[StatEntry], ctx: StatSearchCtx) -> list[StatBrief]:
    def sort_key(e: StatEntry) -> tuple[int, bool, int, int, str]:
        return (_extras(e, ctx.words), _has_pct_mismatch(e, ctx), _TYPE_RANK.get(e["type"], 99), len(e["words"]), e["text"])

    ordered = sorted(pool, key=sort_key)
    seen: dict[str, StatBrief] = {}
    for entry in ordered:
        seen.setdefault(entry["text"], _stat_brief(entry))
    return list(seen.values())[:MAX_CANDIDATES]


def _ambiguous(pool: list[StatEntry], ctx: StatSearchCtx, why: str) -> dict[str, object]:
    return {
        "error": (
            f"'{ctx.raw_text}' was left out of the search: {why}. Repeat it with the exact text (or id) "
            "of the candidate that is meant."
        ),
        "ambiguous": True,
        "candidates": _shortlist(pool, ctx),
    }


def _no_candidate_result(
    entries: list[StatEntry],
    pool: list[StatEntry],
    ctx: StatSearchCtx,
) -> dict[str, object]:
    elsewhere = [e for e in entries if ctx.words <= e["words"]]
    if elsewhere:
        return _ambiguous(elsewhere, ctx, "only stats of another type (give the type or exact text) match it")
    loose = ctx.words - _DIRECTION_WORDS
    near = [e for e in pool if loose <= e["words"]] if loose and loose != ctx.words else []
    if near:
        return _ambiguous(near, ctx, "no trade stat has exactly these words")
    return {"error": f"No trade stat matches '{ctx.raw_text}'."}


def _has_both_pct_and_flat(entries: list[StatEntry]) -> bool:
    has_pct = False
    has_flat = False
    for entry in entries:
        if "%" in entry["norm"]:
            has_pct = True
        else:
            has_flat = True
        if has_pct and has_flat:
            return True
    return False


def _narrow_close_by_pct(close: list[StatEntry], ctx: StatSearchCtx) -> tuple[list[StatEntry], str]:
    if ctx.percent:
        pct_only = [e for e in close if "%" in e["norm"]]
        if not pct_only:
            return [], "it has a '%' but the closest trade stats are flat values"
        return pct_only, ""
    if ctx.has_number:
        flat_only = [e for e in close if "%" not in e["norm"]]
        return flat_only or close, ""
    if _has_both_pct_and_flat(close):
        return [], "it could be the flat or the percentage stat"
    return close, ""


def _top_close_entries(narrowed: list[StatEntry]) -> list[StatEntry]:
    best_type = min(_TYPE_RANK.get(e["type"], 99) for e in narrowed)
    same_type = [e for e in narrowed if _TYPE_RANK.get(e["type"], 99) == best_type]
    fewest = min(len(e["words"]) for e in same_type)
    return [e for e in same_type if len(e["words"]) == fewest]


def _remaining_after_top(candidates: list[StatEntry], top: list[StatEntry]) -> list[StatEntry]:
    top_keys = frozenset(_entry_key(e) for e in top)
    return [e for e in sorted(candidates, key=_stat_rank) if _entry_key(e) not in top_keys]


def _resolve_close(
    close: list[StatEntry],
    candidates: list[StatEntry],
    ctx: StatSearchCtx,
) -> dict[str, object]:
    narrowed, reason = _narrow_close_by_pct(close, ctx)
    if not narrowed:
        return _ambiguous(candidates, ctx, reason)
    top = _top_close_entries(narrowed)
    if len({e["text"] for e in top}) != 1:
        return _ambiguous(candidates, ctx, "several trade stats match it equally well")
    return _format_found(top[0], top + _remaining_after_top(candidates, top), False)


def _is_unique_majority_match(candidates: list[StatEntry], words: frozenset[str]) -> bool:
    if len({e["text"] for e in candidates}) != 1:
        return False
    return 2 * len(words) >= len(candidates[0]["words"])


def _resolve_loose(
    entries: list[StatEntry],
    wanted_type: str | None,
    ctx: StatSearchCtx,
) -> dict[str, object]:
    pool = entries if wanted_type else [e for e in entries if e["type"] in _LOOSE_TYPES]
    candidates = [e for e in pool if ctx.words <= e["words"]]
    if not candidates:
        return _no_candidate_result(entries, pool, ctx)
    close = [e for e in candidates if not _extras(e, ctx.words)]
    if close:
        return _resolve_close(close, candidates, ctx)
    if _is_unique_majority_match(candidates, ctx.words):
        ordered = sorted(candidates, key=_stat_rank)
        return _format_found(ordered[0], ordered, False)
    return _ambiguous(candidates, ctx, "it is only part of longer trade stats")


def _resolve_stat_core(text: str, stats_data: object, stat_type: str | None = None) -> dict[str, object]:
    all_entries = _stat_entries(stats_data)
    if is_stat_id(text):
        return _resolve_by_id(text, all_entries)
    query = normalize_mod_text(text)
    wanted_type = canonical_stat_type(stat_type)
    entries = [e for e in all_entries if e["type"] == wanted_type] if wanted_type else all_entries
    exact = _resolve_exact(query, entries)
    if exact is not None:
        return exact
    words = _query_words(query)
    if not words:
        return {"error": f"Could not understand stat text '{text}'."}
    ctx = StatSearchCtx(query=query, words=words, has_number="#" in query, percent="%" in query, raw_text=text)
    return _resolve_loose(entries, wanted_type, ctx)


def _should_skip_local_twin(hit: dict[str, object], target_class: str | None, prefer_local: bool) -> bool:
    hit_text = str(hit.get("text", ""))
    if "error" in hit or hit_text.endswith("(Local)"):
        return True
    if not prefer_local and target_class not in _WEAPON_ARMOUR_CLASSES:
        return True
    if target_class in _WEAPON_ARMOUR_CLASSES:
        twin_class = "armour" if _ARMOUR_LOCAL_RE.search(hit_text) else "weapon"
        return twin_class != target_class
    return False


def _find_local_twins(stats_data: object, twin: str, hit_type: object) -> list[StatEntry]:
    return [e for e in _stat_entries(stats_data) if e["text"] == twin and e["type"] == hit_type]


def _apply_local_twin(
    hit: dict[str, object],
    stats_data: object,
    target_class: str | None,
    prefer_local: bool,
) -> dict[str, object]:
    if _should_skip_local_twin(hit, target_class, prefer_local):
        return hit
    twin = f"{hit.get('text', '')} (Local)"
    twins = _find_local_twins(stats_data, twin, hit.get("type"))
    if not twins:
        return hit
    return {**hit, "id": twins[0]["id"], "ids": list(dict.fromkeys(e["id"] for e in twins)), "text": twin}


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
    """
    hit = _resolve_stat_core(text, stats_data, stat_type)
    return _apply_local_twin(hit, stats_data, item_class, prefer_local)
