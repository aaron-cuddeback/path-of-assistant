from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import TypeGuard

import pytest

from app.sessions import SessionStore, default_character_memory


def _is_obj_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _is_obj_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _as_dict(value: object) -> dict[str, object]:
    assert _is_obj_dict(value)
    return {str(k): v for k, v in value.items()}


def _as_list(value: object) -> list[object]:
    assert _is_obj_list(value)
    return list(value)


def test_session_persistence_and_auto_memory(tmp_path: Path) -> None:
    store = SessionStore(db_path=tmp_path / "test_sessions.db")
    created = store.create_session("New Build Session")
    sid = str(created["id"])

    updated = store.merge_auto_memory(
        sid,
        class_name="Ranger",
        ascendancy="Deadeye",
        passive_nodes=["Feathered Fletching", "Quick Fingers"],
        parsed_items=[
            {
                "name": "Storm Song",
                "base_type": "Dualstring Bow",
                "rarity": "Rare",
                "dps": {"total_dps": 255.0, "physical_dps": 180.0, "elemental_dps": 75.0},
            }
        ],
        user_text_for_title="Ranger oynuyorum elimdeki yay bu",
    )
    assert updated is not None
    assert updated["title"] == "Ranger oynuyorum elimdeki yay bu"
    mem = _as_dict(updated["character_memory"])
    assert mem["class_name"] == "Ranger"
    assert mem["ascendancy"] == "Deadeye"
    nodes = _as_list(mem["passive_nodes"])
    assert "Feathered Fletching" in nodes
    equipped = _as_list(mem["equipped_items"])
    assert len(equipped) == 1
    assert _as_dict(equipped[0])["name"] == "Storm Song"

    store.append_message(sid, "user", "Hello")
    store.append_message(
        sid,
        "assistant",
        "Hi there",
        sources=[{"title": "Wiki", "url": "https://poe2wiki.net", "domain": "poe2wiki.net"}],
    )

    reloaded = store.get_session(sid, include_messages=True)
    assert reloaded is not None
    messages = _as_list(reloaded["messages"])
    assert len(messages) == 2
    sources = _as_list(_as_dict(messages[1])["sources"])
    assert _as_dict(sources[0])["domain"] == "poe2wiki.net"


def test_corrupt_json_and_missing_column_fallbacks(tmp_path: Path) -> None:
    db_path = tmp_path / "corrupt.db"
    store = SessionStore(db_path=db_path)
    created = store.create_session("Corrupt Row")
    sid = str(created["id"])
    store.append_message(sid, "assistant", "Stored")

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE sessions SET character_memory = ? WHERE id = ?",
            ("{broken", sid),
        )
        conn.execute(
            "UPDATE messages SET sources_json = ?, comparisons_json = ?, statuses_json = ?, passive_plan_json = ? WHERE session_id = ?",
            ("[broken", '{"not": "list"}', "42", "{broken", sid),
        )
        conn.execute("ALTER TABLE sessions DROP COLUMN agy_conversation_id")

    reloaded = store.get_session(sid, include_messages=True)
    assert reloaded is not None
    assert reloaded["agy_conversation_id"] == ""
    mem = _as_dict(reloaded["character_memory"])
    assert mem["class_name"] == ""
    assert _as_list(mem["passive_nodes"]) == []
    messages = _as_list(reloaded["messages"])
    assert len(messages) == 1
    msg = _as_dict(messages[0])
    assert _as_list(msg["sources"]) == []
    assert _as_list(msg["comparisons"]) == []
    assert _as_list(msg["statuses"]) == []
    assert msg["passive_plan"] is None


