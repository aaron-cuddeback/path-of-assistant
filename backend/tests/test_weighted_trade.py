"""PoB2-weighted trade links: query building, trimming, every fallback, and the real PoB2 generator."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app import pob_parser
from app.agent import _trade_url_is_tool_shaped
from app.pob_engine import BACKEND_DIR, PobEngine, find_pob2_install, pob_engine
from app.tools.trade import build_trade_query, withhold_unknown_league
from app.weighted_trade import (
    MAX_STAT_FILTERS,
    STAT_WEIGHTS,
    build_trade_link,
    pob_slot,
    slot_trade_link,
    weighted_filters,
)

LIFE, FIRE, SPIRIT_A, SPIRIT_B = "explicit.stat_1", "explicit.stat_2", "explicit.stat_3", "explicit.stat_4"
MANY = [f"explicit.stat_{n}" for n in range(100, 140)]
DATA = {
    "leagues": [{"id": "Test League", "realm": "poe2"}, {"id": "Standard", "realm": "poe2"}],
    "stats": [{"id": "explicit", "entries": [
        {"id": LIFE, "text": "# to maximum Life", "type": "explicit"},
        {"id": FIRE, "text": "#% to Fire Resistance", "type": "explicit"},
        {"id": SPIRIT_A, "text": "# to Spirit", "type": "explicit"},
        {"id": SPIRIT_B, "text": "# to Spirit", "type": "explicit"},
        *({"id": sid, "text": f"Mod {sid} #", "type": "explicit"} for sid in MANY),
    ]}],
    "items": [],
    "filters": [{"id": "type_filters", "filters": [{"id": "category", "option": {"options": [
        {"id": "accessory.ring", "text": "Ring"}, {"id": "weapon.bow", "text": "Bow"},
    ]}}]}],
}
FALLBACK = {"category": "ring", "stats": ["+80 to maximum Life"]}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("a weighted link must not touch the network")

    monkeypatch.setattr(httpx.AsyncClient, "send", refuse)


async def _build_link(spec):
    return withhold_unknown_league(build_trade_query(spec, DATA), DATA)


def _answer(mods, minimum=50.0, category="accessory.ring", level=60):
    """What the worker returns: PoB2's query table and its mods, best first."""
    return {
        "ok": True,
        "query": {
            "filters": {
                "type_filters": {"filters": {"category": {"option": category}, "rarity": {"option": "nonunique"}}},
                "misc_filters": {"disabled": False, "filters": {"mirrored": False}},
                "req_filters": {"disabled": False, "filters": {"lvl": {"max": level}}},
            },
            "status": {"option": "available"},
            "stats": [{"type": "weight", "value": {"min": minimum}, "filters": []}, {"type": "and", "filters": []}],
        },
        "mods": [{"id": sid, "text": sid, "weight": weight, "gain": gain} for sid, weight, gain in mods],
    }


def _link(monkeypatch, answer, slot="Ring 1", extra=None, fallback=FALLBACK):
    monkeypatch.setattr(pob_engine, "trade_weights", lambda *_a: answer)
    return asyncio.run(slot_trade_link("<xml/>", slot, extra or {}, fallback, build_link=_build_link))


def test_weighted_query_has_the_format_of_pob2_and_of_the_other_links(monkeypatch):
    out = _link(monkeypatch, _answer([(LIFE, 0.54321, 50.0), (FIRE, 1.4192, 37.0)], minimum=44.6009))
    assert out["link_type"] == "pob2_weighted" and out["unresolved"] == [] and "weighted_unavailable" not in out
    assert out["query"] == {
        "query": {
            "status": {"option": "available"},
            "stats": [{"type": "weight", "value": {"min": 44.6}, "filters": [
                {"id": LIFE, "value": {"weight": 0.543}}, {"id": FIRE, "value": {"weight": 1.42}},
            ]}],
            "filters": {
                "type_filters": {"disabled": False, "filters": {
                    "category": {"option": "accessory.ring"}, "rarity": {"option": "nonunique"},
                }},
                "req_filters": {"disabled": False, "filters": {"lvl": {"max": 60}}},
                "misc_filters": {"disabled": False, "filters": {"mirrored": {"option": "false"}}},
            },
        },
        "sort": {"statgroup.0": "desc"},
    }
    url = urlsplit(out["url"])
    assert url.path == "/trade2/search/poe2/Test%20League"
    assert json.loads(parse_qs(url.query)["q"][0]) == out["query"]
    # The chat must not flag it as a link the model wrote itself
    assert _trade_url_is_tool_shaped(out["url"])
    assert [w["id"] for w in out["weights"]] == [LIFE, FIRE]
    # The trade site refuses a weighted sum without a login
    assert "must be logged in on the trade site" in out["note"]


