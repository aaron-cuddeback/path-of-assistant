import asyncio
import base64
import zlib
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from fastapi.testclient import TestClient

import app.main as main_mod
import app.pob_engine as pob_engine_mod
import app.pob_parser as pob_parser
from app.agent import _format_compact_build
from app.pob_parser import decode_pob_xml, parse_pob_xml
from app.sessions import SessionStore

SAMPLE_POB_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PathOfBuilding2>
  <Build level="78" className="Ranger" ascendClassName="Deadeye">
    <PlayerStat stat="CombinedDPS" value="145230.5" />
    <PlayerStat stat="Speed" value="3.42" />
    <PlayerStat stat="CritChance" value="42.5" />
    <PlayerStat stat="Life" value="2450" />
    <PlayerStat stat="EnergyShield" value="620" />
    <PlayerStat stat="Spirit" value="130" />
    <PlayerStat stat="TotalEHP" value="18420" />
    <PlayerStat stat="FireResist" value="75" />
    <PlayerStat stat="FireResistOverCap" value="18" />
    <PlayerStat stat="ColdResist" value="75" />
    <PlayerStat stat="ColdResistOverCap" value="5" />
    <PlayerStat stat="LightningResist" value="62" />
    <PlayerStat stat="ChaosResist" value="24" />
    <PlayerStat stat="Str" value="74" />
    <PlayerStat stat="Dex" value="210" />
    <PlayerStat stat="Int" value="95" />
  </Build>
  <Config activeConfigSet="1">
    <ConfigSet id="1" title="Endgame">
      <Input name="resistancePenalty" number="-60" />
      <Input name="enemyLevel" number="82" />
      <Input name="enemyIsBoss" string="Pinnacle" />
      <Input name="conditionEnemyShocked" boolean="true" />
      <Input name="useFrenzyCharges" boolean="false" />
    </ConfigSet>
  </Config>
  <Tree activeSpec="1">
    <Spec nodes="50459,4313,6789" />
  </Tree>
  <Skills activeSkillSet="1">
    <SkillSet id="1">
      <Skill enabled="true">
        <Gem nameSpec="Lightning Arrow" enabled="true" />
        <Gem nameSpec="Martial Tempo" gemId="SupportMartialTempo" enabled="true" />
        <Gem nameSpec="Primal Armament" gemId="SupportPrimalArmament" enabled="true" />
      </Skill>
    </SkillSet>
  </Skills>
  <Items activeItemSet="1">
    <Item id="1">
Rarity: RARE
Storm Song
Dualstring Bow
Item Level: 75
Physical Damage: 90-170
Attacks per Second: 1.50
Implicits: 1
Bow Attacks fire an additional Arrow
120% increased Physical Damage
+25% increased Attack Speed
    </Item>
    <ItemSet id="1">
      <Slot name="Weapon 1" itemId="1" />
    </ItemSet>
  </Items>
  <Notes>Early Endgame Deadeye</Notes>