def test_create_update_positional_env_build_and_error_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "sessions.db"
    store = SessionStore(db_path=db_path)
    assert store.get_latest_build_for_env("") is None
    assert store.get_latest_build_for_env("general") is None
    assert store.get_latest_build_for_env("deadeye") is None

    build_a: dict[str, object] = {"name": "Bow Build", "pob_xml_path": "a.xml"}
    created_pos = store.create_session(
        "Positional",
        {"class_name": "Ranger"},
        "deadeye",
        "Deadeye",
        build_a,
    )
    sid_pos = str(created_pos["id"])
    assert created_pos["env_key"] == "deadeye"
    assert created_pos["env_title"] == "Deadeye"
    assert _as_dict(created_pos["loaded_build"])["name"] == "Bow Build"

    inherited = store.create_session(title="Inherited", env_key="deadeye", env_title="Deadeye")
    assert _as_dict(inherited["loaded_build"])["name"] == "Bow Build"
    assert store.get_latest_build_for_env("deadeye") == build_a

    general_sess = store.create_session(title="General", env_key="general")
    assert general_sess["loaded_build"] is None

    assert store.update_session("does-not-exist", "Title") is None

    updated_pos = store.update_session(
        sid_pos,
        "Renamed",
        {"ascendancy": "Deadeye"},
        "deadeye-2",
        "Deadeye V2",
        {"name": "Bow Build V2"},
    )
    assert updated_pos is not None
    assert updated_pos["title"] == "Renamed"
    assert updated_pos["env_key"] == "deadeye-2"
    assert updated_pos["env_title"] == "Deadeye V2"
    assert _as_dict(updated_pos["character_memory"])["ascendancy"] == "Deadeye"
    assert _as_dict(updated_pos["loaded_build"])["name"] == "Bow Build V2"

    kept = store.update_session(sid_pos)
    assert kept is not None
    assert kept["title"] == "Renamed"
    assert kept["env_key"] == "deadeye-2"
    assert _as_dict(kept["loaded_build"])["name"] == "Bow Build V2"

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE sessions SET loaded_build_json = ? WHERE id = ?",
            ("{broken", sid_pos),
        )
    assert store.get_latest_build_for_env("deadeye-2") is None

    def _return_none(
        session_id: str,
        include_messages: bool = True,
        include_build: bool = True,
    ) -> dict[str, object] | None:
        del session_id, include_messages, include_build
        return None

    monkeypatch.setattr(store, "get_session", _return_none)
    with pytest.raises(RuntimeError, match="Failed to load newly created session"):
        store.create_session("Broken Load")


def test_append_message_and_merge_auto_memory_branches(tmp_path: Path) -> None:
    db_path = tmp_path / "msg_mem.db"
    store = SessionStore(db_path=db_path)
    assert store.merge_auto_memory("missing-id", class_name="Monk") is None

    created = store.create_session("New Build Session", character_memory=default_character_memory())
    sid = str(created["id"])

    store.append_message(
        sid,
        "assistant",
        "Answer",
        [{"title": "Guide", "url": "https://example.test", "domain": "example.test"}],
        [{"label": "Ring", "delta": 12.5}],
        ["checking"],
        {"nodes": [1, 2]},
    )
    msgs = store.get_messages(sid)
    assert len(msgs) == 1
    assert _as_dict(_as_list(msgs[0]["comparisons"])[0])["label"] == "Ring"
    assert _as_list(msgs[0]["statuses"]) == ["checking"]
    assert _as_dict(msgs[0]["passive_plan"])["nodes"] == [1, 2]

    malformed_mem: dict[str, object] = {
        "class_name": "",
        "ascendancy": "",
        "passive_nodes": "not-a-list",
        "equipped_items": ["skip-me", {"name": "Storm Song", "rarity": "Rare", "mods": ["+10% Life"]}],
    }
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE sessions SET character_memory = ? WHERE id = ?",
            (json.dumps(malformed_mem), sid),
        )

    first = store.merge_auto_memory(
        sid,
        class_name="Monk",
        ascendancy="Invoker",
        passive_nodes=["Alpha", "Beta", "alpha"],
        user_text_for_title="Monk quarterstaff build",
    )
    assert first is not None
    assert first["title"] == "Monk quarterstaff build"
    first_mem = _as_dict(first["character_memory"])
    assert _as_list(first_mem["passive_nodes"]) == ["Alpha", "Beta"]

    unchanged = store.merge_auto_memory(
        sid,
        class_name="Witch",
        ascendancy="Infernalist",
        passive_nodes=["BETA"],
        user_text_for_title="Should not overwrite custom title",
    )
    assert unchanged is not None
    assert unchanged["title"] == "Monk quarterstaff build"
    assert _as_dict(unchanged["character_memory"])["class_name"] == "Monk"

    replaced = store.merge_auto_memory(
        sid,
        parsed_items=[
            {"name": "Storm Song", "rarity": "Unique", "mods": ["+20% Life"]},
            {"base_type": "Sapphire Ring"},
        ],
    )
    assert replaced is not None
    equipped = _as_list(_as_dict(replaced["character_memory"])["equipped_items"])
    assert len(equipped) == 2
    assert _as_dict(equipped[0])["rarity"] == "Unique"
    assert _as_dict(equipped[1])["name"] == "Sapphire Ring"
