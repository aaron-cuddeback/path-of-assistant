""""I equipped it": the compared item goes into the session build as a local change (mocked PoB2 engine)."""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
import app.pob_parser as pp
from app.sessions import SessionStore
from app.tools import equip_compared
from tests.test_overlay import SAMPLE_BOW_NEW, SAMPLE_RING_NEW

SECOND_RING = SAMPLE_RING_NEW.replace("Viper Loop", "Dusk Coil")
TURKISH_RING = SAMPLE_RING_NEW.replace("Item Class: Rings", "Eşya Sınıfı: Yüzükler", 1)


def _build_xml(slots: dict[str, str], dps: float = 100.0) -> str:
    """A small PoB2 build: ``slots`` maps a PoB2 slot name to the item name equipped there."""
    items, slot_els = [], []
    for idx, (slot, name) in enumerate(slots.items(), start=1):
        items.append(f'<Item id="{idx}">Rarity: RARE\n{name}\nTest Base\nImplicits: 0\n+10 to maximum Life</Item>')
        slot_els.append(f'<Slot name="{slot}" itemId="{idx}"/>')
    return (
        '<PathOfBuilding2><Build level="20" className="Ranger" ascendClassName="None">'
        f'<PlayerStat stat="CombinedDPS" value="{dps}"/><PlayerStat stat="Life" value="400"/></Build>'
        f'<Items activeItemSet="1">{"".join(items)}<ItemSet id="1">{"".join(slot_els)}</ItemSet></Items>'
        "<Skills/><Tree/></PathOfBuilding2>"
    )


def _slots_of(xml: str) -> dict[str, str]:
    names = {m.group(1): m.group(2) for m in re.finditer(r'<Item id="(\d+)">Rarity: RARE\n([^\n]+)\n', xml)}
    return {m.group(1): names[m.group(2)] for m in re.finditer(r'<Slot name="([^"]+)" itemId="(\d+)"/>', xml)}


class FakeEngine:
    """Stands in for PobEngine: "equips" by rewriting the small test XML."""

    def __init__(self) -> None:
        self.equips: list[tuple[str, str, str]] = []
        self.compares: list[tuple[str, str]] = []
        self.fail_with: str | None = None

    def equip_item(self, build_xml: str, item_text: str, slot: str):
        self.equips.append((build_xml, item_text, slot))
        if self.fail_with:
            main_mod.pob_engine.last_error = self.fail_with
            return None
        slots = _slots_of(build_xml)
        replaced = slots.get(slot)
        name = item_text.splitlines()[2]
        slots[slot] = name
        new_xml = _build_xml(slots, dps=100.0 + 10 * len(self.equips))
        return {
            "ok": True, "item": name, "slot": slot, "replaced": replaced, "dps_stat": "CombinedDPS",
            "stats": {"CombinedDPS": 100.0 + 10 * len(self.equips), "Life": 400}, "xml": new_xml,
        }

    def compare_item(self, build_xml: str, item_text: str):
        self.compares.append((build_xml, item_text))
        slots = _slots_of(build_xml)
        wanted = ["Ring 1", "Ring 2"] if "Rings" in item_text else ["Weapon 1"]
        return {
            "ok": True,
            "dps_stat": "CombinedDPS",
            "base": {"CombinedDPS": 100.0, "Life": 400},
            "slots": [{"slot": s, "equipped": slots.get(s), "stats": {"CombinedDPS": 120.0, "Life": 420}} for s in wanted],
        }


