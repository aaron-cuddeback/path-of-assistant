from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app.agent import _build_fresh_prompt, _build_resumed_prompt, _compute_context_hash
from app.pob_details import build_details
from app.pob_parser import parse_pob_xml
from app.sessions import SessionStore
from app.squire import (
    format_squire_context,
    has_squire_build,
    ordered_squire_items,
    parse_squire_item,
    squire_skills_from_build,
    validate_squire_skills,
)

MACE_TEXT = """Item Class: One Hand Maces
Rarity: Unique
Brutus' Lead Sprinkler
Ritual Sceptre
--------
Physical Damage: 25-45
Attacks per Second: 1.40
--------
Item Level: 68
--------
+45 to Strength
Adds 4 to 7 Fire Damage to Attacks per 10 Strength
"""

TWO_HAND_TEXT = """Item Class: Two Hand Maces
Rarity: Rare
Doom Maul
Giant Maul
--------
Physical Damage: 120-180
Attacks per Second: 1.00
--------
Item Level: 75
"""

SHIELD_TEXT = """Item Class: Shields
Rarity: Rare
Grim Bastion
Tower Shield
--------
Armour: 320
--------
Item Level: 70
--------
+80 to maximum Life
+25% to Fire Resistance
"""

HELMET_TEXT = """Item Class: Helmets
Rarity: Unique
Leer Cast
Festival Mask
--------
Evasion Rating: 120
--------
Item Level: 55
--------
+30 to maximum Life
Allies in your Presence deal 50% increased Damage
"""

RING_TEXT = """Item Class: Rings
Rarity: Rare
Entropy Loop
Ruby Ring
--------
Item Level: 72
--------
+30% to Fire Resistance
"""

BOW_TEXT = """Item Class: Bows
Rarity: Rare
Storm Song
Dualstring Bow
--------
Physical Damage: 80-160
Attacks per Second: 1.50
--------
Item Level: 75
"""

TALISMAN_TEXT = """Item Class: Talismans
Rarity: Rare
Wild Claw
Primal Talisman
--------
Physical Damage: 50-90
Attacks per Second: 1.40
--------
Item Level: 70
"""

EXALTED_ORB_TEXT = """Item Class: Stackable Currency
Rarity: Currency
Exalted Orb
--------
Stack Size: 1/20
--------
Augments a rare item with a new random modifier
"""

WAYSTONE_TEXT = """Item Class: Waystones
Rarity: Rare
Grim Pass
Waystone (Tier 15)
--------
Waystone Tier: 15
Item Level: 80
"""

# Anonymized Knight / Summon Squire PoB2 export (no account/character hashes).
ANONYMIZED_KNIGHT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PathOfBuilding2>
  <Build ascendClassName="Knight" className="Duelist" level="95" mainSocketGroup="1" targetVersion="0_1">
    <PlayerStat stat="CombinedDPS" value="0"/>
    <PlayerStat stat="Str" value="496"/>
    <PlayerStat stat="Life" value="2224"/>
  </Build>
  <Items activeItemSet="1" weaponSet="1">
    <Item id="17">
      Rarity: UNIQUE
      The Hammer of Faith
      Giant Maul
      Quality: 20
      Implicits: 0
      340% increased Physical Damage
      10% reduced Attack Speed
    </Item>
    <Item id="18">
      Rarity: UNIQUE
      Bushwhack
      Lizardscale Boots
      Evasion: 190
      Implicits: 0
      25% increased Movement Speed
    </Item>
    <Item id="19">
      Rarity: UNIQUE
      Irongrasp
      Knight Armour
      Armour: 454
      Implicits: 0
      +100 to Strength
      Iron Grip
      Iron Will
    </Item>
    <Item id="20">
      Rarity: RARE
      Armageddon Song
      Sinister Quarterstaff
      Implicits: 0
      Adds 43 to 58 Fire Damage
      27% increased Attack Speed
      147% increased Physical Damage
      +5 to Level of all Melee Skills
    </Item>
    <Item id="21">
      Rarity: UNIQUE
      Crown of Eyes
      Vermeil Circlet
      Energy Shield: 143
      Implicits: 0
      110% increased Energy Shield
      +14 to all Attributes
      Increases and Reductions to Spell damage also apply to Attacks
    </Item>
    <Item id="22">
      Rarity: UNIQUE
      The Master&apos;s Reach
      Tethering Bands
      Armour: 383
      Implicits: 0
      291% increased Armour and Energy Shield
      +125 to maximum Life
    </Item>
    <ItemSet id="1" title="Default" weaponSet="1">
      <Slot itemId="17" name="Weapon 1"/>
    </ItemSet>
    <ItemSet id="2" title="Squire" weaponSet="1">
      <Slot itemId="20" name="Weapon 1"/>
      <Slot itemId="21" name="Helmet"/>
      <Slot itemId="19" name="Body Armour"/>
      <Slot itemId="22" name="Gloves"/>
      <Slot itemId="18" name="Boots"/>
    </ItemSet>
  </Items>
  <Skills activeSkillSet="1">
    <SkillSet id="1">
      <Skill enabled="true" id="8" mainActiveSkill="1" source="Tree:52006">
        <Gem enabled="true" level="20" nameSpec="Summon Squire" quality="0" skillId="SquireCompanionPlayer" skillMinion="Squire" skillMinionItemSet="2"/>
        <Gem enabled="true" level="19" nameSpec="Whirling Assault" quality="0" skillId="WhirlingAssaultPlayer"/>
        <Gem enabled="true" level="19" nameSpec="Tempest Bell" quality="0" skillId="TempestBellPlayer"/>
        <Gem enabled="true" level="19" nameSpec="Whispers of the Damned" quality="0" skillId="WhispersOfTheDamnedPlayer"/>
        <Gem enabled="true" level="1" nameSpec="Rapid Attacks II" quality="0" skillId="SupportRapidAttacksPlayerTwo"/>
        <Gem enabled="true" level="1" nameSpec="Ancestral Call II" quality="0" skillId="SupportAncestralCallPlayerTwo"/>
      </Skill>
    </SkillSet>
  </Skills>
  <Tree activeSpec="1">
    <Spec nodes="" treeVersion="1_0"/>
  </Tree>