def test_least_helpful_stats_are_trimmed_and_the_players_own_filters_count(monkeypatch):
    # The weight per point says little: the last one has the highest weight and the smallest gain
    mods = [(sid, 1.0 + i, 100.0 - i) for i, sid in enumerate(MANY)]
    out = _link(monkeypatch, _answer(list(reversed(mods))))
    group = out["query"]["query"]["stats"][0]
    assert [f["id"] for f in group["filters"]] == MANY[:MAX_STAT_FILTERS]

    extra = {"stats": ["+60 to maximum Life", "+30 to Spirit"], "max_price": 5, "price_currency": "divine", "max_level": 40}
    out = _link(monkeypatch, _answer(mods), extra=extra)
    stats = out["query"]["query"]["stats"]
    assert [g["type"] for g in stats] == ["weight", "and", "count"]  # the sort names the first group
    assert sum(len(g["filters"]) for g in stats) == MAX_STAT_FILTERS
    assert stats[1]["filters"][0]["id"] == LIFE and stats[1]["filters"][0]["value"] == {"min": 60}
    filters = out["query"]["query"]["filters"]
    assert filters["trade_filters"]["filters"]["price"] == {"max": 5, "option": "divine"}
    assert filters["req_filters"]["filters"]["lvl"] == {"max": 40}


def test_a_stat_the_trade_site_does_not_know_is_left_out(monkeypatch):
    out = _link(monkeypatch, _answer([("explicit.stat_999", 9.0, 90.0), (LIFE, 0.5, 60.0)]))
    assert [w["id"] for w in out["weights"]] == [LIFE]
    gone = _link(monkeypatch, _answer([("explicit.stat_999", 9.0, 90.0)]))
    assert gone["link_type"] == "mod_filters" and gone["weighted_unavailable"]["code"] == "trade_data_mismatch"
    category = _link(monkeypatch, _answer([(LIFE, 0.5, 60.0)], category="weapon.trap"))
    assert category["weighted_unavailable"]["code"] == "trade_data_mismatch"


def test_a_search_nothing_could_match_is_not_offered():
    assert weighted_filters(_answer([(LIFE, 0.1, 12.6)], minimum=94.0)) is None
    # An item holds six mods: ten small ones do not add up on one item
    assert weighted_filters(_answer([(sid, 1.0, 10.0) for sid in MANY[:10]], minimum=80.0)) is None
    assert weighted_filters(_answer([(sid, 1.0, 10.0) for sid in MANY[:10]], minimum=55.0)) is not None
    # An equipped item that does nothing must not let every item through
    assert weighted_filters(_answer([(LIFE, 0.5, 60.0)], minimum=-20.0))["weighted_sum"]["min"] == 1.0
    for broken in ({}, {"query": {}}, _answer([]), _answer([(LIFE, None, 5.0)]), _answer([(LIFE, 1.0, 5.0)], minimum=None)):
        assert weighted_filters(broken) is None


