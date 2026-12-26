from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

SECTION_SEP = "--------"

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


def add_mod_resistances(mod: str, totals: dict[str, int]) -> None:
    """Add what one mod gives or takes to ``totals`` (fire, cold, lightning, chaos)."""
    for key, pattern in RES_PATTERNS.items():
        m = pattern.search(mod)
        if m:
            for elem in ("fire", "cold", "lightning") if key == "all_elemental" else (key,):
                totals[elem] += int(m.group(m.lastindex))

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


def _avg_ranges(text: str) -> float:
    total = 0.0
    for low, high in RANGE_RE.findall(text):
        total += (float(low) + float(high)) / 2.0
    return total


def normalise_property_number(text: str) -> str:
    """'1,29' -> '1.29' and '1,234' -> '1234' in a property value (never used on mod lines)."""
    return _DECIMAL_COMMA_RE.sub(".", _THOUSANDS_COMMA_RE.sub("", text))


def _extract_first_float(text: str) -> float | None:
    """First number of a property value such as 'Attacks per Second: 1,29 (augmented)'."""
    match = NUMBER_RE.search(normalise_property_number(text))
    return float(match.group(1)) if match else None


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


NOT_AN_ITEM_MESSAGE = (
    "This is not Path of Exile 2 item text. Hover the item in game, press Ctrl+C and paste the copied text."
)


# A 'Label: value' line whose value has a number: 'Item Level: 79', 'Stack Size: 3/20'
_NUMERIC_LABEL_RE = re.compile(r"^[^:：]{1,40}[:：].*\d")
_COLONS = (":", "：")


