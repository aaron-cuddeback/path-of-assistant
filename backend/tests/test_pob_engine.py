from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
import app.pob_engine as pob_engine_mod
from app.item_compare import character_impact_from_pob, compare_item_against_build
from app.pob_engine import PobEngine, find_pob2_install
from app.pob_parser import cache_build_xml, read_build_xml
from tests.test_overlay import SAMPLE_BOW_NEW, SAMPLE_RING_NEW, _mock_loaded_build


@pytest.fixture(autouse=True)
def _fresh_translation_state():
    """Background translations are de-duplicated and their failures cached: start every test clean."""
    main_mod._translations_in_flight.clear()
    main_mod._translation_failures.clear()
    yield
    main_mod._translations_in_flight.clear()
    main_mod._translation_failures.clear()


def _pob_result(before: float, after: float, slot: str = "Weapon 1", **extra_after) -> dict:
    base = {"CombinedDPS": before, "Life": 400, "TotalEHP": 450, "FireResist": 26, "LightningResist": 16}
    new = {"CombinedDPS": after, "Life": 400, "TotalEHP": 480, "FireResist": 26, "LightningResist": 44}
    new.update(extra_after)
    return {
        "ok": True,
        "dps_stat": "CombinedDPS",
        "base": base,
        "slots": [{"slot": slot, "equipped": "Gale Volley", "stats": new}],
    }


def test_character_impact_picks_matched_slot_and_reports_deltas():
    calc = {
        "ok": True,
        "dps_stat": "CombinedDPS",
        "base": {"CombinedDPS": 100.0, "Life": 400},
        "slots": [
            {"slot": "Ring 1", "stats": {"CombinedDPS": 110.0, "Life": 400}},
            {"slot": "Ring 2", "stats": {"CombinedDPS": 90.0, "Life": 430}},
        ],
    }
    impact = character_impact_from_pob(calc, "rightRing")
    assert impact["pob_slot"] == "Ring 2"
    assert impact["dps_before"] == 100.0
    assert impact["dps_after"] == 90.0
    assert impact["dps_pct"] == -10.0
    assert impact["life_after"] == 430
    assert character_impact_from_pob({"ok": False}, "mainHand") is None
    assert character_impact_from_pob(None, "mainHand") is None


def test_pob2_character_dps_drives_the_verdict():
    build = _mock_loaded_build()
    # Weapon DPS goes up a lot, but PoB2 says the character loses DPS -> downgrade
    res = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=build, pob_calc=_pob_result(182.0, 150.0))
    assert res["deltas"]["dps"]["pct"] > 50
    assert res["deltas"]["character"]["dps_pct"] == pytest.approx(-17.6, abs=0.1)
    assert res["verdict"] == "downgrade"
    assert "Character DPS (PoB2)" in res["summary"]
    assert "Weapon DPS" in res["summary"]
    assert res["deltas"]["character"]["resistances"]["lightning"] == {"before": 16, "after": 44}


def test_pob2_zero_dps_warns_that_the_skill_cannot_use_the_item():
    build = _mock_loaded_build()
    res = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=build, pob_calc=_pob_result(182.0, 0.0))
    assert res["verdict"] == "downgrade"
    assert res["warnings"][0].startswith("Your main skill cannot use this item")


def test_small_pob2_dps_change_ignores_weapon_dps_for_the_verdict():
    build = _mock_loaded_build()
    res = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=build, pob_calc=_pob_result(100.0, 101.0, Life=510))
    # +1% character DPS is under the threshold, so the big weapon DPS jump must not call it an upgrade
    # on its own; the defensive heuristic (+110 life in PoB2's own result) decides instead.
    assert res["deltas"]["character"]["dps_pct"] == 1.0
    assert "+1.0% Character DPS (PoB2)" in res["summary"]
    assert res["verdict"] == "upgrade"
    res_ring = compare_item_against_build(
        SAMPLE_RING_NEW, loaded_build=build, slot_override="rightRing",
        pob_calc=_pob_result(100.0, 100.0, slot="Ring 2"),
    )
    assert res_ring["deltas"]["character"]["pob_slot"] == "Ring 2"


def test_without_pob2_the_weapon_dps_verdict_is_unchanged():
    res = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=_mock_loaded_build())
    assert "character" not in res["deltas"]
    assert res["verdict"] == "upgrade"


def test_build_xml_is_cached_and_read_back(monkeypatch, tmp_path: Path):
    import app.pob_parser as pob_parser

    monkeypatch.setattr(pob_parser, "BUILD_XML_CACHE_DIR", tmp_path)
    xml = "<PathOfBuilding2><Build level=\"1\"/></PathOfBuilding2>"
    path = cache_build_xml(xml, cache_dir=tmp_path)
    assert path and Path(path).read_text(encoding="utf-8") == xml
    assert cache_build_xml(xml, cache_dir=tmp_path) == path  # same content, same file
    assert read_build_xml({"pob_xml_path": path}) == xml
    # Pre-snapshot imports fall back to the PoB2 save only while it is still the same build
    local = tmp_path / "okcu.xml"
    saved = (
        '<PathOfBuilding2><Build level="19">'
        '<PlayerStat stat="CombinedDPS" value="182.07"/><PlayerStat stat="Life" value="403"/>'
        "</Build></PathOfBuilding2>"
    )
    local.write_text(saved, encoding="utf-8")
    monkeypatch.setattr(pob_parser, "find_local_pob2_builds", lambda: [{"name": "okcu", "path": str(local)}])
    same = {"local_file": str(local), "pob_stats": {"offence": {"dps": 182.07}, "defence": {"life": 403}}}
    assert read_build_xml(same) == saved
    resaved = {"local_file": str(local), "pob_stats": {"offence": {"dps": 70.6}, "defence": {"life": 378}}}
    assert read_build_xml(resaved) is None
    assert read_build_xml({"pob_xml_path": str(tmp_path / "missing.xml")}) is None
    assert read_build_xml(None) is None


def test_compare_endpoint_uses_pob2_engine_result(monkeypatch, tmp_path: Path):
    from app import pob_parser as _pp

    monkeypatch.setattr(_pp, "BUILD_XML_CACHE_DIR", tmp_path)
    build = _mock_loaded_build()
    xml_file = tmp_path / "build.xml"
    xml_file.write_text("<PathOfBuilding2/>", encoding="utf-8")
    build["pob_xml_path"] = str(xml_file)
    monkeypatch.setattr(main_mod, "_resolve_active_overlay_session", lambda _sid: {"id": "s1", "loaded_build": build})
    seen: dict = {}

    def fake_compare(build_xml: str, item_text: str):
        seen["xml"] = build_xml
        return _pob_result(182.0, 372.0)

    monkeypatch.setattr(main_mod.pob_engine, "compare_item", fake_compare)
    monkeypatch.setattr(main_mod.overlay_hub, "record_comparison", lambda *a, **k: None)
    client = TestClient(main_mod.app)
    r = client.post("/api/overlay/compare-item", json={"raw_text": SAMPLE_BOW_NEW})
    assert r.status_code == 200
    character = r.json()["comparison"]["deltas"]["character"]
    assert seen["xml"] == "<PathOfBuilding2/>"
    assert character["dps_before"] == 182.0 and character["dps_after"] == 372.0
    assert r.json()["comparison"]["verdict"] == "upgrade"


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_install_equips_an_item():
    engine = PobEngine()
    try:
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
            '<Build level="20" className="Ranger" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1"/>'
            "<Items/><Skills/><Tree/><Config/></PathOfBuilding2>"
        )
        result = engine.compare_item(xml, SAMPLE_BOW_NEW)
        assert result is not None and result["ok"] is True
        assert result["item"].startswith("Storm Song")
        assert any(s["slot"] == "Weapon 1" for s in result["slots"])
        assert "Life" in result["base"]
    finally:
        engine.shutdown()


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_install_reports_resistances_the_build_ignores():
    """Doryani's Prototype makes lightning resistance irrelevant, but only while it is worn."""
    prototype = (
        "Rarity: UNIQUE\nDoryani's Prototype\nScale Mail\n--------\n"
        "Lightning Resistance does not affect Lightning damage taken"
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
        '<Build level="70" className="Warrior" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1"/>'
        "<Items/><Skills/><Tree/><Config/></PathOfBuilding2>"
    )
    engine = PobEngine()
    try:
        worn = engine.equip_item(xml, prototype, "Body Armour")
        assert worn is not None, engine.last_error
        assert engine.audit_items(worn["xml"])["base"]["IgnoredResists"] == ["LightningResist"]
        # The rare that would replace it does not have the effect
        assert engine.try_mods(worn["xml"], "Body Armour", [["+50 to maximum Life"]])[0]["IgnoredResists"] == []

        immune = engine.equip_item(xml, "Rarity: RARE\nDusk Coil\nIron Ring\n--------\nChaos Inoculation", "Ring 1")
        assert immune is not None, engine.last_error
        audit = engine.audit_items(immune["xml"])
        assert audit["base"]["IgnoredResists"] == ["ChaosResist"]
    finally:
        engine.shutdown()


