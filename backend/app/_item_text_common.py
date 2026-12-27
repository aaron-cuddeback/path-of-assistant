"""Shared constants, strict JSON guards, text normalisation, and template matching for PoE 2 text tables."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypeGuard

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SECTION_SEP = "--------"

# A displayed value: sign, number, and the optional advanced-copy roll range '52(28-56)'
_VALUE = r"[+-]?\d+(?:\.\d+)?(?:\(\d+(?:\.\d+)?-\d+(?:\.\d+)?\))?"
_PLACEHOLDER_RE = re.compile(r"\{(\d*)(?::([^}]*))?\}")
LABEL_LINE_RE = re.compile(r"^([^:：]+)[:：]\s*(.*)$")
WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
CJK_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7a3]")
# Korean puts spaces between words, so its labels and base types are matched as whole words
HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
CJK_LANGUAGES = frozenset({"traditional_chinese", "simplified_chinese", "chinese", "japanese", "korean"})
# Tags the client appends to a mod line. Printed in English on the Turkish client too.
MOD_TAGS = ("implicit", "rune", "enchant", "fractured", "desecrated", "crafted", "augmented")
_TRAILING_TAGS_RE = re.compile(rf"((?:\s*\((?:{'|'.join(MOD_TAGS)})\))+)\s*$", re.IGNORECASE)
# 'Attacks per Second: 1,29': a decimal comma has one or two digits after it, a thousands separator three
DECIMAL_COMMA_RE = re.compile(r"(?<=\d),(?=\d{1,2}(?!\d))")
_ROMAN_TIER_RE = re.compile(r"^(.+?)\s+(I{1,3}|IV|V)$")
_ROLL_RANGE_RE = re.compile(r"\(-?\d+(?:\.\d+)?--?\d+(?:\.\d+)?\)")


def is_obj_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def is_obj_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _filter_str_keys(parsed: dict[object, object]) -> dict[str, object]:
    return {k: v for k, v in parsed.items() if isinstance(k, str)}


def read_json_object_dict(path: Path) -> dict[str, object]:
    """Read a JSON object file as ``dict[str, object]``; empty dict on missing or invalid JSON."""
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not is_obj_dict(parsed):
        return {}
    return _filter_str_keys(parsed)


def _put_if_str_pair(out: dict[str, str], key: object, val: object) -> None:
    if isinstance(key, str) and isinstance(val, str):
        out[key] = val


def as_str_dict(value: object) -> dict[str, str]:
    """Extract string-to-string entries from an arbitrary JSON object."""
    if not is_obj_dict(value):
        return {}
    out: dict[str, str] = {}
    for k, v in value.items():
        _put_if_str_pair(out, k, v)
    return out


def _is_str_pair_list(item: object) -> TypeGuard[list[object]]:
    return is_obj_list(item) and len(item) >= 2


def _as_str_pair(item: object) -> tuple[str, str] | None:
    if not _is_str_pair_list(item):
        return None
    first, second = item[0], item[1]
    if isinstance(first, str) and isinstance(second, str):
        return (first, second)
    return None


def as_str_pairs(value: object) -> list[tuple[str, str]]:
    """Extract ``(first, second)`` string pairs from an arbitrary JSON list."""
    if not is_obj_list(value):
        return []
    pairs: list[tuple[str, str]] = []
    for item in value:
        pair = _as_str_pair(item)
        if pair is not None:
            pairs.append(pair)
    return pairs


def as_str_list(value: object) -> list[str]:
    """Extract string items from an arbitrary JSON list."""
    if not is_obj_list(value):
        return []
    return [item for item in value if isinstance(item, str)]


def lower_str_map(data: Mapping[str, object], key: str) -> dict[str, str]:
    return {k.lower(): v for k, v in as_str_dict(data.get(key)).items()}


def split_trailing_tags(line: str) -> tuple[str, str]:
    """'12% increased Attack Speed (rune)' -> ('12% increased Attack Speed', ' (rune)')."""
    m = _TRAILING_TAGS_RE.search(line)
    if not m or not line[: m.start()].strip():
        return line, ""
    return line[: m.start()], m.group(1).rstrip()


def _normalise_property_line(line: str) -> str:
    m = LABEL_LINE_RE.match(line.strip())
    if not m or "," not in m.group(2):
        return line
    sep_char = ":" if ":" in line else "："
    head, sep, value = line.partition(sep_char)
    return head + sep + DECIMAL_COMMA_RE.sub(".", value)


def normalise_decimal_commas(text: str) -> str:
    """Turn the decimal comma of a property value into a point ('1,29' -> '1.29').

    Only ``Label: value`` lines are touched, so numbers inside mod lines stay exactly as copied,
    and a comma followed by three digits ('1,234') is left alone as a thousands separator.
    """
    return "\n".join(_normalise_property_line(line) for line in text.split("\n"))


def lower_same_length(text: str) -> str:
    """Lower case with every character at its old index ('İ'.lower() is two characters)."""
    return text.replace("İ", "i").lower()


def _compile_template(source: str) -> re.Pattern[str]:
    parts: list[str] = []
    seen: set[int] = set()
    pos = 0
    auto = 0
    for m in _PLACEHOLDER_RE.finditer(source):
        parts.append(re.escape(source[pos : m.start()]))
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


def _placeholder_index(raw_index: str, auto: int) -> int:
    return int(raw_index) if raw_index else auto


def _maybe_add_plus(fmt: str, value: str) -> str:
    if fmt.startswith("+") and value[:1] not in "+-":
        return "+" + value
    return value


def _format_placeholder(pm: re.Match[str], values: dict[str, str], auto: int) -> tuple[str, int]:
    idx = _placeholder_index(pm.group(1), auto)
    value = values.get(f"p{idx}")
    if value is None:
        raise KeyError(idx)
    return _maybe_add_plus(pm.group(2) or "", value), auto + 1


class Template:
    __slots__ = ("source", "_regex", "needle", "target")

    def __init__(self, source: str, target: str) -> None:
        self.source = source
        self.target = target
        self._regex: re.Pattern[str] | None = None
        chunks = _PLACEHOLDER_RE.split(source)[::3]  # literal text between placeholders
        self.needle = max(chunks, key=len).strip().lower()

    @property
    def regex(self) -> re.Pattern[str]:
        # Compiled on first use: only templates whose text shows up in an item ever get compiled
        if self._regex is None:
            self._regex = _compile_template(self.source)
        return self._regex

    def _match_values(self, line: str) -> dict[str, str] | None:
        if self.needle and self.needle not in line.lower():
            return None
        m = self.regex.match(line)
        return m.groupdict() if m else None

    def apply(self, line: str) -> str | None:
        values = self._match_values(line)
        if values is None:
            return None
        auto = 0

        def fill(pm: re.Match[str]) -> str:
            nonlocal auto
            replacement, auto = _format_placeholder(pm, values, auto)
            return replacement

        try:
            return _PLACEHOLDER_RE.sub(fill, self.target)
        except KeyError:
            return None


def _valid_pair_entries(pair: Sequence[str]) -> tuple[str, str] | None:
    if len(pair) < 2:
        return None
    en, local = pair[0], pair[1]
    return (en, local) if en and local else None


def _template_from_pair(pair: Sequence[str]) -> Template | None:
    entry = _valid_pair_entries(pair)
    if entry is None or entry[0] == entry[1]:
        return None
    return Template(entry[1], entry[0])


def build_reverse_templates(stats: Sequence[Sequence[str]] | Sequence[tuple[str, str]]) -> list[Template]:
    templates: list[Template] = []
    for pair in stats:
        tpl = _template_from_pair(pair)
        if tpl is not None:
            templates.append(tpl)
    return templates


def _first_template_match(templates: Sequence[Template], body: str) -> str | None:
    for tpl in templates:
        translated = tpl.apply(body)
        if translated:
            return translated
    return None


def _restore_roll_ranges(text: str, saved: Sequence[tuple[str, str]]) -> str:
    out = text
    for token, raw_range in saved:
        out = out.replace(token, raw_range, 1)
    return out


def _has_roll_range(body: str) -> bool:
    return "(" in body and bool(_ROLL_RANGE_RE.search(body))


def apply_templates_with_ranges(templates: list[Template], body: str) -> str | None:
    """Apply reverse stat templates, also when numbers are roll ranges like '+(9-11)% to all Elemental Resistances'."""
    direct = _first_template_match(templates, body)
    if direct:
        return direct
    if not _has_roll_range(body):
        return None
    saved: list[tuple[str, str]] = []

    def _mask(match: re.Match[str]) -> str:
        token = str(990001 + len(saved))
        saved.append((token, match.group(0)))
        return token

    probed = _ROLL_RANGE_RE.sub(_mask, body)
    translated = _first_template_match(templates, probed)
    return _restore_roll_ranges(translated, saved) if translated else None


def lookup_with_roman_tier(
    clean: str,
    names: Mapping[str, str],
    names_lower: Mapping[str, str] | None = None,
) -> str | None:
    """Exact name lookup with Roman-tier suffix fallback (e.g. 'Martial Tempo II')."""
    hit = _lookup_name(clean, names, names_lower)
    if hit:
        return hit
    m = _ROMAN_TIER_RE.match(clean)
    if not m:
        return None
    base_hit = _lookup_name(m.group(1).strip(), names, names_lower)
    return f"{base_hit} {m.group(2)}" if base_hit else None


def _lookup_name(
    key: str,
    names: Mapping[str, str],
    names_lower: Mapping[str, str] | None,
) -> str | None:
    if names_lower is None:
        return names.get(key.lower())
    return names.get(key) or names_lower.get(key.lower())
