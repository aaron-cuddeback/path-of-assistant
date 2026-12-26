import pytest

from app.item_parser import (
    is_poe_item_text,
    looks_like_item_copy,
    normalise_property_number,
    parse_poe2_items,
    parse_poe2_items_with_text,
)

SAMPLE_BOW = """Item Class: Bows
Rarity: Rare
Storm Song
Dualstring Bow
--------
Quality: +20% (augmented)
Physical Damage: 80-160 (augmented)
Lightning Damage: 10-90 (augmented)
Critical Hit Chance: 6.50%
Attacks per Second: 1.50 (augmented)
--------
Requirements:
Level: 62
Dex: 148
--------
Sockets: S S
--------
Item Level: 75
--------
Bow Attacks fire an additional Arrow (implicit)
--------
112% increased Physical Damage
Adds 10 to 90 Lightning Damage
25% increased Attack Speed
+28% to Lightning Resistance
"""


def test_detects_poe_item_text():
    assert is_poe_item_text(SAMPLE_BOW) is True
    assert is_poe_item_text("What is the best Deadeye bow build?") is False


def test_parses_bow_dps_deterministically():
    items = parse_poe2_items(SAMPLE_BOW)
    assert len(items) == 1
    bow = items[0]

    assert bow["item_class"] == "Bows"
    assert bow["rarity"] == "Rare"
    assert bow["name"] == "Storm Song"
    assert bow["base_type"] == "Dualstring Bow"
    assert bow["quality"] == 20
    assert bow["item_level"] == 75

    # Physical avg = (80 + 160) / 2 = 120 * 1.5 = 180.0
    # Elemental avg = (10 + 90) / 2 = 50 * 1.5 = 75.0
    # Total DPS = 255.0
    assert bow["dps"]["physical_dps"] == 180.0
    assert bow["dps"]["elemental_dps"] == 75.0
    assert bow["dps"]["total_dps"] == 255.0
    assert bow["dps"]["critical_hit_chance_pct"] == 6.5
    assert bow["resistances"]["lightning"] == 28
    assert bow["sockets"] == 2
    assert bow["empty_sockets"] == 2
    assert "rune_mods" not in bow


def test_parses_rune_sockets_and_rune_mods_en_and_tr():
    from app.agent import _swap_for_prompt

    en_item = """Item Class: Body Armours
Rarity: Rare
Havoc Coat
Advanced Waxed Jacket
--------
Evasion Rating: 310
--------
Sockets: S S
--------
Item Level: 55
--------
+12% to Fire Resistance (rune)
--------
+80 to maximum Life
"""
    parsed_en = parse_poe2_items(en_item)[0]
    assert parsed_en["sockets"] == 2
    assert parsed_en["empty_sockets"] == 1
    assert parsed_en["rune_mods"] == ["+12% to Fire Resistance"]

    swap = _swap_for_prompt(
        {
            "matched_slot_label": "Body Armour",
            "candidate": parsed_en,
            "equipped": {
                "name": "Old Coat",
                "sockets": 2,
                "runes": ["Desert Rune", "Desert Rune"],
                "rune_mods": ["+12% to Fire Resistance", "+12% to Fire Resistance"],
            },
            "verdict": "upgrade",
        }
    )
    assert swap["candidate_runes"] == {
        "sockets": 2,
        "empty_sockets": 1,
        "rune_mods": ["+12% to Fire Resistance"],
    }
    assert swap["equipped_runes"] == {
        "sockets": 2,
        "empty_sockets": 0,
        "runes": ["Desert Rune", "Desert Rune"],
        "rune_mods": ["+12% to Fire Resistance", "+12% to Fire Resistance"],
    }

    tr_item = """Eşya Sınıfı: Yaylar
Nadirlik: Nadir
Fırtına Yayı
Kısa Yay
--------
Yuvalar: S S
--------
Eşya Seviyesi: 20
--------
1 ila 10 Yıldırım Hasarı ekler (rün)
--------
%40 Fiziksel Hasar artışı
"""
    parsed_tr = parse_poe2_items(tr_item)[0]
    assert parsed_tr["sockets"] == 2
    assert parsed_tr["empty_sockets"] == 1
    assert parsed_tr["rune_mods"] == ["1 ila 10 Yıldırım Hasarı ekler"]


