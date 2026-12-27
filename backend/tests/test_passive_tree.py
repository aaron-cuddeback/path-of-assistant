from app.passive_tree import get_passive_tree


def test_tree_loads_with_keystones_and_edges():
    tree = get_passive_tree()
    assert tree.version == "1_0"
    assert len(tree.nodes) > 4000
    assert "ranger" in tree.class_start_ids
    assert "monk" in tree.class_start_ids


def test_search_keystones_and_stats_with_distance():
    tree = get_passive_tree()
    res = tree.search_nodes(node_type="keystone", class_origin="Ranger", limit=10)
    assert res["total_matches"] >= 30
    assert len(res["results"]) == 10
    first = res["results"][0]
    assert first["type"] == "keystone"
    assert len(first["stats"]) > 0
    assert "points_from_start" in first
    assert first["points_from_start"] > 0


def test_search_deadeye_ascendancy():
    tree = get_passive_tree()
    res = tree.search_nodes(ascendancy="Deadeye", limit=15)
    assert res["total_matches"] > 0
    assert all(r["ascendancy"] == "Deadeye" for r in res["results"])
    assert any(len(r["stats"]) > 0 for r in res["results"])


def test_plan_passive_path_computes_exact_points_and_stats():
    tree = get_passive_tree()
    # Pick 2 closest keystones/notables to Ranger dynamically so test is resilient across patches
    nearby = tree.find_nearby_notables(anchor="Ranger", max_distance=10, limit=5)
    assert nearby["count"] >= 2
    t1 = nearby["nearby_nodes"][0]["name"]
    t2 = nearby["nearby_nodes"][1]["name"]

    plan = tree.plan_path(start="Ranger", targets=[t1, t2])
    assert "error" not in plan
    assert plan["total_passive_points"] > 0
    assert len(plan["targets_reached"]) == 2
    assert len(plan["aggregated_stats"]) > 0


def test_class_options_preserve_graph_and_isolate_search_results():
    tree = get_passive_tree()
    shadow = tree.for_character("Shadow")
    monk = tree.for_character("Monk")
    assert shadow.nodes["36479"] == tree.for_character("Assassin").nodes["36479"]
    assert shadow.nodes["36479"]["name"] == "Weak Points"
    assert monk.nodes["36479"]["name"] == "Essence of the Storm"
    assert tree.nodes["36479"]["name"] == "Essence of the Storm"
    assert shadow.nodes["36479"]["neighbors"] == monk.nodes["36479"]["neighbors"]
    assert shadow.canonical_id("13829") == monk.canonical_id("53574") == "36479"
    hit = tree.search_nodes("Weak Points", class_origin="Shadow")["results"][0]
    assert hit["id"] == "36479" and "Impale" in hit["stats"][0]
    assert monk.resolve_node_id("Weak Points") is None
    plan = tree.plan_path("Assassin", ["Weak Points"])
    assert plan["targets_reached"][0]["stats"] == hit["stats"]
    nearby = tree.find_nearby_notables("Shadow", 8, "Impale")["nearby_nodes"]
    assert any(n["name"] == "Weak Points" for n in nearby)


def _assert_resolved_option_fields(resolved: dict, option: dict, nid: str) -> None:
    assert resolved["id"] == nid
    for field in ("name", "stats", "ascendancyName"):
        if field in option:
            assert resolved[field] == option[field]


def test_all_switchable_options_use_the_original_graph_id():
    tree = get_passive_tree()
    option_pairs = [
        (nid, character, option)
        for nid, node in tree.nodes.items()
        for character, option in node.get("options", {}).items()
    ]
    assert len(option_pairs) > 0
    for nid, character, option in option_pairs:
        _assert_resolved_option_fields(tree.for_character(character).nodes[nid], option, nid)


def test_abyssal_lich_override_is_isolated_from_lich():
    tree = get_passive_tree()
    abyssal = tree.for_character("Witch", "Abyssal Lich").nodes["59"]
    lich = tree.for_character("Witch", "Lich").nodes["59"]
    assert abyssal["ascendancyName"] == "Abyssal Lich"
    assert lich["ascendancyName"] == tree.nodes["59"]["ascendancyName"] == "Lich"
    assert abyssal["stats"] == lich["stats"]


def test_layout_switches_between_classes():
    import asyncio

    from app.main import passive_tree_layout_endpoint

    for character, nid, name in (
        ("Shadow", "36479", "Weak Points"),
        ("Monk", "36479", "Essence of the Storm"),
        ("Duelist", "11037", "Combatant"),
        ("Mercenary", "11037", "Volatile Catalyst"),
        ("Witch", "3823", "Power of the Dead"),
        ("Sorceress", "3823", "Elemental Force"),
        ("Huntress", "19104", "Reflex Action"),
        ("Ranger", "19104", "Eagle Eye"),
        ("Druid", "5777", "Natural Essence"),
        ("Warrior", "5710", "Brutal"),
    ):
        layout = asyncio.run(passive_tree_layout_endpoint(character))
        node = next(n for n in layout["nodes"] if n["id"] == nid)
        assert node["n"] == name
        assert node["s"] == get_passive_tree().for_character(character).nodes[nid]["stats"]


