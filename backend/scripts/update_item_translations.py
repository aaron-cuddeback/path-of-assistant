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
    i = 0
    n = len(lines)
    while i < n:
        if lines[i].strip().split(" ")[0] != "description":
            i += 1
            continue
        i += 2  # 'description' and the stat id line
        blocks: dict[str, list[str]] = {}
        lang = "English"
        while i < n:
            line = lines[i].strip()
            if not line:
                i += 1
                continue
            if line.startswith("lang "):
                lang = line[5:].strip().strip('"')
                i += 1
                continue
            if not line.isdigit():
                break
            count = int(line)
            texts = []
            for j in range(1, count + 1):
                m = _TEXT_RE.search(lines[i + j]) if i + j < n else None
                texts.append(clean_game_text(m.group(1)) if m else "")
            blocks[lang] = texts
            i += count + 1
        english, local = blocks.get("English"), blocks.get(language)
        if english and local and len(english) == len(local):
            for en, loc in zip(english, local):
                if en and loc and en != loc and (multiline or "\n" not in en + loc):
                    pairs.append([loc, en])
        elif english and not local:
            english_only.extend(en for en in english if en and "\n" not in en)
    return pairs, english_only


def _paired_names(export: Path, table: str, column: str, language: str) -> dict[str, str]:
    en = json.loads((export / "tables" / "English" / f"{table}.json").read_text(encoding="utf-8"))
    loc = json.loads((export / "tables" / language / f"{table}.json").read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for a, b in zip(en, loc):
        e, l = clean_game_text(str(a.get(column) or "")), clean_game_text(str(b.get(column) or ""))
        if e and l and e != l and l not in out:
            out[l] = e
    return out


def build(export: Path, language: str) -> dict:
    csd = export / "files" / "data@statdescriptions@stat_descriptions.csd"
    raw = csd.read_bytes()
    text = raw.decode("utf-16-le") if raw[:2] == b"\xff\xfe" or raw[1:2] == b"\x00" else raw.decode("utf-8")
    stats, english_only = parse_stat_descriptions(text.lstrip("\ufeff"), language)
    # Dedupe, longest first so a more specific template wins over a shorter one.
    seen: set[tuple[str, str]] = set()
    stats = [p for p in stats if not (tuple(p) in seen or seen.add(tuple(p)))]
    stats.sort(key=lambda p: -len(p[0]))

    en_cs = json.loads((export / "tables" / "English" / "ClientStrings.json").read_text(encoding="utf-8"))
    loc_cs = json.loads((export / "tables" / language / "ClientStrings.json").read_text(encoding="utf-8"))
    labels: dict[str, str] = {}
    for a, b in zip(en_cs, loc_cs):
        cid = str(a.get("Id") or "")
        if not (cid.startswith(LABEL_PREFIXES) or cid in LABEL_IDS):
            continue
        e, l = clean_game_text(str(a.get("Text") or "")), clean_game_text(str(b.get("Text") or ""))
        if e and l and e != l and "{" not in e and len(e) < 60:
            l, e = l.rstrip(":： ").strip(), e.rstrip(":： ").strip()
            if cid in HEADER_LABEL_IDS:
                labels[l] = e
            else:
                labels.setdefault(l, e)

    for loc, en in EXTRA_LABELS.get(language, {}).items():
        labels.setdefault(loc, en)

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
    print(
        f"Wrote {out}: {len(data['stats'])} mod templates ({len(data['english_only_stats'])} English-only), {len(data['base_types'])} base types, "
        f"{len(data['item_classes'])} item classes, {len(data['words'])} words, {len(data['labels'])} labels"
    )


if __name__ == "__main__":
    main()