@pytest.mark.parametrize("answer,code", [
    (None, "engine_error"),
    ({"ok": True, "unavailable": "engine_error", "detail": "attempt to index nil"}, "engine_error"),
    ({"ok": True, "unavailable": "timeout"}, "timeout"),
    ({"ok": True, "unavailable": "missing_data"}, "missing_data"),
    ({"ok": True, "unavailable": "unsupported_slot"}, "unsupported_slot"),
    ({"ok": True, "unavailable": "inactive_weapon_set"}, "inactive_weapon_set"),
    ({"ok": True, "unavailable": "empty_slot"}, "empty_slot"),
    ({"ok": True, "unavailable": "no_weights"}, "no_weights"),
    ({"ok": True, "unavailable": "something new"}, "engine_error"),
])
def test_every_failure_falls_back_to_the_ordinary_link_and_says_so(monkeypatch, answer, code):
    out = _link(monkeypatch, answer)
    assert out["link_type"] == "mod_filters" and out["weighted_unavailable"]["code"] == code
    assert out["weighted_unavailable"]["message"]
    assert out["query"] == build_trade_query(FALLBACK, DATA)["query"]
    assert out["query"]["sort"] == {"price": "asc"} and "weights" not in out
    bare = _link(monkeypatch, answer, fallback=None)
    assert bare["error"] == "weighted_unavailable" and "url" not in bare


def test_no_pob2_a_crash_and_a_flask_fall_back_too(monkeypatch):
    monkeypatch.setattr(pob_engine, "available", lambda: False)
    assert _link(monkeypatch, None)["weighted_unavailable"]["code"] == "engine_unavailable"

    def crash(*_a):
        raise RuntimeError("boom")

    monkeypatch.setattr(pob_engine, "trade_weights", crash)
    out = asyncio.run(slot_trade_link("<xml/>", "Ring 1", {}, FALLBACK, build_link=_build_link))
    assert out["weighted_unavailable"]["code"] == "engine_error" and out["url"]
    # Not even asked
    out = asyncio.run(slot_trade_link("<xml/>", "Flask 1", {}, FALLBACK, build_link=_build_link))
    assert out["weighted_unavailable"]["code"] == "unsupported_slot"


def test_unknown_league_is_reported_once(monkeypatch):
    out = _link(monkeypatch, _answer([(LIFE, 0.5, 60.0)]), extra={"league": "Nope"})
    assert out["error"] == "unknown_league" and "url" not in out


def test_slot_names():
    assert pob_slot("Ring 2") == pob_slot("ring2") == pob_slot("rightRing") == "Ring 2"
    assert pob_slot("weapon 1 swap") == pob_slot("mainHandSwap") == "Weapon 1 Swap"
    assert pob_slot("offHand") == "Weapon 2"
    for unknown in ("ring", "", None, "Charm 1", "flask2", "Jewel 1"):
        assert pob_slot(unknown) is None


def test_trade_link_tool_takes_a_stored_build(monkeypatch, tmp_path):
    build_id = "a" * 40
    (tmp_path / f"{build_id}.xml").write_text("<PathOfBuilding2/>", encoding="utf-8")
    monkeypatch.setattr(pob_parser, "BUILD_XML_CACHE_DIR", tmp_path)
    seen = []
    monkeypatch.setattr(pob_engine, "trade_weights", lambda *a: seen.append(a) or _answer([(LIFE, 0.5, 60.0)]))
    out = asyncio.run(build_trade_link(build_id, "boots", {"max_level": 30}, _build_link))
    assert out["link_type"] == "pob2_weighted"
    assert seen == [("<PathOfBuilding2/>", "Boots", list(STAT_WEIGHTS), 30)]
    monkeypatch.setattr(pob_engine, "trade_weights", lambda *a: {"ok": True, "unavailable": "timeout"})
    # A price alone is not a search
    assert asyncio.run(build_trade_link(build_id, "boots", {"max_price": 5}, _build_link))["error"] == "weighted_unavailable"
    assert asyncio.run(build_trade_link(build_id, "boots", FALLBACK, _build_link))["link_type"] == "mod_filters"
    assert "not stored" in asyncio.run(build_trade_link("b" * 40, "boots", {}, _build_link))["error"]
    assert "error" in asyncio.run(build_trade_link("../secrets", "boots", {}, _build_link))