SAMPLE_TURKISH_HELM = """Eşya Sınıfı: Başlık
Nadirlik: Nadir
Zebella Güneşlik
Asker Büyük Miğferi
--------
Zırh: 154 (augmented)
--------
Gerektirdiği: Seviye 12, 19 Kuv
--------
Eşya Seviyesi: 19
--------
{ Ön Ek Değiştirici "Çivili" (Kademe: 7) — Zırh }
Zırha +52(28-56)
{ Ön Ek Değiştirici "Pekiştirilmiş" (Kademe: 7) — Zırh }
%17(15-26) zırh artışı
{ Son Ek Değiştirici "Bulut" (Kademe: 8) — Elemental, Yıldırım, Direnç }
Yıldırım Direncine %+7(6-10)
{ Son Ek Değiştirici "Parlaklık" (Kademe: 3) — Saldırı }
İsabet oranına +17(10-20)
%5 ışık yarıçapı artışı
"""


def test_parses_turkish_poe2_item():
    assert is_poe_item_text(SAMPLE_TURKISH_HELM) is True
    items = parse_poe2_items(SAMPLE_TURKISH_HELM)
    assert len(items) == 1
    helm = items[0]
    assert helm["item_class"] == "Başlık"
    assert helm["rarity"] == "Rare"
    assert helm["name"] == "Zebella Güneşlik"
    assert helm["base_type"] == "Asker Büyük Miğferi"
    assert helm["item_level"] == 19
    assert helm["defences"]["armour"] == 154.0
    assert helm["resistances"]["lightning"] == 7
    assert len(helm["mods"]) == 5


# -- advanced copy (Alt held) parses exactly like the plain copy --------------------------------
RING_PLAIN = """Item Class: Rings
Rarity: Rare
Viper Loop
Ruby Ring
--------
Requires: Level 40
--------
Item Level: 79
--------
+28% to Fire Resistance (implicit)
--------
+78 to maximum Life
+12% to Cold Resistance
+34% to Lightning Resistance
+9% to all Elemental Resistances
"""

RING_ADVANCED = """Item Class: Rings
Rarity: Rare
Viper Loop
Ruby Ring
--------
Requires: Level 40
--------
Item Level: 79
--------
{ Implicit Modifier — Elemental, Fire, Resistance }
+28(20-30)% to Fire Resistance (implicit)
--------
{ Prefix Modifier "Rotund" (Tier: 3) — Life }
+78(70-84) to maximum Life
{ Suffix Modifier "of the Seal" (Tier: 6) — Elemental, Cold, Resistance }
+12(11-15)% to Cold Resistance
{ Suffix Modifier "of Grounding" (Tier: 3) — Elemental, Lightning, Resistance }
+34(31-35)% to Lightning Resistance
{ Suffix Modifier "of the Kaleidoscope" (Tier: 4) — Elemental, Resistance }
+9(9-11)% to all Elemental Resistances
"""

SPEAR_PLAIN = """Item Class: Spears
Rarity: Rare
Doom Spike
Hunting Spear
--------
Quality: +20% (augmented)
Physical Damage: 80-160 (augmented)
Fire Damage: 10-20 (augmented)
Critical Hit Chance: 5.00%
Attacks per Second: 1.60 (augmented)
--------
Item Level: 70
--------
120% increased Physical Damage
Adds 10 to 20 Fire Damage
8% increased Attack Speed
+1.5% to Critical Hit Chance
-15 to Spirit
25% increased Movement Speed
"""

SPEAR_ADVANCED = """Item Class: Spears
Rarity: Rare
Doom Spike
Hunting Spear
--------
Quality: +20% (augmented)
Physical Damage: 80-160 (augmented)
Fire Damage: 10-20 (augmented)
Critical Hit Chance: 5.00%
Attacks per Second: 1.60 (augmented)
--------
Item Level: 70
--------
{ Prefix Modifier "Merciless" (Tier: 2) — Damage, Physical, Attack }
120(110-134)% increased Physical Damage
{ Prefix Modifier "Flaming" (Tier: 6) — Damage, Elemental, Fire, Attack }
Adds 10(8-12) to 20(15-22) Fire Damage
{ Suffix Modifier "of Skill" (Tier: 7) — Attack, Speed }
8(8-10)% increased Attack Speed
{ Suffix Modifier "of Ire" (Tier: 5) — Attack, Critical }
+1.5(1.01-1.5)% to Critical Hit Chance
{ Suffix Modifier "of Draining" (Tier: 1) }
-15(-20--10) to Spirit
{ Suffix Modifier "of Haste" (Tier: 2) — Speed }
25(24-26)% increased Movement Speed — Unscalable Value
"""

