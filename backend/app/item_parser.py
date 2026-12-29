from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Required, TypedDict

SECTION_SEP = "--------"


class ParsedItem(TypedDict, total=False):
    error: str
    item_class: str | None
    rarity: str | None
    name: str | None
    base_type: str | None
    item_level: int | None
    quality: int
    sockets: int
    empty_sockets: int
    properties: dict[str, str | float | bool]
    dps: Required[dict[str, float | None]]
    defences: dict[str, float]
    resistances: dict[str, int]
    highlights: dict[str, int]
    mods: list[str]
    rune_mods: list[str]
    english_text: str
    translation_note: str
    untranslated_lines: list[str]

RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")
NUMBER_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)")
# Advanced copy (Alt held) prints the roll range right after a rolled value: '+78(70-84)',
# '10(8-12) to 20(15-22)', '-15(-20--10)'. It is not part of the value.
ROLL_RANGE_RE = re.compile(r"(?<=\d)\(-?\d+(?:[.,]\d+)?--?\d+(?:[.,]\d+)?\)")
# '{ Prefix Modifier "Hale" (Tier: 3) — Life }' header lines of the advanced copy
ADVANCED_HEADER_RE = re.compile(r"^\s*\{.*\}\s*$")
_UNSCALABLE_RE = re.compile(r"\s+[—-]\s+Unscalable Value\s*$")
# In a property value a comma before one or two digits is a decimal comma ('1,29', Turkish and
# other clients), before exactly three digits a thousands separator ('1,234').
_DECIMAL_COMMA_RE = re.compile(r"(?<=\d),(?=\d{1,2}(?!\d))")
_THOUSANDS_COMMA_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
# The first header line of an item copy in any client language: 'Item Class: Rings', 'Rarity: Rare'
_HEADER_LABEL_RE = re.compile(r"^[^\s:：{}\[\]\"'<>=/\\][^:：{}\[\]\"<>=/\\]{0,40}[:：]\s*\S")


def _signed_res_pattern(english: str, turkish: str) -> re.Pattern[str]:
    """A gain anywhere in the mod, or a loss that starts it.

    'Enemies Frozen by you have -8% to Cold Resistance' is a loss too, but not the character's.
    """
    return re.compile(
        rf"(?:(\+\d+|^-\d+)% to {english}|{turkish} %\+?(\d+)|^{turkish} %(-\d+))", re.IGNORECASE
    )


def _res_pattern(english: str, turkish: str) -> re.Pattern[str]:
    """One resistance, alone or as either half of a mod with two: '+17% to Cold and Chaos Resistances'."""
    return _signed_res_pattern(
        rf"(?:\w+ and )?{english}(?: and \w+)? Resistance",
        rf"{turkish}(?: ve \w+)? Diren(?:cine|çlerine)",
    )


RES_PATTERNS = {
    "fire": _res_pattern("Fire", "Ateş"),
    "cold": _res_pattern("Cold", "Soğuk"),
    "lightning": _res_pattern("Lightning", "Yıldırım"),
    "chaos": _res_pattern("Chaos", "Kaos"),
    "all_elemental": _signed_res_pattern("all Elemental Resistances", "Tüm Elemental Dirençlere"),
}


def _extract_res_value(match: re.Match[str]) -> int | None:
    last_idx = match.lastindex
    if last_idx is None:
        return None
    raw = match.group(last_idx)
    return int(raw) if raw is not None and len(raw.lstrip("+-")) <= 12 else None


def _add_res_match(key: str, pattern: re.Pattern[str], mod: str, totals: dict[str, int]) -> None:
    match = pattern.search(mod)
    if not match:
        return
    amount = _extract_res_value(match)
    if amount is None:
        return
    targets = ("fire", "cold", "lightning") if key == "all_elemental" else (key,)
    for elem in targets:
        totals[elem] += amount


def add_mod_resistances(mod: str, totals: dict[str, int]) -> None:
    """Add what one mod gives or takes to ``totals`` (fire, cold, lightning, chaos)."""
    for key, pattern in RES_PATTERNS.items():
        _add_res_match(key, pattern, mod, totals)