@lru_cache(maxsize=1)
def _known_header_labels() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Lower-cased (Item Class labels, Rarity labels) of every client language that is known.

    The lists above plus the game's own text tables (``backend/data/item_text_<language>.json``).
    """
    item_class = {p.rstrip(":").lower() for p in ITEM_CLASS_PREFIXES}
    rarity = {p.rstrip(":").lower() for p in RARITY_PREFIXES}
    try:
        from app.item_text_table import DATA_DIR, load_table

        for path in sorted(DATA_DIR.glob("item_text_*.json")):
            table = load_table(path.stem[len("item_text_"):])
            for local, english in (table.labels if table else {}).items():
                if english == "Item Class":
                    item_class.add(local.lower())
                elif english == "Rarity":
                    rarity.add(local.lower())
    except Exception:  # a missing or broken table leaves the built-in labels
        pass
    return tuple(sorted(item_class)), tuple(sorted(rarity))


def _has_label(line: str, labels: tuple[str, ...]) -> bool:
    """True when the line is '<one of the labels>: <value>'."""
    low = line.lower()
    for label in labels:
        if low.startswith(label):
            rest = low[len(label):].lstrip()
            if rest[:1] in _COLONS and rest[1:].strip():
                return True
    return False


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
    header = [ln.strip() for ln in sections[0].split("\n") if ln.strip()]
    if len(header) < 2 or any("://" in ln for ln in header[:2]):
        return False
    item_class_labels, rarity_labels = _known_header_labels()
    if _has_label(header[0], item_class_labels):
        labels = 2 if _has_label(header[1], rarity_labels) or _HEADER_LABEL_RE.match(header[1]) else 1
        return len(header) > labels
    if _has_label(header[0], rarity_labels):
        return True
    if _has_label(header[1], rarity_labels) and _HEADER_LABEL_RE.match(header[0]):
        return len(header) > 2
    # Unknown language: nothing but the exact shape of the game's copy
    if not (3 <= len(header) <= 4 and len(sections) >= 3):
        return False
    if not all(_HEADER_LABEL_RE.match(ln) for ln in header[:2]):
        return False
    if any(colon in ln for ln in header[2:] for colon in _COLONS):
        return False
    return any(_NUMERIC_LABEL_RE.match(ln.strip()) for part in sections[1:] for ln in part.split("\n"))


def parse_single_item(raw_text: str) -> dict[str, Any]:
    """Deterministically parse a single PoE 2 Ctrl+C item block and compute exact DPS & key stats."""
    cleaned = raw_text.strip().replace("\r\n", "\n")
    sections = [
        [
            strip_advanced_copy(line)
            for line in part.strip().split("\n")
            if line.strip() and not ADVANCED_HEADER_RE.match(line)
        ]
        for part in cleaned.split(SECTION_SEP)
        if part.strip()
    ]

    if not sections:
        return {"error": "Empty item text."}

    result: dict[str, Any] = {
        "item_class": None,
        "rarity": None,
        "name": None,
        "base_type": None,
        "item_level": None,
        "quality": 0,
        "properties": {},
        "dps": {},
        "defences": {},
        "resistances": {},
        "highlights": {},
        "mods": [],
    }

    # Section 0: Header (Item Class, Rarity, Name, Base Type)
    header = sections[0]
    item_class_labels, rarity_labels = _known_header_labels()
    remaining_header: list[str] = []
    for line in header:
        if _has_label(line, item_class_labels):
            result["item_class"] = re.split(r"[:：]", line, maxsplit=1)[1].strip()
        elif _has_label(line, rarity_labels):
            raw_rarity = re.split(r"[:：]", line, maxsplit=1)[1].strip()
            result["rarity"] = RARITY_NORMALIZE.get(raw_rarity.lower(), raw_rarity)
        else:
            remaining_header.append(line)

    if len(remaining_header) >= 2:
        result["name"] = remaining_header[0]
        result["base_type"] = remaining_header[1]
    elif len(remaining_header) == 1:
        result["name"] = remaining_header[0]
        result["base_type"] = remaining_header[0]

    phys_avg = 0.0
    fire_avg = 0.0
    cold_avg = 0.0
    lightning_avg = 0.0
    untyped_ele_avg = 0.0
    chaos_avg = 0.0
    aps: float | None = None
    crit_chance: float | None = None

    # Parse remaining sections
    for section in sections[1:]:
        is_meta_section = False
        section_mods: list[str] = []

        for line in section:
            if line.startswith(("Quality:", "Kalite:")):
                val = _extract_first_float(line)
                if val is not None:
                    result["quality"] = int(val)
                is_meta_section = True
            elif line.startswith(("Physical Damage:", "Fiziksel Hasar:")):
                phys_avg = _avg_ranges(line)
                result["properties"]["physical_damage"] = line.split(":", 1)[1].strip()
                is_meta_section = True
            elif line.startswith(("Fire Damage:", "Ateş Hasarı:")):
                fire_avg += _avg_ranges(line)
                result["properties"]["fire_damage"] = line.split(":", 1)[1].strip()
                is_meta_section = True
            elif line.startswith(("Cold Damage:", "Soğuk Hasarı:")):
                cold_avg += _avg_ranges(line)
                result["properties"]["cold_damage"] = line.split(":", 1)[1].strip()
                is_meta_section = True
            elif line.startswith(("Lightning Damage:", "Yıldırım Hasarı:")):
                lightning_avg += _avg_ranges(line)
                result["properties"]["lightning_damage"] = line.split(":", 1)[1].strip()
                is_meta_section = True
            elif line.startswith(("Elemental Damage:", "Elemental Hasar:")):
                untyped_ele_avg += _avg_ranges(line)
                result["properties"]["elemental_damage"] = line.split(":", 1)[1].strip()
                is_meta_section = True
            elif line.startswith(("Chaos Damage:", "Kaos Hasarı:")):
                chaos_avg += _avg_ranges(line)
                result["properties"]["chaos_damage"] = line.split(":", 1)[1].strip()
                is_meta_section = True
            elif line.startswith(("Attacks per Second:", "Saniye Başına Saldırı:")):
                aps = _extract_first_float(line.split(":", 1)[1])
                if aps is not None:
                    result["properties"]["attacks_per_second"] = aps
                is_meta_section = True
            elif line.startswith(
                (
                    "Critical Hit Chance:",
                    "Critical Strike Chance:",
                    "Kritik Vuruş Şansı:",
                )
            ):
                crit_chance = _extract_first_float(line.split(":", 1)[1])
                if crit_chance is not None:
                    result["properties"]["critical_hit_chance_pct"] = crit_chance
                is_meta_section = True
            elif line.startswith(tuple(DEFENCE_PREFIX_MAP.keys())):
                label_prefix = next(
                    p for p in DEFENCE_PREFIX_MAP if line.startswith(p)
                )
                raw_val = line.split(":", 1)[1]
                num = _extract_first_float(raw_val)
                if num is not None:
                    result["defences"][DEFENCE_PREFIX_MAP[label_prefix]] = num
                is_meta_section = True
            elif line.startswith(("Item Level:", "Eşya Seviyesi:")):
                val = _extract_first_float(line)
                if val is not None:
                    result["item_level"] = int(val)
                is_meta_section = True
            elif line.startswith(("Sockets:", "Yuvalar:", "Yuva:")):
                raw_sockets = line.split(":", 1)[1].strip()
                if raw_sockets:
                    result["sockets"] = len(re.findall(r"[A-Za-z]+", raw_sockets))
                is_meta_section = True
            elif line.startswith(
                (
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
            ):
                is_meta_section = True
            elif line.lower() in {
                "corrupted",
                "unidentified",
                "mirrored",
                "yozlaşmış",
                "tanımlanmamış",
                "aynalanmış",
            }:
                result["properties"][line.lower()] = True
                is_meta_section = True
            else:
                section_mods.append(line)

        if not is_meta_section and section_mods:
            # Skip pure flavor text sections on Unique items (usually quoted or no numbers & after mods)
            result["mods"].extend(section_mods)

    # Exact deterministic weapon DPS calculations (including per-element breakdown)
    ele_avg = fire_avg + cold_avg + lightning_avg + untyped_ele_avg
    if aps and (phys_avg > 0 or ele_avg > 0 or chaos_avg > 0):
        pdps = round(phys_avg * aps, 2)
        edps = round(ele_avg * aps, 2)
        cdps = round(chaos_avg * aps, 2)
        total_dps = round(pdps + edps + cdps, 2)
        dps_block: dict[str, Any] = {
            "physical_dps": pdps,
            "elemental_dps": edps,
            "chaos_dps": cdps,
            "total_dps": total_dps,
            "attacks_per_second": aps,
            "critical_hit_chance_pct": crit_chance,
        }
        if fire_avg > 0:
            dps_block["fire_dps"] = round(fire_avg * aps, 2)
        if cold_avg > 0:
            dps_block["cold_dps"] = round(cold_avg * aps, 2)
        if lightning_avg > 0:
            dps_block["lightning_dps"] = round(lightning_avg * aps, 2)
        result["dps"] = dps_block

    # Aggregate resistances & key highlights from mods, and separate rune mods for UI display
    res_totals = {"fire": 0, "cold": 0, "lightning": 0, "chaos": 0}
    highlights: dict[str, int] = {}
    rune_mods: list[str] = []

    for mod in result["mods"]:
        if re.search(r"\((?:rune|r[uü]n)\)\s*$", mod, re.IGNORECASE):
            cleaned_rune = re.sub(r"\s*\((?:rune|r[uü]n)\)\s*$", "", mod, flags=re.IGNORECASE).strip()
            if cleaned_rune:
                rune_mods.append(cleaned_rune)
        if mod.startswith(UNCOUNTED_MOD_PREFIXES):
            # 'Bonded: +40 to maximum Life (rune)': a rune's Bonded stat only works with the passive
            # that grants Bonded modifiers, so it is listed but not counted. PoB2 knows the character.
            continue
        add_mod_resistances(mod, res_totals)

        for stat_key, pattern in HIGHLIGHT_PATTERNS.items():
            m = pattern.search(mod)
            if m:
                highlights[stat_key] = highlights.get(stat_key, 0) + int(m.group(1))

    non_zero_res = {k: v for k, v in res_totals.items() if v}
    if non_zero_res:
        non_zero_res["total_elemental_res"] = (
            res_totals["fire"] + res_totals["cold"] + res_totals["lightning"]
        )
        result["resistances"] = non_zero_res

    if highlights:
        result["highlights"] = highlights
    if rune_mods:
        result["rune_mods"] = rune_mods
    if result.get("sockets"):
        result["empty_sockets"] = max(0, int(result["sockets"]) - len(rune_mods))

    # Clean empty dicts so tool output stays compact for Claude
    for key in ("properties", "dps", "defences", "resistances", "highlights"):
        if not result[key]:
            result.pop(key, None)

    return result


# A question mark, or the Turkish question particle as a word of its own ("takayım mı", "iyi mi")
_QUESTION_RE = re.compile(r"\?|\bm[ıiuü](?:y[ıiuü][mz]|s[ıiuü]n(?:[ıiuü]z)?)?\b", re.IGNORECASE)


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
    end = len(lines)
    if all(line.strip() for line in lines[: last_sep + 2]):
        end = next((i for i in range(last_sep + 1, len(lines)) if not lines[i].strip()), end)
    end = next((i for i in range(last_sep + 1, end) if _QUESTION_RE.search(lines[i])), end)
    return "\n".join(lines[:end]).strip(), "\n".join(lines[end:]).strip()


def parse_poe2_items_with_text(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    """``(item text, parsed item)`` for each PoE 2 Ctrl+C item block pasted together."""
    normalized = raw_text.replace("\r\n", "\n").strip()
    if not normalized:
        return []

    # Split when multiple items are pasted sequentially (any known Item Class header label)
    item_class_labels, _ = _known_header_labels()
    split_pattern = (
        r"(?=(?:^|\n)(?:"
        + "|".join(re.escape(lbl) for lbl in sorted(item_class_labels, key=len, reverse=True))
        + r")\s*[:：])"
    )
    chunks = re.split(split_pattern, normalized, flags=re.IGNORECASE)
    items: list[tuple[str, dict[str, Any]]] = []
    for chunk in chunks:
        chunk, _typed = split_typed_text(chunk)
        if not chunk or not is_poe_item_text(chunk):
            continue
        parsed = parse_single_item(chunk)
        if "error" not in parsed:
            items.append((chunk, parsed))

    if not items and is_poe_item_text(normalized):
        text, _typed = split_typed_text(normalized)
        parsed = parse_single_item(text)
        if "error" not in parsed:
            items.append((text, parsed))

    return items


def parse_poe2_items(raw_text: str) -> list[dict[str, Any]]:
    """Parse one or more PoE 2 Ctrl+C item blocks pasted together."""
    return [parsed for _text, parsed in parse_poe2_items_with_text(raw_text)]
