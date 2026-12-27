"""Direct unit tests for _pob_xml_types, _pob_xml_icons, _pob_xml_local, and _pob_xml_parse."""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
import warnings
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator, Mapping
from pathlib import Path

import pytest

from app import _pob_xml_icons as xml_icons
from app import _pob_xml_local as xml_local
from app import _pob_xml_types as xml_types

_FALLBACK_SLOT_LABELS: dict[str, str] = {
    "mainHand": "Main Hand",
    "offHand": "Off Hand / Quiver",
    "helmet": "Helmet",
    "body": "Body Armour",
    "gloves": "Gloves",
    "boots": "Boots",
    "amulet": "Amulet",
    "belt": "Belt",
    "leftRing": "Left Ring",
    "rightRing": "Right Ring",
    "extraRing": "Extra Ring",
    "flask1": "Flask 1",
    "flask2": "Flask 2",
    "charm1": "Charm 1",
    "charm2": "Charm 2",
    "charm3": "Charm 3",
}


def _load_xml_parse() -> types.ModuleType:
    """Import app._pob_xml_parse, stubbing mobalytics_parser only if optional HTTP deps are absent."""
    try:
        return importlib.import_module("app._pob_xml_parse")
    except ModuleNotFoundError:
        stub = types.ModuleType("app.mobalytics_parser")
        stub.__dict__["SLOT_LABELS"] = _FALLBACK_SLOT_LABELS
        prior = sys.modules.get("app.mobalytics_parser")
        sys.modules["app.mobalytics_parser"] = stub
        try:
            return importlib.import_module("app._pob_xml_parse")
        finally:
            if prior is None:
                sys.modules.pop("app.mobalytics_parser", None)
            else:
                sys.modules["app.mobalytics_parser"] = prior


xml_parse = _load_xml_parse()


class _FakeHeaders:
    def __init__(self, values: Mapping[str, str]) -> None:
        self._values = dict(values)

    def get(self, key: str, /) -> str | None:
        return self._values.get(key)


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        headers: Mapping[str, str] | None = None,
        chunks: list[bytes] | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers = _FakeHeaders(headers or {})
        self._chunks = chunks or []
        self.raised = False

    def raise_for_status(self) -> object:
        self.raised = True
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")
        return None

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk


class _FakeKeyCtx:
    def __init__(self, key: object) -> None:
        self._key = key
        self.exited = False

    def __enter__(self) -> object:
        return self._key

    def __exit__(self, *_args: object) -> None:
        self.exited = True


def test_typed_dict_wrappers() -> None:
    variant = xml_types.BuildVariantDict({"id": "v1", "title": "Main", "items": []})
    build = xml_types.BuildDict({"title": "Demo", "variants": [variant], "pob_stats": {}})
    local = xml_types.LocalBuildDict({"name": "b", "path": "/tmp/b.xml", "modified_at": 1.5})
    assert variant["id"] == "v1"
    assert build["variants"][0]["title"] == "Main"
    assert local["modified_at"] == 1.5