ITEM_CLASS_PREFIXES = (
    "Item Class:",
    "Eşya Sınıfı:",
    "Clase de objeto:",
    "Classe d'objet:",
    "Classe d'objet :",
    "Classe do Item:",
    "物品種類:",
    "物品種類：",
    "アイテムクラス:",
    "アイテムクラス：",
    "아이템 종류:",
)
RARITY_PREFIXES = (
    "Rarity:",
    "Nadirlik:",
    "Seltenheit:",
    "Rareté:",
    "Rareté :",
    "Rareza:",
    "Raridade:",
    "Редкость:",
    "稀有度:",
    "稀有度：",
    "レアリティ:",
    "レアリティ：",
    "아이템 희귀도:",
)

RARITY_NORMALIZE = {
    "nadir": "Rare",
    "eşsiz": "Unique",
    "benzersiz": "Unique",
    "büyülü": "Magic",
    "sihirli": "Magic",
    "normal": "Normal",
    "para birimi": "Currency",
    "mücevher": "Gem",
    "taş": "Gem",
    "raro": "Rare",
    "único": "Unique",
    "mágico": "Magic",
    "objetos monetarios": "Currency",
    "gema": "Gem",
    "magique": "Magic",
    "objet monétaire": "Currency",
    "gemme": "Gem",
    "moeda": "Currency",
    "普通": "Normal",
    "中": "Normal",
    "魔法": "Magic",
    "稀有": "Rare",
    "傳奇": "Unique",
    "ノーマル": "Normal",
    "マジック": "Magic",
    "レア": "Rare",
    "ユニーク": "Unique",
    "カレンシー": "Currency",
    "ジェム": "Gem",
    "일반": "Normal",
    "마법": "Magic",
    "희귀": "Rare",
    "고유": "Unique",
    "화폐": "Currency",
    "젬": "Gem",
}

DEFENCE_PREFIX_MAP = {
    "Armour:": "armour",
    "Zırh:": "armour",
    "Evasion Rating:": "evasion_rating",
    "Kaçınma Puanı:": "evasion_rating",
    "Kaçınma:": "evasion_rating",
    "Energy Shield:": "energy_shield",
    "Enerji Kalkanı:": "energy_shield",
    "Block chance:": "block_chance",
    "Blok Şansı:": "block_chance",
    "Spirit:": "spirit",
    "Ruh:": "spirit",
}
_DEFENCE_PREFIXES = tuple(DEFENCE_PREFIX_MAP.keys())

# Mod lines that are listed but not added to the character's own stats
UNCOUNTED_MOD_PREFIXES = (
    # Only applies under a condition the item text does not show
    "Bonded:",
    # The stat goes to someone else. 'You and Allies in your Presence have ...' is the character's too.
    "Minions ", "Minyonlar ", "Allies ", "Companions ", "Totems ", "Raised Zombies ", "Enemies ",
)

HIGHLIGHT_PATTERNS = {
    "max_life": re.compile(r"\+(\d+) to maximum Life", re.IGNORECASE),
    "max_mana": re.compile(r"\+(\d+) to maximum Mana", re.IGNORECASE),
    "max_es": re.compile(r"\+(\d+) to maximum Energy Shield", re.IGNORECASE),
    "spirit": re.compile(r"\+(\d+) to Spirit", re.IGNORECASE),
    "movement_speed": re.compile(r"(\d+)% increased Movement Speed", re.IGNORECASE),
}

NOT_AN_ITEM_MESSAGE = (
    "This is not Path of Exile 2 item text. Hover the item in game, press Ctrl+C and paste the copied text."
)