</PathOfBuilding2>
"""


def test_pob_base64_zlib_decode_and_parse():
    compressed = zlib.compress(SAMPLE_POB_XML.encode("utf-8"))
    code = base64.urlsafe_b64encode(compressed).decode("ascii")

    xml_out = decode_pob_xml(code)
    parsed = parse_pob_xml(xml_out)

    assert parsed["class_name"] == "Ranger"
    assert parsed["ascendancy"] == "Deadeye"
    assert parsed["level"] == "78"
    assert "Deadeye" in parsed["title"]

    v0 = parsed["variants"][0]
    assert len(v0["items"]) == 1
    assert v0["items"][0]["slot"] == "mainHand"
    assert v0["items"][0]["name"] == "Storm Song"

    assert len(v0["skills"]) == 1
    assert v0["skills"][0]["name"] == "Lightning Arrow"
    assert len(v0["skills"][0]["supports"]) == 2
    assert v0["passives"]["total_selected"] == 3

    # Authoritative PoB2 PlayerStat extraction
    stats = parsed["pob_stats"]
    assert stats["offence"]["dps"] == 145230.5
    assert stats["offence"]["dps_source"] == "CombinedDPS"
    assert stats["defence"]["life"] == 2450
    assert stats["defence"]["energy_shield"] == 620
    assert stats["defence"]["spirit"] == 130
    assert stats["defence"]["ehp"] == 18420
    assert stats["resistances"]["fire"] == 75
    assert stats["resistances"]["fire_overcap"] == 18
    assert stats["resistances"]["lightning"] == 62
    assert stats["resistances"]["chaos"] == 24
    assert stats["attributes"] == {"str": 74, "dex": 210, "int": 95}

    # Active PoB2 Config extraction
    cfg = parsed["pob_config"]
    assert cfg["title"] == "Endgame"
    assert cfg["resistance_penalty"] == -60
    assert cfg["enemy_level"] == 82
    assert cfg["enemy_is_boss"] == "Pinnacle"
    assert cfg["inputs"]["conditionEnemyShocked"] is True
    assert "useFrenzyCharges" not in cfg["inputs"]

    # Prompt context formatting includes PoB2 calculated stats & config
    prompt_block = _format_compact_build(
        {
            "title": parsed["title"],
            "url": parsed["url"],
            "tags": parsed["tags"],
            "pob_stats": parsed["pob_stats"],
            "pob_config": parsed["pob_config"],
            "items": v0["items"],
            "skills": v0["skills"],
            "passives": v0["passives"],
        }
    )
    assert "PoB2 Calculated Stats" in prompt_block
    assert "145,230.5" in prompt_block
    assert "Fire: 75% (+18% overcap)" in prompt_block
    assert "Lightning: 62%" in prompt_block
    assert "Res Penalty: -60%" in prompt_block
    assert "Boss: Pinnacle" in prompt_block


def test_missing_resistance_penalty_is_pob2_endgame_default():
    """PoB2 leaves settings at their default out of the XML, so no penalty input means -60%."""
    build = '<PathOfBuilding2><Build level="45" className="Druid"/>{}</PathOfBuilding2>'

    only_other = parse_pob_xml(build.format('<Config><Input name="enemyLevel" number="45"/></Config>'))
    assert only_other["pob_config"]["resistance_penalty"] == -60
    all_default = parse_pob_xml(build.format('<Config activeConfigSet="1"><ConfigSet id="1" title="Default"/></Config>'))
    assert all_default["pob_config"]["resistance_penalty"] == -60
    act_one = parse_pob_xml(build.format('<Config><Input name="resistancePenalty" number="0"/></Config>'))
    assert act_one["pob_config"]["resistance_penalty"] == 0
    assert parse_pob_xml(build.format(""))["pob_config"] == {}


def test_weapons_of_every_set_are_read_with_the_active_set():
    from app.pob_parser import parse_pob_xml

    def variant(attrib: str) -> dict:
        items = "".join(
            f'<Item id="{i}">\nRarity: RARE\nBow {i}\nWarbow\nImplicits: 0\n</Item>' for i in (1, 2, 3)
        )
        slots = (
            '<Slot name="Weapon 1" itemId="1"/><Slot name="Weapon 1 Swap" itemId="2"/>'
            '<Slot name="Weapon 1 Set 3" itemId="3"/>'
        )
        xml = (
            f'<PathOfBuilding2><Build/><Items activeItemSet="1">{items}<ItemSet id="1" {attrib}>{slots}</ItemSet>'
            "</Items></PathOfBuilding2>"
        )
        return parse_pob_xml(xml)["variants"][0]

    found = variant('weaponSet="3"')
    assert [it["slot"] for it in found["items"]] == ["mainHand"]
    assert [it["slot"] for it in found["swap_items"]] == ["mainHandSwap", "mainHandSet3"]
    assert found["weapon_set"] == 3
    assert variant('useSecondWeaponSet="true"')["weapon_set"] == 2
    assert variant("")["weapon_set"] == 1


@pytest.mark.parametrize(
    ("selected", "main_skill", "nodes", "calculated"),
    [
        (1, 'set1="true" set2="true" set3="true"', "", 1),
        (1, 'set1="false" set2="true" set3="false"', "", 2),  # the main skill is only used in set 2
        (1, 'set1="false" set2="false" set3="true"', "50042", 3),  # Manifold Master: additional weapon set
        (1, 'set1="false" set2="false" set3="true"', "", 1),  # this character has no third set
        (2, 'set1="true" set2="false" set3="true"', "", 1),
        (3, 'set1="true" set2="true" set3="true"', "", 3),
        (3, 'set1="false" set2="true"', "", 2),  # saved before PoB2 had a third set
        (2, 'set1="false" set2="false" set3="false"', "", 2),
        (2, "", "", 2),
    ],
)
def test_weapon_set_follows_the_main_skill_like_pob2(selected, main_skill, nodes, calculated):
    from app.pob_parser import parse_pob_xml

    xml = (
        '<PathOfBuilding2><Build mainSocketGroup="2"/>'
        f'<Items activeItemSet="1"><ItemSet id="1" weaponSet="{selected}"/></Items>'
        '<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="false"/>'
        f'<Skill enabled="true" {main_skill}><Gem nameSpec="Spark"/></Skill></SkillSet></Skills>'
        f'<Tree activeSpec="1"><Spec nodes="{nodes}"/></Tree></PathOfBuilding2>'
    )
    assert parse_pob_xml(xml)["variants"][0]["weapon_set"] == calculated


def _immune_build_xml() -> str:
    """A Chaos Inoculation build: PoB2 saves the max chaos hit of an immune character as "inf"."""
    stats = '<PlayerStat stat="ChaosMaximumHitTaken" value="inf" /><PlayerStat stat="FireMaximumHitTaken" value="-inf" />'
    return SAMPLE_POB_XML.replace("</Build>", stats + "</Build>")


def test_infinite_player_stats_are_left_out():
    stats = parse_pob_xml(_immune_build_xml())["pob_stats"]
    assert stats["defence"].get("chaos_max_hit") is None
    assert "ChaosMaximumHitTaken" not in stats["raw"] and "FireMaximumHitTaken" not in stats["raw"]
    assert stats["defence"]["life"] == 2450


def test_importing_a_chaos_immune_build_returns_the_session(tmp_path, monkeypatch):
    async def no_icons(parsed):
        return None

    monkeypatch.setattr(main_mod, "session_store", SessionStore(db_path=tmp_path / "sessions.db"))
    monkeypatch.setattr(pob_parser, "cache_build_xml", lambda xml: None)
    monkeypatch.setattr(pob_parser, "_enrich_pob_icons", no_icons)
    client = TestClient(main_mod.app, raise_server_exceptions=False)
    r = client.post("/api/pob/import", json={"code_or_url": base64.b64encode(zlib.compress(_immune_build_xml().encode())).decode()})
    assert r.status_code == 200
    assert client.get(f"/api/sessions/{r.json()['session']['id']}").status_code == 200


def test_session_left_by_a_failed_import_opens_again(tmp_path, monkeypatch):
    """Before the fix the import answered 500 after it had stored the build with Infinity in it."""
    store = SessionStore(db_path=tmp_path / "sessions.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    build = {"url": "pob2://x", "title": "X", "pob_stats": {"defence": {"life": 1, "chaos_max_hit": float("inf")}}}
    sid = store.create_session(env_key="pob2://x", loaded_build=build)["id"]
    r = TestClient(main_mod.app, raise_server_exceptions=False).get(f"/api/sessions/{sid}")
    assert r.status_code == 200
    assert r.json()["loaded_build"]["pob_stats"]["defence"] == {"life": 1, "chaos_max_hit": None}
    latest = store.get_latest_build_for_env("pob2://x")
    assert latest["pob_stats"]["defence"]["chaos_max_hit"] is None


@pytest.mark.parametrize(
    "character, ascendancy, internal_id, shared, effect, name, stat",
    [
        ("Shadow", "Assassin", 4, "36479", "13829", "Weak Points", "Impale"),
        ("Monk", "Invoker", 10, "36479", "53574", "Essence of the Storm", "Extra Lightning"),
        ("Duelist", "Knight", 3, "11037", "64346", "Combatant", "holding a Shield"),
        ("Mercenary", "Tactician", 9, "11037", "36843", "Volatile Catalyst", "Area of Effect"),
        ("Witch", "Infernalist", 1, "3823", "17324", "Power of the Dead", "Minions deal"),
        ("Sorceress", "Stormweaver", 7, "3823", None, "Elemental Force", "Elemental Resistances"),
        ("Huntress", "Amazon", 8, "19104", "39628", "Reflex Action", "Parry Damage"),
        ("Ranger", "Deadeye", 2, "19104", None, "Eagle Eye", "Accuracy Rating"),
        ("Warrior", "Titan", 6, "5710", "2327", "Brutal", "Stun Buildup"),
        ("Druid", "Oracle", 11, "5777", "54594", "Natural Essence", "Armour"),
    ],
)
def test_class_variant_import(character, ascendancy, internal_id, shared, effect, name, stat):
    # Ranger and Sorceress use the base node without a separate effect ID.
    named = SAMPLE_POB_XML.replace("Ranger", character).replace("Deadeye", ascendancy)
    imports = [named.replace("50459,4313,6789", shared)]
    if effect:
        imports.append(named.replace("50459,4313,6789", effect))
    imports.append(
        f'<PathOfBuilding2><Build/><Tree><Spec classInternalId="{internal_id}" '
        f'nodes="{shared}"/></Tree></PathOfBuilding2>'
    )
    for xml in imports:
        build = parse_pob_xml(xml)
        assert build["class_name"] == character
        passives = build["variants"][0]["passives"]
        assert passives["selected_ids"] == [shared]
        notable, = passives["notables"]
        assert notable["name"] == name
        assert stat in notable["stats"][0]


def test_active_spec_internal_class_id_without_build_class():
    xml = """<PathOfBuilding2><Build/><Tree activeSpec="2">
        <Spec classInternalId="10" nodes="36479"/>
        <Spec classInternalId="4" nodes="36479"/>
    </Tree></PathOfBuilding2>"""
    build = parse_pob_xml(xml)
    assert build["class_name"] == "Shadow"
    assert build["variants"][0]["passives"]["notables"][0]["name"] == "Weak Points"


def _minion_build_xml(own_dps: str = "0") -> str:
    return (
        f'<PathOfBuilding2><Build level="99" className="Witch"><PlayerStat stat="CombinedDPS" value="{own_dps}"/>'
        '<PlayerStat stat="Life" value="1500"/><MinionStat stat="Life" value="10866"/>'
        '<MinionStat stat="CombinedDPS" value="122656.55"/></Build></PathOfBuilding2>'
    )


def test_minion_dps_is_the_builds_dps_when_the_character_deals_none():
    offence = parse_pob_xml(_minion_build_xml())["pob_stats"]["offence"]
    assert (offence["dps"], offence["dps_source"]) == (122656.55, "MinionDPS")
    # A character that deals damage itself keeps its own number
    offence = parse_pob_xml(_minion_build_xml("5000"))["pob_stats"]["offence"]
    assert (offence["dps"], offence["dps_source"]) == (5000, "CombinedDPS")


def test_minion_build_imported_before_minion_dps_was_read(tmp_path, monkeypatch):
    monkeypatch.setattr(pob_parser, "BUILD_XML_CACHE_DIR", tmp_path)
    xml = _minion_build_xml()
    build = parse_pob_xml(xml)
    old_offence = {**build["pob_stats"]["offence"], "dps": 0, "dps_source": ""}
    old = {**build, "pob_stats": {**build["pob_stats"], "offence": old_offence}}

    # The chat reads the damage from the stored XML, without changing the stored build
    assert "DPS: 122,656.6 (MinionDPS)" in _format_compact_build({**old, "pob_xml_path": pob_parser.cache_build_xml(xml)})
    assert old["pob_stats"]["offence"]["dps"] == 0

    # Without a snapshot the local save is still recognised as this build, until it changes
    local = tmp_path / "local.xml"
    local.write_text(xml, encoding="utf-8")
    monkeypatch.setattr(pob_parser, "find_local_pob2_builds", lambda: [{"name": "local", "path": str(local)}])
    assert pob_parser.read_build_xml({**old, "local_file": str(local)}) == xml
    assert pob_parser.read_build_xml({**build, "local_file": str(local)}) == xml
    local.write_text(xml.replace('"1500"', '"1600"'), encoding="utf-8")
    assert pob_parser.read_build_xml({**old, "local_file": str(local)}) is None


def _fake_wiki(monkeypatch, failures: int, status: int = 500) -> list[str]:
    """A wiki that fails for the first ``failures`` requests; returns the list of actions it was asked for."""
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        asked.append(params["action"])
        if len(asked) <= failures:
            return httpx.Response(status)
        if params["action"] == "query":
            # Like the real wiki: an escaped title is a title that does not exist
            pages = {str(n): {"title": t, "imageinfo": [{"url": f"https://wiki/{t[5:]}"}]}
                     for n, t in enumerate(params["titles"].split("|")) if "&" not in t}
            return httpx.Response(200, json={"query": {"pages": pages}})
        if params["tables"] == "skill":
            return httpx.Response(200, json={"cargoquery": [{"title": {"active skill name": "Spark", "skill icon": "File:Spark.png"}}]})
        return httpx.Response(200, json={"cargoquery": [
            {"title": {"name": "Beira&#039;s Anguish", "inventory icon": "File:Beira&#039;s Anguish.png"}},
            {"title": {"name": "Dousing Charm", "inventory icon": "File:Dousing Charm.png"}},
        ]})

    real = httpx.AsyncClient
    monkeypatch.setattr(pob_parser.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(pob_parser, "WIKI_RETRY_DELAY_S", 0)
    return asked


def _build_without_pictures() -> dict:
    charm = {"name": "Beira's Anguish", "item_class": "Dousing Charm", "is_unique": True, "icon_url": ""}
    spark = {"name": "Spark", "icon_url": "", "gem_icon_url": "", "supports": [{"name": "Beira's Anguish", "icon_url": ""}]}
    return {"url": "pob2-local://Test", "title": "Test", "variants": [{"items": [charm], "swap_items": [], "skills": [spark]}]}


def test_item_pictures_survive_one_wiki_error(monkeypatch):
    # Both first requests fail, their second try works
    asked = _fake_wiki(monkeypatch, failures=2)
    build = _build_without_pictures()
    asyncio.run(pob_parser._enrich_pob_icons(build))
    variant = build["variants"][0]
    # The unique's own picture, not the one of its base: the wiki escapes the apostrophe
    assert variant["items"][0]["icon_url"] == "https://wiki/Beira's Anguish.png"
    assert variant["skills"][0]["icon_url"] == "https://wiki/Spark.png"
    assert variant["skills"][0]["supports"][0]["icon_url"] == "https://wiki/Beira's Anguish.png"
    assert asked == ["cargoquery"] * 4 + ["query"]


@pytest.mark.parametrize("status, requests", [(500, 4), (403, 2)])
def test_a_wiki_that_stays_down_is_asked_twice_at_most(monkeypatch, status, requests):
    asked = _fake_wiki(monkeypatch, failures=99, status=status)
    build = _build_without_pictures()
    asyncio.run(pob_parser._enrich_pob_icons(build))
    assert build["variants"][0]["items"][0]["icon_url"] == ""
    assert len(asked) == requests


def test_sync_finds_native_macos_pob2_build(tmp_path, monkeypatch):
    monkeypatch.setattr(pob_parser, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(pob_engine_mod, "find_pob2_install", lambda: None)
    for name in ("POB2_BUILDS_DIR", "USERPROFILE", "APPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(main_mod, "session_store", SessionStore(db_path=tmp_path / "sessions.db"))

    builds = tmp_path / "Library" / "Application Support" / "Path of Building (PoE2)" / "Builds"
    builds.mkdir(parents=True)
    build = builds / "Example.xml"
    build.write_text('<PathOfBuilding2><Build level="12" className="Ranger"/></PathOfBuilding2>', encoding="utf-8")

    response = TestClient(main_mod.app).post("/api/pob/sync-local", json={})
    assert response.status_code == 200, response.text
    assert response.json()["local_file"] == str(build.resolve())
    assert response.json()["class_name"] == "Ranger"
    assert response.json()["level"] == "12"


def test_a_sync_during_a_wiki_outage_keeps_the_pictures(tmp_path, monkeypatch):
    async def sync_without_wiki(file_path=None, prefer_skill=""):
        build = _build_without_pictures()
        build["variants"][0]["items"].append({"name": "New Ring", "icon_url": ""})
        return build

    store = SessionStore(db_path=tmp_path / "sessions.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    monkeypatch.setattr(main_mod, "import_local_pob2_xml", sync_without_wiki)
    before = _build_without_pictures()
    before["variants"][0]["items"][0]["icon_url"] = "charm.png"
    before["variants"][0]["skills"][0].update(icon_url="spark.png", supports=[{"name": "Beira's Anguish", "icon_url": "gem.png"}])
    session = store.create_session(title="Test", env_key=before["url"], env_title="Test", loaded_build=before)

    client = TestClient(main_mod.app)
    # From the open chat, and from another one that has no build yet
    for open_id in (session["id"], store.create_session(title="General")["id"]):
        r = client.post("/api/pob/sync-local", json={"session_id": open_id})
        assert r.status_code == 200
        variant = r.json()["variants"][0]
        assert [it["icon_url"] for it in variant["items"]] == ["charm.png", ""]
        assert variant["skills"][0]["icon_url"] == "spark.png"
        assert variant["skills"][0]["supports"][0]["icon_url"] == "gem.png"
