"""Add or refresh one UI language in the gem, passive, class and item name texts in data/.

The four files map a UI language code ('ja', 'ko', ...) to the game's own text:

    gem_text.json      names         English skill name -> local    (ActiveSkills.DisplayedName)
                       descriptions  English text -> local          (ActiveSkills.Description,
                                                                     GemEffects.SupportText)
                       stats         [local template, English template]
                                     (gem_stat_descriptions.csd + skill_stat_descriptions.csd)
    passive_text.json  names         English node name -> local     (PassiveSkills.Name; the
                                     English side keeps its raw markup, as tree.json has it)
                       stats         [local template, English template]
                                     (passive_skill_stat_descriptions.csd, and the texts of
                                     several lines in stat_descriptions.csd)
    class_text.json    English class or ascendancy name -> local   (Characters.Name, Ascendancy.Name)
    name_text.json     formats       how rare and magic names are put together (ClientStrings)
                       first, second words of a rare name          (Words, word lists 1 and 2)
                       prefixes, suffixes  of a magic name         (Mods.Name)
                       bases         English base type -> [local, grammatical form]
                                     (BaseItemTypes; words keep their <if:MS>{..} variants)

Text the game leaves untranslated (local == English) is left out. When one English text has
several translations the first row wins for gems and the last one for passive nodes, as in the
languages already in the files. Only the requested language is replaced, every other
language is written back as it was read.

Input is the export described in update_item_translations.py, with these entries added to its
config.json (and the language in "translations"):

    "files": [
      "data/statdescriptions/skill_stat_descriptions.csd",
      "data/statdescriptions/gem_stat_descriptions.csd",
      "data/statdescriptions/passive_skill_stat_descriptions.csd"
    ],
    "tables": [
      {"name": "ActiveSkills", "columns": ["Id", "DisplayedName", "Description"]},
      {"name": "GemEffects", "columns": ["Id", "SupportText"]},
      {"name": "PassiveSkills", "columns": ["Id", "Name"]},
      {"name": "Characters", "columns": ["Id", "Name"]},
      {"name": "Ascendancy", "columns": ["Id", "Name"]},
      {"name": "Words", "columns": ["Wordlist", "Text2", "Inflection"]},
      {"name": "Mods", "columns": ["Name", "GenerationType", "Domain"]},
      {"name": "BaseItemTypes", "columns": ["Id", "Name", "Inflection"]},
      {"name": "ClientStrings", "columns": ["Id", "Text"]}
    ]

then, from backend/:

    python scripts/update_gem_passive_text.py --export-dir <that folder> --language Korean --code ko

``--out-dir`` writes the four files somewhere else (to compare a regenerated language first).
"""

from __future__ import annotations

import argparse
import functools
import json
import re
from pathlib import Path

from update_item_translations import DATA_DIR, clean_game_text, parse_stat_descriptions


def _read_csd(export: Path, name: str) -> str:
    raw = (export / "files" / f"data@statdescriptions@{name}.csd").read_bytes()
    is_utf16 = raw[:2] == b"\xff\xfe" or raw[1:2] == b"\x00"
    text = raw.decode("utf-16-le") if is_utf16 else raw.decode("utf-8")
    return text.lstrip("\ufeff")


def _stats(
    export: Path, language: str, names: tuple[str, ...], multiline_from: tuple[str, ...] = ()
) -> list[list[str]]:
    """Unique [local, English] templates of the files, longest English text first.

    ``multiline_from`` names files of which only the texts of several lines are wanted.
    """
    reader = functools.partial(_read_csd, export)
    single_blobs = list(map(reader, names))
    multi_blobs = list(map(reader, multiline_from))

    seen: dict[tuple[str, str], None] = {}
    for blob in single_blobs:
        for local, en in parse_stat_descriptions(blob, language)[0]:
            seen.setdefault((local, en))
    for blob in multi_blobs:
        for local, en in parse_stat_descriptions(blob, language, multiline=True)[0]:
            if "\n" in en:
                seen.setdefault((local, en))
    return [list(pair) for pair in sorted(seen, key=lambda p: -len(p[1]))]


def _load_table_rows(export: Path, language: str, table: str) -> list[tuple[dict[str, object], dict[str, object]]]:
    en_rows = json.loads((export / "tables" / "English" / f"{table}.json").read_text(encoding="utf-8"))
    local_rows = json.loads((export / "tables" / language / f"{table}.json").read_text(encoding="utf-8"))
    if len(en_rows) != len(local_rows):
        raise SystemExit(f"{table}: English and {language} have a different number of rows")
    return list(zip(en_rows, local_rows, strict=True))


def _extract_translated_pair(
    en_row: dict[str, object],
    local_row: dict[str, object],
    column: str,
    *,
    raw_names: bool,
) -> tuple[str, str] | None:
    en = str(en_row.get(column) or "").strip()
    if not raw_names:
        en = clean_game_text(en)
    local = clean_game_text(str(local_row.get(column) or ""))
    if not en or not local or en == local:
        return None
    return en, local


def _texts(export: Path, language: str, table: str, column: str) -> dict[str, str]:
    """English -> local text of one table column; the rows of both exports line up."""
    raw_names = table == "PassiveSkills"  # looked up with the names of tree.json, markup included
    out: dict[str, str] = {}
    for a, b in _load_table_rows(export, language, table):
        pair = _extract_translated_pair(a, b, column, raw_names=raw_names)
        if pair is None:
            continue
        if raw_names:
            out[pair[0]] = pair[1]
        else:
            out.setdefault(pair[0], pair[1])
    return out


