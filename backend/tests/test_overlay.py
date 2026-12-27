from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.client_log import ClientLogWatcher, parse_client_log_line
from app.item_compare import compare_item_against_build, infer_candidate_slots
from app.main import app

SAMPLE_BOW_NEW = """Item Class: Bows
Rarity: Rare
Storm Song
Dualstring Bow
--------
Quality: +20% (augmented)
Physical Damage: 120-240 (augmented)
Lightning Damage: 30-110 (augmented)
Critical Hit Chance: 6.50%
Attacks per Second: 1.55 (augmented)
--------
Item Level: 81
--------
+32% to Fire Resistance
+110 to maximum Life
"""

SAMPLE_RING_NEW = """Item Class: Rings
Rarity: Rare
Viper Loop
Ruby Ring
--------
Item Level: 79
--------
+28% to Fire Resistance (implicit)
--------
+78 to maximum Life
+12% to Cold Resistance
+34% to Lightning Resistance
"""


def _mock_loaded_build() -> dict:
    return {
        "title": "Lightning Arrow Deadeye",
        "url": "pob2://local/deadeye",
        "class_name": "Ranger",
        "ascendancy": "Deadeye",
        "level": 84,
        "pob_stats": {
            "offence": {"dps": 145230},
            "defence": {"life": 2450, "energy_shield": 620, "ehp": 18420},
            "resistances": {
                "fire": 75,
                "fire_overcap": 8,
                "cold": 75,
                "cold_overcap": 5,
                "lightning": 62,
                "lightning_overcap": 0,
                "chaos": 10,
                "chaos_overcap": 0,
            },
        },
        "pob_config": {"resistance_penalty": -60},
        "variants": [
            {
                "id": "v1",
                "title": "Main",
                "items": [
                    {
                        "slot": "mainHand",
                        "name": "Gale Volley",
                        "rarity": "Rare",
                        "item_class": "Bows",
                        "stats": [
                            "Physical Damage: 80-160",
                            "Attacks per Second: 1.40",
                        ],
                        "modifiers": ["+20% to Fire Resistance"],
                    },
                    {
                        "slot": "leftRing",
                        "name": "Ember Band",
                        "rarity": "Rare",
                        "item_class": "Rings",
                        "stats": [],
                        "modifiers": [
                            "+60 to maximum Life",
                            "+42% to Cold Resistance",
                            "+10% to Fire Resistance",
                        ],
                    },
                    {
                        "slot": "rightRing",
                        "name": "Frost Coil",
                        "rarity": "Rare",
                        "item_class": "Rings",
                        "stats": [],
                        "modifiers": [
                            "+50 to maximum Life",
                            "+20% to Fire Resistance",
                        ],
                    },
                ],
                "skills": [],
                "passives": {"total_selected": 0, "selected_ids": [], "keystones": [], "notables": []},
            }
        ],
    }


def test_parse_client_log_lines():
    ev_area = parse_client_log_line(
        '2026/12/17 15:20:01 123456 cff94590 [DEBUG Client 8812] Generating level 68 area "G3_1" with seed 999'
    )
    assert ev_area == {
        "event": "area_generated",
        "timestamp": "2026/12/17 15:20:01",
        "area_level": 68,
        "area_id": "G3_1",
    }

    ev_zone = parse_client_log_line(
        "2026/12/17 15:20:04 123459 cff94590 [INFO Client 8812] : You have entered The Ziggurat Encampment."
    )
    assert ev_zone == {
        "event": "zone_entered",
        "timestamp": "2026/12/17 15:20:04",
        "zone": "The Ziggurat Encampment",
    }

    ev_lvl = parse_client_log_line(
        "2026/12/17 15:24:11 123500 cff94590 [INFO Client 8812] : ArifDeadeye (Deadeye) is now level 85"
    )
    assert ev_lvl == {
        "event": "level_up",
        "timestamp": "2026/12/17 15:24:11",
        "character_name": "ArifDeadeye",
        "character_class": "Deadeye",
        "character_level": 85,
    }

    ev_loading = parse_client_log_line(
        "2026/12/14 23:32:50 236095390 4cba6a97 [INFO Client 29192] [LOADING SCREEN] (Ardura Kervanı) Duration = 5.68791 seconds"
    )
    assert ev_loading == {
        "event": "zone_entered",
        "timestamp": "2026/12/14 23:32:50",
        "zone": "Ardura Kervanı",
    }

    assert parse_client_log_line("2026/12/17 15:24:12 [INFO Client 8812] random noise") is None