</PathOfBuilding2>
"""


def test_parse_squire_item_auto_detect_and_override():
    slot, mace = parse_squire_item(MACE_TEXT)
    assert slot == "mainHand"
    assert mace["name"] == "Brutus' Lead Sprinkler"
    assert mace["is_unique"] is True
    assert mace["slot_label"] == "Main Hand"
    assert mace["dps"]["total_dps"] > 0

    off_slot, off_mace = parse_squire_item(MACE_TEXT, "offHand")
    assert off_slot == "offHand"
    assert off_mace["slot_label"] == "Off Hand"

    sh_slot, shield = parse_squire_item(SHIELD_TEXT)
    assert sh_slot == "offHand"
    assert shield["resistances"]["fire"] == 25

    h_slot, helm = parse_squire_item(HELMET_TEXT)
    assert h_slot == "helmet"
    assert helm["name"] == "Leer Cast"


def test_parse_squire_item_rejections_including_unknown_classes_with_slot():
    for bad in (RING_TEXT, BOW_TEXT, TALISMAN_TEXT, EXALTED_ORB_TEXT, WAYSTONE_TEXT, "not an item at all"):
        with pytest.raises(ValueError):
            parse_squire_item(bad)

    # Unknown/non-equipment classes must be rejected even when a target slot is explicitly selected.
    with pytest.raises(ValueError, match="Squire can only equip"):
        parse_squire_item(EXALTED_ORB_TEXT, "gloves")
    with pytest.raises(ValueError, match="Squire can only equip"):
        parse_squire_item(WAYSTONE_TEXT, "helmet")

    with pytest.raises(ValueError):
        parse_squire_item(HELMET_TEXT, "mainHand")
    with pytest.raises(ValueError):
        parse_squire_item(SHIELD_TEXT, "helmet")
    with pytest.raises(ValueError):
        parse_squire_item(MACE_TEXT, "belt")


def test_pasted_rune_stripped_from_modifiers():
    helm_with_rune = """Item Class: Helmets
