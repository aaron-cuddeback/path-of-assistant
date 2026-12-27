"""Build data/item_text_<lang>.json: the game's own <lang> -> English item text.

The overlay uses it to turn a Ctrl+C copy from a non-English client into the English
text Path of Building 2 reads, instantly and without asking an LLM.

Input is an export made with SnosMe's `pathofexile-dat` (npm) from your PoE 2 install.
In an empty folder, create config.json:

    {
      "steam": "C:\\\\Program Files (x86)\\\\Steam\\\\steamapps\\\\common\\\\Path of Exile 2",
      "files": ["data/statdescriptions/stat_descriptions.csd"],
      "translations": ["English", "Turkish"],
      "tables": [
        {"name": "BaseItemTypes", "columns": ["Id", "Name"]},
        {"name": "ItemClasses", "columns": ["Id", "Name"]},
        {"name": "Words", "columns": ["Text", "Text2"]},
        {"name": "ClientStrings", "columns": ["Id", "Text"]}
      ]
    }

run `npx pathofexile-dat` there, then:

    python scripts/update_item_translations.py --export-dir <that folder> [--language Turkish]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

_TEXT_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
_MARKUP_PIPE_RE = re.compile(r"\[[^\]|]*\|([^\]]*)\]")
_MARKUP_RE = re.compile(r"\[([^\]|]*)\]")
_POSSESSIVE_RE = re.compile(r"<if:[^>]*>\{[^}]*\}<else>\{([^}]*)\}")
_TAG_RE = re.compile(r"<[^>]*>\{([^}]*)\}")

# Property / header labels that appear on a Ctrl+C copy (ClientStrings ids).
LABEL_PREFIXES = ("ItemDisplay",)
LABEL_IDS = {
    "ItemRequirementsLabel", "Level", "SupportGemCountShortStrength", "SupportGemCountShortDexterity",
    "SupportGemCountShortIntelligence", "EssenceCorrupted", "SortMethodQuality",
}
# The two header labels of every copy. They win when another label has the same text: Korean
# writes '아이템 희귀도' for both 'Rarity' and the waystone's 'Item Rarity'.
HEADER_LABEL_IDS = {"ItemDisplayStringClass", "ItemDisplayStringRarity"}
# Defence labels the game takes from elsewhere; same wording as app/item_parser.py knows them.
EXTRA_LABELS = {
    "Turkish": {"Kaçınma Puanı": "Evasion Rating", "Kaçınma": "Evasion Rating", "Blok Şansı": "Block chance", "Ruh": "Spirit"},
    # Words the Spanish client writes inside displayed values where the English client keeps
    # the '(augmented)' / '(rune)' / '(implicit)' spellings (see item_text_table.MOD_TAGS).
    "Spanish": {
        "aumentado": "augmented",
        "runa": "rune",
        "implícito": "implicit",
        "encantamiento": "enchant",
        "fracturado": "fractured",
        "profanado": "desecrated",
        "fabricado": "crafted",
    },
    "Traditional Chinese": {
        "普通": "Normal",
        "護甲": "Armour",
        "固定": "implicit",
        "符文": "rune",
        "附魔": "enchant",
        "破裂": "fractured",
        "已破裂": "fractured",
        "褻瀆": "desecrated",
        "已褻瀆": "desecrated",
        "工藝": "crafted",
        "已工藝": "crafted",
        "已強化": "augmented",
        "強化": "augmented",
    },
    "French": {
        "Corrompu": "Corrupted",
        "augmenté": "augmented",
        "augmentée": "augmented",
        "rune": "rune",
        "implicite": "implicit",
        "enchanté": "enchant",
        "enchantement": "enchant",
        "fracturé": "fractured",
        "fracturée": "fractured",
        "profané": "desecrated",
        "profanée": "desecrated",
        "fabriqué": "crafted",
        "artisanat": "crafted",
    },
    "Portuguese": {
        "aumentado": "augmented",
        "runa": "rune",
        "implícito": "implicit",
        "encantamento": "enchant",
        "encantado": "enchant",
        "fraturado": "fractured",
        "profanado": "desecrated",
        "criado": "crafted",
        "fabricado": "crafted",
    },
    "Japanese": {
        "強化": "augmented",
        "強化済み": "augmented",
        "暗黙": "implicit",
        "ルーン": "rune",
        "エンチャント": "enchant",
        "フラクチャー": "fractured",
        "冒涜": "desecrated",
        "クラフト": "crafted",
    },
    # Every word below is official text; the ClientStrings id (or table) it comes from is noted.
    # The game has no Korean word for the '(augmented)' tag, so none is listed. That a Korean
    # client localises the other tags on a copy is NOT confirmed: English ones work regardless.
    "Korean": {
        "요구사항": "Requirements",  # ItemPopupRequirements
        "복제": "Mirrored",  # ItemPopupMirrored
        "축성": "Sanctified",  # ItemPopupSanctified
        "두 번 타락": "Twice Corrupted",  # ItemPopupDoubleCorrupted
        "고정 속성": "implicit",  # UnifiedCraftingCategoryImplicit
        "룬": "rune",  # the word in the BaseItemTypes rune names
        "인챈트": "enchant",  # UnifiedCraftingCategoryEnchant
        "분열된": "fractured",  # ModDescriptionLineFractured
        "훼손된": "desecrated",  # ModDescriptionLineDesecrated
        "제작된": "crafted",  # ModDescriptionLineCrafted
    },
}


def clean_game_text(text: str) -> str:
    """'[Attack|Saldırı] hızında' -> 'Saldırı hızında'; '<if:possessive>{A}<else>{B}' -> 'B'."""
    text = _POSSESSIVE_RE.sub(r"\1", text or "")
    text = _TAG_RE.sub(r"\1", text)
    text = _MARKUP_PIPE_RE.sub(r"\1", text)
    text = _MARKUP_RE.sub(r"\1", text)
    return text.replace("\\n", "\n").strip()


def _read_quoted_texts(lines: list[str], start: int, count: int) -> list[str]:
    texts: list[str] = []
    n = len(lines)
    for offset in range(1, count + 1):
        idx = start + offset
        match = _TEXT_RE.search(lines[idx]) if idx < n else None
        texts.append(clean_game_text(match.group(1)) if match else "")
    return texts


def _read_description_blocks(lines: list[str], start: int) -> tuple[dict[str, list[str]], int]:
    blocks: dict[str, list[str]] = {}
    lang = "English"
    idx = start
    n = len(lines)
    while idx < n:
        line = lines[idx].strip()
        if not line:
            idx += 1
            continue
        if line.startswith("lang "):
            lang = line[5:].strip().strip('"')
            idx += 1
            continue
        if line.isdigit():
            count = int(line)
            blocks[lang] = _read_quoted_texts(lines, idx, count)
            idx += count + 1
            continue
        break
    return blocks, idx


def _is_valid_stat_pair(en: str, loc: str, *, multiline: bool) -> bool:
    if not en or not loc or en == loc:
        return False
    return multiline or "\n" not in (en + loc)


def _collect_stat_block(
    blocks: dict[str, list[str]],
    language: str,
    *,
    multiline: bool,
) -> tuple[list[list[str]], list[str]]:
    english = blocks.get("English")
    local = blocks.get(language)
    if not english:
        return [], []
    if local and len(english) == len(local):
        pairs = [
            [loc, en]
            for en, loc in zip(english, local, strict=False)
            if _is_valid_stat_pair(en, loc, multiline=multiline)
        ]
        return pairs, []
    if not local:
        return [], [en for en in english if en and "\n" not in en]
    return [], []


def parse_stat_descriptions(
    text: str, language: str, multiline: bool = False
) -> tuple[list[list[str]], list[str]]:
    """Pairs of [<language> template, English template] for every description variant, plus the
    English templates of stats the game has no <language> text for (the client shows them in English).

    Texts of several lines are left out unless ``multiline``: a copied item is read line by line,
    but the passive tree keeps such a stat as one text."""
    lines = text.replace("\r\n", "\n").split("\n")
    pairs: list[list[str]] = []
    english_only: list[str] = []
    idx = 0
    n = len(lines)
    while idx < n:
        if lines[idx].strip().split(" ")[0] != "description":
            idx += 1
            continue
        blocks, idx = _read_description_blocks(lines, idx + 2)
        block_pairs, block_en = _collect_stat_block(blocks, language, multiline=multiline)
        pairs.extend(block_pairs)
        english_only.extend(block_en)
    return pairs, english_only


def _paired_names(export: Path, table: str, column: str, language: str) -> dict[str, str]:
    en = json.loads((export / "tables" / "English" / f"{table}.json").read_text(encoding="utf-8"))
    loc = json.loads((export / "tables" / language / f"{table}.json").read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for a, b in zip(en, loc, strict=False):
        e = clean_game_text(str(a.get(column) or ""))
        local_val = clean_game_text(str(b.get(column) or ""))
        if not e or not local_val:
            continue
        if e != local_val and local_val not in out:
            out[local_val] = e
    return out


def _decode_csd_bytes(raw: bytes) -> str:
    is_utf16 = raw[:2] == b"\xff\xfe" or raw[1:2] == b"\x00"
    decoded = raw.decode("utf-16-le") if is_utf16 else raw.decode("utf-8")
    return decoded.lstrip("\ufeff")


def _dedupe_longest_first(stats: list[list[str]]) -> list[list[str]]:
    seen: set[tuple[str, str]] = set()
    unique: list[list[str]] = []
    for pair in stats:
        key = (pair[0], pair[1])
        if key not in seen:
            seen.add(key)
            unique.append(pair)
    unique.sort(key=lambda p: -len(p[0]))
    return unique


def _is_eligible_client_label(cid: str, en_text: str, loc_text: str) -> bool:
    if not (cid.startswith(LABEL_PREFIXES) or cid in LABEL_IDS):
        return False
    if not en_text or not loc_text or en_text == loc_text:
        return False
    return "{" not in en_text and len(en_text) < 60


def _build_client_labels(export: Path, language: str) -> dict[str, str]:
    en_cs = json.loads((export / "tables" / "English" / "ClientStrings.json").read_text(encoding="utf-8"))
    loc_cs = json.loads((export / "tables" / language / "ClientStrings.json").read_text(encoding="utf-8"))
    labels: dict[str, str] = {}
    for a, b in zip(en_cs, loc_cs, strict=False):
        cid = str(a.get("Id") or "")
        en_val = clean_game_text(str(a.get("Text") or ""))
        loc_val = clean_game_text(str(b.get("Text") or ""))
        if not _is_eligible_client_label(cid, en_val, loc_val):
            continue
        loc_clean = loc_val.rstrip(":： ").strip()
        en_clean = en_val.rstrip(":： ").strip()
        if cid in HEADER_LABEL_IDS:
            labels[loc_clean] = en_clean
        else:
            labels.setdefault(loc_clean, en_clean)
    for loc_extra, en_extra in EXTRA_LABELS.get(language, {}).items():
        labels.setdefault(loc_extra, en_extra)
    return labels


def build(export: Path, language: str) -> dict[str, object]:
    csd = export / "files" / "data@statdescriptions@stat_descriptions.csd"
    text = _decode_csd_bytes(csd.read_bytes())
    raw_stats, english_only = parse_stat_descriptions(text, language)
    stats = _dedupe_longest_first(raw_stats)
    labels = _build_client_labels(export, language)
    return {
        "language": language,
        "source": "PoE 2 game data (stat_descriptions.csd, BaseItemTypes, ItemClasses, Words, ClientStrings)",
        "stats": stats,
        "english_only_stats": sorted(set(english_only), key=lambda t: -len(t)),
        "item_classes": _paired_names(export, "ItemClasses", "Name", language),
        "base_types": _paired_names(export, "BaseItemTypes", "Name", language),
        "words": _paired_names(export, "Words", "Text2", language),
        "labels": labels,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export-dir", required=True, type=Path)
    ap.add_argument("--language", default="Turkish")
    args = ap.parse_args()
    data = build(args.export_dir, args.language)
    slug = "_".join(args.language.lower().split())
    out = DATA_DIR / f"item_text_{slug}.json"
    out.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {out} ({args.language})")


if __name__ == "__main__":
    main()
