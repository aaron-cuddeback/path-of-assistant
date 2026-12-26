from __future__ import annotations

import re

from fastapi.testclient import TestClient

import app.main as main_mod
from app.item_upgrades import find_upgrades, score, trade_spec

BASE = {"CombinedDPS": 100, "TotalEHP": 1000, "Life": 500, "FireResist": 10, "MovementSpeedMod": 1.0}


def _mod(kind, level, group, *lines):
    return {"id": f"{group}{level}", "type": kind, "affix": "", "level": level, "group": group, "lines": list(lines)}


MODS = [
    _mod("Prefix", 1, "Life", "+(10-20) to maximum Life"),
    _mod("Prefix", 20, "Life", "+(30-40) to maximum Life"),
    _mod("Prefix", 45, "Life", "+(200-220) to maximum Life"),
    _mod("Prefix", 50, "Life", "+(300-320) to maximum Life"),
    _mod("Prefix", 1, "Dmg", "(10-20)% increased Damage"),
    _mod("Suffix", 1, "Fire", "+(10-20)% to Fire Resistance"),
    _mod("Suffix", 1, "Trap", "+1 to Level of all Trap Skills"),
]


def _fake_pob(slot, variants):
    """A tiny PoB2: life adds EHP, damage adds DPS, the trap mod does nothing. The item is worth 0 bare."""
    out = []
    for lines in variants:
        stats = dict(BASE)
        for line in lines:
            assert line.startswith("{range:0.5}")
            low = float(re.search(r"\d+", line.split("}", 1)[1])[0])
            if "Life" in line:
                stats["TotalEHP"] += low * 2
            elif "Damage" in line:
                stats["CombinedDPS"] += low
            elif "Fire" in line:
                stats["FireResist"] += low
        out.append(stats)
    return out


def _audit(level, **slot):
    entry = {"slot": "Ring 1", "name": "Old Ring", "type": "Ring", "rarity": "RARE", "mods": MODS, **slot}
    return {"level": level, "dps_stat": "CombinedDPS", "base": BASE, "slots": [entry]}


def test_target_uses_realistic_wearable_mods_and_leaves_out_useless_ones():
    upgrade = find_upgrades(_audit(20), _fake_pob)[0]
    assert upgrade["slot"] == "leftRing"
    lines = [m["lines"][0] for m in upgrade["mods"]]
    # One tier below the best wearable life mod, and no trap skills
    assert lines == ["(10-20)% increased Damage", "+(10-20)% to Fire Resistance", "+(10-20) to maximum Life"]
    assert {"label": "DPS", "now": 100, "target": 110} in upgrade["compare"]
    assert upgrade["advice"]["action"] == "now"


def test_waiting_is_advised_only_when_a_much_better_tier_is_close():
    # Level 45 life can be worn from level 36, level 50 life from level 40
    advice = find_upgrades(_audit(33), _fake_pob)[0]["advice"]
    assert (advice["action"], advice["level"]) == ("wait", 36)
    assert "+(200-220) to maximum Life" in advice["text"]
    # Nothing opens up within five levels
    assert find_upgrades(_audit(30), _fake_pob)[0]["advice"]["action"] == "now"
    assert find_upgrades(_audit(40), _fake_pob)[0]["advice"]["action"] == "now"


def test_wait_level_belongs_to_the_mod_it_names():
    mods = MODS + [_mod("Suffix", 43, "Cold", "+(50-60)% to Fire Resistance")]
    advice = find_upgrades(_audit(33, mods=mods), _fake_pob)[0]["advice"]
    # The resistance opens at 34, the life at 36
    assert advice["level"] == 36 and "+(200-220) to maximum Life" in advice["text"]


def test_weapons_of_the_second_set_get_suggestions():
    assert find_upgrades(_audit(20, slot="Weapon 1 Swap"), _fake_pob, "mainHandSwap")[0]["slot"] == "mainHandSwap"


def test_slots_without_a_real_gain_are_left_out():
    assert find_upgrades(_audit(20, type="Charm"), _fake_pob) == []
    assert find_upgrades(_audit(20, mods={}), _fake_pob) == []
    assert find_upgrades(_audit(20, slot="Incursion Arm"), _fake_pob) == []
    assert find_upgrades(_audit(20), lambda s, v: None) == []
    worse = {**BASE, "TotalEHP": 500}
    assert find_upgrades(_audit(20), lambda s, v: [worse] * len(v)) == []