def _assert_ring2_xml_structure(xml_text: str) -> None:
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml_text)
    items_el = root.find("Items")
    assert items_el is not None
    item_set = items_el.find("ItemSet")
    assert item_set is not None
    slot_ids = {s.attrib["name"]: s.attrib["itemId"] for s in item_set.findall("Slot")}
    item_text = {i.attrib["id"]: (i.text or "") for i in items_el.findall("Item")}
    assert "Viper Loop" in item_text[slot_ids["Ring 2"]]
    assert slot_ids["Ring 1"] == "0"
    assert any("Dusk Coil" in text for text in item_text.values())


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_install_equips_an_item_into_the_build():
    """equip_item returns a build XML that re-loads with the item in that slot, and the stats
    PoB2 calculates afterwards are the ones compare_item predicted for the same item and slot."""
    first_ring = SAMPLE_RING_NEW.replace("Viper Loop", "Dusk Coil").replace("+78 to maximum Life", "+20 to maximum Life")
    engine = PobEngine()
    try:
        empty = (
            '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
            '<Build level="20" className="Ranger" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1"/>'
            "<Items/><Skills/><Tree/><Config/></PathOfBuilding2>"
        )
        # Put a ring on first, so the equip under test replaces something
        start = engine.equip_item(empty, first_ring, "Ring 2")
        assert start is not None, engine.last_error
        assert start["ok"] is True
        assert start.get("replaced") is None
        xml = start["xml"]

        predicted = engine.compare_item(xml, SAMPLE_RING_NEW)
        assert predicted is not None
        ring2 = next(s for s in predicted["slots"] if s["slot"] == "Ring 2")
        assert ring2["equipped"].startswith("Dusk Coil")

        result = engine.equip_item(xml, SAMPLE_RING_NEW, "Ring 2")
        assert result is not None, engine.last_error
        assert result["ok"] is True
        assert result["item"].startswith("Viper Loop")
        assert result["slot"] == "Ring 2"
        assert result["replaced"].startswith("Dusk Coil")
        assert result["stats"] == pytest.approx(ring2["stats"])
        assert result["stats"]["Life"] >= predicted["base"]["Life"] + 58

        _assert_ring2_xml_structure(result["xml"])

        after = engine.compare_item(result["xml"], SAMPLE_RING_NEW)
        assert after is not None
        assert after["base"] == pytest.approx(result["stats"])
        assert next(s for s in after["slots"] if s["slot"] == "Ring 2")["equipped"].startswith("Viper Loop")

        again = engine.compare_item(xml, SAMPLE_RING_NEW)
        assert next(s for s in again["slots"] if s["slot"] == "Ring 2")["equipped"].startswith("Dusk Coil")
        assert again["base"] == pytest.approx(predicted["base"])
        untouched = engine.compare_item(empty, SAMPLE_RING_NEW)
        assert [s.get("equipped") for s in untouched["slots"]] == [None] * len(untouched["slots"])

        assert engine.equip_item(xml, SAMPLE_BOW_NEW, "Ring 1") is None
        assert "cannot go in Ring 1" in engine.last_error
        assert engine.last_error_kind == "item"
        assert engine.available() is True
        assert next(
            s for s in engine.compare_item(xml, SAMPLE_RING_NEW)["slots"] if s["slot"] == "Ring 2"
        )["equipped"].startswith("Dusk Coil")
    finally:
        engine.shutdown()


def _assert_ops(sent: list[dict], expected: list[str]) -> None:
    assert [p["op"] for p in sent] == expected


def test_equip_uses_the_same_failure_policy_as_compare(monkeypatch, tmp_path: Path):
    import app.pob_engine as engine_mod

    engine = PobEngine()
    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    monkeypatch.setattr(engine, "_ensure_started", lambda: None)
    sent: list[dict] = []
    replies: list[dict] = []

    def fake_request(payload, timeout):
        sent.append(payload)
        return replies.pop(0)

    monkeypatch.setattr(engine, "_request", fake_request)
    # A refused item is not an engine failure: no back-off, but the build is loaded again next time
    replies[:] = [{"ok": True}, {"ok": False, "error": "PoB2 says this item cannot go in Ring 1 in this build."}]
    assert engine.equip_item("<a/>", "item", "Ring 1") is None
    assert engine.last_error_kind == "item"
    assert engine.available() is True
    assert engine._loaded_key is None

    # After an equip the worker holds the NEW build: the old XML and another build are both re-loaded
    replies[:] = [{"ok": True}, {"ok": True, "xml": "<a2/>", "stats": {}}]
    sent.clear()
    assert engine.equip_item("<a/>", "item", "Ring 1")["xml"] == "<a2/>"
    _assert_ops(sent, ["load", "equip"])
    assert sent[1]["slot"] == "Ring 1"
    replies[:] = [{"ok": True, "slots": []}]
    sent.clear()
    engine.compare_item("<a2/>", "item")
    _assert_ops(sent, ["compare"])
    for other in ("<a/>", "<b/>"):
        replies[:] = [{"ok": True}, {"ok": True, "slots": []}]
        sent.clear()
        engine.compare_item(other, "item")
        _assert_ops(sent, ["load", "compare"])
        assert sent[0]["xml"] == other

    # A dead worker: one retry, then the same pause a compare gets
    def broken(payload, timeout):
        raise engine_mod.PobEngineError("PoB2 worker exited")

    monkeypatch.setattr(engine, "_request", broken)
    assert engine.equip_item("<a/>", "item", "Ring 1") is None
    assert engine.available() is False
    assert 0 < engine.paused_for_s() <= engine_mod.FAILURE_BACKOFF_S
    assert engine.equip_item("<a/>", "item", "Ring 1") is None