ARMOUR_PLAIN = """Item Class: Body Armours
Rarity: Rare
Grim Shell
Soldier Cuirass
--------
Quality: +12% (augmented)
Armour: 1,254 (augmented)
Energy Shield: 96 (augmented)
--------
Requires: Level 45, 60 Str
--------
Item Level: 52
--------
+85 to Armour
40% increased Armour and Energy Shield
+64 to maximum Life
+23% to Chaos Resistance
+31 to maximum Mana
"""

ARMOUR_ADVANCED = """Item Class: Body Armours
Rarity: Rare
Grim Shell
Soldier Cuirass
--------
Quality: +12% (augmented)
Armour: 1,254 (augmented)
Energy Shield: 96 (augmented)
--------
Requires: Level 45, 60 Str
--------
Item Level: 52
--------
{ Prefix Modifier "Reinforced" (Tier: 5) — Defences }
+85(71-102) to Armour
{ Prefix Modifier "Pilgrim's" (Tier: 4) — Defences }
40(39-44)% increased Armour and Energy Shield
{ Prefix Modifier "Stout" (Tier: 6) — Life }
+64(55-69) to maximum Life
{ Suffix Modifier "of Banishment" (Tier: 2) — Chaos, Resistance }
+23(20-23)% to Chaos Resistance
{ Suffix Modifier "of Savvy" (Tier: 7) — Mana }
+31(25-34) to maximum Mana
"""


def test_advanced_copy_parses_exactly_like_the_plain_copy():
    for plain, advanced in ((RING_PLAIN, RING_ADVANCED), (SPEAR_PLAIN, SPEAR_ADVANCED), (ARMOUR_PLAIN, ARMOUR_ADVANCED)):
        (a,), (b,) = parse_poe2_items(plain), parse_poe2_items(advanced)
        assert a == b

    (ring,) = parse_poe2_items(RING_ADVANCED)
    assert ring["highlights"] == {"max_life": 78}
    assert ring["resistances"] == {"fire": 37, "cold": 21, "lightning": 43, "total_elemental_res": 101}
    assert "+78 to maximum Life" in ring["mods"] and not any("{" in m or "(70-84)" in m for m in ring["mods"])
    (spear,) = parse_poe2_items(SPEAR_ADVANCED)
    assert spear["dps"]["total_dps"] == 216.0 and spear["dps"]["fire_dps"] == 24.0
    assert spear["highlights"] == {"movement_speed": 25}
    assert "Adds 10 to 20 Fire Damage" in spear["mods"] and "-15 to Spirit" in spear["mods"]
    assert "25% increased Movement Speed" in spear["mods"]
    (armour,) = parse_poe2_items(ARMOUR_ADVANCED)
    assert armour["defences"] == {"armour": 1254.0, "energy_shield": 96.0}  # '1,254' is a thousands separator
    assert armour["highlights"] == {"max_life": 64, "max_mana": 31}
    assert armour["resistances"]["chaos"] == 23


def test_turkish_decimal_comma_in_property_values():
    turkish_bow = """Eşya Sınıfı: Yaylar
Nadirlik: Nadir
Fırtına Şarkısı
Kısa Yay
--------
Fiziksel Hasar: 31-63 (augmented)
Kritik Vuruş Şansı: %5,00
Saniye Başına Saldırı: 1,29 (augmented)
--------
Eşya Seviyesi: 20
--------
Saniyede 1,5 Can Yenilenir
Zırha +1,234
"""
    (bow,) = parse_poe2_items(turkish_bow)
    assert bow["properties"]["attacks_per_second"] == 1.29
    assert bow["properties"]["critical_hit_chance_pct"] == 5.0
    assert bow["dps"]["total_dps"] == 60.63  # not 47.0 (1 attack per second)
    # Mod lines are left exactly as copied: no decimal point invented, no separator removed
    assert bow["mods"] == ["Saniyede 1,5 Can Yenilenir", "Zırha +1,234"]

    english = "Item Class: Bows\nRarity: Normal\nShortbow\n--------\nPhysical Damage: 10-20\nAttacks per Second: 1.25\n--------\nItem Level: 3\n"
    assert parse_poe2_items(english)[0]["dps"]["total_dps"] == 18.75
    assert normalise_property_number("1,29 (augmented)") == "1.29 (augmented)"
    assert normalise_property_number("1,254") == "1254" and normalise_property_number("12,5%") == "12.5%"