def build_overlay_test_env(monkeypatch, tmp_path: Path):
    store = SessionStore(db_path=tmp_path / "sessions.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    monkeypatch.setattr(pp, "BUILD_XML_CACHE_DIR", tmp_path / "pob_builds")

    async def _no_icons(_build):
        return None

    monkeypatch.setattr(pp, "_enrich_pob_icons", _no_icons)
    engine = FakeEngine()
    monkeypatch.setattr(main_mod.pob_engine, "equip_item", engine.equip_item)
    monkeypatch.setattr(main_mod.pob_engine, "compare_item", engine.compare_item)
    main_mod.overlay_hub.clear_comparison()

    def new_session(slots: dict[str, str] | None = None, title: str = "Build") -> dict:
        xml = _build_xml(slots or {"Weapon 1": "Old Bow", "Ring 1": "Old Ring A", "Ring 2": "Old Ring B"})
        build = pp.parse_pob_xml(xml, source_url=f"pob2-local://{title}")
        build["pob_xml_path"] = pp.cache_build_xml(xml)
        build["local_file"] = str(tmp_path / "never-written.xml")
        return store.create_session(title=title, env_key=build["url"], env_title=title, loaded_build=build)

    client = TestClient(main_mod.app)
    yield type("Env", (), {"store": store, "engine": engine, "client": client, "new_session": staticmethod(new_session), "tmp": tmp_path})
    main_mod.overlay_hub.clear_comparison()


@pytest.fixture
def env(monkeypatch, tmp_path: Path):
    yield from build_overlay_test_env(monkeypatch, tmp_path)


def _build_of(env, sid: str) -> dict:
    return env.store.get_session(sid, include_messages=False)["loaded_build"]


def _items(build: dict) -> dict[str, str]:
    return {it["slot"]: it["name"] for it in build["variants"][0]["items"]}


def _compare(env, sid: str, raw: str = SAMPLE_BOW_NEW, **extra) -> dict:
    r = env.client.post("/api/overlay/compare-item", json={"raw_text": raw, "session_id": sid, **extra})
    assert r.status_code == 200
    return r.json()["comparison"]


def _equip(env, sid: str, raw: str, slot: str):
    return env.client.post("/api/overlay/equip-item", json={"session_id": sid, "raw_text": raw, "slot": slot})


def _tool(env, sid: str, slot: str | None = None) -> dict:
    r = env.client.post("/api/overlay/equip-last-compared", json={"session_id": sid, "slot": slot})
    assert r.status_code == 200
    return r.json()


def _assert_storm_song_build_state(build: dict, original_path: str, session: dict) -> None:
    assert _items(build)["mainHand"] == "Storm Song"
    assert build["pob_stats"]["offence"]["dps"] == 110.0  # re-derived from the new XML
    assert build["pob_xml_path"] != original_path
    assert Path(build["pob_xml_path"]).is_file()
    assert _slots_of(Path(build["pob_xml_path"]).read_text(encoding="utf-8"))["Weapon 1"] == "Storm Song"
    assert build["local_changes_base_xml_path"] == original_path
    (change,) = build["local_changes"]
    assert change["slot"] == "mainHand"
    assert change["item"] == "Storm Song"
    assert change["replaced"] == "Old Bow"
    assert abs(change["at"] - time.time()) < 60
    assert build["url"] == session["loaded_build"]["url"]
    assert build["local_file"].endswith("never-written.xml")
    assert not Path(build["local_file"]).exists()  # the PoB2 save path is never written


# -- the HUD button -------------------------------------------------------------------------------
def test_equip_updates_the_session_build_and_records_a_local_change(env):
    session = env.new_session()
    sid = session["id"]
    original_path = session["loaded_build"]["pob_xml_path"]
    assert _compare(env, sid)["deltas"]["character"]["pob_slot"] == "Weapon 1"

    r = _equip(env, sid, SAMPLE_BOW_NEW, "mainHand")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert (body["item"], body["replaced"]) == ("Storm Song", "Old Bow")
    assert (body["slot"], body["pob_slot"], body["slot_label"]) == ("mainHand", "Weapon 1", "Main Hand")
    assert "PoB2 save file was not touched" in body["message"]
    assert env.engine.equips[0][2] == "Weapon 1"

    _assert_storm_song_build_state(_build_of(env, sid), original_path, session)

    memory = env.store.get_session(sid)["character_memory"]
    equipped_names = [it["name"] for it in memory["equipped_items"]]
    assert "Storm Song" in equipped_names
    assert "Old Bow" not in equipped_names

    # The card now compares against the build that has the item, and says it was applied
    card = body["comparison"]
    assert (card["applied"]["item"], card["equipped"]["name"]) == ("Storm Song", "Storm Song")
    state = env.client.get(f"/api/overlay/state?session_id={sid}").json()
    assert state["build"]["local_changes"][0]["item"] == "Storm Song"
    assert state["latest_comparison"]["applied"]["slot"] == "mainHand"
    # Pressing the button again for the same card does nothing
    again = _equip(env, sid, SAMPLE_BOW_NEW, "mainHand")
    assert again.status_code == 409 and "already equipped" in again.json()["detail"]
    assert len(env.engine.equips) == 1


def test_two_equips_keep_the_original_snapshot_and_undo_restores_it(env):
    session = env.new_session()
    sid = session["id"]
    original_path = session["loaded_build"]["pob_xml_path"]
    assert _equip(env, sid, SAMPLE_BOW_NEW, "Weapon 1").status_code == 200
    first_path = _build_of(env, sid)["pob_xml_path"]
    assert _equip(env, sid, SAMPLE_RING_NEW, "rightRing").status_code == 200
    build = _build_of(env, sid)
    assert [c["item"] for c in build["local_changes"]] == ["Storm Song", "Viper Loop"]
    assert build["local_changes"][1]["replaced"] == "Old Ring B"
    assert build["local_changes_base_xml_path"] == original_path != first_path
    # The second equip started from the build that already had the bow
    assert _slots_of(env.engine.equips[1][0])["Weapon 1"] == "Storm Song"
    assert _items(build) == {"mainHand": "Storm Song", "leftRing": "Old Ring A", "rightRing": "Viper Loop"}

    r = env.client.post("/api/overlay/undo-local-changes", json={"session_id": sid})
    assert r.status_code == 200 and r.json()["undone"] == 2
    restored = _build_of(env, sid)
    assert "local_changes" not in restored and "local_changes_base_xml_path" not in restored
    assert restored["pob_xml_path"] == original_path
    assert _items(restored) == {"mainHand": "Old Bow", "leftRing": "Old Ring A", "rightRing": "Old Ring B"}
    assert restored["pob_stats"]["offence"]["dps"] == 100.0
    memory = env.store.get_session(sid)["character_memory"]
    assert "Old Bow" in [it["name"] for it in memory["equipped_items"]]
    # Nothing left to undo
    r = env.client.post("/api/overlay/undo-local-changes", json={"session_id": sid})
    assert r.status_code == 409 and "no local changes" in r.json()["detail"]


def test_undo_says_so_when_the_original_snapshot_is_gone(env):
    session = env.new_session()
    sid = session["id"]
    assert _equip(env, sid, SAMPLE_BOW_NEW, "mainHand").status_code == 200
    Path(session["loaded_build"]["pob_xml_path"]).unlink()
    r = env.client.post("/api/overlay/undo-local-changes", json={"session_id": sid})
    assert r.status_code == 409 and "Refresh PoB2" in r.json()["detail"]
    assert len(_build_of(env, sid)["local_changes"]) == 1  # unchanged


def test_equip_refusals_change_nothing(env, monkeypatch):
    session = env.new_session()
    sid = session["id"]
    before = _build_of(env, sid)

    assert _equip(env, "no-such-session", SAMPLE_BOW_NEW, "mainHand").status_code == 404
    assert _equip(env, sid, SAMPLE_BOW_NEW, "elbow").status_code == 400

    env.engine.fail_with = "PoB2 says this item cannot go in Ring 1 in this build."
    r = _equip(env, sid, SAMPLE_BOW_NEW, "leftRing")
    assert r.status_code == 409 and "cannot go in Ring 1" in r.json()["detail"]
    env.engine.fail_with = None

    monkeypatch.setattr(main_mod.pob_engine, "available", lambda: False)
    monkeypatch.setattr(main_mod.pob_engine, "unavailable_reason", lambda: {"code": "pob2_not_installed"})
    r = _equip(env, sid, SAMPLE_BOW_NEW, "mainHand")
    assert r.status_code == 409 and "Path of Building 2 was not found" in r.json()["detail"]
    monkeypatch.setattr(main_mod.pob_engine, "available", lambda: True)

    empty = env.store.create_session(title="No build")
    r = _equip(env, empty["id"], SAMPLE_BOW_NEW, "mainHand")
    assert r.status_code == 409 and "no build loaded" in r.json()["detail"]

    moba = env.store.create_session(title="Guide", loaded_build={"url": "https://mobalytics.gg/x", "variants": [{"items": []}]})
    r = _equip(env, moba["id"], SAMPLE_BOW_NEW, "mainHand")
    assert r.status_code == 409 and "not a PoB2 build" in r.json()["detail"]

    assert _build_of(env, sid) == before
    assert len(env.engine.equips) == 1  # only the one the engine itself refused


def test_builds_of_two_sessions_never_mix(env):
    a = env.new_session({"Weapon 1": "Bow A", "Ring 1": "Ring A1", "Ring 2": "Ring A2"}, title="A")
    b = env.new_session({"Weapon 1": "Bow B", "Ring 1": "Ring B1", "Ring 2": "Ring B2"}, title="B")
    b_before = _build_of(env, b["id"])
    assert _equip(env, a["id"], SAMPLE_BOW_NEW, "mainHand").status_code == 200
    assert _build_of(env, b["id"]) == b_before
    assert _items(_build_of(env, a["id"]))["mainHand"] == "Storm Song"

    assert _equip(env, b["id"], SAMPLE_RING_NEW, "leftRing").status_code == 200
    # Each equip was calculated on its own session's XML
    assert _slots_of(env.engine.equips[0][0])["Weapon 1"] == "Bow A"
    assert _slots_of(env.engine.equips[1][0]) == {"Weapon 1": "Bow B", "Ring 1": "Ring B1", "Ring 2": "Ring B2"}
    assert _items(_build_of(env, b["id"])) == {"mainHand": "Bow B", "leftRing": "Viper Loop", "rightRing": "Ring B2"}
    assert _items(_build_of(env, a["id"])) == {"mainHand": "Storm Song", "leftRing": "Ring A1", "rightRing": "Ring A2"}
    # A later compare in each session is run against that session's updated XML
    _compare(env, a["id"])
    assert _slots_of(env.engine.compares[-1][0])["Weapon 1"] == "Storm Song"
    _compare(env, b["id"])
    assert _slots_of(env.engine.compares[-1][0])["Weapon 1"] == "Bow B"
    # Undo in A leaves B's change alone
    assert env.client.post("/api/overlay/undo-local-changes", json={"session_id": a["id"]}).status_code == 200
    assert len(_build_of(env, b["id"])["local_changes"]) == 1


def test_turkish_item_reuses_the_translation_on_screen(env, monkeypatch):
    session = env.new_session()
    sid = session["id"]
    calls: list[str] = []

    def offline(text):
        calls.append(text)
        return {"ok": True, "text": SAMPLE_RING_NEW, "source": "game data"}

    monkeypatch.setattr(main_mod, "translate_item_offline", offline)
    monkeypatch.setattr(main_mod, "translate_item_to_english", lambda text: pytest.fail("no CLI translation expected"))
    card = _compare(env, sid, TURKISH_RING, slot_override="rightRing")
    assert card["deltas"]["character"]["translated"] is True and len(calls) == 1
    assert _equip(env, sid, TURKISH_RING, "rightRing").status_code == 200
    assert len(calls) == 1  # the comparison's English text was reused
    assert env.engine.equips[0][1] == SAMPLE_RING_NEW  # PoB2 never sees the Turkish text
    assert _items(_build_of(env, sid))["rightRing"] == "Viper Loop"

    # Without that comparison on screen the same translation path as a compare is used
    main_mod.overlay_hub.clear_comparison()
    other = env.new_session(title="Other")
    assert _equip(env, other["id"], TURKISH_RING, "leftRing").status_code == 200
    assert len(calls) == 2 and env.engine.equips[1][1] == SAMPLE_RING_NEW

    monkeypatch.setattr(
        main_mod, "translate_item_offline", lambda text: {"ok": False, "error": "base mismatch", "cli_can_help": False}
    )
    third = env.new_session(title="Third")
    r = _equip(env, third["id"], TURKISH_RING, "leftRing")
    assert r.status_code == 409 and "could not be translated" in r.json()["detail"]
    assert "local_changes" not in _build_of(env, third["id"])


def test_refresh_pob2_replaces_local_changes(env, monkeypatch):
    session = env.new_session()
    sid = session["id"]
    _compare(env, sid)
    assert _equip(env, sid, SAMPLE_BOW_NEW, "mainHand").status_code == 200
    assert main_mod.overlay_hub.latest_comparison["applied"]["item"] == "Storm Song"

    saved = _build_xml({"Weapon 1": "Saved Bow", "Ring 1": "Old Ring A", "Ring 2": "Old Ring B"}, dps=500.0)
    save_file = env.tmp / "okcu.xml"
    save_file.write_text(saved, encoding="utf-8")
    monkeypatch.setattr(pp, "find_local_pob2_builds", lambda: [{"name": "Build", "path": str(save_file)}])
    r = env.client.post("/api/pob/sync-local", json={"session_id": sid})
    assert r.status_code == 200 and r.json()["replaced_local_changes"] == 1
    assert r.json()["session"]["id"] == sid
    build = _build_of(env, sid)
    assert "local_changes" not in build and "local_changes_base_xml_path" not in build
    assert _items(build)["mainHand"] == "Saved Bow"
    assert save_file.read_text(encoding="utf-8") == saved  # the save file itself is only read
    assert "applied" not in main_mod.overlay_hub.latest_comparison
    assert env.client.get(f"/api/overlay/state?session_id={sid}").json()["build"]["local_changes"] == []
    # A refresh without local changes reports none
    assert env.client.post("/api/pob/sync-local", json={"session_id": sid}).json()["replaced_local_changes"] == 0


def test_sync_local_with_a_different_character_opens_a_new_session(env, monkeypatch):
    session_a = env.new_session(title="BuildA")
    sid_a = session_a["id"]
    assert session_a["env_key"] == "pob2-local://BuildA"
    build_a_before = _build_of(env, sid_a)

    saved = _build_xml({"Weapon 1": "Other Bow", "Ring 1": "Other Ring A", "Ring 2": "Other Ring B"}, dps=900.0)
    save_file = env.tmp / "BuildB.xml"
    save_file.write_text(saved, encoding="utf-8")
    monkeypatch.setattr(pp, "find_local_pob2_builds", lambda: [{"name": "BuildB", "path": str(save_file)}])

    r = env.client.post("/api/pob/sync-local", json={"session_id": sid_a})
    assert r.status_code == 200
    new_session = r.json()["session"]
    assert new_session["id"] != sid_a
    assert new_session["env_key"] == "pob2-local://BuildB"
    assert r.json()["replaced_local_changes"] == 0
    assert _items(_build_of(env, new_session["id"]))["mainHand"] == "Other Bow"

    # Session A is untouched
    session_a_after = env.store.get_session(sid_a, include_messages=False)
    assert session_a_after["env_key"] == "pob2-local://BuildA"
    assert session_a_after["env_title"] == "BuildA"
    assert session_a_after["loaded_build"] == build_a_before


def _save_in_pob2(env, monkeypatch, name: str, weapon: str, *, character: str = "") -> None:
    """Make ``name``.xml the latest local PoB2 save, optionally imported from ``character``."""
    xml = _build_xml({"Weapon 1": weapon})
    if character:
        xml = xml.replace("<Skills/>", f'<Import lastCharacterHash="{character}"/><Skills/>')
    path = env.tmp / f"{name}.xml"
    path.write_text(xml, encoding="utf-8")
    monkeypatch.setattr(pp, "find_local_pob2_builds", lambda: [{"name": name, "path": str(path)}])


def _sync(env, sid: str | None) -> dict:
    r = env.client.post("/api/pob/sync-local", json={"session_id": sid})
    assert r.status_code == 200
    return r.json()


def test_sync_local_keeps_the_session_when_the_same_character_is_saved_under_another_name(env, monkeypatch):
    _save_in_pob2(env, monkeypatch, "Monk 80", "Old Staff", character="abc")
    sid = _sync(env, None)["session"]["id"]
    _save_in_pob2(env, monkeypatch, "Monk 90", "New Staff", character="abc")
    assert _sync(env, sid)["session"]["id"] == sid
    assert _items(_build_of(env, sid))["mainHand"] == "New Staff"

    _save_in_pob2(env, monkeypatch, "Ranger", "Bow", character="def")
    assert _sync(env, sid)["session"]["id"] != sid


def test_sync_local_keeps_the_session_of_a_pasted_code_for_the_same_character(env, monkeypatch):
    _save_in_pob2(env, monkeypatch, "Monk", "New Staff", character="abc")
    pasted = pp.parse_pob_xml((env.tmp / "Monk.xml").read_text(encoding="utf-8"))
    assert pasted["url"].startswith("pob2://")
    sid = env.store.create_session(env_key=pasted["url"], loaded_build=pasted)["id"]
    assert _sync(env, sid)["session"]["id"] == sid


def test_sync_local_reopens_the_session_the_other_build_already_has(env, monkeypatch):
    sid_a = env.new_session(title="BuildA")["id"]
    _save_in_pob2(env, monkeypatch, "BuildB", "Bow")
    sid_b = _sync(env, sid_a)["session"]["id"]
    env.store.append_message(sid_b, "user", "hello")
    again = _sync(env, sid_a)["session"]
    assert again["id"] == sid_b and len(again["messages"]) == 1
    assert len(env.store.list_sessions()) == 2


def test_sync_local_never_drops_local_changes_of_a_session_that_is_not_open(env, monkeypatch):
    sid_a = env.new_session(title="BuildA")["id"]
    sid_b = env.new_session(title="BuildB")["id"]
    assert _equip(env, sid_b, SAMPLE_BOW_NEW, "mainHand").status_code == 200
    _save_in_pob2(env, monkeypatch, "BuildB", "Saved Bow")
    synced = _sync(env, sid_a)
    assert synced["session"]["id"] not in (sid_a, sid_b) and synced["replaced_local_changes"] == 0
    assert len(_build_of(env, sid_b)["local_changes"]) == 1


def test_sync_local_keeps_the_guide_when_the_build_key_changes(env, monkeypatch):
    _save_in_pob2(env, monkeypatch, "Monk 80", "Old Staff", character="abc")
    session = _sync(env, None)["session"]
    env.store.set_guide(session, {"name": "my guide"})
    _save_in_pob2(env, monkeypatch, "Monk 90", "New Staff", character="abc")
    synced = _sync(env, session["id"])["session"]
    assert synced["env_key"] == "pob2-local://Monk 90"
    assert env.store.get_guide(synced) == {"name": "my guide"}

    # A guide the new key already has is kept
    env.store.set_guide({"id": "x", "env_key": "pob2-local://Monk 95"}, {"name": "newer guide"})
    _save_in_pob2(env, monkeypatch, "Monk 95", "New Staff", character="abc")
    synced = _sync(env, session["id"])["session"]
    assert env.store.get_guide(synced) == {"name": "newer guide"}


def test_sync_local_does_not_give_the_guide_to_another_character(env, monkeypatch):
    session = env.new_session(title="BuildA")
    env.store.set_guide(session, {"name": "guide A"})
    _save_in_pob2(env, monkeypatch, "BuildB", "Bow")
    synced = _sync(env, session["id"])["session"]
    assert synced["id"] != session["id"] and env.store.get_guide(synced) is None
    assert env.store.get_guide(session) == {"name": "guide A"}


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Monk (Lv 80) — Character", "Monk (Lv 90) — Character"),
        ("Monk (Lv 80) — New Chat", "Monk (Lv 90) — New Chat"),
        ("Monk (Lv 75) — Character", "Monk (Lv 90) — Character"),  # left behind by an older version
        ("Monk (Lv 80) — boss notes", "Monk (Lv 80) — boss notes"),
        ("My monk", "My monk"),
        ("Witch (Lv 80) — Character", "Witch (Lv 80) — Character"),
    ],
)
def test_synced_title_follows_the_build_only_when_it_was_automatic(title, expected):
    assert main_mod._synced_title(title, "Monk (Lv 80)", "Monk (Lv 90)") == expected


