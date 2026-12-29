"""What the chat model is told about an imported PoB2 build: runes, gem levels, every passive."""

import app.pob_parser as pob_parser
from app._agent_build_format import format_pob_calculated_stats as _format_pob_calculated_stats
from app.agent import _build_system_prompt, _format_compact_build
from app.main import _chat_build_with_snapshot
from app.passive_tree import get_passive_tree
from app.pob_parser import _parse_pob_item_block, parse_pob_xml


def _tree_ids() -> dict[str, str]:
    """Pick real node ids of each kind from the bundled tree so the test follows the data."""
    tree = get_passive_tree()
    picked: dict[str, str] = {}
    for nid, node in tree.nodes.items():
        kind = tree._node_type(node)
        stats = node.get("stats") or []
        if kind == "small" and stats == ["+5 to any Attribute"]:
            picked.setdefault("attr_a", nid)
            if nid != picked["attr_a"]:
                picked.setdefault("attr_b", nid)
        elif kind in {"notable", "keystone", "ascendancy"} and stats:
            picked.setdefault(kind, nid)
    return picked


def _xml(ids: dict[str, str]) -> str:
    nodes = ",".join([ids["attr_a"], ids["attr_b"], ids["notable"], ids["keystone"], ids["ascendancy"]])
    return f"""<PathOfBuilding2>
<Build className="Ranger" ascendClassName="Deadeye" level="28"/>
<Skills activeSkillSet="1"><SkillSet id="1">
<Skill enabled="true">
<Gem enabled="true" gemId="Metadata/Items/Gems/SkillGemLightningArrow" level="7" quality="12" nameSpec="Lightning Arrow" skillId="LightningArrowPlayer"/>
<Gem enabled="true" gemId="Metadata/Items/Gems/SupportGemInnervate" level="1" quality="0" nameSpec="Innervate" skillId="SupportInnervatePlayer"/>
</Skill>
</SkillSet></Skills>
<Items activeItemSet="1">
<Item id="1">
Rarity: RARE
Empyrean Siege
Shortbow
Item Level: 8
Quality: 4
Sockets: S S
Rune: Lesser Storm Rune
Rune: Desert Rune
LevelReq: 5
Implicits: 2
{{enchant}}{{rune}}Adds 1 to 10 Lightning Damage
{{enchant}}{{rune}}Adds 7 to 11 Fire Damage
46% increased Physical Damage
+20 to Accuracy Rating
</Item>
<Item id="2">
Rarity: RARE
Ghoul Hand
Suede Bracers
Sockets: S
Implicits: 0
+15 to maximum Mana
</Item>
<ItemSet id="1"><Slot name="Weapon 1" itemId="1"/><Slot name="Gloves" itemId="2"/></ItemSet>
</Items>
<Tree activeSpec="1"><Spec nodes="{nodes}">
<Overrides><AttributeOverride dexNodes="{ids['attr_a']}" intNodes="" strNodes="{ids['attr_b']}"/></Overrides>
</Spec></Tree>
</PathOfBuilding2>"""


def test_runes_are_read_as_runes_not_as_mods():
    build = parse_pob_xml(_xml(_tree_ids()))
    bow = build["variants"][0]["items"][0]
    assert bow["runes"] == ["Lesser Storm Rune", "Desert Rune"]
    assert bow["rune_mods"] == ["Adds 1 to 10 Lightning Damage", "Adds 7 to 11 Fire Damage"]
    assert bow["sockets"] == 2
    assert not any(m.startswith("Rune:") for m in bow["modifiers"])
    assert "46% increased Physical Damage" in bow["modifiers"]


def test_gem_level_and_quality_are_read():
    skill = parse_pob_xml(_xml(_tree_ids()))["variants"][0]["skills"][0]
    assert (skill["name"], skill["level"], skill["quality"]) == ("Lightning Arrow", 7, 12)
    assert skill["supports"][0]["name"] == "Innervate"


