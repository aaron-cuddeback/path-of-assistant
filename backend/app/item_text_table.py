"""Translate a Ctrl+C item line by line with the game's own text (data/item_text_<lang>.json).

The table comes from the game files (``scripts/update_item_translations.py``): every mod
template in <lang> and English with the same ``{0}``/``{1}`` placeholders, plus item
classes, base types, unique names and property labels. A line is translated only when it
matches a template exactly; the numbers are carried over untouched. Lines the table does
not know are reported, so the caller can fall back to another translator.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache

from app._item_text_common import (
    CJK_LANGUAGES,
    CJK_RE,
    DATA_DIR,
    DECIMAL_COMMA_RE,
    HANGUL_RE,
    LABEL_LINE_RE,
    MOD_TAGS,
    SECTION_SEP,
    WORD_RE,
    Template,
    as_str_dict,
    as_str_list,
    as_str_pairs,
    lower_same_length,
    lower_str_map,
    normalise_decimal_commas,
    read_json_object_dict,
    split_trailing_tags,
)
from app._item_text_reverse import (
    UI_LANG_TO_TABLE,
    GemLocalizationTable,
    PassiveLocalizationTable,
    ReverseItemTextTable,
    load_gem_table,
    load_passive_table,
    load_reverse_table,
    localize_class_name,
    localize_generated_name,
    localize_item_name,
)

__all__ = [
    "CJK_LANGUAGES",
    "CJK_RE",
    "DATA_DIR",
    "MOD_TAGS",
    "SECTION_SEP",
    "UI_LANG_TO_TABLE",
    "GemLocalizationTable",
    "ItemTextTable",
    "PassiveLocalizationTable",
    "ReverseItemTextTable",
    "TranslatedLine",
    "available_languages",
    "load_gem_table",
    "load_passive_table",
    "load_reverse_table",
    "load_table",
    "localize_class_name",
    "localize_generated_name",
    "localize_item_name",
    "normalise_decimal_commas",
    "split_trailing_tags",
]

# The advanced copy ends a fixed mod with '— Unscalable Value', in the client's language
_UNSCALABLE_RE = re.compile(
    r"\s+[—-]\s+(?:Unscalable Value|Ölçeklenemeyen Değer|Valor fijo|無法變動的值|Valeur fixe|Valor não escalável|スケールできない値|변경이 불가능한 값)\s*$",
    re.IGNORECASE,
)
_TRAILING_PAREN_RE = re.compile(r"(?:\s*[(\uFF08][^()\uFF08\uFF09]+[)\uFF09])+\s*$")
_PAREN_GROUP_RE = re.compile(r"\s*[(\uFF08]([^()\uFF08\uFF09]+)[)\uFF09]")
_UNSCALABLE_ENGLISH = " — Unscalable Value"
# '154 (word)', '6.50% (word)', '60-110 (word)': a tag after a displayed number.
_VALUE_TAG_RE = re.compile(r"^([+-]?\d[\d.,]*(?:-\d[\d.,]*)?%?)\s*[(\uFF08][^()\uFF08\uFF09\d]+[)\uFF09]$")
# Not 'Elemental Damage': its tag names the element
_TAGGED_PROPERTIES = frozenset({
    "Quality",
    "Armour",
    "Evasion Rating",
    "Energy Shield",
    "Runic Ward",
    "Block chance",
    "Spirit",
    "Physical Damage",
    "Fire Damage",
    "Cold Damage",
    "Lightning Damage",
    "Chaos Damage",
    "Critical Hit Chance",
    "Attacks per Second",
    "Reload Time",
})
# English words that can stay in a translated value ('(augmented)', 'Level 28', currencies...)
_ENGLISH_VALUE_WORDS = frozenset({
    "augmented",
    "fire",
    "cold",
    "lightning",
    "chaos",
    "physical",
    "unmet",
    "level",
    "str",
    "dex",
    "int",
})
_RARITIES = frozenset({"Normal", "Magic", "Rare", "Unique"})


@dataclass
class TranslatedLine:
    source: str
    text: str
    known: bool  # ``text`` is the game's own English text
    is_name: bool = False  # a name or base type line of the header
    is_base: bool = False
    is_flavour: bool = False


def _embedded_base_start(low: str, loc: str) -> int | None:
    min_len = 2 if CJK_RE.search(loc) else 4
    if len(loc) < min_len or loc not in low:
        return None
    if HANGUL_RE.search(loc):
        whole = re.search(rf"(?<!\S){re.escape(loc)}(?!\S)", low)
        return whole.start() if whole is not None else None
    return low.index(loc)


def _mark_flavour_text(sections: list[list[TranslatedLine]]) -> None:
    """The last section of a unique with no known line and no number is its flavour text.

    PoB2 ignores it, so it needs no translation. Only that one section is taken: an unknown
    line anywhere else may be a mod and is still reported.
    """
    for lines in reversed(sections[1:]):
        if lines and not any(ln.known or re.search(r"\d", ln.source) for ln in lines):
            for ln in lines:
                ln.is_flavour = True
            return


def _collect_unknown_lines(sections: list[list[TranslatedLine]]) -> list[str]:
    # An unknown name line is fine (rare names are free text), a missing base type is not
    unknown = [ln.source for lines in sections for ln in lines if not (ln.known or ln.is_name or ln.is_flavour)]
    if not any(ln.is_base for ln in sections[0]):
        unknown.append("(no known base type in the item header)")
    return unknown


def _build_english_templates(data: Mapping[str, object], stat_pairs: list[tuple[str, str]]) -> list[Template]:
    english = [Template(en, en) for en in as_str_list(data.get("english_only_stats"))]
    english.extend(Template(en, en) for _src, en in stat_pairs)
    return english


def _normalise_fullwidth_parens(text: str) -> str:
    if "（" in text or "）" in text:
        return re.sub(r"\s*（", " (", text).replace("）", ")")
    return text


class ItemTextTable:
    def __init__(self, data: Mapping[str, object]) -> None:
        raw_lang = data.get("language")
        self.language: str = raw_lang if isinstance(raw_lang, str) else ""
        stat_pairs = as_str_pairs(data.get("stats"))
        self.templates: list[Template] = [Template(src, en) for src, en in stat_pairs]
        self.english: list[Template] = _build_english_templates(data, stat_pairs)
        self.item_classes: dict[str, str] = lower_str_map(data, "item_classes")
        self.base_types: dict[str, str] = lower_str_map(data, "base_types")
        self.words: dict[str, str] = lower_str_map(data, "words")
        self.labels: dict[str, str] = lower_str_map(data, "labels")
        raw_bases = as_str_dict(data.get("base_types"))
        # Longest first, so 'Asker Büyük Miğferi' wins over a shorter base inside it
        self._bases_by_length: list[tuple[str, str]] = sorted(
            ((lower_same_length(k), v) for k, v in raw_bases.items()),
            key=lambda kv: -len(kv[0]),
        )
        self._cjk_labels_by_length: list[tuple[str, str]] = sorted(
            ((k, v) for k, v in self.labels.items() if CJK_RE.search(k) and not HANGUL_RE.search(k)),
            key=lambda kv: -len(kv[0]),
        )

    def _tags_to_english(self, line: str) -> str:
        """Trailing '(word)' tags a client localises ('(aumentado)') become the English ones
        ('(augmented)') the split_trailing_tags lookup and PoB2 expect."""
        m = _TRAILING_PAREN_RE.search(line)
        if not m:
            return line

        def swap(mm: re.Match[str]) -> str:
            hit = self.labels.get(mm.group(1).lower())
            return f" ({hit.lower()})" if hit and hit.lower() in MOD_TAGS else mm.group(0)

        return line[: m.start()].rstrip() + _PAREN_GROUP_RE.sub(swap, m.group(0))

    def mod_line(self, line: str) -> str | None:
        core = _UNSCALABLE_RE.sub("", line)
        ending = _UNSCALABLE_ENGLISH if core != line else ""
        bare = self._tags_to_english(core)
        body, tags = split_trailing_tags(bare)
        for tpl in self.english:
            if tpl.apply(body) is not None:
                return bare + ending  # the client already shows this stat in English
        for tpl in self.templates:
            out = tpl.apply(body)
            if out is not None:
                return out + tags + ending
        return None

    def _match_cjk_label_at(self, word: str, pos: int) -> tuple[str, str] | None:
        for loc, en in self._cjk_labels_by_length:
            if word.startswith(loc, pos):
                return loc, en
        return None

    def _split_cjk_labels(self, word: str) -> str | None:
        pos = 0
        parts: list[str] = []
        while pos < len(word):
            matched = self._match_cjk_label_at(word, pos)
            if matched is None:
                return None
            loc, en = matched
            parts.append(en)
            pos += len(loc)
        return " ".join(parts)

    def _replace_word(self, word: str) -> str | None:
        low = word.lower()
        hit = self.labels.get(low)
        if hit is not None:
            return hit
        if low in _ENGLISH_VALUE_WORDS:
            return word
        # CJK values can pack multiple labels without spaces (e.g. '等級65力量')
        if CJK_RE.search(word) and self._cjk_labels_by_length:
            return self._split_cjk_labels(word)
        return None

    def words_in(self, value: str) -> str | None:
        """'Seviye 28, 52 Çvk' -> 'Level 28, 52 Dex'; None when a word is unknown."""
        unknown = False

        def swap(m: re.Match[str]) -> str:
            nonlocal unknown
            word = m.group(0)
            replaced = self._replace_word(word)
            if replaced is not None:
                return replaced
            unknown = True
            return word

        out = _normalise_fullwidth_parens(WORD_RE.sub(swap, value))
        return None if unknown else out

    def _find_embedded_base(self, line: str) -> tuple[str, bool] | None:
        low = lower_same_length(line)  # positions must agree with line
        for loc, en in self._bases_by_length:  # magic items: affixes around the base name
            start = _embedded_base_start(low, loc)
            if start is not None:
                return line[:start] + en + line[start + len(loc) :], True
        return None

    def header_name(self, line: str) -> tuple[str, bool]:
        """Translate a name line; returns (text, is_base_type)."""
        low = line.lower()
        if low in self.base_types:
            return self.base_types[low], True
        if low in self.words:
            return self.words[low], False
        embedded = self._find_embedded_base(line)
        return embedded if embedded is not None else (line, False)

    def _translate_header_label(self, line: str, label: str, raw_value: str) -> tuple[TranslatedLine, str | None]:
        value = raw_value.strip()
        new_rarity: str | None = None
        if label == "Item Class":
            mapped = self.item_classes.get(value.lower())
        else:
            mapped = self.labels.get(value.lower()) or (value if value in _RARITIES else None)
            new_rarity = mapped or value
        return TranslatedLine(line, f"{label}: {mapped or value}", mapped is not None), new_rarity

    def _translate_property_line(self, line: str, label: str, raw_value: str) -> TranslatedLine:
        # 'Sockets: S S' has the same letters in every language
        value = raw_value if label == "Sockets" else self.words_in(raw_value)
        if value is None and label in _TAGGED_PROPERTIES:
            tagged = _VALUE_TAG_RE.match(raw_value)
            if tagged is not None:
                value = tagged.group(1)
        known = value is not None
        final_value = DECIMAL_COMMA_RE.sub(".", raw_value if value is None else value)
        return TranslatedLine(line, f"{label}: {final_value}".rstrip(), known)

    def _translate_mod_or_label(self, line: str) -> tuple[TranslatedLine, bool]:
        mod = self.mod_line(line)
        mod_seen = mod is not None
        translated = mod if mod is not None else self.labels.get(line.lower())
        return TranslatedLine(line, translated or line, translated is not None), mod_seen

    def _translate_header_line(
        self,
        line: str,
        match: re.Match[str] | None,
        label: str | None,
    ) -> tuple[TranslatedLine, str | None] | None:
        if match and label in ("Item Class", "Rarity"):
            return self._translate_header_label(line, label, match.group(2))
        if not match:
            name, is_base = self.header_name(line)
            return TranslatedLine(line, name, is_base or name != line, is_base=is_base, is_name=True), None
        return None

    def _translate_line(self, line: str, is_header: bool) -> tuple[TranslatedLine, str | None, bool]:
        m = LABEL_LINE_RE.match(line)
        label = self.labels.get(m.group(1).strip().lower()) if m else None
        if is_header:
            header_out = self._translate_header_line(line, m, label)
            if header_out is not None:
                return header_out[0], header_out[1], False
        if m and label:
            return self._translate_property_line(line, label, m.group(2)), None, False
        translated, mod_seen = self._translate_mod_or_label(line)
        return translated, None, mod_seen

    def _translate_section(self, section: str, is_header: bool) -> tuple[list[TranslatedLine], str | None, bool]:
        lines: list[TranslatedLine] = []
        rarity: str | None = None
        mods_seen = False
        for raw in section.split("\n"):
            line = raw.strip()
            if not line:
                continue
            if lines and lines[-1].is_name and HANGUL_RE.search(lines[-1].source):
                # A second name line: the first is a rare/unique name, not a base type
                self._undo_partial_name(lines[-1])
            entry, new_rarity, mod_hit = self._translate_line(line, is_header)
            if new_rarity is not None:
                rarity = new_rarity
            mods_seen = mods_seen or mod_hit
            lines.append(entry)
        return lines, rarity, mods_seen

    def translate_lines(self, text: str) -> list[list[TranslatedLine]]:
        """Every non-empty line of every section, translated where the table knows it."""
        sections: list[list[TranslatedLine]] = []
        rarity = ""
        mods_seen = False
        for idx, section in enumerate(text.replace("\r\n", "\n").split(SECTION_SEP)):
            lines, new_rarity, sec_mods = self._translate_section(section, idx == 0)
            if new_rarity is not None:
                rarity = new_rarity
            mods_seen = mods_seen or sec_mods
            sections.append(lines)
        if rarity == "Unique" and mods_seen:
            _mark_flavour_text(sections)
        return sections

    def _undo_partial_name(self, name: TranslatedLine) -> None:
        low = name.source.lower()
        if low not in self.base_types and low not in self.words:
            name.text, name.known, name.is_base = name.source, False, False

    def translate(self, text: str) -> tuple[str, list[str]]:
        """Return the English item and the lines the table could not translate."""
        sections = self.translate_lines(text)
        unknown = _collect_unknown_lines(sections)
        joined = f"\n{SECTION_SEP}\n".join("\n".join(ln.text for ln in lines) for lines in sections)
        return joined.strip(), unknown

    def _merge_section(self, idx: int, known_lines: list[TranslatedLine], lines: list[str]) -> str:
        if len(known_lines) == len(lines):
            merged = [ln.text if ln.known else other for ln, other in zip(known_lines, lines, strict=True)]
            return "\n".join(merged)
        if idx == 0 and lines and known_lines and known_lines[-1].is_base:
            return "\n".join([*lines[:-1], known_lines[-1].text])
        return "\n".join(lines)

    def correct(self, source: str, translated: str) -> str:
        """Put the lines this table knows into another translator's answer for the same item."""
        ours = self.translate_lines(source)
        theirs = [[ln.strip() for ln in sec.split("\n") if ln.strip()] for sec in translated.split(SECTION_SEP)]
        if len(ours) != len(theirs):
            return translated
        out = [self._merge_section(idx, known_lines, lines) for idx, (known_lines, lines) in enumerate(zip(ours, theirs, strict=True))]
        return f"\n{SECTION_SEP}\n".join(out).strip()


def available_languages() -> list[str]:
    """Languages with a generated game text table (``data/item_text_<language>.json``)."""
    paths = DATA_DIR.glob("item_text_*.json")
    return sorted(path.stem[len("item_text_") :] for path in paths)


@cache
def load_table(language: str = "turkish") -> ItemTextTable | None:
    data = read_json_object_dict(DATA_DIR / f"item_text_{language.lower()}.json")
    return ItemTextTable(data) if data else None