def test_client_log_watcher_incremental_tailing(tmp_path: Path):
    log_file = tmp_path / "Client.txt"
    log_file.write_text(
        '2026/12/17 15:00:00 1 a [DEBUG Client 1] Generating level 65 area "Map1" with seed 1\n'
        "2026/12/17 15:00:02 2 a [INFO Client 1] : You have entered Clearfell.\n",
        encoding="utf-8",
    )

    watcher = ClientLogWatcher(configured_path=str(log_file))
    changed, state = watcher.poll()
    assert changed is True
    assert state["found"] is True
    assert state["zone"] == "Clearfell"
    assert state["area_level"] == 65

    # Polling without new writes returns unchanged
    changed2, _ = watcher.poll()
    assert changed2 is False

    # Appending a level-up and new zone updates incrementally
    with log_file.open("a", encoding="utf-8") as fh:
        fh.write("2026/12/17 15:05:10 3 a [INFO Client 1] : ArifRanger (Deadeye) is now level 66\n")
        fh.write('2026/12/17 15:06:00 4 a [DEBUG Client 1] Generating level 66 area "Map2" with seed 2\n')
        fh.write("2026/12/17 15:06:03 5 a [INFO Client 1] : You have entered Ogham Manor.\n")

    changed3, state3 = watcher.poll()
    assert changed3 is True
    assert state3["character_name"] == "ArifRanger"
    assert state3["character_level"] == 66
    assert state3["zone"] == "Ogham Manor"
    assert state3["area_level"] == 66
    assert len(state3["recent_zones"]) == 2


def test_compare_weapon_upgrade_against_pob2_build():
    build = _mock_loaded_build()
    res = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=build)

    assert res["verdict"] == "upgrade"
    assert res["matched_slot"] == "mainHand"
    assert res["equipped"]["name"] == "Gale Volley"
    assert res["deltas"]["dps"]["diff"] > 0
    assert res["deltas"]["dps"]["pct"] > 50
    assert res["deltas"]["highlights"]["max_life"] == 110


def test_compare_ring_resistance_cap_warnings_and_slot_override():
    build = _mock_loaded_build()

    # Comparing against Left Ring (which had +42% Cold Res): new ring only has +12% Cold Res (-30%),
    # while build has 75% Cold (+5% overcap => 80% uncapped) -> projected 50% (DROPS BELOW CAP!)
    # Lightning goes 62% + 34% -> capped at 75%!
    res_left = compare_item_against_build(SAMPLE_RING_NEW, loaded_build=build)
    assert res_left["matched_slot"] == "leftRing"
    assert len(res_left["available_slots"]) == 2
    assert any("Cold Res drops below cap" in w for w in res_left["warnings"])
    by_elem = {r["element"]: r for r in res_left["resistance_impact"]}
    assert by_elem["cold"]["status"] == "drops_below_cap"
    assert by_elem["cold"]["projected"] == 50
    assert by_elem["lightning"]["status"] == "reaches_cap"
    assert by_elem["lightning"]["projected"] == 75

    # Switching to Right Ring avoids Cold Res drop
    res_right = compare_item_against_build(
        SAMPLE_RING_NEW, loaded_build=build, slot_override="rightRing"
    )
    assert res_right["matched_slot"] == "rightRing"
    assert not res_right["warnings"]
    assert res_right["verdict"] == "upgrade"


def test_compare_counts_a_mod_with_two_resistances_on_both_items():
    build = _mock_loaded_build()
    header = "Item Class: Rings\nRarity: Rare\nPain Loop\nRuby Ring\n--------\nItem Level: 79\n--------\n"

    # 25% + 17% is the Left Ring's 42% Cold Res again, so Cold stays capped
    res = compare_item_against_build(
        header + "+25% to Cold Resistance\n+17% to Cold and Chaos Resistances\n", loaded_build=build
    )
    assert res["matched_slot"] == "leftRing"
    assert not any("Cold Res" in w for w in res["warnings"])
    assert "cold" not in res["deltas"]["resistances"]
    assert res["deltas"]["resistances"]["chaos"] == 17

    # The same mod on the equipped ring is lost with it
    build["variants"][0]["items"][1]["modifiers"] = ["+15% to Cold and Chaos Resistances"]
    res = compare_item_against_build(header + "+10% to Fire Resistance\n", loaded_build=build)
    assert res["deltas"]["resistances"]["cold"] == -15
    assert res["deltas"]["resistances"]["chaos"] == -15
    assert any("Cold Res drops below cap" in w for w in res["warnings"])


