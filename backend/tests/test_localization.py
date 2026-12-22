"""Tests for UI language settings and official PoE 2 game-text localization tables."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import app_settings
from app.config import Settings
from app.item_text_table import (
    _load_gem_text_file,
    _load_passive_text_file,
    load_gem_table,
    load_passive_table,
    load_reverse_table,
    load_table,
)
from app.tools import trade_price


@pytest.fixture
def settings_client(monkeypatch, tmp_path):
    monkeypatch.setattr(trade_price, "ENV_FILE", tmp_path / "no.env")
    monkeypatch.setattr(trade_price, "SETTINGS_FILE", tmp_path / "data" / "app_settings.json")
    cli = Settings(_env_file=None, cli_provider="agy", cli_fallback_provider="claude")
    monkeypatch.setattr(app_settings, "get_settings", lambda: cli)
    app = FastAPI()
    app.include_router(app_settings.router)
    return TestClient(app)


def test_ui_language_defaults_to_en_persists_and_rejects_invalid(settings_client):
    assert settings_client.get("/api/settings").json()["ui_language"] == "en"

    for lang in ("tr", "de", "fr", "es", "pt", "ru", "ja", "zh-TW", "en"):
        res = settings_client.put("/api/settings", json={"ui_language": lang})
        assert res.status_code == 200
        assert res.json()["ui_language"] == lang
        assert json.loads(trade_price.SETTINGS_FILE.read_text(encoding="utf-8"))["ui_language"] == lang

    for bad in ("xx", "", "TR", "../turkish", "en; rm -rf"):
        res = settings_client.put("/api/settings", json={"ui_language": bad})
        assert res.status_code == 422


def test_reverse_item_text_table_turkish_names_stats_and_tags():
    rev = load_reverse_table("tr")
    assert rev is not None

    assert rev.localize_name("Bramblejack") == "Dikenyaka"
    assert rev.localize_name("Shortbow") == "Kısa Yay"
    assert rev.localize_name("Storm Rune") == "Fırtına Rünü"
    assert rev.localize_name("Lightning Arrow") == "Yıldırım Oku"
    assert rev.localize_name("Rapture Nails, Shortbow") == "Rapture Nails, Kısa Yay"
    assert rev.localize_name("NonExistentBase999") == "NonExistentBase999"

    assert rev.localize_stat("+42 to maximum Life") == "Maksimum cana +42"
    assert rev.localize_stat("12% increased Attack Speed (rune)") == "Saldırı hızında %12 artış (rune)"
    assert rev.localize_stat("Cannot Evade Enemy Attacks") == "Düşman saldırılarından kaçınılamaz"
    assert rev.localize_stat("Unknown stat line 123") == "Unknown stat line 123"


def test_reverse_table_path_traversal_and_english_return_none():
    assert load_reverse_table("en") is None
    assert load_reverse_table("../../../etc/passwd") is None
    assert load_reverse_table("") is None


def test_passive_localization_table_names_and_stats():
    pt = load_passive_table("tr")
    assert pt is not None
    assert pt.localize_name("Vile Wounds") == "Habis Yaralar"
    assert pt.localize_name("Chaos Inoculation") == "Kaos Aşısı"
    assert pt.localize_name("Harness the Elements") == "Elementlere Hükmet"
    assert pt.localize_stat("+10 to Dexterity") == "Çevikliğe +10"
    assert pt.localize_stat("4% increased Movement Speed") == "%4 hareket hızı artışı"

    # Non-Turkish languages also present in passive_text.json
    assert load_passive_table("de") is not None
    assert load_passive_table("ja") is not None
    assert load_passive_table("en") is None


def test_gem_localization_table_names_tiers_and_descriptions():
    gt = load_gem_table("tr")
    assert gt is not None
    assert gt.localize_name("Lightning Arrow") == "Yıldırım Oku"
    assert gt.localize_name("Rapid Attacks I") == "Seri Saldırılar I"
    # Roman-tier fallback when exact tiered name isn't in the table
    assert gt.localize_name("Lightning Arrow II") == "Yıldırım Oku II"
    desc = gt.localize_description(
        "Fire a charged arrow at the target. On hitting an enemy or wall, the arrow will fire Chaining Lightning beams at nearby enemies."
    )
    assert "Hedefe yüklü bir ok" in desc
    assert gt.localize_stat("Cost: 6 Mana") == "Bedel: 6 Mana"
    assert load_gem_table("en") is None


def test_item_text_loaders_reject_non_object_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import item_text_table as tables

    (tmp_path / "item_text_turkish.json").write_text("[]", encoding="utf-8")
    (tmp_path / "passive_text.json").write_text("[]", encoding="utf-8")
    (tmp_path / "gem_text.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(tables, "DATA_DIR", tmp_path)
    load_table.cache_clear()
    load_reverse_table.cache_clear()
    _load_passive_text_file.cache_clear()
    _load_gem_text_file.cache_clear()
    try:
        assert load_table("turkish") is None
        assert load_reverse_table("tr") is None
        assert _load_passive_text_file() == {}
        assert _load_gem_text_file() == {}
    finally:
        load_table.cache_clear()
        load_reverse_table.cache_clear()
        _load_passive_text_file.cache_clear()
        _load_gem_text_file.cache_clear()


def test_item_text_table_drops_invalid_nested_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import item_text_table as tables

    (tmp_path / "item_text_turkish.json").write_text(
        '{"language": 1, "stats": "nope", "item_classes": []}',
        encoding="utf-8",
    )
    monkeypatch.setattr(tables, "DATA_DIR", tmp_path)
    load_table.cache_clear()
    try:
        table = load_table("turkish")
        assert table is not None
        assert table.language == ""
        assert table.templates == []
        assert table.item_classes == {}
    finally:
        load_table.cache_clear()


def test_passive_table_drops_invalid_nested_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import item_text_table as tables

    (tmp_path / "passive_text.json").write_text(
        '{"tr": {"names": [], "stats": "nope"}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(tables, "DATA_DIR", tmp_path)
    load_passive_table.cache_clear()
    load_reverse_table.cache_clear()
    _load_passive_text_file.cache_clear()
    try:
        table = load_passive_table("tr")
        assert table is not None
        assert table.names == {}
        assert table.templates == []
    finally:
        load_passive_table.cache_clear()
        load_reverse_table.cache_clear()
        _load_passive_text_file.cache_clear()


def test_gem_table_drops_invalid_nested_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import item_text_table as tables

    (tmp_path / "gem_text.json").write_text(
        '{"tr": {"names": [], "descriptions": "nope", "stats": {}}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(tables, "DATA_DIR", tmp_path)
    load_gem_table.cache_clear()
    load_reverse_table.cache_clear()
    _load_gem_text_file.cache_clear()
    try:
        table = load_gem_table("tr")
        assert table is not None
        assert table.names == {}
        assert table.descriptions == {}
        assert table.templates == []
    finally:
        load_gem_table.cache_clear()
        load_reverse_table.cache_clear()
        _load_gem_text_file.cache_clear()
