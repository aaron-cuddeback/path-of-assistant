"""Wiki Cargo text clean-up, the Mobalytics block message, the PoB link error and CLI stat prefixes."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

from app import mobalytics_parser, pob_parser
from app.tools import wiki

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import poe2_tool  # noqa: E402


# --- wiki: Cargo returns names and markup HTML-escaped --------------------------------------
def _cargo(monkeypatch, rows):
    async def fake(*_args, **_kwargs):
        return rows

    monkeypatch.setattr(wiki, "_run_cargo_query", fake)


def test_cargo_item_names_and_urls_are_unescaped(monkeypatch):
    _cargo(monkeypatch, [{
        "name": "Atziri&#039;s Disdain",
        "class": "Helmets",
        "rarity": "Unique",
        "base item": "Gold Circlet",
        "stat text": "+(40-60) to maximum Life&lt;br&gt;(10-15)% increased Rarity of Items found&lt;br /&gt;"
                     "&lt;span class=&quot;tc -value&quot;&gt;25%&lt;/span&gt; of Damage taken bypasses Energy Shield",
        "explicit stat text": "Fire &amp; Cold",
    }])
    out = asyncio.run(wiki.query_poe2_items(name="Atziri's Disdain"))
    item = out["items"][0]
    assert item["name"] == "Atziri's Disdain"
    assert item["url"] == "https://www.poe2wiki.net/wiki/Atziri%27s_Disdain"
    assert "&" not in item["url"] and "%26" not in item["url"]
    assert item["stats"].split("\n") == [
        "+(40-60) to maximum Life",
        "(10-15)% increased Rarity of Items found",
        "25% of Damage taken bypasses Energy Shield",
    ]
    assert item["explicit"] == "Fire & Cold"
    assert item["class"] == "Helmets"


def test_cargo_skill_and_passive_text_is_unescaped(monkeypatch):
    _cargo(monkeypatch, [{"active skill name": "Kitava&#039;s Thirst", "description": "Line one&lt;br&gt;Line two"}])
    skill = asyncio.run(wiki.query_poe2_skills(name="Kitava"))["skills"][0]
    assert skill["name"] == "Kitava's Thirst" and skill["url"].endswith("/Kitava%27s_Thirst")
    assert skill["description"] == "Line one\nLine two"
    _cargo(monkeypatch, [{"name": "Giant&#039;s Blood", "stat text": "A<br>B", "is keystone": "1"}])
    passive = asyncio.run(wiki.query_poe2_passives(name="Giant"))["passives"][0]
    assert passive["name"] == "Giant's Blood" and passive["stats"] == "A\nB" and passive["is_keystone"] is True


# --- Mobalytics: a bot challenge is reported as what it is, never worked around ------------
class _NoCache:
    def make_key(self, *parts):
        return ":".join(parts)

    async def get(self, _key):
        return None

    async def set(self, _key, _value):
        raise AssertionError("a failed fetch must not be cached")


def _mobalytics_answers(monkeypatch, response: httpx.Response) -> list[dict]:
    seen: list[dict] = []

    class Client:
        def __init__(self, *_args, **kwargs):
            seen.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def get(self, url):
            response.request = httpx.Request("GET", url)
            return response

    monkeypatch.setattr(mobalytics_parser.httpx, "AsyncClient", Client)
    monkeypatch.setattr(mobalytics_parser, "cache", _NoCache())
    return seen


URL = "https://mobalytics.gg/poe-2/builds/some-build"


@pytest.mark.parametrize("response", [
    httpx.Response(403, headers={"cf-mitigated": "challenge"}, text="<html></html>"),
    httpx.Response(403, text="<html><title>Just a moment...</title><script src='/cdn-cgi/challenge-platform/x.js'></script>"),
    httpx.Response(503, headers={"server": "cloudflare"}, text="<title>Just a moment...</title>"),
    httpx.Response(403, headers={"server": "cloudflare"}, text="Forbidden"),
])
def test_mobalytics_bot_challenge_gives_an_honest_message(monkeypatch, response):
    seen = _mobalytics_answers(monkeypatch, response)
    with pytest.raises(mobalytics_parser.MobalyticsBlockedError) as err:
        asyncio.run(mobalytics_parser.fetch_and_parse_mobalytics_build(URL))
    message = str(err.value)
    assert "blocking automated requests" in message
    assert "pobb.in" in message and "share code" in message and "local" in message
    assert len(seen) == 1  # one request, no second attempt with other headers
    # main.py turns anything that is not a ValueError into a 502 that carries this message.
    assert not isinstance(err.value, ValueError)


def test_mobalytics_ordinary_http_errors_are_not_called_a_block(monkeypatch):
    _mobalytics_answers(monkeypatch, httpx.Response(404, text="Not found"))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(mobalytics_parser.fetch_and_parse_mobalytics_build(URL))
    _mobalytics_answers(monkeypatch, httpx.Response(503, text="Service unavailable"))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(mobalytics_parser.fetch_and_parse_mobalytics_build(URL))


# --- PoB link error is English ---------------------------------------------------------------
def test_disallowed_pob_host_error_is_english():
    with pytest.raises(ValueError) as err:
        asyncio.run(pob_parser._resolve_raw_code("https://evil.example/abc"))
    assert str(err.value) == "Only pobb.in and pastebin.com links are supported."


# --- CLI ---------------------------------------------------------------------------------------
def test_cli_stat_type_prefix():
    assert poe2_tool.split_stat_type("pseudo:+60 total maximum Life") == {"text": "+60 total maximum Life", "type": "pseudo"}
    assert poe2_tool.split_stat_type("Implicit: +30 to maximum Life") == {"text": "+30 to maximum Life", "type": "implicit"}
    assert poe2_tool.split_stat_type("rune:+12% to Fire Resistance")["type"] == "rune"
    assert poe2_tool.split_stat_type("sanctum:+5% to All Resistances")["type"] == "sanctum"
    # Not a stat type: the colon belongs to the mod line.
    assert poe2_tool.split_stat_type("Grants Skill: Level 10 Spark") == "Grants Skill: Level 10 Spark"
    assert poe2_tool.split_stat_type("+80 to maximum Life") == "+80 to maximum Life"
    assert poe2_tool.split_stat_type("explicit.stat_3299347043") == "explicit.stat_3299347043"


def _run_cli(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["poe2_tool.py", *argv])
    poe2_tool.main()
    return json.loads(capsys.readouterr().out)


def test_cli_trade_link_passes_types_and_max_filters(monkeypatch, capsys):
    specs: list[dict] = []

    async def fake(spec):
        specs.append(spec)
        return {"url": "x"}

    monkeypatch.setattr(poe2_tool, "build_trade_search_link", fake)
    _run_cli(
        monkeypatch, capsys, "trade-link", "--category", "bow", "--min-crit", "7", "--max-pdps", "600",
        "--max-rune-sockets", "2", "--min-block", "20",
        "--stat", "implicit:+30 to maximum Life", "--stat", "+80 to maximum Life", "--stat", "rune:+12% to Fire Resistance",
    )
    spec = specs[0]
    assert spec["min_crit"] == 7 and spec["max_pdps"] == 600 and spec["max_rune_sockets"] == 2 and spec["min_block"] == 20
    assert spec["stats"] == [
        {"text": "+30 to maximum Life", "type": "implicit"},
        "+80 to maximum Life",
        {"text": "+12% to Fire Resistance", "type": "rune"},
    ]


def test_cli_tree_search_rejects_an_unknown_class_origin(monkeypatch, capsys):
    out = _run_cli(monkeypatch, capsys, "tree-search", "--query", "life", "--class-origin", "Nobody")
    assert "Unknown class origin 'Nobody'" in out["error"] and "Witch" in out["error"]
    assert "results" not in out
    ok = _run_cli(monkeypatch, capsys, "tree-search", "--query", "Chaos Inoculation", "--class-origin", "witch", "--limit", "1")
    assert "error" not in ok and ok["results"][0]["points_from_start"] > 0


class _CacheHit:
    def __init__(self, value):
        self.value = value

    def make_key(self, *parts):
        return ":".join(str(part) for part in parts)

    async def get(self, _key):
        return self.value

    async def set(self, _key, _value):
        return None


class _JsonClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def get(self, url, params=None):
        self.calls += 1
        request = httpx.Request("GET", url, params=params)
        return httpx.Response(200, json=self.payload, request=request)


def test_wiki_search_ignores_non_object_cache_hit(monkeypatch):
    client = _JsonClient({"query": {"search": [{"title": "Spark", "snippet": "a skill"}]}})
    monkeypatch.setattr(wiki, "cache", _CacheHit(["not-an-object"]))
    monkeypatch.setattr(wiki.httpx, "AsyncClient", lambda *_args, **_kwargs: client)

    result = asyncio.run(wiki.search_poe2_wiki("Spark"))

    assert client.calls == 1
    assert result["cached"] is False
    assert result["query"] == "Spark"
    assert result["results"][0]["title"] == "Spark"


def test_wiki_page_ignores_non_object_cache_hit(monkeypatch):
    client = _JsonClient({"parse": {"title": "Spark", "text": "<p>Spark</p>"}})
    monkeypatch.setattr(wiki, "cache", _CacheHit("cached"))
    monkeypatch.setattr(wiki.httpx, "AsyncClient", lambda *_args, **_kwargs: client)

    result = asyncio.run(wiki.get_poe2_wiki_page("Spark"))

    assert client.calls == 1
    assert result["cached"] is False
    assert result["title"] == "Spark"
    assert "Spark" in result["content"]


def test_cargo_cache_requires_list_of_objects(monkeypatch):
    client = _JsonClient({"cargoquery": [{"title": {"title": "Spark"}}]})
    monkeypatch.setattr(wiki.httpx, "AsyncClient", lambda *_args, **_kwargs: client)

    monkeypatch.setattr(wiki, "cache", _CacheHit(["row"]))
    fetched = asyncio.run(wiki._run_cargo_query("items", "name", "", cache_ns="cargo_items"))
    assert client.calls == 1
    assert fetched == [{"title": "Spark"}]

    client.calls = 0
    monkeypatch.setattr(wiki, "cache", _CacheHit([{"title": "Spark"}]))
    cached = asyncio.run(wiki._run_cargo_query("items", "name", "", cache_ns="cargo_items"))
    assert client.calls == 0
    assert cached == [{"title": "Spark"}]


def test_mobalytics_ignores_non_object_cache_hit(monkeypatch):
    html = (
        '<script>window.__PRELOADED_STATE__ = {"poe2State":{"apollo":{"graphqlV2":{"queries":[]}}}};</script>'
    )
    seen = _mobalytics_answers(monkeypatch, httpx.Response(200, text=html))
    monkeypatch.setattr(mobalytics_parser, "cache", _CacheHit(["not-an-object"]))
    monkeypatch.setattr(
        mobalytics_parser,
        "parse_mobalytics_html",
        lambda _html, url: {"url": url, "name": "Fresh"},
    )

    result = asyncio.run(mobalytics_parser.fetch_and_parse_mobalytics_build(URL))

    assert len(seen) == 1
    assert result == {"url": URL, "name": "Fresh", "cached": False}