def test_model_sees_runes_gem_levels_and_every_passive():
    ids = _tree_ids()
    tree = get_passive_tree()
    text = _format_compact_build(parse_pob_xml(_xml(ids)))

    assert "Runes: Lesser Storm Rune, Desert Rune -> Adds 1 to 10 Lightning Damage; Adds 7 to 11 Fire Damage" in text
    assert text.count("Adds 7 to 11 Fire Damage") == 1  # not repeated among the item's own mods
    assert "Rune sockets: 1 (empty)" in text
    assert "Lightning Arrow (Lv 7, 12% quality)" in text
    assert "4 passive points + 1 ascendancy point spent" in text
    for kind in ("notable", "keystone", "ascendancy"):
        node = tree.nodes[ids[kind]]
        assert node["name"] in text
        assert node["stats"][0] in text
    assert "Attribute x2" in text
    # The attribute the player picked in PoB2, not "any Attribute"
    assert "+5 to Dexterity" in text and "+5 to Strength" in text
    assert "any Attribute" not in text.split("Small passives add up to:")[1]


def test_build_imported_before_this_change_still_gets_the_full_tree():
    """Old sessions store only node ids plus keystone / notable names."""
    ids = _tree_ids()
    old_build = {
        "title": "Old import",
        "passives": {"selected_ids": [ids["attr_a"], ids["notable"]], "keystones": [], "notables": []},
        "skills": [{"name": "Spark", "supports": [{"name": "Pierce"}]}],
        "items": [{"slot": "ring", "name": "Old Ring", "modifiers": ["+10 to maximum Life"], "runes": []}],
    }
    text = _format_compact_build(old_build)
    assert "2 passive points spent" in text
    assert get_passive_tree().nodes[ids["notable"]]["name"] in text
    assert "+5 to any Attribute" in text
    assert "**Spark**: Pierce" in text


def test_build_without_node_ids_is_marked_partial():
    text = _format_compact_build(
        {"title": "Guide", "passives": {"selected_ids": [], "keystones": [], "notables": [{"name": "Blur", "stats": []}]}}
    )
    assert "partial" in text and "Blur" in text


def _old_import(build: dict) -> dict:
    """The build as it was stored before runes, sockets and gem levels were read."""
    variant = build["variants"][0]
    items = []
    for it in variant["items"]:
        old = {k: v for k, v in it.items() if k not in ("rune_mods", "sockets")}
        old["modifiers"] = [f"Rune: {r}" for r in it["runes"]] + it["modifiers"]
        old["runes"] = []
        items.append(old)
    skills = [
        {"name": sk["name"], "icon_url": "", "supports": [{"name": sub["name"]} for sub in sk["supports"]]}
        for sk in variant["skills"]
    ]
    passives = {k: v for k, v in variant["passives"].items() if k not in ("attribute_overrides", "jewels")}
    return {**build, "variants": [{"id": "pob-main", "title": "PoB2 Character", "items": items, "skills": skills, "passives": passives}]}


def test_old_session_reads_runes_and_gem_levels_from_its_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(pob_parser, "BUILD_XML_CACHE_DIR", tmp_path)
    xml = _xml(_tree_ids())
    stored = _old_import(parse_pob_xml(xml))
    before = repr(stored)

    # Without the snapshot the rune names still leave the mod list, but there are no levels
    text = _format_compact_build(stored)
    assert "Runes: Lesser Storm Rune, Desert Rune" in text and "Rune: Lesser" not in text
    assert "**Lightning Arrow**: Innervate" in text

    stored["pob_xml_path"] = pob_parser.cache_build_xml(xml)
    before = repr(stored)
    text = _format_compact_build(stored)
    assert "Runes: Lesser Storm Rune, Desert Rune -> Adds 1 to 10 Lightning Damage; Adds 7 to 11 Fire Damage" in text
    assert "Rune sockets: 1 (empty)" in text
    assert "Lightning Arrow (Lv 7, 12% quality)" in text
    assert "+5 to Dexterity" in text  # the attribute picked in PoB2 comes from the snapshot too
    assert repr(stored) == before  # for the prompt only: the stored build is not rewritten


def test_snapshot_outside_the_app_folder_is_not_read(tmp_path, monkeypatch):
    monkeypatch.setattr(pob_parser, "BUILD_XML_CACHE_DIR", tmp_path / "pob_builds")
    elsewhere = tmp_path / "elsewhere.xml"
    elsewhere.write_text(_xml(_tree_ids()), encoding="utf-8")
    stored = {**_old_import(parse_pob_xml(_xml(_tree_ids()))), "pob_xml_path": str(elsewhere)}
    assert "Lv 7" not in _format_compact_build(stored)


