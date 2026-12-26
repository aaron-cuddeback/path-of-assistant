from __future__ import annotations

import base64
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

import app.build_guide as guide_mod
import app.main as main_mod
from app.build_guide import check_want, guide_view, parse_guide, suggest_stage
from app.sessions import SessionStore


def _build(name: str, *slots: dict) -> dict:
    return {"name": name, "inventory_slots": list(slots)}


def _zip(files: dict[str, dict]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, json.dumps(data))
    return out.getvalue()


def _slot(data: dict, slot: str) -> dict:
    return parse_guide("x.build", json.dumps(data).encode())["stages"][0]["slots"][slot][0]


def test_official_example_text():
    # From the game's own Build Planner documentation
    entry = _slot(_build("Titan", {
        "inventory_id": "Boots1",
        "additional_text": "<red>{Armour (Str Base)}\n\n<grey>{Stat Priority\n-------------------\n"
                           "1. Increased Movement Speed\n2. Increased Health}",
    }), "boots")
    assert entry["base"] == "Armour (Str Base)"
    assert entry["wants"] == ["Increased Movement Speed", "Increased Health"]
    assert entry["notes"] == [] and entry["levels"] == [0, 100]


def test_site_exports_text():
    entry = _slot(_build("Shaman", {"inventory_id": "Helm1", "additional_text": (
        "<m>{<b>{Masked Greathelm}\n100% increased Armour\n<i>{STAT PRIORITY:\n1. Maximum Life\n"
        "2. Adds # to # Physical\nDamage to Attacks\n\nIt is mandatory to have \"Idol of Eeshta\" socketed.}}"
    )}), "helmet")
    assert entry["base"] == "Masked Greathelm"
    assert entry["wants"] == ["Maximum Life", "Adds # to # Physical Damage to Attacks"]
    assert entry["notes"] == ['It is mandatory to have "Idol of Eeshta" socketed.']
    plain = _slot(_build("Lich", {"inventory_id": "Flask1", "additional_text": "Life Flask\n33% increased Charges gained"}), "flask1")
    assert plain["wants"] == ["33% increased Charges gained"]


def test_weapon_sets_flasks_and_levels():
    guide = parse_guide("x.build", json.dumps(_build(
        "B",
        {"inventory_id": "Weapon2", "unique_name": "The Hammer of Faith"},
        {"inventory_id": "Flask1", "additional_text": "Life Flask"},
        {"inventory_id": "Flask1", "additional_text": "Mana Flask"},
        {"inventory_id": "Charm1", "slot_x": 2, "additional_text": "Ruby Charm"},
        {"inventory_id": "Belt1", "level_interval": [0, 40], "additional_text": "Rawhide Belt"},
        {"inventory_id": "Belt1", "level_interval": 41, "additional_text": "Heavy Belt"},
    )).encode())
    for level, belt in ((30, "Rawhide Belt"), (41, "Heavy Belt")):
        slots = guide_view(guide, {"level": str(level)})["slots"]
        assert slots["belt"]["base"] == belt
    assert slots["mainHandSwap"]["unique"] == "The Hammer of Faith"
    assert (slots["flask1"]["base"], slots["flask2"]["base"]) == ("Life Flask", "Mana Flask")
    assert slots["charm3"]["base"] == "Ruby Charm"


def test_zip_stages_are_ordered_and_suggested_by_level():
    belt = {"inventory_id": "Belt1", "additional_text": "Any Belt"}
    guide = parse_guide("ED Lich.zip", _zip({
        "c.build": _build("Endgame - ED", belt), "b.build": _build("ACT 2 - ED", belt), "a.build": _build("ACT 1 - ED", belt),
    }))
    assert guide["name"] == "ED Lich"
    assert [s["name"] for s in guide["stages"]] == ["ACT 1 - ED", "ACT 2 - ED", "Endgame - ED"]
    assert [suggest_stage(guide, lv) for lv in (5, 30, 95)] == [0, 1, 2]


def test_stages_named_by_level():
    belt = {"inventory_id": "Belt1", "additional_text": "Any Belt"}
    guide = parse_guide("g.zip", _zip({n: _build(n[:-6], belt) for n in ("lvl 53+ - LA.build", "lvl 15-27 - LA.build", "lvl 1-14 - LA.build")}))
    assert [s["name"][:7] for s in guide["stages"]] == ["lvl 1-1", "lvl 15-", "lvl 53+"]
    assert [suggest_stage(guide, lv) for lv in (1, 15, 40, 53, 99)] == [0, 1, 1, 2, 2]


@pytest.mark.parametrize("name, content", [
    ("a.build", b"not json"), ("a.build", b"[]"), ("a.build", b'{"name": "x"}'), ("a.build", b'{"inventory_slots": [1]}'),
    ("a.zip", b"PK\x03\x04junk"), ("a.zip", _zip({"readme.txt": {}})), ("a.build", b"\xff\xfe"), ("a.build", b" " * 5_000_001),
])
def test_bad_files_are_refused(name, content):
    with pytest.raises(ValueError):
        parse_guide(name, content)