def test_local_import_snapshots_the_xml(monkeypatch, tmp_path: Path):
    import asyncio

    import app.pob_parser as pp

    save = tmp_path / "okcu.xml"
    save.write_text(
        '<PathOfBuilding2><Build level="19" className="Ranger"/><Items/><Skills/><Tree/></PathOfBuilding2>',
        encoding="utf-8",
    )
    monkeypatch.setattr(pp, "BUILD_XML_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(pp, "find_local_pob2_builds", lambda: [{"name": "okcu", "path": str(save)}])

    async def _no_icons(_parsed):
        return None

    monkeypatch.setattr(pp, "_enrich_pob_icons", _no_icons)
    parsed = asyncio.run(pp.import_local_pob2_xml())
    snapshot = Path(parsed["pob_xml_path"])
    assert snapshot.parent == tmp_path / "cache"
    # Re-saving the PoB2 file later must not change what this import calculates against
    save.write_text("<PathOfBuilding2><Build level=\"40\"/></PathOfBuilding2>", encoding="utf-8")
    assert 'level="19"' in read_build_xml(parsed)


def test_pob2_install_dir_from_settings(monkeypatch, tmp_path: Path):
    import sys

    import app.pob_engine as engine_mod

    for name in ("lua51.dll", "Launch.lua"):
        (tmp_path / name).write_text("", encoding="utf-8")
    (tmp_path / "Modules").mkdir()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(engine_mod, "_configured_install_dir", lambda: str(tmp_path))
    assert engine_mod.find_pob2_install() == tmp_path


def test_engine_backs_off_after_repeated_failures(monkeypatch, tmp_path: Path):
    import app.pob_engine as engine_mod

    engine = PobEngine()
    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    calls = {"n": 0}

    def broken_start():
        calls["n"] += 1
        raise engine_mod.PobEngineError("PoB2 worker exited")

    monkeypatch.setattr(engine, "_ensure_started", broken_start)
    assert engine.compare_item("<xml/>", "item") is None
    assert calls["n"] == 2  # one retry, then give up
    assert engine.available() is False
    # While backed off, Ctrl+C compares skip PoB2 immediately instead of waiting on a boot
    assert engine.compare_item("<xml/>", "item") is None
    assert calls["n"] == 2


TURKISH_BOW = "Eşya Sınıfı: Yaylar\nNadirlik: Nadir\nTest Yay\n--------\nEşya Seviyesi: 80\n"


def test_non_english_item_is_answered_now_and_translated_in_background(monkeypatch, tmp_path: Path):
    from app import pob_parser as _pp

    monkeypatch.setattr(_pp, "BUILD_XML_CACHE_DIR", tmp_path)
    build = _mock_loaded_build()
    xml_file = tmp_path / "build.xml"
    xml_file.write_text("<PathOfBuilding2/>", encoding="utf-8")
    build["pob_xml_path"] = str(xml_file)
    monkeypatch.setattr(main_mod, "_resolve_active_overlay_session", lambda _sid: {"id": "s1", "loaded_build": build})
    pob_calls: list[str] = []
    monkeypatch.setattr(main_mod.pob_engine, "compare_item", lambda xml, text: pob_calls.append(text))
    scheduled: list = []

    def fake_create_task(coro):
        scheduled.append(coro)
        coro.close()
        return type("T", (), {"add_done_callback": lambda self, cb: None})()

    monkeypatch.setattr(main_mod.asyncio, "create_task", fake_create_task)
    monkeypatch.setattr(main_mod.overlay_hub, "record_comparison", lambda *a, **k: None)
    client = TestClient(main_mod.app)
    r = client.post("/api/overlay/compare-item", json={"raw_text": SAMPLE_BOW_NEW.replace("Item Class:", "Eşya Sınıfı:", 1)})
    assert r.status_code == 200
    assert r.json()["comparison"]["character_pending"] is True
    assert pob_calls == []  # PoB2 never sees the untranslated text
    assert len(scheduled) == 1


def test_background_translation_updates_the_card_with_pob2_dps(monkeypatch):
    import asyncio

    build = _mock_loaded_build()
    raw = SAMPLE_BOW_NEW.replace("Item Class:", "Eşya Sınıfı:", 1)

    async def fake_translate(text):
        return {"ok": True, "text": SAMPLE_BOW_NEW, "cached": False}

    seen: dict = {}
    monkeypatch.setattr(main_mod, "translate_item_to_english", fake_translate)
    monkeypatch.setattr(
        main_mod.pob_engine,
        "compare_item",
        lambda xml, text: seen.setdefault("text", text) and {**_pob_result(182.0, 372.0), "unsupported": ["odd line"]},
    )
    published: list = []
    monkeypatch.setattr(main_mod.overlay_hub, "latest_comparison_raw", raw)
    monkeypatch.setattr(main_mod.overlay_hub, "record_comparison", lambda *a, **k: published.append((a, k)))
    req = main_mod.OverlayCompareRequest(raw_text=raw)
    asyncio.run(main_mod._overlay_translated_character_dps(req, build, "<PathOfBuilding2/>", raw))

    assert seen["text"] == SAMPLE_BOW_NEW
    (args, kwargs), = published
    character = args[1]["deltas"]["character"]
    assert kwargs["update"] is True
    assert character["translated"] is True and character["dps_after"] == 372.0
    assert character["unsupported"] == ["odd line"]


def test_background_translation_failure_adds_a_note_and_skips_stale_items(monkeypatch):
    import asyncio

    build = _mock_loaded_build()
    raw = SAMPLE_BOW_NEW.replace("Item Class:", "Eşya Sınıfı:", 1)

    async def failing_translate(text):
        return {"ok": False, "error": "Translation failed the checks: the numbers changed."}

    monkeypatch.setattr(main_mod, "translate_item_to_english", failing_translate)
    published: list = []
    monkeypatch.setattr(main_mod.overlay_hub, "record_comparison", lambda *a, **k: published.append(a[1]))
    req = main_mod.OverlayCompareRequest(raw_text=raw)

    monkeypatch.setattr(main_mod.overlay_hub, "latest_comparison_raw", raw)
    asyncio.run(main_mod._overlay_translated_character_dps(req, build, "<x/>", raw))
    assert "character" not in published[0]["deltas"]
    reason = published[0]["character_unavailable"]
    assert reason["code"] == "translation_failed" and "numbers changed" in reason["detail"]

    published.clear()
    monkeypatch.setattr(main_mod.overlay_hub, "latest_comparison_raw", "another item")
    asyncio.run(main_mod._overlay_translated_character_dps(req, build, "<x/>", raw))
    assert published == []


def test_item_the_game_table_knows_gets_character_dps_at_once(monkeypatch, tmp_path: Path):
    from app import pob_parser as _pp

    monkeypatch.setattr(_pp, "BUILD_XML_CACHE_DIR", tmp_path)
    build = _mock_loaded_build()
    xml_file = tmp_path / "build.xml"
    xml_file.write_text("<PathOfBuilding2/>", encoding="utf-8")
    build["pob_xml_path"] = str(xml_file)
    monkeypatch.setattr(main_mod, "_resolve_active_overlay_session", lambda _sid: {"id": "s1", "loaded_build": build})
    monkeypatch.setattr(
        main_mod, "translate_item_offline", lambda text: {"ok": True, "text": SAMPLE_BOW_NEW, "source": "game data"}
    )
    pob_calls: list[str] = []

    def fake_compare(xml, text):
        pob_calls.append(text)
        return _pob_result(182.0, 372.0)

    monkeypatch.setattr(main_mod.pob_engine, "compare_item", fake_compare)
    monkeypatch.setattr(main_mod.asyncio, "create_task", lambda coro: pytest.fail("no background task expected"))
    monkeypatch.setattr(main_mod.overlay_hub, "record_comparison", lambda *a, **k: None)
    client = TestClient(main_mod.app)
    r = client.post("/api/overlay/compare-item", json={"raw_text": SAMPLE_BOW_NEW.replace("Item Class:", "Eşya Sınıfı:", 1)})
    comparison = r.json()["comparison"]
    assert pob_calls == [SAMPLE_BOW_NEW]
    assert "character_pending" not in comparison
    assert comparison["deltas"]["character"]["translated"] is True
    assert comparison["deltas"]["character"]["dps_after"] == 372.0


def test_character_result_is_never_taken_from_an_unrelated_slot():
    # PoB2 only offers Ring slots for the item, but the card compares the main hand: no numbers.
    calc = _pob_result(100.0, 250.0, slot="Ring 1")
    assert character_impact_from_pob(calc, "mainHand") is None
    assert character_impact_from_pob(calc, None) is None
    res = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=_mock_loaded_build(), pob_calc=calc)
    assert "character" not in res["deltas"]
    reason = res["character_unavailable"]
    assert reason["code"] == "pob2_slot_mismatch"
    assert "Main Hand" in reason["message"] and "Ring 1" in reason["message"]
    assert "Character DPS" not in res["summary"]
    # A normal result carries no reason
    ok = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=_mock_loaded_build(), pob_calc=_pob_result(1.0, 2.0))
    assert "character_unavailable" not in ok


def test_engine_keeps_the_workers_error_text(monkeypatch, tmp_path: Path, caplog):
    import logging

    import app.pob_engine as engine_mod

    engine = PobEngine()
    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    monkeypatch.setattr(engine, "_ensure_started", lambda: None)
    replies = [{"ok": True}, {"ok": False, "error": "PoB2 could not read this item."}]
    monkeypatch.setattr(engine, "_request", lambda payload, timeout: replies.pop(0))
    with caplog.at_level(logging.WARNING, logger="app.pob_engine"):
        assert engine.compare_item("<xml/>", "item") is None
    assert engine.last_error == "PoB2 could not read this item." and engine.last_error_kind == "item"
    assert "PoB2 could not read this item." in caplog.text
    assert engine.available() is True  # an unreadable item is not an engine failure: no back-off

    replies[:] = [{"ok": True, "slots": []}]
    assert engine.compare_item("<xml/>", "item") == {"ok": True, "slots": []}
    assert engine.last_error == "" and engine.last_error_kind == ""

    replies[:] = [{"ok": False, "error": "PoB2 could not calculate this build."}]
    assert engine.compare_item("<other/>", "item") is None
    assert engine.last_error_kind == "build" and "calculate this build" in engine.last_error


def test_engine_says_why_it_is_unavailable(monkeypatch, tmp_path: Path):
    import app.pob_engine as engine_mod

    engine = PobEngine()
    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: None)
    assert engine.unavailable_reason() == {"code": "pob2_not_installed"}
    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    assert engine.unavailable_reason() is None

    def broken_start():
        raise engine_mod.PobEngineError("PoB2 worker exited: boom")

    monkeypatch.setattr(engine, "_ensure_started", broken_start)
    assert engine.compare_item("<xml/>", "item") is None
    why = engine.unavailable_reason()
    assert why["code"] == "engine_paused" and "boom" in why["error"]
    assert 0 < why["retry_in_s"] <= engine_mod.FAILURE_BACKOFF_S
    assert engine_mod.FAILURE_BACKOFF_S == 600.0  # back-off timing is unchanged


def test_item_names_are_folded_to_ascii_for_pob2():
    from app.pob_engine import ascii_item_name, pob_safe_item_text

    assert ascii_item_name("Engerek Halkası") == "Engerek Halkasi"
    assert ascii_item_name("Zebella Güneşlik") == "Zebella Guneslik"
    assert ascii_item_name("Kükürt Esinti") == "Kukurt Esinti"
    assert ascii_item_name("İĞÜŞÖÇ ığüşöç") == "IGUSOC igusoc"
    assert pob_safe_item_text(SAMPLE_RING_NEW) is SAMPLE_RING_NEW
    text = SAMPLE_RING_NEW.replace("Viper Loop", "Kükürt Esinti") + "--------\nNote: değişmez — ü\n"
    safe = pob_safe_item_text(text)
    assert safe.splitlines()[:4] == ["Item Class: Rings", "Rarity: Rare", "Kukurt Esinti", "Ruby Ring"]
    assert safe.split("--------", 1)[1] == text.split("--------", 1)[1]  # only the header names change
    # A name in a script without ASCII letters still leaves PoB2 a name line, so the base type stays the base
    assert pob_safe_item_text(SAMPLE_RING_NEW.replace("Viper Loop", "독사 고리")).splitlines()[2:4] == ["Item", "Ruby Ring"]


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_install_keeps_a_turkish_item_name_readable():
    """PoB2 writes '?' for every non-ASCII byte ('Engerek Halkas??'); the engine sends an ASCII name instead."""
    turkish_named = SAMPLE_RING_NEW.replace("Viper Loop", "Engerek Halkası")
    engine = PobEngine()
    try:
        empty = (
            '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
            '<Build level="20" className="Ranger" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1"/>'
            "<Items/><Skills/><Tree/><Config/></PathOfBuilding2>"
        )
        result = engine.equip_item(empty, turkish_named, "Ring 1")
        assert result is not None and result["ok"] is True, engine.last_error
        assert result["item"].startswith("Engerek Halkasi")
        assert "?" not in result["item"] and "Halkas??" not in result["xml"]
        assert "Engerek Halkasi" in result["xml"]
        compared = engine.compare_item(result["xml"], turkish_named.replace("Engerek Halkası", "Zebella Güneşlik"))
        ring1 = next(s for s in compared["slots"] if s["slot"] == "Ring 1")
        assert compared["item"].startswith("Zebella Guneslik") and ring1["equipped"].startswith("Engerek Halkasi")
        # Uncapped resistance totals come along, so the card can show what a swap adds above the cap
        assert {"FireResistTotal", "ColdResistTotal", "LightningResistTotal"} <= set(result["stats"])
    finally:
        engine.shutdown()


