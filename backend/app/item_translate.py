"""Translate a non-English PoE 2 Ctrl+C item into the English text Path of Building 2 reads.

PoB2 parses items with English patterns only, so a copy from a Turkish (or any
non-English) client gives it nothing to work with. The game's own text table
(``app.item_text_table``) translates it first, instantly. Only an item with lines
the table does not know goes to the configured CLI, once, and the lines the table does
know replace the CLI's wording. Every translation is used only when it passes
deterministic checks:

* the English text has the Ctrl+C structure (``Item Class:``, ``Rarity:``, the
  same number of ``--------`` sections),
* every number of the original appears in the translation exactly as often, and
* a weapon's base type reproduces the damage the item itself shows (``verify_weapon_base``).

Every result says where the text came from (``source``: ``game data`` or ``ai cli``) and
carries a ``note`` when the base type had to be corrected, so neither is silent.

Callers also get PoB2's list of mod lines it could not read, so a line the
translation got wrong shows up instead of being silently ignored.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import NotRequired, TypedDict, TypeGuard

from app.item_text_table import normalise_decimal_commas

logger = logging.getLogger(__name__)

CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "item_translations.json"
CACHE_MAX_ENTRIES = 500
TRANSLATE_TIMEOUT_S = 90
SECTION_SEP = "--------"

_ENGLISH_HEADERS = ("Item Class:", "Rarity:")
# "{ Prefix Modifier "Studded" (Tier: 7) — Armour }" lines from the advanced copy (Ctrl+Alt+C)
_ADVANCED_HEADER_RE = re.compile(r"^\s*\{.*\}\s*$")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
_FENCE_RE = re.compile(r"^```[a-zA-Z]*\s*$")
_ROLL_RANGE_RE = re.compile(r"\(\d+(?:\.\d+)?-\d+(?:\.\d+)?\)")
_PHYS_RANGE_RE = re.compile(r"\s*(\d+)\s*-\s*(\d+)")
_HEADER_COLON_SPLIT_RE = re.compile(r"[:：]")

_cache_lock = threading.Lock()
_cache: dict[str, str] | None = None

Runner = Callable[[str, int], Awaitable[str | None]]


class TranslationResult(TypedDict):
    ok: bool
    text: str
    source: NotRequired[str]
    note: NotRequired[str]
    cached: NotRequired[bool]
    error: NotRequired[str]
    unknown: NotRequired[list[str]]
    cli_can_help: NotRequired[bool]


@dataclass(frozen=True, slots=True)
class _WeaponSnapshot:
    phys: tuple[int, int]
    aps: float | None
    base: str | None
    quality: float
    lines: list[str]


def _is_obj_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _to_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def is_english_item(text: str) -> bool:
    """True when the copy comes from an English client (PoB2 can read it as is)."""
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if line:
            return line.startswith(_ENGLISH_HEADERS)
    return False


def strip_advanced_headers(text: str) -> str:
    """Drop the advanced-copy tier lines: PoB2 does not need them and they only add translation risk."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    return "\n".join(ln for ln in lines if not _ADVANCED_HEADER_RE.match(ln)).strip()


def item_numbers(text: str) -> Counter[str]:
    """Every number in the text, decimal commas normalised ('1,50' == '1.50')."""
    out: Counter[str] = Counter()
    for raw in _NUMBER_RE.findall(text or ""):
        value = raw.replace(",", ".")
        if "." in value:
            value = value.rstrip("0").rstrip(".")
        out[value] += 1
    return out


def build_prompt(item_text: str) -> str:
    return (
        "Translate this Path of Exile 2 item, copied with Ctrl+C from a non-English game client, "
        "into the exact English text the English client would copy. The result is parsed by "
        "Path of Building 2, so wording matters.\n"
        "Rules:\n"
        "- Use the official English names: item classes, base types, unique names and the exact "
        "official English modifier wording (e.g. '+52 to Armour', '17% increased Armour', "
        "'+7% to Lightning Resistance', 'Adds 3 to 7 Physical Damage').\n"
        "- Keep every line, its order and every '--------' separator. Translate headers like "
        "'Item Class:', 'Rarity:', 'Requires:', 'Item Level:', 'Quality:'.\n"
        "- Copy every number exactly; do not add, drop, round or reorder numbers. Keep value ranges "
        "such as '(28-56)' right after the number they belong to.\n"
        "- Do not use any tools. Reply with the translated item text only: no explanation, no code fence.\n\n"
        f"{item_text}"
    )


