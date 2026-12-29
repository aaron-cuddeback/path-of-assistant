"""Overlay compare: why character DPS is missing, translation notes, de-duplication and hardening."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app.item_compare import CHARACTER_UNAVAILABLE_MESSAGES, character_unavailable
from tests.test_overlay import SAMPLE_BOW_NEW, _mock_loaded_build

TURKISH_RAW = SAMPLE_BOW_NEW.replace("Item Class:", "Eşya Sınıfı:", 1)


@pytest.fixture(autouse=True)
def _fresh_translation_state(monkeypatch, tmp_path):
    main_mod._translations_in_flight.clear()
    main_mod._translation_failures.clear()
    monkeypatch.setattr(main_mod.overlay_hub, "record_comparison", lambda *a, **k: None)
    from app import pob_parser as _pp

    monkeypatch.setattr(_pp, "BUILD_XML_CACHE_DIR", tmp_path)
    yield
    main_mod._translations_in_flight.clear()
    main_mod._translation_failures.clear()


def _use_build(monkeypatch, build: dict | None) -> None:
    session = {"id": "s1", "loaded_build": build} if build is not None else {"id": "s1", "loaded_build": None}
    monkeypatch.setattr(main_mod, "_resolve_active_overlay_session", lambda _sid: session)


def _build_with_snapshot(tmp_path: Path) -> dict:
    build = _mock_loaded_build()
    xml_file = tmp_path / "build.xml"
    xml_file.write_text("<PathOfBuilding2/>", encoding="utf-8")
    build["pob_xml_path"] = str(xml_file)
    return build


def _compare(raw: str = SAMPLE_BOW_NEW, **extra) -> dict:
    r = TestClient(main_mod.app).post("/api/overlay/compare-item", json={"raw_text": raw, **extra})
    assert r.status_code == 200
    return r.json()["comparison"]


# -- item 6: a reason whenever there is no PoB2 character result ---------------------------------
def test_session_without_snapshot_says_so(monkeypatch):
    _use_build(monkeypatch, _mock_loaded_build())  # a PoB2 build, but no pob_xml_path / local_file
    comparison = _compare()
    assert "character" not in comparison["deltas"]
    assert comparison["character_unavailable"] == {
        "code": "no_pob2_snapshot",
        "message": (
            "This session has no PoB2 snapshot. Import the build from PoB2 again or press Refresh PoB2 "
            "to see character DPS."
        ),
    }
    assert comparison["deltas"]["dps"]["pct"] > 0  # the weapon comparison itself is unchanged


def test_mobalytics_build_and_missing_build_have_their_own_reasons(monkeypatch):
    moba = _mock_loaded_build()
    moba.pop("pob_stats")
    moba.pop("pob_config")  # a Mobalytics build carries neither (see mobalytics_parser)
    moba["url"] = "https://mobalytics.gg/poe-2/builds/lightning-arrow"
    _use_build(monkeypatch, moba)
    assert _compare()["character_unavailable"]["code"] == "not_pob2_build"
    _use_build(monkeypatch, None)
    assert _compare()["character_unavailable"]["code"] == "no_build"


def test_missing_pob2_install_and_paused_engine(monkeypatch, tmp_path: Path):
    _use_build(monkeypatch, _build_with_snapshot(tmp_path))
    monkeypatch.setattr(main_mod.pob_engine, "available", lambda: False)
    monkeypatch.setattr(main_mod.pob_engine, "unavailable_reason", lambda: {"code": "pob2_not_installed"})
    assert _compare()["character_unavailable"] == {
        "code": "pob2_not_installed",
        "message": CHARACTER_UNAVAILABLE_MESSAGES["pob2_not_installed"],
    }
    monkeypatch.setattr(
        main_mod.pob_engine,
        "unavailable_reason",
        lambda: {"code": "engine_paused", "retry_in_s": 445, "error": "PoB2 worker exited: boom"},
    )
    reason = _compare()["character_unavailable"]
    assert reason["code"] == "engine_paused" and reason["retry_in_s"] == 445
    assert reason["message"] == "The PoB2 engine is paused for about 8 more minutes after repeated failures."
    assert reason["detail"] == "PoB2 worker exited: boom"


def test_item_pob2_cannot_read_and_build_it_cannot_load(monkeypatch, tmp_path: Path):
    _use_build(monkeypatch, _build_with_snapshot(tmp_path))
    monkeypatch.setattr(main_mod.pob_engine, "compare_item", lambda xml, text: None)
    monkeypatch.setattr(main_mod.pob_engine, "paused_for_s", lambda: 0.0)
    monkeypatch.setattr(main_mod.pob_engine, "last_error_kind", "item")
    monkeypatch.setattr(main_mod.pob_engine, "last_error", "PoB2 could not read this item.")
    assert _compare()["character_unavailable"] == {
        "code": "pob2_item_unreadable",
        "message": "PoB2 could not read this item.",
    }
    monkeypatch.setattr(main_mod.pob_engine, "last_error_kind", "build")
    monkeypatch.setattr(main_mod.pob_engine, "last_error", "PoB2 could not calculate this build.")
    reason = _compare()["character_unavailable"]
    assert reason["code"] == "pob2_build_unreadable" and "calculate this build" in reason["detail"]
    # Two failures in a row paused the engine while this compare ran
    monkeypatch.setattr(main_mod.pob_engine, "paused_for_s", lambda: 600.0)
    assert _compare()["character_unavailable"]["code"] == "engine_paused"


def test_reason_helper_formats_minutes_and_drops_a_repeated_detail():
    assert character_unavailable("engine_paused", retry_in_s=30)["message"].startswith(
        "The PoB2 engine is paused for about 1 more minute after"
    )
    assert "detail" not in character_unavailable("pob2_item_unreadable", detail="PoB2 could not read this item.")
    assert character_unavailable("translation_failed", detail="numbers changed")["detail"] == "numbers changed"


# -- items 2 and 9: translation source and base-type note reach the card ---------------------------
def test_translation_source_and_base_note_are_in_the_response(monkeypatch, tmp_path: Path):
    _use_build(monkeypatch, _build_with_snapshot(tmp_path))
    note = "Base type changed from 'Rider Bow' to 'Adherent Bow' to match the damage the item shows."
    monkeypatch.setattr(
        main_mod,
        "translate_item_offline",
        lambda text: {"ok": True, "text": SAMPLE_BOW_NEW, "source": "game data", "note": note},
    )
    calc = {
        "ok": True,
        "dps_stat": "CombinedDPS",
        "base": {"CombinedDPS": 100.0},
        "slots": [{"slot": "Weapon 1", "stats": {"CombinedDPS": 120.0}}],
    }
    monkeypatch.setattr(main_mod.pob_engine, "compare_item", lambda xml, text: calc)
    comparison = _compare(TURKISH_RAW)
    assert comparison["translation"] == {"source": "game_data", "cached": False, "note": note}
    assert comparison["deltas"]["character"]["translated"] is True
    assert "character_unavailable" not in comparison
    # An English copy is not a translation
    assert "translation" not in _compare(SAMPLE_BOW_NEW)


def test_cli_is_not_started_for_a_failure_it_cannot_fix(monkeypatch, tmp_path: Path):
    _use_build(monkeypatch, _build_with_snapshot(tmp_path))
    monkeypatch.setattr(
        main_mod,
        "translate_item_offline",
        lambda text: {
            "ok": False,
            "unknown": [],
            "error": "the base type 'Dualstring Bow' does not match the damage the item shows",
            "cli_can_help": False,
        },
    )
    monkeypatch.setattr(main_mod.asyncio, "create_task", lambda coro: pytest.fail("no CLI translation expected"))
    comparison = _compare(TURKISH_RAW)
    assert "character_pending" not in comparison
    reason = comparison["character_unavailable"]
    assert reason["code"] == "translation_failed" and "does not match the damage" in reason["detail"]


def test_pending_translation_reports_its_real_time_limit(monkeypatch, tmp_path: Path):
    _use_build(monkeypatch, _build_with_snapshot(tmp_path))
    monkeypatch.setattr(
        main_mod, "translate_item_offline", lambda text: {"ok": False, "unknown": ["x"], "error": "1 line", "cli_can_help": True}
    )
    scheduled: list = []

    def fake_create_task(coro):
        scheduled.append(coro)
        coro.close()
        return type("T", (), {"add_done_callback": lambda self, cb: None})()

    monkeypatch.setattr(main_mod.asyncio, "create_task", fake_create_task)
    comparison = _compare(TURKISH_RAW)
    assert comparison["character_pending"] is True
    assert comparison["character_pending_timeout_s"] == main_mod.TRANSLATE_TIMEOUT_S * 2 + 15
    assert "character_unavailable" not in comparison and len(scheduled) == 1

    # The same item failed a moment ago: say so at once instead of starting the CLI again
    main_mod._translation_failures[main_mod._translation_key(TURKISH_RAW)] = (
        main_mod.time.monotonic() + 60,
        "The AI CLI did not answer the translation request.",
    )
    again = _compare(TURKISH_RAW)
    assert "character_pending" not in again and len(scheduled) == 1
    assert again["character_unavailable"]["code"] == "translation_failed"
    assert "did not answer" in again["character_unavailable"]["detail"]


# -- item 10b: one CLI translation per item, failures cached briefly -------------------------------
def test_concurrent_translations_of_one_item_share_a_single_cli_call(monkeypatch):
    calls: list[str] = []

    async def slow_translate(text):
        calls.append(text)
        await asyncio.sleep(0.05)
        return {"ok": True, "text": SAMPLE_BOW_NEW, "cached": False, "source": "ai cli"}

    monkeypatch.setattr(main_mod, "translate_item_to_english", slow_translate)

    async def run():
        return await asyncio.gather(
            main_mod._translate_item_shared(TURKISH_RAW),
            main_mod._translate_item_shared(TURKISH_RAW),
            main_mod._translate_item_shared(TURKISH_RAW + "\n"),
            main_mod._translate_item_shared("Eşya Sınıfı: Yüzük\nbaşka"),
        )

    results = asyncio.run(run())
    assert all(r["ok"] for r in results)
    assert len(calls) == 2  # one per distinct item
    assert main_mod._translations_in_flight == {}


def test_failed_translation_is_not_retried_until_the_cache_expires(monkeypatch):
    calls: list[str] = []

    async def failing_translate(text):
        calls.append(text)
        return {"ok": False, "error": "The AI CLI did not answer the translation request."}

    monkeypatch.setattr(main_mod, "translate_item_to_english", failing_translate)
    first = asyncio.run(main_mod._translate_item_shared(TURKISH_RAW))
    second = asyncio.run(main_mod._translate_item_shared(TURKISH_RAW))
    assert first["ok"] is False and second == {"ok": False, "error": first["error"]}
    assert len(calls) == 1
    key = main_mod._translation_key(TURKISH_RAW)
    main_mod._translation_failures[key] = (main_mod.time.monotonic() - 1, "old")
    asyncio.run(main_mod._translate_item_shared(TURKISH_RAW))
    assert len(calls) == 2

    async def crashing_translate(text):
        raise RuntimeError("cli exploded")

    monkeypatch.setattr(main_mod, "translate_item_to_english", crashing_translate)
    crashed = asyncio.run(main_mod._translate_item_shared("Eşya Sınıfı: Kemer\nx"))
    assert crashed["ok"] is False


def test_background_update_is_dropped_when_the_item_was_compared_again(monkeypatch):
    from app.overlay_state import OverlayHub

    async def translate(_text):
        return {"ok": False, "error": "nope"}

    hub = OverlayHub(prefs_path=Path("/nonexistent/overlay_prefs.json"))
    hub.record_comparison(TURKISH_RAW, {"matched_slot": "belt"})
    active_stamp = hub.latest_comparison_at
    queue = hub.subscribe()

    monkeypatch.setattr(main_mod, "translate_item_to_english", translate)
    monkeypatch.setattr(main_mod, "overlay_hub", hub)
    req = main_mod.OverlayCompareRequest(raw_text=TURKISH_RAW)

    asyncio.run(main_mod._overlay_translated_character_dps(req, _mock_loaded_build(), "<x/>", TURKISH_RAW, active_stamp - 50.0))
    assert queue.empty()  # a newer compare of the same item owns the card now
    assert hub.latest_comparison.get("character_unavailable") is None

    asyncio.run(main_mod._overlay_translated_character_dps(req, _mock_loaded_build(), "<x/>", TURKISH_RAW, active_stamp))
    event = queue.get_nowait()
    assert event["type"] == "item_compared"
    assert event["payload"]["update"] is True
    assert hub.latest_comparison["character_unavailable"]["code"] == "translation_failed"


# -- item 12: body-less POSTs and the Client.txt path ---------------------------------------------
def test_bodyless_overlay_posts_refuse_other_web_origins(monkeypatch):
    monkeypatch.setattr(main_mod.overlay_hub, "clear_comparison", lambda: {})
    client = TestClient(main_mod.app)
    url = "/api/overlay/clear-comparison"
    assert client.post(url).status_code == 200  # the overlay process and scripts send no Origin
    assert client.post(url, headers={"Origin": "http://testserver"}).status_code == 200  # the app's own page
    cross_port = main_mod.settings.cors_origin_list[0]
    assert client.post(url, headers={"Origin": cross_port}).status_code == 403  # cross-port refused by http_guard
    for origin in ("https://evil.example", "null", "http://testserver.evil.example"):
        assert client.post(url, headers={"Origin": origin}).status_code == 403
    # The launcher is guarded the same way and nothing is started
    monkeypatch.setattr(main_mod.subprocess, "Popen", lambda *a, **k: pytest.fail("must not launch"))
    assert client.post("/api/overlay/launch", headers={"Origin": "https://evil.example"}).status_code == 403


def test_client_txt_path_must_be_an_existing_client_txt(monkeypatch, tmp_path: Path):
    from app.overlay_state import overlay_hub, validate_client_txt_path

    log = tmp_path / "logs" / "Client.txt"
    log.parent.mkdir()
    log.write_text("", encoding="utf-8")
    secret = tmp_path / "secrets.txt"
    secret.write_text("x", encoding="utf-8")

    assert validate_client_txt_path(f'  "{log}" ') == str(log)
    assert validate_client_txt_path("") == ""
    for bad in (str(secret), str(tmp_path / "missing" / "Client.txt"), str(tmp_path)):
        with pytest.raises(ValueError):
            validate_client_txt_path(bad)

    seen: list[str] = []

    class _Log:
        state = type("S", (), {"to_dict": lambda self: {"found": True}})()

        def set_path(self, path: str) -> dict:
            seen.append(path)
            return {"found": True}

    monkeypatch.setattr(overlay_hub, "client_log", _Log())
    monkeypatch.setattr(overlay_hub, "prefs_path", tmp_path / "overlay_prefs.json")
    client = TestClient(main_mod.app)
    assert client.post("/api/overlay/config", json={"client_txt_path": str(secret)}).status_code == 400
    assert seen == []
    assert client.post("/api/overlay/config", json={"client_txt_path": str(log)}).status_code == 200
    assert seen == [str(log)]


# -- item 11: the automatic watcher reads the clipboard only for a copy made in the game ----------
def test_clipboard_is_read_only_while_the_game_is_in_front():
    import overlay_app as oa

    assert oa._clipboard_read_allowed("Path of Exile 2", "PathOfExileSteam.exe")
    assert oa._clipboard_read_allowed("Path of Exile 2", "PathOfExile_x64.exe")
    assert oa._clipboard_read_allowed("Path of Exile 2", "")
    assert not oa._clipboard_read_allowed("Path of Exile 2 Trade - Google Chrome", "chrome.exe")
    assert not oa._clipboard_read_allowed("KeePass", "KeePass.exe")
    assert not oa._clipboard_read_allowed("Path of Assistant Overlay", "pythonw.exe")  # not even the overlay
    assert not oa._clipboard_read_allowed("", "")


def test_clipboard_compare_is_queued_instead_of_posted_on_the_poll_thread(monkeypatch):
    import overlay_app as oa

    controller = oa.OverlayController.__new__(oa.OverlayController)
    import queue
    import threading

    controller._clip_compare_queue = queue.Queue()
    controller._stop_event = threading.Event()
    controller.base_url = "http://127.0.0.1:1"
    controller._mode = "drawer"
    posted: list[str] = []

    def fake_post(url, payload, timeout=5.0):
        posted.append(payload["raw_text"])
        controller._stop_event.set()
        return {"ok": True}

    monkeypatch.setattr(oa, "_http_post_json", fake_post)
    controller._clip_compare_queue.put("old item")
    controller._clip_compare_queue.put("new item")
    controller._clipboard_compare_loop()
    assert posted == ["new item"]  # only the latest copy is compared
