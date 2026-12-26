"""Tests for UI language settings and official PoE 2 game-text localization tables."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import app_settings
from app.config import Settings
from app.item_text_table import (
    load_gem_table,
    load_passive_table,
    load_reverse_table,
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

    for lang in ("tr", "de", "fr", "es", "pt", "ru", "ja", "ko", "zh-TW", "en"):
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
    assert rev.localize_stat("+(50-69) to maximum Life") == "Maksimum cana +(50-69)"
    assert rev.localize_stat("Bonded: +40 to maximum Life") == "Bağlı: Maksimum cana +40"
    assert rev.localize_stat("Evasion: 223") == "Kaçınma: 223"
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


def test_korean_ui_table_has_every_english_key_and_placeholder():
    source = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "i18n.tsx"
    if not source.is_file():
        pytest.skip("frontend sources are not in this checkout")
    text = source.read_text(encoding="utf-8")

    def table(start: str, end: str) -> dict[str, str]:
        body = text.split(start, 1)[1].split(end, 1)[0]
        entries = re.findall(r'^\s*"([a-z_.]+)":\s*"((?:[^"\\]|\\.)*)"', body, re.MULTILINE)
        assert len(entries) == len({key for key, _ in entries}), "duplicate key"
        return dict(entries)

    en = table("const EN = {", "\n} as const;")
    ko = table("\n  ko: {", "\n  },")
    assert len(en) > 100
    assert ko.keys() == en.keys()
    for key, value in en.items():
        assert ko[key].strip(), key
        assert sorted(re.findall(r"\{\w+\}", ko[key])) == sorted(re.findall(r"\{\w+\}", value)), key


def test_german_and_russian_item_tables_translate_names_and_stats():
    de, ru = load_reverse_table("de"), load_reverse_table("ru")
    assert de.localize_stat("+42 to Strength") == "+42 zu Stärke"
    assert ru.localize_stat("+42 to Strength") == "+42 к силе"
    for table in (de, ru):
        assert table.localize_name("Shortbow") != "Shortbow"


def test_localize_endpoint_covers_items_classes_and_passives():
    from app.main import app

    body = TestClient(app).post(
        "/api/i18n/localize",
        json={
            "lang": "tr",
            "names": [
                "Shortbow",
                "Breach Ring",
                "Soul Tether",
                "Storm Call",
                "Ancient Aegis",
                "Ground Slam",
                "Storm Leash",
                "Rapture Nails, Shortbow",
                "UnknownRareWord, Shortbow",
                "Ranger",
                "Deadeye",
                "Chaos Inoculation",
                "Path of Building",
            ],
            "stats": ["+42 to maximum Life", "4% increased Movement Speed"],
        },
    ).json()
    assert body["names"]["Shortbow"] == "Kısa Yay"
    assert body["names"]["Breach Ring"] == "Yarık Yüzüğü"
    assert body["names"]["Soul Tether"] == "Ruh Zinciri"
    assert body["names"]["Storm Call"] == "Fırtına Çağrısı"
    assert body["names"]["Ancient Aegis"] == "Antik Siper"
    assert body["names"]["Ground Slam"] != "Ground Slam"
    assert body["names"]["Storm Leash"] == "Fırtına Tasma"
    assert body["names"]["Rapture Nails, Shortbow"] == "Galeyan Tırnak, Kısa Yay"
    assert body["names"]["UnknownRareWord, Shortbow"] == "UnknownRareWord, Kısa Yay"
    assert body["names"]["Chaos Inoculation"] == "Kaos Aşısı"
    assert body["names"]["Ranger"] and body["names"]["Deadeye"]
    assert "Path of Building" not in body["names"]
    assert set(body["stats"]) == {"+42 to maximum Life", "4% increased Movement Speed"}


def test_ui_message_table_covers_the_texts_the_server_sends():
    """serverText() in the UI looks English server texts up in messages.ts: a reworded one would stay English."""
    from app.item_compare import CHARACTER_UNAVAILABLE_MESSAGES, SLOT_LABELS
    from app.item_parser import NOT_AN_ITEM_MESSAGE
    from app.item_ratings import _IMPACT_STATS, _RATINGS
    from app.item_upgrades import _COMPARE_STATS, _advice
    from app.mobalytics_parser import MOBALYTICS_BLOCKED_MESSAGE
    from app.pob_parser import POB_SLOT_MAP, POB_SWAP_SLOT_MAP
    from app.app_settings import PRICE_CHECK_RISK_NOTE
    from app.updater import RESTART_MESSAGE

    source = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "messages.ts"
    if not source.is_file():
        pytest.skip("frontend sources are not in this checkout")
    rows = [
        [json.loads(f'"{cell}"') for cell in re.findall(r'"((?:[^"\\]|\\.)*)"', body)]
        for body in re.findall(r'^\s*"srv\.\w+":\s*\[(.*?)\],\s*$', source.read_text(encoding="utf-8"), re.M | re.S)
    ]
    assert len(rows) > 100
    for row in rows:
        assert len(row) == 10, row[0]
        for cell in row[1:]:
            assert sorted(re.findall(r"\{\w+\}", cell)) == sorted(re.findall(r"\{\w+\}", row[0])), cell
    patterns = [
        re.compile("(.+?)".join(re.escape(part) for part in re.split(r"\{\w+\}", row[0])), re.S) for row in rows
    ]

    sent = {
        *SLOT_LABELS.values(), *POB_SLOT_MAP, *(label for _, label in POB_SWAP_SLOT_MAP.values()),
        *(name for _, name in _RATINGS), *(stat[1] for stat in _IMPACT_STATS), *(stat[1] for stat in _COMPARE_STATS),
        "Move speed", "Equipped", "Unmatched",
        *(text for code, text in CHARACTER_UNAVAILABLE_MESSAGES.items() if code != "luajit_not_installed"),
        PRICE_CHECK_RISK_NOTE, RESTART_MESSAGE, NOT_AN_ITEM_MESSAGE, MOBALYTICS_BLOCKED_MESSAGE,
        _advice(50, None, None)["text"],
    }
    missing = [text for text in sorted(sent) if not any(p.fullmatch(text) for p in patterns)]
    assert missing == []


@pytest.mark.parametrize(
    ("lang", "name", "expected"),
    [
        ("tr", "Storm Leash", "Fırtına Tasma"),  # as a Turkish client copies it
        ("tr", "Rapture Nails, Shortbow", "Galeyan Tırnak, Kısa Yay"),
        ("tr", "Sunny Topaz Charm of the Continuous", "Kesintisizlik Güneşli Topaz Tılsımı"),
        ("de", "Sunny Topaz Charm", "Sonnige Topas-Phiole"),  # the adjective follows the base's gender
        ("de", "Abundant Colossal Life Flask of the Practitioner", "Ergiebiges Kolossales Lebensfläschchen des Praktikers"),
        ("ru", "Woe Palm", "Скорбные ладони"),
        ("tr", "Storm Building", None),
        ("tr", "Unknownish Topaz Charm", None),
        ("en", "Storm Leash", None),
    ],
)
def test_rare_and_magic_names_use_the_games_words_and_formats(lang, name, expected):
    from app.item_text_table import localize_item_name

    assert localize_item_name(lang, name) == expected