Rarity: Rare
Rune Helm
Festival Mask
--------
Armour: 120
--------
Item Level: 70
--------
+80 to maximum Life
+25% to Fire Resistance (rune)
"""
    _, helm = parse_squire_item(helm_with_rune)
    assert all("(rune)" not in m.lower() for m in helm["modifiers"])
    assert any("Fire Resistance" in r for r in helm["rune_mods"])


def test_ordered_squire_items_and_context():
    _, helm = parse_squire_item(HELMET_TEXT)
    _, mace = parse_squire_item(MACE_TEXT)
    gear = {"helmet": helm, "mainHand": mace}
    items = ordered_squire_items(gear)
    assert [i["slot"] for i in items] == ["mainHand", "helmet"]

    assert format_squire_context({}, None) == ""
    assert has_squire_build({"ascendancy": "Knight"}) is True
    assert has_squire_build({"skills": [{"name": "Summon Squire"}]}) is True
    assert has_squire_build({"ascendancy": "Titan"}) is False

    knight_empty = format_squire_context({}, {"ascendancy": "Knight"})
    assert "## SQUIRE COMPANION INVENTORY" in knight_empty
    assert "No Squire items" in knight_empty

    with_gear = format_squire_context(gear, {"ascendancy": "Knight"})
    assert "Brutus' Lead Sprinkler" in with_gear
    assert "Leer Cast" in with_gear
    assert "Empty Squire slots: Off Hand, Body Armour, Gloves, Boots" in with_gear
    assert "Estimated Squire DPS" not in with_gear
    assert "PoB2 Minion DPS" not in with_gear


def test_squire_prompt_and_hash_invalidation():
    base_hash = _compute_context_hash({}, {"ascendancy": "Titan"}, "wiki_only")
    assert base_hash == _compute_context_hash({}, {"ascendancy": "Titan"}, "wiki_only", squire_gear={})

    _, mace = parse_squire_item(MACE_TEXT)
    squire_hash = _compute_context_hash({}, {"ascendancy": "Titan"}, "wiki_only", squire_gear={"mainHand": mace})
    assert squire_hash != base_hash

    fresh = _build_fresh_prompt(
        [{"role": "user", "content": "How is my squire?"}],
        sources_mode="wiki_only",
        loaded_build={"ascendancy": "Knight"},
        squire_gear={"mainHand": mace},
    )
    assert "## SQUIRE COMPANION INVENTORY" in fresh
    assert "Brutus' Lead Sprinkler" in fresh

    resumed = _build_resumed_prompt(
        "Update check",
        sources_mode="wiki_only",
        context_changed=True,
        loaded_build={"ascendancy": "Knight"},
        squire_gear={"mainHand": mace},
    )
    assert "Brutus' Lead Sprinkler" in resumed


def test_session_store_squire_env_sharing_and_cleanup(tmp_path):
    store = SessionStore(tmp_path / "sessions.db")
    s1 = store.create_session(title="Chat 1", env_key="knight-1", env_title="Knight")
    s2 = store.create_session(title="Chat 2", env_key="knight-1", env_title="Knight")
    s_gen = store.create_session(title="General", env_key="general", env_title="General")

    _, mace = parse_squire_item(MACE_TEXT)
    store.set_squire_gear(s1, {"mainHand": mace})

    assert store.get_squire_gear(s2)["mainHand"]["name"] == "Brutus' Lead Sprinkler"
    assert store.get_squire_gear(s_gen) == {}

    store.delete_session(s1["id"])
    assert store.get_squire_gear(s2)["mainHand"]["name"] == "Brutus' Lead Sprinkler"
    store.delete_session(s2["id"])
    with store._connect() as conn:
        rows = conn.execute("SELECT * FROM squire_inventories").fetchall()
    assert rows == []


def test_squire_api_availability_and_crud(tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    titan = store.create_session(
        title="Titan Build",
        env_key="titan-api",
        env_title="Titan",
        loaded_build={"ascendancy": "Titan"},
    )
    knight = store.create_session(
        title="Knight Build",
        env_key="knight-api",
        env_title="Knight",
        loaded_build={"ascendancy": "Knight"},
    )
    client = TestClient(main_mod.app)

    titan_res = client.get("/api/squire", params={"session_id": titan["id"]})
    assert titan_res.status_code == 200
    assert titan_res.json() == {"items": [], "skills": [], "has_overrides": False, "available": False}

    knight_res = client.get("/api/squire", params={"session_id": knight["id"]})
    assert knight_res.status_code == 200
    assert knight_res.json() == {"items": [], "skills": [], "has_overrides": False, "available": True}

    bad = client.post("/api/squire/item", json={"session_id": knight["id"], "raw_text": RING_TEXT})
    assert bad.status_code == 400

    ok = client.post("/api/squire/item", json={"session_id": knight["id"], "raw_text": MACE_TEXT})
    assert ok.status_code == 200
    assert ok.json()["slot"] == "mainHand"
    assert ok.json()["has_overrides"] is True
    assert len(ok.json()["items"]) == 1

    removed = client.delete("/api/squire/item", params={"session_id": knight["id"], "slot": "mainHand"})
    assert removed.status_code == 200
    assert removed.json()["items"] == []


def test_real_anonymized_knight_xml_import_details_and_reset(tmp_path, monkeypatch):
    build = parse_pob_xml(ANONYMIZED_KNIGHT_XML)
    assert "minion" not in build["pob_stats"]

    squire_items = build["variants"][0]["squire_items"]
    assert {it["slot"]: it["name"] for it in squire_items} == {
        "mainHand": "Armageddon Song",
        "helmet": "Crown of Eyes",
        "body": "Irongrasp",
        "gloves": "The Master's Reach",
        "boots": "Bushwhack",
    }

    imported_skills = squire_skills_from_build(build)
    assert [(s["name"], s["kind"]) for s in imported_skills] == [
        ("Whirling Assault", "skill"),
        ("Tempest Bell", "skill"),
        ("Whispers of the Damned", "skill"),
        ("Rapid Attacks II", "support"),
        ("Ancestral Call II", "support"),
    ]

    details = build_details(ANONYMIZED_KNIGHT_XML)
    assert "### Items saved in PoB2 but NOT equipped" not in details
    assert "Other item set, not in use (Squire)" not in details
    assert "Squire Weapon 1: Armageddon Song" in details
    assert "Squire Helmet: Crown of Eyes" in details

    store = SessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    session = store.create_session(
        title="Knight PoB2",
        env_key="knight-pob2",
        env_title="Knight",
        loaded_build=build,
    )
    client = TestClient(main_mod.app)

    initial = client.get("/api/squire", params={"session_id": session["id"]}).json()
    assert initial["available"] is True
    assert initial["has_overrides"] is False
    assert len(initial["items"]) == 5
    assert len(initial["skills"]) == 5

    # Remove helmet -> tombstone hides it even on reload.
    removed = client.delete("/api/squire/item", params={"session_id": session["id"], "slot": "helmet"}).json()
    assert removed["has_overrides"] is True
    assert "helmet" not in {it["slot"] for it in removed["items"]}

    # Reset to PoB2 -> clears overrides and restores all 5 PoB2 items and skills.
    reset = client.post("/api/squire/reset", json={"session_id": session["id"]}).json()
    assert reset["has_overrides"] is False
    assert {it["slot"] for it in reset["items"]} == {"mainHand", "helmet", "body", "gloves", "boots"}
    assert len(reset["skills"]) == 5


def test_squire_two_hand_and_offhand_mutually_exclusive(tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    session = store.create_session(title="Knight 2H", env_key="knight-2h", env_title="Knight")
    client = TestClient(main_mod.app)

    assert client.post("/api/squire/item", json={"session_id": session["id"], "raw_text": SHIELD_TEXT}).status_code == 200
    after_2h = client.post("/api/squire/item", json={"session_id": session["id"], "raw_text": TWO_HAND_TEXT}).json()
    assert {it["slot"] for it in after_2h["items"]} == {"mainHand"}

    after_shield = client.post("/api/squire/item", json={"session_id": session["id"], "raw_text": SHIELD_TEXT}).json()
    assert {it["slot"] for it in after_shield["items"]} == {"offHand"}


def test_validate_squire_skills_against_pob2_gem_list(tmp_path, monkeypatch):
    import app.pob_gems as pob_gems_mod

    fake_gems = [
        {"name": "Whirling Assault", "support": False},
        {"name": "Rapid Attacks II", "support": True},
        {"name": "Summon Squire", "support": False, "from_tree": True},
        {"name": "Untether", "support": False, "from_item": True},
    ]
    monkeypatch.setattr(pob_gems_mod, "load_gems", lambda: fake_gems)

    valid = validate_squire_skills(
        [
            {"name": "whirling assault", "kind": "support", "level": 19, "quality": 20},
            {"name": "rapid attacks ii", "kind": "skill", "level": 1, "quality": 0},
        ]
    )
    assert valid == [
        {"name": "Whirling Assault", "kind": "skill", "level": 19, "quality": 20},
        {"name": "Rapid Attacks II", "kind": "support", "level": 1, "quality": 0},
    ]

    with pytest.raises(ValueError, match="Unknown PoB2 gem: 'Fake Super Gem'"):
        validate_squire_skills([{"name": "Fake Super Gem", "kind": "skill", "level": 20, "quality": 0}])
    with pytest.raises(ValueError, match="Unknown PoB2 gem: 'Summon Squire'"):
        validate_squire_skills([{"name": "Summon Squire", "kind": "skill", "level": 20, "quality": 0}])
    with pytest.raises(ValueError, match="Unknown PoB2 gem: 'Untether'"):
        validate_squire_skills([{"name": "Untether", "kind": "skill", "level": 20, "quality": 0}])

    store = SessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    session = store.create_session(title="Knight Gems", env_key="knight-gems", env_title="Knight")
    client = TestClient(main_mod.app)

    bad = client.post(
        "/api/squire/skills",
        json={"session_id": session["id"], "skills": [{"name": "Not A Gem", "kind": "skill", "level": 20}]},
    )
    assert bad.status_code == 400
    assert bad.json()["detail"] == "Unknown PoB2 gem: 'Not A Gem'."

    ok = client.post(
        "/api/squire/skills",
        json={"session_id": session["id"], "skills": [{"name": "Whirling Assault", "kind": "skill", "level": 19, "quality": 20}]},
    )
    assert ok.status_code == 200
    ctx = format_squire_context({}, None, ok.json()["skills"])
    assert "Active: Whirling Assault (Lv 19/20%)" in ctx

    h1 = _compute_context_hash({}, {"ascendancy": "Knight"}, "wiki_only", squire_skills=[])
    h2 = _compute_context_hash({}, {"ascendancy": "Knight"}, "wiki_only", squire_skills=ok.json()["skills"])
    assert h1 != h2

    cleared = client.delete("/api/squire/item", params={"session_id": session["id"]})
    assert cleared.status_code == 200
    assert len(cleared.json()["skills"]) == 1


def test_unknown_gem_of_the_build_does_not_block_other_gem_edits(tmp_path, monkeypatch):
    import app.pob_gems as pob_gems_mod

    fake_gems = [
        {"name": "Whirling Assault", "support": False},
        {"name": "Whispers of the Damned", "support": False},
        {"name": "Rapid Attacks II", "support": True},
        {"name": "Ancestral Call II", "support": True},
    ]
    monkeypatch.setattr(pob_gems_mod, "load_gems", lambda: fake_gems)
    store = SessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    build = parse_pob_xml(ANONYMIZED_KNIGHT_XML.replace('nameSpec="Tempest Bell"', 'nameSpec="Brand New Gem"'))
    session = store.create_session(title="Knight", env_key="knight-new", env_title="Knight", loaded_build=build)
    client = TestClient(main_mod.app)

    def save(skills):
        return client.post("/api/squire/skills", json={"session_id": session["id"], "skills": skills})

    imported = client.get("/api/squire", params={"session_id": session["id"]}).json()["skills"]
    assert "Brand New Gem" in [s["name"] for s in imported]

    # Removing another gem keeps the one PoB2 does not know, also when saved a second time
    for skills in (imported[1:], imported[1:-1]):
        res = save(skills)
        assert res.status_code == 200
        assert [s["name"] for s in res.json()["skills"]] == [s["name"] for s in skills]

    # A name typed by the user is still checked
    bad = save([*imported[1:-1], {"name": "Not A Gem", "kind": "skill", "level": 20, "quality": 0}])
    assert bad.status_code == 400
    assert bad.json()["detail"] == "Unknown PoB2 gem: 'Not A Gem'."

    # The unknown gem can be removed and added again while the build has it
    assert save(imported[2:]).status_code == 200
    assert save(imported[1:]).status_code == 200


def test_chat_gets_the_squire_gear_the_panel_shows(tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    build = parse_pob_xml(ANONYMIZED_KNIGHT_XML)
    session = store.create_session(title="Knight", env_key="knight-chat", env_title="Knight", loaded_build=build)
    client = TestClient(main_mod.app)
    seen: list[dict] = []

    async def fake_chat(**kwargs):
        seen.append(kwargs)
        yield {"type": "done"}

    monkeypatch.setattr(main_mod, "stream_poe2_chat", fake_chat)

    # The page sends its open variant without the Squire's items
    variant = {k: v for k, v in build["variants"][0].items() if k != "squire_items"}
    page_build = {**{k: v for k, v in build.items() if k != "variants"}, "variants": [variant]}

    def chat_gear():
        res = client.post(
            "/api/chat",
            json={
                "messages": [{"role": "user", "content": "What does my Squire wear?"}],
                "session_id": session["id"],
                "loaded_build": page_build,
            },
        )
        assert res.status_code == 200
        return {slot: item["name"] for slot, item in seen[-1]["squire_gear"].items()}

    def panel_gear():
        items = client.get("/api/squire", params={"session_id": session["id"]}).json()["items"]
        return {it["slot"]: it["name"] for it in items}

    assert len(chat_gear()) == 5
    assert chat_gear() == panel_gear()

    client.delete("/api/squire/item", params={"session_id": session["id"], "slot": "helmet"})
    assert "helmet" not in chat_gear()
    assert chat_gear() == panel_gear()