def test_chat_takes_the_snapshot_path_from_the_session_not_from_the_client():
    session = {"loaded_build": {"url": "pob2://a", "pob_xml_path": "C:/data/pob_builds/a.xml"}}
    sent = {"url": "pob2://a", "title": "A", "items": [], "pob_xml_path": "C:/somewhere/else.xml"}
    assert _chat_build_with_snapshot(sent, session)["pob_xml_path"] == "C:/data/pob_builds/a.xml"
    assert "pob_xml_path" not in _chat_build_with_snapshot({**sent, "url": "pob2://other"}, session)
    assert "pob_xml_path" not in _chat_build_with_snapshot(sent, None)
    assert _chat_build_with_snapshot(None, session) is None


def test_same_text_as_a_rune_mod_is_kept_when_the_item_rolled_it_too():
    item = {
        "slot_label": "Body Armour",
        "name": "Agony Cloak",
        "modifiers": ["+20 to maximum Mana", "+20 to maximum Mana", "+10 to maximum Life"],
        "runes": ["Lesser Mind Rune"],
        "rune_mods": ["+20 to maximum Mana"],
    }
    text = _format_compact_build({"title": "T", "items": [item]})
    assert "| +20 to maximum Mana; +10 to maximum Life; Runes: Lesser Mind Rune -> +20 to maximum Mana" in text


def test_mobalytics_build_lists_rune_names_without_mods_or_levels():
    build = {
        "title": "Guide",
        "variants": [
            {
                "title": "Endgame",
                "items": [{"slot": "body", "slot_label": "Body Armour", "name": "Cloak", "modifiers": ["+10 to maximum Life"], "runes": ["Iron Rune", "Iron Rune"]}],
                "skills": [{"name": "Spark", "supports": [{"name": "Pierce"}]}],
                "passives": {"total_selected": 2, "selected_ids": ["not-a-node", "999999999"], "keystones": [], "notables": []},
            }
        ],
    }
    text = _format_compact_build(build)
    assert "Cloak (" not in text and "+10 to maximum Life; Runes: Iron Rune, Iron Rune" in text
    assert "**Spark**: Pierce" in text
    # Node ids the local tree does not know say nothing, so no "complete list" is claimed
    assert "Passive Tree" not in text


def test_game_copy_item_block_carries_the_rune_keys():
    block = """Item Class: Body Armours
Rarity: Rare
Agony Cloak
Fur Plate
--------
Armour: 160
--------
Sockets: S S
--------
Item Level: 20
--------
+20 to maximum Mana (rune)
--------
+10 to maximum Life
"""
    item = _parse_pob_item_block(block)
    assert {"runes", "rune_mods", "sockets"} <= set(item)
    assert item["sockets"] == 2


_EXTRAS_XML = """<PathOfBuilding2>
<Build className="Ranger" ascendClassName="Deadeye" level="28"/>
<Skills activeSkillSet="1"><SkillSet id="1">
<Skill enabled="true" source="Default Attack"><Gem enabled="true" level="8" quality="0" nameSpec="Bow Shot" skillId="MeleeBowPlayer"/></Skill>
<Skill enabled="true" label="Thorns" source="Thorns"><Gem enabled="true" level="1" quality="0" nameSpec="" skillId="ThornsPlayer"/></Skill>
<Skill enabled="true" label="" source="Item:3:Storm Charm"><Gem enabled="true" level="5" quality="0" nameSpec="" skillId="LightningBoltPlayer"/></Skill>
</SkillSet></Skills>
<Items activeItemSet="1">
<Item id="1">
Rarity: RARE
First Bow
Shortbow
Implicits: 0
+20 to Accuracy Rating
</Item>
<Item id="2">
Rarity: RARE
Second Bow
Warbow
Implicits: 0
+7 to Dexterity
</Item>
<Item id="3">
Rarity: MAGIC
Storm Ruby
Ruby
Implicits: 0
12% increased Lightning Damage
</Item>
<ItemSet id="1"><Slot name="Weapon 1" itemId="1"/><Slot name="Weapon 1 Swap" itemId="2"/></ItemSet>
</Items>
<Tree activeSpec="2"><Spec nodes="1"/><Spec nodes="{nodes}"><Sockets><Socket nodeId="{socket}" itemId="3"/><Socket nodeId="5" itemId="0"/></Sockets></Spec></Tree>
</PathOfBuilding2>"""