def test_active_child_set_no_deprecation_warning() -> None:
    root = ET.fromstring(
        '<Items><ItemSet id="1"><Slot name="Helmet" itemId="1"/></ItemSet>'
        '<ItemSet id="2"><Slot name="Boots" itemId="2"/></ItemSet></Items>'
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        picked = xml_types.active_child_set(root, "ItemSet", "2")
        fallback = xml_types.active_child_set(root, "ItemSet", "999")
        missing = xml_types.active_child_set(root, "Missing", "1")
    assert picked is not None and picked.attrib["id"] == "2"
    assert fallback is not None and fallback.attrib["id"] == "1"
    assert missing is None
    assert not [w for w in caught if issubclass(w.category, DeprecationWarning)]


def test_xml_types_numeric_helpers() -> None:
    assert xml_types.csv_digit_ids("1, abc, 42 ,") == ["1", "42"]
    assert xml_types.csv_digit_ids(None) == []
    assert xml_types.to_number("10.0") == 10
    assert xml_types.to_number("12.345") == 12.35
    assert xml_types.to_number("inf") is None
    assert xml_types.to_number("bad") is None
    assert xml_types.as_opt_number(True) is None
    assert xml_types.as_opt_number(float("nan")) is None
    assert xml_types.as_opt_number(7) == 7
    assert xml_types.as_opt_number("3.5") == 3.5
    assert xml_types.as_float("4") == 4.0
    assert xml_types.as_float(None) is None


def test_xml_types_dict_and_list_helpers() -> None:
    assert xml_types.is_obj_dict({"a": 1})
    assert xml_types.is_obj_tuple((1, 2))
    assert xml_types.as_dict({1: "x", "a": 2}) == {"a": 2}
    assert xml_types.as_dict("nope") == {}
    assert xml_types.as_opt_dict("nope") is None
    assert xml_types.as_opt_dict({"k": "v"}) == {"k": "v"}
    assert xml_types.as_list("str") == []
    assert xml_types.as_list((1, 2)) == [1, 2]
    assert xml_types.as_dict_list([{"a": 1}, "bad"]) == [{"a": 1}]


def test_xml_types_string_and_mutable_helpers() -> None:
    assert xml_types.as_str(None, "d") == "d"
    assert xml_types.as_str(5) == "5"
    assert xml_types.as_str_list([1, "two"]) == ["1", "two"]
    assert xml_types.dict_of_str_lists({"a": [1, 2], "empty": [], "bad": "x"}) == {"a": ["1", "2"]}
    assert xml_types.first_dict_item([{"x": 1}]) == {"x": 1}
    assert xml_types.first_dict_item([]) == {}
    mutable = xml_types.as_mutable_dict_list([{"x": 1}, {1: "skip"}, "bad"])
    assert mutable == [{"x": 1}]
    assert xml_types.as_mutable_dict_list("bad") == []


def test_xml_icons_name_and_payload_helpers() -> None:
    cands = xml_icons.candidate_wiki_names("Expert Simmering Life Flask of the Lynx")
    assert "Expert Simmering Life Flask of the Lynx" in cands
    assert "Simmering Life Flask" in cands
    assert xml_icons.candidate_wiki_names("   ") == []
    assert "Rapid Attacks" in xml_icons.candidate_wiki_names("Rapid Attacks II")

    clause = xml_icons.sql_in_clause({"Beira's Anguish", "A\\B"})
    assert "Beira\\'s Anguish" in clause
    assert "A\\\\B" in clause
    spec = xml_icons.IconQuerySpec("items", "name", "inventory_icon", {"Iron Ring"}, 10)
    params = xml_icons.build_cargo_params(spec)
    assert params["tables"] == "items" and params["limit"] == "10"

    parsed_files = xml_icons.parse_cargo_icon_files(
        {"cargoquery": [{"title": {"name": "Beira&#039;s Anguish", "inventory icon": "File:Ring.png"}}]},
        "name",
        "inventory_icon",
    )
    assert parsed_files == {"beira's anguish": "File:Ring.png"}

    chunks = xml_icons.chunk_file_titles([f"File:{i}.png" for i in range(50)])
    assert [len(c) for c in chunks] == [45, 5]

    urls = xml_icons.parse_imageinfo_urls(
        {"query": {"pages": {"1": {"title": "File:Ring.png", "imageinfo": [{"url": "https://img/r.png"}]}}}}
    )
    assert urls == {"File:Ring.png": "https://img/r.png"}


def test_xml_icons_lookup_apply_fetch_and_reuse() -> None:
    items: list[dict[str, object]] = [{"name": "Iron Ring", "item_class": "Ring", "is_unique": True, "icon_url": ""}]
    skills: list[dict[str, object]] = [
        {"name": "Spark", "icon_url": "", "gem_icon_url": "", "supports": [{"name": "Pierce II", "icon_url": ""}]}
    ]
    variant: dict[str, object] = {"items": items, "swap_items": [], "squire_items": [], "skills": skills}
    assert len(xml_icons.collect_variant_items(variant)) == 1
    item_names, skill_names = xml_icons.collect_lookup_names(items, skills)
    assert "Iron Ring" in item_names and "Pierce" in item_names and "Spark" in skill_names

    async def fake_query(params: Mapping[str, str]) -> dict[str, object]:
        if params["action"] == "cargoquery":
            if params["tables"] == "items":
                return {"cargoquery": [{"title": {"name": "Iron Ring", "inventory_icon": "File:Ring.png"}}]}
            return {"cargoquery": [{"title": {"active_skill_name": "Spark", "skill_icon": "File:Spark.png"}}]}
        return {
            "query": {
                "pages": {
                    "1": {"title": "File:Ring.png", "imageinfo": [{"url": "https://img/ring.png"}]},
                    "2": {"title": "File:Spark.png", "imageinfo": [{"url": "https://img/spark.png"}]},
                }
            }
        }

    item_files, skill_files, url_map = asyncio.run(xml_icons.fetch_all_icon_urls(fake_query, items, skills))
    xml_icons.apply_resolved_icons(items, skills, (item_files, skill_files), url_map)
    assert items[0]["icon_url"] == "https://img/ring.png"
    assert skills[0]["icon_url"] == "https://img/spark.png"

    new_item: dict[str, object] = {"name": "Iron Ring", "icon_url": ""}
    missing_item: dict[str, object] = {"name": "Unknown Ring", "icon_url": ""}
    new_build = {"variants": [{"items": [new_item, missing_item], "skills": [{"name": "Spark", "supports": []}]}]}
    prev_build = {"variants": [variant]}
    missing = xml_icons.reuse_icons(new_build, prev_build)
    assert new_item["icon_url"] == "https://img/ring.png"
    assert missing == [missing_item]


def test_xml_icons_empty_fetch() -> None:
    async def empty_query(_params: Mapping[str, str]) -> dict[str, object]:
        return {}

    item_files, skill_files, merged = asyncio.run(xml_icons.fetch_all_icon_urls(empty_query, [], []))
    assert item_files == {} and skill_files == {} and merged == {}


def test_xml_local_urls_and_limited_response() -> None:
    allowed = {"pobb.in", "pastebin.com"}
    assert xml_local.build_fetch_url("https://www.pobb.in/abc123", allowed) == "https://pobb.in/abc123/raw"
    assert xml_local.build_fetch_url("https://pastebin.com/xyz", allowed) == "https://pastebin.com/raw/xyz"
    with pytest.raises(ValueError, match="Only pobb.in"):
        xml_local.build_fetch_url("http://pobb.in/abc", allowed)
    with pytest.raises(ValueError, match="Invalid pobb.in"):
        xml_local.build_fetch_url("https://pobb.in/", allowed)
    with pytest.raises(ValueError, match="Invalid pastebin.com"):
        xml_local.build_fetch_url("https://pastebin.com/", allowed)

    ok_resp = _FakeResponse(chunks=[b"  hello ", b"world  "])
    assert asyncio.run(xml_local.read_limited_response(ok_resp, 100)) == "hello world"
    assert ok_resp.raised
    with pytest.raises(ValueError, match="redirect"):
        asyncio.run(xml_local.read_limited_response(_FakeResponse(status_code=302), 100))
    with pytest.raises(ValueError, match="large"):
        asyncio.run(xml_local.read_limited_response(_FakeResponse(headers={"content-length": "500"}), 100))
    with pytest.raises(ValueError, match="large"):
        asyncio.run(xml_local.read_limited_response(_FakeResponse(chunks=[b"a" * 60, b"b" * 60]), 100))


def test_xml_local_platform_and_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert xml_local.windows_documents_dirs("linux") == []
    assert xml_local.linux_documents_dirs("win32") == []
    ctx = _FakeKeyCtx("key-obj")
    assert xml_local._read_winreg_value(ctx, lambda k, name: (f"{k}:{name}", 1)) == "key-obj:Personal"
    assert ctx.exited
    assert xml_local._enter_winreg_key(object(), None) is None

    home = tmp_path / "home"
    xdg_cfg = home / ".config"
    xdg_cfg.mkdir(parents=True)
    (xdg_cfg / "user-dirs.dirs").write_text('XDG_DOCUMENTS_DIR="$HOME/Docs"\n', encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_cfg))
    monkeypatch.delenv("POB2_BUILDS_DIR", raising=False)
    monkeypatch.delenv("USERPROFILE", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    docs = xml_local.linux_documents_dirs("linux")
    assert docs == [home / "Docs"]
    assert xml_local._resolve_xdg_raw_path("$HOME", home) == home
    assert xml_local._resolve_xdg_raw_path("", home) is None
    assert xml_local._parse_xdg_docs_line("OTHER=/x", home) is None

    build_dir = home / "Docs" / "Path of Building (PoE2)" / "Builds"
    build_dir.mkdir(parents=True)
    sample = build_dir / "hero.xml"
    sample.write_text("<PathOfBuilding2/>", encoding="utf-8")
    assert xml_local.read_existing_file(sample) == "<PathOfBuilding2/>"
    assert xml_local.read_existing_file(tmp_path / "missing.xml") is None
    assert xml_local.read_existing_file(None) is None

    monkeypatch.setenv("POB2_BUILDS_DIR", str(build_dir))
    entries = xml_local.collect_local_pob2_builds("linux", [], docs)
    assert len(entries) == 1 and entries[0]["name"] == "hero"


def test_xml_parse_weapon_sets_items_and_meta() -> None:
    assert xml_parse.active_weapon_set({"weaponSet": "2"}) == 2
    assert xml_parse.active_weapon_set({"useSecondWeaponSet": "true"}) == 2
    assert xml_parse.active_weapon_set({}) == 1

    sk1 = ET.fromstring('<Skill set1="false" set2="true"/>')
    assert xml_parse.calculated_weapon_set(1, [sk1], "1", False) == 2
    assert xml_parse.calculated_weapon_set(1, [], "1", False) == 1

    built = xml_parse.build_item(
        {"name": "Iron Ring", "base_type": "Iron Ring", "rarity": "Normal", "quality": 10, "sockets": 1},
        "leftRing",
        "Left Ring",
    )
    assert built["slug"] == "iron-ring" and built["quality"] == 10
    assert xml_parse.skill_display_name("ManaDrainPlayer") == "Mana Drain"

    raw_item = (
        "Rarity: RARE\nDoom Band\nIron Ring\nQuality: +20%\n"
        "Sockets: S S\nRune: Iron Rune\nImplicits: 1\n"
        "{rune}+10 to Strength\n{range:0.5}+(10-20) to Maximum Life\n"
    )
    parsed = xml_parse.parse_pob_item_block(raw_item)
    assert parsed["rarity"] == "Rare"
    assert parsed["name"] == "Doom Band"
    assert parsed["quality"] == 20
    assert parsed["sockets"] == 2
    assert parsed["runes"] == ["Iron Rune"]
    assert parsed["rune_mods"] == ["+10 to Strength"]
    assert "+15 to Maximum Life" in parsed["modifiers"]


_SAMPLE_BUILD_XML = (
    '<PathOfBuilding2>'
    '<Build className="Ranger" ascendClassName="None" level="85" mainSocketGroup="1">'
    '<PlayerStat stat="Life" value="2500"/>'
    '<MinionStat stat="CombinedDPS" value="1200"/>'
    '</Build>'
    '<Import lastCharacterHash="abc123"/>'
    '<Notes>Sample notes</Notes>'
    '<Config activeConfigSet="1"><ConfigSet id="1" title="Boss">'
    '<Input name="enemyIsBoss" string="Pinnacle"/>'
    '<Input name="enemyLevel" number="82"/>'
    '<Input name="usePowerCharges" boolean="true"/>'
    '<Input name="disabledFlag" boolean="false"/>'
    '</ConfigSet></Config>'
    '<Items activeItemSet="1">'
    '<Item id="1">Rarity: UNIQUE\nHeadhunter\nHeavy Belt\nImplicits: 0\n+50 to Strength</Item>'
    '<ItemSet id="1" weaponSet="1"><Slot name="Belt" itemId="1"/></ItemSet>'
    '</Items>'
    '<Skills activeSkillSet="1"><SkillSet id="1">'
    '<Skill enabled="true"><Gem nameSpec="Spark" level="20" quality="20"/>'
    '<Gem nameSpec="Pierce" skillId="SupportPierce" level="5" quality="0"/></Skill>'
    '<Skill source="Thorns"><Gem nameSpec="Thorns"/></Skill>'
    '</SkillSet></Skills>'
    '<Tree activeSpec="1"><Spec nodes="100,200" classInternalId="2">'
    '<WeaponSet1 nodes="100"/>'
    '<Overrides><AttributeOverride strNodes="200"/></Overrides>'
    '<Sockets><Socket nodeId="300" itemId="1"/></Sockets>'
    '</Spec></Tree>'
    '</PathOfBuilding2>'
)


def test_xml_parse_stats_and_config() -> None:
    root = ET.fromstring(_SAMPLE_BUILD_XML)
    build_el, cls_name, asc, level, pob_char, notes = xml_parse.read_build_header(root)
    assert cls_name == "Ranger" and asc == "" and level == "85"
    assert pob_char == "abc123" and notes == "Sample notes"

    stats = xml_parse.parse_pob_player_stats(build_el)
    assert stats["offence"]["dps"] == 1200
    assert stats["offence"]["dps_source"] == "MinionDPS"
    assert xml_parse.parse_pob_player_stats(None) == {}

    cfg = xml_parse.parse_pob_config(root, -60)
    assert cfg["title"] == "Boss" and cfg["enemy_level"] == 82
    assert cfg["inputs"]["usePowerCharges"] is True
    assert "disabledFlag" not in cfg["inputs"]
    assert xml_parse.parse_pob_config(ET.fromstring("<PathOfBuilding2/>"), -60) == {}


def test_xml_parse_sections_and_metadata() -> None:
    root = ET.fromstring(_SAMPLE_BUILD_XML)
    build_el, cls_name, asc, _level, _pob_char, _notes = xml_parse.read_build_header(root)

    items_sec = xml_parse.parse_items_section(root, {"Belt": "belt"}, {})
    assert len(items_sec.equipped_items) == 1 and items_sec.equipped_items[0]["name"] == "Headhunter"

    skills_out, candidates = xml_parse.parse_skills_section(root)
    assert len(candidates) == 2 and len(skills_out) == 1
    assert skills_out[0]["name"] == "Spark"
    assert skills_out[0]["supports"][0]["name"] == "Pierce"

    supports: list[dict[str, object]] = []
    state = xml_parse._SkillParseState()
    gem = ET.fromstring('<Gem nameSpec="Arc" level="10" quality="5"/>')
    next_state = xml_parse._consume_gem_element(0, gem, "", state, supports=supports)
    assert next_state.active_name == "Arc" and supports == []

    tree_sec = xml_parse.parse_tree_section(root, items_sec.items_by_id, cls_name, asc)
    assert len(tree_sec.jewels) == 1
    assert xml_parse.has_extra_weapon_set([{"stats": ["Allocates an additional Weapon Set"]}])
    title, tags = xml_parse.build_metadata(build_el, tree_sec.class_name, skills_out)
    assert "Lv 85" in title and "PoB2 Import" in tags
    assert xml_parse.main_skill_name(root) == "Spark"