def test_only_item_copies_look_like_items():
    for junk in ("asdf qwer 1234 !!!", "https://example.com/a--------b", '{"a":1}', "", "--------",
                 "What is better?\n--------\nthis or that", '{"a": 1,\n"b": 2}\n--------\nx',
                 "https://poe.ninja/x: y\nline\n--------\nmore"):
        assert looks_like_item_copy(junk) is False, junk
    assert looks_like_item_copy(RING_ADVANCED) and looks_like_item_copy(SAMPLE_TURKISH_HELM)
    # Unidentified and corrupted items are still items
    assert looks_like_item_copy("Item Class: Rings\nRarity: Rare\nRuby Ring\n--------\nItem Level: 80\n--------\nUnidentified\n")
    assert looks_like_item_copy("Eşya Sınıfı: Yüzük\nNadirlik: Nadir\nYakut Yüzük\n--------\nEşya Seviyesi: 80\n--------\nBozulmuş\n")
    # A client language without known header labels keeps the item shape
    unknown = "Klasa: Pierścienie\nRzadkość: Rzadki\nWężowa Pętla\nPierścień\n--------\nPoziom: 79\n--------\n+25%\n"
    assert looks_like_item_copy(unknown) and looks_like_item_copy(unknown.replace(": ", "："))
    korean = "아이템 종류: 반지\n아이템 희귀도: 희귀\n독사 고리\n루비 반지\n--------\n아이템 레벨: 79\n--------\n화염 저항 +25%\n"
    assert looks_like_item_copy(korean)
    assert looks_like_item_copy(korean.replace(": ", "："))  # full-width colon of the CJK clients
    # A language whose Rarity label is known needs no known Item Class label
    assert looks_like_item_copy("Gegenstandsklasse: Ringe\nSeltenheit: Selten\nRubinring\n--------\nGegenstandsstufe: 80\n")


def test_item_shaped_free_text_is_not_an_item():
    look_alikes = (
        "Hello: world\nfoo\n--------\nbar",  # the live probe: one label line, a second line, a separator
        "name: demo\nversion: 2\ndeps:\n  - a\n--------\nport: 80\n--------\nx",  # YAML-ish
        "name: demo\nversion: 2\n--------\nport: 80\n--------\nx",  # two labels, no name line
        "Ali: selam\nVeli: naber\n--------\nAli: 5 dk sonra gelirim\n--------\nok",  # chat log
        "Ali: selam\nVeli: naber\niyi\n--------\nsonra konusuruz\n--------\nok",  # no 'Label: number' below
        "Title: notes\nAuthor: me\nintro\n--------\nLevel: 5",  # one separator only
        "# Heading\nNote: text\n--------\n| a | b |\n--------\ndone",  # markdown
        "Note: the Rarity: Rare line is missing\nfoo\n--------\nbar",  # a label inside prose
        "some talk\nmore talk\nRarity: Rare\n--------\nbar",  # label below the first two lines
        "Rarity: Rare\n--------\nbar",  # no name line
    )
    for text in look_alikes:
        assert looks_like_item_copy(text) is False, text
    for sample in (SAMPLE_BOW, SAMPLE_TURKISH_HELM, RING_PLAIN, RING_ADVANCED, SPEAR_PLAIN, SPEAR_ADVANCED,
                   ARMOUR_PLAIN, ARMOUR_ADVANCED):
        assert looks_like_item_copy(sample) is True, sample
        assert looks_like_item_copy("\r\n" + sample.replace("\n", "\r\n")) is True, sample


def test_bonded_rune_lines_are_listed_but_not_counted():
    text = ARMOUR_PLAIN.replace("+31 to maximum Mana\n", "+31 to maximum Mana\n--------\nBonded: +40 to maximum Life (rune)\nBonded: +10% to Fire Resistance (rune)\n")
    (armour,) = parse_poe2_items(text)
    assert "Bonded: +40 to maximum Life (rune)" in armour["mods"]
    assert armour["highlights"]["max_life"] == 64
    assert "fire" not in armour["resistances"]


RING = "Item Class: Rings\nRarity: Rare\nCorpse Turn\nTopaz Ring\n--------\nItem Level: 30\n--------\n+46 to maximum Life"


@pytest.mark.parametrize(
    "typed", ["\n\nShould I wear this?", "\nShould I wear this?", "\nShould I wear this? Keep it short.", "\nbunu takayım mı", "\n\nbunu takayım mı\nyoksa kalsın mı", "\r\n\r\nworth it at level 28"]
)
def test_words_typed_under_an_item_are_not_part_of_it(typed):
    [(text, item)] = parse_poe2_items_with_text(RING + typed)
    assert text == RING
    assert item["mods"] == ["+46 to maximum Life"]


def test_words_between_two_items_belong_to_neither():
    items = parse_poe2_items_with_text(f"{RING}\n\nor this one?\n\n{RING}\n\nwhich is better")
    assert [text for text, _ in items] == [RING, RING]