class _FakeSpawnProc:
    def __init__(self, killed: list[str], waited: list[float | None]) -> None:
        self.alive = True
        self._killed = killed
        self._waited = waited

    def poll(self) -> int | None:
        return None if self.alive else -9

    def kill(self) -> None:
        self._killed.append("kill")
        self.alive = False

    def wait(self, timeout: float | None = None) -> int:
        self._waited.append(timeout)
        return -9


def _install_failing_spawn_stage(
    monkeypatch: pytest.MonkeyPatch,
    fail_stage: str,
    killed: list[str],
    waited: list[float | None],
) -> list[int]:
    import app.pob_engine as engine_mod

    attempts = [0]
    if fail_stage == "sandbox_spec":
        def boom_spec(_exe, _args):
            attempts[0] += 1
            raise RuntimeError("unexpected sandbox bug")

        monkeypatch.setattr(engine_mod, "sandbox_spawn_spec", boom_spec)
        return attempts

    class FakeSpec:
        cmd = ["python", "worker.py"]
        env = {}
        creationflags = 0
        preexec_fn = None

    monkeypatch.setattr(engine_mod, "sandbox_spawn_spec", lambda _exe, _args: FakeSpec())

    def fake_popen(*_a, **_k):
        attempts[0] += 1
        return _FakeSpawnProc(killed, waited)

    monkeypatch.setattr(engine_mod.subprocess, "Popen", fake_popen)

    def boom_job(_proc):
        raise RuntimeError("unexpected job object bug")

    monkeypatch.setattr(engine_mod, "attach_windows_job_object", boom_job)
    return attempts


@pytest.mark.parametrize("fail_stage", ["sandbox_spec", "attach_job"])
def test_unexpected_spawn_exception_cleans_up_and_triggers_backoff(monkeypatch, tmp_path: Path, fail_stage: str):
    import app.pob_engine as engine_mod

    killed: list[str] = []
    waited: list[float | None] = []
    created_dirs: list[Path] = []
    closed_jobs: list[int | None] = []
    orig_mkdtemp = engine_mod.tempfile.mkdtemp

    def track_mkdtemp(*args, **kwargs):
        d = Path(orig_mkdtemp(*args, **kwargs))
        created_dirs.append(d)
        return str(d)

    monkeypatch.setattr(engine_mod.tempfile, "mkdtemp", track_mkdtemp)
    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "find_luajit_library", lambda _d=None: None)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    monkeypatch.setattr(engine_mod, "close_windows_job_object", lambda handle: closed_jobs.append(handle))
    spawn_attempts = _install_failing_spawn_stage(monkeypatch, fail_stage, killed, waited)

    engine = PobEngine()
    assert engine.compare_item("<xml/>", "item") is None
    assert engine.compare_item("<xml/>", "item") is None
    assert spawn_attempts == [1]
    assert engine.last_error_kind == "engine"
    why = engine.unavailable_reason()
    assert why is not None and why["code"] == "engine_paused"
    assert engine.paused_for_s() > 0
    assert created_dirs and not any(d.exists() for d in created_dirs)
    assert engine._user_dir is None
    if fail_stage == "attach_job":
        assert killed == ["kill"]
        assert waited == [2]


def _setup_fake_spawn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, stdout_text: str = "") -> dict[str, list[object]]:
    import io

    import app.pob_engine as engine_mod

    state: dict[str, list[object]] = {"killed": [], "waited": [], "created_dirs": [], "closed_jobs": []}

    class FakeSpec:
        cmd = ["python", "worker.py"]
        env: dict[str, str] = {}
        creationflags = 0
        preexec_fn = None

    class FakeProc:
        def __init__(self) -> None:
            self.alive = True
            self.stdout = io.StringIO(stdout_text)
            self.stderr = io.StringIO("")
            self.stdin = io.StringIO()

        def poll(self) -> int | None:
            return None if self.alive else -9

        def kill(self) -> None:
            state["killed"].append("kill")
            self.alive = False

        def wait(self, timeout: float | None = None) -> int:
            state["waited"].append(timeout)
            return -9

    orig_mkdtemp = engine_mod.tempfile.mkdtemp

    def track_mkdtemp(*args: object, **kwargs: object) -> str:
        d = Path(orig_mkdtemp(*args, **kwargs))
        state["created_dirs"].append(d)
        return str(d)

    monkeypatch.setattr(engine_mod.tempfile, "mkdtemp", track_mkdtemp)
    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "find_luajit_library", lambda _d=None: None)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    monkeypatch.setattr(engine_mod, "sandbox_spawn_spec", lambda _exe, _args: FakeSpec())
    monkeypatch.setattr(engine_mod.subprocess, "Popen", lambda *_a, **_k: FakeProc())
    monkeypatch.setattr(engine_mod, "attach_windows_job_object", lambda _proc: 42)
    monkeypatch.setattr(engine_mod, "close_windows_job_object", lambda handle: state["closed_jobs"].append(handle))
    return state


@pytest.mark.parametrize("fail_stage", ["attach_job", "boot_read"])
def test_keyboard_interrupt_during_start_cleans_up_without_backoff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fail_stage: str
) -> None:
    import app.pob_engine as engine_mod

    state = _setup_fake_spawn(monkeypatch, tmp_path)
    engine = PobEngine()

    if fail_stage == "attach_job":
        def interrupt_job(_proc: object) -> int | None:
            raise KeyboardInterrupt("ctrl-c")

        monkeypatch.setattr(engine_mod, "attach_windows_job_object", interrupt_job)
        expected_closed = [None]
    else:
        def interrupt_read(_timeout: float) -> dict[str, object]:
            raise KeyboardInterrupt("ctrl-c")

        monkeypatch.setattr(engine, "_read_json", interrupt_read)
        expected_closed = [42]

    with pytest.raises(KeyboardInterrupt):
        engine._ensure_started()

    assert engine.paused_for_s() == 0.0
    assert engine.last_error == ""
    assert engine.last_error_kind == ""
    assert engine._proc is None
    assert engine._job_handle is None
    assert engine._loaded_key is None
    assert engine._user_dir is None
    assert state["killed"] == ["kill"]
    assert state["waited"] == [2]
    assert state["closed_jobs"] == expected_closed
    created = [p for p in state["created_dirs"] if isinstance(p, Path)]
    assert len(created) == 1
    assert not created[0].exists()


def test_invalid_json_during_boot_raises_pob_engine_error_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.pob_engine as engine_mod

    monkeypatch.setattr(engine_mod.time, "monotonic", lambda: 1000.0)
    state = _setup_fake_spawn(monkeypatch, tmp_path, stdout_text="{not valid json\n")
    engine = PobEngine()

    with pytest.raises(engine_mod.PobEngineError, match="invalid JSON"):
        engine._ensure_started()

    assert engine.paused_for_s() == engine_mod.FAILURE_BACKOFF_S
    assert engine.last_error_kind == "engine"
    assert engine._proc is None
    assert engine._job_handle is None
    assert engine._user_dir is None
    assert state["killed"] == ["kill"]
    assert state["waited"] == [2]
    assert state["closed_jobs"] == [42]
    created = [p for p in state["created_dirs"] if isinstance(p, Path)]
    assert len(created) == 1
    assert not created[0].exists()