def test_sync_local_updates_the_level_in_the_session_title(env, monkeypatch):
    _save_in_pob2(env, monkeypatch, "Ranger", "Bow")
    session = _sync(env, None)["session"]
    assert session["title"] == "Ranger (Lv 20) — Character"
    path = env.tmp / "Ranger.xml"
    path.write_text(path.read_text(encoding="utf-8").replace('level="20"', 'level="21"'), encoding="utf-8")
    synced = _sync(env, session["id"])["session"]
    assert synced["id"] == session["id"] and synced["title"] == "Ranger (Lv 21) — Character"


# -- the chat tool --------------------------------------------------------------------------------
def test_chat_tool_equips_the_last_compared_item(env):
    session = env.new_session()
    sid = session["id"]
    _compare(env, sid)
    out = _tool(env, sid)
    assert out["ok"] is True and out["item"] == "Storm Song" and out["replaced"] == "Old Bow"
    assert out["slot_label"] == "Main Hand" and len(out["local_changes"]) == 1
    assert "loaded_build" not in out and "comparison" not in out
    assert _items(_build_of(env, sid))["mainHand"] == "Storm Song"
    # Saying it twice does not equip twice
    again = _tool(env, sid)
    assert again == {
        "ok": False,
        "error": "already_equipped",
        "message": "Nothing changed: Storm Song is already equipped as Main Hand in this session's build.",
    }
    assert len(env.engine.equips) == 1