def test_an_item_pasted_with_blank_lines_between_its_lines_keeps_every_mod():
    spaced = (RING + "\n+18% to Fire Resistance").replace("\n", "\n\n")
    [(_, item)] = parse_poe2_items_with_text(spaced)
    assert item["mods"] == ["+46 to maximum Life", "+18% to Fire Resistance"]


# Assembled from the game's own Korean labels, not a real client copy
KOREAN_RING = (
    "아이템 종류: 반지\n아이템 희귀도: 희귀\n독사 고리\n루비 반지\n--------\n"
    "아이템 레벨: 79\n--------\n화염 저항 +25%\n"
)


def test_korean_item_is_recognised_in_a_chat_message():
    assert is_poe_item_text(KOREAN_RING) and looks_like_item_copy(KOREAN_RING)
    # Either header line is enough
    assert is_poe_item_text(KOREAN_RING.split("\n", 1)[1])
    assert is_poe_item_text(KOREAN_RING.replace("아이템 희귀도", "?"))
    two = parse_poe2_items(f"이거 어때?\n{KOREAN_RING}\n아니면 이거?\n\n{KOREAN_RING}")
    assert [item["item_class"] for item in two] == ["반지", "반지"]


@pytest.mark.parametrize(
    "korean, english",
    [("일반", "Normal"), ("마법", "Magic"), ("희귀", "Rare"), ("고유", "Unique"), ("화폐", "Currency"), ("젬", "Gem")],
)
def test_korean_rarity_is_normalised(korean, english):
    (item,) = parse_poe2_items(KOREAN_RING.replace("희귀도: 희귀", f"희귀도: {korean}"))
    assert item["rarity"] == english


def test_block_chance_is_read_with_the_games_own_label():
    from app.item_parser import parse_single_item

    item = parse_single_item(
        "Item Class: Shields\nRarity: Normal\nSplintered Tower Shield\n--------\n"
        "Block chance: 26%\nArmour: 20\n--------\nItem Level: 5"
    )
    assert "26" in str(item["defences"]["block_chance"])


@pytest.mark.parametrize(
    ("mod", "expected"),
    [
        ("+17% to Cold and Chaos Resistances", {"cold": 17, "chaos": 17}),
        ("+17(13-17)% to Lightning and Chaos Resistances (desecrated)", {"lightning": 17, "chaos": 17}),
        ("+12% to Fire and Lightning Resistances", {"fire": 12, "lightning": 12}),
        ("Soğuk ve Kaos Dirençlerine %+15", {"cold": 15, "chaos": 15}),
        ("+30% to Cold Resistance", {"cold": 30}),
        ("+2% to Maximum Fire Resistance", {}),
        ("Damage Penetrates 10% Cold Resistance", {}),
        ("Minions have +20% to all Elemental Resistances", {}),
        ("Minyonlar Ateş Direncine %+20 kazanır", {}),
        ("Allies in your Presence have +15% to all Elemental Resistances", {}),
        ("Companions have +15% to all Elemental Resistances", {}),
        ("Totems gain +15% to all Elemental Resistances", {}),
        ("You and Allies in your Presence have +13% to Chaos Resistance", {"chaos": 13}),
        ("-10% to Fire Resistance", {"fire": -10}),
        ("-15(-20--10)% to Cold Resistance (desecrated)", {"cold": -15}),
        ("-10% to Cold and Chaos Resistances", {"cold": -10, "chaos": -10}),
        ("-20% to all Elemental Resistances", {"fire": -20, "cold": -20, "lightning": -20}),
        ("Ateş Direncine %-10", {"fire": -10}),
        ("Tüm Elemental Dirençlere %-20", {"fire": -20, "cold": -20, "lightning": -20}),
        ("+30% to Fire Resistance\n-10% to Fire Resistance", {"fire": 20}),
        ("-15% to all maximum Elemental Resistances", {}),
        ("Enemies Frozen by you have -8% to Cold Resistance", {}),
        ("Nearby Enemies have -8% to Cold Resistance", {}),
    ],
)
def test_resistance_mods_count_for_the_character_they_help(mod, expected):
    ring = parse_poe2_items(
        f"Item Class: Rings\nRarity: Rare\nCorpse Turn\nTopaz Ring\n--------\nItem Level: 80\n--------\n{mod}\n"
    )[0]
    found = {k: v for k, v in (ring.get("resistances") or {}).items() if k != "total_elemental_res"}
    assert found == expected
