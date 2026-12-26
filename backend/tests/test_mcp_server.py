from __future__ import annotations

import asyncio

import mcp_server


EXPECTED_TOOLS = {
    "poe2_tree_search",
    "poe2_tree_path",
    "poe2_tree_nearby",
    "poe2_wiki_search",
    "poe2_wiki_page",
    "poe2_query_items",
    "poe2_query_skills",
    "poe2_parse_items",
    "poe2_import_pob",
    "poe2_list_local_pob_builds",
    "poe2_import_local_pob",
    "poe2_parse_mobalytics",
    "poe2_trade_search_link",
    "poe2_trade_price",
    "poe2_search_gems",
    "poe2_pob_build_section",
    "poe2_passive_respec",
    "poe2_equip_compared",
}
# The only tool that changes anything (the app's own session build, never PoB2's files)
WRITING_TOOLS = {"poe2_equip_compared"}

SAMPLE_WEAPON = """Item Class: Bows
Rarity: Rare
Storm Song
Expert Dualstring Bow
--------
Physical Damage: 85-160 (augmented)
Lightning Damage: 12-180 (augmented)
Critical Hit Chance: 6.50%
Attacks per Second: 1.40
--------
Requirements:
Level: 72
--------
Item Level: 78
--------
+40% to Fire Resistance
+35% to Cold Resistance
"""


def test_mcp_tools_registered():
    tools = asyncio.run(mcp_server.mcp.list_tools())
    names = {t.name for t in tools}
    assert EXPECTED_TOOLS.issubset(names)


def test_mcp_tool_schemas_and_annotations_complete():
    tools = asyncio.run(mcp_server.mcp.list_tools())
    for tool in tools:
        assert tool.title, f"{tool.name} missing title"
        assert tool.description and not tool.description.startswith(" "), (
            f"{tool.name} has empty or leading-space description"
        )
        assert "\n    " not in tool.description, f"{tool.name} has indented description lines"
        assert tool.annotations is not None, f"{tool.name} missing annotations"
        ann = tool.annotations.model_dump(by_alias=True)
        writes = tool.name in WRITING_TOOLS
        assert ann["readOnlyHint"] is not writes, f"{tool.name} has the wrong readOnlyHint"
        assert ann["destructiveHint"] is writes, f"{tool.name} has the wrong destructiveHint"
        assert ann["idempotentHint"] is True, f"{tool.name} should be idempotentHint=True"
        assert isinstance(ann["openWorldHint"], bool), f"{tool.name} missing openWorldHint"

        schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
        for param_name, param_schema in (schema.get("properties") or {}).items():
            assert param_schema.get("description"), (
                f"{tool.name}.{param_name} missing JSON schema description"
            )


def test_mcp_tree_search_and_path():
    search = mcp_server.poe2_tree_search(query="Chaos Inoculation", node_type="keystone", limit=5)
    assert "results" in search
    assert any("Chaos Inoculation" in (m.get("name") or "") for m in search["results"])

    path = mcp_server.poe2_tree_path(start="Witch", targets=["Chaos Inoculation"])
    assert "error" not in path
    assert path.get("total_passive_points", 0) > 0


def test_mcp_tree_nearby():
    nearby = mcp_server.poe2_tree_nearby(anchor="Witch", max_distance=8, limit=5)
    assert "error" not in nearby
    assert len(nearby.get("nearby_nodes", [])) > 0


def test_mcp_parse_items():
    res = mcp_server.poe2_parse_items(SAMPLE_WEAPON)
    assert res["count"] == 1
    item = res["items"][0]
    assert item["name"] == "Storm Song"
    assert item["dps"]["total_dps"] > 0
    assert item["resistances"]["fire"] == 40
    assert item["resistances"]["cold"] == 35


def test_mcp_list_local_pob_builds():
    res = mcp_server.poe2_list_local_pob_builds()
    assert "count" in res
    assert isinstance(res["builds"], list)
    assert res["count"] == len(res["builds"])


def test_mcp_trade_price_is_off_by_default_and_sends_nothing(monkeypatch, tmp_path):
    from app.tools import trade_price

    async def no_network(*_a, **_k):
        raise AssertionError("a request to the trade site was attempted")

    monkeypatch.delenv(trade_price.ENABLE_ENV, raising=False)
    monkeypatch.setattr(trade_price, "ENV_FILE", tmp_path / "no.env")
    monkeypatch.setattr(trade_price, "SETTINGS_FILE", tmp_path / "no_settings.json")
    monkeypatch.setattr(trade_price, "load_trade_data", no_network)
    monkeypatch.setattr(trade_price, "_memory_trade_data", lambda: None)
    monkeypatch.setattr(trade_price.httpx.AsyncClient, "send", no_network)
    out = asyncio.run(mcp_server.poe2_trade_price(item_name="Greentusk"))
    assert out["error"] == "price_check_disabled"
    assert "TRADE_PRICE_CHECK_ENABLED=true" in out["message"]
    assert "not approved by Grinding Gear Games" in out["message"]