def test_second_weapon_set_jewels_and_granted_skills():
    tree = get_passive_tree()
    socket = next(nid for nid, node in tree.nodes.items() if tree._node_type(node) == "jewel_socket")
    ids = _tree_ids()
    build = parse_pob_xml(_EXTRAS_XML.format(nodes=f"{socket},{ids['notable']}", socket=socket))
    variant = build["variants"][0]

    # The paperdoll and the overlay only know the active set: the second set is kept apart
    assert [it["name"] for it in variant["items"]] == ["First Bow"]
    assert [it["name"] for it in variant["swap_items"]] == ["Second Bow"]
    assert variant["passives"]["selected_ids"] == [socket, ids["notable"]]  # the active Spec, not the first
    assert [(j["name"], j["node_id"]) for j in variant["passives"]["jewels"]] == [("Storm Ruby", socket)]
    # PoB2's Thorns pseudo-skill is not a skill; a gemless granted skill gets a readable name
    assert [sk["name"] for sk in variant["skills"]] == ["Bow Shot", "Lightning Bolt"]

    text = _format_compact_build(build)
    assert "**Weapon Set 2 Main Hand**: Second Bow (Rare) | +7 to Dexterity" in text
    assert f"**Jewel (tree socket {socket})**: Storm Ruby (Magic) | 12% increased Lightning Damage" in text
    assert "Jewel sockets allocated:** 1 (1 with a jewel, listed under Gear)" in text
    assert "**Lightning Bolt (Lv 5) (granted by Storm Charm)**" in text
    assert "Thorns" not in text


def test_internal_skill_ids_of_an_old_import_are_not_shown_raw():
    text = _format_compact_build(
        {"title": "T", "skills": [{"name": "ThornsPlayer", "supports": []}, {"name": "ManaDrainPlayer", "supports": []}]}
    )
    assert "ThornsPlayer" not in text and "**Mana Drain**" in text


def test_crit_multiplier_is_shown_as_percent_of_a_hit():
    lines = _format_pob_calculated_stats({"offence": {"crit_chance": 4.6, "crit_multiplier": 2}}, None)
    assert "Crit Damage: 200% of a hit (+100% Critical Damage Bonus)" in lines[1]
    lines = _format_pob_calculated_stats({"offence": {"crit_multiplier": 3.45}}, None)
    assert "Crit Damage: 345% of a hit (+245% Critical Damage Bonus)" in lines[1]


def test_system_prompt_says_the_build_context_holds_tree_runes_and_gem_levels():
    prompt = _build_system_prompt("wiki_only")
    assert "complete allocated passive tree" in prompt and "never say you cannot see" in prompt
    assert "`tree-*` tools" in prompt


def test_overlay_chat_gets_the_full_tree_from_the_session():
    """The overlay HUD holds only keystones / notables and sends no node ids with its build."""
    stored = {**parse_pob_xml(_xml(_tree_ids())), "url": "pob2://a"}
    tree = stored["variants"][0]["passives"]
    sent_tree = {"total_selected": 1, "selected_ids": [], "keystones": [], "notables": tree["notables"]}
    sent = {"url": "pob2://a", "title": "A", "variants": [{"id": "active", "items": [], "passives": sent_tree}]}
    before = repr(sent)

    text = _format_compact_build(_chat_build_with_snapshot(sent, {"loaded_build": stored}))
    assert "This is the complete list" in text and "Allocated node ids" in text
    assert "partial" not in text
    assert repr(sent) == before

    # Another build's tree is never borrowed, and ids the client did send are kept
    other = _chat_build_with_snapshot({**sent, "url": "pob2://other"}, {"loaded_build": stored})
    assert other["variants"][0]["passives"] == sent_tree
    own = {**sent, "variants": [{"id": "active", "passives": {**sent_tree, "selected_ids": ["1"]}}]}
    assert _chat_build_with_snapshot(own, {"loaded_build": stored})["variants"][0]["passives"]["selected_ids"] == ["1"]
