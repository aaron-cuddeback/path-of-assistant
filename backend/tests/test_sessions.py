import sqlite3
from pathlib import Path

from app.sessions import SessionStore


def test_session_persistence_and_auto_memory(tmp_path: Path):
    store = SessionStore(db_path=tmp_path / "test_sessions.db")
    created = store.create_session("New Build Session")
    sid = created["id"]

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
    mem = updated["character_memory"]
    assert mem["class_name"] == "Ranger"
    assert mem["ascendancy"] == "Deadeye"
    assert "Feathered Fletching" in mem["passive_nodes"]
    assert len(mem["equipped_items"]) == 1
    assert mem["equipped_items"][0]["name"] == "Storm Song"

    store.append_message(sid, "user", "Hello")
    store.append_message(sid, "assistant", "Hi there", sources=[{"title": "Wiki", "url": "https://poe2wiki.net", "domain": "poe2wiki.net"}])

    reloaded = store.get_session(sid, include_messages=True)
    assert reloaded is not None
    assert len(reloaded["messages"]) == 2
    assert reloaded["messages"][1]["sources"][0]["domain"] == "poe2wiki.net"


def test_non_object_stored_build_loads_as_none(tmp_path: Path):
    store = SessionStore(db_path=tmp_path / "test_sessions.db")
    created = store.create_session("Array Build")
    sid = created["id"]
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE sessions SET loaded_build_json = ? WHERE id = ?", ("[]", sid))
    reloaded = store.get_session(sid, include_messages=False, include_build=True)
    assert reloaded is not None
    assert reloaded["loaded_build"] is None


def test_non_object_guide_json_returns_none(tmp_path: Path):
    store = SessionStore(db_path=tmp_path / "test_sessions.db")
    created = store.create_session("Array Guide")
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO build_guides (owner, guide_json) VALUES (?, ?)",
            (f"session:{created['id']}", "[]"),
        )
    assert store.get_guide(created) is None
