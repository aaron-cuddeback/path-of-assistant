"""Behavioral tests for backend/scripts/* and backend/evals/run_eval.py."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from pathlib import Path

import httpx
import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[1]
for _extra_dir in (str(_BACKEND_DIR / "scripts"), str(_BACKEND_DIR / "evals")):
    if _extra_dir not in sys.path:
        sys.path.insert(0, _extra_dir)

poe2_tool = importlib.import_module("poe2_tool")
update_tree = importlib.import_module("update_tree")
update_item_translations = importlib.import_module("update_item_translations")
update_gem_passive_text = importlib.import_module("update_gem_passive_text")
update_weapon_bases = importlib.import_module("update_weapon_bases")
run_eval = importlib.import_module("run_eval")


_SAMPLE_TREE_LUA = """
    -- comment line
    return {
      classes = {
        [0] = { name = "Ranger", integerId = 2, ascendancies = { { name = "Deadeye" } } },
      },
      groups = {
        ["1"] = { x = 100.0, y = 200.0 },
      },
      constants = {
        orbitRadii = { 0, 82 },
        skillsPerOrbit = { 1, 12 },
      },
      nodes = {
        ["10"] = {
          skill = 10,
          name = "Test Keystone",
          group = 1,
          orbit = 1,
          orbitIndex = 3,
          isKeystone = true,
          isQuestReward = true,
          stats = { "nFirst Line", "-20% increased Mana Cost", "10% Spirit Reservation Efficiency" },
          connections = { { id = 11 } },
          isSwitchable = true,
          options = {
            Ranger = { name = "Ranger Opt", stats = { "n Ranger Line" }, nodeOverlay = "drop" },
          },
        },
        ["11"] = {
          skill = 11,
          name = "Neighbor Node",
          group = 1,
          orbit = 0,
          orbitIndex = 0,
          isNotable = true,
          stats = { "+15 to Dexterity" },
          out = { 10 },
        },
      },
    }
    """


def test_update_tree_lua_parser_and_normalize() -> None:
    parsed = update_tree.LuaTableParser(_SAMPLE_TREE_LUA).parse()
    assert isinstance(parsed, dict)
    norm = update_tree.normalize_tree(parsed, "1_0")
    assert norm["version"] == "1_0"
    nodes = norm["nodes"]
    assert isinstance(nodes, dict)
    n10 = nodes["10"]
    assert n10["stats"] == [
        "First Line",
        "20% reduced Mana Cost",
        "10% Spirit Reservation Efficiency of Skills",
    ]
    assert n10["neighbors"] == ["11"]
    assert n10["x"] == 182.0
    assert n10["y"] == 200.0
    assert n10["isQuestReward"] is True
    assert "nodeOverlay" not in n10["options"]["Ranger"]


def test_update_tree_merge_previous() -> None:
    parsed = update_tree.LuaTableParser(_SAMPLE_TREE_LUA).parse()
    assert isinstance(parsed, dict)
    norm = update_tree.normalize_tree(parsed, "1_0")
    previous = {
        "nodes": {
            "10": {
                "stats": ["First Line\n20% reduced Mana Cost", "10% Spirit Reservation Efficiency of Skills"],
                "options": {
                    "Ranger": {"stats": ["Ranger Line"]},
                    "Witch": {"id": 999, "name": "Old", "stats": ["Old"]},
                },
            }
        }
    }
    merged = update_tree.merge_previous(norm, previous)
    merged_n10 = merged["nodes"]["10"]
    assert len(merged_n10["stats"]) == 2
    assert "Witch" in merged_n10["options"]


def test_update_tree_parser_edge_cases_and_errors() -> None:
    assert update_tree.LuaTableParser('{ [1] = "a", [2] = "b" }').parse() == ["a", "b"]
    with pytest.raises(ValueError, match="Expected Lua number"):
        update_tree.LuaTableParser("-").parse()
    with pytest.raises(ValueError, match="Expected '\\]'"):
        update_tree.LuaTableParser("{ [1 = 2 }").parse()
    with pytest.raises(ValueError, match="Expected '='"):
        update_tree.LuaTableParser("{ [1] 2 }").parse()


def test_update_tree_normalize_edge_cases() -> None:
    raw: dict[str, object] = {
        "classes": "invalid",
        "groups": [{"x": 10.0, "y": 20.0}, {"x": 5.0}],
        "constants": {"orbitRadii": {"0": 0, "1": 100}, "skillsPerOrbit": {"2": 4}},
        "nodes": [
            {
                "skill": 1,
                "name": "ListNode",
                "group": 1,
                "orbit": 1,
                "orbitIndex": 0,
                "connections": [2, "3"],
                "isSwitchable": True,
                "options": {"bad": "skip", "ok": {"name": "Opt"}},
            },
            {"skill": 2, "name": "MissingCoord", "group": 2, "isSwitchable": True, "options": {}},
            {"skill": 3, "name": "BadOpts", "group": 9, "isSwitchable": True, "options": "nope"},
        ],
    }
    norm = update_tree.normalize_tree(raw, "2_0")
    assert norm["classes"] == []
    nodes = norm["nodes"]
    assert isinstance(nodes, dict)
    assert nodes["1"]["neighbors"] == ["2", "3"]
    assert nodes["1"]["options"] == {"ok": {"name": "Opt"}}
    assert nodes["2"]["x"] is None
    assert "options" not in nodes["2"]
    assert "options" not in nodes["3"]
    assert update_tree._get_orbit_val({"0": 10}, 5, 9.0) == 9.0


def test_update_tree_merge_edge_cases() -> None:
    assert update_tree._regroup(["a"], ["x", "y"]) == ["a"]
    tree_bad: dict[str, object] = {"nodes": "not-a-dict"}
    assert update_tree.merge_previous(tree_bad, {"nodes": {}}) is tree_bad

    node_opts_bad: dict[str, object] = {"name": "N", "stats": ["a"], "options": "bad"}
    update_tree._merge_one_node_from_previous(node_opts_bad, {"options": {"A": {}}})
    assert node_opts_bad["options"] == "bad"

    node_empty_old: dict[str, object] = {"name": "N", "stats": ["a"]}
    update_tree._merge_one_node_from_previous(node_empty_old, {"options": {}})
    assert "options" not in node_empty_old

    opts: dict[str, dict[str, object]] = {"A": {"name": "A"}}
    update_tree._merge_single_option(opts, "A", {"stats": ["x"]}, {"name": "N", "stats": []})
    update_tree._merge_single_option(opts, "B", {"stats": ["x"]}, {"name": "N", "stats": []})
    assert "B" not in opts

    node_skip: dict[str, object] = {"name": "N", "stats": ["a"], "options": {}}
    update_tree._merge_one_node_from_previous(node_skip, {"options": {"Bad": "str"}})
    assert node_skip["options"] == {}


def test_update_tree_main_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    out_path = tmp_path / "tree_new.json"
    monkeypatch.setattr(update_tree, "OUT_PATH", out_path)
    monkeypatch.setattr(sys, "argv", ["update_tree.py", "2_0"])
    monkeypatch.setattr(
        update_tree.httpx,
        "get",
        lambda *_a, **_kw: httpx.Response(200, text="return { 1, 2 }", request=httpx.Request("GET", "https://example.com")),
    )
    with pytest.raises(ValueError, match="must be a dict"):
        update_tree.main()

    monkeypatch.setattr(
        update_tree.httpx,
        "get",
        lambda *_a, **_kw: httpx.Response(
            200,
            text='return { classes = { { name = "Ranger" } }, nodes = { ["1"] = { skill = 1, name = "N1" } } }',
            request=httpx.Request("GET", "https://example.com"),
        ),
    )
    update_tree.main()
    assert json.loads(out_path.read_text(encoding="utf-8"))["version"] == "2_0"
    out_path.write_text(json.dumps({"version": "1_0", "nodes": {}}), encoding="utf-8")
    update_tree.main()
    assert json.loads(out_path.read_text(encoding="utf-8"))["version"] == "2_0"


def _write_utf8(pair: tuple[Path, str]) -> None:
    pair[0].write_text(pair[1], encoding="utf-8")


def test_update_weapon_bases_parse_and_local_main(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sample_lua = '''
itemBases["Dualstring Bow"] = {
\tname = "Dualstring Bow",
\ttype = "Bow",
\tweapon = { PhysicalMin = 18, PhysicalMax = 34, CritChanceBase = 5, AttackRateBase = 1.2 },
}
itemBases["Iron Ring"] = {
\tname = "Iron Ring",
\ttype = "Ring",
}
'''
    parsed = update_weapon_bases.parse_bases(sample_lua)
    assert parsed == {
        "Dualstring Bow": {
            "type": "Bow",
            "physical_min": 18,
            "physical_max": 34,
            "crit_chance": 5,
            "attacks_per_second": 1.2,
        }
    }

    lua_pairs = [
        (tmp_path / f"{fname}.lua", sample_lua if fname == "bow" else "")
        for fname in update_weapon_bases.WEAPON_FILES
    ]
    list(map(_write_utf8, lua_pairs))
    out_file = tmp_path / "out_weapons.json"
    monkeypatch.setattr(update_weapon_bases, "OUT_PATH", out_file)
    monkeypatch.setattr(sys, "argv", ["update_weapon_bases.py", str(tmp_path)])
    assert update_weapon_bases.main() == 0
    assert "Dualstring Bow" in json.loads(out_file.read_text(encoding="utf-8"))


def test_update_weapon_bases_edge_cases(tmp_path: Path) -> None:
    lua_src = '''
itemBases["No Speed Bow"] = {
\tname = "No Speed Bow",
\tweapon = { PhysicalMin = 10, Range = 12 },
}
itemBases["Typeless Sword"] = {
\tname = "Typeless Sword",
\tweapon = { PhysicalMin = 5, UnknownStat = 9, AttackRateBase = 1.4 },
}
'''
    parsed = update_weapon_bases.parse_bases(lua_src)
    assert parsed == {"Typeless Sword": {"physical_min": 5, "attacks_per_second": 1.4}}

    local_bow = tmp_path / "bow.lua"
    local_bow.write_text("-- local bow", encoding="utf-8")
    assert update_weapon_bases._read_source("bow", tmp_path, None) == "-- local bow"
    with pytest.raises(RuntimeError, match="HTTP client is required"):
        update_weapon_bases._read_source("bow", None, None)


_MINI_EXPORT_CSD = (
    'description\n1 stat_life\n1\n\t# "+{0} to maximum Life"\n'
    'lang "Turkish"\n1\n\t# "Maksimum Cana +{0}"\n'
    'description\n1 stat_multi\n1\n\t# "Line A\\nLine B"\n'
    'lang "Turkish"\n1\n\t# "Satir A\\nSatir B"\n'
    'description\n1 stat_en_only\n1\n\t# "+{0} Spirit"\n'
)

_MINI_EXPORT_TABLES: dict[str, tuple[list[dict[str, object]], list[dict[str, object]]]] = {
    "ItemClasses": ([{"Name": "Bows"}], [{"Name": "Yaylar"}]),
    "BaseItemTypes": (
        [{"Id": "Metadata/Items/Weapons/Bow1", "Name": "Short Bow", "Inflection": "i"}],
        [{"Id": "Metadata/Items/Weapons/Bow1", "Name": "Kısa Yay", "Inflection": "i"}],
    ),
    "Words": (
        [{"Wordlist": 1, "Text2": "Storm", "Inflection": ""}, {"Wordlist": 2, "Text2": "Song", "Inflection": "s"}],
        [{"Wordlist": 1, "Text2": "Fırtına", "Inflection": ""}, {"Wordlist": 2, "Text2": "Şarkı", "Inflection": "s"}],
    ),
    "ClientStrings": (
        [
            {"Id": "ItemDisplayStringRarity", "Text": "Rarity:"},
            {"Id": "RareNameFormat2Words", "Text": "{0} {1}"},
            {"Id": "MagicNamePrefix", "Text": "{0} {1}"},
            {"Id": "MagicNameSuffix", "Text": "{0} {1}"},
            {"Id": "MagicNamePrefixSuffix", "Text": "{0} {1} {2}"},
        ],
        [
            {"Id": "ItemDisplayStringRarity", "Text": "Nadirlik:"},
            {"Id": "RareNameFormat2Words", "Text": "{0} {1}"},
            {"Id": "MagicNamePrefix", "Text": "{0} {1}"},
            {"Id": "MagicNameSuffix", "Text": "{0} {1}"},
            {"Id": "MagicNamePrefixSuffix", "Text": "{0} {1} {2}"},
        ],
    ),
    "ActiveSkills": (
        [{"DisplayedName": "Spark", "Description": "Fires sparks"}],
        [{"DisplayedName": "Kıvılcım", "Description": "Kıvılcım atar"}],
    ),
    "GemEffects": ([{"SupportText": "Supports projectiles"}], [{"SupportText": "Mermileri destekler"}]),
    "PassiveSkills": ([{"Name": "Acrobatics"}], [{"Name": "Akrobasi"}]),
    "Characters": ([{"Name": "Ranger"}], [{"Name": "Okçu"}]),
    "Ascendancy": ([{"Name": "Deadeye"}], [{"Name": "Keskin Nişancı"}]),
    "Mods": (
        [{"Domain": 1, "GenerationType": 1, "Name": "Hale"}],
        [{"Domain": 1, "GenerationType": 1, "Name": "Dinç"}],
    ),
}


def _write_mini_game_export(export_dir: Path) -> None:
    files_dir = export_dir / "files"
    en_dir = export_dir / "tables" / "English"
    tr_dir = export_dir / "tables" / "Turkish"
    files_dir.mkdir(parents=True)
    en_dir.mkdir(parents=True)
    tr_dir.mkdir(parents=True)
    csd_names = ("stat_descriptions", "gem_stat_descriptions", "skill_stat_descriptions", "passive_skill_stat_descriptions")
    csd_pairs = [(files_dir / f"data@statdescriptions@{csd_name}.csd", _MINI_EXPORT_CSD) for csd_name in csd_names]
    table_pairs = [
        pair
        for name, (en_rows, tr_rows) in _MINI_EXPORT_TABLES.items()
        for pair in ((en_dir / f"{name}.json", json.dumps(en_rows)), (tr_dir / f"{name}.json", json.dumps(tr_rows)))
    ]
    list(map(_write_utf8, [*csd_pairs, *table_pairs]))


def test_update_item_and_gem_passive_translations(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    export_dir = tmp_path / "export"
    _write_mini_game_export(export_dir)

    built = update_item_translations.build(export_dir, "Turkish")
    assert built["item_classes"] == {"Yaylar": "Bows"}
    assert built["labels"]["Nadirlik"] == "Rarity"
    assert built["english_only_stats"] == ["+{0} Spirit"]

    fake_data_dir = tmp_path / "data"
    fake_data_dir.mkdir()
    seed_pairs = [
        (fake_data_dir / fname, "{}")
        for fname in ("gem_text.json", "passive_text.json", "class_text.json", "name_text.json")
    ]
    list(map(_write_utf8, seed_pairs))

    monkeypatch.setattr(update_gem_passive_text, "DATA_DIR", fake_data_dir)
    out_dir = tmp_path / "out_data"
    out_dir.mkdir()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "update_gem_passive_text.py",
            "--export-dir",
            str(export_dir),
            "--language",
            "Turkish",
            "--code",
            "tr",
            "--out-dir",
            str(out_dir),
        ],
    )
    update_gem_passive_text.main()
    assert json.loads((out_dir / "class_text.json").read_text(encoding="utf-8"))["tr"]["Ranger"] == "Okçu"
    assert json.loads((out_dir / "gem_text.json").read_text(encoding="utf-8"))["tr"]["names"]["Spark"] == "Kıvılcım"


def test_poe2_tool_cli_subcommands(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert poe2_tool.split_stat_type("pseudo:+60 total maximum Life") == {
        "text": "+60 total maximum Life",
        "type": "pseudo",
    }
    assert poe2_tool.split_stat_type("Grants Skill: Level 10 Spark") == "Grants Skill: Level 10 Spark"
    assert poe2_tool.split_node_ids("10, 20; 30") == ["10", "20", "30"]

    async def fake_wiki_search(query: str, limit: int = 5) -> dict[str, object]:
        return {"query": query, "limit": limit}

    monkeypatch.setattr(poe2_tool, "search_poe2_wiki", fake_wiki_search)
    monkeypatch.setattr(sys, "argv", ["poe2_tool.py", "wiki-search", "Spirit", "--limit", "3"])
    poe2_tool.main()
    out = json.loads(capsys.readouterr().out)
    assert out == {"query": "Spirit", "limit": 3}

    monkeypatch.setattr(sys, "argv", ["poe2_tool.py", "tree-search", "--query", "Chaos Inoculation", "--limit", "2"])
    poe2_tool.main()
    tree_out = json.loads(capsys.readouterr().out)
    assert "results" in tree_out or "nodes" in tree_out


class _StubJudge:
    def __init__(self, reply: str) -> None:
        self.reply = reply

    async def evaluate(self, _sys: str, _usr: str) -> str:
        return self.reply


def _make_eval_case(expected_domains: list[str] | None = None) -> object:
    return run_eval.EvalCase(
        id="t1",
        category="Core",
        prompt="How does Spirit work?",
        expected_domains=["poe2wiki.net"] if expected_domains is None else expected_domains,
        must_contain_any=["spirit", "mana"],
        rubric="Explain Spirit.",
    )


def _sample_sse_body() -> str:
    sse_lines = [
        ": keepalive comment",
        'data: {"type": "meta", "model": "gemini-3.5-flash", "route_reason": "fast"}',
        'data: {"type": "status", "label": "Searching wiki"}',
        'data: {"type": "token", "text": "Spirit is separate "}',
        'data: {"type": "token", "text": "from Mana."}',
        'data: {"type": "citations", "sources": [{"domain": "poe2wiki.net", "url": "https://example.com/wiki/Spirit"}]}',
        'data: {"type": "done", "usage": {"input_tokens": 10}}',
    ]
    return "\n".join(sse_lines) + "\n"


def test_run_eval_stream_and_judge() -> None:
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, text=_sample_sse_body()))
    case = _make_eval_case()

    async def _exercise() -> None:
        async with httpx.AsyncClient(transport=transport) as client:
            single = await run_eval.run_single_case(case, "wiki_only", http_client=client)
        assert single["domain_hit"] is True
        assert single["keyword_hits"] == ["spirit", "mana"]
        good_score = await run_eval.judge_case(
            _StubJudge('{"accuracy": 5, "grounding": 4, "actionability": 5, "verdict": "Great"}'),
            case,
            single,
        )
        assert good_score["overall"] == 4.67
        fallback_score = await run_eval.judge_case(_StubJudge("not json"), case, single)
        assert fallback_score["overall"] == 3.0
        err_score = await run_eval.judge_case(_StubJudge("{}"), case, {"error": "timeout", "answer": ""})
        assert err_score["overall"] == 1.0

    asyncio.run(_exercise())


def test_run_eval_report_modes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    case = _make_eval_case()
    base_result: dict[str, object] = {
        "id": "t1",
        "category": "Core",
        "latency_s": 0.1,
        "model": "gemini-3.5-flash",
        "route_reason": "fast",
        "statuses": ["Searching wiki"],
        "sources": [{"domain": "poe2wiki.net", "url": "https://example.com/wiki/Spirit"}],
        "domain_hit": True,
        "keyword_hits": ["spirit"],
        "expected_keywords": ["spirit"],
        "usage": {},
        "error": None,
        "answer": "Spirit is separate from Mana.",
    }

    async def fake_run_single(_c: object, sources_mode: str = "full") -> dict[str, object]:
        return {**base_result, "sources_mode": sources_mode}

    async def _exercise() -> None:
        monkeypatch.setattr(run_eval, "run_single_case", fake_run_single)
        judge = _StubJudge('{"accuracy": 5, "grounding": 5, "actionability": 5, "verdict": "Solid"}')
        await run_eval.main([], judge=judge, out_dir=tmp_path, cases=[case])
        assert (tmp_path / "latest_report.md").is_file()
        await run_eval.main(["--rejudge"], judge=judge, out_dir=tmp_path, cases=[case])
        await run_eval.main(["--wiki-only"], judge=judge, out_dir=tmp_path, cases=[case])
        await run_eval.main(["--compare"], judge=judge, out_dir=tmp_path, cases=[case])
        assert (tmp_path / "ab_comparison.md").is_file()

    asyncio.run(_exercise())


def test_run_eval_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    real_async_client = httpx.AsyncClient
    empty_resp: dict[str, list[object]] = {"candidates": []}
    monkeypatch.setattr(
        run_eval.httpx,
        "AsyncClient",
        lambda **_kw: real_async_client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=empty_resp))),
    )
    client = run_eval.GeminiJudgeClient(api_key="k", model="gemini-3.1-pro-preview")
    assert asyncio.run(client.evaluate("sys", "usr")) == ""

    acc = run_eval._CaseStreamAccumulator()
    acc.apply_event({"type": "citations", "sources": "not-a-list"})
    acc.apply_event({"type": "error", "message": "boom"})
    assert acc.sources == []
    assert acc.error == "boom"
    assert run_eval._check_domain_hit([], []) is True
    assert run_eval._avg_metric([], "overall") == 0.0
    assert run_eval._avg_latency([]) == 0.0

    monkeypatch.setattr(
        run_eval.httpx,
        "AsyncClient",
        lambda **_kw: real_async_client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=_sample_sse_body()))),
    )
    owned = asyncio.run(run_eval.run_single_case(_make_eval_case([]), "full"))
    assert owned["domain_hit"] is True


def test_lua_parser_literals_and_syntax_errors() -> None:
    val = update_tree.LuaTableParser('return { ["a\\nb"] = -1.5e2, flag = false, empty = nil, list = {1, 2;} }').parse()
    assert isinstance(val, dict)
    assert val["a\nb"] == -150.0
    assert val["flag"] is False
    with pytest.raises(ValueError, match="Unterminated string"):
        update_tree.LuaTableParser('"unterminated').parse()
    with pytest.raises(ValueError, match="Unterminated table"):
        update_tree.LuaTableParser("{ 1, 2").parse()
    with pytest.raises(ValueError, match="Unexpected token"):
        update_tree.LuaTableParser("???").parse()


def test_scripts_http_main_entrypoints(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gemini_resp = {"candidates": [{"content": {"parts": [{"text": '{"accuracy":5}'}]}}]}
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        run_eval.httpx,
        "AsyncClient",
        lambda **_kw: real_async_client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=gemini_resp))),
    )
    client = run_eval.GeminiJudgeClient(api_key="k", model="gemini-3.1-pro-preview")
    assert asyncio.run(client.evaluate("sys", "usr")) == '{"accuracy":5}'

    tree_out_path = tmp_path / "tree_out.json"
    tree_out_path.write_text(json.dumps({"version": "1_0", "nodes": {}}), encoding="utf-8")
    monkeypatch.setattr(update_tree, "OUT_PATH", tree_out_path)
    monkeypatch.setattr(
        update_tree.httpx,
        "get",
        lambda *_a, **_kw: httpx.Response(
            200,
            text='return { classes = { { name = "Witch", ascendancies = { { name = "Lich" } } } }, nodes = { ["1"] = { skill = 1, name = "N1" } } }',
            request=httpx.Request("GET", "https://example.com"),
        ),
    )
    monkeypatch.setattr(sys, "argv", ["update_tree.py", "1_0"])
    update_tree.main()
    assert json.loads(tree_out_path.read_text(encoding="utf-8"))["version"] == "1_0"

    real_sync_client = httpx.Client
    weapon_lua = 'itemBases["Short Bow"] = {\n\tname = "Short Bow",\n\tsubType = "Light",\n\ttype = "Bow",\n\tweapon = { PhysicalMin = 5, PhysicalMax = 10, AttackRateBase = 1.5 },\n}\n'
    monkeypatch.setattr(
        update_weapon_bases.httpx,
        "Client",
        lambda **_kw: real_sync_client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=weapon_lua))),
    )
    wb_out = tmp_path / "wb.json"
    monkeypatch.setattr(update_weapon_bases, "OUT_PATH", wb_out)
    monkeypatch.setattr(sys, "argv", ["update_weapon_bases.py"])
    assert update_weapon_bases.main() == 0
    assert json.loads(wb_out.read_text(encoding="utf-8"))["Short Bow"]["type"] == "Light Bow"
    capsys.readouterr()


def test_update_item_translations_utf16_and_cli_main(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    utf16_raw = b"\xff\xfe" + "hello".encode("utf-16-le")
    assert update_item_translations._decode_csd_bytes(utf16_raw) == "hello"
    export_dir = tmp_path / "exp2"
    _write_mini_game_export(export_dir)
    monkeypatch.setattr(update_item_translations, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["update_item_translations.py", "--export-dir", str(export_dir), "--language", "Turkish"])
    update_item_translations.main()
    out_file = tmp_path / "item_text_turkish.json"
    assert out_file.is_file()
    assert json.loads(out_file.read_text(encoding="utf-8"))["language"] == "Turkish"
    assert "Wrote" in capsys.readouterr().out


def _stub_poe2_tool_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _stub_async(*_a: object, **_kw: object) -> dict[str, object]:
        return {"ok": True}

    stubs: dict[str, object] = {
        "get_poe2_wiki_page": _stub_async,
        "query_poe2_items": _stub_async,
        "query_poe2_skills": _stub_async,
        "price_check": _stub_async,
        "build_section": lambda _i, _s: {"ok": True},
        "respec_for_session": lambda *_a: {"ok": True},
        "equip_last_compared": lambda *_a, **_kw: {"ok": True},
    }
    for attr, fn in stubs.items():
        monkeypatch.setattr(poe2_tool, attr, fn)


@pytest.mark.parametrize(
    "cmd_argv",
    [
        ["poe2_tool.py", "wiki-page", "Spirit"],
        ["poe2_tool.py", "items", "--name", "Widowhail"],
        ["poe2_tool.py", "skills", "--name", "Spark"],
        ["poe2_tool.py", "pob-build", "--id", "abc"],
        ["poe2_tool.py", "tree-path", "--targets", "Chaos Inoculation"],
        ["poe2_tool.py", "tree-nearby"],
        ["poe2_tool.py", "trade-price", "--name", "Widowhail", "--corrupted", "no", "--min-dps", "100"],
        ["poe2_tool.py", "passive-respec", "--session", "s1"],
        ["poe2_tool.py", "equip-compared", "--session", "s1"],
    ],
)
def test_poe2_tool_remaining_subcommands(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], cmd_argv: list[str]
) -> None:
    _stub_poe2_tool_backends(monkeypatch)
    monkeypatch.setattr(sys, "argv", cmd_argv)
    poe2_tool.main()
    parsed = json.loads(capsys.readouterr().out)
    assert isinstance(parsed, dict)
    assert bool(parsed) is True


def test_update_item_translations_edge_cases(tmp_path: Path) -> None:
    csd = (
        "// leading comment\n\n"
        'description\n1 no_en\nlang "Turkish"\n1\n\t# "Yalnız"\n'
        'description\n1 mismatch\n2\n\t# "A"\n\t# "B"\nlang "Turkish"\n1\n\t# "Tek"\n'
        'description\n1 same_pair\n1\n\t# "Same"\nlang "Turkish"\n1\n\t# "Same"\n'
    )
    pairs, en_only = update_item_translations.parse_stat_descriptions(csd, "Turkish")
    assert pairs == []
    assert en_only == []
    assert update_item_translations._dedupe_longest_first([["a", "b"], ["a", "b"], ["ccc", "d"]]) == [
        ["ccc", "d"],
        ["a", "b"],
    ]

    en_dir = tmp_path / "tables" / "English"
    tr_dir = tmp_path / "tables" / "Turkish"
    en_dir.mkdir(parents=True)
    tr_dir.mkdir(parents=True)
    item_rows = (
        [{"Name": ""}, {"Name": "Same"}, {"Name": "Bow"}, {"Name": "OtherBow"}],
        [{"Name": "X"}, {"Name": "Same"}, {"Name": "Yay"}, {"Name": "Yay"}],
    )
    cs_rows = (
        [{"Id": "ItemDisplayA", "Text": "Same"}, {"Id": "ItemRequirementsLabel", "Text": "Req:"}],
        [{"Id": "ItemDisplayA", "Text": "Same"}, {"Id": "ItemRequirementsLabel", "Text": "Gerek:"}],
    )
    list(
        map(
            _write_utf8,
            [
                (en_dir / "ItemClasses.json", json.dumps(item_rows[0])),
                (tr_dir / "ItemClasses.json", json.dumps(item_rows[1])),
                (en_dir / "ClientStrings.json", json.dumps(cs_rows[0])),
                (tr_dir / "ClientStrings.json", json.dumps(cs_rows[1])),
            ],
        )
    )
    assert update_item_translations._paired_names(tmp_path, "ItemClasses", "Name", "Turkish") == {"Yay": "Bow"}
    labels = update_item_translations._build_client_labels(tmp_path, "Turkish")
    assert labels["Gerek"] == "Req"


def test_update_gem_passive_text_edge_cases(tmp_path: Path) -> None:
    en_dir = tmp_path / "tables" / "English"
    tr_dir = tmp_path / "tables" / "Turkish"
    en_dir.mkdir(parents=True)
    tr_dir.mkdir(parents=True)
    list(
        map(
            _write_utf8,
            [
                (en_dir / "Bad.json", json.dumps([{"Name": "A"}])),
                (tr_dir / "Bad.json", json.dumps([])),
                (en_dir / "PassiveSkills.json", json.dumps([{"Name": "Same"}, {"Name": ""}])),
                (tr_dir / "PassiveSkills.json", json.dumps([{"Name": "Same"}, {"Name": "X"}])),
            ],
        )
    )
    with pytest.raises(SystemExit, match="different number of rows"):
        update_gem_passive_text._load_table_rows(tmp_path, "Turkish", "Bad")
    assert update_gem_passive_text._texts(tmp_path, "Turkish", "PassiveSkills", "Name") == {}

    word_rows = [
        ({"Wordlist": 1, "Text2": "  "}, {"Text2": "skip", "Inflection": ""}),
        ({"Wordlist": 9, "Text2": "Other"}, {"Text2": "other", "Inflection": ""}),
        ({"Wordlist": 2, "Text2": "Song"}, {"Text2": "Sarki", "Inflection": "s"}),
    ]
    assert update_gem_passive_text._collect_rare_words(word_rows) == ({}, {"Song": ["Sarki", "s"]})
    mod_rows = [({"Domain": 3, "GenerationType": 1, "Name": "Mob"}, {"Name": "Canavar"})]
    assert update_gem_passive_text._collect_magic_affixes(mod_rows) == ({}, {})
    base_rows = [({"Id": "Metadata/Items/Currency/Orb", "Name": "Orb"}, {"Name": "Kure", "Inflection": ""})]
    assert update_gem_passive_text._collect_wearable_bases(base_rows) == {}


def _stub_pob_and_trade_tools(monkeypatch: pytest.MonkeyPatch, shutdowns: list[str]) -> None:
    async def _async_ok(*_a: object, **_kw: object) -> dict[str, object]:
        return {"ok": True}

    monkeypatch.setattr(poe2_tool.pob_engine, "shutdown", lambda: shutdowns.append("off"))
    monkeypatch.setattr(poe2_tool, "search_gems", lambda *_a: {"gems": []})
    monkeypatch.setattr(poe2_tool, "support_advice", lambda *_a: {"supports": []})
    monkeypatch.setattr(poe2_tool, "rune_advice", lambda *_a: {"runes": []})
    monkeypatch.setattr(poe2_tool, "try_runes", lambda *_a: {"tried": True})
    monkeypatch.setattr(poe2_tool, "build_trade_search_link", _async_ok)
    monkeypatch.setattr(poe2_tool, "build_trade_link", _async_ok)
    monkeypatch.setattr(poe2_tool, "respec_for_build", lambda *_a: {"respec": True})


@pytest.mark.parametrize(
    "case",
    [
        (["poe2_tool.py", "gems", "--query", "fire"], "gems", ""),
        (["poe2_tool.py", "support-gems", "--id", "b1"], "error", {"error": "missing"}),
        (["poe2_tool.py", "support-gems", "--id", "b1"], "supports", "<PathOfBuilding2/>"),
        (["poe2_tool.py", "runes", "--id", "b1"], "error", {"error": "missing"}),
        (["poe2_tool.py", "runes", "--id", "b1"], "runes", "<PathOfBuilding2/>"),
        (["poe2_tool.py", "runes", "--id", "b1", "--try", "Weapon 1=None"], "tried", "<PathOfBuilding2/>"),
        (["poe2_tool.py", "trade-link", "--id", "b1"], "error", ""),
        (["poe2_tool.py", "trade-link", "--id", "b1", "--slot", "Ring 1"], "ok", ""),
        (["poe2_tool.py", "trade-link", "--stat", "pseudo:+60 total maximum Life"], "ok", ""),
        (["poe2_tool.py", "passive-respec", "--build", "b1"], "respec", ""),
    ],
)
def test_poe2_tool_pob_and_trade_branches(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: tuple[list[str], str, object],
) -> None:
    cmd_argv, expected_key, stored_xml = case
    shutdowns: list[str] = []
    _stub_pob_and_trade_tools(monkeypatch, shutdowns)
    monkeypatch.setattr(poe2_tool, "stored_build_xml", lambda _id: stored_xml)
    monkeypatch.setattr(sys, "argv", cmd_argv)
    poe2_tool.main()
    parsed = json.loads(capsys.readouterr().out)
    assert expected_key in parsed


class _FakeTree:
    class_start_ids = {"ranger": "1"}

    def resolve_start_id(self, name: str) -> tuple[str | None, str]:
        return ("1", "ranger") if name == "Ranger" else (None, "")

    def plan_from_allocated(self, *_a: object, **_kw: object) -> dict[str, object]:
        return {"allocated_plan": True}

    def find_nearby_unallocated(self, *_a: object, **_kw: object) -> dict[str, object]:
        return {"nearby_unallocated": True}

    def for_character(self, *_a: object) -> _FakeTree:
        return self

    def plan_path(self, **_kw: object) -> dict[str, object]:
        return {"start_plan": True}

    def find_nearby_notables(self, **_kw: object) -> dict[str, object]:
        return {"anchor_nearby": True}


@pytest.mark.parametrize(
    ("cmd_argv", "expected_key"),
    [
        (["poe2_tool.py", "tree-search", "--class-origin", "UnknownClass"], "error"),
        (["poe2_tool.py", "tree-path", "--allocated", "1,2", "--targets", "N"], "allocated_plan"),
        (["poe2_tool.py", "tree-path", "--start", "Ranger", "--targets", "N"], "start_plan"),
        (["poe2_tool.py", "tree-nearby", "--allocated", "1,2"], "nearby_unallocated"),
        (["poe2_tool.py", "tree-nearby", "--anchor", "Ranger"], "anchor_nearby"),
    ],
)
def test_poe2_tool_tree_branches(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cmd_argv: list[str],
    expected_key: str,
) -> None:
    assert poe2_tool.split_stat_type("no colon here") == "no colon here"
    assert poe2_tool.split_stat_type("pseudo:   ") == "pseudo:   "
    monkeypatch.setattr(poe2_tool, "get_passive_tree", _FakeTree)
    monkeypatch.setattr(sys, "argv", cmd_argv)
    poe2_tool.main()
    parsed = json.loads(capsys.readouterr().out)
    assert expected_key in parsed

