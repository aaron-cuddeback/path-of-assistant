"""Translate a Ctrl+C item line by line with the game's own text (data/item_text_<lang>.json).

The table comes from the game files (``scripts/update_item_translations.py``): every mod
template in <lang> and English with the same ``{0}``/``{1}`` placeholders, plus item
classes, base types, unique names and property labels. A line is translated only when it
matches a template exactly; the numbers are carried over untouched. Lines the table does
not know are reported, so the caller can fall back to another translator.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SECTION_SEP = "--------"

# A displayed value: sign, number, and the optional advanced-copy roll range '52(28-56)'
_VALUE = r"[+-]?\d+(?:\.\d+)?(?:\(\d+(?:\.\d+)?-\d+(?:\.\d+)?\))?"
_PLACEHOLDER_RE = re.compile(r"\{(\d*)(?::([^}]*))?\}")
_LABEL_LINE_RE = re.compile(r"^([^:：]+)[:：]\s*(.*)$")
_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7a3]")
# Korean is the one CJK language that puts spaces between words, so its labels and base types are
# matched as whole words, never cut out of a longer one
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
CJK_LANGUAGES = frozenset({"traditional_chinese", "simplified_chinese", "chinese", "japanese", "korean"})
# Tags the client appends to a mod line. They are printed in English on the Turkish client too
# (like '(augmented)' on the property lines), so only these English spellings are recognised.
MOD_TAGS = ("implicit", "rune", "enchant", "fractured", "desecrated", "crafted", "augmented")
_TRAILING_TAGS_RE = re.compile(r"((?:\s*\((?:%s)\))+)\s*$" % "|".join(MOD_TAGS), re.IGNORECASE)
# The advanced copy ends a fixed mod with '— Unscalable Value', in the client's language
# (Spanish: '— Valor fijo', Traditional Chinese: '— 無法變動的值', French: '— Valeur fixe',
# Portuguese: '— Valor não escalável', Japanese: '— スケールできない値', Korean: '— 변경이 불가능한 값')
_UNSCALABLE_RE = re.compile(
    r"\s+[—-]\s+(?:Unscalable Value|Ölçeklenemeyen Değer|Valor fijo|無法變動的值|Valeur fixe|Valor não escalável|スケールできない値|변경이 불가능한 값)\s*$",
    re.IGNORECASE,
)
_TRAILING_PAREN_RE = re.compile(r"(?:\s*[(\uFF08][^()\uFF08\uFF09]+[)\uFF09])+\s*$")
_UNSCALABLE_ENGLISH = " — Unscalable Value"
# '154 (word)', '6.50% (word)', '60-110 (word)': a tag after a displayed number. The game files do not
# say how each client spells '(augmented)', so an unknown word there is dropped, not a reason to fail.
_VALUE_TAG_RE = re.compile(r"^([+-]?\d[\d.,]*(?:-\d[\d.,]*)?%?)\s*[(\uFF08][^()\uFF08\uFF09\d]+[)\uFF09]$")
# Not 'Elemental Damage': its tag names the element
_TAGGED_PROPERTIES = frozenset({
    "Quality", "Armour", "Evasion Rating", "Energy Shield", "Runic Ward", "Block chance", "Spirit",
    "Physical Damage", "Fire Damage", "Cold Damage", "Lightning Damage", "Chaos Damage",
    "Critical Hit Chance", "Attacks per Second", "Reload Time",
})
# 'Attacks per Second: 1,29': a decimal comma has one or two digits after it, a thousands separator three
_DECIMAL_COMMA_RE = re.compile(r"(?<=\d),(?=\d{1,2}(?!\d))")


def split_trailing_tags(line: str) -> tuple[str, str]:
    """'12% increased Attack Speed (rune)' -> ('12% increased Attack Speed', ' (rune)')."""
    m = _TRAILING_TAGS_RE.search(line)
    if not m or not line[:m.start()].strip():
        return line, ""
    return line[:m.start()], m.group(1).rstrip()


def normalise_decimal_commas(text: str) -> str:
    """Turn the decimal comma of a property value into a point ('1,29' -> '1.29').

    Only ``Label: value`` lines are touched, so numbers inside mod lines stay exactly as copied,
    and a comma followed by three digits ('1,234') is left alone as a thousands separator.
    """
    out: list[str] = []
    for line in text.split("\n"):
        m = _LABEL_LINE_RE.match(line.strip())
        if m and "," in m.group(2):
            sep_char = ":" if ":" in line else "："
            head, sep, value = line.partition(sep_char)
            line = head + sep + _DECIMAL_COMMA_RE.sub(".", value)
        out.append(line)
    return "\n".join(out)


def _lower_same_length(text: str) -> str:
    """Lower case with every character at its old index ('İ'.lower() is two characters)."""
    return text.replace("İ", "i").lower()


class _Template:
    __slots__ = ("source", "_regex", "needle", "target")

    def __init__(self, source: str, target: str):
        self.source = source
        self.target = target
        self._regex: re.Pattern[str] | None = None
        chunks = _PLACEHOLDER_RE.split(source)[::3]  # literal text between placeholders
        self.needle = max(chunks, key=len).strip().lower()

    @property
    def regex(self) -> re.Pattern[str]:
        # Compiled on first use: only templates whose text shows up in an item ever get compiled
        if self._regex is None:
            self._regex = self._compile(self.source)
        return self._regex

    @staticmethod
    def _compile(source: str) -> re.Pattern[str]:
        parts: list[str] = []
        seen: set[int] = set()
        pos = 0
        auto = 0
        for m in _PLACEHOLDER_RE.finditer(source):
            parts.append(re.escape(source[pos:m.start()]))
            idx = int(m.group(1)) if m.group(1) else auto
            auto += 1
            if idx in seen:
                parts.append(f"(?P=p{idx})")
            else:
                parts.append(f"(?P<p{idx}>{_VALUE})")
                seen.add(idx)
            pos = m.end()
        parts.append(re.escape(source[pos:]))
        return re.compile("^" + "".join(parts) + "$", re.IGNORECASE)

    def apply(self, line: str) -> str | None:
        if self.needle and self.needle not in line.lower():
            return None
        m = self.regex.match(line)
        if not m:
            return None
        values = m.groupdict()
        auto = 0

        def fill(pm: re.Match) -> str:
            nonlocal auto
            idx = int(pm.group(1)) if pm.group(1) else auto
            auto += 1
            value = values.get(f"p{idx}")
            if value is None:
                raise KeyError(idx)
            if (pm.group(2) or "").startswith("+") and value[:1] not in "+-":
                value = "+" + value
            return value

        try:
            return _PLACEHOLDER_RE.sub(fill, self.target)
        except KeyError:
            return None


@dataclass
class TranslatedLine:
    source: str
    text: str
    known: bool  # ``text`` is the game's own English text
    is_name: bool = False  # a name or base type line of the header
    is_base: bool = False
    is_flavour: bool = False


class ItemTextTable:
    def __init__(self, data: dict[str, Any]):
        self.language = data.get("language", "")
        self.templates = [_Template(src, en) for src, en in data.get("stats", [])]
        self.english = [_Template(en, en) for en in data.get("english_only_stats", [])]
        self.english += [_Template(en, en) for _src, en in data.get("stats", [])]
        self.item_classes: dict[str, str] = {k.lower(): v for k, v in data.get("item_classes", {}).items()}
        self.base_types: dict[str, str] = {k.lower(): v for k, v in data.get("base_types", {}).items()}
        self.words: dict[str, str] = {k.lower(): v for k, v in data.get("words", {}).items()}
        self.labels: dict[str, str] = {k.lower(): v for k, v in data.get("labels", {}).items()}
        # Longest first, so 'Asker Büyük Miğferi' wins over a shorter base inside it
        self._bases_by_length = sorted(
            ((_lower_same_length(k), v) for k, v in data.get("base_types", {}).items()), key=lambda kv: -len(kv[0])
        )
        self._cjk_labels_by_length = sorted(
            ((k, v) for k, v in self.labels.items() if _CJK_RE.search(k) and not _HANGUL_RE.search(k)), key=lambda kv: -len(kv[0])
        )

    # -- pieces ---------------------------------------------------------------------------
    def _tags_to_english(self, line: str) -> str:
        """Trailing '(word)' tags a client localises ('(aumentado)') become the English ones
        ('(augmented)') the split_trailing_tags lookup and PoB2 expect. English spellings pass
        through (they are no label), and roll ranges like '5(4-6)' match no label word."""
        m = _TRAILING_PAREN_RE.search(line)
        if not m:
            return line

        def swap(mm: re.Match) -> str:
            word = mm.group(1).lower()
            hit = self.labels.get(word)
            return f" ({hit.lower()})" if hit and hit.lower() in MOD_TAGS else mm.group(0)

        head = line[: m.start()].rstrip()
        tail = re.sub(r"\s*[(\uFF08]([^()\uFF08\uFF09]+)[)\uFF09]", swap, m.group(0))
        return head + tail

    def mod_line(self, line: str) -> str | None:
        # Templates match a whole line, so a trailing '(implicit)' / '(rune)' tag is set aside
        # for the lookup and put back on the translated line.
        # The '— Unscalable Value' ending is handled the same way; PoB2 reads the English one.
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

    def words_in(self, value: str) -> str | None:
        """'Seviye 28, 52 Çvk' -> 'Level 28, 52 Dex'; None when a word is unknown."""
        unknown = False

        def swap(m: re.Match) -> str:
            nonlocal unknown
            word = m.group(0)
            hit = self.labels.get(word.lower())
            if hit is not None:
                return hit
            if word.lower() in _ENGLISH_VALUE_WORDS:
                return word
            # CJK values can pack multiple labels without spaces (e.g. '等級65力量')
            if _CJK_RE.search(word) and self._cjk_labels_by_length:
                pos = 0
                parts: list[str] = []
                while pos < len(word):
                    matched = False
                    for loc, en in self._cjk_labels_by_length:
                        if word.startswith(loc, pos):
                            parts.append(en)
                            pos += len(loc)
                            matched = True
                            break
                    if not matched:
                        unknown = True
                        return word
                return " ".join(parts)
            unknown = True
            return word

        out = _WORD_RE.sub(swap, value)
        if "（" in out or "）" in out:
            out = re.sub(r"\s*（", " (", out).replace("）", ")")
        return None if unknown else out

    def header_name(self, line: str) -> tuple[str, bool]:
        """Translate a name line; returns (text, is_base_type)."""
        low = line.lower()
        if low in self.base_types:
            return self.base_types[low], True
        if low in self.words:
            return self.words[low], False
        low = _lower_same_length(line)  # ``low`` is used to cut ``line``, so the positions must agree
        for loc, en in self._bases_by_length:  # magic items: affixes around the base name
            min_len = 2 if _CJK_RE.search(loc) else 4
            if len(loc) >= min_len and loc in low:
                start = low.index(loc)
                if _HANGUL_RE.search(loc):
                    whole = re.search(rf"(?<!\S){re.escape(loc)}(?!\S)", low)
                    if whole is None:
                        continue
                    start = whole.start()
                return line[:start] + en + line[start + len(loc):], True
        return line, False

    # -- whole item -----------------------------------------------------------------------
    def translate_lines(self, text: str) -> list[list[TranslatedLine]]:
        """Every non-empty line of every section, translated where the table knows it."""
        sections: list[list[TranslatedLine]] = []
        rarity = ""
        mods_seen = False
        for idx, section in enumerate(text.replace("\r\n", "\n").split(SECTION_SEP)):
            lines: list[TranslatedLine] = []
            for raw in section.split("\n"):
                line = raw.strip()
                if not line:
                    continue
                if lines and lines[-1].is_name and _HANGUL_RE.search(lines[-1].source):
                    # A second name line: the first is a rare or unique name, so a gem or base type
                    # word inside it ('절망 고리') is no base type
                    self._undo_partial_name(lines[-1])
                m = _LABEL_LINE_RE.match(line)
                label = self.labels.get(m.group(1).strip().lower()) if m else None
                if idx == 0 and m and label in ("Item Class", "Rarity"):
                    value = m.group(2).strip()
                    if label == "Item Class":
                        mapped = self.item_classes.get(value.lower())
                    else:
                        mapped = self.labels.get(value.lower()) or (value if value in _RARITIES else None)
                        rarity = mapped or value
                    lines.append(TranslatedLine(line, f"{label}: {mapped or value}", mapped is not None))
                    continue
                if idx == 0 and not m:
                    name, is_base = self.header_name(line)
                    lines.append(TranslatedLine(line, name, is_base or name != line, is_base=is_base, is_name=True))
                    continue
                if m and label:
                    # 'Sockets: S S' has the same letters in every language
                    value = m.group(2) if label == "Sockets" else self.words_in(m.group(2))
                    if value is None and label in _TAGGED_PROPERTIES and (tagged := _VALUE_TAG_RE.match(m.group(2))):
                        value = tagged.group(1)
                    known = value is not None
                    value = _DECIMAL_COMMA_RE.sub(".", m.group(2) if value is None else value)
                    lines.append(TranslatedLine(line, f"{label}: {value}".rstrip(), known))
                    continue
                translated = self.mod_line(line)
                mods_seen = mods_seen or translated is not None
                if translated is None:
                    translated = self.labels.get(line.lower())  # e.g. 'Bozulmuş' -> 'Corrupted'
                lines.append(TranslatedLine(line, translated or line, translated is not None))
            sections.append(lines)
        if rarity == "Unique" and mods_seen:
            self._mark_flavour_text(sections)
        return sections

    def _undo_partial_name(self, name: TranslatedLine) -> None:
        low = name.source.lower()
        if low not in self.base_types and low not in self.words:
            name.text, name.known, name.is_base = name.source, False, False

    @staticmethod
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

    def translate(self, text: str) -> tuple[str, list[str]]:
        """Return the English item and the lines the table could not translate."""
        sections = self.translate_lines(text)
        # An unknown name line is fine (rare names are free text), a missing base type is not
        unknown = [ln.source for lines in sections for ln in lines if not (ln.known or ln.is_name or ln.is_flavour)]
        if not any(ln.is_base for ln in sections[0]):
            unknown.append("(no known base type in the item header)")
        joined = f"\n{SECTION_SEP}\n".join("\n".join(ln.text for ln in lines) for lines in sections)
        return joined.strip(), unknown

    def correct(self, source: str, translated: str) -> str:
        """Put the lines this table knows into another translator's answer for the same item.

        The table's lines are the game's own text, so they win over a guess. Lines are matched by
        position; in a section where the answer has another number of lines only the base type
        line, always the last one of the header, can still be matched.
        """
        ours = self.translate_lines(source)
        theirs = [[ln.strip() for ln in sec.split("\n") if ln.strip()] for sec in translated.split(SECTION_SEP)]
        if len(ours) != len(theirs):
            return translated
        out: list[str] = []
        for idx, (known_lines, lines) in enumerate(zip(ours, theirs)):
            if len(known_lines) == len(lines):
                lines = [ln.text if ln.known else other for ln, other in zip(known_lines, lines)]
            elif idx == 0 and lines and known_lines and known_lines[-1].is_base:
                lines = [*lines[:-1], known_lines[-1].text]
            out.append("\n".join(lines))
        return f"\n{SECTION_SEP}\n".join(out).strip()


# English words that can stay in a translated value ('(augmented)', 'Level 28', currencies...)
_ENGLISH_VALUE_WORDS = {"augmented", "fire", "cold", "lightning", "chaos", "physical", "unmet", "level", "str", "dex", "int"}
_RARITIES = {"Normal", "Magic", "Rare", "Unique"}


def available_languages() -> list[str]:
    """Languages with a generated game text table (``data/item_text_<language>.json``)."""
    return sorted(path.stem[len("item_text_"):] for path in DATA_DIR.glob("item_text_*.json"))


@lru_cache(maxsize=None)
def load_table(language: str = "turkish") -> ItemTextTable | None:
    path = DATA_DIR / f"item_text_{language.lower()}.json"
    try:
        return ItemTextTable(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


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

_ROMAN_TIER_RE = re.compile(r"^(.+?)\s+(I{1,3}|IV|V)$")


_ROLL_RANGE_RE = re.compile(r"\(-?\d+(?:\.\d+)?--?\d+(?:\.\d+)?\)")


def _apply_templates_with_ranges(templates: list[_Template], body: str) -> str | None:
    """Apply reverse stat templates, also when numbers are roll ranges like '+(9-11)% to all Elemental Resistances'."""
    for tpl in templates:
        translated = tpl.apply(body)
        if translated:
            return translated
    if "(" not in body or not _ROLL_RANGE_RE.search(body):
        return None
    saved: list[tuple[str, str]] = []

    def _mask(match: re.Match) -> str:
        token = str(990001 + len(saved))
        saved.append((token, match.group(0)))
        return token

    probed = _ROLL_RANGE_RE.sub(_mask, body)
    for tpl in templates:
        translated = tpl.apply(probed)
        if translated:
            for token, raw_range in saved:
                translated = translated.replace(token, raw_range, 1)
            return translated
    return None


class ReverseItemTextTable:
    """Translate English PoE 2 game text (item mods, passive stats, base types, skills, runes)
    into the official localized text from ``data/item_text_<language>.json``."""

    def __init__(self, data: dict[str, Any]):
        self.language = data.get("language", "")
        self.templates = [
            _Template(en, local)
            for local, en in data.get("stats", [])
            if local and en and local != en
        ]
        # Priority: base_types > item_classes > labels > words
        names: dict[str, str] = {}
        for section in ("words", "labels", "item_classes", "base_types"):
            for local, en in (data.get(section) or {}).items():
                if local and en:
                    names[en.lower()] = local
        self.names = names
        self.labels: dict[str, str] = {
            en.lower(): local
            for local, en in (data.get("labels") or {}).items()
            if local and en
        }
        # PoB2 writes "Evasion: 223" where the game client writes "Evasion Rating: 223"
        if "evasion rating" in self.labels and "evasion" not in self.labels:
            self.labels["evasion"] = self.labels["evasion rating"]
        self._stat_cache: dict[str, str] = {}

    def localize_exact_name(self, name: str) -> str | None:
        """Official unique, base, item class, rune or gem name (including Roman tiers), without comma splitting."""
        clean = (name or "").strip()
        if not clean:
            return None
        hit = self.names.get(clean.lower())
        if hit:
            return hit
        # Support gem tiers like "Martial Tempo II" -> "<localized> II"
        m = _ROMAN_TIER_RE.match(clean)
        if m:
            base_hit = self.names.get(m.group(1).strip().lower())
            if base_hit:
                return f"{base_hit} {m.group(2)}"
        return None

    def localize_name(self, name: str) -> str:
        clean = (name or "").strip()
        if not clean:
            return name
        exact = self.localize_exact_name(clean)
        if exact:
            return exact
        # "Rare Name, Base Type" -> localize the base type part
        if ", " in clean:
            head, tail = clean.rsplit(", ", 1)
            tail_hit = self.names.get(tail.strip().lower())
            if tail_hit:
                return f"{head}, {tail_hit}"
        return name

    def localize_stat(self, line: str) -> str:
        clean = (line or "").strip()
        if not clean:
            return line
        cached = self._stat_cache.get(clean)
        if cached is not None:
            return cached

        body, tags = split_trailing_tags(clean)
        body = body.strip()
        result: str | None = None

        # 1. Try "Label: value" property lines (e.g. "Quality: +20%", "Bonded: +40 to maximum Life")
        lm = _LABEL_LINE_RE.match(body)
        if lm:
            lbl_local = self.labels.get(lm.group(1).strip().lower())
            if lbl_local:
                val = lm.group(2)
                val_local = self.localize_stat(val) if any(ch.isalpha() for ch in val) else val
                result = f"{lbl_local}: {val_local}"

        # 2. Try official stat_descriptions.csd templates (including roll ranges like "(9-11)")
        if result is None:
            result = _apply_templates_with_ranges(self.templates, body)

        final = (result + tags) if result else line
        if len(self._stat_cache) < 8192:
            self._stat_cache[clean] = final
        return final


@lru_cache(maxsize=None)
def load_reverse_table(ui_lang: str) -> ReverseItemTextTable | None:
    table_name = UI_LANG_TO_TABLE.get((ui_lang or "").strip().lower())
    if not table_name:
        return None
    path = DATA_DIR / f"item_text_{table_name}.json"
    try:
        return ReverseItemTextTable(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


class PassiveLocalizationTable:
    """Official PoE 2 localized passive node names and passive stat templates."""

    def __init__(self, names: dict[str, str], stats: list[list[str]], fallback: ReverseItemTextTable | None):
        self.names = names
        self.names_lower = {k.lower(): v for k, v in names.items()}
        self.templates = [
            _Template(en, local)
            for local, en in stats
            if local and en and local != en
        ]
        self.fallback = fallback
        self._stat_cache: dict[str, str] = {}

    def localize_name(self, name: str) -> str | None:
        if not name:
            return None
        return self.names.get(name) or self.names_lower.get(name.lower())

    def localize_stat(self, line: str) -> str:
        clean = (line or "").strip()
        if not clean:
            return line
        cached = self._stat_cache.get(clean)
        if cached is not None:
            return cached
        result = _apply_templates_with_ranges(self.templates, clean)
        if result is None and self.fallback is not None:
            result = self.fallback.localize_stat(clean)
        final = result or line
        if len(self._stat_cache) < 8192:
            self._stat_cache[clean] = final
        return final


@lru_cache(maxsize=1)
def _load_passive_text_file() -> dict[str, Any]:
    path = DATA_DIR / "passive_text.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=None)
def load_passive_table(ui_lang: str) -> PassiveLocalizationTable | None:
    code = (ui_lang or "").strip()
    if not code or code.lower() == "en":
        return None
    raw = _load_passive_text_file()
    entry = raw.get(code) or raw.get(code.lower())
    fallback = load_reverse_table(code)
    if not entry and not fallback:
        return None
    return PassiveLocalizationTable(
        names=(entry or {}).get("names") or {},
        stats=(entry or {}).get("stats") or [],
        fallback=fallback,
    )


@lru_cache(maxsize=1)
def _load_class_text_file() -> dict[str, dict[str, str]]:
    path = DATA_DIR / "class_text.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def localize_class_name(ui_lang: str, name: str) -> str | None:
    """Official name of a character class or ascendancy, None when it is not one or is the same."""
    return _load_class_text_file().get((ui_lang or "").strip(), {}).get((name or "").strip())


@lru_cache(maxsize=1)
def _load_name_text_file() -> dict[str, dict[str, Any]]:
    path = DATA_DIR / "name_text.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


_NAME_VARIANT_RE = re.compile(r"<(?:el)?if:(\w+)>\{([^}]*)\}|<else>\{([^}]*)\}")


def _name_variant(text: str, form: str) -> str:
    """The variant of '<if:MS>{Sonniger}<elif:FS>{Sonnige}' for a grammatical form ('M', 'FS', 'MP', ...)."""
    variants = {m[1] or "else": m[2] if m[1] else m[3] for m in _NAME_VARIANT_RE.finditer(text)}
    if not variants:
        return text
    full = form if len(form) != 1 and form else f"{form or 'M'}S"
    for key in (full, "else", f"M{full[-1]}", "MS"):
        if variants.get(key) not in (None, "NONEXISTENT"):
            return variants[key]
    return ""


def localize_generated_name(ui_lang: str, name: str) -> str | None:
    """A rare ('Honour Brow') or magic ('Sunny Topaz Charm of the Continuous') item name, put together
    from the game's own words and name formats. None when any part of it is not in the game's tables."""
    table = _load_name_text_file().get((ui_lang or "").strip())
    words = (name or "").split()
    if not table or len(words) < 2 or len(words) > 12:
        return None

    def join(fmt: str, *parts: str) -> str | None:
        if not all(part.strip() for part in parts):
            return None
        return " ".join(table["formats"][fmt].format(*parts).split())

    for i in range(1, len(words)):
        first, second = table["first"].get(" ".join(words[:i])), table["second"].get(" ".join(words[i:]))
        if first and second:
            return join("rare", _name_variant(first, second[1]), _name_variant(second[0], second[1]))

    for size in range(len(words) - 1, 0, -1):
        for start in range(len(words) - size + 1):
            base = table["bases"].get(" ".join(words[start:start + size]))
            if not base:
                continue
            before, after = " ".join(words[:start]), " ".join(words[start + size:])
            prefix, suffix = table["prefixes"].get(before), table["suffixes"].get(after)
            if (before and not prefix) or (after and not suffix):
                continue
            text, form = base
            if after and "<if:possessive>" in text:
                form_text = _name_variant(text, "possessive")
            else:
                form_text = _name_variant(text, form)
            parts = [form_text, *(_name_variant(part, form) for part in (prefix, suffix) if part)]
            return join("both" if prefix and suffix else "prefix" if prefix else "suffix", *parts)
    return None


def localize_item_name(ui_lang: str, name: str) -> str | None:
    """`localize_generated_name`, also for 'Rapture Nails, Shortbow' (rare name and base type)."""
    head, comma, tail = (name or "").rpartition(", ")
    if comma:
        table = _load_name_text_file().get((ui_lang or "").strip()) or {"bases": {}}
        base, rare = table["bases"].get(tail), localize_generated_name(ui_lang, head)
        return f"{rare}, {_name_variant(*base)}" if base and rare else None
    return localize_generated_name(ui_lang, name)


class GemLocalizationTable:
    """Official PoE 2 localized gem names, descriptions (ActiveSkills + GemEffects), and skill/gem stat templates."""

    def __init__(
        self,
        names: dict[str, str],
        descriptions: dict[str, str],
        stats: list[list[str]],
        fallback: ReverseItemTextTable | None,
    ):
        self.names = names
        self.names_lower = {k.lower(): v for k, v in names.items()}
        self.descriptions = descriptions
        self.descriptions_lower = {k.strip().lower(): v for k, v in descriptions.items()}
        self.templates = [
            _Template(en, local)
            for local, en in stats
            if local and en and local != en
        ]
        self.fallback = fallback
        self._stat_cache: dict[str, str] = {}

    def localize_exact_name(self, name: str) -> str | None:
        """Official gem name (including Roman tiers) from gem_text.json without falling back to comma splitting."""
        clean = (name or "").strip()
        if not clean:
            return None
        hit = self.names.get(clean) or self.names_lower.get(clean.lower())
        if hit:
            return hit
        m = _ROMAN_TIER_RE.match(clean)
        if m:
            base = m.group(1).strip()
            base_hit = self.names.get(base) or self.names_lower.get(base.lower())
            if base_hit:
                return f"{base_hit} {m.group(2)}"
        return None

    def localize_name(self, name: str) -> str | None:
        clean = (name or "").strip()
        if not clean:
            return None
        exact = self.localize_exact_name(clean)
        if exact:
            return exact
        if self.fallback is not None:
            fb = self.fallback.localize_name(clean)
            if fb and fb != clean:
                return fb
        return None

    def localize_description(self, desc: str) -> str:
        clean = (desc or "").strip()
        if not clean:
            return desc
        return (
            self.descriptions.get(clean)
            or self.descriptions_lower.get(clean.lower())
            or desc
        )

    def localize_stat(self, line: str) -> str:
        clean = (line or "").strip()
        if not clean:
            return line
        cached = self._stat_cache.get(clean)
        if cached is not None:
            return cached
        result = _apply_templates_with_ranges(self.templates, clean)
        if result is None and self.fallback is not None:
            result = self.fallback.localize_stat(clean)
        final = result or line
        if len(self._stat_cache) < 8192:
            self._stat_cache[clean] = final
        return final


@lru_cache(maxsize=1)
def _load_gem_text_file() -> dict[str, Any]:
    path = DATA_DIR / "gem_text.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=None)
def load_gem_table(ui_lang: str) -> GemLocalizationTable | None:
    code = (ui_lang or "").strip()
    if not code or code.lower() == "en":
        return None
    raw = _load_gem_text_file()
    entry = raw.get(code) or raw.get(code.lower())
    fallback = load_reverse_table(code)
    if not entry and not fallback:
        return None
    return GemLocalizationTable(
        names=(entry or {}).get("names") or {},
        descriptions=(entry or {}).get("descriptions") or {},
        stats=(entry or {}).get("stats") or [],
        fallback=fallback,
    )