def test_character_view_prioritizes_ascendancy_over_base_class():
    from copy import deepcopy

    tree = get_passive_tree()
    clone = deepcopy(tree)
    clone._character_view.cache_clear()
    clone.nodes["59"] = {
        **clone.nodes["59"],
        "options": {
            "Witch": {"name": "Base Witch Variant", "stats": ["+1 to Base"]},
            "Abyssal Lich": {"name": "Abyssal Override", "stats": ["+2 to Abyssal"]},
        },
    }
    abyssal = clone.for_character("Witch", "Abyssal Lich").nodes["59"]
    lich = clone.for_character("Witch", "Lich").nodes["59"]
    assert abyssal["name"] == "Abyssal Override"
    assert lich["name"] == "Base Witch Variant"


def test_summarize_allocated_and_sources_canonicalize_legacy_effect_ids():
    from app import agent

    tree = get_passive_tree()
    shadow_view = tree.for_character("Shadow")
    summary = shadow_view.summarize_allocated(["13829"])
    assert summary["unknown"] == 0
    assert summary["passive_points"] == 1
    assert summary["notables"][0]["id"] == "36479"
    assert summary["notables"][0]["name"] == "Weak Points"

    # Duplicate canonical + effect IDs are deduplicated
    dedup = shadow_view.summarize_allocated(["13829", "36479"])
    assert dedup["passive_points"] == 1
    assert len(dedup["notables"]) == 1

    # Main-tree source helpers canonicalize legacy effect IDs too
    assert tree._main_tree_sources(["13829"]) == {"36479"}
    assert agent._main_tree_node_ids(["13829", "36479"]) == ["36479"]


def test_format_passive_tree_and_compact_build_resolve_class_and_ascendancy():
    from app import agent

    passives = {"selected_ids": ["36479"]}
    shadow_lines = "\n".join(agent._format_passive_tree(passives, class_name="Shadow"))
    monk_lines = "\n".join(agent._format_passive_tree(passives, class_name="Monk"))
    assert "Weak Points" in shadow_lines and "Essence of the Storm" not in shadow_lines
    assert "Essence of the Storm" in monk_lines and "Weak Points" not in monk_lines

    abyssal_lines = "\n".join(
        agent._format_passive_tree({"selected_ids": ["59"]}, class_name="Witch", ascendancy="Abyssal Lich")
    )
    lich_lines = "\n".join(
        agent._format_passive_tree({"selected_ids": ["59"]}, class_name="Witch", ascendancy="Lich")
    )
    assert "Ascendancy (Abyssal Lich)" in abyssal_lines
    assert "Ascendancy (Lich)" in lich_lines

    compact = agent._format_compact_build(
        {"title": "Shadow Build", "class_name": "Shadow", "passives": {"selected_ids": ["13829"]}}
    )
    assert "Weak Points" in compact
    assert "36479" in compact


def test_passive_plan_block_and_auto_memory_carry_class_and_ascendancy_fallback():
    from app import agent

    # Ascendancy fallback from loaded_build / character_memory resolves Shadow's "Weak Points"
    block_from_mem = agent._passive_plan_block(
        "How many points to reach Weak Points?",
        {"class_name": "Shadow", "ascendancy": "Assassin"},
        None,
    )
    assert block_from_mem is not None
    assert "Weak Points" in block_from_mem

    block_from_asc_only = agent._passive_plan_block(
        "How many points to reach Weak Points?",
        {"ascendancy": "Assassin"},
        None,
    )
    assert block_from_asc_only is not None
    assert "Weak Points" in block_from_asc_only

    # Auto-memory recognizes class-variant notable in an existing Shadow session
    cls, asc, nodes = agent._stated_class_and_nodes(
        "I just allocated Weak Points.", fallback_class="Shadow", fallback_ascendancy="Assassin"
    )
    assert cls is None and asc is None
    assert "Weak Points" in nodes

    # Multi-clause statement in a fresh session carries detected class into subsequent clauses
    cls2, _asc2, nodes2 = agent._stated_class_and_nodes("I am playing Shadow. I took Weak Points.")
    assert cls2 == "Shadow"
    assert "Weak Points" in nodes2