def clean_reply(reply: str) -> str:
    """Strip code fences or chatter around the item the CLI sent back."""
    lines = [ln.rstrip() for ln in (reply or "").replace("\r\n", "\n").split("\n")]
    lines = [ln for ln in lines if not _FENCE_RE.match(ln.strip())]
    start = next((i for i, ln in enumerate(lines) if ln.strip().startswith(_ENGLISH_HEADERS)), None)
    if start is None:
        return ""
    return "\n".join(lines[start:]).strip()


def _number_diff_detail(want: Counter[str], got: Counter[str]) -> str:
    missing = sorted((want - got).elements())
    extra = sorted((got - want).elements())
    detail: list[str] = []
    if missing:
        detail.append(f"missing {', '.join(missing)}")
    if extra:
        detail.append(f"added {', '.join(extra)}")
    return "; ".join(detail)


def validate_translation(source: str, translated: str) -> list[str]:
    """Reasons to reject a translation; empty when it is safe to give PoB2."""
    if not translated or not is_english_item(translated):
        return ["the reply is not an English Ctrl+C item"]
    problems: list[str] = []
    if "Rarity:" not in translated:
        problems.append("the 'Rarity:' line is missing")
    if source.count(SECTION_SEP) != translated.count(SECTION_SEP):
        problems.append("the '--------' sections do not match")
    want, got = item_numbers(source), item_numbers(translated)
    if want != got:
        problems.append(f"the numbers changed ({_number_diff_detail(want, got)})")
    return problems