def test_mcp_trade_tools_describe_the_opt_in():
    tools = {t.name: t for t in asyncio.run(mcp_server.mcp.list_tools())}
    price = tools["poe2_trade_price"].description
    assert "OFF by default" in price and "TRADE_PRICE_CHECK_ENABLED=true" in price
    assert "undocumented API" in price and "not approved by Grinding Gear Games" in price
    assert "price_check_disabled" in price and "disclosure" in price
    link = tools["poe2_trade_search_link"].description
    assert "`unresolved`" in link and "`translations`" in link


# --- failures carry their reason ---------------------------------------------------------------
def _tool_text(result) -> str:
    """Everything an MCP client is shown for a tool call, whatever shape this SDK version returns."""
    import json as _json

    return _json.dumps(result, default=lambda o: getattr(o, "model_dump", lambda: str(o))(), ensure_ascii=False)


def test_mcp_failed_import_returns_the_reason_not_a_bare_error():
    out = asyncio.run(mcp_server.poe2_import_pob("https://evil.example/abc"))
    assert out == {
        "error": "invalid_input",
        "message": "Only pobb.in and pastebin.com links are supported.",
        "tool": "poe2_import_pob",
    }
    # Through the server itself, as a client calls it.
    shown = _tool_text(asyncio.run(mcp_server.mcp.call_tool("poe2_import_pob", {"code_or_url": "https://evil.example/abc"})))
    assert "Only pobb.in and pastebin.com links are supported." in shown and "invalid_input" in shown


def test_mcp_every_tool_reports_errors_the_same_way(monkeypatch):
    import httpx

    from app.mobalytics_parser import MOBALYTICS_BLOCKED_MESSAGE, MobalyticsBlockedError

    async def blocked(_url):
        raise MobalyticsBlockedError(MOBALYTICS_BLOCKED_MESSAGE)

    monkeypatch.setattr(mcp_server, "fetch_and_parse_mobalytics_build", blocked)
    out = asyncio.run(mcp_server.poe2_parse_mobalytics("https://mobalytics.gg/poe-2/builds/x"))
    assert out["error"] == "upstream_blocked" and "blocking automated requests" in out["message"]
    assert "pobb.in" in out["message"]

    async def http_500(*_a, **_k):
        request = httpx.Request("GET", "https://www.poe2wiki.net/w/api.php")
        raise httpx.HTTPStatusError("Server error '500'", request=request, response=httpx.Response(500, request=request))

    monkeypatch.setattr(mcp_server, "search_poe2_wiki", http_500)
    out = asyncio.run(mcp_server.poe2_wiki_search("freeze"))
    assert out["error"] == "upstream_http_error" and out["status"] == 500 and out["tool"] == "poe2_wiki_search"

    def broken(_text):
        raise RuntimeError("")

    monkeypatch.setattr(mcp_server, "parse_poe2_items", broken)
    out = mcp_server.poe2_parse_items("x")
    assert out == {"error": "tool_failed", "message": "RuntimeError", "tool": "poe2_parse_items"}
    # Every registered tool goes through the same wrapper.
    for tool in asyncio.run(mcp_server.mcp.list_tools()):
        assert hasattr(getattr(mcp_server, tool.name), "__wrapped__"), tool.name


def test_mcp_tree_search_rejects_an_unknown_class_origin():
    out = mcp_server.poe2_tree_search(query="life", class_origin="Nobody")
    assert "Unknown class origin 'Nobody'" in out["error"]
    assert "error" not in mcp_server.poe2_tree_search(query="life", class_origin="Deadeye")