def test_compare_counts_a_negative_resistance_on_both_items():
    build = _mock_loaded_build()
    header = "Item Class: Rings\nRarity: Rare\nPain Loop\nRuby Ring\n--------\nItem Level: 79\n--------\n"
    own = "+60 to maximum Life\n+42% to Cold Resistance\n+10% to Fire Resistance\n"

    # The Left Ring's own mods again, and one that takes Cold Res away
    res = compare_item_against_build(header + own + "-20% to Cold Resistance\n", loaded_build=build)
    assert res["matched_slot"] == "leftRing"
    assert res["deltas"]["resistances"] == {"cold": -20, "total_elemental_res": -20}

    # The same mod on the equipped ring goes away with it
    build["variants"][0]["items"][1]["modifiers"].append("-20% to Cold Resistance")
    res = compare_item_against_build(header + own, loaded_build=build)
    assert res["deltas"]["resistances"] == {"cold": 20, "total_elemental_res": 20}

    # An item with nothing but a negative resistance
    build["variants"][0]["items"][1]["modifiers"] = ["-10% to Fire Resistance"]
    res = compare_item_against_build(header + "+5% to Fire Resistance\n", loaded_build=build)
    assert res["deltas"]["resistances"] == {"fire": 15, "total_elemental_res": 15}


def test_compare_leaves_out_what_a_mod_gives_to_minions():
    build = _mock_loaded_build()
    minion_mods = [
        "Minions have +20% to all Elemental Resistances",
        "Minions have 15% increased Movement Speed",
        "Raised Zombies have +90 to maximum Life",
    ]
    header = "Item Class: Rings\nRarity: Rare\nGrave Loop\nRuby Ring\n--------\nItem Level: 79\n--------\n"
    own = "+60 to maximum Life\n+42% to Cold Resistance\n+10% to Fire Resistance\n"

    # The Left Ring's own mods again, on either side with mods for minions: no difference for the character
    res = compare_item_against_build(header + own + "\n".join(minion_mods) + "\n", loaded_build=build)
    assert res["matched_slot"] == "leftRing"
    assert not {"resistances", "highlights"} & set(res["deltas"])
    assert res["verdict"] == "sidegrade"

    build["variants"][0]["items"][1]["modifiers"] += minion_mods
    res = compare_item_against_build(header + own, loaded_build=build)
    assert not {"resistances", "highlights"} & set(res["deltas"])
    assert not res["warnings"]


def test_compare_without_loaded_build_returns_inspect():
    res = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=None)
    assert res["verdict"] == "inspect"
    assert res["equipped"] is None
    assert res["candidate"]["dps"]["total_dps"] > 0


def test_game_client_specific_class_names_find_expected_slots():
    # 'Ayakkabı' (boots) and 'Sadak' (quivers) were missing, so those items showed as "Unmatched"
    assert infer_candidate_slots({"item_class": "Ayakkabı", "base_type": "Dolgulu Bacaklık"}) == ["boots"]
    assert infer_candidate_slots({"item_class": "Sadak"}) == ["offHand"]
    assert infer_candidate_slots({"item_class": "Dövüş Sopası"}) == ["mainHand"]
    assert infer_candidate_slots({"item_class": "Talisman"}) == ["mainHand"]
    # Spanish client: the class names find the equipped slot too ('Cascos' -> 'Helmets' -> helmet)
    assert infer_candidate_slots({"item_class": "Cascos"}) == ["helmet"]
    assert infer_candidate_slots({"item_class": "Botas"}) == ["boots"]
    assert infer_candidate_slots({"item_class": "Anillos"}) == ["leftRing", "rightRing"]
    assert infer_candidate_slots({"item_class": "Armaduras corporales"}) == ["body"]