def test_mobalytics_parser_resolves_class_variant_passives():
    import json

    from app.mobalytics_parser import _resolve_passive_nodes, parse_mobalytics_html

    tree_data = {"mainTree": {"selectedSlugs": ["node-13829"]}}
    shadow_passives = _resolve_passive_nodes(tree_data, class_name="Shadow")
    monk_passives = _resolve_passive_nodes(tree_data, class_name="Monk")
    assert shadow_passives["selected_ids"] == ["36479"]
    assert shadow_passives["notables"][0]["name"] == "Weak Points"
    assert monk_passives["selected_ids"] == ["36479"]
    assert monk_passives["notables"][0]["name"] == "Essence of the Storm"

    state = {
        "poe2State": {
            "apollo": {
                "graphqlV2": {
                    "queries": [
                        {
                            "state": {
                                "data": [
                                    {
                                        "game": {
                                            "documents": {
                                                "userGeneratedDocumentBySlug": {
                                                    "data": {
                                                        "tags": {"data": [{"name": "Assassin"}]},
                                                        "data": {
                                                            "name": "Shadow Impale",
                                                            "buildVariants": {
                                                                "values": [
                                                                    {
                                                                        "id": "v1",
                                                                        "passiveTree": tree_data,
                                                                    }
                                                                ]
                                                            },
                                                        },
                                                    }
                                                }
                                            }
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                }
            }
        }
    }
    html = f"<script>window.__PRELOADED_STATE__ = {json.dumps(state)};</script>"
    parsed = parse_mobalytics_html(html, "https://mobalytics.gg/poe-2/builds/shadow-impale")
    assert parsed["class_name"] == "Shadow"
    assert parsed["ascendancy"] == "Assassin"
    assert parsed["variants"][0]["passives"]["notables"][0]["name"] == "Weak Points"


def test_quest_rewards_are_known_but_never_a_place_for_points():
    tree = get_passive_tree()
    boon = next(nid for nid, n in tree.nodes.items() if n["name"] == "Uhtred's Boon")

    found = tree.search_nodes("Uhtred's Boon")["results"]
    assert [r["type"] for r in found] == ["quest_reward"]
    assert "error" in tree.plan_path("Warrior", ["Uhtred's Boon"])
    summary = tree.summarize_allocated([boon])
    assert summary["passive_points"] == 0
    assert "+10 to Spirit" in summary["totals"]


def test_update_script_keeps_what_pob2_leaves_out():
    from scripts.update_tree import merge_previous, normalize_tree

    raw = {"nodes": {
        "1": {"skill": 1, "name": "Totems", "stats": ["Totems can be Overgrown", "nThey have:", "Strikes deal 5% more"]},
        "2": {"skill": 2, "name": "Focus", "stats": ["-20% increased Spirit Reservation Efficiency"], "isSwitchable": True,
              "options": {"Duelist": {"id": 20, "name": "Guard", "stats": ["10% increased Armour"]}}},
    }}
    previous = {"nodes": {
        "1": {"stats": ["Totems can be Overgrown\n\nThey have:\nStrikes deal 4% more"]},
        "2": {"stats": ["20% reduced Spirit Reservation Efficiency of Skills"], "options": {
            "Duelist": {"id": 20, "name": "Guard", "stats": ["10% increased Armour"]},
            "Mercenary": {"id": 21, "name": "Old", "stats": ["old text"]},
        }},
    }}
    nodes = merge_previous(normalize_tree(raw, "1_0"), previous)["nodes"]

    # One stat stays one text, with the new number
    assert nodes["1"]["stats"] == ["Totems can be Overgrown\nThey have:\nStrikes deal 5% more"]
    assert nodes["2"]["stats"] == ["20% reduced Spirit Reservation Efficiency of Skills"]
    # The default class keeps its effect id, with the current text
    assert nodes["2"]["options"]["Mercenary"] == {"id": 21, "name": "Focus", "stats": nodes["2"]["stats"]}
    assert set(nodes["2"]["options"]) == {"Duelist", "Mercenary"}


def test_stats_of_several_lines_use_the_games_translation():
    from app.item_text_table import load_passive_table

    line = "All Damage is taken from Mana before Life\n50% less Mana Recovery Rate"
    assert any(line in n["stats"] for n in get_passive_tree().nodes.values())
    assert load_passive_table("tr").localize_stat(line) == (
        "Tüm hasar candan önce manadan alınır\n%50 daha az mana geri kazanım oranı"
    )
    for code in ("de", "fr", "es", "pt", "ru", "ja", "zh-TW", "ko"):
        assert load_passive_table(code).localize_stat(line) != line, code


def test_stat_parser_leaves_several_lines_out_unless_asked():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    from update_item_translations import parse_stat_descriptions

    text = 'description\n\t1 some_stat\n\t1\n\t\t# "One\\nTwo"\n\tlang "Turkish"\n\t1\n\t\t# "Bir\\nİki"\n'
    assert parse_stat_descriptions(text, "Turkish")[0] == []
    assert parse_stat_descriptions(text, "Turkish", multiline=True)[0] == [["Bir\nİki", "One\nTwo"]]