def test_cleanup_continues_when_terminate_proc_raises_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.pob_engine as engine_mod

    monkeypatch.setattr(engine_mod.time, "monotonic", lambda: 1000.0)
    state = _setup_fake_spawn(monkeypatch, tmp_path)
    engine = PobEngine()
    terminate_calls: list[object] = []

    def fail_terminate(proc: object) -> None:
        terminate_calls.append(proc)
        raise OSError("permission denied")

    def fail_boot(_timeout: float) -> dict[str, object]:
        raise engine_mod.PobEngineError("boot failed")

    monkeypatch.setattr(engine, "_terminate_proc", fail_terminate)
    monkeypatch.setattr(engine, "_read_json", fail_boot)

    with pytest.raises(engine_mod.PobEngineError, match="boot failed"):
        engine._ensure_started()

    assert len(terminate_calls) == 1
    assert state["closed_jobs"] == [42]
    assert engine.paused_for_s() == engine_mod.FAILURE_BACKOFF_S
    assert engine._proc is None
    assert engine._job_handle is None
    assert engine._loaded_key is None
    assert engine._user_dir is None
    created = [p for p in state["created_dirs"] if isinstance(p, Path)]
    assert len(created) == 1
    assert not created[0].exists()


def test_cleanup_completes_before_back_off_on_boot_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.pob_engine as engine_mod

    monkeypatch.setattr(engine_mod.time, "monotonic", lambda: 1000.0)
    state = _setup_fake_spawn(monkeypatch, tmp_path)
    engine = PobEngine()
    events: list[str] = []
    real_cleanup = engine._cleanup_resources
    real_back_off = engine._back_off

    def spy_cleanup(proc: object, job_handle: int | None) -> None:
        events.append("cleanup")
        real_cleanup(proc, job_handle)

    def spy_back_off(exc: object) -> None:
        assert state["killed"] == ["kill"]
        assert engine._proc is None
        assert engine._job_handle is None
        assert engine._user_dir is None
        created = [p for p in state["created_dirs"] if isinstance(p, Path)]
        assert len(created) == 1
        assert not created[0].exists()
        events.append("back_off")
        real_back_off(exc)

    def fail_boot(_timeout: float) -> dict[str, object]:
        raise engine_mod.PobEngineError("boot failed")

    monkeypatch.setattr(engine, "_cleanup_resources", spy_cleanup)
    monkeypatch.setattr(engine, "_back_off", spy_back_off)
    monkeypatch.setattr(engine, "_read_json", fail_boot)

    with pytest.raises(engine_mod.PobEngineError, match="boot failed"):
        engine._ensure_started()

    assert events == ["cleanup", "back_off"]
    assert engine.paused_for_s() == engine_mod.FAILURE_BACKOFF_S


@pytest.mark.parametrize("exc_cls", ["pob_error", "keyboard_interrupt"])
def test_cleanup_continues_when_close_job_raises_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, exc_cls: str
) -> None:
    import app.pob_engine as engine_mod

    monkeypatch.setattr(engine_mod.time, "monotonic", lambda: 1000.0)
    state = _setup_fake_spawn(monkeypatch, tmp_path)
    engine = PobEngine()
    close_calls: list[int | None] = []

    def fail_close(handle: int | None) -> None:
        close_calls.append(handle)
        raise OSError("handle closed")

    monkeypatch.setattr(engine_mod, "close_windows_job_object", fail_close)
    if exc_cls == "pob_error":
        def fail_boot(_timeout: float) -> dict[str, object]:
            raise engine_mod.PobEngineError("original boot error")

        monkeypatch.setattr(engine, "_read_json", fail_boot)
        with pytest.raises(engine_mod.PobEngineError, match="original boot error"):
            engine._ensure_started()
        assert engine.paused_for_s() == engine_mod.FAILURE_BACKOFF_S
    else:
        def interrupt_boot(_timeout: float) -> dict[str, object]:
            raise KeyboardInterrupt("ctrl-c")

        monkeypatch.setattr(engine, "_read_json", interrupt_boot)
        with pytest.raises(KeyboardInterrupt, match="ctrl-c"):
            engine._ensure_started()
        assert engine.paused_for_s() == 0.0

    assert close_calls == [42]
    assert state["killed"] == ["kill"]
    assert state["waited"] == [2]
    assert engine._proc is None
    assert engine._job_handle is None
    assert engine._loaded_key is None
    assert engine._user_dir is None
    created = [p for p in state["created_dirs"] if isinstance(p, Path)]
    assert len(created) == 1
    assert not created[0].exists()


def test_thread_start_failure_during_boot_cleans_up_without_leak(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.pob_engine as engine_mod

    monkeypatch.setattr(engine_mod.time, "monotonic", lambda: 1000.0)
    state = _setup_fake_spawn(monkeypatch, tmp_path)
    engine = PobEngine()

    def fail_start(self: object) -> None:
        raise RuntimeError("cannot start thread")

    monkeypatch.setattr(engine_mod.threading.Thread, "start", fail_start)

    with pytest.raises(engine_mod.PobEngineError, match="cannot start thread"):
        engine._ensure_started()

    assert state["killed"] == ["kill"]
    assert state["waited"] == [2]
    assert state["closed_jobs"] == [42]
    assert engine.paused_for_s() == engine_mod.FAILURE_BACKOFF_S
    assert engine.last_error_kind == "engine"
    assert engine._proc is None
    assert engine._job_handle is None
    assert engine._loaded_key is None
    assert engine._user_dir is None
    created = [p for p in state["created_dirs"] if isinstance(p, Path)]
    assert len(created) == 1
    assert not created[0].exists()


def test_non_object_json_during_boot_raises_pob_engine_error_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.pob_engine as engine_mod

    monkeypatch.setattr(engine_mod.time, "monotonic", lambda: 1000.0)
    state = _setup_fake_spawn(monkeypatch, tmp_path, stdout_text="{}\n")
    monkeypatch.setattr(engine_mod.json, "loads", lambda _line: ["not-a-dict"])
    engine = PobEngine()

    with pytest.raises(engine_mod.PobEngineError, match="non-object JSON"):
        engine._ensure_started()

    assert engine.paused_for_s() == engine_mod.FAILURE_BACKOFF_S
    assert engine.last_error_kind == "engine"
    assert engine._proc is None
    assert engine._job_handle is None
    assert engine._loaded_key is None
    assert engine._user_dir is None
    assert state["killed"] == ["kill"]
    assert state["waited"] == [2]
    assert state["closed_jobs"] == [42]
    created = [p for p in state["created_dirs"] if isinstance(p, Path)]
    assert len(created) == 1
    assert not created[0].exists()


class _BlockedIter:
    def __init__(self, started: object, release: object, lines: list[str]) -> None:
        self._started = started
        self._release = release
        self._lines = lines

    def __iter__(self):
        self._started.set()
        self._release.wait(timeout=5.0)
        yield from self._lines

    def close(self) -> None:
        pass


class _StaleTestProc:
    def __init__(self, stdout: object, stderr: object) -> None:
        import io

        self.stdout = stdout
        self.stderr = stderr
        self.stdin = io.StringIO()
        self.alive = True
        self.pid = 12345

    def poll(self) -> int | None:
        return None if self.alive else 1

    def terminate(self) -> None:
        self.alive = False

    def wait(self, timeout: float | None = None) -> int:
        self.alive = False
        return 1

    def kill(self) -> None:
        self.alive = False


class _Proc1Stdout:
    def __init__(self) -> None:
        self._items = iter(['{"ok": true, "ready": true}\n', '{"ok": true, "audit": "fresh"}\n'])

    def __iter__(self):
        return self

    def __next__(self) -> str:
        return next(self._items)

    def close(self) -> None:
        pass


def _patch_stale_worker_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_popen: object,
    tracking_thread: object,
) -> None:
    from app.security.pob_sandbox import SandboxSpawnSpec

    monkeypatch.setattr("app.pob_engine.find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr("app.pob_engine.find_luajit_library", lambda _install: None)
    monkeypatch.setattr("app.pob_engine.build_linux_fs_args", lambda *_a, **_k: [])
    monkeypatch.setattr(
        "app.pob_engine.sandbox_spawn_spec",
        lambda exe, args: SandboxSpawnSpec(cmd=[exe, *args], env={}, creationflags=0, preexec_fn=None),
    )
    monkeypatch.setattr("app.pob_engine.attach_windows_job_object", lambda _proc: None)
    monkeypatch.setattr("app.pob_engine.subprocess.Popen", fake_popen)
    monkeypatch.setattr("app.pob_engine.threading.Thread", tracking_thread)


def test_stale_reader_and_stderr_threads_do_not_poison_restarted_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import io
    import threading

    from app.pob_engine import PobEngine

    release_proc0 = threading.Event()
    stdout_started = threading.Event()
    stderr_started = threading.Event()
    created_threads: list[threading.Thread] = []
    real_thread = threading.Thread

    def _tracking_thread(**kwargs: object) -> threading.Thread:
        t = real_thread(**kwargs)
        created_threads.append(t)
        return t

    procs = [
        _StaleTestProc(
            stdout=_BlockedIter(stdout_started, release_proc0, ['{"ok": true, "ready": true}\n']),
            stderr=_BlockedIter(stderr_started, release_proc0, ["stale stderr from proc0\n"]),
        ),
        _StaleTestProc(stdout=_Proc1Stdout(), stderr=io.StringIO("")),
    ]
    spawn_idx = 1

    def _fake_popen(*_a: object, **_k: object) -> _StaleTestProc:
        nonlocal spawn_idx
        proc = procs[spawn_idx]
        spawn_idx += 1
        return proc

    _patch_stale_worker_env(monkeypatch, tmp_path, _fake_popen, _tracking_thread)
    eng = PobEngine()
    proc0, line_q0 = procs[0], eng._lines
    eng._proc = proc0
    t_out = real_thread(target=eng._reader, args=(proc0, line_q0), daemon=True)
    t_err = real_thread(target=eng._stderr_reader, args=(proc0, eng._stderr_tail), daemon=True)
    t_out.start()
    t_err.start()
    assert stdout_started.wait(timeout=2.0) and stderr_started.wait(timeout=2.0)

    proc0.alive = False
    eng._ensure_started()
    assert eng._proc is procs[1] and eng._lines is not line_q0

    release_proc0.set()
    t_out.join(timeout=2.0)
    t_err.join(timeout=2.0)
    assert not t_out.is_alive() and not t_err.is_alive()
    assert "stale stderr from proc0" not in list(eng._stderr_tail)
    assert eng._read_json(timeout=2.0) == {"ok": True, "audit": "fresh"}
    eng.shutdown()
    for t in created_threads:
        t.join(timeout=2.0)


def test_find_pob2_install_platform_candidates(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import sys

    import app.pob_engine as engine_mod

    monkeypatch.setattr(engine_mod, "_configured_install_dir", lambda: "")
    monkeypatch.delenv("POB2_INSTALL_DIR", raising=False)

    win_dir = tmp_path / "win_appdata" / "Path of Building Community (PoE2)"
    win_dir.mkdir(parents=True)
    (win_dir / "Launch.lua").write_text("", encoding="utf-8")
    (win_dir / "lua51.dll").write_text("", encoding="utf-8")
    (win_dir / "Modules").mkdir()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "win_appdata"))
    assert engine_mod.find_pob2_install() == win_dir

    mac_home = tmp_path / "mac_home"
    mac_dir = mac_home / "Library" / "Application Support" / "RustyPathOfBuilding2"
    mac_dir.mkdir(parents=True)
    (mac_dir / "Launch.lua").write_text("", encoding="utf-8")
    (mac_dir / "Modules").mkdir()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: mac_home))
    assert engine_mod.find_pob2_install() == mac_dir

    monkeypatch.setattr(sys, "platform", "freebsd14")
    assert engine_mod.find_pob2_install() is None


