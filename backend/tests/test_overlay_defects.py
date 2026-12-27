"""Defects found in a live test of the overlay: item text checks, Turkish items, PoB2-backed summary."""

from __future__ import annotations

from pathlib import Path

import pytest

import app.main as main_mod
from app.item_compare import compare_item_against_build
from app.pob_engine import pob_safe_item_text
from tests.test_item_parser import (
    ARMOUR_ADVANCED,
    ARMOUR_PLAIN,
    RING_ADVANCED,
    RING_PLAIN,
    SPEAR_ADVANCED,
    SPEAR_PLAIN,
)
from tests.test_overlay import SAMPLE_BOW_NEW, SAMPLE_RING_NEW, _mock_loaded_build
from tests.test_overlay_equip import (
    _build_of,
    _compare,
    _equip,
    _items,
    _tool,
    build_overlay_test_env,
)


@pytest.fixture(name="env")
def _overlay_env_fixture(monkeypatch, tmp_path: Path):
    yield from build_overlay_test_env(monkeypatch, tmp_path)

TURKISH_RING = """Eşya Sınıfı: Yüzük
Nadirlik: Nadir
Engerek Halkası
Yakut Yüzük
--------
Eşya Seviyesi: 79
--------
Ateş Direncine %+28 (implicit)
--------
Maksimum cana +78
Soğuk Direncine %+12
Yıldırım Direncine %+34
"""
ENGLISH_RING = SAMPLE_RING_NEW.replace("Viper Loop", "Engerek Halkası")


def _build_with(*extra_items: dict) -> dict:
    build = _mock_loaded_build()
    build["variants"][0]["items"].extend(extra_items)
    return build


def _pob(slot: str, base: dict, after: dict) -> dict:
    return {"ok": True, "dps_stat": "CombinedDPS", "base": base, "slots": [{"slot": slot, "equipped": "x", "stats": after}]}


# -- 1. advanced copy ---------------------------------------------------------------------------
def test_advanced_copy_gives_the_same_verdict_and_summary():
    build = _build_with(
        {"slot": "body", "name": "Old Plate", "rarity": "Rare", "item_class": "Body Armours",
         "stats": ["Armour: 900"], "modifiers": ["+20 to maximum Life"]},
    )
    build["variants"][0]["items"][0]["item_class"] = "Spears"
    for plain, advanced in ((RING_PLAIN, RING_ADVANCED), (SPEAR_PLAIN, SPEAR_ADVANCED), (ARMOUR_PLAIN, ARMOUR_ADVANCED)):
        a = compare_item_against_build(plain, loaded_build=build)
        b = compare_item_against_build(advanced, loaded_build=build)
        assert a["verdict"] == b["verdict"] and a["summary"] == b["summary"]
        assert a["deltas"] == b["deltas"] and a["candidate"] == b["candidate"]
    ring = compare_item_against_build(RING_ADVANCED, loaded_build=build)
    assert "+18 Life" in ring["summary"] and "+49% Ele Res" in ring["summary"]


# -- 3. text that is not an item ----------------------------------------------------------------
@pytest.mark.parametrize("junk", [
    "asdf qwer 1234 !!!", "https://example.com/item", '{"a":1}', "x\n--------\ny",
    "Hello: world\nfoo\n--------\nbar",
    "name: demo\nversion: 2\n--------\nport: 80\n--------\nx",
    "Ali: selam\nVeli: naber\n--------\nAli: 5 dk sonra gelirim\n--------\nok",
    "# Heading\nNote: text\n--------\n| a | b |\n--------\ndone",
])
def test_text_that_is_not_an_item_is_refused_before_any_translation_or_pob2_call(env, monkeypatch, junk):
    sid = env.new_session()["id"]

    def _never(*_a, **_k):
        raise AssertionError("a translation was started for text that is not an item")

    monkeypatch.setattr(main_mod, "translate_item_offline", _never)
    monkeypatch.setattr(main_mod, "translate_item_to_english", _never)

    r = env.client.post("/api/overlay/compare-item", json={"raw_text": junk, "session_id": sid})
    assert r.status_code == 400 and "not Path of Exile 2 item text" in r.json()["detail"]
    assert main_mod.overlay_hub.latest_comparison is None

    r = _equip(env, sid, junk, "leftRing")
    assert r.status_code == 400 and "not Path of Exile 2 item text" in r.json()["detail"]
    assert env.engine.compares == [] and env.engine.equips == []
    assert "local_changes" not in _build_of(env, sid)

    # The chat tool cannot be handed text either: with junk on the card it refuses (always HTTP 200)
    main_mod.overlay_hub.record_comparison(
        junk, {"deltas": {"character": {"dps_pct": 1.0}}, "matched_slot": "leftRing", "available_slots": []},
        meta={"session_id": sid},
    )
    out = _tool(env, sid)
    assert out["ok"] is False and out["error"] == "not_an_item" and env.engine.equips == []


