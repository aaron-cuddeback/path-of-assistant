"""Direct unit coverage for extracted _main_types, _main_catalog, and _main_builds helpers."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app._main_catalog as catalog_mod
import app.main as main_mod
from app._main_builds import (
    character_memory_from_build,
    chat_build_with_snapshot,
    engine_last_error,
    engine_unavailable_reason,
    is_pob2_build,
    keep_known_icons,
    link_url_or_none,
    missing_build_xml_code,
    notes_after_sync,
    overlay_build_from_session,
    overlay_build_summary,
    overlay_session_summary,
    read_session_build_xml,
    resolve_active_overlay_session,
    save_mobalytics_session,
    session_for_synced_build,
    session_local_changes,
    synced_title,
    unavailable_message,
    update_synced_session,
)
from app._main_catalog import (
    apply_squire_delete,
    apply_squire_weapon_rules,
    build_passive_tree_layout,
    build_squire_payload,
    fetch_gem_details,
    localize_game_text,
)
from app._main_types import (
    JsonDict,
    LocalChangeRefused,
    as_bool,
    as_dict,
    as_dict_list,
    as_float,
    as_int,
    as_list,
    as_opt_dict,
    as_str,
    as_str_dict_map,
    as_str_list,
    first_variant,
    get_bool,
    get_dict,
    get_list,
    get_opt_dict,
    get_str,
    is_obj_list,
    is_obj_mapping,
    is_obj_tuple,
)


class _FakeRevTable:
    def localize_exact_name(self, name: str) -> str | None:
        return "Yüzük" if name == "Ring" else None

    def localize_name(self, name: str) -> str | None:
        return "Ateş" if name == "Fire" else name

    def localize_stat(self, stat: str) -> str:
        return "+10 Can" if stat == "+10 Life" else stat


class _FakePassiveTable:
    def localize_name(self, name: str) -> str | None:
        return "Kaos Bağışıklığı" if name == "Chaos Inoculation" else None

    def localize_stat(self, stat: str) -> str:
        return "+5 Güç" if stat == "+5 Strength" else stat


class _FakeGemTable:
    def localize_exact_name(self, name: str) -> str | None:
        return "Kıvılcım" if name == "Spark" else None

    def localize_name(self, name: str) -> str | None:
        return "Hızlı Saldırılar II" if name == "Rapid Attacks II" else name

    def localize_description(self, desc: str) -> str:
        return f"TR:{desc}"

    def localize_stat(self, stat: str) -> str:
        return f"TR:{stat}"


class _FakeStore:
    def __init__(self) -> None:
        self.sessions: dict[str, JsonDict] = {}
        self.guides: dict[str, JsonDict] = {}

    def list_sessions(self) -> list[JsonDict]:
        return list(self.sessions.values())

    def get_session(
        self,
        session_id: str,
        include_messages: bool = False,
        include_build: bool = False,
    ) -> JsonDict | None:
        _ = (include_messages, include_build)
        return self.sessions.get(session_id)

    def create_session(self, **kwargs: object) -> JsonDict:
        sid = f"s{len(self.sessions) + 1}"
        created: JsonDict = {"id": sid, "messages": [], **kwargs}
        self.sessions[sid] = created
        return created

    def update_session(self, session_id: str, **kwargs: object) -> JsonDict | None:
        target = self.sessions.get(session_id)
        if target is None:
            return None
        updated: JsonDict = {**target, **kwargs}
        self.sessions[session_id] = updated
        return updated

    def get_guide(self, session: JsonDict) -> JsonDict | None:
        return self.guides.get(str(session.get("id")))

    def set_guide(self, session: JsonDict, guide: JsonDict | None) -> None:
        if guide is not None:
            self.guides[str(session.get("id"))] = guide

    def delete_session(self, session_id: str) -> bool:
        return self.sessions.pop(session_id, None) is not None


def _no_table(_lang: str) -> None:
    return None


def _fake_rev(_lang: str) -> _FakeRevTable:
    return _FakeRevTable()


def _fake_passive(_lang: str) -> _FakePassiveTable:
    return _FakePassiveTable()


def _fake_gem(_lang: str) -> _FakeGemTable:
    return _FakeGemTable()


def _fake_class_loc(_lang: str, name: str) -> str | None:
    return "Yay" if name == "Bows" else None


def _no_item_loc(_lang: str, _name: str) -> str | None:
    return None


def _empty_gems() -> list[JsonDict]:
    return []


def _static_xml(_build: JsonDict) -> str:
    return "<xml/>"


def test_main_types_collection_coercions() -> None:
    err = LocalChangeRefused("bad_slot", "Bad slot", status_code=400)
    assert err.as_result() == {"ok": False, "error": "bad_slot", "message": "Bad slot"}
    assert is_obj_mapping({"a": 1})
    assert is_obj_list([1])
    assert is_obj_tuple((1,))
    assert as_dict({1: "skip", "ok": 2}) == {"ok": 2}
    assert as_opt_dict("nope") is None
    assert as_opt_dict({"k": "v"}) == {"k": "v"}
    assert as_list((1, 2)) == [1, 2]
    assert as_list("str") == []
    assert as_dict_list([{"a": 1}, "skip"]) == [{"a": 1}]
    assert as_str_list(["x", 2]) == ["x"]


def test_main_types_scalar_coercions() -> None:
    assert as_str(None, "d") == "d"
    assert as_str(42) == "42"
    assert as_int(True, 7) == 7
    assert as_int("12") == 12
    assert as_int("bad", 3) == 3
    assert as_int(4.9) == 4
    assert as_float(False, 1.5) == 1.5
    assert as_float("2.5") == 2.5
    assert as_float("bad", 0.5) == 0.5
    assert as_bool(1) is True


def test_main_types_mapping_accessors() -> None:
    assert first_variant({}) == {}
    assert first_variant({"variants": [{"items": [1]}]}) == {"items": [1]}
    assert as_str_dict_map({"slot": {"n": "Bow", "bad": 1}}) == {"slot": {"n": "Bow"}}
    sample: JsonDict = {"s": "hi", "d": {"x": 1}, "l": [1], "b": True}
    assert get_str(sample, "s") == "hi"
    assert get_dict(sample, "d") == {"x": 1}
    assert get_opt_dict(sample, "d") == {"x": 1}
    assert get_list(sample, "l") == [1]
    assert get_bool(sample, "b") is True


def test_localize_game_text_and_missing_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(catalog_mod, "load_reverse_table", _no_table)
    monkeypatch.setattr(catalog_mod, "load_passive_table", _no_table)
    assert localize_game_text(lang="tr", names=["Ring"], stats=["+10 Life"]) == {"names": {}, "stats": {}}

    monkeypatch.setattr(catalog_mod, "load_reverse_table", _fake_rev)
    monkeypatch.setattr(catalog_mod, "load_passive_table", _fake_passive)
    monkeypatch.setattr(catalog_mod, "load_gem_table", _fake_gem)
    monkeypatch.setattr(catalog_mod, "localize_class_name", _fake_class_loc)
    monkeypatch.setattr(catalog_mod, "localize_item_name", _no_item_loc)
    res = localize_game_text(
        lang="tr",
        names=["Bows", "Ring", "Spark", "Chaos Inoculation", "Fire", "Unchanged"],
        stats=["+10 Life", "+5 Strength", "Unchanged"],
    )
    assert res["names"] == {
        "Bows": "Yay",
        "Ring": "Yüzük",
        "Spark": "Kıvılcım",
        "Chaos Inoculation": "Kaos Bağışıklığı",
        "Fire": "Ateş",
    }
    assert res["stats"] == {"+10 Life": "+10 Can", "+5 Strength": "+5 Güç"}


def test_fetch_gem_details_english_and_localized(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(catalog_mod, "load_gems", _empty_gems)
    assert fetch_gem_details(names=["Spark"], lang="en") == {"gems": {}}

    fake_gems: list[JsonDict] = [
        {"name": "Legacy", "legacy": True},
        {
            "name": "Rapid Attacks",
            "support": True,
            "tags": "Attack",
            "weapon": "Any",
            "description": "Faster",
            "effects": ["20% more Attack Speed"],
        },
    ]
    monkeypatch.setattr(catalog_mod, "load_gems", lambda: fake_gems)
    monkeypatch.setattr(catalog_mod, "load_gem_table", _fake_gem)
    en = fetch_gem_details(names=["Rapid Attacks", "Rapid Attacks II", "", "Unknown"], lang="en")
    assert "Rapid Attacks" in as_dict(en["gems"])
    assert as_dict(en["gems"])["Rapid Attacks II"] == {
        "name": "Rapid Attacks II",
        "localized_name": None,
        "support": True,
        "tags": "Attack",
        "weapon": "Any",
        "description": "Faster",
        "effects": ["20% more Attack Speed"],
    }
    tr = fetch_gem_details(names=["Rapid Attacks II"], lang="tr")
    gem_tr = as_dict(as_dict(tr["gems"])["Rapid Attacks II"])
    assert gem_tr["localized_name"] == "Hızlı Saldırılar II"
    assert gem_tr["description"] == "TR:Faster"
    assert gem_tr["effects"] == ["TR:20% more Attack Speed"]


def test_build_passive_tree_layout_and_squire_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_nodes: JsonDict = {
        "1": {"name": "Chaos Inoculation", "x": 0, "y": 0, "isKeystone": True, "stats": ["+5 Strength"], "neighbors": ["2", "9"]},
        "2": {"name": "Start", "x": 1, "y": 2, "classesStart": ["Witch"], "stats": [], "neighbors": ["1"]},
        "3": {"name": "Img", "isOnlyImage": True, "x": 0, "y": 0},
        "4": {"name": "NoPos"},
    }
    view = SimpleNamespace(version="0.2", nodes=fake_nodes)

    def _for_char(_cls: str, _asc: str) -> SimpleNamespace:
        return view

    fake_tree = SimpleNamespace(version="0.2", nodes=fake_nodes, for_character=_for_char)
    monkeypatch.setattr(catalog_mod, "get_passive_tree", lambda: fake_tree)
    monkeypatch.setattr(catalog_mod, "load_passive_table", _fake_passive)
    layout = build_passive_tree_layout(class_name="Witch", ascendancy="", lang="tr")
    assert layout["version"] == "0.2"
    assert layout["edges"] == [["1", "2"]]
    assert len(as_list(layout["nodes"])) == 2

    two_hand: JsonDict = {"slot": "mainHand", "item_class": "Two Hand Maces", "name": "Great Maul"}
    gear: JsonDict = {"offHand": {"slot": "offHand", "item_class": "Quivers", "name": "Q"}}
    apply_squire_weapon_rules(gear, loaded_build=None, resolved_slot="mainHand", item=two_hand)
    assert "offHand" not in gear
    gear2: JsonDict = {"mainHand": two_hand, "_skills": [{"name": "Spark"}]}
    apply_squire_weapon_rules(gear2, loaded_build=None, resolved_slot="offHand", item={"slot": "offHand", "item_class": "Shields"})
    assert "mainHand" not in gear2
    deleted = apply_squire_delete({"helmet": {"name": "Cap"}, "_skills": [{"name": "Spark"}]}, loaded_build=None, slot="helmet")
    assert "helmet" not in deleted
    cleared = apply_squire_delete({"_skills": [{"name": "Spark"}]}, loaded_build=None, slot=None)
    assert cleared == {"_skills": [{"name": "Spark"}]}
    payload = build_squire_payload(None, cleared)
    assert payload["available"] is True
    assert payload["has_overrides"] is True


def _sample_pob_build() -> JsonDict:
    return {
        "url": "pob2-local://Witch",
        "title": "Witch (Lv 80)",
        "class_name": "Witch",
        "ascendancy": "Infernalist",
        "level": 80,
        "guide_notes": "PoB note",
        "pob_stats": {"TotalDPS": 1000},
        "local_changes": [{"kind": "equip"}],
        "variants": [
            {
                "items": [{"name": "Wand", "item_class": "Wands", "rarity": "Rare", "modifiers": ["+1"]}],
                "skills": [{"name": "Spark"}],
                "passives": {"selected_ids": ["1"], "keystones": [{"name": "CI"}], "notables": [{"name": "N1"}]},
            }
        ],
    }


def test_main_builds_metadata_helpers() -> None:
    pob_build = _sample_pob_build()
    assert is_pob2_build(pob_build) is True
    assert missing_build_xml_code(None) == "no_build"
    assert missing_build_xml_code({"url": "https://mobalytics.gg/x"}) == "not_pob2_build"
    assert unavailable_message("no_build")
    assert engine_last_error(SimpleNamespace(last_error=" boom ")) == "boom"
    eng = SimpleNamespace(unavailable_reason=lambda: {"code": "engine_paused", "retry_in_s": 3})
    assert engine_unavailable_reason(eng)["code"] == "engine_paused"
    mem = character_memory_from_build(pob_build)
    assert mem["level_or_stage"] == "Lv 80"
    assert mem["main_skills"] == ["Spark"]
    assert notes_after_sync("Custom", {"guide_notes": "Old"}, pob_build) == "Custom"
    assert synced_title("Witch (Lv 70) — Character", "Witch (Lv 70)", "Witch (Lv 80)") == "Witch (Lv 80) — Character"
    assert read_session_build_xml(pob_build, read_xml=_static_xml) == "<xml/>"
    assert link_url_or_none({"url": "https://www.pathofexile.com/trade2/search/poe2/Standard"}) is not None
    assert link_url_or_none({"url": "https://x", "unresolved": ["x"]}) is None


def test_main_builds_session_helpers() -> None:
    store = _FakeStore()
    pob_build = _sample_pob_build()
    mem = character_memory_from_build(pob_build)
    s1 = store.create_session(title="General", env_key="general", env_title="General", loaded_build=None, character_memory={})
    sid = str(s1["id"])
    store.set_guide(s1, {"name": "Guide"})
    matched = session_for_synced_build(sid, pob_build, store=store)
    assert matched is not None
    updated, replaced = update_synced_session(matched, build=pob_build, mem=mem, store=store)
    assert updated is not None
    assert replaced == 0
    assert len(session_local_changes(sid, store=store)) == 1
    keep_known_icons(pob_build, sid, store=store)
    moba = save_mobalytics_session(None, {"url": "https://mobalytics.gg/b", "title": "Moba"}, store=store)
    assert moba is not None
    empty_passives: JsonDict = {}
    reduced: JsonDict = {"url": "pob2-local://Witch", "variants": [{"passives": empty_passives}]}
    merged = overlay_build_from_session(reduced, pob_build)
    assert get_dict(first_variant(merged), "passives").get("selected_ids") == ["1"]
    snap = chat_build_with_snapshot(reduced, {"loaded_build": {**pob_build, "pob_xml_path": "/tmp/a.xml"}})
    assert as_dict(snap).get("pob_xml_path") == "/tmp/a.xml"
    active = resolve_active_overlay_session(sid, store=store)
    assert overlay_build_summary(active) is not None
    assert overlay_session_summary(active) is not None


async def _sleep_cancel(_delay: float) -> None:
    raise asyncio.CancelledError


def _raise_os_error(*_args: object, **_kwargs: object) -> object:
    raise OSError("disk fail")


async def _async_raise_os_error(*_args: object, **_kwargs: object) -> object:
    raise OSError("io fail")


async def _async_raise_value_error(*_args: object, **_kwargs: object) -> object:
    raise ValueError("bad input")


async def _async_raise_runtime_error(*_args: object, **_kwargs: object) -> object:
    raise RuntimeError("boom")


async def _async_moba_build(_url: str) -> JsonDict:
    return {"url": "https://mobalytics.gg/b", "title": "Moba"}


def test_main_builds_empty_and_fallback_branches() -> None:
    empty_store = _FakeStore()
    assert session_local_changes(None, store=empty_store) == []
    assert resolve_active_overlay_session(None, store=empty_store) is None

    store = _FakeStore()
    moba_build: JsonDict = {"url": "https://mobalytics.gg/b", "title": "Moba"}
    busy = store.create_session(title="Busy", env_key="other", messages=[{"role": "user", "content": "hi"}])
    empty = store.create_session(title="General", env_key="general", messages=[])
    assert as_dict(save_mobalytics_session(str(busy["id"]), moba_build, store=store))["title"] == "Moba — New Chat"
    assert as_dict(save_mobalytics_session(str(empty["id"]), moba_build, store=store))["title"] == "Moba — Chat 1"

    pob_build = _sample_pob_build()
    stored: JsonDict = {**pob_build, "pob_xml_path": "/tmp/a.xml", "local_item_names": {"mainHand": "Wand"}}
    snap = chat_build_with_snapshot({"url": pob_build["url"]}, {"loaded_build": stored})
    assert as_dict(snap)["local_item_names"] == {"mainHand": "Wand"}
    assert chat_build_with_snapshot({}, None) == {}

    fallback_no_build = _FakeStore()
    fallback_no_build.create_session(title="No Build", has_build=False)
    assert as_dict(resolve_active_overlay_session("missing", store=fallback_no_build))["title"] == "No Build"
    fallback_build = _FakeStore()
    fallback_build.create_session(title="First", has_build=False)
    fallback_build.create_session(title="With Build", has_build=True)
    assert as_dict(resolve_active_overlay_session("missing", store=fallback_build))["title"] == "With Build"

    summary = overlay_build_summary({"loaded_build": {"url": "x"}, "character_memory": {}})
    assert as_dict(summary)["class_name"] == ""
    assert overlay_build_summary({"loaded_build": None}) is None
    assert overlay_session_summary(None) is None


def test_main_poll_and_catalog_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_mod.overlay_hub, "poll_client_log", _raise_os_error)
    monkeypatch.setattr(asyncio, "sleep", _sleep_cancel)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main_mod._client_log_poll_loop())

    monkeypatch.setattr(main_mod, "fetch_gem_details", lambda *, names, lang: {"gems": {}, "lang": lang, "n": len(names)})
    gem_res = asyncio.run(main_mod.gem_details_endpoint(main_mod.GemDetailsRequest(names=["Spark"], lang="en")))
    assert gem_res == {"gems": {}, "lang": "en", "n": 1}

    monkeypatch.setattr(main_mod.pob_engine, "available", lambda: False)
    monkeypatch.setattr(main_mod.pob_engine, "unavailable_reason", lambda: {"code": "engine_paused", "retry_in_s": 2})
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(main_mod._audit_items("<xml/>"))
    assert exc_info.value.status_code == 503


def test_main_session_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeStore()
    monkeypatch.setattr(main_mod, "session_store", store)
    created = asyncio.run(main_mod.create_session_endpoint(main_mod.CreateSessionRequest(title="T")))
    assert created["title"] == "T"

    with pytest.raises(HTTPException) as update_exc:
        asyncio.run(main_mod.update_session_endpoint("missing", main_mod.UpdateSessionRequest(title="U")))
    assert update_exc.value.status_code == 404

    with pytest.raises(HTTPException) as delete_exc:
        asyncio.run(main_mod.delete_session_endpoint("missing"))
    assert delete_exc.value.status_code == 404


def test_main_pob_error_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_mod, "import_local_pob2_xml", _async_raise_os_error)
    with pytest.raises(HTTPException) as sync_exc:
        asyncio.run(main_mod.sync_local_pob_endpoint(main_mod.SyncLocalPoBRequest(file_path="bad.xml")))
    assert sync_exc.value.status_code == 500

    req = main_mod.ImportPoBRequest(code_or_url="0123456789")
    monkeypatch.setattr(main_mod, "import_pob2_build", _async_raise_value_error)
    with pytest.raises(HTTPException) as val_exc:
        asyncio.run(main_mod.import_pob_endpoint(req))
    assert val_exc.value.status_code == 400

    monkeypatch.setattr(main_mod, "import_pob2_build", _async_raise_runtime_error)
    with pytest.raises(HTTPException) as run_exc:
        asyncio.run(main_mod.import_pob_endpoint(req))
    assert run_exc.value.status_code == 502


def test_main_mobalytics_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeStore()
    monkeypatch.setattr(main_mod, "session_store", store)
    req = main_mod.ParseMobalyticsRequest(url="https://mobalytics.gg/b")

    monkeypatch.setattr(main_mod, "fetch_and_parse_mobalytics_build", _async_raise_value_error)
    with pytest.raises(HTTPException) as val_exc:
        asyncio.run(main_mod.parse_mobalytics_endpoint(req))
    assert val_exc.value.status_code == 400

    monkeypatch.setattr(main_mod, "fetch_and_parse_mobalytics_build", _async_raise_os_error)
    with pytest.raises(HTTPException) as err_exc:
        asyncio.run(main_mod.parse_mobalytics_endpoint(req))
    assert err_exc.value.status_code == 502

    monkeypatch.setattr(main_mod, "fetch_and_parse_mobalytics_build", _async_moba_build)
    parsed = asyncio.run(main_mod.parse_mobalytics_endpoint(req))
    assert as_dict(parsed["session"])["title"] == "Moba — Chat 1"