def test_cli_and_mcp_offer_it_on_the_link_tool_only(monkeypatch, capsys):
    import mcp_server
    from scripts import poe2_tool

    calls = []

    async def fake(build_id, slot, spec, _build):
        calls.append((build_id, slot, spec))
        return {"url": "x"}

    monkeypatch.setattr(poe2_tool, "build_trade_link", fake)
    monkeypatch.setattr(mcp_server, "build_trade_link", fake)
    monkeypatch.setattr(sys, "argv", ["poe2_tool.py", "trade-link", "--id", "abc", "--slot", "Ring 1", "--max-price", "5"])
    poe2_tool.main()
    assert json.loads(capsys.readouterr().out) == {"url": "x"}
    monkeypatch.setattr(sys, "argv", ["poe2_tool.py", "trade-link", "--slot", "Ring 1"])
    poe2_tool.main()
    assert "both" in json.loads(capsys.readouterr().out)["error"]

    asyncio.run(mcp_server.mcp.call_tool(
        "poe2_trade_search_link", {"build": "C:\\x\\pob_builds\\abc.xml", "slot": "Ring 1", "max_price": 5}
    ))
    assert calls == [("abc", "Ring 1", {"max_price": 5})] * 2
    assert asyncio.run(mcp_server.poe2_trade_search_link(slot="Ring 1"))["error"] == "invalid_input"
    props = {}
    for tool in asyncio.run(mcp_server.mcp.list_tools()):
        schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None)
        props[tool.name] = set(schema["properties"])
    assert props["poe2_trade_search_link"] - props["poe2_trade_price"] == {"build", "slot"}


def test_item_upgrade_endpoint_says_which_link_it_gives(monkeypatch):
    from tests.test_item_upgrades import _audit, _fake_pob

    monkeypatch.setattr(main_mod.session_store, "get_session", lambda sid, **_: {"loaded_build": {"url": "pob2-local://x"}})
    monkeypatch.setattr(main_mod, "read_build_xml", lambda _b: "<xml/>")
    monkeypatch.setattr(pob_engine, "audit_items", lambda xml: _audit(20))
    monkeypatch.setattr(pob_engine, "try_mods", lambda xml, slot, variants: _fake_pob(slot, variants))
    monkeypatch.setattr(pob_engine, "trade_weights", lambda *a: _answer([(LIFE, 0.5, 60.0)], level=a[3]))
    monkeypatch.setattr(main_mod, "build_trade_search_link", _build_link)

    def ask():
        with TestClient(main_mod.app) as client:
            return client.post("/api/item-upgrade", json={"session_id": "s1", "slot": "leftRing"}).json()["upgrade"]

    monkeypatch.setattr(main_mod, "find_upgrades", lambda *a: [{
        "slot": "leftRing", "pob_slot": "Ring 1", "mods": [],
        "trade_spec": {"category": "ring", "max_level": 20, "stats": [{"text": "+100 to maximum Life"}], "roll_share": 0.8},
    }])
    upgrade = ask()
    assert upgrade["weighted_unavailable"] is None and "trade_spec" not in upgrade
    # The main link asks for the mods of the card, the second one is PoB2's
    main_query = json.loads(parse_qs(urlsplit(upgrade["trade_url"]).query)["q"][0])
    assert main_query["query"]["stats"][0]["filters"] == [{"id": LIFE, "disabled": False, "value": {"min": 80}}]
    assert main_query["sort"] == {"price": "asc"}
    query = json.loads(parse_qs(urlsplit(upgrade["weighted_trade_url"]).query)["q"][0])["query"]
    assert query["stats"][0]["type"] == "weight" and query["filters"]["req_filters"]["filters"]["lvl"] == {"max": 20}
    monkeypatch.setattr(pob_engine, "trade_weights", lambda *a: None)
    upgrade = ask()
    assert upgrade["weighted_unavailable"]["code"] == "engine_error"
    assert upgrade["trade_url"] and upgrade["weighted_trade_url"] is None