# A 'Label: value' line whose value has a number: 'Item Level: 79', 'Stack Size: 3/20'
_NUMERIC_LABEL_RE = re.compile(r"^[^:：]{1,40}[:：].*\d")
_COLONS = (":", "：")
_HEADER_SPLIT_RE = re.compile(r"[:：]")
_RUNE_SUFFIX_RE = re.compile(r"\((?:rune|r[uü]n)\)\s*$", re.IGNORECASE)
_RUNE_STRIP_RE = re.compile(r"\s*\((?:rune|r[uü]n)\)\s*$", re.IGNORECASE)
_SOCKET_WORD_RE = re.compile(r"[A-Za-z]+")
# A question mark, or the Turkish question particle as a word of its own ("takayım mı", "iyi mi")
_QUESTION_RE = re.compile(r"\?|\bm[ıiuü](?:y[ıiuü][mz]|s[ıiuü]n(?:[ıiuü]z)?)?\b", re.IGNORECASE)

_DAMAGE_RULES: tuple[tuple[tuple[str, ...], str, bool], ...] = (
    (("Physical Damage:", "Fiziksel Hasar:"), "physical_damage", False),
    (("Fire Damage:", "Ateş Hasarı:"), "fire_damage", True),
    (("Cold Damage:", "Soğuk Hasarı:"), "cold_damage", True),
    (("Lightning Damage:", "Yıldırım Hasarı:"), "lightning_damage", True),
    (("Elemental Damage:", "Elemental Hasar:"), "elemental_damage", True),
    (("Chaos Damage:", "Kaos Hasarı:"), "chaos_damage", True),
)
_CRIT_PREFIXES = (
    "Critical Hit Chance:",
    "Critical Strike Chance:",
    "Kritik Vuruş Şansı:",
)
_META_PREFIXES = (
    "Requirements:",
    "Requires:",
    "Gerektirdiği:",
    "Gereksinimler:",
    "Level:",
    "Seviye:",
    "Str:",
    "Dex:",
    "Int:",
    "Note:",
    "Not:",
)
_FLAG_WORDS = frozenset({
    "corrupted",
    "unidentified",
    "mirrored",
    "yozlaşmış",
    "tanımlanmamış",
    "aynalanmış",
})


def _avg_ranges(text: str) -> float:
    return sum((float(lo) + float(hi)) / 2.0 for lo, hi in RANGE_RE.findall(normalise_property_number(text)) if len(lo) <= 12 and len(hi) <= 12)


def normalise_property_number(text: str) -> str:
    """'1,29' -> '1.29' and '1,234' -> '1234' in a property value (never used on mod lines)."""
    return _DECIMAL_COMMA_RE.sub(".", _THOUSANDS_COMMA_RE.sub("", text))


def _extract_first_float(text: str) -> float | None:
    """First number of a property value such as 'Attacks per Second: 1,29 (augmented)'."""
    match = NUMBER_RE.search(normalise_property_number(text))
    if not match or len(match.group(1)) > 18:
        return None
    val = float(match.group(1))
    return val if val == val and abs(val) < 1e9 else None


def strip_advanced_copy(line: str) -> str:
    """A line of the advanced copy as the plain copy shows it: '+78(70-84) to maximum Life' -> '+78 to maximum Life'."""
    return _UNSCALABLE_RE.sub("", ROLL_RANGE_RE.sub("", line)).strip()


def is_poe_item_text(text: str) -> bool:
    """Quickly detect whether a string contains a PoE 2 Ctrl+C item block (English, Turkish, or other locales)."""
    if SECTION_SEP not in text:
        return False
    return any(prefix in text for prefix in RARITY_PREFIXES) or any(
        prefix in text for prefix in ITEM_CLASS_PREFIXES
    )


def _merge_label_map(labels: dict[str, str], item_class: set[str], rarity: set[str]) -> None:
    for local, english in labels.items():
        if english == "Item Class":
            item_class.add(local.lower())
        elif english == "Rarity":
            rarity.add(local.lower())


