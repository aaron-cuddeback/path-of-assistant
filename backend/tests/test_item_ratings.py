from __future__ import annotations

import json

from fastapi.testclient import TestClient

import app.main as main_mod
from app.item_ratings import expected_mods, match_mods, rate_equipped_items
from app.sessions import MAX_SAVED_RATINGS, SessionStore


def _mod(mod_id, kind, level, group, *lines):
    return {"id": mod_id, "type": kind, "affix": mod_id, "level": level, "group": group, "lines": list(lines)}


MODS = [
    _mod("Life1", "Prefix", 1, "Life", "+(10-19) to maximum Life"),
    _mod("Life2", "Prefix", 16, "Life", "+(20-39) to maximum Life"),
    _mod("Life3", "Prefix", 60, "Life", "+(40-80) to maximum Life"),
    _mod("Phys1", "Prefix", 1, "Phys", "(40-60)% increased Physical Damage"),
    _mod("Hybrid1", "Prefix", 1, "Hybrid", "(15-45)% increased Physical Damage", "+(5-20) to Accuracy Rating"),
    _mod("Fire1", "Suffix", 1, "Fire", "+(6-10)% to Fire Resistance"),
    _mod("Adds1", "Prefix", 1, "Adds", "Adds (1-2) to (4-5) Fire Damage"),
    _mod("Slow1", "Suffix", 1, "Slow", "(-10--5)% to Chaos Resistance"),
]


def test_wearable_tiers_follow_the_80_percent_level_requirement():
    # A level 60 mod needs level 48 to wear
    assert match_mods(["+25 to maximum Life"], MODS, level=47)[0]["best_tier"] == 2
    assert match_mods(["+25 to maximum Life"], MODS, level=48)[0]["best_tier"] == 1


def test_fewer_mods_are_expected_while_levelling():
    assert [expected_mods("Bow", lv) for lv in (1, 40, 60, 80, 100)] == [4, 4, 5, 6, 6]
    assert expected_mods("Charm", 1) == expected_mods("Charm", 90) == 2


def test_the_same_item_is_rated_lower_in_the_endgame():
    # Both mods are the best tier at any level
    slot = _slot("Ring 1", explicits=["45% increased Physical Damage", "+8% to Fire Resistance"], without=None)
    ratings = [
        rate_equipped_items({"level": lv, "base": BASE, "slots": [slot]})["items"][0]["rating"] for lv in (30, 80)
    ]
    assert ratings == ["Good", "OK"]


def test_mods_pob2_sees_no_use_for_count_for_little():
    lines = ["45% increased Physical Damage", "+25 to maximum Life"]
    weaker = {**BASE, "CombinedDPS": 900}

    def try_mods(slot, variants):
        assert variants[0] == lines
        return [BASE if "45% increased Physical Damage" in v else weaker for v in variants]

    audit = {"level": 30, "base": BASE, "slots": [_slot("Weapon 1", explicits=lines, without=weaker)]}
    item = rate_equipped_items(audit, try_mods)["items"][0]
    assert [m["used"] for m in item["mods"]] == [True, False]
    assert "1 of them change no DPS" in item["reasons"][1]
    # 1 + 0.25 of 4 expected mods; with both counted in full it would be Good
    assert item["rating"] == "Weak"
    # A rebuilt item that does not match the real one proves nothing
    item = rate_equipped_items(audit, lambda s, v: [weaker] * len(v))["items"][0]
    assert not any("used" in m for m in item["mods"])


def test_tier_is_global_but_quality_is_measured_at_the_characters_level():
    mod = match_mods(["+25 to maximum Life"], MODS, level=30)[0]
    assert (mod["type"], mod["tier"], mod["tiers"], mod["best_tier"], mod["quality"]) == ("Prefix", 2, 3, 2, 1.0)
    mod = match_mods(["+25 to maximum Life"], MODS, level=80)[0]
    assert (mod["tier"], mod["best_tier"]) == (2, 1)
    assert 0 < mod["quality"] < 1