def test_chat_tool_session_age_and_engine_refusals(env, monkeypatch):
    session = env.new_session()
    sid = session["id"]
    other = env.new_session(title="Other")

    out = _tool(env, sid)
    assert out["ok"] is False
    assert out["error"] == "no_recent_comparison"
    assert out["message"].startswith("Nothing was equipped: there is no item comparison on the overlay.")

    _compare(env, other["id"])
    out = _tool(env, sid)
    assert out["error"] == "different_session"
    assert "different session" in out["message"]

    _compare(env, sid)
    main_mod.overlay_hub.latest_comparison_meta["compared_at"] = time.time() - main_mod.EQUIP_LAST_COMPARED_MAX_AGE_S - 61
    out = _tool(env, sid)
    assert out["error"] == "comparison_too_old"
    assert "16 minutes old (limit 15)" in out["message"]
    assert main_mod.EQUIP_LAST_COMPARED_MAX_AGE_S == 900

    monkeypatch.setattr(main_mod.pob_engine, "compare_item", lambda xml, text: None)
    monkeypatch.setattr(main_mod.pob_engine, "last_error_kind", "item")
    monkeypatch.setattr(main_mod.pob_engine, "last_error", "PoB2 could not read this item.")
    _compare(env, sid)
    out = _tool(env, sid)
    assert out["error"] == "no_character_result"
    assert "PoB2 could not read this item." in out["message"]