def test_mcp_trade_tools_take_every_filter_the_spec_supports(monkeypatch):
    from app.tools.trade import EQUIPMENT_FILTERS

    tools = {t.name: t for t in asyncio.run(mcp_server.mcp.list_tools())}
    for name in ("poe2_trade_search_link", "poe2_trade_price"):
        schema = getattr(tools[name], "input_schema", None) or getattr(tools[name], "inputSchema", None)
        props = schema["properties"]
        for key in EQUIPMENT_FILTERS:
            assert f"min_{key}" in props and f"max_{key}" in props, (name, key)
        assert "stat_candidates" in tools[name].description
    types = mcp_server.TradeStat.model_json_schema()["properties"]["type"]["anyOf"][0]["enum"]
    assert {"explicit", "implicit", "pseudo", "rune", "augment", "sanctum", "desecrated", "skill"} <= set(types)

    specs: list[dict] = []

    async def fake(spec):
        specs.append(spec)
        return {"url": "x"}

    monkeypatch.setattr(mcp_server, "build_trade_search_link", fake)
    monkeypatch.setattr(mcp_server, "price_check", fake)
    asyncio.run(mcp_server.poe2_trade_search_link(
        category="bow", min_crit=7, max_pdps=600, min_block=20, min_rune_sockets=2,
        stats=[mcp_server.TradeStat(text="+30 to maximum Life", type="implicit")],
    ))
    asyncio.run(mcp_server.poe2_trade_price(category="shield", max_block=40, max_rune_sockets=1))
    assert specs[0] == {
        "category": "bow", "min_crit": 7, "max_pdps": 600, "min_block": 20, "min_rune_sockets": 2,
        "stats": [{"text": "+30 to maximum Life", "type": "implicit"}],
    }
    assert specs[1] == {"category": "shield", "max_block": 40, "max_rune_sockets": 1}
    # As a client sends it: plain JSON arguments.
    asyncio.run(mcp_server.mcp.call_tool(
        "poe2_trade_search_link", {"category": "ring", "stats": [{"text": "+25 to maximum Life", "type": "rune"}], "max_spirit": 50}
    ))
    assert specs[2] == {"category": "ring", "max_spirit": 50, "stats": [{"text": "+25 to maximum Life", "type": "rune"}]}


# --- gems, raw PoB2 sections and equipping -----------------------------------------------------
def test_mcp_search_gems_lists_the_supports_that_fit(monkeypatch):
    from app import pob_gems

    gems = [
        {"name": "Lightning Arrow", "support": False, "types": ["Attack"]},
        {"name": "Rapid Attacks", "support": True, "require": ["Attack"]},
        {"name": "Rapid Casting", "support": True, "require": ["Spell"]},
    ]
    monkeypatch.setattr(pob_gems, "load_gems", lambda: gems)
    out = asyncio.run(mcp_server.poe2_search_gems(for_skill="Lightning Arrow"))
    assert [g["name"] for g in out["gems"]] == ["Rapid Attacks"]


def test_mcp_search_gems_ends_the_pob2_worker(monkeypatch):
    # An MCP server stays open for hours: PoB2 must not stay loaded after the answer
    ended = []
    monkeypatch.setattr(mcp_server.pob_engine, "shutdown", lambda: ended.append(True))
    monkeypatch.setattr("app.pob_gems.load_gems", lambda: None)
    assert "error" in asyncio.run(mcp_server.poe2_search_gems(name="x"))
    assert ended == [True]


def test_mcp_pob_build_section_takes_the_path_an_import_returned(monkeypatch, tmp_path):
    from app import pob_parser

    monkeypatch.setattr(pob_parser, "BUILD_XML_CACHE_DIR", tmp_path)
    path = pob_parser.cache_build_xml("<PathOfBuilding2><Notes>hi</Notes></PathOfBuilding2>", tmp_path)
    assert mcp_server.poe2_pob_build_section(path)["sections"].keys() == {"Notes"}
    assert "hi" in mcp_server.poe2_pob_build_section(path, "notes")["xml"]
    assert "error" in mcp_server.poe2_pob_build_section("../../.env")


def test_mcp_equip_compared_needs_no_session_id(monkeypatch):
    calls = []
    monkeypatch.setattr(
        mcp_server, "equip_last_compared", lambda session_id, slot=None: calls.append((session_id, slot)) or {"ok": True}
    )
    assert asyncio.run(mcp_server.poe2_equip_compared(slot="left")) == {"ok": True}
    assert asyncio.run(mcp_server.poe2_equip_compared(session_id=" sess-42 ", slot="right")) == {"ok": True}
    assert asyncio.run(mcp_server.poe2_equip_compared(session_id="   ")) == {"ok": True}
    assert calls == [(None, "left"), ("sess-42", "right"), (None, None)]


def test_mcp_gemini_declarations_expose_session_id_for_session_tools():
    from app.ai.mcp_chat import mcp_tools_to_gemini_declarations

    tools = asyncio.run(mcp_server.mcp.list_tools())
    decls = {d["name"]: d for d in mcp_tools_to_gemini_declarations(tools)}
    for tool_name in ("poe2_passive_respec", "poe2_equip_compared"):
        props = decls[tool_name]["parameters"]["properties"]
        assert "session_id" in props