def test_real_items_of_any_kind_are_still_compared(env):
    sid = env.new_session()["id"]
    assert _compare(env, sid, TURKISH_RING)["candidate"]["name"] == "Engerek Halkası"
    unidentified = "Item Class: Rings\nRarity: Rare\nRuby Ring\n--------\nItem Level: 80\n--------\nUnidentified\n"
    assert _compare(env, sid, unidentified)["matched_slot"] == "leftRing"
    corrupted = SAMPLE_RING_NEW + "--------\nCorrupted\n"
    assert _compare(env, sid, corrupted)["candidate"]["properties"]["corrupted"] is True


# -- 4. Turkish names -----------------------------------------------------------------------------
def test_equipped_turkish_item_keeps_its_name_everywhere(env, monkeypatch):
    """PoB2 gets an ASCII name (it would store 'Halkas??'); the build shows the player's own spelling."""
    fake_equip = env.engine.equip_item
    # The real PobEngine.equip_item folds the name before PoB2 sees it; the fake engine replaces that method
    monkeypatch.setattr(
        main_mod.pob_engine, "equip_item", lambda xml, text, slot: fake_equip(xml, pob_safe_item_text(text), slot)
    )
    sid = env.new_session()["id"]
    _compare(env, sid, TURKISH_RING)

    r = _equip(env, sid, TURKISH_RING, "leftRing")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["item"] == "Engerek Halkası" and "Equipped Engerek Halkası as Left Ring" in body["message"]
    assert body["comparison"]["applied"]["item"] == "Engerek Halkası"
    assert body["comparison"]["equipped"]["name"] == "Engerek Halkası"
    # PoB2 computed with the English text under an ASCII name
    sent = env.engine.equips[0][1]
    assert sent.splitlines()[:4] == ["Item Class: Rings", "Rarity: Rare", "Engerek Halkasi", "Ruby Ring"]
    assert "+78 to maximum Life" in sent

    build = _build_of(env, sid)
    assert _items(build)["leftRing"] == "Engerek Halkası"
    assert build["local_changes"][0]["item"] == "Engerek Halkası"
    assert build["local_item_names"] == {"leftRing": {"name": "Engerek Halkası", "pob_name": "Engerek Halkasi"}}
    xml = Path(build["pob_xml_path"]).read_text(encoding="utf-8")
    assert xml.isascii() and "Engerek Halkasi" in xml
    memory = env.store.get_session(sid)["character_memory"]
    assert "Engerek Halkası" in [it["name"] for it in memory["equipped_items"]]
    state = env.client.get(f"/api/overlay/state?session_id={sid}").json()
    assert "??" not in str(body) + str(build) + xml + str(memory) + str(state["build"])

    # Another slot changes: the ring keeps its name. Then the ring is replaced and named correctly.
    assert _equip(env, sid, SAMPLE_BOW_NEW, "mainHand").status_code == 200
    build = _build_of(env, sid)
    assert _items(build) == {"mainHand": "Storm Song", "leftRing": "Engerek Halkası", "rightRing": "Old Ring B"}
    replaced = _equip(env, sid, SAMPLE_RING_NEW, "leftRing").json()
    assert replaced["item"] == "Viper Loop" and replaced["replaced"] == "Engerek Halkası"
    build = _build_of(env, sid)
    assert _items(build)["leftRing"] == "Viper Loop" and "local_item_names" not in build

    r = env.client.post("/api/overlay/undo-local-changes", json={"session_id": sid})
    assert r.status_code == 200 and "local_item_names" not in _build_of(env, sid)