def test_chat_tool_slot_refusals_and_selection(env):
    session = env.new_session()
    sid = session["id"]
    other = env.new_session(title="Other")

    # A ring fits two slots: the slot must be named unless the player picked one on the card
    _compare(env, sid, SAMPLE_RING_NEW)
    out = _tool(env, sid)
    assert out["error"] == "slot_required"
    assert "Left Ring or Right Ring" in out["message"]
    assert _tool(env, sid, "helmet")["error"] == "slot_not_available"
    assert _tool(env, sid, "sideways")["error"] == "unknown_slot"
    assert "local_changes" not in _build_of(env, sid)
    assert "local_changes" not in _build_of(env, other["id"])
    assert env.engine.equips == []

    out = _tool(env, sid, "right")
    assert (out["ok"], out["slot"], out["replaced"]) == (True, "rightRing", "Old Ring B")

    _compare(env, sid, SECOND_RING, slot_override="leftRing")  # the player chose the slot on the card
    out = _tool(env, sid)
    assert (out["ok"], out["slot"], out["item"]) == (True, "leftRing", "Dusk Coil")
    assert out["replaced"] == "Old Ring A"


def test_chat_tool_client_only_talks_to_this_pc(monkeypatch):
    sent: list = []

    class _Resp:
        def __init__(self, body: bytes) -> None:
            self.body = body

        def read(self) -> bytes:
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> bool:
            return False

    def fake_urlopen(request, timeout=None):
        sent.append((request.full_url, request.data))
        return _Resp(b'{"ok": false, "error": "no_recent_comparison", "message": "Nothing was equipped: x"}')

    monkeypatch.setattr(equip_compared.urllib.request, "urlopen", fake_urlopen)
    assert equip_compared.equip_last_compared("", api_base="http://127.0.0.1:8765")["error"] == "no_session"
    assert equip_compared.equip_last_compared("s1", api_base="http://example.com")["error"] == "bad_api_address"
    assert equip_compared.equip_last_compared("s1", api_base="https://127.0.0.1:8765")["error"] == "bad_api_address"
    assert sent == []
    out = equip_compared.equip_last_compared("s1", slot="left", api_base="http://127.0.0.1:8765/")
    assert out["error"] == "no_recent_comparison"
    assert sent[0][0] == "http://127.0.0.1:8765/api/overlay/equip-last-compared"
    assert b'"session_id": "s1"' in sent[0][1] and b'"slot": "left"' in sent[0][1]

    def refused(request, timeout=None):
        raise ConnectionRefusedError("nope")

    monkeypatch.setattr(equip_compared.urllib.request, "urlopen", refused)
    out = equip_compared.equip_last_compared("s1", api_base="http://127.0.0.1:8765")
    assert out["ok"] is False and out["error"] == "backend_unreachable" and "Equipped on the overlay card" in out["message"]