@pytest.mark.parametrize(
    ("local", "english"),
    sorted(__import__("app.item_text_table", fromlist=["load_table"]).load_table().item_classes.items()),
)
def test_game_client_class_names_find_the_same_slot_as_english(local: str, english: str):
    assert infer_candidate_slots({"item_class": local}) == infer_candidate_slots({"item_class": english}), local


def test_compare_spanish_helmet_and_weapon_end_to_end():
    from app.item_parser import parse_poe2_items_with_text

    spanish_helm = """Clase de objeto: Cascos
Rareza: Raro
Corona de Hierro
Yelmo reforzado
--------
Calidad: +20% (aumentado)
Armadura: 260 (aumentado)
--------
Engarces: S S
--------
Nivel de objeto: 80
--------
+20 a la vida máxima (runa)
--------
+90 a la vida máxima
+35% a la resistencia al rayo
"""
    spanish_bow = """Clase de objeto: Arcos
Rareza: Raro
Canto de Tormenta
Arco de doble cuerda
--------
Calidad: +20% (aumentado)
Daño físico: 120-240 (aumentado)
Daño de rayo: 30-110 (aumentado)
Probabilidad de impacto crítico: 6,50%
Ataques por segundo: 1,55 (aumentado)
--------
Nivel de objeto: 81
--------
+32% a la resistencia al fuego
+110 a la vida máxima
"""
    # Multi-item paste splits Spanish items cleanly on 'Clase de objeto:'
    assert len(parse_poe2_items_with_text(spanish_helm + "\n" + spanish_bow)) == 2

    build = _mock_loaded_build()
    build["variants"][0]["items"].append(
        {
            "slot": "helmet",
            "name": "Old Crown",
            "rarity": "Rare",
            "item_class": "Helmets",
            "stats": ["Armour: 140"],
            "modifiers": ["+40 to maximum Life"],
        }
    )

    helm_res = compare_item_against_build(spanish_helm, loaded_build=build)
    assert helm_res["matched_slot"] == "helmet"
    assert helm_res["verdict"] == "upgrade"
    cand_h = helm_res["candidate"]
    assert cand_h["item_class"] == "Helmets"
    assert cand_h["rarity"] == "Rare"
    assert cand_h["name"] == "Corona de Hierro"
    assert cand_h["base_type"] == "Guarded Helm"
    assert cand_h["quality"] == 20
    assert cand_h["item_level"] == 80
    assert cand_h["sockets"] == 2
    assert cand_h["rune_mods"] == ["+20 to maximum Life"]
    assert cand_h["defences"]["armour"] == 260.0
    assert cand_h["highlights"]["max_life"] == 110
    assert cand_h["resistances"]["lightning"] == 35
    assert helm_res["deltas"]["defences"]["armour"] == 120.0
    assert helm_res["deltas"]["highlights"]["max_life"] == 70

    bow_res = compare_item_against_build(spanish_bow, loaded_build=build)
    assert bow_res["matched_slot"] == "mainHand"
    assert bow_res["verdict"] == "upgrade"
    cand_b = bow_res["candidate"]
    assert cand_b["item_class"] == "Bows"
    assert cand_b["rarity"] == "Rare"
    assert cand_b["name"] == "Canto de Tormenta"
    assert cand_b["base_type"] == "Dualstring Bow"
    assert cand_b["quality"] == 20
    assert cand_b["item_level"] == 81
    assert cand_b["dps"]["physical_dps"] == 279.0
    assert cand_b["dps"]["total_dps"] > 380.0
    assert bow_res["deltas"]["dps"]["diff"] > 0
    assert bow_res["deltas"]["dps"]["pct"] > 50
    assert bow_res["deltas"]["highlights"]["max_life"] == 110


def test_infer_candidate_slots():
    assert infer_candidate_slots({"item_class": "Bows"}) == ["mainHand"]
    assert infer_candidate_slots({"item_class": "Yay"}) == ["mainHand"]
    assert infer_candidate_slots({"item_class": "Quivers"}) == ["offHand"]
    assert infer_candidate_slots({"item_class": "Okluk"}) == ["offHand"]
    assert infer_candidate_slots({"item_class": "Rings"}) == ["leftRing", "rightRing"]
    assert infer_candidate_slots({"item_class": "Yüzük"}) == ["leftRing", "rightRing"]
    assert infer_candidate_slots({"base_type": "Heavy Belt"}) == ["belt"]
    assert infer_candidate_slots({"base_type": "Ters Kavisli Yay"}) == ["mainHand"]