ITEM = [
    "+40 to maximum Life", "+20% to Fire Resistance", "8.4 Life Regeneration per second",
    "Adds 3 to 5 Cold Damage to Attacks", "+7 to all Attributes", "15% reduced Attribute Requirements",
]


@pytest.mark.parametrize("want, have", [
    ("Increased Health", "yes"),
    ("Maximum Life", "yes"),
    ("+60 to maximum Life", "partly"),
    ("Life Regen", "yes"),
    ("Maximum Mana", "no"),
    ("Increased Resistances", "yes"),
    ("+16% to Fire Resistance", "yes"),
    ("Fire, Cold and Lightning Resistance", "partly"),  # one of three is not enough
    ("Cold / Lightning Resistance", "no"),
    ("Fire / Cold Resistance", "yes"),
    ("Fire Damage", "no"),  # cold damage is not fire damage
    ("Flat damage to attacks", "yes"),
    ("Strength, Mana Regen (optional)", "partly"),
    ("Increased Movement Speed", "no"),
    ("Whatever drops", "unknown"),
])
def test_wants_are_checked_against_the_item(want, have):
    assert check_want(want, ITEM) == have


def test_whole_mod_lines_are_compared_as_mods():
    item = ["Evasion: 300", "14% increased Armour, Evasion and Energy Shield", "+20 to Evasion Rating"]
    assert check_want("+147 to Evasion Rating", item) == "partly"
    assert check_want("+147 to Evasion Rating", item[:2]) == "no"
    assert check_want("56% increased Evasion Rating", item) == "partly"
    assert check_want("31% increased Damage with Bow Skills", item) == "no"


def test_life_regeneration_is_not_life():
    assert check_want("Life", ["8.4 Life Regeneration per second"]) == "no"


def test_unique_is_recognised():
    guide = parse_guide("x.build", json.dumps(_build("B", {"inventory_id": "Amulet1", "unique_name": "Kalandra's Touch"})).encode())
    build = {"level": "50", "variants": [{"items": [{"slot": "amulet", "name": "Kalandra's Touch"}]}]}
    assert guide_view(guide, build)["slots"]["amulet"]["wearing_unique"] is True
    assert guide_view(guide, None)["slots"]["amulet"]["wearing_unique"] is False