def test_equip_tool_without_a_session_uses_the_one_of_the_comparison(env):
    """An MCP client does not know the app's session ids."""
    nothing = env.client.post("/api/overlay/equip-last-compared", json={}).json()
    assert nothing["ok"] is False and nothing["error"] == "no_recent_comparison"
    sid = env.new_session()["id"]
    _compare(env, sid)
    out = env.client.post("/api/overlay/equip-last-compared", json={}).json()
    assert out["ok"] is True and out["item"] == "Storm Song"
    assert _items(_build_of(env, sid))["mainHand"] == "Storm Song"


def test_equip_tool_client_leaves_out_an_unknown_session(monkeypatch):
    sent = []

    def fake_urlopen(request, timeout=None):
        sent.append(request.data)
        raise ConnectionRefusedError("nope")

    monkeypatch.setattr(equip_compared.urllib.request, "urlopen", fake_urlopen)
    equip_compared.equip_last_compared(None, api_base="http://127.0.0.1:8765")
    assert sent == [b'{"slot": null}']


def test_agent_offers_the_tool_only_on_an_equip_statement(monkeypatch):
    import app.agent as agent

    monkeypatch.setattr(main_mod.overlay_hub, "latest_comparison", None)
    for text in ("I equipped it", "equipped", "taktım", "Tamam taktim", "giydim", "kuşandım"):
        assert agent._equip_tool_wanted("s1", text), text
    for text in ("should I equip this bow?", "bunu takayım mı?", "what is my best upgrade"):
        assert not agent._equip_tool_wanted("s1", text), text
    assert not agent._equip_tool_wanted(None, "taktım")
    # While the overlay shows a comparison for this session the tool is offered whatever the wording
    monkeypatch.setattr(main_mod.overlay_hub, "latest_comparison", {"verdict": "upgrade"})
    monkeypatch.setattr(main_mod.overlay_hub, "latest_comparison_meta", {"session_id": "s1"})
    assert agent._equip_tool_wanted("s1", "done, it's on")
    assert not agent._equip_tool_wanted("s2", "done, it's on")

    block = agent._format_equip_tool_block("abc-123")
    assert 'poe2_equip_compared(session_id="abc-123")' in block
    assert "scripts/poe2_tool.py" not in block
    assert "NEVER run it because you recommended the item" in block
    assert "slot_required" in block and block.isascii() is False  # carries the Turkish trigger words