def test_min_matches_asks_for_most_of_the_mods():
    stats = ["+100 to maximum Life", "+30% to Fire Resistance", {"text": "+50 to Spirit"}]
    spec = {"category": "ring", "stats": stats, "min_matches": 2, "roll_share": 0.8}
    out = build_trade_query(spec, DATA)
    assert out["unresolved"] == [] and _trade_url_is_tool_shaped(out["url"])
    group, = out["query"]["query"]["stats"]
    assert group["type"] == "count" and group["value"] == {"min": 2}
    assert [(f["id"], f["value"]["min"]) for f in group["filters"]] == [
        (LIFE, 80), (FIRE, 24), (SPIRIT_A, 40), (SPIRIT_B, 40),
    ]
    # Nothing to choose from: all of them are asked for
    few = build_trade_query({**spec, "stats": stats[:2]}, DATA)["query"]["query"]["stats"]
    assert [g["type"] for g in few] == ["and"]
    assert build_trade_query({**spec, "min_matches": "x"}, DATA)["unresolved"] == ["min_matches: 'x'"]


# --- the real PoB2 -----------------------------------------------------------------------------
_BOW = """Rarity: RARE
Test Bow
Crude Bow
Item Level: 60
Implicits: 0
Adds 10 to 20 Physical Damage"""
_QUIVER = """Rarity: RARE
Test Quiver
Broadhead Quiver
Item Level: 60
Implicits: 0
Adds 1 to 3 Physical Damage to Attacks"""
_RING = """Rarity: RARE
Test Ring {n}
Iron Ring
Item Level: 60
Implicits: 0
+{life} to maximum Life"""


