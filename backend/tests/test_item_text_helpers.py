from __future__ import annotations

from pathlib import Path

from app._item_text_common import (
    Template,
    apply_templates_with_ranges,
    as_str_dict,
    as_str_list,
    as_str_pairs,
    build_reverse_templates,
    lookup_with_roman_tier,
    lower_same_length,
    lower_str_map,
    normalise_decimal_commas,
    read_json_object_dict,
    split_trailing_tags,
)
from app._item_text_reverse import (
    GemLocalizationTable,
    PassiveLocalizationTable,
    ReverseItemTextTable,
    _as_name_pairs,
    _entry_for_lang,
    _find_magic_match,
    _format_magic_match,
    _MagicMatch,
    _name_variant,
    _NameTable,
    _parse_name_table,
    _pick_variant,
)


def test_read_json_object_dict_variants(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    good.write_text('{"a": 1, "b": "two"}', encoding="utf-8")
    assert read_json_object_dict(good) == {"a": 1, "b": "two"}

    array_file = tmp_path / "arr.json"
    array_file.write_text("[1, 2, 3]", encoding="utf-8")
    assert read_json_object_dict(array_file) == {}

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert read_json_object_dict(bad) == {}

    assert read_json_object_dict(tmp_path / "missing.json") == {}


def test_json_guard_helpers() -> None:
    assert as_str_dict({"k": "v", "n": 1, 2: "x"}) == {"k": "v"}
    assert as_str_dict(["not", "a", "dict"]) == {}

    assert as_str_pairs([["a", "b"], ["c"], ["d", 4], ["e", "f", "extra"], "nope"]) == [
        ("a", "b"),
        ("e", "f"),
    ]
    assert as_str_pairs({"a": "b"}) == []

    assert as_str_list(["x", 1, "y", None]) == ["x", "y"]
    assert as_str_list("nope") == []

    assert lower_str_map({"labels": {"Armour": "Armour", "Evasion": "Evasion Rating"}}, "labels") == {
        "armour": "Armour",
        "evasion": "Evasion Rating",
    }


def test_text_normalisation_helpers() -> None:
    assert split_trailing_tags("12% increased Attack Speed (rune)") == ("12% increased Attack Speed", " (rune)")
    assert split_trailing_tags("+10 to Life (implicit) (fractured)") == ("+10 to Life", " (implicit) (fractured)")
    assert split_trailing_tags("(rune)") == ("(rune)", "")
    assert split_trailing_tags("plain line") == ("plain line", "")

    sample = (
        "Attacks per Second: 1,29\n"
        "Armour: 1,234\n"
        "暴擊率：5,5%\n"
        "+1,5 to something in mod line\n"
    )
    assert normalise_decimal_commas(sample) == (
        "Attacks per Second: 1.29\n"
        "Armour: 1,234\n"
        "暴擊率：5.5%\n"
        "+1,5 to something in mod line\n"
    )

    lowered = lower_same_length("İTEM")
    assert len(lowered) == len("İTEM")
    assert lowered == "item"


def test_template_matching_and_roll_ranges() -> None:
    tpl = Template("+{0}% to Fire Resistance", "{0:+}% Ateş Direnci")
    assert tpl.apply("+25% to Fire Resistance") == "+25% Ateş Direnci"
    assert tpl.apply("no match here") is None
    assert tpl.apply("+25% to Cold Resistance") is None

    neg_tpl = Template("{0}% to Chaos", "{0:+} Chaos")
    assert neg_tpl.apply("-12% to Chaos") == "-12 Chaos"

    missing_key = Template("foo {0}", "bar {1}")
    assert missing_key.apply("foo 7") is None

    dup = Template("Adds {0} to {0}", "Range {0}")
    assert dup.apply("Adds 5 to 5") == "Range 5"
    assert dup.apply("Adds 5 to 6") is None

    templates = build_reverse_templates([
        ("+{0}% to all Elemental Resistances", "Tüm Elemental Dirençlere %{0}"),
        ("same", "same"),
        ("", "empty"),
        ("only_one",),
    ])
    assert len(templates) == 1
    assert apply_templates_with_ranges(templates, "Tüm Elemental Dirençlere %12") == "+12% to all Elemental Resistances"
    assert (
        apply_templates_with_ranges(templates, "Tüm Elemental Dirençlere %(9-11)")
        == "+(9-11)% to all Elemental Resistances"
    )
    assert apply_templates_with_ranges(templates, "unmatched (1-2)") is None
    assert apply_templates_with_ranges(templates, "unmatched") is None


def test_lookup_with_roman_tier() -> None:
    names = {"martial tempo": "Dövüş Temposu"}
    assert lookup_with_roman_tier("Martial Tempo", names) == "Dövüş Temposu"
    assert lookup_with_roman_tier("Martial Tempo II", names) == "Dövüş Temposu II"
    assert lookup_with_roman_tier("Unknown II", names) is None

    exact = {"Martial Tempo": "Dövüş Temposu"}
    exact_lower = {"martial tempo": "Dövüş Temposu Lower"}
    assert lookup_with_roman_tier("Martial Tempo", exact, exact_lower) == "Dövüş Temposu"
    assert lookup_with_roman_tier("martial tempo III", exact, exact_lower) == "Dövüş Temposu Lower III"


def test_reverse_item_text_table() -> None:
    data: dict[str, object] = {
        "language": "turkish",
        "words": {"Kelime": "Shared"},
        "labels": {"Kaçınma": "Evasion Rating", "Zırh": "Armour"},
        "item_classes": {"Kasklar": "Helmets"},
        "base_types": {"Taban": "Shared", "Kısa Yay": "Shortbow"},
        "stats": [["Maksimum Cana +{0}", "+{0} to maximum Life"]],
    }
    table = ReverseItemTextTable(data)
    assert table.names["shared"] == "Taban"
    assert table.labels["evasion"] == "Kaçınma"
    assert table.localize_exact_name("") is None
    assert table.localize_exact_name("Shortbow") == "Kısa Yay"
    assert table.localize_name("") == ""
    assert table.localize_name("Shortbow") == "Kısa Yay"
    assert table.localize_name("Rapture Nails, Shortbow") == "Rapture Nails, Kısa Yay"
    assert table.localize_name("Unknown Item") == "Unknown Item"
    assert table.localize_stat("") == ""
    assert table.localize_stat("Evasion: 223") == "Kaçınma: 223"
    assert table.localize_stat("+45 to maximum Life (implicit)") == "Maksimum Cana +45 (implicit)"
    # Second lookup hits the cache cleanly
    assert table.localize_stat("+45 to maximum Life (implicit)") == "Maksimum Cana +45 (implicit)"
    assert table.localize_stat("Unknown: +5 to maximum Life") == "Unknown: +5 to maximum Life"
    assert table.localize_stat("Armour: +5 to maximum Life") == "Zırh: Maksimum Cana +5"


def test_fallback_passive_and_gem_tables() -> None:
    fallback = ReverseItemTextTable({
        "language": "turkish",
        "base_types": {"Shortbow TR": "Shortbow"},
        "stats": [["Fallback {0}", "Common {0}"]],
    })
    passive = PassiveLocalizationTable(
        names={"Beef": "Güçlü"},
        stats=[["+{0} Str", "+{0} to Strength"]],
        fallback=fallback,
    )
    assert passive.localize_name("") is None
    assert passive.localize_name("Beef") == "Güçlü"
    assert passive.localize_name("beef") == "Güçlü"
    assert passive.localize_stat("") == ""
    assert passive.localize_stat("+10 to Strength") == "+10 Str"
    assert passive.localize_stat("Common 3") == "Fallback 3"
    assert passive.localize_stat("Common 3") == "Fallback 3"

    gem = GemLocalizationTable(
        names={"Spark": "Kıvılcım"},
        descriptions={"Fires sparks": "Kıvılcım fırlatır"},
        stats=[],
        fallback=fallback,
    )
    assert gem.localize_exact_name("") is None
    assert gem.localize_exact_name("Spark II") == "Kıvılcım II"
    assert gem.localize_name("") is None
    assert gem.localize_name("Spark") == "Kıvılcım"
    assert gem.localize_name("Shortbow") == "Shortbow TR"
    assert gem.localize_name("Missing") is None
    assert gem.localize_description("") == ""
    assert gem.localize_description("fires sparks") == "Kıvılcım fırlatır"
    assert gem.localize_description("unknown") == "unknown"


def test_entry_for_lang_and_name_variants() -> None:
    assert _entry_for_lang(dict, "") is None
    assert _entry_for_lang(dict, "en") is None
    assert _entry_for_lang(lambda: {"xx": {"names": {}}}, "xx") == ({"names": {}}, None)
    assert _entry_for_lang(lambda: {"xx": {"names": {"a": "b"}}}, "XX") == ({"names": {"a": "b"}}, None)
    assert _entry_for_lang(lambda: {}, "xx") is None

    assert _as_name_pairs({"ok": ["a", "MS"], "bad": ["only"], 1: ["x", "y"]}) == {"ok": ("a", "MS")}
    assert _parse_name_table("nope") is None

    variants = {"MS": "Sonniger", "FS": "Sonnige", "MP": "NONEXISTENT", "else": "Sonnig"}
    assert _pick_variant(variants, "M") == "Sonniger"
    assert _pick_variant(variants, "FS") == "Sonnige"
    assert _pick_variant(variants, "MP") == "Sonnig"
    assert _pick_variant({"only": "x"}, "FS") == ""
    assert _name_variant("<if:MS>{Sonniger}<elif:FS>{Sonnige}<else>{Sonnig}", "FS") == "Sonnige"
    assert _name_variant("Plain", "MS") == "Plain"


def test_magic_name_matching_and_formatting() -> None:
    table = _NameTable(
        first={"Honour": "Ehre"},
        second={"Brow": ("Stirn", "FS")},
        bases={"Topaz Charm": ("<if:possessive>{Topastalisman}<else>{Topastalisman}", "MS")},
        prefixes={"Sunny": "<if:MS>{Sonniger}<elif:FS>{Sonnige}"},
        suffixes={"of Grounding": "der Erdung"},
        formats={"rare": "{0} {1}", "both": "{1} {0} {2}", "prefix": "{1} {0}", "suffix": "{0} {1}"},
    )
    match = _find_magic_match(table, ["Sunny", "Topaz", "Charm", "of", "Grounding"], 2)
    assert match == _MagicMatch(
        base=("<if:possessive>{Topastalisman}<else>{Topastalisman}", "MS"),
        prefix="<if:MS>{Sonniger}<elif:FS>{Sonnige}",
        suffix="der Erdung",
    )
    assert _format_magic_match(table, match) == "Sonniger Topastalisman der Erdung"
    assert _find_magic_match(table, ["Unknown", "Topaz", "Charm"], 2) is None
    assert _find_magic_match(table, ["Topaz", "Charm", "Unknown"], 2) is None
    assert _format_magic_match(
        table, _MagicMatch(base=("Charm", "MS"), prefix="Sunny", suffix=None)
    ) == "Sunny Charm"
    assert _format_magic_match(
        table, _MagicMatch(base=("Charm", "MS"), prefix=None, suffix="of Luck")
    ) == "Charm of Luck"