def test_build_worker_args_includes_luajit_and_windows_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys

    import app.pob_engine as engine_mod

    monkeypatch.setattr(sys, "platform", "win32")
    args = engine_mod._build_worker_args(tmp_path, "/opt/libluajit.so", tmp_path / "user")
    assert "--luajit-lib" in args and "/opt/libluajit.so" in args
    assert "--windows-job-sandbox" in args


def test_worker_python_executable_prefers_base_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys

    import app.pob_engine as engine_mod

    base_py = tmp_path / "base_python.exe"
    base_py.write_bytes(b"")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "_base_executable", str(base_py), raising=False)
    assert engine_mod._worker_python_executable() == str(base_py)

    monkeypatch.setattr(sys, "_base_executable", str(tmp_path / "missing.exe"), raising=False)
    assert engine_mod._worker_python_executable() == sys.executable

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "_base_executable", str(base_py), raising=False)
    assert engine_mod._worker_python_executable() == sys.executable


def test_try_mods_normalizes_results_and_rejects_invalid_shapes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.pob_engine as engine_mod

    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    engine = PobEngine()

    monkeypatch.setattr(engine, "_run_item_op", lambda *_a: None)
    assert engine.try_mods("<xml/>", "Weapon 1", [["a"]]) is None

    monkeypatch.setattr(engine, "_run_item_op", lambda *_a: {"results": "bad"})
    assert engine.try_mods("<xml/>", "Weapon 1", [["a"]]) is None

    monkeypatch.setattr(engine, "_run_item_op", lambda *_a: {"results": [{"dps": 100.0}, {}]})
    assert engine.try_mods("<xml/>", "Weapon 1", [["a"], ["b"]]) == [{"dps": 100.0}, None]

    monkeypatch.setattr(engine, "_run_item_op", lambda *_a: {"results": [{"dps": 100.0}, {1: "bad"}]})
    assert engine.try_mods("<xml/>", "Weapon 1", [["a"], ["b"]]) is None


def test_reader_and_read_line_error_paths() -> None:
    import queue

    import app.pob_engine as engine_mod

    engine = PobEngine()
    q: queue.Queue[str | None] = queue.Queue()

    class _NoStdoutProc:
        stdout = None

    engine._reader(_NoStdoutProc(), q)
    assert q.get_nowait() is None

    with pytest.raises(engine_mod.PobEngineError, match="timed out"):
        engine._read_line(0.01)

    engine._stderr_tail.append("boom")
    engine._lines.put(None)
    with pytest.raises(engine_mod.PobEngineError, match="exited: boom"):
        engine._read_line(0.01)