def _parse_phys_range(raw: object) -> tuple[int, int] | None:
    m = _PHYS_RANGE_RE.match(str(raw or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def _displayed_weapon(text: str) -> tuple[tuple[int, int] | None, float | None, str | None, float]:
    """Physical range, attacks per second, base type and quality shown on an English weapon copy."""
    from app.item_parser import parse_single_item

    parsed: object = parse_single_item(text)
    if not _is_obj_dict(parsed):
        return None, None, None, 0.0
    raw_props = parsed.get("properties")
    props = raw_props if _is_obj_dict(raw_props) else {}
    phys = _parse_phys_range(props.get("physical_damage"))
    raw_aps = _to_float(props.get("attacks_per_second"))
    aps = raw_aps if raw_aps else None
    raw_base = parsed.get("base_type")
    base = raw_base if isinstance(raw_base, str) else None
    quality = _to_float(parsed.get("quality")) or 0.0
    return phys, aps, base, quality


def _extract_weapon_base_types(raw_bases: object) -> dict[str, str]:
    if not _is_obj_dict(raw_bases):
        return {}
    types: dict[str, str] = {}
    for name, info in raw_bases.items():
        if not isinstance(name, str):
            continue
        raw_type = info.get("type") if _is_obj_dict(info) else None
        types[name] = raw_type if isinstance(raw_type, str) else ""
    return types


def _base_fits(base: str, snapshot: _WeaponSnapshot) -> bool:
    from app.weapon_dps import weapon_dps_from_base

    calc: object = weapon_dps_from_base(base, snapshot.lines, snapshot.quality)
    if not _is_obj_dict(calc):
        return False
    pmin = _to_float(calc.get("physical_min"))
    pmax = _to_float(calc.get("physical_max"))
    if pmin is None or pmax is None:
        return False
    if abs(pmin - snapshot.phys[0]) > 1 or abs(pmax - snapshot.phys[1]) > 1:
        return False
    if snapshot.aps is None:
        return True
    calc_aps = _to_float(calc.get("attacks_per_second"))
    return calc_aps is not None and abs(calc_aps - snapshot.aps) <= 0.011


def _known_base_in(name: str, bases: Mapping[str, str]) -> str | None:
    """The weapon base in a header line: 'Heavy Gemini Bow of Skill' -> 'Gemini Bow'.

    Magic items have one name line with the base between the affixes. The longest match wins, so
    'Runeforged Warden Bow' is not taken for 'Warden Bow'.
    """
    if name in bases:
        return name
    found = [base for base in bases if re.search(rf"(?<!\w){re.escape(base)}(?!\w)", name)]
    return max(found, key=len, default=None)


def _find_fitting_bases(bases: Mapping[str, str], wanted_type: str | None, snapshot: _WeaponSnapshot) -> list[str]:
    candidates = [name for name, wtype in bases.items() if wanted_type is None or wtype == wanted_type]
    return list(filter(partial(_base_fits, snapshot=snapshot), candidates))


def _resolve_weapon_mismatch(
    text: str,
    base: str | None,
    bases: Mapping[str, str],
    fits: list[str],
) -> tuple[str, str | None, str | None]:
    if len(fits) == 1 and base and base in text:
        fixed = fits[0]
        note = f"Base type changed from '{base}' to '{fixed}' to match the damage the item shows."
        return text.replace(base, fixed, 1), note, None
    if base and base not in bases and not fits:
        return text, None, None  # a base we have no data for: leave it to PoB2
    return text, None, f"the base type '{base}' does not match the damage the item shows"


def _build_weapon_snapshot(text: str, bases: Mapping[str, str]) -> _WeaponSnapshot | None:
    phys, aps, raw_base, quality = _displayed_weapon(text)
    if not phys:
        return None
    base = _known_base_in(raw_base or "", bases) or raw_base
    # '5(4-6)' -> '5': advanced-copy roll ranges are not part of the mod value
    lines = [_ROLL_RANGE_RE.sub("", ln) for ln in text.split("\n")]
    return _WeaponSnapshot(phys=phys, aps=aps, base=base, quality=quality, lines=lines)


def verify_weapon_base(text: str) -> tuple[str, str | None, str | None]:
    """Check a translated weapon's base type against the damage the item itself displays."""
    from app.weapon_dps import load_weapon_bases

    bases = _extract_weapon_base_types(load_weapon_bases())
    if not bases:
        return text, None, None
    snapshot = _build_weapon_snapshot(text, bases)
    if snapshot is None:
        return text, None, None
    base = snapshot.base
    if base and base in bases and _base_fits(base, snapshot):
        return text, None, None
    wanted_type = bases.get(base or "") or None
    fits = _find_fitting_bases(bases, wanted_type, snapshot)
    return _resolve_weapon_mismatch(text, base, bases, fits)


def _known_line_count(source: str, language: str) -> int:
    """Lines the game text table of ``language`` recognises in this item copy."""
    from app.item_text_table import load_table

    table = load_table(language)
    if table is None:
        return -1
    return sum(1 for sec in table.translate_lines(source) for ln in sec if ln.known)


def _candidate_languages(source: str) -> list[str]:
    from app.item_text_table import CJK_LANGUAGES, CJK_RE, available_languages

    has_cjk = bool(CJK_RE.search(source))
    languages = available_languages()
    return [lang for lang in languages if (lang in CJK_LANGUAGES) == has_cjk]


def _extract_header_labels(source: str) -> list[str]:
    header_lines = [ln.strip() for ln in source.split(SECTION_SEP, 1)[0].split("\n") if ln.strip()][:2]
    return [
        _HEADER_COLON_SPLIT_RE.split(ln, maxsplit=1)[0].strip().lower()
        for ln in header_lines
        if ":" in ln or "：" in ln
    ]


def _header_matching_languages(languages: list[str], header_labels: list[str]) -> list[str]:
    from app.item_text_table import load_table

    loaded = tuple(zip(languages, map(load_table, languages), strict=True))
    return [
        lang
        for lang, table in loaded
        if table is not None and any(table.labels.get(lbl) in ("Item Class", "Rarity") for lbl in header_labels)
    ]


def _best_language_by_lines(source: str, candidates: list[str]) -> str | None:
    counts = tuple(map(partial(_known_line_count, source), candidates))
    best: str | None = None
    best_known = 0
    for language, known in zip(candidates, counts, strict=True):
        if known > best_known:
            best, best_known = language, known
    return best


def detect_language(item_text: str) -> str | None:
    """Client language of a non-English Ctrl+C copy.

    Checks localized ``Item Class`` / ``Rarity`` header labels in O(1) first; falls back to the
    table that knows the most lines when the header is missing or shared. Ties keep the first
    language alphabetically, so the result is stable. None when no table recognises the copy.
    """
    source = strip_advanced_headers(item_text)
    if not source or is_english_item(source):
        return None
    languages = _candidate_languages(source)
    if not languages:
        return None
    header_labels = _extract_header_labels(source)
    candidates = languages
    if header_labels:
        header_matches = _header_matching_languages(languages, header_labels)
        if len(header_matches) == 1:
            return header_matches[0]
        if header_matches:
            candidates = header_matches
    return _best_language_by_lines(source, candidates)


def _with_known_lines(source: str, translated: str, language: str | None) -> str:
    """The AI CLI's answer with every line the game text table knows taken from the table."""
    if not language:
        return translated
    from app.item_text_table import load_table

    table = load_table(language)
    return table.correct(source, translated) if table is not None else translated


def _cache_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_cache() -> dict[str, str]:
    global _cache
    if _cache is None:
        try:
            data: object = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _cache = {}
        else:
            if _is_obj_dict(data):
                _cache = {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}
            else:
                _cache = {}
    return _cache


def _cache_get(key: str) -> str | None:
    with _cache_lock:
        return _load_cache().get(key)


def _note_key(key: str) -> str:
    return f"note:{key}"


def _cache_put(key: str, value: str, note: str | None = None) -> None:
    with _cache_lock:
        cache = _load_cache()
        cache[key] = value
        if note:
            cache[_note_key(key)] = note  # a corrected base type stays visible on a cache hit
        else:
            cache.pop(_note_key(key), None)
        while len(cache) > CACHE_MAX_ENTRIES:
            cache.pop(next(iter(cache)))
        try:
            CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            logger.info("Could not save item translation cache: %s", exc)


def _ok_result(text: str, source: str, note: str | None = None) -> TranslationResult:
    result: TranslationResult = {"ok": True, "text": text, "source": source}
    if note:
        result["note"] = note
    return result


def _failure_result(error: str, unknown: list[str] | None = None, cli_can_help: bool = True) -> TranslationResult:
    return {
        "ok": False,
        "text": "",
        "unknown": unknown if unknown is not None else [],
        "error": error,
        "cli_can_help": cli_can_help,
    }


def _verify_offline_candidate(
    source: str,
    translated: str,
    base_types: Mapping[str, str],
) -> tuple[str, str | None, list[str], bool]:
    problems = validate_translation(source, translated)
    if problems:
        return translated, None, problems, True
    checked, note, base_problem = verify_weapon_base(translated)
    if not base_problem:
        return checked, note, [], True
    header = source.split(SECTION_SEP, 1)[0].split("\n")
    # The table knows this exact base name, so a second translator has nothing to correct
    cli_can_help = not any(ln.strip().lower() in base_types for ln in header)
    return checked, note, [base_problem], cli_can_help


def translate_item_offline(item_text: str, language: str | None = None) -> TranslationResult:
    """Translate with the game's own text table (instant, no LLM)."""
    from app.item_text_table import load_table

    source = strip_advanced_headers(item_text)
    if is_english_item(source):
        return _ok_result(source, "english")
    resolved_lang = language or detect_language(source)
    table = load_table(resolved_lang) if resolved_lang else None
    if table is None:
        return _failure_result("No game text table knows this item.")
    translated, unknown = table.translate(source)
    if unknown:
        return _failure_result(f"{len(unknown)} line(s) not in the game text table.", unknown=unknown)
    checked, note, problems, cli_can_help = _verify_offline_candidate(source, translated, table.base_types)
    if problems:
        return _failure_result("; ".join(problems), cli_can_help=cli_can_help)
    return _ok_result(checked, "game data", note=note)


def english_text_for_metrics(item_text: str, language: str | None = None) -> str | None:
    """English text to read an item's life / resistance mods from, without starting the AI CLI."""
    from app.item_text_table import load_table

    source = strip_advanced_headers(item_text)
    if not source or is_english_item(source):
        return None
    resolved_lang = language or detect_language(source)
    table = load_table(resolved_lang) if resolved_lang else None
    partial: str | None = None
    if table is not None:
        partial, unknown = table.translate(source)
        if not unknown:
            return partial
    hit = _cache_get(_cache_key(source))
    return _with_known_lines(source, hit, resolved_lang) if hit else partial


def _lookup_cached_translation(source: str, language: str | None) -> tuple[str, TranslationResult | None]:
    key = _cache_key(source)
    hit = _cache_get(key)
    if not hit:
        return key, None
    repaired = _with_known_lines(source, hit, language)  # also repairs answers cached before this check
    note = _cache_get(_note_key(key))
    result: TranslationResult = {"ok": True, "text": repaired, "cached": True, "source": "ai cli"}
    if note:
        result["note"] = note
    return key, result


def _verify_cli_reply(source: str, reply: str, language: str | None) -> tuple[str, str | None, list[str]]:
    translated = normalise_decimal_commas(clean_reply(reply))
    problems = validate_translation(source, translated)
    if problems:
        return translated, None, problems
    corrected = _with_known_lines(source, translated, language)
    checked, note, base_problem = verify_weapon_base(corrected)
    return checked, note, ([base_problem] if base_problem else [])


async def _resolve_runner(runner: Runner | None) -> Runner:
    if runner is not None:
        return runner
    from app.agent import run_cli_oneshot

    return run_cli_oneshot


def _from_offline_result(offline: TranslationResult) -> TranslationResult | None:
    if offline.get("ok"):
        note = offline.get("note")
        result: TranslationResult = {"ok": True, "text": offline["text"], "cached": False, "source": "game data"}
        if note:
            result["note"] = note
        return result
    if offline.get("cli_can_help") is False:
        return {"ok": False, "text": "", "error": f"Translation failed the checks: {offline.get('error')}."}
    return None


def _finish_cli_translation(
    source: str,
    reply: str,
    language: str | None,
    key: str,
) -> TranslationResult:
    translated, note, problems = _verify_cli_reply(source, reply, language)
    if problems:
        logger.info("Rejected item translation: %s", "; ".join(problems))
        return {"ok": False, "text": "", "error": "Translation failed the checks: " + "; ".join(problems) + "."}
    if note:
        logger.info("Item translation: %s", note)
    _cache_put(key, translated, note)
    result: TranslationResult = {"ok": True, "text": translated, "cached": False, "source": "ai cli"}
    if note:
        result["note"] = note
    return result


async def translate_item_to_english(item_text: str, runner: Runner | None = None) -> TranslationResult:
    """Return ``{"ok": True, "text": <English item>, "cached": bool, "source": ...}`` or ``{"ok": False, "error": ...}``."""
    source = strip_advanced_headers(item_text)
    if not source:
        return {"ok": False, "text": "", "error": "Empty item text."}
    if is_english_item(source):
        return {"ok": True, "text": source, "cached": False, "source": "english"}

    language = detect_language(source)
    offline_outcome = _from_offline_result(translate_item_offline(source, language))
    if offline_outcome is not None:
        return offline_outcome

    key, cached = _lookup_cached_translation(source, language)
    if cached is not None:
        return cached

    active_runner = await _resolve_runner(runner)
    reply = await active_runner(build_prompt(source), TRANSLATE_TIMEOUT_S)
    if not reply:
        return {"ok": False, "text": "", "error": "The AI CLI did not answer the translation request."}
    return _finish_cli_translation(source, reply, language, key)