def test_hybrid_mod_needs_both_lines_and_unknown_lines_are_kept():
    hybrid = match_mods(["42% increased Physical Damage", "+12 to Accuracy Rating"], MODS, 30)
    assert [m["affix"] for m in hybrid] == ["Hybrid1"]
    single = match_mods(["42% increased Physical Damage", "Some crafted mod"], MODS, 30)
    assert [m["affix"] for m in single] == ["Phys1", ""]
    assert single[1]["tier"] is None


def test_rolls_outside_every_range_have_no_tier():
    assert match_mods(["+500 to maximum Life"], MODS, 30)[0]["tier"] is None
    assert match_mods(["Adds 2 to 5 Fire Damage"], MODS, 30)[0]["tier"] == 1
    assert match_mods(["Adds 2 to 9 Fire Damage"], MODS, 30)[0]["tier"] is None
    assert match_mods(["-7% to Chaos Resistance"], MODS, 30)[0]["tier"] == 1


BASE = {"CombinedDPS": 1000, "TotalEHP": 500, "Life": 300, "FireResist": 20, "MovementSpeedMod": 1.2}


def _slot(slot, **extra):
    return {"slot": slot, "name": slot, "rarity": "RARE", "type": "Bow", "explicits": [], "mods": MODS, "without": BASE, **extra}


def _rate(*slots):
    audit = {"level": 30, "dps_stat": "CombinedDPS", "base": BASE, "slots": list(slots)}
    return {i["pob_slot"]: i for i in rate_equipped_items(audit)["items"]}


def test_a_bow_is_rated_by_its_own_mods_not_by_caster_rules():
    lines = ["45% increased Physical Damage", "Adds 2 to 5 Fire Damage", "+25 to maximum Life", "+8% to Fire Resistance"]
    bow = _rate(_slot("Weapon 1", explicits=lines, without={**BASE, "CombinedDPS": 100}))["Weapon 1"]
    assert bow["slot"] == "mainHand"
    assert bow["rating"] == "Excellent"
    assert bow["impact"] == [{"label": "DPS", "text": "-90.0%"}]
    assert bow["reasons"][0] == "4 of 6 possible mods"


def test_item_that_gives_the_build_nothing_is_not_called_good():
    lines = ["45% increased Physical Damage", "Adds 2 to 5 Fire Damage", "+25 to maximum Life", "+8% to Fire Resistance"]
    useless = _rate(_slot("Ring 1", explicits=lines))["Ring 1"]
    assert useless["rating"] == "OK"
    assert useless["impact"] == []
    # A failed calculation is not the same as "no effect"
    unknown = _rate(_slot("Ring 1", explicits=lines, without=None))["Ring 1"]
    assert unknown["impact"] is None and unknown["rating"] == "Excellent"


def test_uniques_empty_items_and_charms():
    items = _rate(
        _slot("Helmet", rarity="UNIQUE", explicits=["+25 to maximum Life"], mods={}, without={**BASE, "Life": 275}),
        _slot("Boots", rarity="NORMAL", explicits={}, without={**BASE, "MovementSpeedMod": 1.0}),
        _slot("Charm 1", type="Charm", rarity="MAGIC", explicits=["+25 to maximum Life", "+8% to Fire Resistance"]),
        _slot("Weapon 1 Swap"),
        _slot("Incursion Arm"),
    )
    assert items["Helmet"]["rating"] is None
    assert items["Helmet"]["impact"] == [{"label": "Life", "text": "-25"}]
    assert items["Boots"]["rating"] == "Very weak"
    assert items["Boots"]["impact"] == [{"label": "Move speed", "text": "-20%"}]
    assert items["Charm 1"]["rating"] == "Excellent"
    # PoB2 only audits the active weapon set, which can be the second one
    assert items["Weapon 1 Swap"]["slot"] == "mainHandSwap"
    assert "Incursion Arm" not in items