# -- 5. Turkish mods count like their English text --------------------------------------------------
def test_turkish_item_gives_the_same_summary_as_its_english_text():
    build = _mock_loaded_build()
    tr = compare_item_against_build(TURKISH_RING, loaded_build=build)
    en = compare_item_against_build(ENGLISH_RING, loaded_build=build)
    assert tr["candidate"]["highlights"] == en["candidate"]["highlights"] == {"max_life": 78}
    assert tr["candidate"]["resistances"] == en["candidate"]["resistances"]
    assert tr["summary"] == en["summary"] and "+18 Life" in tr["summary"]
    assert tr["verdict"] == en["verdict"] and tr["deltas"] == en["deltas"]
    assert tr["candidate"]["mods"][0] == "Ateş Direncine %+28 (implicit)"  # the card keeps the player's own text
    # The advanced copy of the Turkish item, too
    advanced = TURKISH_RING.replace("Maksimum cana +78", '{ Ön Ek Değiştirici "Tombul" (Kademe: 3) — Can }\nMaksimum cana +78(70-84)')
    assert compare_item_against_build(advanced, loaded_build=build)["summary"] == en["summary"]


# -- 6. the summary follows PoB2 ----------------------------------------------------------------------
def test_summary_life_and_resistances_come_from_pob2_when_it_calculated_them():
    old = {"slot": "body", "name": "Old Plate", "rarity": "Rare", "item_class": "Body Armours",
           "stats": ["Armour: 1254"], "modifiers": []}
    build = _build_with(old)
    armour = ARMOUR_PLAIN.replace("+64 to maximum Life", "+15 to maximum Life") + "--------\nBonded: +40 to maximum Life (rune)\n"
    # Without PoB2: the mod lines, and a Bonded rune stat is not assumed to work
    assert "+15 Life" in compare_item_against_build(armour, loaded_build=build)["summary"]

    base = {"CombinedDPS": 100.0, "Life": 448, "FireResist": 75, "FireResistTotal": 80, "ColdResistTotal": 40, "LightningResistTotal": 30}
    after = {"CombinedDPS": 100.0, "Life": 503, "FireResist": 75, "FireResistTotal": 92, "ColdResistTotal": 40, "LightningResistTotal": 30}
    res = compare_item_against_build(armour, loaded_build=build, pob_calc=_pob("Body Armour", base, after))
    assert "+55 Life" in res["summary"] and "+15 Life" not in res["summary"]
    assert "+12% Ele Res" in res["summary"]  # above the cap, so the capped figure alone would hide it
    assert res["deltas"]["character"]["life_delta"] == 55 and res["deltas"]["character"]["ele_res_delta"] == 12
    assert res["deltas"]["character"]["resistance_totals"] == {"fire": {"before": 80, "after": 92}}
    assert res["verdict"] == "upgrade"
    # A PoB2 result without the uncapped totals (an older worker): the parsed resistances stay
    slim = compare_item_against_build(
        SAMPLE_RING_NEW, loaded_build=build, slot_override="leftRing",
        pob_calc=_pob("Ring 1", {"CombinedDPS": 100.0, "Life": 400}, {"CombinedDPS": 100.0, "Life": 400}),
    )
    assert "Life" not in slim["summary"] and "+22% Ele Res" in slim["summary"]


