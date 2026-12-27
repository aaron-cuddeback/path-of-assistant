"""Direct unit coverage for extracted _main_overlay helpers and orchestrators."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Coroutine
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app._main_overlay as ov
from app._main_types import JsonDict, LocalChangeRefused

ENGLISH_RING = "Item Class: Rings\nRarity: Rare\nDoom Band\nGold Ring\n--------\n+10 to maximum Life\n"
NON_ENGLISH_RING = "Eşya Sınıfı: Yüzükler\nNadirlik: Nadir\nKaranlık Yüzük\nAltın Yüzük\n--------\n+10 Can\n"


class _FakeHub:
    def __init__(self) -> None:
        self.latest_comparison: JsonDict | None = None
        self.latest_comparison_raw: str = ""
        self.latest_comparison_at: float | None = None
        self.latest_comparison_meta: JsonDict = {}
        self.recorded: list[tuple[str, JsonDict, dict[str, object]]] = []
        self.published: list[tuple[str, JsonDict]] = []

    def record_comparison(
        self,
        raw_text: str,
        comparison: JsonDict,
        source: str = "clipboard",
        update: bool = False,
        meta: JsonDict | None = None,
    ) -> object:
        self.latest_comparison_raw = raw_text
        self.latest_comparison = comparison
        if meta:
            self.latest_comparison_meta = {**self.latest_comparison_meta, **meta}
        self.recorded.append((raw_text, comparison, {"source": source, "update": update, "meta": meta}))
        return comparison

    def publish(self, event_type: str, payload: JsonDict) -> object:
        self.published.append((event_type, payload))
        return payload


class _FakeEngine:
    def __init__(self, *, avail: bool = True, paused: float = 0.0, kind: str = "", last_error: str = "") -> None:
        self._avail = avail
        self._paused = paused
        self.last_error_kind = kind
        self.last_error = last_error
        self.compare_result: object = None
        self.equip_result: object = None

    def available(self) -> bool:
        return self._avail

    def paused_for_s(self) -> float:
        return self._paused

    def compare_item(self, build_xml: str, item_text: str) -> object:
        return self.compare_result

    def equip_item(self, build_xml: str, item_text: str, slot: str) -> object:
        return self.equip_result


class _FakeStore:
    def __init__(self, sessions: dict[str, JsonDict] | None = None) -> None:
        self.sessions: dict[str, JsonDict] = dict(sessions or {})
        self.updated: list[tuple[str, dict[str, object]]] = []
        self.guide: dict[str, object] | None = None
        self.squire: dict[str, object] | None = None

    def get_session(self, session_id: str, include_messages: bool = False, include_build: bool = False) -> dict[str, object] | None:
        return self.sessions.get(session_id)

    def update_session(
        self,
        session_id: str,
        title: str | None = None,
        character_memory: JsonDict | None = None,
        env_key: str | None = None,
        env_title: str | None = None,
        loaded_build: JsonDict | None = None,
    ) -> dict[str, object] | None:
        kwargs: JsonDict = {
            k: v
            for k, v in (
                ("title", title),
                ("character_memory", character_memory),
                ("env_key", env_key),
                ("env_title", env_title),
                ("loaded_build", loaded_build),
            )
            if v is not None
        }
        self.updated.append((session_id, kwargs))
        sess = self.sessions.get(session_id)
        if sess is not None:
            sess.update(kwargs)
        return sess

    def get_guide(self, session: dict[str, object]) -> dict[str, object] | None:
        return self.guide

    def get_squire_gear(self, session: dict[str, object]) -> dict[str, object] | None:
        return self.squire


class _FakeReq:
    def __init__(
        self,
        raw_text: str = ENGLISH_RING,
        session_id: str | None = "s1",
        slot_override: str | None = None,
        source: str = "clipboard",
        without_build: bool = False,
    ) -> None:
        self.raw_text = raw_text
        self.session_id = session_id
        self.slot_override = slot_override
        self.source = source
        self.without_build = without_build


def _make_ctx(
    *,
    hub: _FakeHub | None = None,
    engine: _FakeEngine | None = None,
    store: _FakeStore | None = None,
    build_xml: str | None = "<PathOfBuilding2/>",
    translate_res: JsonDict | None = None,
    translate_shared_res: JsonDict | None = None,
    rebuilt: JsonDict | None = None,
    base_path: str | None = "/tmp/base.xml",
    timeout_s: float = 10.0,
) -> ov.OverlayCtx:
    real_hub = hub or _FakeHub()
    real_engine = engine or _FakeEngine()
    real_store = store or _FakeStore({"s1": {"id": "s1", "loaded_build": {"url": "pob2-local://x", "variants": [{"items": [], "swap_items": []}]}}})
    bg: set[asyncio.Task[None]] = set()
    in_flight: dict[str, asyncio.Future[JsonDict]] = {}
    failures: dict[str, tuple[float, str]] = {}

    async def _translate(raw: str) -> JsonDict:
        return translate_res or {"ok": True, "text": ENGLISH_RING, "source": "game data"}

    async def _translate_shared(raw: str) -> JsonDict:
        return translate_shared_res or {"ok": True, "text": ENGLISH_RING, "source": "ai"}

    async def _rebuild(xml: str, prev: JsonDict) -> JsonDict:
        return rebuilt if rebuilt is not None else {"url": "pob2-local://x", "pob_xml_path": "/tmp/new.xml", "variants": [{"items": [], "swap_items": []}]}

    async def _add_value(comp: JsonDict, txt: str | None) -> None:
        if txt:
            comp["item_value"] = {"grade": "good"}

    async def _dps(*args: object) -> None:
        return None

    async def _refresh(sid: str, build: JsonDict, xml: str | None, applied: JsonDict | None) -> JsonDict | None:
        return {"matched_slot": "leftRing", "applied": applied}

    def _create_task(coro: Coroutine[object, object, None]) -> asyncio.Task[None]:
        return asyncio.ensure_future(coro)

    return ov.OverlayCtx(
        hub=real_hub,
        engine=real_engine,
        store=real_store,
        read_xml=lambda _b: build_xml,
        resolve_session=lambda sid: real_store.get_session(sid or "s1"),
        translate_fn=_translate,
        create_task=_create_task,
        cache_xml=lambda _xml: base_path,
        rebuild_xml=_rebuild,
        add_item_value=_add_value,
        memory_fn=lambda _b: {"equipped_items": []},
        bg_tasks=bg,
        in_flight=in_flight,
        failures=failures,
        key_fn=lambda s: f"k:{s.strip()}",
        failure_ttl_s=60.0,
        timeout_s=timeout_s,
        lock=asyncio.Lock(),
        english_text_fn=lambda s: s if "Item Class" in s else None,
        recent_failure_fn=lambda s: failures.get(f"k:{s.strip()}", (0.0, ""))[1] or None,
        translate_shared_fn=_translate_shared,
        dps_fn=_dps,
        refresh_card_fn=_refresh,
        offline_fn=lambda _s: {"ok": False},
    )


def test_translation_failure_pruning_and_info() -> None:
    failures: dict[str, tuple[float, str]] = {"old": (5.0, "boom"), "new": (20.0, "wait")}
    ov.prune_translation_failures(failures, 10.0)
    assert list(failures) == ["new"]
    ov.prune_and_store_translation_failure(failures, "ok_k", now=10.0, ttl_s=30.0, result={"ok": True})
    assert "ok_k" not in failures
    ov.prune_and_store_translation_failure(failures, "bad_k", now=10.0, ttl_s=30.0, result={"ok": False, "error": "err"})
    assert failures["bad_k"] == (40.0, "err")
    assert ov.translation_info({"source": "game data", "cached": True, "note": "n"}) == {
        "source": "game_data", "cached": True, "note": "n",
    }
    assert ov.translation_info({"source": "cli", "cached": False}) == {"source": "ai_cli", "cached": False}


def test_annotate_comparison_and_engine_reasons() -> None:
    comp: JsonDict = {"deltas": {"character": {"dps": 1}}}
    ov.annotate_comparison(comp, {"code": "no_build"}, {"source": "ai_cli"})
    assert comp["translation"] == {"source": "ai_cli"}
    assert comp["deltas"]["character"]["translated"] is True
    assert "character_unavailable" not in comp

    empty: JsonDict = {}
    ov.annotate_comparison(empty, {"code": "no_build"}, None)
    assert empty["character_unavailable"] == {"code": "no_build"}

    assert ov.engine_paused_seconds(SimpleNamespace()) == 0.0
    assert ov.engine_failure_reason(_FakeEngine(paused=3.5, last_error="wait"))["code"] == "engine_paused"
    assert ov.engine_failure_reason(_FakeEngine(kind="not_installed"))["code"] == "pob2_not_installed"
    assert ov.engine_failure_reason(_FakeEngine(kind="build", last_error="bad"))["code"] == "pob2_build_unreadable"
    assert ov.engine_failure_reason(_FakeEngine(kind="item", last_error="bad"))["code"] == "pob2_item_unreadable"


def test_slots_and_display_name_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ov.resolve_equip_slot("leftRing") == ("leftRing", "Ring 1")
    with pytest.raises(LocalChangeRefused):
        ov.resolve_equip_slot("nonexistent")

    monkeypatch.setattr(ov, "parse_single_item", lambda _t: {"name": ""})
    assert ov.player_item_name(ENGLISH_RING) is None
    monkeypatch.setattr(ov, "parse_single_item", lambda _t: {"name": "Doom Band"})
    assert ov.player_item_name(ENGLISH_RING) is None
    monkeypatch.setattr(ov, "parse_single_item", lambda _t: {"name": "Karanlık Yüzük"})
    assert ov.player_item_name(NON_ENGLISH_RING) == "Karanlık Yüzük"

    no_names: JsonDict = {"variants": []}
    assert ov.with_pob_item_names(no_names) == no_names
    ov.apply_item_display_names(no_names, previous={}, slot="leftRing", player_name="Karanlık Yüzük")
    assert "local_item_names" not in no_names

    build: JsonDict = {
        "variants": [{"items": [{"slot": "leftRing", "name": "Ascii Ring"}, {"slot": "helmet", "name": "OldHelm"}], "swap_items": [{"slot": "rightRing", "name": "Keep"}]}],
        "local_item_names": {"helmet": {"name": "TrHelm", "pob_name": "OldHelm"}},
    }
    ov.apply_item_display_names(build, previous=build["local_item_names"], slot="leftRing", player_name="Yeni Yüzük")
    assert build["variants"][0]["items"][0]["name"] == "Yeni Yüzük"
    assert build["variants"][0]["items"][1]["name"] == "TrHelm"
    restored = ov.with_pob_item_names(build)
    assert restored["variants"][0]["items"][0]["name"] == "Ascii Ring"


def test_equip_checks_and_responses(tmp_path: Path) -> None:
    target = ov.make_equip_target("s1", ENGLISH_RING, "leftRing")
    ov.check_not_already_equipped({}, ENGLISH_RING, target)
    ov.check_not_already_equipped({"session_id": "s2", "applied": {"slot": "leftRing"}}, ENGLISH_RING, target)
    with pytest.raises(LocalChangeRefused) as exc:
        ov.check_not_already_equipped({"session_id": "s1", "applied": {"slot": "leftRing"}}, ENGLISH_RING, target)
    assert exc.value.code == "already_equipped"

    with pytest.raises(LocalChangeRefused) as exc_eng:
        ov.refuse_unavailable_engine(_FakeEngine(kind="not_installed"))
    assert exc_eng.value.code == "pob2_not_installed"
    with pytest.raises(LocalChangeRefused):
        ov.refuse_unavailable_engine(_FakeEngine(paused=2.0))
    with pytest.raises(LocalChangeRefused) as exc_pob:
        ov.refuse_missing_build_xml({"url": "pob2-local://a"})
    assert exc_pob.value.code == "no_pob2_snapshot"
    with pytest.raises(LocalChangeRefused) as exc_not:
        ov.refuse_missing_build_xml({"url": "https://mobalytics.gg/x"})
    assert exc_not.value.code == "not_pob2_build"

    change = ov.build_equip_change(target, player_name="Yeni", result={"replaced": "Old"}, old_names={"leftRing": {"name": "Prev"}}, build_slot="leftRing")
    assert change["replaced"] == "Prev"
    change2 = ov.build_equip_change(target, player_name=None, result={"item": "Ring", "replaced": "Old"}, old_names={}, build_slot="leftRing")
    assert change2["replaced"] == "Old"
    resp = ov.build_equip_response("s1", ov.EquipResultData(change, {"dps_stat": "DPS"}, None, {"local_changes": [change]}))
    assert resp["ok"] is True and "replacing Prev" in resp["message"]

    base = tmp_path / "base.xml"
    base.write_text("<xml/>", encoding="utf-8")
    assert ov.read_undo_base_xml({}) == ""
    assert ov.read_undo_base_xml({"local_changes_base_xml_path": str(tmp_path / "missing.xml")}) == ""
    assert ov.read_undo_base_xml({"local_changes_base_xml_path": str(base)}) == "<xml/>"
    assert ov.build_undo_response("s1", undone=2, comparison=None, restored={})["undone"] == 2


def test_last_compared_equip_target(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ov.time, "time", lambda: 1000.0)
    with pytest.raises(LocalChangeRefused):
        ov.last_compared_equip_target("s1", None, comparison=None, raw="", meta={})
    with pytest.raises(LocalChangeRefused) as e_sess:
        ov.last_compared_equip_target("s1", None, comparison={"deltas": {"character": {"dps": 1}}}, raw=ENGLISH_RING, meta={"session_id": "s2", "compared_at": 999.0})
    assert e_sess.value.code == "different_session"
    with pytest.raises(LocalChangeRefused) as e_old:
        ov.last_compared_equip_target("s1", None, comparison={"deltas": {"character": {"dps": 1}}}, raw=ENGLISH_RING, meta={"session_id": "s1", "compared_at": 0.0})
    assert e_old.value.code == "comparison_too_old"
    with pytest.raises(LocalChangeRefused) as e_app:
        ov.last_compared_equip_target("s1", None, comparison={"deltas": {"character": {"dps": 1}}}, raw=ENGLISH_RING, meta={"session_id": "s1", "compared_at": 999.0, "applied": {"item": "X"}})
    assert e_app.value.code == "already_equipped"
    with pytest.raises(LocalChangeRefused) as e_nochar:
        ov.last_compared_equip_target("s1", None, comparison={"character_pending": True}, raw=ENGLISH_RING, meta={"session_id": "s1", "compared_at": 999.0})
    assert e_nochar.value.code == "no_character_result"
    comp: JsonDict = {"deltas": {"character": {"dps": 1}}, "matched_slot": "leftRing", "available_slots": [{"slot": "leftRing", "label": "Ring 1"}, {"slot": "rightRing", "label": "Ring 2"}]}
    meta: JsonDict = {"session_id": "s1", "compared_at": 999.0}
    with pytest.raises(LocalChangeRefused) as e_req:
        ov.last_compared_equip_target("s1", None, comparison=comp, raw=ENGLISH_RING, meta=meta)
    assert e_req.value.code == "slot_required"
    assert ov.last_compared_equip_target("s1", "rightRing", comparison=comp, raw=ENGLISH_RING, meta=meta) == (ENGLISH_RING, "rightRing")
    with pytest.raises(LocalChangeRefused) as e_bad:
        ov.last_compared_equip_target("s1", "helmet", comparison=comp, raw=ENGLISH_RING, meta=meta)
    assert e_bad.value.code == "slot_not_available"
    assert ov.last_compared_equip_target("s1", None, comparison={**comp, "available_slots": []}, raw=ENGLISH_RING, meta={**meta, "slot_fixed": True}) == (ENGLISH_RING, "leftRing")
    with pytest.raises(LocalChangeRefused):
        ov.last_compared_equip_target("s1", None, comparison={"deltas": {"character": {"dps": 1}}, "matched_slot": ""}, raw=ENGLISH_RING, meta=meta)


def test_windows_settings_and_urls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "overlay_settings.json"
    assert ov.read_drawer_key_label(cfg) == '"'
    cfg.write_text('{"hotkey": {"label": " F7 "}}', encoding="utf-8")
    assert ov.read_drawer_key_label(cfg) == "F7"

    monkeypatch.setattr(sys, "platform", "linux")
    assert ov.find_overlay_hwnd() == 0
    monkeypatch.setattr(ov.ctypes, "WinDLL", None, raising=False)
    ov.show_overlay_window_noactivate(12)
    monkeypatch.setattr(sys, "platform", "win32")
    assert ov.find_overlay_hwnd() == 0

    calls: list[object] = []

    class _WinFn:
        def __init__(self, ret: object) -> None:
            self.ret = ret
            self.argtypes: object = None
            self.restype: object = None

        def __call__(self, *args: object) -> object:
            calls.append(args)
            return self.ret

    class _User32:
        FindWindowW = _WinFn(42)
        ShowWindow = _WinFn(None)

    monkeypatch.setattr(ov.ctypes, "WinDLL", lambda _name: _User32(), raising=False)
    assert ov.find_overlay_hwnd() == 42
    ov.show_overlay_window_noactivate(42)
    assert (42, 4) in calls

    monkeypatch.setattr(ov.ctypes, "WinDLL", lambda _name: (_ for _ in ()).throw(OSError("boom")), raising=False)
    assert ov.find_overlay_hwnd() == 0
    ov.show_overlay_window_noactivate(42)

    assert ov.resolve_overlay_executable(tmp_path) == sys.executable
    py = tmp_path / ".venv" / "Scripts" / "python.exe"
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    assert ov.resolve_overlay_executable(tmp_path) == str(py)
    pyw = py.with_name("pythonw.exe")
    pyw.write_text("", encoding="utf-8")
    assert ov.resolve_overlay_executable(tmp_path) == str(pyw)

    assert ov.read_overlay_port_args(tmp_path) == []
    port_file = tmp_path / "data" / "server_port.txt"
    port_file.parent.mkdir()
    port_file.write_text("8001\n", encoding="utf-8")
    assert ov.read_overlay_port_args(tmp_path) == ["--port", "8001"]
    port_file.write_text("99999", encoding="utf-8")
    assert ov.read_overlay_port_args(tmp_path) == []

    assert ov.is_safe_trade_url("https://www.pathofexile.com/trade2/search/poe2")
    assert not ov.is_safe_trade_url("http://www.pathofexile.com/trade2/search")
    assert not ov.is_safe_trade_url("https://evil.example/trade2/search")


def test_compare_context_and_text_state_helpers() -> None:
    assert ov.prepare_comparison_context(None, engine=_FakeEngine(), available=True)[1]["code"] == "no_build"
    assert ov.prepare_comparison_context({"url": "x"}, engine=_FakeEngine(), available=False)[1] is not None
    assert ov.prepare_comparison_context({"url": "pob2-local://x"}, engine=_FakeEngine(), available=True, read_xml=lambda _b: None)[1] is not None
    assert ov.prepare_comparison_context({"url": "pob2-local://x"}, engine=_FakeEngine(), available=True, read_xml=lambda _b: "<x/>") == ("<x/>", None)
    assert ov.chat_api_base_url(("127.0.0.1", 8000)) == "http://127.0.0.1:8000"
    assert ov.chat_api_base_url(None) is None
    assert ov.chat_guide_build({"level": 50}, {"name": "Arc"}) == {"level": 50, "name": "Arc"}
    st_en = ov.resolve_compare_text(ENGLISH_RING, None, is_english=True, offline={}, recent_failure=None)
    assert st_en.pob_text == ENGLISH_RING and not st_en.pending
    st_tr = ov.resolve_compare_text(NON_ENGLISH_RING, {"ok": True, "text": ENGLISH_RING, "source": "game data"}, is_english=False, offline={}, recent_failure=None)
    assert st_tr.pob_text == ENGLISH_RING and st_tr.translation is not None
    assert not ov.resolve_compare_text(NON_ENGLISH_RING, None, is_english=False, offline={"ok": False, "cli_can_help": False, "error": "x"}, recent_failure=None).pending
    assert not ov.resolve_compare_text(NON_ENGLISH_RING, None, is_english=False, offline={"ok": False}, recent_failure="recent").pending
    assert ov.resolve_compare_text(NON_ENGLISH_RING, None, is_english=False, offline={"ok": False}, recent_failure=None).pending


def test_compare_meta_and_local_change_guards() -> None:
    comp: JsonDict = {"matched_slot": "leftRing"}
    assert not ov.mark_pending_state(comp, pending=True, publish=False, timeout_s=30)
    assert comp["character_unavailable"]["code"] == "translation_failed"
    assert ov.mark_pending_state(comp, pending=True, publish=True, timeout_s=30)
    assert comp["character_pending"] is True and comp["character_pending_timeout_s"] == 30
    assert ov.compare_meta("s1", pob_text="t", pob_calc={"dps": 1}, slot_override="leftRing", comparison=comp)["slot_fixed"] is True
    assert ov.comparison_is_stale("a", 1.0, "b", 1.0) is True
    assert ov.comparison_is_stale("a", 2.0, "a", 1.0) is True
    assert ov.comparison_is_stale("a", 2.0, "a", 2.0) is False
    assert ov.cached_pob_text_for_equip({"pob_text": "eng"}, "raw", "raw") == "eng"
    assert ov.cached_pob_text_for_equip({"pob_text": "eng"}, "other", "raw") is None
    with pytest.raises(LocalChangeRefused):
        ov.check_equip_session(None, {}, "", ov.make_equip_target("s1", ENGLISH_RING, "leftRing"))
    with pytest.raises(LocalChangeRefused):
        ov.check_equip_session({"id": "s1"}, {}, "", ov.make_equip_target("s1", ENGLISH_RING, "leftRing"))
    with pytest.raises(LocalChangeRefused):
        ov.raise_equip_failed(_FakeEngine(paused=2.0))
    with pytest.raises(LocalChangeRefused):
        ov.raise_equip_failed(_FakeEngine(last_error="nope"))
    with pytest.raises(LocalChangeRefused):
        ov.check_undo_session(None)
    with pytest.raises(LocalChangeRefused):
        ov.check_undo_session({"loaded_build": {}})
    with pytest.raises(LocalChangeRefused):
        ov.check_undo_session({"loaded_build": {"local_changes": [{"slot": "leftRing"}]}})


def test_overlay_response_card_and_translation_helpers() -> None:
    assert ov.existing_overlay_response(0, SimpleNamespace(poll=lambda: None), "F6")["already_running"] is True
    assert ov.existing_overlay_response(0, SimpleNamespace(poll=lambda: 0), "F6") is None
    assert ov.existing_overlay_response(10, None, "F6")["already_running"] is True
    assert ov.base_xml_path_for_equip({"local_changes": [1], "local_changes_base_xml_path": "/p"}, "<x/>", lambda _x: "/new") == "/p"
    assert ov.base_xml_path_for_equip({}, "<x/>", lambda _x: "/new") == "/new"
    assert ov.translated_error_outcome("e").reason["code"] == "translation_failed"
    prev: JsonDict = {"item_value": {"grade": "great"}}
    target_c: JsonDict = {}
    ov.apply_card_metadata(target_c, prev, "s1", {"slot": "leftRing"})
    assert target_c == {"session_id": "s1", "item_value": {"grade": "great"}, "applied": {"slot": "leftRing"}}
    assert ov.pick_compare_text_state(ENGLISH_RING, None, build_xml=None, reason={"code": "no_build"}, offline_fn=lambda _t: {}, recent_failure_fn=lambda _t: None).pob_text is None
    assert ov.pick_compare_text_state(ENGLISH_RING, None, build_xml="<x/>", reason=None, offline_fn=lambda _t: {}, recent_failure_fn=lambda _t: None).pob_text == ENGLISH_RING
    assert ov.card_matches_session("raw", {"a": 1}, {"session_id": "s1"}, "s1") is True
    assert ov.card_matches_session("", {"a": 1}, {"session_id": "s1"}, "s1") is False
    assert ov.check_rebuild_saved({"pob_xml_path": "/a"}, "/b", "err") == "/b"
    with pytest.raises(LocalChangeRefused):
        ov.check_rebuild_saved({}, "/b", "err")
    assert ov.equip_translation_result({"ok": True}, {"ok": False}) == {"ok": True}
    assert ov.equip_translation_result({"ok": False, "cli_can_help": False, "error": "x"}, {"ok": True}) == {"ok": False, "error": "x"}
    assert ov.equip_translation_result({"ok": False}, {"ok": True, "text": "t"}) == {"ok": True, "text": "t"}
    with pytest.raises(LocalChangeRefused):
        ov.raise_equip_translation_failed({"error": "bad"})
    assert ov.require_session_dict({"id": "s1"}) == {"id": "s1"}
    with pytest.raises(LocalChangeRefused):
        ov.require_session_dict(None)
    assert ov.require_engine_build_xml({"url": "pob2-local://x"}, _FakeEngine(), True, lambda _b: "<x/>") == "<x/>"
    assert ov.equip_session_memory({"character_memory": {"a": 1}}, ["r"]) == {"a": 1, "equipped_items": ["r"]}
    assert ov.require_session_id_or_none({"id": "s1"}) == "s1"
    assert ov.require_session_id_or_none(None) is None
    assert ov.resolve_translation_fallback(None, "pob", "fb") == "pob"
    assert ov.resolve_translation_fallback({"ok": True, "text": "tr"}, None, "fb") == "tr"
    assert ov.resolve_translation_fallback(None, None, "fb") == "fb"
    assert ov.should_record_comparison(True) is True
    assert ov.compare_item_or_raise(lambda *_a, **_k: (_ for _ in ()).throw(ValueError("bad")), "x", loaded_build=None, slot_override=None, pob_calc=None) is None


def _default_store() -> _FakeStore:
    return _FakeStore({"s1": {"id": "s1", "loaded_build": {"url": "pob2-local://x", "variants": [{"items": [], "swap_items": []}]}}})


def test_async_prepare_chat_turn_and_shared_translate() -> None:
    async def _run() -> None:
        store = _default_store()
        async def _enrich(b: JsonDict | None) -> JsonDict | None:
            return b
        with pytest.raises(HTTPException):
            await ov.prepare_chat_turn("missing", None, None, store=store, enrich_fn=_enrich, chat_build_fn=lambda a, b: b, compare_fn=lambda *a: None, judge_fn=lambda *a: None)
        res_turn = await ov.prepare_chat_turn("s1", None, ("127.0.0.1", 8080), store=store, enrich_fn=_enrich, chat_build_fn=lambda a, b: {"level": 10}, compare_fn=lambda *a: "cmp", judge_fn=lambda *a: "jdg")
        assert res_turn[1] == "http://127.0.0.1:8080" and res_turn[2]([]) == "cmp"
        res_none = await ov.prepare_chat_turn(None, None, None, store=store, enrich_fn=_enrich, chat_build_fn=lambda a, b: None, compare_fn=lambda *a: "cmp", judge_fn=lambda *a: "jdg")
        assert res_none[2]([]) == "jdg"
        ctx = _make_ctx(store=store)
        assert (await ov.run_translate_item_shared(NON_ENGLISH_RING, ctx))["ok"] is True
        ctx_fail = _make_ctx(store=store, translate_res={"ok": False, "error": "nope"})
        assert (await ov.run_translate_item_shared(NON_ENGLISH_RING, ctx_fail))["ok"] is False
        assert (await ov.run_translate_item_shared(NON_ENGLISH_RING, ctx_fail))["error"] == "nope"
        async def _slow(_raw: str) -> JsonDict:
            await asyncio.sleep(0.2)
            return {"ok": True}
        ctx_to = ov.OverlayCtx(**{**ctx.__dict__, "translate_fn": _slow, "timeout_s": 0.01, "in_flight": {}, "failures": {}})
        assert "did not finish" in (await ov.run_translate_item_shared(NON_ENGLISH_RING, ctx_to))["error"]

    asyncio.run(_run())


def test_async_compare_refresh_and_equip_undo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        store = _default_store()
        hub = _FakeHub()
        hub.latest_comparison_raw = NON_ENGLISH_RING
        hub.latest_comparison_at = 5.0
        hub.latest_comparison_meta = {"session_id": "s1"}
        eng = _FakeEngine()
        eng.compare_result = {"dps": 10}
        ctx_dps = _make_ctx(hub=hub, engine=eng, store=store)
        monkeypatch.setattr(ov, "compare_item_against_build", lambda *a, **k: {"matched_slot": "leftRing", "deltas": {}})
        await ov.run_translated_dps(_FakeReq(NON_ENGLISH_RING), {}, "<x/>", NON_ENGLISH_RING, stamp=5.0, ctx=ctx_dps)
        assert len(hub.recorded) == 1
        await ov.run_translated_dps(_FakeReq(NON_ENGLISH_RING), {}, "<x/>", NON_ENGLISH_RING, stamp=1.0, ctx=ctx_dps)
        assert len(hub.recorded) == 1
        monkeypatch.setattr(ov, "looks_like_item_copy", lambda s: "Item" in s or "Eşya" in s)
        with pytest.raises(HTTPException):
            await ov.run_compare_item(_FakeReq("not an item"), publish=True, translated=None, ctx=ctx_dps)
        with pytest.raises(HTTPException):
            await ov.run_compare_item(_FakeReq(ENGLISH_RING, session_id="bad"), publish=True, translated=None, ctx=ctx_dps)
        assert (await ov.run_compare_item(_FakeReq(ENGLISH_RING), publish=True, translated=None, ctx=ctx_dps))["session_id"] == "s1"
        hub.latest_comparison_raw = ENGLISH_RING
        hub.latest_comparison = {"matched_slot": "leftRing"}
        hub.latest_comparison_meta = {"session_id": "s1", "pob_text": ENGLISH_RING}
        assert await ov.run_refresh_card("s1", {}, "<x/>", {"slot": "leftRing"}, ctx=ctx_dps) is not None
        assert await ov.run_refresh_card("other", {}, "<x/>", None, ctx=ctx_dps) is None
        monkeypatch.setattr(ov, "is_english_item", lambda s: "Item Class" in s)
        ctx_miss = ov.OverlayCtx(**{**ctx_dps.__dict__, "offline_fn": lambda _s: {"ok": False, "error": "miss"}})
        assert await ov._pob_text_for_equip_ctx(ENGLISH_RING, ctx_miss) == ENGLISH_RING
        assert await ov._pob_text_for_equip_ctx(NON_ENGLISH_RING, ctx_miss) == ENGLISH_RING
        eng.equip_result = {"xml": "<new/>", "item": "Doom Band"}
        hub.latest_comparison_meta.pop("applied", None)
        eq_res = await ov.run_equip_item("s1", ENGLISH_RING, "leftRing", ctx=ctx_dps)
        assert eq_res["ok"] is True and hub.published[-1][0] == "build_updated"
        with pytest.raises(LocalChangeRefused):
            await ov.run_equip_item("s1", "bad", "leftRing", ctx=ctx_dps)
        eng.equip_result = None
        with pytest.raises(LocalChangeRefused):
            await ov.run_equip_item("s1", ENGLISH_RING, "leftRing", ctx=ctx_dps)
        base = tmp_path / "undo.xml"
        base.write_text("<base/>", encoding="utf-8")
        store.sessions["s1"]["loaded_build"]["local_changes"] = [{"slot": "leftRing"}]
        store.sessions["s1"]["loaded_build"]["local_changes_base_xml_path"] = str(base)
        undo_res = await ov.run_undo_changes("s1", ctx=ctx_dps)
        assert undo_res["ok"] is True and undo_res["undone"] == 1

    asyncio.run(_run())


def test_async_orchestrator_error_and_coalescing_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        store = _default_store()
        hub = _FakeHub()
        eng = _FakeEngine()
        ctx = _make_ctx(store=store)
        ctx_dps = _make_ctx(hub=hub, engine=eng, store=store)
        with pytest.raises(LocalChangeRefused):
            ov.require_engine_build_xml({"url": "pob2-local://x"}, eng, False, lambda _b: "<x/>")
        with pytest.raises(LocalChangeRefused):
            ov.require_engine_build_xml({"url": "pob2-local://x"}, eng, True, lambda _b: None)
        async def _boom(_raw: str) -> JsonDict:
            raise RuntimeError("crash")
        ctx_boom = ov.OverlayCtx(**{**ctx.__dict__, "translate_fn": _boom, "in_flight": {}, "failures": {}})
        assert "crashed" in (await ov.run_translate_item_shared(NON_ENGLISH_RING, ctx_boom))["error"]
        async def _slow_ok(_raw: str) -> JsonDict:
            await asyncio.sleep(0.01)
            return {"ok": True, "text": ENGLISH_RING}
        ctx_reuse = ov.OverlayCtx(**{**ctx.__dict__, "translate_fn": _slow_ok, "in_flight": {}, "failures": {}})
        r1, r2 = await asyncio.gather(
            ov.run_translate_item_shared(NON_ENGLISH_RING, ctx_reuse),
            ov.run_translate_item_shared(NON_ENGLISH_RING, ctx_reuse),
        )
        assert r1["ok"] is True and r2["ok"] is True
        async def _tr_bad(_raw: str) -> JsonDict:
            return {"ok": False, "error": "bad"}
        ctx_trbad = ov.OverlayCtx(**{**ctx_dps.__dict__, "translate_shared_fn": _tr_bad})
        assert (await ov._run_translated_compare(ctx_trbad, "<x/>", NON_ENGLISH_RING)).pob_calc is None
        async def _tr_raise(_raw: str) -> JsonDict:
            raise RuntimeError("boom")
        ctx_trerr = ov.OverlayCtx(**{**ctx_dps.__dict__, "translate_shared_fn": _tr_raise})
        assert (await ov._run_translated_compare(ctx_trerr, "<x/>", NON_ENGLISH_RING)).pob_calc is None
        monkeypatch.setattr(ov, "compare_item_against_build", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad")))
        await ov.run_translated_dps(_FakeReq(NON_ENGLISH_RING), {}, "<x/>", NON_ENGLISH_RING, stamp=5.0, ctx=ctx_dps)
        with pytest.raises(HTTPException):
            await ov.run_compare_item(_FakeReq(ENGLISH_RING), publish=True, translated=None, ctx=ctx_dps)
        assert await ov.run_refresh_card("s1", {}, "<x/>", None, ctx=ctx_dps) is None
        assert (await ov._card_pob_calc(ctx_dps, {"character_unavailable": {"code": "no_build"}}, None, ""))[1] == {"code": "no_build"}
        monkeypatch.setattr(ov, "compare_item_against_build", lambda *a, **k: {"matched_slot": "leftRing", "deltas": {}})
        hub.latest_comparison_raw = "other"
        ov._record_translated_comparison(ctx_dps, _FakeReq(NON_ENGLISH_RING), NON_ENGLISH_RING, comparison={}, outcome=ov.translated_error_outcome())
        ctx_nobuild = _make_ctx(hub=hub, engine=eng, store=store, build_xml="<x/>")
        monkeypatch.setattr(ov, "is_english_item", lambda s: False)
        ctx_sched = ov.OverlayCtx(**{**ctx_nobuild.__dict__, "recent_failure_fn": lambda _s: None})
        await ov.run_compare_item(_FakeReq(NON_ENGLISH_RING), publish=True, translated=None, ctx=ctx_sched)
        await asyncio.sleep(0)

    asyncio.run(_run())