def build_gems(export: Path, language: str) -> dict[str, object]:
    descriptions = _texts(export, language, "ActiveSkills", "Description")
    for en, local in _texts(export, language, "GemEffects", "SupportText").items():
        descriptions.setdefault(en, local)
    return {
        "names": _texts(export, language, "ActiveSkills", "DisplayedName"),
        "descriptions": descriptions,
        "stats": _stats(export, language, ("gem_stat_descriptions", "skill_stat_descriptions")),
    }


def build_passives(export: Path, language: str) -> dict[str, object]:
    return {
        "names": _texts(export, language, "PassiveSkills", "Name"),
        # The other passive stats come from item_text_<language>.json, which has single lines only
        "stats": _stats(
            export,
            language,
            ("passive_skill_stat_descriptions",),
            multiline_from=("passive_skill_stat_descriptions", "stat_descriptions"),
        ),
    }


def build_classes(export: Path, language: str) -> dict[str, str]:
    names = _texts(export, language, "Characters", "Name") | _texts(export, language, "Ascendancy", "Name")
    return {en: local for en, local in names.items() if "UNUSED" not in en}


_NAME_FORMATS = {
    "rare": "RareNameFormat2Words",
    "prefix": "MagicNamePrefix",
    "suffix": "MagicNameSuffix",
    "both": "MagicNamePrefixSuffix",
}
_WEARABLE = re.compile(r"/Items/(Armours?|Weapons?|Rings?|Amulets?|Belts?|Flasks?|Quivers?|Jewels?|Charms?)/", re.I)
_MONSTER_DOMAIN = 3
_MOD_KIND_BY_GEN = {1: "prefixes", 2: "suffixes"}


def _collect_rare_words(rows: list[tuple[dict[str, object], dict[str, object]]]) -> tuple[dict[str, object], dict[str, object]]:
    first: dict[str, object] = {}
    second: dict[str, object] = {}
    for en, local in rows:
        word = str(en["Text2"]).strip()
        if not word:
            continue
        if en["Wordlist"] == 1:
            first.setdefault(word, local["Text2"])
        elif en["Wordlist"] == 2:
            second.setdefault(word, [local["Text2"], local["Inflection"]])
    return first, second


def _collect_magic_affixes(rows: list[tuple[dict[str, object], dict[str, object]]]) -> tuple[dict[str, object], dict[str, object]]:
    buckets: dict[str, dict[str, object]] = {"prefixes": {}, "suffixes": {}}
    # Mods of domain 1 (items) first: flask, charm and jewel mods can reuse a name
    ordered = sorted(rows, key=lambda row: int(str(row[0]["Domain"])))
    for en, local in ordered:
        kind = _MOD_KIND_BY_GEN.get(int(str(en["GenerationType"])))
        name = str(en["Name"]).strip()
        if kind and name and en["Domain"] != _MONSTER_DOMAIN:
            buckets[kind].setdefault(name, local["Name"])
    return buckets["prefixes"], buckets["suffixes"]


def _collect_wearable_bases(rows: list[tuple[dict[str, object], dict[str, object]]]) -> dict[str, object]:
    bases: dict[str, object] = {}
    for en, local in rows:
        name = str(en["Name"]).strip()
        if name and _WEARABLE.search(str(en["Id"])):
            bases.setdefault(name, [local["Name"], local["Inflection"]])
    return bases


def build_names(export: Path, language: str) -> dict[str, object]:
    strings = {str(en["Id"]): local["Text"] for en, local in _load_table_rows(export, language, "ClientStrings")}
    first, second = _collect_rare_words(_load_table_rows(export, language, "Words"))
    prefixes, suffixes = _collect_magic_affixes(_load_table_rows(export, language, "Mods"))
    bases = _collect_wearable_bases(_load_table_rows(export, language, "BaseItemTypes"))
    return {
        "formats": {key: strings[name] for key, name in _NAME_FORMATS.items()},
        "first": first,
        "second": second,
        "prefixes": prefixes,
        "suffixes": suffixes,
        "bases": bases,
    }


def _merge_and_write_file(filename: str, code: str, entry: dict[str, object] | dict[str, str], out_dir: Path) -> None:
    data = json.loads((DATA_DIR / filename).read_text(encoding="utf-8"))
    data[code] = entry
    out = out_dir / filename
    out.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {out} [{code}]: {len(entry)} entries")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export-dir", required=True, type=Path)
    ap.add_argument("--language", required=True, help="language name in the export, e.g. Korean")
    ap.add_argument("--code", required=True, help="UI language code, e.g. ko")
    ap.add_argument("--out-dir", type=Path, default=DATA_DIR)
    args = ap.parse_args()
    # Build all before writing any
    gems = build_gems(args.export_dir, args.language)
    passives = build_passives(args.export_dir, args.language)
    classes = build_classes(args.export_dir, args.language)
    names = build_names(args.export_dir, args.language)

    _merge_and_write_file("gem_text.json", args.code, gems, args.out_dir)
    _merge_and_write_file("passive_text.json", args.code, passives, args.out_dir)
    _merge_and_write_file("class_text.json", args.code, classes, args.out_dir)
    _merge_and_write_file("name_text.json", args.code, names, args.out_dir)


if __name__ == "__main__":
    main()