@lru_cache(maxsize=1)
def _known_header_labels() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Lower-cased (Item Class labels, Rarity labels) of every client language that is known.

    The lists above plus the game's own text tables (``backend/data/item_text_<language>.json``).
    """
    item_class = {p.rstrip(":").lower() for p in ITEM_CLASS_PREFIXES}
    rarity = {p.rstrip(":").lower() for p in RARITY_PREFIXES}
    try:
        from app.item_text_table import available_languages, load_table

        tables = tuple(map(load_table, available_languages()))
    except (ImportError, OSError, ValueError):
        tables = ()
    for table in tables:
        if table is not None:
            _merge_label_map(table.labels, item_class, rarity)
    return tuple(sorted(item_class)), tuple(sorted(rarity))


def _has_label(line: str, labels: tuple[str, ...]) -> bool:
    """True when the line is '<one of the labels>: <value>'."""
    low = line.lower()
    for label in labels:
        if not low.startswith(label):
            continue
        rest = low[len(label):].lstrip()
        if rest[:1] in _COLONS and rest[1:].strip():
            return True
    return False


def _match_known_header(
    header: list[str],
    item_class_labels: tuple[str, ...],
    rarity_labels: tuple[str, ...],
) -> bool | None:
    if _has_label(header[0], item_class_labels):
        has_second_label = _has_label(header[1], rarity_labels) or bool(_HEADER_LABEL_RE.match(header[1]))
        return len(header) > (2 if has_second_label else 1)
    if _has_label(header[0], rarity_labels):
        return True
    if _has_label(header[1], rarity_labels) and _HEADER_LABEL_RE.match(header[0]):
        return len(header) > 2
    return None


def _has_numeric_body_line(sections: list[str]) -> bool:
    for part in sections[1:]:
        if any(_NUMERIC_LABEL_RE.match(ln.strip()) for ln in part.split("\n")):
            return True
    return False


def _has_unknown_header_shape(header: list[str], sections: list[str]) -> bool:
    if len(header) < 3 or len(header) > 4 or len(sections) < 3:
        return False
    return bool(_HEADER_LABEL_RE.match(header[0]) and _HEADER_LABEL_RE.match(header[1]))


def _looks_like_unknown_copy(header: list[str], sections: list[str]) -> bool:
    if not _has_unknown_header_shape(header, sections):
        return False
    if any(colon in ln for ln in header[2:] for colon in _COLONS):
        return False
    return _has_numeric_body_line(sections)


def _extract_header_lines(sections: list[str]) -> list[str]:
    return [ln.strip() for ln in sections[0].split("\n") if ln.strip()]


def looks_like_item_copy(text: str) -> bool:
    """True for a Ctrl+C item of any client language; False for free text, URLs, JSON and the like.

    An item copy starts with 'Item Class: ...' and 'Rarity: ...' in the client's language, then one
    or two name lines, then '--------'. Accepted is text whose header (the lines above the first
    separator) has a name line and

    * a known Item Class label on its first line, or a known Rarity label on its first or second
      line (English, Turkish; Rarity only: German, French, Spanish, Portuguese, Russian), or
    * for a client language without known labels (such as Thai): exactly the game's
      shape, two 'Label: value' lines and one or two name lines, followed by at least two
      separators and a 'Label: number' line such as the item level.
    """
    if not text or SECTION_SEP not in text:
        return False
    sections = text.replace("\r\n", "\n").split(SECTION_SEP)
    header = _extract_header_lines(sections)
    if len(header) < 2 or "://" in header[0] or "://" in header[1]:
        return False
    item_class_labels, rarity_labels = _known_header_labels()
    known = _match_known_header(header, item_class_labels, rarity_labels)
    if known is not None:
        return known
    return _looks_like_unknown_copy(header, sections)


def _new_prop_dict() -> dict[str, str | float | bool]:
    return {}


def _new_float_dict() -> dict[str, float]:
    return {}


def _new_str_list() -> list[str]:
    return []


@dataclass
class _ItemParseState:
    quality: int = 0
    item_level: int | None = None
    sockets: int | None = None
    properties: dict[str, str | float | bool] = field(default_factory=_new_prop_dict)
    defences: dict[str, float] = field(default_factory=_new_float_dict)
    mods: list[str] = field(default_factory=_new_str_list)
    damage_avgs: dict[str, float] = field(default_factory=_new_float_dict)
    aps: float | None = None
    crit_chance: float | None = None


def _split_item_sections(raw_text: str) -> list[list[str]]:
    cleaned = raw_text.strip().replace("\r\n", "\n")
    sections: list[list[str]] = []
    for part in cleaned.split(SECTION_SEP):
        if not part.strip():
            continue
        lines = [
            strip_advanced_copy(line)
            for line in part.strip().split("\n")
            if line.strip() and not ADVANCED_HEADER_RE.match(line)
        ]
        sections.append(lines)
    return sections


def _parse_header_names(remaining: list[str]) -> tuple[str | None, str | None]:
    if len(remaining) >= 2:
        return remaining[0], remaining[1]
    if len(remaining) == 1:
        return remaining[0], remaining[0]
    return None, None


def _parse_header(header: list[str]) -> tuple[str | None, str | None, str | None, str | None]:
    item_class_labels, rarity_labels = _known_header_labels()
    item_class: str | None = None
    rarity: str | None = None
    remaining: list[str] = []
    for line in header:
        if _has_label(line, item_class_labels):
            item_class = _HEADER_SPLIT_RE.split(line, maxsplit=1)[1].strip()
        elif _has_label(line, rarity_labels):
            raw_rarity = _HEADER_SPLIT_RE.split(line, maxsplit=1)[1].strip()
            rarity = RARITY_NORMALIZE.get(raw_rarity.lower(), raw_rarity)
        else:
            remaining.append(line)
    name, base_type = _parse_header_names(remaining)
    return item_class, rarity, name, base_type


def _apply_damage_line(line: str, state: _ItemParseState) -> bool:
    for prefixes, key, accumulate in _DAMAGE_RULES:
        if not line.startswith(prefixes):
            continue
        avg = _avg_ranges(line)
        state.damage_avgs[key] = (state.damage_avgs.get(key, 0.0) + avg) if accumulate else avg
        state.properties[key] = line.split(":", 1)[1].strip()
        return True
    return False


def _apply_aps_line(line: str, state: _ItemParseState) -> None:
    aps = _extract_first_float(line.split(":", 1)[1])
    if aps is not None:
        state.aps = aps
        state.properties["attacks_per_second"] = aps


def _apply_crit_line(line: str, state: _ItemParseState) -> None:
    crit = _extract_first_float(line.split(":", 1)[1])
    if crit is not None:
        state.crit_chance = crit
        state.properties["critical_hit_chance_pct"] = crit


def _apply_weapon_stat_line(line: str, state: _ItemParseState) -> bool:
    if line.startswith(("Quality:", "Kalite:")):
        val = _extract_first_float(line)
        state.quality = int(val) if val is not None else state.quality
        return True
    if line.startswith(("Attacks per Second:", "Saniye Başına Saldırı:")):
        _apply_aps_line(line, state)
        return True
    if line.startswith(_CRIT_PREFIXES):
        _apply_crit_line(line, state)
        return True
    return False


def _apply_defence_line(line: str, state: _ItemParseState) -> bool:
    if not line.startswith(_DEFENCE_PREFIXES):
        return False
    label_prefix = next(p for p in DEFENCE_PREFIX_MAP if line.startswith(p))
    num = _extract_first_float(line.split(":", 1)[1])
    if num is not None:
        state.defences[DEFENCE_PREFIX_MAP[label_prefix]] = num
    return True


def _apply_meta_line(line: str, state: _ItemParseState) -> bool:
    if line.startswith(("Item Level:", "Eşya Seviyesi:")):
        val = _extract_first_float(line)
        if val is not None:
            state.item_level = int(val)
        return True
    if line.startswith(("Sockets:", "Yuvalar:", "Yuva:")):
        raw_sockets = line.split(":", 1)[1].strip()
        if raw_sockets:
            state.sockets = len(_SOCKET_WORD_RE.findall(raw_sockets))
        return True
    if line.startswith(_META_PREFIXES):
        return True
    low = line.lower()
    if low in _FLAG_WORDS:
        state.properties[low] = True
        return True
    return False


def _consume_section_line(line: str, state: _ItemParseState) -> bool:
    if _apply_weapon_stat_line(line, state):
        return True
    if _apply_damage_line(line, state):
        return True
    if _apply_defence_line(line, state):
        return True
    return _apply_meta_line(line, state)


def _parse_one_section(section: list[str], state: _ItemParseState) -> None:
    is_meta_section = False
    section_mods: list[str] = []
    for line in section:
        if _consume_section_line(line, state):
            is_meta_section = True
        else:
            section_mods.append(line)
    if not is_meta_section and section_mods:
        # Skip pure flavor text sections on Unique items (usually quoted or no numbers & after mods)
        state.mods.extend(section_mods)


def _parse_body_sections(sections: list[list[str]], state: _ItemParseState) -> None:
    for section in sections:
        _parse_one_section(section, state)


def _build_dps_block(state: _ItemParseState) -> dict[str, float | None]:
    aps = state.aps
    phys_avg = state.damage_avgs.get("physical_damage", 0.0)
    fire_avg = state.damage_avgs.get("fire_damage", 0.0)
    cold_avg = state.damage_avgs.get("cold_damage", 0.0)
    lightning_avg = state.damage_avgs.get("lightning_damage", 0.0)
    ele_avg = fire_avg + cold_avg + lightning_avg + state.damage_avgs.get("elemental_damage", 0.0)
    chaos_avg = state.damage_avgs.get("chaos_damage", 0.0)
    if not aps or aps <= 0 or max(phys_avg, ele_avg, chaos_avg) <= 0:
        return {}
    pdps, edps, cdps = max(0.0, round(phys_avg * aps, 2)), max(0.0, round(ele_avg * aps, 2)), max(0.0, round(chaos_avg * aps, 2))
    dps_block: dict[str, float | None] = {
        "physical_dps": pdps,
        "elemental_dps": edps,
        "chaos_dps": cdps,
        "total_dps": round(pdps + edps + cdps, 2),
        "attacks_per_second": aps,
        "critical_hit_chance_pct": state.crit_chance,
    }
    for avg_val, key in ((fire_avg, "fire_dps"), (cold_avg, "cold_dps"), (lightning_avg, "lightning_dps")):
        if avg_val > 0:
            dps_block[key] = round(avg_val * aps, 2)
    return dps_block


def _collect_highlights(mod: str, highlights: dict[str, int]) -> None:
    for stat_key, pattern in HIGHLIGHT_PATTERNS.items():
        match = pattern.search(mod)
        if match and len(match.group(1).lstrip("+-")) <= 12:
            highlights[stat_key] = highlights.get(stat_key, 0) + int(match.group(1))


def _collect_mod_stats(mods: list[str]) -> tuple[dict[str, int], dict[str, int], list[str]]:
    res_totals = {"fire": 0, "cold": 0, "lightning": 0, "chaos": 0}
    highlights: dict[str, int] = {}
    rune_mods: list[str] = []
    for mod in mods:
        if _RUNE_SUFFIX_RE.search(mod):
            cleaned_rune = _RUNE_STRIP_RE.sub("", mod).strip()
            if cleaned_rune:
                rune_mods.append(cleaned_rune)
        if mod.startswith(UNCOUNTED_MOD_PREFIXES):
            # 'Bonded: +40 to maximum Life (rune)': a rune's Bonded stat only works with the passive
            # that grants Bonded modifiers, so it is listed but not counted. PoB2 knows the character.
            continue
        add_mod_resistances(mod, res_totals)
        _collect_highlights(mod, highlights)
    return res_totals, highlights, rune_mods


def _non_zero_resistances(res_totals: dict[str, int]) -> dict[str, int]:
    non_zero = {k: v for k, v in res_totals.items() if v}
    if non_zero:
        non_zero["total_elemental_res"] = (
            res_totals["fire"] + res_totals["cold"] + res_totals["lightning"]
        )
    return non_zero


def _strip_empty_sections(result: ParsedItem) -> None:
    if not result.get("properties"):
        result.pop("properties", None)
    if not result.get("defences"):
        result.pop("defences", None)
    if not result.get("resistances"):
        result.pop("resistances", None)
    if not result.get("highlights"):
        result.pop("highlights", None)


def _finalize_parsed_item(
    result: ParsedItem,
    state: _ItemParseState,
) -> ParsedItem:
    if state.sockets is not None:
        result["sockets"] = state.sockets
    res_totals, highlights, rune_mods = _collect_mod_stats(state.mods)
    non_zero_res = _non_zero_resistances(res_totals)
    if non_zero_res:
        result["resistances"] = non_zero_res
    result["dps"] = _build_dps_block(state)
    if highlights:
        result["highlights"] = highlights
    if rune_mods:
        result["rune_mods"] = rune_mods
    if state.sockets:
        result["empty_sockets"] = max(0, state.sockets - len(rune_mods))
    _strip_empty_sections(result)
    return result


def parse_single_item(raw_text: str) -> ParsedItem:
    """Deterministically parse a single PoE 2 Ctrl+C item block and compute exact DPS & key stats."""
    sections = _split_item_sections(raw_text)
    if not sections:
        return {"error": "Empty item text.", "dps": {}}
    item_class, rarity, name, base_type = _parse_header(sections[0])
    state = _ItemParseState()
    _parse_body_sections(sections[1:], state)
    result: ParsedItem = {
        "item_class": item_class,
        "rarity": rarity,
        "name": name,
        "base_type": base_type,
        "item_level": state.item_level,
        "quality": state.quality,
        "properties": state.properties,
        "dps": {},
        "defences": state.defences,
        "resistances": {},
        "highlights": {},
        "mods": state.mods,
    }
    return _finalize_parsed_item(result, state)


def _find_typed_end(lines: list[str], last_sep: int) -> int:
    end = len(lines)
    if all(line.strip() for line in lines[: last_sep + 2]):
        end = next((i for i in range(last_sep + 1, len(lines)) if not lines[i].strip()), end)
    return next((i for i in range(last_sep + 1, end) if _QUESTION_RE.search(lines[i])), end)


def split_typed_text(item_text: str) -> tuple[str, str]:
    """``(item, words the user typed under it)``.

    The game copies an item without blank lines, so a blank line after its last section ends it; so
    does a question on the next line, which no mod looks like. An item that has blank lines all
    through it (pasted from a web page) is kept whole.
    """
    lines = item_text.replace("\r\n", "\n").strip().split("\n")
    last_sep = max((i for i, line in enumerate(lines) if line.strip() == SECTION_SEP), default=-1)
    if last_sep < 0:
        return "\n".join(lines), ""
    end = _find_typed_end(lines, last_sep)
    return "\n".join(lines[:end]).strip(), "\n".join(lines[end:]).strip()


def _split_item_chunks(normalized: str) -> list[str]:
    # Split when multiple items are pasted sequentially (any known Item Class header label)
    item_class_labels, _ = _known_header_labels()
    escaped = "|".join(re.escape(lbl) for lbl in sorted(item_class_labels, key=len, reverse=True))
    split_pattern = rf"(?=(?:^|\n)(?:{escaped})\s*[:：])"
    return re.split(split_pattern, normalized, flags=re.IGNORECASE)


def _parse_chunk(raw_chunk: str) -> tuple[str, ParsedItem] | None:
    chunk, _typed = split_typed_text(raw_chunk)
    if not chunk or not is_poe_item_text(chunk):
        return None
    parsed = parse_single_item(chunk)
    return None if "error" in parsed else (chunk, parsed)


def parse_poe2_items_with_text(raw_text: str) -> list[tuple[str, ParsedItem]]:
    """``(item text, parsed item)`` for each PoE 2 Ctrl+C item block pasted together."""
    normalized = raw_text.replace("\r\n", "\n").strip()
    if not normalized:
        return []
    items = [entry for chunk in _split_item_chunks(normalized) if (entry := _parse_chunk(chunk)) is not None]
    if not items and is_poe_item_text(normalized):
        fallback = _parse_chunk(normalized)
        if fallback is not None:
            items.append(fallback)
    return items


def parse_poe2_items(raw_text: str) -> list[ParsedItem]:
    """Parse one or more PoE 2 Ctrl+C item blocks pasted together."""
    return [parsed for _text, parsed in parse_poe2_items_with_text(raw_text)]
