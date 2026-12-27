"""The chat model gets everything PoB2 knows about the build, and can look up every gem."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import app.main as main_mod
from app import pob_gems, pob_parser
from app.agent import _format_compact_build
from app.pob_details import build_details, build_section
from app.pob_engine import PobEngine, find_pob2_install
from app.pob_parser import cache_build_xml

XML = """<PathOfBuilding2>
<Build level="36" className="Ranger" ascendClassName="Deadeye" mainSocketGroup="1">
  <PlayerStat stat="CombinedDPS" value="1111.552"/><PlayerStat stat="SpiritUnreserved" value="-29"/>
  <PlayerStat stat="ChaosResist" value="0"/><Buffs buffList="Innervate" combatList="" curseList=""/>
</Build>
<Config activeConfigSet="1">
  <ConfigSet id="1"><Input name="questBeira" boolean="false"/><Placeholder name="enemyLevel" number="82"/>
  <CustomModifierBlock enabled="true">10% increased Damage</CustomModifierBlock></ConfigSet>
  <ConfigSet id="2" title="Bossing"/>
</Config>
<Import lastLeague="Test League"/>
<Items activeItemSet="1">
  <Item id="1">Rarity: RARE
Worn Bow
Cultist Bow
Unique ID: abc
Item Level: 34
Quality: 9
Implicits: 0
{fractured}Adds 1 to 10 Lightning Damage</Item>
  <Item id="2">Rarity: RARE
Spare Bow
Shortbow
Item Level: 8
Implicits: 0
46% increased Physical Damage</Item>
  <ItemSet id="1"><Slot name="Weapon 1" itemId="1"/></ItemSet>
  <ItemSet id="2" title="Old gear"><Slot name="Weapon 1" itemId="2"/></ItemSet>
</Items>
<Notes>Buy a better quiver</Notes>
<Skills activeSkillSet="1">
  <SkillSet id="1">
    <Skill enabled="true"><Gem nameSpec="Lightning Arrow" level="9" quality="10" enabled="true"/></Skill>
    <Skill enabled="false"><Gem nameSpec="Ice Nova" level="3" quality="0" enabled="true"/></Skill>
  </SkillSet>
  <SkillSet id="2" title="Mapping"><Skill enabled="true"><Gem nameSpec="Spark" level="5" enabled="true"/></Skill></SkillSet>