def test_endpoint_rates_the_session_build_and_explains_failures(monkeypatch, tmp_path):
    client = TestClient(main_mod.app)
    monkeypatch.setattr(main_mod, "session_store", SessionStore(tmp_path / "s.db"))
    build = {"url": "pob2-local://x", "pob_stats": {}}
    monkeypatch.setattr(main_mod.session_store, "get_session", lambda sid, **_: {"loaded_build": build} if sid == "s1" else None)
    assert client.post("/api/item-ratings", json={"session_id": "nope"}).status_code == 404

    monkeypatch.setattr(main_mod, "read_build_xml", lambda _b: None)
    assert client.post("/api/item-ratings", json={"session_id": "s1"}).status_code == 400

    monkeypatch.setattr(main_mod, "read_build_xml", lambda _b: "<xml/>")
    assert client.post("/api/item-ratings", json={"session_id": "s1"}).status_code == 502

    audit = {"level": 30, "base": BASE, "slots": [_slot("Boots")]}
    monkeypatch.setattr(main_mod.pob_engine, "audit_items", lambda xml: audit if xml == "<xml/>" else None)
    body = client.post("/api/item-ratings", json={"session_id": "s1"}).json()
    assert [i["slot"] for i in body["items"]] == ["boots"]


def test_ratings_are_kept_until_the_build_or_pob2_changes(monkeypatch, tmp_path):
    client = TestClient(main_mod.app)
    store = SessionStore(tmp_path / "s.db")
    monkeypatch.setattr(main_mod, "session_store", store)
    sid = store.create_session(loaded_build={"url": "pob2-local://x"})["id"]
    empty = store.create_session()["id"]
    xml = {"now": "<a/>"}
    monkeypatch.setattr(main_mod, "read_build_xml", lambda _b: xml["now"])
    monkeypatch.setattr(main_mod, "installed_pob2_stamp", lambda: "1")
    audits = []
    monkeypatch.setattr(main_mod.pob_engine, "audit_items",
                        lambda x: audits.append(x) or {"level": 30, "base": BASE, "slots": [_slot("Boots")]})

    def saved(session_id=sid):
        return client.get("/api/item-ratings", params={"session_id": session_id}).json()["items"]

    assert client.get("/api/item-ratings", params={"session_id": "nope"}).status_code == 404
    assert saved() is None and saved(empty) is None
    rated = client.post("/api/item-ratings", json={"session_id": sid}).json()["items"]
    # A restart opens the same file again
    monkeypatch.setattr(main_mod, "session_store", SessionStore(tmp_path / "s.db"))
    assert saved() == rated and audits == ["<a/>"]
    xml["now"] = "<b/>"
    assert saved() is None
    xml["now"] = "<a/>"
    assert saved() == rated
    monkeypatch.setattr(main_mod, "installed_pob2_stamp", lambda: "2")
    assert saved() is None
    # Rating again always asks PoB2
    client.post("/api/item-ratings", json={"session_id": sid})
    client.post("/api/item-ratings", json={"session_id": sid})
    assert len(audits) == 3


def test_only_the_newest_ratings_are_kept(tmp_path):
    store = SessionStore(tmp_path / "s.db")
    seed_rows = [(str(i), json.dumps({"items": [], "level": i})) for i in range(MAX_SAVED_RATINGS)]
    with store._connect() as conn:
        conn.executemany("INSERT INTO item_ratings VALUES (?, ?)", seed_rows)
    store.save_item_ratings(str(MAX_SAVED_RATINGS), {"items": [], "level": MAX_SAVED_RATINGS})
    assert store.get_item_ratings("0") is None
    assert store.get_item_ratings("1") == {"items": [], "level": 1}
    assert store.get_item_ratings(str(MAX_SAVED_RATINGS))["level"] == MAX_SAVED_RATINGS
