"""Tests verifying the fail-closed disabled updater and preserved is_protected_path rules."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from app import updater
from app.main import app


def test_is_protected_path_covers_secrets_tokens_and_quarantine() -> None:
    assert updater.is_protected_path("backend/.env") is True
    assert updater.is_protected_path("backend/data/sessions.db") is True
    assert updater.is_protected_path("backend/data/server_token") is True
    assert updater.is_protected_path("backend/data/.server_token.1234.tmp") is True
    assert updater.is_protected_path("backend/data/.app_settings.json.1234.tmp") is True
    assert updater.is_protected_path("backend/data/gemini_key") is True
    assert updater.is_protected_path("backend/data/.gemini_key.1234.tmp") is True
    assert updater.is_protected_path(".quarantine/agent-configs/CLAUDE.md") is True
    assert updater.is_protected_path(".agents/skills/verify-path-of-assistant/SKILL.md") is True
    assert updater.is_protected_path(".claude/skills/poe2-oracle/SKILL.md") is True
    assert updater.is_protected_path("backend/app/main.py") is False


def test_updater_functions_fail_closed(tmp_path: Path) -> None:
    status = asyncio.run(updater.check_update_status("1.8.8", force=True))
    applied = asyncio.run(updater.apply_update("1.8.8", root=tmp_path))
    restarted = updater.trigger_restart(tmp_path)
    assert status["status"] == "disabled" and status["update_available"] is False
    assert applied["status"] == "disabled" and applied["restart_required"] is False
    assert restarted["status"] == "disabled"
    assert updater.schedule_update_on_close("1.8.8") is False
    assert updater.cancel_update_on_close() is False
    assert list(tmp_path.iterdir()) == []


def test_update_endpoints_return_disabled_and_410() -> None:
    client = TestClient(app)
    r_status = client.get("/api/update/status")
    assert r_status.status_code == 200
    assert r_status.json()["status"] == "disabled"
    assert r_status.json()["update_available"] is False

    for path in ("/api/update", "/api/update/restart", "/api/update/on-close"):
        r = client.post(path)
        assert r.status_code == 410, f"{path} returned {r.status_code}"
        assert "disabled" in r.json()["detail"].lower()