</Skills>
<Tree activeSpec="1"><Spec title="Now" nodes="1,2"/><Spec title="Endgame" nodes="1,2,3"/></Tree>
</PathOfBuilding2>"""

SKILLS = [
    {
        "main": True, "enabled": True, "stats": {"CombinedDPS": 1111.552},
        "gems": [
            {"name": "Lightning Arrow", "level": 9, "quality": 10, "effects": ["Chains 2 times"]},
            {"name": "Rapid Attacks I", "level": 1, "quality": 0, "effects": ["15% increased Attack Speed"]},
        ],
    },
    {"main": False, "enabled": True, "gems": [{"name": "Rapid Attacks I", "level": 1, "effects": ["15% increased Attack Speed"]}]},
]


@pytest.fixture
def snapshot(monkeypatch, tmp_path: Path) -> str:
    monkeypatch.setattr(pob_parser, "BUILD_XML_CACHE_DIR", tmp_path)
    main_mod._skill_details.cache_clear()
    yield cache_build_xml(XML, tmp_path)
    main_mod._skill_details.cache_clear()


def test_details_hold_every_kind_of_pob2_data():
    text = build_details(XML, SKILLS, "ab" * 20)
    for expected in (
        "SpiritUnreserved=-29", "Zero: ChaosResist", "buff: Innervate",
        "questBeira=false", "enemyLevel=82", "10% increased Damage", "Bossing",
        "Worn Bow; Cultist Bow; Item Level: 34; Quality: 9",
        "Spare Bow (Rare): Shortbow; Item Level: 8; 46% increased Physical Damage", "Old gear",
        "switched off: Ice Nova (Lv 3)", "'Mapping', not in use: Spark (Lv 5)",
        "Endgame: 3 nodes: 1,2,3", "Buy a better quiver", "Test League", "ab" * 20,
        "[main skill in PoB2]: CombinedDPS=1111.55", "Lightning Arrow (Lv 9, 10% quality)",
    ):
        assert expected in text, expected
    not_equipped = text.split("NOT equipped")[1].split("###")[0]
    assert "Worn Bow" not in not_equipped
    assert "Unique ID" not in text
    assert text.count("15% increased Attack Speed") == 1  # one explanation for a support used twice


def test_details_survive_broken_or_empty_files():
    assert build_details("<not xml") == ""
    assert build_details("<PathOfBuilding2/>") == ""


def test_main_chat_and_overlay_chat_get_the_same_build(monkeypatch, snapshot: str):
    monkeypatch.setattr(main_mod.pob_engine, "skill_details", lambda build_xml: SKILLS)
    tree = {"selected_ids": ["1", "2"], "keystones": [], "notables": []}
    variant = {"id": "active", "title": "T", "items": [], "skills": [{"name": "Lightning Arrow"}], "passives": tree}
    stored = {"url": "pob2-local://t", "title": "T", "pob_xml_path": snapshot, "variants": [variant]}
    overlay = {**stored, "variants": [{**variant, "passives": {"selected_ids": [], "keystones": [], "notables": []}}]}
    overlay["pob_xml_path"] = "C:/secret.xml"  # a client never chooses the file
    web = {"url": stored["url"], "title": "T", "items": [], "skills": variant["skills"], "passives": tree}

    def prompt(sent: dict) -> str:
        build = main_mod._chat_build_with_snapshot(sent, {"loaded_build": stored})
        return _format_compact_build(asyncio.run(main_mod._with_skill_details(build)))

    for text in (prompt(overlay), prompt(web)):
        for expected in ("SpiritUnreserved=-29", "Spare Bow", "15% increased Attack Speed", "Buy a better quiver"):
            assert expected in text


def test_chat_works_without_pob2_and_asks_it_again_later(monkeypatch, snapshot: str):
    answers = [None, SKILLS]
    monkeypatch.setattr(main_mod.pob_engine, "skill_details", lambda build_xml: answers.pop(0))
    build = {"title": "T", "pob_xml_path": snapshot}
    first = asyncio.run(main_mod._with_skill_details(build))
    assert "pob_skill_details" not in first
    assert "SpiritUnreserved=-29" in _format_compact_build(first)
    assert asyncio.run(main_mod._with_skill_details(build))["pob_skill_details"] == SKILLS


def test_raw_sections_only_from_a_stored_build(snapshot: str):
    build_id = Path(snapshot).stem
    assert "Items" in build_section(build_id)["sections"]
    assert "Spare Bow" in build_section(build_id, "items")["xml"]
    assert "error" in build_section(build_id, "Nope")
    assert "error" in build_section("../../.env")
    assert "error" in build_section("0" * 40)


GEMS = [
    {"name": "Lightning Arrow", "support": False, "types": ["Attack", "Projectile"], "effects": ["Chains 2 times"]},
    {"name": "Spark", "support": False, "types": ["Spell", "Projectile"]},
    {"name": "Rapid Attacks I", "support": True, "require": ["Attack"], "effects": ["15% increased Attack Speed"]},
    {"name": "Either", "support": True, "require": ["Attack", "Spell", "OR"], "exclude": ["Herald"]},
    {"name": "No Attacks", "support": True, "require": ["Projectile"], "exclude": ["Attack"]},
    {"name": "Not Spells", "support": True, "require": ["Projectile", "Spell", "NOT", "AND"]},
    {"name": "Old One", "support": True, "require": [], "legacy": True},
]


def test_supports_follow_pob2s_type_rules(monkeypatch):
    monkeypatch.setattr(pob_gems, "load_gems", lambda: GEMS)

    def names(**kw: object) -> list[object]:
        gems = pob_gems.search_gems(**kw)["gems"]
        assert isinstance(gems, list)
        return [g["name"] for g in gems]

    assert names(for_skill="lightning arrow") == ["Rapid Attacks I", "Either", "Not Spells"]
    assert names(for_skill="Spark") == ["Either", "No Attacks"]
    assert names(query="attack speed", kind="support") == ["Rapid Attacks I"]
    assert pob_gems.search_gems(for_skill="Lightning")["similar"] == ["Lightning Arrow"]
    limited = pob_gems.search_gems(kind="support", limit=1)
    assert limited["total"] == 4 and limited["more_names"] == ["Either", "No Attacks", "Not Spells"]


def test_a_skill_from_a_weapon_or_item_takes_supports_but_is_no_gem_to_find(monkeypatch):
    bow_shot = {"name": "Bow Shot", "support": False, "types": ["Attack", "Projectile"], "from_item": True}
    same_name = {"name": "Spark", "support": False, "types": ["Attack"], "from_item": True}
    item_support = {"name": "Of An Item", "support": True, "require": [], "from_item": True}
    monkeypatch.setattr(pob_gems, "load_gems", lambda: [bow_shot, same_name, item_support, *GEMS])

    def names(**kw: object) -> list[object]:
        gems = pob_gems.search_gems(**kw)["gems"]
        assert isinstance(gems, list)
        return [g["name"] for g in gems]

    assert names(for_skill="Bow Shot") == ["Rapid Attacks I", "Either", "Not Spells"]
    assert names(for_skill="Spark") == ["Either", "No Attacks"]  # the gem, not the item's skill
    assert names(name="Bow Shot") == names(name="Of An Item") == []


def test_a_skill_from_the_passive_tree_takes_supports_but_is_no_gem_to_find(monkeypatch):
    tree_skill = {"name": "Time Stop", "support": False, "types": ["Spell", "Projectile"], "from_tree": True}
    same_name = {"name": "Spark", "support": False, "types": ["Attack"], "from_tree": True}
    monkeypatch.setattr(pob_gems, "load_gems", lambda: [tree_skill, same_name, *GEMS])

    def names(**kw: object) -> list[object]:
        gems = pob_gems.search_gems(**kw)["gems"]
        assert isinstance(gems, list)
        return [g["name"] for g in gems]

    assert names(for_skill="Time Stop") == ["Either", "No Attacks"]
    assert names(for_skill="Spark") == ["Either", "No Attacks"]  # the gem, not the tree's skill
    assert names(name="Time Stop") == []
    assert names(name="Spark") == ["Spark"]


def test_gem_list_is_kept_until_pob2_changes(monkeypatch, tmp_path: Path):
    (tmp_path / "Data" / "Skills").mkdir(parents=True)
    gems_lua = tmp_path / "Data" / "Gems.lua"
    gems_lua.write_text("one", encoding="utf-8")
    calls = []
    monkeypatch.setattr(pob_gems, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(pob_gems, "CACHE_PATH", tmp_path / "gems.json")
    monkeypatch.setattr(pob_gems.pob_engine, "all_gems", lambda: calls.append(1) or GEMS)
    assert pob_gems.load_gems() == GEMS
    assert pob_gems.load_gems() == GEMS
    assert len(calls) == 1
    gems_lua.write_text("a new version", encoding="utf-8")
    pob_gems.load_gems()
    assert len(calls) == 2
    monkeypatch.setattr(pob_gems, "find_pob2_install", lambda: None)
    assert "error" in pob_gems.search_gems()


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_describes_its_gems():
    engine = PobEngine()
    try:
        gems = {g["name"]: g for g in PobEngine.all_gems(engine) or []}
    finally:
        engine.shutdown()
    arrow, rapid = gems["Lightning Arrow"], gems["Rapid Attacks I"]
    assert gems["Time Freeze"].get("from_tree") and not arrow.get("from_tree")
    assert any("Attack Speed" in line for line in rapid["effects"])
    assert pob_gems.can_support(rapid, arrow) and not pob_gems.can_support(rapid, gems["Spark"])
    json.dumps(gems)


class _AdviceFakePob:
    def __init__(self, supports: tuple[str, ...]) -> None:
        self.gems: list[str] = ["Lightning Arrow", *supports]

    def _stats(self, gems: list[str]) -> dict[str, float]:
        multipliers: dict[str, float] = {
            "Speed I": 1.11,
            "Speed II": 1.30,
            "Vampirism": 1.01,
            "More Damage": 1.20,
        }
        dps = 1000.0
        for name in gems[1:]:
            dps *= multipliers.get(name, 1.0)
        return {"CombinedDPS": dps, "Str": 100.0, "ReqStr": 10.0, "SpiritUnreserved": 0.0}

    def skill_details(self, xml: str) -> list[dict[str, object]]:
        del xml
        gem_rows: list[dict[str, object]] = [
            {"name": n, "support": i > 0, "enabled": True} for i, n in enumerate(self.gems)
        ]
        return [{"index": 1, "main": True, "enabled": True, "gems": gem_rows, "stats": self._stats(self.gems)}]

    def support_conditions(self, xml: str, group: int) -> list[dict[str, object]]:
        del xml, group
        return []

    def try_supports(
        self,
        xml: str,
        group: int,
        variants: list[list[dict[str, object]]],
        budget: float,
    ) -> dict[str, object]:
        del xml, group, budget
        results: list[dict[str, float]] = []
        for variant in variants:
            gems: list[str | None] = [*self.gems, None]
            for change in variant:
                raw_idx = change["index"]
                assert isinstance(raw_idx, int)
                raw_gem = change.get("gem")
                gems[raw_idx - 1] = raw_gem if isinstance(raw_gem, str) else None
            names = [g for g in gems if g is not None]
            results.append(self._stats(names))
        return {"base": self._stats(self.gems), "results": results}


def test_load_gems_preserves_all_poa_gems_fields_end_to_end(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app import support_advice as advice

    (tmp_path / "Data" / "Skills").mkdir(parents=True)
    (tmp_path / "Data" / "Gems.lua").write_text("v1", encoding="utf-8")
    payload: list[dict[str, object]] = [
        {
            "id": "LA",
            "name": "Lightning Arrow",
            "support": False,
            "types": ["Attack"],
            "max_level": 20,
            "str": 0,
            "dex": 50,
            "int": 50,
        },
        {
            "id": "SpeedI",
            "name": "Speed I",
            "support": True,
            "tier": 1,
            "family": ["Speed"],
            "effects": ["Supported Skills deal more Damage"],
            "add_types": ["Duration"],
            "gems_only": True,
        },
        {
            "id": "SpeedII",
            "name": "Speed II",
            "support": True,
            "tier": 2,
            "family": ["Speed"],
            "effects": ["Supported Skills deal more Damage"],
        },
        {
            "id": "Vampirism",
            "name": "Vampirism",
            "support": True,
            "tier": 1,
            "family": ["Vampirism"],
            "effects": ["Supported Skills leach"],
            "not_calculated": ["+10% Uncalculated"],
            "nothing_calculated": True,
        },
        {
            "id": "MoreDamage",
            "name": "More Damage",
            "support": True,
            "tier": 2,
            "family": ["MoreDamage"],
            "effects": ["Supported Skills deal more Damage"],
        },
    ]
    calls: list[int] = []

    def _fake_install() -> Path:
        return tmp_path

    def _fake_all_gems() -> list[dict[str, object]]:
        calls.append(1)
        return payload

    monkeypatch.setattr(pob_gems, "find_pob2_install", _fake_install)
    monkeypatch.setattr(pob_gems, "CACHE_PATH", tmp_path / "gems.json")
    monkeypatch.setattr(pob_gems.pob_engine, "all_gems", _fake_all_gems)

    cold = pob_gems.load_gems()
    cached = pob_gems.load_gems()
    assert len(calls) == 1
    assert cold == payload
    assert cached == payload
    assert cold is not None
    speed_i = next(g for g in cold if g["name"] == "Speed I")
    assert isinstance(speed_i["family"], list)
    assert speed_i["family"] == ["Speed"]
    assert speed_i["add_types"] == ["Duration"]
    assert speed_i["gems_only"] is True

    la_search = pob_gems.search_gems(name="Lightning Arrow")
    la_gems = la_search["gems"]
    assert isinstance(la_gems, list)
    assert la_gems[0]["max_level"] == 20
    assert la_gems[0]["attribute"] == "Dex/Int"

    speed_search = pob_gems.search_gems(name="Speed I")
    speed_gems = speed_search["gems"]
    assert isinstance(speed_gems, list)
    assert speed_gems[0]["family"] == ["Speed"]

    advice_out = advice.support_advice("<x/>", _AdviceFakePob(("Speed I", "Vampirism")))
    skills = advice_out["skills"]
    assert isinstance(skills, list)
    skill = skills[0]
    assert isinstance(skill, dict)
    current = {s["name"]: s for s in skill["current_supports"]}
    assert current["Vampirism"]["not_calculated"] == ["+10% Uncalculated"]
    assert current["Vampirism"]["nothing_calculated"] is True
    swaps = skill["swaps"]
    assert all(s["take_out"] != "Vampirism" for s in swaps)
    assert all(s["put_in"] != "Speed II" for s in swaps)

