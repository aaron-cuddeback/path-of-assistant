"""The Settings dialog's saved choices, write-only Gemini key, and price-check switch."""

from __future__ import annotations

import json
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import app_settings
from app.config import Settings
from app.tools import trade_price


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.delenv(trade_price.ENABLE_ENV, raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(trade_price, "ENV_FILE", tmp_path / "no.env")
    monkeypatch.setattr(trade_price, "SETTINGS_FILE", tmp_path / "data" / "app_settings.json")
    cfg = Settings(_env_file=None, cli_provider="gemini")
    monkeypatch.setattr(app_settings, "get_settings", lambda: cfg)
    monkeypatch.setattr("app.ai.mcp_chat.get_settings", lambda: cfg)
    app = FastAPI()
    app.include_router(app_settings.router)
    return TestClient(app)


def test_price_check_is_off_until_switched_on_and_the_choice_is_saved(client):
    first = client.get("/api/settings").json()["trade_price_check"]
    assert first["enabled"] is False and first["source"] == "default" and first["locked"] is False
    assert "undocumented" in first["risk_note"] and "risk is yours" in first["risk_note"]

    on = client.put("/api/settings", json={"trade_price_check_enabled": True}).json()["trade_price_check"]
    assert on["enabled"] is True and on["source"] == "settings"
    assert json.loads(trade_price.SETTINGS_FILE.read_text(encoding="utf-8")) == {"trade_price_check_enabled": True}
    assert trade_price.price_check_enabled() is True

    off = client.put("/api/settings", json={"trade_price_check_enabled": False}).json()["trade_price_check"]
    assert off["enabled"] is False and off["source"] == "settings"
    assert trade_price.price_check_enabled() is False


def test_saved_choice_wins_over_the_env_file(client, tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("TRADE_PRICE_CHECK_ENABLED=true\n", encoding="utf-8")
    monkeypatch.setattr(trade_price, "ENV_FILE", env_file)
    assert trade_price.price_check_status() == {"enabled": True, "source": "env_file"}

    client.put("/api/settings", json={"trade_price_check_enabled": False})
    assert trade_price.price_check_status() == {"enabled": False, "source": "settings"}


def test_environment_variable_locks_the_switch(client, monkeypatch):
    monkeypatch.setenv(trade_price.ENABLE_ENV, "false")
    state = client.get("/api/settings").json()["trade_price_check"]
    assert state == {**state, "enabled": False, "source": "environment", "locked": True}

    res = client.put("/api/settings", json={"trade_price_check_enabled": True})
    assert res.status_code == 409 and trade_price.ENABLE_ENV in res.json()["detail"]
    assert not trade_price.SETTINGS_FILE.exists()


def test_saving_keeps_other_keys_and_survives_a_corrupt_file(client):
    trade_price.SETTINGS_FILE.parent.mkdir(parents=True)
    trade_price.SETTINGS_FILE.write_text('{"something_else": 1}', encoding="utf-8")
    client.put("/api/settings", json={"trade_price_check_enabled": True})
    assert json.loads(trade_price.SETTINGS_FILE.read_text(encoding="utf-8")) == {
        "something_else": 1,
        "trade_price_check_enabled": True,
    }

    trade_price.SETTINGS_FILE.write_text("{not json", encoding="utf-8")
    assert trade_price.price_check_enabled() is False
    client.put("/api/settings", json={"trade_price_check_enabled": True})
    assert trade_price.price_check_enabled() is True


def test_open_in_app_window_defaults_true_and_persists(client):
    assert client.get("/api/settings").json()["open_in_app_window"] is True
    off = client.put("/api/settings", json={"open_in_app_window": False}).json()
    assert off["open_in_app_window"] is False
    assert client.put("/api/settings", json={"open_in_app_window": True}).json()["open_in_app_window"] is True


def test_gemini_api_key_is_write_only_and_stored_outside_settings_json(client):
    initial = client.get("/api/settings").json()
    assert initial["gemini"] == {"configured": False, "source": "none"}

    secret = "fake-unit-test-gemini-key-xyz"
    put_res = client.put("/api/settings", json={"gemini_api_key": secret})
    assert put_res.status_code == 200
    assert secret not in put_res.text
    assert put_res.json()["gemini"] == {"configured": True, "source": "settings"}

    get_res = client.get("/api/settings")
    assert secret not in get_res.text
    assert get_res.json()["gemini"] == {"configured": True, "source": "settings"}

    if trade_price.SETTINGS_FILE.exists():
        assert secret not in trade_price.SETTINGS_FILE.read_text(encoding="utf-8")

    key_file = trade_price.SETTINGS_FILE.parent / "gemini_key"
    assert key_file.is_file()
    if sys.platform == "win32":
        raw = key_file.read_bytes()
        assert raw.startswith(b"dpapi-v1:")
        assert secret.encode("utf-8") not in raw
    else:
        assert (key_file.stat().st_mode & 0o777) == 0o600

    cleared = client.put("/api/settings", json={"gemini_api_key": ""})
    assert cleared.status_code == 200
    assert cleared.json()["gemini"] == {"configured": False, "source": "none"}
    assert not key_file.exists()


def test_gemini_model_allowlist_is_enforced(client):
    ok = client.put("/api/settings", json={"cli_model": {"cli": "gemini", "model": "gemini-3.5-flash"}})
    assert ok.status_code == 200
    assert ok.json()["cli"]["models"] == {"gemini": "gemini-3.5-flash"}

    assert client.put("/api/settings", json={"cli_model": {"cli": "claude", "model": "opus"}}).status_code == 422
    assert client.put("/api/settings", json={"cli_model": {"cli": "gemini", "model": "--flag"}}).status_code == 422
    assert client.put("/api/settings", json={"cli_model": {"cli": "gemini", "model": "gpt-4o"}}).status_code == 422

    reset = client.put("/api/settings", json={"cli_model": {"cli": "gemini", "model": ""}})
    assert reset.status_code == 200
    assert reset.json()["cli"]["models"] == {}