# -- weapon set 2 active in PoB2 ------------------------------------------------------------------
def test_a_weapon_is_compared_with_and_equipped_into_the_active_weapon_set(env, monkeypatch):
    xml = _build_xml({"Weapon 1": "First Bow", "Weapon 1 Swap": "Second Bow", "Ring 1": "Old Ring A"})

    def in_set_2(text: str) -> str:
        return text.replace('<ItemSet id="1">', '<ItemSet id="1" weaponSet="2">')

    build = pp.parse_pob_xml(in_set_2(xml), source_url="pob2-local://two-sets")
    build["pob_xml_path"] = pp.cache_build_xml(in_set_2(xml))
    sid = env.store.create_session(env_key=build["url"], loaded_build=build)["id"]

    def compare_item(build_xml, item_text):  # the real engine only offers slots of the active set
        result = env.engine.compare_item(build_xml, item_text)
        return {**result, "slots": [{**s, "slot": s["slot"].replace("Weapon 1", "Weapon 1 Swap")} for s in result["slots"]]}

    def equip_item(build_xml, item_text, slot):
        result = env.engine.equip_item(build_xml, item_text, slot)
        return {**result, "xml": in_set_2(result["xml"])}

    monkeypatch.setattr(main_mod.pob_engine, "compare_item", compare_item)
    monkeypatch.setattr(main_mod.pob_engine, "equip_item", equip_item)

    card = _compare(env, sid)
    assert card["matched_slot"] == "mainHand" and card["equipped"]["name"] == "Second Bow"
    assert card["deltas"]["character"]["pob_slot"] == "Weapon 1 Swap"

    r = _equip(env, sid, SAMPLE_BOW_NEW, "mainHand")
    assert r.status_code == 200, r.text
    assert r.json()["replaced"] == "Second Bow" and env.engine.equips[0][2] == "Weapon 1 Swap"
    assert r.json()["comparison"]["equipped"]["name"] == "Storm Song"
    changed = _build_of(env, sid)
    assert _items(changed)["mainHand"] == "First Bow"  # the other set is left alone
    assert [it["name"] for it in changed["variants"][0]["swap_items"]] == ["Storm Song"]
    worn = [it["name"] for it in env.store.get_session(sid)["character_memory"]["equipped_items"]]
    assert "Storm Song" in worn and "First Bow" not in worn
    state = env.client.get(f"/api/overlay/state?session_id={sid}").json()
    assert [it["name"] for it in state["build"]["swap_items"]] == ["Storm Song"]