# -- 7. session, slot and header checks ---------------------------------------------------------------
def test_unknown_session_is_a_404_for_compare_but_state_stays_lenient(env):
    sid = env.new_session()["id"]
    r = env.client.post("/api/overlay/compare-item", json={"raw_text": SAMPLE_RING_NEW, "session_id": "no-such-session"})
    assert r.status_code == 404 and "session does not exist" in r.json()["detail"]
    assert env.engine.compares == [] and main_mod.overlay_hub.latest_comparison is None
    # No session id (the clipboard watcher) still means the newest build session
    r = env.client.post("/api/overlay/compare-item", json={"raw_text": SAMPLE_RING_NEW})
    assert r.status_code == 200 and r.json()["session_id"] == sid
    state = env.client.get("/api/overlay/state?session_id=no-such-session")
    assert state.status_code == 200 and state.json()["active_session"]["id"] == sid


def test_slot_override_the_item_cannot_go_into_is_refused(env):
    sid = env.new_session({"Helmet": "Old Helm", "Ring 1": "Old Ring A", "Ring 2": "Old Ring B"})["id"]
    r = env.client.post(
        "/api/overlay/compare-item", json={"raw_text": SAMPLE_RING_NEW, "session_id": sid, "slot_override": "helmet"}
    )
    assert r.status_code == 400 and "cannot go in Helmet" in r.json()["detail"] and "Left Ring" in r.json()["detail"]
    assert main_mod.overlay_hub.latest_comparison is None
    assert _compare(env, sid, SAMPLE_RING_NEW, slot_override="rightRing")["matched_slot"] == "rightRing"


def test_compare_accepts_the_same_slot_names_as_equip(env):
    from app.item_compare import SLOT_LABELS, normalise_slot
    from app.pob_parser import POB_SLOT_MAP

    assert {normalise_slot(pob): paperdoll for pob, paperdoll in POB_SLOT_MAP.items()} == {
        paperdoll: paperdoll for paperdoll in POB_SLOT_MAP.values()
    }
    assert all(normalise_slot(key) == key and normalise_slot(label) == key for key, label in SLOT_LABELS.items())
    assert normalise_slot("nowhere") is None and normalise_slot(None) is None
    sid = env.new_session({"Helmet": "Old Helm", "Ring 1": "Old Ring A", "Ring 2": "Old Ring B"})["id"]
    for spelling in ("Ring 2", "rightRing", "Right Ring", "right", " ring 2 "):
        assert _compare(env, sid, SAMPLE_RING_NEW, slot_override=spelling)["matched_slot"] == "rightRing", spelling
        assert main_mod.overlay_hub.latest_comparison_meta["slot_fixed"] is True
    assert _compare(env, sid, SAMPLE_RING_NEW, slot_override="Ring 1")["matched_slot"] == "leftRing"
    # A PoB2 name of a slot the item cannot go into is refused with the slot's label
    r = env.client.post(
        "/api/overlay/compare-item", json={"raw_text": SAMPLE_RING_NEW, "session_id": sid, "slot_override": "Body Armour"}
    )
    assert r.status_code == 400 and "cannot go in Body Armour" in r.json()["detail"]
    # Equip keeps taking every spelling too
    assert _equip(env, sid, SAMPLE_RING_NEW, "ring 2").status_code == 200
    assert compare_item_against_build(SAMPLE_RING_NEW, slot_override="Ring 2")["matched_slot"] in ("rightRing", "leftRing")


def test_weapon_and_character_dps_pointing_opposite_ways_get_a_note():
    build = _mock_loaded_build()
    base, worse = {"CombinedDPS": 1000.0, "Life": 400}, {"CombinedDPS": 713.0, "Life": 400}
    res = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=build, pob_calc=_pob("Weapon 1", base, worse))
    (note,) = [w for w in res["warnings"] if "disagree" in w]
    assert "-28.7%" in note and "recalculates the weapon from its base type and mods" in note
    assert res["verdict"] == "downgrade"
    # Agreeing blocks, and a skill that cannot use the weapon at all, get no such note
    better = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=build, pob_calc=_pob("Weapon 1", base, {"CombinedDPS": 1500.0, "Life": 400}))
    unusable = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=build, pob_calc=_pob("Weapon 1", base, {"CombinedDPS": 0.0, "Life": 400}))
    assert not any("disagree" in w for w in better["warnings"] + unusable["warnings"])
