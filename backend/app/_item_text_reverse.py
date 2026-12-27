"""Reverse localization tables (English PoE 2 game text -> official localized text)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache

from app._item_text_common import (
    DATA_DIR,
    LABEL_LINE_RE,
    Template,
    apply_templates_with_ranges,
    as_str_dict,
    as_str_pairs,
    build_reverse_templates,
    is_obj_dict,
    is_obj_list,
    lookup_with_roman_tier,
    read_json_object_dict,
    split_trailing_tags,
)

UI_LANG_TO_TABLE: dict[str, str] = {
    "tr": "turkish",
    "fr": "french",
    "es": "spanish",
    "pt": "portuguese",
    "ja": "japanese",
    "ko": "korean",
    "zh-tw": "traditional_chinese",
    "de": "german",
    "ru": "russian",
}

_NAME_VARIANT_RE = re.compile(r"<(?:el)?if:(\w+)>\{([^}]*)\}|<else>\{([^}]*)\}")
_STAT_CACHE_LIMIT = 8192


def _insert_reverse_entries(target: dict[str, str], entries: Mapping[str, str]) -> None:
    for local, en in entries.items():
        if local and en:
            target[en.lower()] = local


def _build_reverse_names(data: Mapping[str, object]) -> dict[str, str]:
    # Priority: base_types > item_classes > labels > words
    names: dict[str, str] = {}
    for section in ("words", "labels", "item_classes", "base_types"):
        _insert_reverse_entries(names, as_str_dict(data.get(section)))
    return names


def _build_reverse_labels(data: Mapping[str, object]) -> dict[str, str]:
    labels: dict[str, str] = {}
    _insert_reverse_entries(labels, as_str_dict(data.get("labels")))
    # PoB2 writes "Evasion: 223" where the game client writes "Evasion Rating: 223"
    if "evasion rating" in labels and "evasion" not in labels:
        labels["evasion"] = labels["evasion rating"]
    return labels


class ReverseItemTextTable:
    """Translate English PoE 2 game text (item mods, passive stats, base types, skills, runes)
    into the official localized text from ``data/item_text_<language>.json``."""

    def __init__(self, data: Mapping[str, object]) -> None:
        raw_lang = data.get("language")
        self.language: str = raw_lang if isinstance(raw_lang, str) else ""
        self.templates: list[Template] = build_reverse_templates(as_str_pairs(data.get("stats")))
        self.names: dict[str, str] = _build_reverse_names(data)
        self.labels: dict[str, str] = _build_reverse_labels(data)
        self._stat_cache: dict[str, str] = {}

    def localize_exact_name(self, name: str) -> str | None:
        """Official unique, base, item class, rune or gem name (including Roman tiers), without comma splitting."""
        clean = (name or "").strip()
        if not clean:
            return None
        return lookup_with_roman_tier(clean, self.names)

    def _localize_name_suffix(self, clean: str) -> str | None:
        if ", " not in clean:
            return None
        head, tail = clean.rsplit(", ", 1)
        tail_hit = self.names.get(tail.strip().lower())
        return f"{head}, {tail_hit}" if tail_hit else None

    def _lookup_name_or_suffix(self, clean: str) -> str | None:
        return self.localize_exact_name(clean) or self._localize_name_suffix(clean)

    def localize_name(self, name: str) -> str:
        clean = (name or "").strip()
        if not clean:
            return name
        return self._lookup_name_or_suffix(clean) or name

    def _localize_label_value(self, val: str) -> str:
        return self.localize_stat(val) if any(ch.isalpha() for ch in val) else val

    def _localize_label_line(self, body: str) -> str | None:
        lm = LABEL_LINE_RE.match(body)
        if not lm:
            return None
        lbl_local = self.labels.get(lm.group(1).strip().lower())
        if not lbl_local:
            return None
        return f"{lbl_local}: {self._localize_label_value(lm.group(2))}"

    def _resolve_stat_body(self, body: str) -> str | None:
        return self._localize_label_line(body) or apply_templates_with_ranges(self.templates, body)

    def _resolve_and_cache_stat(self, clean: str, line: str) -> str:
        body, tags = split_trailing_tags(clean)
        result = self._resolve_stat_body(body.strip())
        final = (result + tags) if result else line
        if len(self._stat_cache) < _STAT_CACHE_LIMIT:
            self._stat_cache[clean] = final
        return final

    def localize_stat(self, line: str) -> str:
        clean = (line or "").strip()
        if not clean:
            return line
        cached = self._stat_cache.get(clean)
        return cached if cached is not None else self._resolve_and_cache_stat(clean, line)


@cache
def load_reverse_table(ui_lang: str) -> ReverseItemTextTable | None:
    table_name = UI_LANG_TO_TABLE.get((ui_lang or "").strip().lower())
    if not table_name:
        return None
    data = read_json_object_dict(DATA_DIR / f"item_text_{table_name}.json")
    return ReverseItemTextTable(data) if data else None


class _FallbackLocalizationTable:
    """Shared name/stat cache and fallback resolution for passive and gem tables."""

    def __init__(
        self,
        names: dict[str, str],
        stats: Sequence[Sequence[str]],
        fallback: ReverseItemTextTable | None,
    ) -> None:
        self.names = names
        self.names_lower: dict[str, str] = {k.lower(): v for k, v in names.items()}
        self.templates: list[Template] = build_reverse_templates(stats)
        self.fallback = fallback
        self._stat_cache: dict[str, str] = {}

    def _resolve_stat(self, clean: str) -> str | None:
        result = apply_templates_with_ranges(self.templates, clean)
        if result is None and self.fallback is not None:
            return self.fallback.localize_stat(clean)
        return result

    def _resolve_and_cache_stat(self, clean: str, line: str) -> str:
        final = self._resolve_stat(clean) or line
        if len(self._stat_cache) < _STAT_CACHE_LIMIT:
            self._stat_cache[clean] = final
        return final

    def localize_stat(self, line: str) -> str:
        clean = (line or "").strip()
        if not clean:
            return line
        cached = self._stat_cache.get(clean)
        return cached if cached is not None else self._resolve_and_cache_stat(clean, line)


class PassiveLocalizationTable(_FallbackLocalizationTable):
    """Official PoE 2 localized passive node names and passive stat templates."""

    def localize_name(self, name: str) -> str | None:
        if not name:
            return None
        return self.names.get(name) or self.names_lower.get(name.lower())


class GemLocalizationTable(_FallbackLocalizationTable):
    """Official PoE 2 localized gem names, descriptions (ActiveSkills + GemEffects), and skill/gem stat templates."""

    def __init__(
        self,
        names: dict[str, str],
        descriptions: dict[str, str],
        stats: Sequence[Sequence[str]],
        fallback: ReverseItemTextTable | None,
    ) -> None:
        super().__init__(names, stats, fallback)
        self.descriptions = descriptions
        self.descriptions_lower: dict[str, str] = {k.strip().lower(): v for k, v in descriptions.items()}

    def localize_exact_name(self, name: str) -> str | None:
        """Official gem name (including Roman tiers) from gem_text.json without falling back to comma splitting."""
        clean = (name or "").strip()
        if not clean:
            return None
        return lookup_with_roman_tier(clean, self.names, self.names_lower)

    def _fallback_name(self, clean: str) -> str | None:
        if self.fallback is None:
            return None
        fb = self.fallback.localize_name(clean)
        return fb if fb and fb != clean else None

    def localize_name(self, name: str) -> str | None:
        clean = (name or "").strip()
        if not clean:
            return None
        return self.localize_exact_name(clean) or self._fallback_name(clean)

    def _lookup_description(self, clean: str) -> str | None:
        return self.descriptions.get(clean) or self.descriptions_lower.get(clean.lower())

    def localize_description(self, desc: str) -> str:
        clean = (desc or "").strip()
        if not clean:
            return desc
        return self._lookup_description(clean) or desc


@cache
def _load_passive_text_file() -> dict[str, object]:
    return read_json_object_dict(DATA_DIR / "passive_text.json")


@cache
def _load_gem_text_file() -> dict[str, object]:
    return read_json_object_dict(DATA_DIR / "gem_text.json")


def _string_keyed_dict(value: object) -> dict[str, object]:
    if not is_obj_dict(value):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str)}


def _normalise_non_en_lang(ui_lang: str) -> str | None:
    code = (ui_lang or "").strip()
    if not code or code.lower() == "en":
        return None
    return code


def _lookup_lang_entry(raw: Mapping[str, object], code: str) -> dict[str, object]:
    candidate = raw.get(code)
    if candidate is None:
        candidate = raw.get(code.lower())
    return _string_keyed_dict(candidate)


def _entry_for_lang(
    loader: Callable[[], dict[str, object]],
    ui_lang: str,
) -> tuple[dict[str, object], ReverseItemTextTable | None] | None:
    code = _normalise_non_en_lang(ui_lang)
    if code is None:
        return None
    entry = _lookup_lang_entry(loader(), code)
    fallback = load_reverse_table(code)
    if not entry and fallback is None:
        return None
    return entry, fallback


def _entry_stats(entry: Mapping[str, object]) -> list[list[str]]:
    return [[a, b] for a, b in as_str_pairs(entry.get("stats"))]


@cache
def load_passive_table(ui_lang: str) -> PassiveLocalizationTable | None:
    loaded = _entry_for_lang(_load_passive_text_file, ui_lang)
    if loaded is None:
        return None
    entry, fallback = loaded
    return PassiveLocalizationTable(
        names=as_str_dict(entry.get("names")),
        stats=_entry_stats(entry),
        fallback=fallback,
    )


@cache
def load_gem_table(ui_lang: str) -> GemLocalizationTable | None:
    loaded = _entry_for_lang(_load_gem_text_file, ui_lang)
    if loaded is None:
        return None
    entry, fallback = loaded
    return GemLocalizationTable(
        names=as_str_dict(entry.get("names")),
        descriptions=as_str_dict(entry.get("descriptions")),
        stats=_entry_stats(entry),
        fallback=fallback,
    )


@cache
def _load_class_text_file() -> dict[str, dict[str, str]]:
    raw = read_json_object_dict(DATA_DIR / "class_text.json")
    return {lang: as_str_dict(entries) for lang, entries in raw.items()}


def localize_class_name(ui_lang: str, name: str) -> str | None:
    """Official name of a character class or ascendancy, None when it is not one or is the same."""
    return _load_class_text_file().get((ui_lang or "").strip(), {}).get((name or "").strip())


@dataclass(frozen=True, slots=True)
class _NameTable:
    first: dict[str, str]
    second: dict[str, tuple[str, str]]
    bases: dict[str, tuple[str, str]]
    prefixes: dict[str, str]
    suffixes: dict[str, str]
    formats: dict[str, str]


def _pair_strings(first: object, second: object) -> tuple[str, str] | None:
    if isinstance(first, str) and isinstance(second, str):
        return (first, second)
    return None


def _as_pair_tuple(val: object) -> tuple[str, str] | None:
    if not is_obj_list(val) or len(val) < 2:
        return None
    return _pair_strings(val[0], val[1])


def _put_name_pair(out: dict[str, tuple[str, str]], key: object, val: object) -> None:
    if not isinstance(key, str):
        return
    pair = _as_pair_tuple(val)
    if pair is not None:
        out[key] = pair


def _as_name_pairs(value: object) -> dict[str, tuple[str, str]]:
    if not is_obj_dict(value):
        return {}
    out: dict[str, tuple[str, str]] = {}
    for k, v in value.items():
        _put_name_pair(out, k, v)
    return out


def _parse_name_table(value: object) -> _NameTable | None:
    if not is_obj_dict(value):
        return None
    raw = {k: v for k, v in value.items() if isinstance(k, str)}
    return _NameTable(
        first=as_str_dict(raw.get("first")),
        second=_as_name_pairs(raw.get("second")),
        bases=_as_name_pairs(raw.get("bases")),
        prefixes=as_str_dict(raw.get("prefixes")),
        suffixes=as_str_dict(raw.get("suffixes")),
        formats=as_str_dict(raw.get("formats")),
    )


@cache
def _load_name_text_file() -> dict[str, _NameTable]:
    raw = read_json_object_dict(DATA_DIR / "name_text.json")
    tables: dict[str, _NameTable] = {}
    for lang, entry in raw.items():
        parsed = _parse_name_table(entry)
        if parsed is not None:
            tables[lang] = parsed
    return tables


def _normalise_variant_form(form: str) -> str:
    if form and len(form) != 1:
        return form
    return f"{form or 'M'}S"


def _usable_variant(variants: Mapping[str, str], key: str) -> str | None:
    choice = variants.get(key)
    if choice is not None and choice != "NONEXISTENT":
        return choice
    return None


def _pick_variant(variants: Mapping[str, str], form: str) -> str:
    full = _normalise_variant_form(form)
    for key in (full, "else", f"M{full[-1]}", "MS"):
        choice = _usable_variant(variants, key)
        if choice is not None:
            return choice
    return ""


def _parse_variants(text: str) -> dict[str, str]:
    variants: dict[str, str] = {}
    for m in _NAME_VARIANT_RE.finditer(text):
        key = m[1] or "else"
        variants[key] = m[2] if m[1] else m[3]
    return variants


def _name_variant(text: str, form: str) -> str:
    """The variant of '<if:MS>{Sonniger}<elif:FS>{Sonnige}' for a grammatical form ('M', 'FS', 'MP', ...)."""
    variants = _parse_variants(text)
    if not variants:
        return text
    return _pick_variant(variants, form)


def _join_name_parts(formats: Mapping[str, str], fmt: str, parts: Sequence[str]) -> str | None:
    template = formats.get(fmt)
    if template is None or not all(part.strip() for part in parts):
        return None
    return " ".join(template.format(*parts).split())


def _match_rare_name(table: _NameTable, words: Sequence[str]) -> str | None:
    for i in range(1, len(words)):
        first = table.first.get(" ".join(words[:i]))
        second = table.second.get(" ".join(words[i:]))
        if first and second:
            parts = (_name_variant(first, second[1]), _name_variant(second[0], second[1]))
            return _join_name_parts(table.formats, "rare", parts)
    return None


@dataclass(frozen=True, slots=True)
class _MagicMatch:
    base: tuple[str, str]
    prefix: str | None
    suffix: str | None


def _resolve_affix(table_map: Mapping[str, str], raw: str) -> tuple[bool, str | None]:
    if not raw:
        return True, None
    hit = table_map.get(raw)
    return (hit is not None), hit


def _match_magic_at(
    table: _NameTable, words: Sequence[str], start: int, size: int
) -> _MagicMatch | None:
    base = table.bases.get(" ".join(words[start : start + size]))
    if not base:
        return None
    ok_pre, prefix = _resolve_affix(table.prefixes, " ".join(words[:start]))
    ok_suf, suffix = _resolve_affix(table.suffixes, " ".join(words[start + size :]))
    return _MagicMatch(base=base, prefix=prefix, suffix=suffix) if (ok_pre and ok_suf) else None


def _find_magic_match(table: _NameTable, words: Sequence[str], size: int) -> _MagicMatch | None:
    for start in range(len(words) - size + 1):
        match = _match_magic_at(table, words, start, size)
        if match is not None:
            return match
    return None


def _base_variant_text(match: _MagicMatch) -> str:
    text, form = match.base
    use_possessive = bool(match.suffix) and "<if:possessive>" in text
    return _name_variant(text, "possessive" if use_possessive else form)


def _magic_format_key(match: _MagicMatch) -> str:
    if match.prefix and match.suffix:
        return "both"
    return "prefix" if match.prefix else "suffix"


def _format_magic_match(table: _NameTable, match: _MagicMatch) -> str | None:
    form = match.base[1]
    form_text = _base_variant_text(match)
    affixes = [_name_variant(part, form) for part in (match.prefix, match.suffix) if part]
    return _join_name_parts(table.formats, _magic_format_key(match), [form_text, *affixes])


def _match_magic_name(table: _NameTable, words: Sequence[str]) -> str | None:
    for size in range(len(words) - 1, 0, -1):
        match = _find_magic_match(table, words, size)
        if match is not None:
            return _format_magic_match(table, match)
    return None


def _lookup_name_table(ui_lang: str) -> _NameTable | None:
    return _load_name_text_file().get((ui_lang or "").strip())


def _valid_name_words(name: str) -> list[str] | None:
    words = (name or "").split()
    if len(words) < 2 or len(words) > 12:
        return None
    return words


def localize_generated_name(ui_lang: str, name: str) -> str | None:
    """A rare ('Honour Brow') or magic ('Sunny Topaz Charm of the Continuous') item name, put together
    from the game's own words and name formats. None when any part of it is not in the game's tables."""
    table = _lookup_name_table(ui_lang)
    words = _valid_name_words(name)
    if table is None or words is None:
        return None
    return _match_rare_name(table, words) or _match_magic_name(table, words)


def _format_rare_with_base(ui_lang: str, head: str, tail: str) -> str | None:
    table = _lookup_name_table(ui_lang)
    base = table.bases.get(tail) if table is not None else None
    rare = localize_generated_name(ui_lang, head)
    return f"{rare}, {_name_variant(*base)}" if base and rare else None


def localize_item_name(ui_lang: str, name: str) -> str | None:
    """`localize_generated_name`, also for 'Rapture Nails, Shortbow' (rare name and base type)."""
    head, comma, tail = (name or "").rpartition(", ")
    if not comma:
        return localize_generated_name(ui_lang, name)
    return _format_rare_with_base(ui_lang, head, tail)