def _build(class_name: str, skill: str, *items: tuple[str, str], second_set: bool = False) -> str:
    texts = "".join(f'<Item id="{i}">{text}</Item>' for i, (_, text) in enumerate(items, 1))
    slots = "".join(f'<Slot name="{slot}" itemId="{i}"/>' for i, (slot, _) in enumerate(items, 1))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
        f'<Build level="60" className="{class_name}" ascendClassName="None" targetVersion="0_1" mainSocketGroup="1"/>'
        f'<Items activeItemSet="1" useSecondWeaponSet="{str(second_set).lower()}">{texts}'
        f'<ItemSet id="1" useSecondWeaponSet="{str(second_set).lower()}">{slots}</ItemSet></Items>'
        '<Skills activeSkillSet="1"><SkillSet id="1"><Skill enabled="true" mainActiveSkill="1">'
        f'<Gem nameSpec="{skill}" level="10" quality="0" enabled="true"/></Skill></SkillSet></Skills>'
        "<Tree/><Config/></PathOfBuilding2>"
    )


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_install_weighs_mods_for_the_build():
    rings = (("Ring 1", _RING.format(n=1, life=20)), ("Ring 2", _RING.format(n=2, life=60)))
    archer = _build("Ranger", "Lightning Arrow", ("Weapon 1", _BOW), *rings)
    caster = _build("Sorceress", "Spark", *rings)
    engine = PobEngine()

    def weigh(xml, slot):
        answer = engine.trade_weights(xml, slot, list(STAT_WEIGHTS))
        assert answer is not None, engine.last_error
        return answer

    def audit(of, xml):
        result = of.audit_items(xml)
        for entry in result["slots"]:
            entry["mods"].sort(key=lambda mod: mod["id"])  # Lua's table order differs between processes
        return result

    def gains(xml, slot):
        return {mod["text"]: mod["gain"] for mod in weigh(xml, slot)["mods"]}

    try:
        before = audit(engine, archer)
        assert before["base"]["CombinedDPS"] > 0, "the test build must deal damage"
        bow = weigh(archer, "Weapon 1")
        assert bow["query"]["filters"]["type_filters"]["filters"]["category"]["option"] == "weapon.bow"
        assert bow["query"]["filters"]["req_filters"]["filters"]["lvl"]["max"] == 60
        assert [f["id"] for f in bow["query"]["stats"][0]["filters"]] == [m["id"] for m in bow["mods"]]
        assert any("Physical Damage" in mod["text"] for mod in bow["mods"][:8])
        assert weighted_filters(bow)["weighted_sum"]["mods"]

        # The same two rings, another build: attack mods against spell mods
        attack, spell = gains(archer, "Ring 1"), gains(caster, "Ring 1")
        assert any("to Attacks" in text for text in attack) and not any("to Attacks" in text for text in spell)
        assert any("Cast Speed" in text for text in spell) and not any("Cast Speed" in text for text in attack)
        # Each ring is replaced on its own, so the one with more life asks for more
        low, high = (weigh(archer, slot)["query"]["stats"][0]["value"]["min"] for slot in ("Ring 1", "Ring 2"))
        assert high > low > 0

        assert weigh(archer, "Weapon 2")["unavailable"] == "empty_slot"
        assert weigh(archer, "Weapon 1 Swap")["unavailable"] == "inactive_weapon_set"
        assert weigh(archer, "No Such Slot")["unavailable"] == "unsupported_slot"

        # Same worker, same loaded build: nothing of the search is left behind
        assert audit(engine, archer) == before
        fresh = PobEngine()
        try:
            assert audit(fresh, archer) == before
            assert fresh.compare_item(archer, _RING.format(n=3, life=90)) == engine.compare_item(
                archer, _RING.format(n=3, life=90)
            )
        finally:
            fresh.shutdown()

        # A quiver is not a second bow, and with the second weapon set active only its slots are weighed
        swapped = _build(
            "Ranger", "Lightning Arrow",
            ("Weapon 1", _BOW), ("Weapon 1 Swap", _BOW), ("Weapon 2 Swap", _QUIVER), second_set=True,
        )
        quiver = weigh(swapped, "Weapon 2 Swap")
        assert quiver["query"]["filters"]["type_filters"]["filters"]["category"]["option"] == "armour.quiver"
        assert weighted_filters(quiver) and weigh(swapped, "Weapon 1 Swap")["mods"]
        assert weigh(swapped, "Weapon 1")["unavailable"] == "inactive_weapon_set"
    finally:
        engine.shutdown()


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_install_gives_up_in_time_and_keeps_working(monkeypatch):
    import app.pob_engine as engine_mod

    xml = _build("Ranger", "Lightning Arrow", ("Weapon 1", _BOW), ("Ring 1", _RING.format(n=1, life=20)))
    engine = PobEngine()
    try:
        monkeypatch.setattr(engine_mod, "TRADE_WEIGHTS_BUDGET_S", 0.0)
        assert engine.trade_weights(xml, "Ring 1", list(STAT_WEIGHTS))["unavailable"] == "timeout"
        monkeypatch.undo()
        assert engine.trade_weights(xml, "Ring 1", list(STAT_WEIGHTS))["mods"]
        assert engine.available()
    finally:
        engine.shutdown()


@pytest.mark.skipif(find_pob2_install() is None, reason="Path of Building 2 is not installed")
def test_real_pob2_install_without_trade_data_downloads_nothing():
    """PoB2's generator would fetch the trade stats and write into the install when its file is missing."""
    code = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from app.pob_engine.worker import boot
lua = boot(Path(sys.argv[2]))
lua.run('''
local open, create = io.open, new
io.open = function(path, ...)
	if path:find("QueryMods") then return nil end
	return open(path, ...)
end
new = function(name, ...)
	if name == "TradeQueryGenerator" then error("the generator was started") end
	return create(name, ...)
end
''')
lua.call("poa_load_build", sys.argv[3])
print(lua.call("poa_trade_weights", json.dumps({"slot": "Ring 1", "stat_weights": []})))
"""
    xml = _build("Ranger", "Lightning Arrow", ("Ring 1", _RING.format(n=1, life=20)))
    run = subprocess.run(
        [sys.executable, "-c", code, str(BACKEND_DIR), str(find_pob2_install()), xml],
        capture_output=True, text=True, timeout=90,
    )
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout.strip().splitlines()[-1]) == {"ok": True, "unavailable": "missing_data"}