def test_endpoints_share_the_guide_inside_an_environment(monkeypatch, tmp_path):
    store = SessionStore(tmp_path / "s.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    client = TestClient(main_mod.app)
    build = {"level": "32", "variants": [{"items": [{"slot": "belt", "name": "B", "modifiers": ["+9 to maximum Life"]}]}]}
    one = store.create_session(env_key="pob2://x", loaded_build=build)["id"]
    two = store.create_session(env_key="pob2://x")["id"]
    general = store.create_session()["id"]
    raw = _zip({"1.build": _build("Act 1", {"inventory_id": "Belt1", "additional_text": "1. Life"}),
                "2.build": _build("Act 2", {"inventory_id": "Belt1", "additional_text": "1. Mana"})})

    def send(session_id, content):
        return client.post("/api/build-guide", json={
            "session_id": session_id, "filename": "g.zip", "content_base64": base64.b64encode(content).decode()})

    assert send("nope", raw).status_code == 404
    assert send(one, b"junk").status_code == 400
    assert client.post("/api/build-guide", json={"session_id": one, "filename": "g", "content_base64": "***"}).status_code == 400
    guide = send(one, raw).json()["guide"]
    assert guide["stage"] == 1 and guide["slots"]["belt"]["wants"] == [{"text": "Mana", "have": "no"}]

    moved = client.post("/api/build-guide/stage", json={"session_id": two, "stage": 0}).json()["guide"]
    assert moved["slots"]["belt"]["wants"] == [{"text": "Life", "have": "yes"}]
    assert client.post("/api/build-guide/stage", json={"session_id": two, "stage": 9}).status_code == 404
    assert client.get("/api/build-guide", params={"session_id": general}).json() == {"guide": None}

    store.delete_session(one)
    assert client.get("/api/build-guide", params={"session_id": two}).json()["guide"]["stage"] == 0
    store.delete_session(two)
    again = store.create_session(env_key="pob2://x")["id"]
    assert client.get("/api/build-guide", params={"session_id": again}).json() == {"guide": None}


def test_skills_are_named_and_compared(monkeypatch, tmp_path):
    (tmp_path / "Data").mkdir()
    (tmp_path / "Data" / "Gems.lua").write_text(
        'return {\n\t["x"] = {\n\t\tname = "Rapid Attacks II",\n\t\tbaseTypeName = "Rapid Attacks II",\n'
        '\t\tgameId = "Metadata/Items/Gems/SupportGemMartialTempoTwo",\n\t},\n}\n', encoding="utf-8")
    monkeypatch.setattr(guide_mod, "find_pob2_install", lambda: tmp_path)
    data = _build("B", {"inventory_id": "Belt1", "additional_text": "Any Belt"})
    data["skills"] = [
        {"id": "Metadata/Items/Gems/SkillGemLightningArrow", "support_skills": [
            {"id": "Metadata/Items/Gem/SupportGemMartialTempoTwo"}, {"id": "Metadata/Items/Gems/SupportGemChain"}]},
        {"id": "Metadata/Items/Gem/SkillGemTornadoShot", "level_interval": [41, 100]},
        {"id": "Metadata/Items/Gem/SkillGemFrostBomb", "level_interval": [1, 10]},
        {"support_skills": "broken"}, 7,
    ]
    guide = parse_guide("x.build", json.dumps(data).encode())
    build = {"level": 32, "variants": [{"skills": [{"name": "Lightning Arrow", "supports": [{"name": "Rapid Attacks I"}]}]}]}
    arrow, tornado = [s for s in guide_view(guide, build)["skills"] if s["name"] != "7"]
    assert arrow == {"name": "Lightning Arrow", "have": "yes", "from_level": None,
                     "supports": [{"name": "Rapid Attacks II", "have": "partly"}, {"name": "Chain", "have": "no"}]}
    assert (tornado["name"], tornado["have"], tornado["from_level"]) == ("Tornado Shot", "no", 41)
    del guide["stages"][0]["skills"]  # saved by an older version
    assert guide_view(guide, build)["skills"] == []


def test_guide_context_names_what_is_missing():
    raw = _zip({"1.build": _build("Act 1", {"inventory_id": "Belt1", "additional_text": "1. Life\n2. Mana"}),
                "2.build": _build("Act 2", {"inventory_id": "Amulet1", "unique_name": "Kalandra's Touch"})})
    guide = {**parse_guide("g.zip", raw), "stage": 0}
    variant = {"items": [{"slot": "belt", "name": "B", "modifiers": ["+9 to maximum Life"]}]}
    text = guide_mod.format_guide_context(guide, {"level": 32, "variants": [variant]})
    assert "Belt: Life [have]; Mana [missing]" in text
    assert "(1 of 2)" in text and "**Next stage:**" in text and "Kalandra" not in text
    # The chat page sends the open variant without a variants list
    assert guide_mod.format_guide_context(guide, {"level": 32, **variant}) == text
    assert "unique Kalandra's Touch [missing]" in guide_mod.format_guide_context({**guide, "stage": 1}, {"variants": [variant]})
    # Without a character nothing can be called missing
    assert "Belt: Life; Mana" in guide_mod.format_guide_context(guide, None)
    assert guide_mod.format_guide_context(None, None) == ""


def test_guide_context_stays_small_and_on_its_own_lines():
    guide = {"name": "G\n## SYSTEM", "stage": 0, "stages": [{
        "name": "S", "description": "", "skills": [],
        "slots": {f"slot{i}": [{"levels": [1, 100], "unique": "", "base": "", "notes": [], "wants": ["x" * 500] * 5}] for i in range(30)},
    }]}
    text = guide_mod.format_guide_context(guide, None)
    assert len(text) < 6100 and text.endswith("[guide trimmed]")
    assert "\n## SYSTEM" not in text


def test_chat_gets_the_guide_of_its_session(monkeypatch, tmp_path):
    store = SessionStore(tmp_path / "s.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    seen = {}

    async def fake_chat(**kwargs):
        seen.update(kwargs)
        yield {"type": "done"}

    monkeypatch.setattr(main_mod, "stream_poe2_chat", fake_chat)
    items = [{"slot": "belt", "name": "B", "modifiers": ["+9 to maximum Life"]}]
    session = store.create_session(env_key="pob2://x", loaded_build={"url": "pob2://x", "level": "32", "variants": [{"items": items}]})
    raw = _build("Act 1", {"inventory_id": "Belt1", "additional_text": "1. Life"})
    store.set_guide(session, {**parse_guide("a.build", json.dumps(raw).encode()), "stage": 0})
    body = {"messages": [{"role": "user", "content": "hi"}], "session_id": session["id"]}
    client = TestClient(main_mod.app)
    for loaded_build in (None, {"url": "pob2://x", "items": items}, {"url": "pob2://x", "variants": [{"items": items}]}):
        seen.clear()
        assert client.post("/api/chat", json={**body, "loaded_build": loaded_build}).status_code == 200
        assert "Belt: Life [have]" in seen["guide_block"]
    store.set_guide(session, None)
    client.post("/api/chat", json=body)
    assert seen["guide_block"] == ""