def test_ensure_started_reuses_live_process(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = PobEngine()

    class _LiveProc:
        def poll(self) -> None:
            return None

    engine._proc = _LiveProc()
    monkeypatch.setattr("app.pob_engine.find_pob2_install", lambda: pytest.fail("should not re-discover"))
    engine._ensure_started()


def test_equip_item_and_item_op_edge_cases(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import app.pob_engine as engine_mod

    engine = PobEngine()
    assert engine.equip_item("", "item", "Ring 1") is None

    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    monkeypatch.setattr(engine, "_ensure_started", lambda: None)
    replies = [{"ok": True}, {"ok": True, "xml": ""}]
    monkeypatch.setattr(engine, "_request", lambda _p, _t: replies.pop(0))
    assert engine.equip_item("<xml/>", "item", "Ring 1") is None
    assert engine.last_error_kind == "item"

    assert engine._handle_item_op_error(0, engine_mod.PobEngineError("Path of Building 2 is not installed")) is True
    assert engine.last_error_kind == "not_installed"

    engine._disabled_until = engine_mod.time.monotonic() + 60.0
    assert engine._run_item_op("<xml/>", {"op": "compare"}, 1.0, "compare") is None


def test_find_pob2_install_resolves_src_subdirectory_on_linux(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys

    import app.pob_engine as engine_mod

    repo_dir = tmp_path / "pob2_repo"
    src_dir = repo_dir / "src"
    src_dir.mkdir(parents=True)
    (src_dir / "Launch.lua").write_text("", encoding="utf-8")
    (src_dir / "Modules").mkdir()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(engine_mod, "_configured_install_dir", lambda: "")
    monkeypatch.setenv("POB2_INSTALL_DIR", str(repo_dir))
    assert engine_mod.find_pob2_install() == src_dir


def test_skill_details_and_all_gems_validate_dict_list_payloads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.pob_engine as engine_mod

    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    engine = PobEngine()

    monkeypatch.setattr(engine, "_run_item_op", lambda *_a: {"skills": [{"name": "Arc"}]})
    assert engine.skill_details("<PathOfBuilding2/>") == [{"name": "Arc"}]
    monkeypatch.setattr(engine, "_run_item_op", lambda *_a: {"skills": ["not-a-dict"]})
    assert engine.skill_details("<PathOfBuilding2/>") is None
    monkeypatch.setattr(engine, "_run_item_op", lambda *_a: {"skills": [{1: "bad-key"}]})
    assert engine.skill_details("<PathOfBuilding2/>") is None

    monkeypatch.setattr(engine, "_ensure_started", lambda: None)
    monkeypatch.setattr(engine, "_request", lambda *_a: {"gems": [{"name": "Spark"}]})
    assert engine.all_gems() == [{"name": "Spark"}]
    monkeypatch.setattr(engine, "_request", lambda *_a: {"gems": [42]})
    assert engine.all_gems() is None
    monkeypatch.setattr(engine, "_request", lambda *_a: {"gems": [{1: "bad-key"}]})
    assert engine.all_gems() is None


def test_try_mods_handles_falsy_slot_and_rejects_non_string_key_dict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.pob_engine as engine_mod

    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    engine = PobEngine()

    monkeypatch.setattr(engine, "_run_item_op", lambda *_a: {"results": [{"dps": 100.0}, {}]})
    assert engine.try_mods("<PathOfBuilding2/>", "Weapon 1", [["a"], ["b"]]) == [{"dps": 100.0}, None]
    monkeypatch.setattr(engine, "_run_item_op", lambda *_a: {"results": [{1: "bad"}]})
    assert engine.try_mods("<PathOfBuilding2/>", "Weapon 1", [["a"]]) is None


def test_configured_install_dir_reads_settings_and_handles_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import types

    import app.config as cfg_mod
    import app.pob_engine as engine_mod

    monkeypatch.setattr(cfg_mod, "get_settings", lambda: types.SimpleNamespace(pob2_install_dir="  /opt/pob2  "))
    assert engine_mod._configured_install_dir() == "/opt/pob2"


@pytest.mark.parametrize(
    "exc",
    [
        ImportError("no cfg"),
        OSError("io"),
        RuntimeError("rt"),
        AttributeError("attr"),
        TypeError("type"),
        ValueError("val"),
    ],
)
def test_configured_install_dir_returns_empty_on_caught_errors(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    import app.config as cfg_mod
    import app.pob_engine as engine_mod

    def _boom() -> object:
        raise exc

    monkeypatch.setattr(cfg_mod, "get_settings", _boom)
    assert engine_mod._configured_install_dir() == ""


@pytest.mark.parametrize(
    "exc_cls_name",
    ["PobEngineError", "OSError", "RuntimeError", "ValueError"],
)
def test_warm_up_catches_expected_failures_and_sets_engine_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, exc_cls_name: str
) -> None:
    import app.pob_engine as engine_mod

    exc_map: dict[str, type[Exception]] = {
        "PobEngineError": engine_mod.PobEngineError,
        "OSError": OSError,
        "RuntimeError": RuntimeError,
        "ValueError": ValueError,
    }
    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "has_luajit_runtime", lambda _d=None: True)
    engine = PobEngine()

    def _fail_start() -> None:
        raise exc_map[exc_cls_name](f"boom-{exc_cls_name}")

    class _SyncThread:
        def __init__(self, target: object, daemon: bool = True) -> None:
            self._target = target
            self._daemon = daemon

        def start(self) -> None:
            assert callable(self._target)
            self._target()

    monkeypatch.setattr(engine, "_ensure_started", _fail_start)
    monkeypatch.setattr(engine_mod.threading, "Thread", _SyncThread)
    engine.warm_up()
    assert engine.last_error_kind == "engine"
    assert engine.last_error == f"boom-{exc_cls_name}"


def test_worker_ascii_path_returns_none_without_ctypes_windll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.pob_engine import worker as pob_worker

    monkeypatch.delattr(pob_worker.ctypes, "windll", raising=False)
    assert pob_worker._ascii_path(Path("C:/türkçe/pob2")) is None


def _parse_worker_reply(raw: str) -> dict[str, object]:
    import json

    parsed: object = json.loads(raw)
    assert isinstance(parsed, dict)
    assert set(parsed.keys()) <= {"ok", "ready", "error"}
    return {str(k): v for k, v in parsed.items()}


def test_worker_main_recovers_from_argument_error_on_boot_and_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import ctypes
    import io
    import sys

    from app.pob_engine import worker as pob_worker
    from app.security import pob_sandbox

    monkeypatch.setattr(pob_sandbox, "verify_worker_sandbox_enforced", lambda **_k: None)
    monkeypatch.setattr(sys, "argv", ["worker.py", str(tmp_path), "--windows-job-sandbox"])

    def _bad_boot(*_a: object, **_k: object) -> object:
        raise ctypes.ArgumentError("bad arg on boot")

    monkeypatch.setattr(pob_worker, "boot", _bad_boot)
    assert pob_worker.main() == 1
    boot_reply = _parse_worker_reply(capsys.readouterr().out.strip())
    assert boot_reply == {
        "ok": False,
        "ready": False,
        "error": "PoB2 failed to start: bad arg on boot",
    }

    class _BadLua:
        def call(self, name: str, _arg: str) -> str:
            raise ctypes.ArgumentError(f"bad arg on {name}")

    monkeypatch.setattr(pob_worker, "boot", lambda *_a, **_k: _BadLua())
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"op": "audit"}\n'))
    assert pob_worker.main() == 0
    lines = [_parse_worker_reply(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert lines == [
        {"ok": True, "ready": True},
        {"ok": False, "error": "bad arg on poa_audit"},
    ]


def test_worker_main_dispatches_all_ops_and_rejects_malformed_json_shapes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import io
    import json
    import sys

    from app.pob_engine import worker as pob_worker
    from app.security import pob_sandbox

    seen_ops: list[str] = []

    class _GoodLua:
        def call(self, name: str, arg: str) -> str:
            seen_ops.append(name)
            return "[]" if arg == "bad-reply" else json.dumps({"ok": True})

    sandbox_calls: list[object] = []
    monkeypatch.setattr(pob_sandbox, "apply_linux_fs_isolation", lambda m, ro, rw: sandbox_calls.append((m, ro, rw)))
    monkeypatch.setattr(pob_sandbox, "verify_worker_sandbox_enforced", lambda **_k: None)
    monkeypatch.setattr(pob_worker, "boot", lambda *_a, **_k: _GoodLua())
    monkeypatch.setattr(pob_worker.sys, "platform", "linux")
    monkeypatch.setattr(
        sys, "argv", ["worker.py", str(tmp_path), "--linux-fs-sandbox", "--user-dir", str(tmp_path / "u"), "--luajit-lib", "lib.so"]
    )
    stdin_lines = "\n".join([
        "",
        '{"op": "load", "xml": "<b/>"}',
        '{"op": "compare", "item": "ring"}',
        '{"op": "equip", "item": "ring", "slot": "Ring 1"}',
        '{"op": "try_mods", "slot": "Ring 1", "variants": [["+10 life"]]}',
        '{"op": "gems"}',
        '{"op": "skills"}',
        '{"op": "nope"}',
        "[]",
        '{"op": "load", "xml": "bad-reply"}',
    ])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_lines + "\n"))
    assert pob_worker.main() == 0
    assert len(sandbox_calls) == 1
    assert seen_ops == ["poa_load_build", "poa_compare", "poa_equip", "poa_try_mods", "poa_gems", "poa_skills", "poa_load_build"]
    out_lines = [_parse_worker_reply(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert out_lines[0] == {"ok": True, "ready": True}
    assert out_lines[7] == {"ok": False, "error": "unknown op: nope"}
    assert "JSON object" in str(out_lines[8]["error"]) and "JSON object" in str(out_lines[9]["error"])


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_install_compares_items_by_minion_dps():
    """A build whose skill only summons: PoB2 keeps the damage in a separate minion output."""
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
        '<Build level="70" className="Witch" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1"/>'
        '<Items/><Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1">'
        '<Gem gemId="Metadata/Items/Gems/SkillGemSkeletalArsonist" skillId="SummonSkeletalArsonistsPlayer" '
        'nameSpec="Skeletal Arsonist" level="15" quality="0" enabled="true" count="1"/>'
        "</Skill></SkillSet></Skills><Tree/><Config/></PathOfBuilding2>"
    )
    sceptre = "Rarity: RARE\nDoom Song\nRattling Sceptre\n--------\nMinions deal 50% increased Damage"
    engine = PobEngine()
    try:
        result = engine.compare_item(xml, sceptre)
        assert result is not None, engine.last_error
        assert result["dps_stat"] == "MinionDPS" and not result["base"].get("CombinedDPS")
        impact = character_impact_from_pob(result, "mainHand")
        assert impact["dps_label"] == "Minion DPS" and impact["dps_after"] > impact["dps_before"] > 0

        worn = engine.equip_item(xml, sceptre, "Weapon 1")
        assert worn is not None and worn["dps_stat"] == "MinionDPS"
        audit = engine.audit_items(worn["xml"])
        assert audit["dps_stat"] == "MinionDPS"
        assert audit["base"]["MinionDPS"] == pytest.approx(impact["dps_after"], abs=0.1)
        assert audit["slots"][0]["without"]["MinionDPS"] == pytest.approx(impact["dps_before"], abs=0.1)
    finally:
        engine.shutdown()


def _install_echo_worker_stubs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    worker = tmp_path / "worker.py"
    worker.write_text('import sys\nprint(\'{"ready": true}\', flush=True)\nfor _ in sys.stdin: print(\'{"ok": true}\', flush=True)\n')

    class _FakeSpec:
        def __init__(self, args: list[str]) -> None:
            self.cmd = [sys.executable, *args]
            self.env: dict[str, str] = {}
            self.creationflags = 0
            self.preexec_fn = None

    overrides: dict[str, object] = {
        "WORKER": worker,
        "find_pob2_install": lambda: tmp_path,
        "find_luajit_library": lambda _d=None: None,
        "has_luajit_runtime": lambda _d=None: True,
        "build_linux_fs_args": lambda *_a, **_kw: [],
        "sandbox_spawn_spec": lambda _exe, args: _FakeSpec(args),
        "attach_windows_job_object": lambda _pid: None,
        "close_windows_job_object": lambda _h: None,
    }
    for attr, val in overrides.items():
        monkeypatch.setattr(pob_engine_mod, attr, val)


def test_the_end_of_a_worker_is_not_read_as_the_end_of_the_next_one(monkeypatch, tmp_path):
    """It paused every calculation for ten minutes when PoB2 was started again right after it had stopped."""
    _install_echo_worker_stubs(monkeypatch, tmp_path)
    engine = pob_engine_mod.PobEngine()
    assert engine.available() is True
    for _ in range(8):
        engine._ensure_started()
        assert engine._proc is not None
        assert engine._request({"op": "x"}, 10) == {"ok": True}
        engine.shutdown()
        assert engine._proc is None
    assert engine.paused_for_s() == 0
    assert engine.last_error == ""


def test_late_stderr_of_an_old_worker_stays_out_of_the_next_ones_error():
    class OldWorker:
        stderr = ["old trouble\n"]

    engine = pob_engine_mod.PobEngine()
    old_tail = engine._stderr_tail
    engine._stderr_tail = type(old_tail)(maxlen=20)  # a new worker has started
    engine._stderr_reader(OldWorker(), old_tail)
    assert list(old_tail) == ["old trouble"]
    assert list(engine._stderr_tail) == []


def test_installed_pob2_stamp_handles_missing_and_partial_installs(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(pob_engine_mod, "find_pob2_install", lambda: None)
    assert pob_engine_mod.installed_pob2_stamp() == ""

    (tmp_path / "manifest.xml").write_text("<Manifest/>", encoding="utf-8")
    monkeypatch.setattr(pob_engine_mod, "find_pob2_install", lambda: tmp_path)
    parts = pob_engine_mod.installed_pob2_stamp().split("|")
    assert parts[0] == str(tmp_path)
    assert parts[1].isdigit()
    assert parts[2:] == ["", ""]


def test_normalize_optional_dict_list_guards_invalid_and_length():
    assert pob_engine_mod._normalize_optional_dict_list("bad", 1) is None
    assert pob_engine_mod._normalize_optional_dict_list([{"a": 1}], 2) is None
    assert pob_engine_mod._normalize_optional_dict_list([{"a": 1}, "skipped", None], 3) == [{"a": 1}, None, None]


def _stub_engine_item_op(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[pob_engine_mod.PobEngine, list[tuple[str, dict[str, object]]], list[dict[str, object] | None]]:
    engine = pob_engine_mod.PobEngine()
    monkeypatch.setattr(engine, "available", lambda: True)
    calls: list[tuple[str, dict[str, object]]] = []
    responses: list[dict[str, object] | None] = []

    def fake_run(_xml, payload, _timeout, verb):
        calls.append((verb, payload))
        return responses.pop(0) if responses else None

    monkeypatch.setattr(engine, "_run_item_op", fake_run)
    return engine, calls, responses


def test_pob_engine_new_v1_10_supports_runes_and_trade_weights(monkeypatch):
    engine, calls, responses = _stub_engine_item_op(monkeypatch)

    assert engine.try_supports("", 1, [], 1.0) is None
    responses.append(None)
    assert engine.try_supports("<b/>", 1, [[{}]], 1.0) is None
    responses.append({"ok": True, "base": {"DPS": 1}, "results": []})
    assert engine.try_supports("<b/>", 1, [[{}]], 1.0) is None
    responses.append({"ok": True, "base": {"DPS": 1}, "results": [{"DPS": 2}, "skip"]})
    assert engine.try_supports("<b/>", 1, [[{}], [{}]], 1.0) == {"base": {"DPS": 1}, "results": [{"DPS": 2}, None]}

    assert engine.support_conditions("", 1) is None
    responses.append({"ok": True, "supports": [{"index": 1}]})
    assert engine.support_conditions("<b/>", 1) == [{"index": 1}]
    assert engine.rune_slots("") is None
    responses.append({"ok": True, "slots": []})
    assert engine.rune_slots("<b/>") == {"ok": True, "slots": []}

    assert engine.try_runes("<b/>", [], 1.0) is None
    responses.append(None)
    assert engine.try_runes("<b/>", [{"Weapon 1": ["Iron Rune"]}], 1.0) is None
    responses.append({"ok": True, "base": {"DPS": 1}, "results": []})
    assert engine.try_runes("<b/>", [{"Weapon 1": ["Iron Rune"]}], 1.0) is None
    responses.append({"ok": True, "base": {"DPS": 1}, "results": [{"DPS": 5}]})
    assert engine.try_runes("<b/>", [{"Weapon 1": ["Iron Rune"]}], 1.0) == {"base": {"DPS": 1}, "results": [{"DPS": 5}]}

    assert engine.trade_weights("", "Ring 1", []) is None
    responses.append({"ok": True, "mods": []})
    assert engine.trade_weights("<b/>", "Ring 1", [{"stat": "Life"}]) == {"ok": True, "mods": []}
    assert "max_level" not in calls[-1][1]["params"]
    responses.append({"ok": True, "mods": []})
    assert engine.trade_weights("<b/>", "Ring 1", [{"stat": "Life"}], max_level=80) == {"ok": True, "mods": []}
    assert calls[-1][1]["params"]["max_level"] == 80


def test_pob_engine_new_v1_10_tree_barrage_and_item_mods(monkeypatch):
    import time

    engine, _calls, responses = _stub_engine_item_op(monkeypatch)

    assert engine.tree_state("", 3) is None
    responses.append({"ok": True, "nodes": []})
    assert engine.tree_state("<b/>", 3) == {"ok": True, "nodes": []}
    assert engine.try_tree("<b/>", [], 1.0) is None
    responses.append(None)
    assert engine.try_tree("<b/>", [{}], 1.0) is None
    responses.append({"ok": True, "results": [{"Life": 1}, None]})
    assert engine.try_tree("<b/>", [{}, {}], 1.0, weapon_set=1) == [{"Life": 1}, None]
    assert engine.apply_tree("", [], [], []) is None
    responses.append({"ok": True, "restored": True})
    assert engine.apply_tree("<b/>", [], [], []) == {"ok": True, "restored": True}
    assert engine.pick_damage_skill("") is None
    responses.append({"ok": True, "changed": False})
    assert engine.pick_damage_skill("<b/>", prefer="Spark") == {"ok": True, "changed": False}
    assert engine.dps_without_barrage("<b/>") is None
    barrage_xml = '<PathOfBuilding2><Gem skillId="BarragePlayer"/></PathOfBuilding2>'
    responses.append({"ok": True, "dps": 123.4})
    assert engine.dps_without_barrage(barrage_xml) == {"ok": True, "dps": 123.4}
    responses.append({"ok": True, "dps": "bad"})
    assert engine.dps_without_barrage(barrage_xml) is None

    assert engine.item_mods("") is None
    engine._disabled_until = time.monotonic() + 60
    assert engine.item_mods("Rarity: RARE") is None
    engine._disabled_until = 0.0
    killed: list[bool] = []
    monkeypatch.setattr(engine, "_ensure_started", lambda: None)
    monkeypatch.setattr(engine, "_kill", lambda: killed.append(True))
    monkeypatch.setattr(engine, "_request", lambda _p, _t: {"ok": True, "mods": ["+1 Life"]})
    assert engine.item_mods("Rarity: RARE") == {"ok": True, "mods": ["+1 Life"]}
    monkeypatch.setattr(engine, "_request", lambda _p, _t: {"ok": False})
    assert engine.item_mods("Rarity: RARE") is None

    def _boom(_p, _t):
        raise pob_engine_mod.PobEngineError("crashed")

    monkeypatch.setattr(engine, "_request", _boom)
    assert engine.item_mods("Rarity: RARE") is None
    assert killed == [True]


def test_worker_op_call_dispatches_simple_and_unknown_ops():
    from app.pob_engine import worker as pob_worker

    assert pob_worker._worker_op_call({"op": 123}) is None
    assert pob_worker._worker_op_call({"op": "unknown"}) is None
    assert pob_worker._worker_op_call({"op": "without_barrage"}) == ("poa_without_barrage", "")
    assert pob_worker._worker_op_call({"op": "item_mods", "item": "Bow"}) == ("poa_item_mods", "Bow")


@pytest.mark.parametrize(
    ("req", "expected_fn", "expected_payload"),
    [
        ({"op": "damage_skill", "prefer": "Spark"}, "poa_damage_skill", {"prefer": "Spark"}),
        (
            {"op": "try_supports", "group": 2, "variants": [[{}]], "budget_ms": 500},
            "poa_try_supports",
            {"group": 2, "variants": [[{}]], "budget_ms": 500},
        ),
        ({"op": "support_conditions", "group": 1}, "poa_support_conditions", {"group": 1}),
        ({"op": "runes"}, "poa_runes", {}),
        (
            {"op": "runes", "variants": [{"Weapon 1": ["Iron Rune"]}], "budget_ms": 300},
            "poa_runes",
            {"variants": [{"Weapon 1": ["Iron Rune"]}], "budget_ms": 300},
        ),
        ({"op": "trade_weights", "params": {"slot": "Ring 1"}}, "poa_trade_weights", {"slot": "Ring 1"}),
        ({"op": "tree_state", "depth": 3}, "poa_tree_state", {"depth": 3}),
        (
            {"op": "try_tree", "variants": [{}], "budget_ms": 100},
            "poa_try_tree",
            {"variants": [{}], "budget_ms": 100},
        ),
        (
            {"op": "tree_apply", "xml": "<b/>", "add": [], "remove": [], "other_sets": []},
            "poa_tree_apply",
            {"xml": "<b/>", "add": [], "remove": [], "other_sets": []},
        ),
    ],
)
def test_worker_op_call_dispatches_all_structured_and_simple_ops(
    req: dict[str, object],
    expected_fn: str,
    expected_payload: dict[str, object],
):
    import json

    from app.pob_engine import worker as pob_worker

    dispatched = pob_worker._worker_op_call(req)
    assert dispatched is not None
    assert dispatched[0] == expected_fn
    assert json.loads(dispatched[1]) == expected_payload