def test_overlay_api_endpoints(monkeypatch, tmp_path: Path):
    from app.overlay_state import overlay_hub

    # Never write the test's preferences into the real backend/data folder
    monkeypatch.setattr(overlay_hub, "prefs_path", tmp_path / "overlay_prefs.json")
    monkeypatch.setattr(overlay_hub, "preferences", dict(overlay_hub.preferences))
    client = TestClient(app)

    r_state = client.get("/api/overlay/state")
    assert r_state.status_code == 200
    body = r_state.json()
    assert "client_log" in body
    assert "preferences" in body

    r_cmp = client.post(
        "/api/overlay/compare-item",
        json={"raw_text": SAMPLE_BOW_NEW, "source": "manual"},
    )
    assert r_cmp.status_code == 200
    cmp_body = r_cmp.json()
    assert cmp_body["comparison"]["candidate"]["name"] == "Storm Song"

    r_cfg = client.post(
        "/api/overlay/config",
        json={"opacity": 0.85, "auto_compare_clipboard": True},
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["preferences"]["opacity"] == 0.85

    r_cmd = client.post(
        "/api/overlay/command",
        json={"command": "toggle_drawer", "payload": {"mode": "drawer"}},
    )
    assert r_cmd.status_code == 200
    assert r_cmd.json()["ok"] is True


def test_overlay_launch_endpoint_spawns_or_reuses(monkeypatch):
    import sys

    import app.main as main_mod

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(main_mod, "_overlay_proc", None)
    monkeypatch.setattr(main_mod, "OVERLAY_SETTINGS_PATH", Path("does-not-exist.json"))
    client = TestClient(app)

    # Case 1: Already running -> does not spawn a second process
    monkeypatch.setattr(main_mod, "_find_running_overlay_hwnd", lambda: 12345)
    r_running = client.post("/api/overlay/launch")
    assert r_running.status_code == 200
    assert r_running.json()["already_running"] is True
    assert r_running.json()["launched"] is False

    # Case 2: Not running -> spawns overlay_app.py cleanly
    spawned: list[list[str]] = []

    class _FakeProc:
        pid = 99999

        def poll(self):
            return None  # still starting

    def _fake_popen(args, **_kwargs):
        spawned.append(list(args))
        return _FakeProc()

    monkeypatch.setattr(main_mod, "_find_running_overlay_hwnd", lambda: 0)
    monkeypatch.setattr(main_mod.subprocess, "Popen", _fake_popen)
    r_launch = client.post("/api/overlay/launch")
    assert r_launch.status_code == 200
    assert r_launch.json()["launched"] is True
    assert r_launch.json()["pid"] == 99999
    assert spawned and spawned[0][1].endswith("overlay_app.py")

    # Case 3: a second click before the first overlay's window exists does not start another one
    r_again = client.post("/api/overlay/launch")
    assert r_again.json()["already_running"] is True
    assert len(spawned) == 1


def test_overlay_launch_message_uses_bound_drawer_key(monkeypatch, tmp_path: Path):
    import sys

    import app.main as main_mod

    settings = tmp_path / "overlay_settings.json"
    settings.write_text('{"hotkey": {"vk": 117, "mods": 0, "label": "F6"}}', encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(main_mod, "OVERLAY_SETTINGS_PATH", settings)
    monkeypatch.setattr(main_mod, "_find_running_overlay_hwnd", lambda: 12345)
    r = TestClient(app).post("/api/overlay/launch")
    assert "Press F6" in r.json()["message"]


def test_overlay_preferences_persist_without_click_through(tmp_path: Path):
    from app.overlay_state import OverlayHub, load_preferences

    path = tmp_path / "overlay_prefs.json"
    hub = OverlayHub(prefs_path=path)
    assert hub.preferences["auto_compare_clipboard"] is True  # defaults without a file
    hub.update_config(auto_compare_clipboard=False, opacity=0.6, click_through=True)

    reloaded = load_preferences(path)
    assert reloaded["auto_compare_clipboard"] is False
    assert reloaded["opacity"] == 0.6
    assert reloaded["click_through"] is False  # never restored locked
    assert OverlayHub(prefs_path=path).preferences["opacity"] == 0.6

    path.write_text('{"opacity": "loud", "auto_hide_outside_poe2": 1}', encoding="utf-8")
    garbage = load_preferences(path)
    assert garbage["opacity"] == 0.94 and garbage["auto_hide_outside_poe2"] is False


def test_client_log_watcher_waits_for_complete_line(tmp_path: Path):
    log_file = tmp_path / "Client.txt"
    log_file.write_text("2026/12/17 15:00:00 1 a [INFO Client 1] : You have entered Clearfell.\n", encoding="utf-8")
    watcher = ClientLogWatcher(configured_path=str(log_file))
    watcher.poll()

    # PoE is half-way through writing the next line when we poll
    with log_file.open("a", encoding="utf-8") as fh:
        fh.write("2026/12/17 15:01:00 2 a [INFO Client 1] : You have ent")
    changed, state = watcher.poll()
    assert state["zone"] == "Clearfell"

    with log_file.open("a", encoding="utf-8") as fh:
        fh.write("ered Ogham Manor.\n")
    changed, state = watcher.poll()
    assert changed is True
    assert state["zone"] == "Ogham Manor"


def test_main_app_can_reach_the_overlay_window(monkeypatch):
    """The main app's settings show whether the overlay runs and send it key / quit commands."""
    from fastapi.testclient import TestClient

    import app.main as main_mod

    monkeypatch.setattr(main_mod, "_find_running_overlay_hwnd", lambda: 42)
    monkeypatch.setattr(main_mod, "_overlay_drawer_key_label", lambda: "F8")
    client = TestClient(main_mod.app)
    state = client.get("/api/overlay/state").json()
    assert state["overlay_running"] is True and state["drawer_key"] == "F8"
    key = {"vk": 119, "mods": 0, "label": "F8"}
    sent = client.post("/api/overlay/command", json={"command": "set_drawer_key", "payload": key})
    assert sent.json()["event"]["payload"] == {"command": "set_drawer_key", "payload": key}
    assert client.post("/api/overlay/command", json={"command": "quit"}).status_code == 200
    assert client.post("/api/overlay/command", json={"command": "format_disk"}).status_code == 422


def test_compare_traditional_chinese_helmet_and_bow_end_to_end():
    from app.item_compare import compare_item_against_build

    zh_helm = (
        "物品種類：頭部\r\n"
        "稀有度：稀有\r\n"
        "風暴之冠\r\n"
        "邊緣之盔\r\n"
        "--------\r\n"
        "品質：+20%（已強化）\r\n"
        "護甲值：240（已強化）\r\n"
        "--------\r\n"
        "插槽：S S\r\n"
        "--------\r\n"
        "物品等級：78\r\n"
        "--------\r\n"
        "+12%火焰抗性（符文）\r\n"
        "--------\r\n"
        "+85最大生命\r\n"
        "+32%冰冷抗性（破裂）\r\n"
    )
    zh_bow = (
        "物品種類：弓\n"
        "稀有度：稀有\n"
        "死亡之風\n"
        "短弓\n"
        "--------\n"
        "物理傷害：60-110（已強化）\n"
        "暴擊率：6.50%（已強化）\n"
        "每秒攻擊次數：1.45（已強化）\n"
        "--------\n"
        "物品等級：80\n"
    )
    build = {
        "equipment": [
            {"slot": "helmet", "name": "Old Helm", "base_type": "Brimmed Helm", "rarity": "Rare", "mods": ["+30 to maximum Life"]},
            {"slot": "mainHand", "name": "Old Bow", "base_type": "Shortbow", "rarity": "Rare", "mods": ["Adds 5 to 10 Physical Damage"]},
        ]
    }

    helm_cmp = compare_item_against_build(zh_helm, build)
    hc = helm_cmp["candidate"]
    assert helm_cmp["matched_slot"] == "helmet"
    assert hc["item_class"] == "Helmets"
    assert hc["rarity"] == "Rare"
    assert hc["defences"]["armour"] == 240
    assert hc["quality"] == 20
    assert hc["item_level"] == 78
    assert hc["resistances"]["fire"] == 12
    assert hc["resistances"]["cold"] == 32

    bow_cmp = compare_item_against_build(zh_bow, build)
    bc = bow_cmp["candidate"]
    assert bow_cmp["matched_slot"] == "mainHand"
    assert bc["item_class"] == "Bows"
    assert bc["dps"]["physical_dps"] == 123.25
    assert bc["dps"]["attacks_per_second"] == 1.45
    assert bc["dps"]["critical_hit_chance_pct"] == 6.5


@pytest.mark.parametrize(
    "sample",
    [
        (
            "Classe d'objet : Casques\nRareté : Rare\nCouronne\nCasque cabasset\n--------\n"
            "Qualité : +20% (augmenté)\nArmure : 240 (augmenté)\n--------\nNiveau de l'objet : 78\n--------\n"
            "+85 de Vie maximale\n+32% à la Résistance au froid\n"
        ),
        (
            "Classe do Item: Elmos\nRaridade: Raro\nCoroa\nElmo com Aba\n--------\n"
            "Qualidade: +20% (aumentado)\nArmadura: 240 (aumentado)\n--------\nNível do Item: 78\n--------\n"
            "+85 de vida máxima\n+32% à resistência a dano de frio\n"
        ),
        (
            "アイテムクラス：兜\nレアリティ：レア\n嵐の王冠\nつば付き兜\n--------\n"
            "品質：+20%（強化）\nアーマー：240（強化）\n--------\nアイテムレベル：78\n--------\n"
            "最大ライフ +85\n冷気耐性 +32%\n"
        ),
    ],
)
def test_compare_french_portuguese_japanese_helmets_end_to_end(sample: str):
    from app.item_compare import compare_item_against_build

    build = {
        "equipment": [
            {"slot": "helmet", "name": "Old Helm", "base_type": "Brimmed Helm", "rarity": "Rare", "mods": ["+30 to maximum Life"]},
        ]
    }
    cmp = compare_item_against_build(sample, build)
    cand = cmp["candidate"]
    assert cmp["matched_slot"] == "helmet"
    assert cand["item_class"] == "Helmets"
    assert cand["rarity"] == "Rare"
    assert cand["defences"]["armour"] == 240
    assert cand["quality"] == 20
    assert cand["item_level"] == 78
    assert cand["resistances"]["cold"] == 32


def test_compare_korean_helmet_and_bow_end_to_end():
    """Assembled from the game's own Korean text, not a real client copy."""
    from app.item_compare import compare_item_against_build

    build = {
        "equipment": [
            {"slot": "helmet", "name": "Old Helm", "base_type": "Brimmed Helm", "rarity": "Rare", "mods": ["+30 to maximum Life"]},
            {"slot": "mainHand", "name": "Old Bow", "base_type": "Shortbow", "rarity": "Rare", "mods": ["Adds 5 to 10 Physical Damage"]},
        ]
    }
    helm = compare_item_against_build(
        "아이템 종류: 투구\r\n아이템 희귀도: 희귀\r\n폭풍의 왕관\r\n챙 헬름\r\n--------\r\n"
        "퀄리티: +20% (augmented)\r\n방어도: 240 (augmented)\r\n--------\r\n아이템 레벨: 78\r\n--------\r\n"
        "생명력 최대치 +85\r\n냉기 저항 +32%\r\n",
        build,
    )
    cand = helm["candidate"]
    assert helm["matched_slot"] == "helmet"
    assert (cand["item_class"], cand["rarity"], cand["quality"], cand["item_level"]) == ("Helmets", "Rare", 20, 78)
    assert cand["defences"]["armour"] == 240 and cand["resistances"]["cold"] == 32
    assert cand["highlights"]["max_life"] == 85

    bow = compare_item_against_build(
        "아이템 종류: 활\n아이템 희귀도: 마법\n잔혹한 단궁\n--------\n물리 피해: 60-110 (augmented)\n"
        "치명타 명중 확률: 6.50%\n초당 공격 횟수: 1.45 (augmented)\n--------\n아이템 레벨: 80\n",
        build,
    )
    cand = bow["candidate"]
    assert bow["matched_slot"] == "mainHand"
    assert cand["item_class"] == "Bows" and "Shortbow" in cand["base_type"]
    assert cand["dps"]["physical_dps"] == 123.25 and cand["dps"]["critical_hit_chance_pct"] == 6.5
