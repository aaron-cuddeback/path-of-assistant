from __future__ import annotations

import ast
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.agent as agent
import app.cli_quota as cli_quota
import app.main as main_mod
from app.sessions import SessionStore


@pytest.fixture
def store(tmp_path, monkeypatch) -> SessionStore:
    s = SessionStore(db_path=tmp_path / "sessions.db")
    monkeypatch.setattr(agent, "session_store", s)
    monkeypatch.setattr(main_mod, "session_store", s)
    return s


def test_answered_requests_are_counted_and_survive_store_errors(store, monkeypatch):
    agent._note_answered_request("gemini", "m1")
    agent._note_answered_request("gemini", "m1")
    agent._note_answered_request("gemini", "m2")
    assert store.cli_request_counts() == [
        {"provider": "gemini", "model": "m1", "today": 2, "week": 2},
        {"provider": "gemini", "model": "m2", "today": 1, "week": 1},
    ]

    def _fail(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(store, "record_cli_request", _fail)
    agent._note_answered_request("gemini", "m1")


def test_counts_cover_today_and_the_last_seven_days(store):
    with store._connect() as conn:
        for days in (2, 8):
            conn.execute("INSERT INTO cli_requests VALUES (?, 'gemini', 'm1')", (time.time() - days * 86400,))
    store.record_cli_request("gemini", "m1")
    assert store.cli_request_counts() == [{"provider": "gemini", "model": "m1", "today": 1, "week": 2}]
    with store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM cli_requests").fetchone()[0] == 2


def test_usage_endpoints_and_cooldown_stub(store):
    store.record_cli_request("gemini", "m1")
    assert agent.active_quota_cooldowns() == []
    client = TestClient(main_mod.app)
    body = client.get("/api/usage").json()
    assert body == {
        "requests": [{"provider": "gemini", "model": "m1", "today": 1, "week": 1}],
        "cooldowns": [],
    }
    assert client.delete("/api/usage").json() == {"cleared": True}
    assert client.get("/api/usage").json() == {"requests": [], "cooldowns": []}


@pytest.mark.parametrize("provider", ["agy", "gemini", "claude"])
def test_cli_quota_stub_returns_empty_with_no_subprocess(provider):
    assert cli_quota.cli_quota(provider) == []
    resp = TestClient(main_mod.app).get(f"/api/usage/quota?cli={provider}")
    if provider == "gemini":
        assert resp.status_code == 200
        assert resp.json() == {"groups": [], "unavailable": False}
    else:
        assert resp.status_code == 422


def test_cli_quota_module_has_zero_subprocess_imports():
    source = Path(cli_quota.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
    assert "subprocess" not in imports
    assert "os" not in imports