@pytest.mark.parametrize("notes_case", [
    ("My goals", "", "", "My goals"),
    ("My goals", "PoB notes", "New PoB notes", "My goals"),
    ("", "", "PoB notes", "PoB notes"),
    # Notes that only repeat PoB2's follow PoB2
    ("PoB notes", "PoB notes", "New PoB notes", "New PoB notes"),
    ("PoB notes", "PoB notes", "", ""),
])
@pytest.mark.parametrize("session_is_open", [True, False])
def test_sync_local_keeps_the_notes_the_player_wrote(env, monkeypatch, notes_case, session_is_open):
    mine, before, after, expected = notes_case

    def save(notes: str) -> None:
        _save_in_pob2(env, monkeypatch, "Noted", "Saved Bow")
        path = env.tmp / "Noted.xml"
        xml = path.read_text(encoding="utf-8")
        path.write_text(xml.replace("<Skills/>", f"<Notes>{notes}</Notes><Skills/>"), encoding="utf-8")

    save(before)
    sid = _sync(env, None)["session"]["id"]
    memory = env.store.get_session(sid)["character_memory"]
    assert memory["notes"] == before
    env.store.update_session(sid, character_memory={**memory, "notes": mine})
    save(after)
    # From another chat the session is found by its build key instead
    opened = sid if session_is_open else env.store.create_session(env_key="general")["id"]
    if not session_is_open:
        env.store.append_message(opened, "user", "hi")
    session = _sync(env, opened)["session"]
    assert session["id"] == sid
    assert session["character_memory"]["notes"] == expected


def test_local_server_token_sources_and_fallbacks(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("POA_SERVER_TOKEN", "  env-secret  ")
    assert equip_compared._local_server_token() == "env-secret"

    monkeypatch.delenv("POA_SERVER_TOKEN", raising=False)
    tok_file = tmp_path / "server_token"
    tok_file.write_text("  file-secret \n", encoding="utf-8")
    monkeypatch.setenv("POA_TOKEN_FILE", str(tok_file))
    assert equip_compared._local_server_token() == "file-secret"

    monkeypatch.setenv("POA_TOKEN_FILE", str(tmp_path / "missing_token"))
    assert equip_compared._local_server_token() == ""

    monkeypatch.setattr(Path, "is_file", lambda _self: (_ for _ in ()).throw(OSError("denied")))
    assert equip_compared._local_server_token() == ""


def test_post_to_app_attaches_token_and_rejects_bad_payload(monkeypatch, tmp_path: Path):
    import io
    import json
    import urllib.request

    captured: dict[str, object] = {}

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._buf = io.BytesIO(body)

        def read(self) -> bytes:
            return self._buf.read()

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    bodies = [json.dumps({"ok": True}).encode("utf-8"), json.dumps({"missing": "ok"}).encode("utf-8"), b"[]"]

    def _fake_urlopen(req, timeout=0):
        captured["token"] = req.get_header("X-poa-token")
        captured["timeout"] = timeout
        return _FakeResp(bodies.pop(0))

    monkeypatch.setenv("POA_SERVER_TOKEN", "hdr-tok")
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    assert equip_compared.post_to_app("/api/overlay/equip-last-compared", {}, "http://127.0.0.1:8765", "Nothing") == {"ok": True}
    assert captured["token"] == "hdr-tok"
    assert equip_compared.post_to_app("/api/overlay/equip-last-compared", {}, "http://127.0.0.1:8765", "Nothing")["error"] == "unexpected_response"
    assert equip_compared.post_to_app("/api/overlay/equip-last-compared", {}, "http://127.0.0.1:8765", "Nothing")["error"] == "unexpected_response"

    monkeypatch.delenv("POA_SERVER_TOKEN", raising=False)
    monkeypatch.delenv("POA_TOKEN_FILE", raising=False)
    default_tok = Path(equip_compared.__file__).resolve().parents[2] / "data" / "server_token"
    monkeypatch.setattr(equip_compared, "__file__", str(tmp_path / "app" / "tools" / "equip_compared.py"))
    tok_dir = tmp_path / "data"
    tok_dir.mkdir(parents=True)
    (tok_dir / "server_token").write_text("default-tok\n", encoding="utf-8")
    assert default_tok != tok_dir / "server_token"
    assert equip_compared._local_server_token() == "default-tok"