def test_resistance_above_the_cap_is_worth_nothing():
    capped = {**BASE, "FireResist": 75}
    assert score(capped, {**capped, "FireResist": 95}, "CombinedDPS") == 0
    assert score(BASE, {**BASE, "FireResist": 20}, "CombinedDPS") > 0


def test_trade_search_asks_for_the_lowest_roll():
    mods = [_mod("Prefix", 1, "A", "Adds (6-9) to (11-16) Physical Damage"), _mod("Suffix", 1, "B", "+(16-20)% to Fire Resistance")]
    spec = trade_spec("Bow", mods, 32)
    assert spec["category"] == "Bow" and spec["max_level"] == 32
    assert spec["min_matches"] == 3 and spec["roll_share"] == 0.8
    assert spec["stats"] == [{"text": "Adds 6 to 11 Physical Damage", "min": 8.5}, {"text": "+16% to Fire Resistance"}]


def test_endpoint_adds_the_trade_link_only_when_every_filter_worked(monkeypatch):
    monkeypatch.setattr(main_mod.session_store, "get_session", lambda sid, **_: {"loaded_build": {"url": "pob2-local://x"}})
    monkeypatch.setattr(main_mod, "read_build_xml", lambda _b: "<xml/>")
    monkeypatch.setattr(main_mod.pob_engine, "audit_items", lambda xml: _audit(20))
    monkeypatch.setattr(main_mod.pob_engine, "try_mods", lambda xml, slot, variants: _fake_pob(slot, variants))
    link = {"url": "https://trade.test/x", "unresolved": []}

    async def fake_link(spec):
        return link

    monkeypatch.setattr(main_mod, "build_trade_search_link", fake_link)
    client = TestClient(main_mod.app)
    slot = find_upgrades(_audit(20), _fake_pob)[0]["slot"]
    ask = {"session_id": "s1", "slot": slot}
    upgrade = client.post("/api/item-upgrade", json=ask).json()["upgrade"]
    assert upgrade["slot"] == slot
    assert upgrade["trade_url"] == "https://trade.test/x" and "trade_spec" not in upgrade
    link["unresolved"] = ["category: 'x'"]
    assert client.post("/api/item-upgrade", json=ask).json()["upgrade"]["trade_url"] is None
    # Only the asked slot is calculated
    assert client.post("/api/item-upgrade", json={**ask, "slot": "flask1"}).json() == {"upgrade": None}


def test_only_trade_links_open_in_the_default_browser(monkeypatch):
    opened = []
    monkeypatch.setattr(main_mod.webbrowser, "open", lambda url: opened.append(url) or True)
    client = TestClient(main_mod.app)
    good = "https://www.pathofexile.com/trade2/search/poe2/X?q=%7B%7D"
    assert client.post("/api/open-trade-link", json={"url": good}).json() == {"opened": True}
    for bad in (
        "http://www.pathofexile.com/trade2/x", "file:///C:/Windows/notepad.exe", "https://evil.test/trade2/x",
        "https://www.pathofexile.com@evil.test/trade2/x", "https://www.pathofexile.com/logout",
    ):
        assert client.post("/api/open-trade-link", json={"url": bad}).status_code == 400
    assert client.post("/api/open-trade-link", json={"url": good}, headers={"Origin": "https://evil.test"}).status_code == 403
    assert opened == [good]


def test_a_resistance_the_build_ignores_is_worth_nothing():
    # Chaos Inoculation and Doryani's Prototype
    base = {**BASE, "ChaosResist": -60, "LightningResist": -181, "IgnoredResists": ["LightningResist", "ChaosResist"]}
    assert score(base, {**base, "ChaosResist": 20, "LightningResist": -84}, "CombinedDPS") == 0
    assert score(base, {**base, "FireResist": 20}, "CombinedDPS") == 3.0
    # Replacing the item with the effect costs what the missing resistance is worth
    without = {**base, "IgnoredResists": ["ChaosResist"]}
    assert round(score(base, without, "CombinedDPS"), 1) == round(-(75 + 181) * 0.3, 1)


def test_an_ignored_resistance_is_neither_suggested_nor_listed():
    def pob(slot, variants):
        return [{**stats, "IgnoredResists": ["FireResist"]} for stats in _fake_pob(slot, variants)]

    audit = {**_audit(20), "base": {**BASE, "IgnoredResists": ["FireResist"]}}
    upgrade = find_upgrades(audit, pob)[0]
    assert [m["lines"][0] for m in upgrade["mods"]] == ["(10-20)% increased Damage", "+(10-20) to maximum Life"]
    assert "Fire res" not in [row["label"] for row in upgrade["compare"]]
