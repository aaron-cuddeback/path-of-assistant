"""Live golden-master characterization baseline verified against hardened upstream v1.10.3."""

from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
GOLDEN = Path(__file__).resolve().parent / "golden"

BOW_TEXT = (
    "Item Class: Bows\nRarity: Rare\nStorm Song\nDualstring Bow\n--------\n"
    "Quality: +20% (augmented)\nPhysical Damage: 80-120 (augmented)\n"
    "Critical Strike Chance: 5.00%\nAttacks per Second: 1.50\n"
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def live_server(tmp_path_factory: pytest.TempPathFactory):
    tmp = tmp_path_factory.mktemp("poa_char_srv")
    port = _free_port()
    token_file = tmp / "server_token"
    env = {
        **{k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"},
        "TMPDIR": str(tmp),
        "POA_TOKEN_FILE": str(token_file),
        "PYTHONUNBUFFERED": "1",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                r = httpx.get(f"{base}/api/health", timeout=1.0)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("uvicorn failed to reach /api/health 200")
        token = token_file.read_text(encoding="utf-8").strip()
        assert token and (token_file.stat().st_mode & 0o777) == 0o600
        yield base, {"X-POA-Token": token}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _mcp_call_sequence(calls: list[tuple[str, dict]]) -> tuple[list[str], list[dict]]:
    tmp = Path(tempfile.mkdtemp(prefix="poa_mcp_char_"))
    proc = subprocess.Popen(
        [sys.executable, str(BACKEND / "mcp_server.py")],
        cwd=str(BACKEND),
        env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", ""), "TMPDIR": str(tmp)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    def rpc(mid: int | None, method: str, params: dict | None = None) -> dict | None:
        msg: dict = {"jsonrpc": "2.0", "method": method}
        if mid is not None:
            msg["id"] = mid
        if params is not None:
            msg["params"] = params
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()
        if mid is None:
            return None
        while True:
            ln = proc.stdout.readline()
            if not ln:
                raise RuntimeError("EOF from stdio MCP server")
            data = json.loads(ln)
            if data.get("id") == mid:
                return data

    try:
        rpc(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "char", "version": "1.0"}})
        rpc(None, "notifications/initialized")
        tools_resp = rpc(2, "tools/list")
        assert tools_resp is not None
        tool_names = sorted(t["name"] for t in tools_resp["result"]["tools"])
        results = []
        for idx, (name, args) in enumerate(calls, 3):
            r = rpc(idx, "tools/call", {"name": name, "arguments": args})
            assert r is not None
            results.append(r["result"])
        return tool_names, results
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_http_health(live_server: tuple[str, dict[str, str]]) -> None:
    base, _ = live_server
    expected = json.loads((GOLDEN / "http_health.json").read_text())
    actual = httpx.get(f"{base}/api/health", timeout=5.0).json()
    assert actual == expected


def test_http_passive_tree_layout(live_server: tuple[str, dict[str, str]]) -> None:
    base, headers = live_server
    expected = json.loads((GOLDEN / "http_passive_tree_summary.json").read_text())
    tree = httpx.get(f"{base}/api/passive-tree/layout", headers=headers, timeout=10.0).json()
    assert tree.get("version") == expected["version"]
    assert len(tree.get("nodes", [])) == expected["node_count"] == 4500
    assert sorted(tree.keys()) == expected["keys"]


def test_http_parse_item_bow(live_server: tuple[str, dict[str, str]]) -> None:
    base, headers = live_server
    expected = json.loads((GOLDEN / "http_parse_item_bow.json").read_text())
    resp = httpx.post(f"{base}/api/parse-item", headers=headers, json={"raw_text": BOW_TEXT}, timeout=5.0)
    assert resp.status_code == expected["status"] == 200
    assert resp.json() == expected["body"]


def test_sse_overlay_events_connected(live_server: tuple[str, dict[str, str]]) -> None:
    base, headers = live_server
    expected = json.loads((GOLDEN / "sse_connected_frame.json").read_text())
    with httpx.stream("GET", f"{base}/api/overlay/events", headers=headers, timeout=5.0) as resp:
        assert resp.status_code == 200
        frame = ""
        for line in resp.iter_lines():
            if line.startswith("data:"):
                frame = line[5:].strip()
                break
    assert json.loads(frame) == expected


def test_static_ui_routes(live_server: tuple[str, dict[str, str]]) -> None:
    base, _ = live_server
    if not (REPO / "frontend" / "out" / "index.html").is_file():
        pytest.skip("frontend/out static export not built")
    expected = json.loads((GOLDEN / "ui_routes_summary.json").read_text())
    for route, spec in expected.items():
        r = httpx.get(f"{base}{route}", timeout=5.0)
        assert r.status_code == spec["status"] == 200
        assert ("<html" in r.text.lower()) is spec["has_html"]


def test_mcp_stdio_golden() -> None:
    expected_tools = json.loads((GOLDEN / "mcp_tools_list.json").read_text())
    expected_search = json.loads((GOLDEN / "mcp_tree_search.json").read_text())
    expected_path = json.loads((GOLDEN / "mcp_tree_path.json").read_text())
    expected_parse = json.loads((GOLDEN / "mcp_parse_items.json").read_text())
    tools, results = _mcp_call_sequence(
        [
            ("poe2_tree_search", {"query": "Chaos Inoculation", "limit": 3}),
            ("poe2_tree_path", {"start_class": "Ranger", "targets": ["Chaos Inoculation"]}),
            ("poe2_parse_items", {"raw_text": BOW_TEXT}),
        ]
    )
    assert tools == expected_tools and len(tools) == 18
    assert results[0] == expected_search
    assert results[1] == expected_path
    assert results[2] == expected_parse


def test_cli_poe2_tool_golden() -> None:
    expected = json.loads((GOLDEN / "cli_poe2_tool.json").read_text())
    srch = subprocess.run(
        [sys.executable, str(BACKEND / "scripts" / "poe2_tool.py"), "tree-search", "--query", "Chaos Inoculation", "--limit", "1"],
        cwd=str(BACKEND),
        capture_output=True,
        text=True,
        timeout=15,
    )
    path_r = subprocess.run(
        [sys.executable, str(BACKEND / "scripts" / "poe2_tool.py"), "tree-path", "--start", "Ranger", "--targets", "Chaos Inoculation"],
        cwd=str(BACKEND),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert srch.returncode == expected["tree_search_rc"] == 0
    assert json.loads(srch.stdout) == expected["tree_search_out"]
    assert path_r.returncode == expected["tree_path_rc"] == 0
    assert json.loads(path_r.stdout) == expected["tree_path_out"]


@pytest.mark.real_pob2
def test_pob2_unstubbed_math_golden(tmp_path: Path) -> None:
    pob_dir = os.environ.get("POA_POB2_DIR")
    luajit_lib = os.environ.get("POA_LUAJIT_LIB")
    if not pob_dir or not luajit_lib:
        pytest.skip("POA_POB2_DIR and POA_LUAJIT_LIB not set")
    expected = json.loads((GOLDEN / "pob2_real_baseline.json").read_text())
    sample_xml = (GOLDEN / "pob2_sample_build.xml").read_text()
    upgrade_bow = (
        "Item Class: Bows\nRarity: Rare\nStorm Song\nDualstring Bow\n--------\n"
        "Quality: +20% (augmented)\nPhysical Damage: 120-180 (augmented)\n"
        "Critical Strike Chance: 6.50%\nAttacks per Second: 1.65\n"
    )
    headless = (BACKEND / "app" / "pob_engine" / "headless.lua").read_text(encoding="utf-8")
    old_cwd = os.getcwd()
    try:
        os.chdir(pob_dir)
        lib = ctypes.CDLL(luajit_lib, mode=getattr(ctypes, "RTLD_GLOBAL", 0))
        lib.luaL_newstate.restype = ctypes.c_void_p
        lib.luaL_openlibs.argtypes = [ctypes.c_void_p]
        lib.luaL_loadbuffer.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p]
        lib.lua_pcall.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_size_t)]
        lib.lua_tolstring.restype = ctypes.c_char_p
        lib.lua_settop.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.lua_getfield.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]
        lib.lua_pushlstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        state = lib.luaL_newstate()
        lib.luaL_openlibs(state)

        def run(code: str) -> None:
            b = code.encode("utf-8")
            assert lib.luaL_loadbuffer(state, b, len(b), b"poa") == 0, lib.lua_tolstring(state, -1, None)
            assert lib.lua_pcall(state, 0, 0, 0) == 0, lib.lua_tolstring(state, -1, None)

        def call(fn: str, arg: str) -> dict:
            lib.lua_getfield(state, -10002, fn.encode("ascii"))
            b = arg.encode("utf-8")
            lib.lua_pushlstring(state, b, len(b))
            assert lib.lua_pcall(state, 1, 1, 0) == 0, lib.lua_tolstring(state, -1, None)
            out = lib.lua_tolstring(state, -1, None)
            lib.lua_settop(state, 0)
            return json.loads((out or b"{}").decode("utf-8", errors="replace"))

        run(
            'package.path = "lua/?.lua;lua/?/init.lua;runtime/lua/?.lua;runtime/lua/?/init.lua;'
            '../runtime/lua/?.lua;../runtime/lua/?/init.lua;" .. package.path\n'
            f'package.cpath = "./?.so;" .. package.cpath\nPOA_USER_PATH = [[{tmp_path}/]]\n'
        )
        run(headless)
        load_r = call("poa_load_build", sample_xml)
        cmp_r = call("poa_compare", upgrade_bow)
        gems_r = call("poa_gems", "")
        w1 = next((s["stats"].get("CombinedDPS") for s in (cmp_r.get("slots") or []) if s["slot"] == "Weapon 1"), None)
        actual = {
            "load_ok": load_r.get("ok"),
            "dps_stat": load_r.get("dps_stat"),
            "CombinedDPS": (load_r.get("stats") or {}).get("CombinedDPS"),
            "Life": (load_r.get("stats") or {}).get("Life"),
            "TotalEHP": (load_r.get("stats") or {}).get("TotalEHP"),
            "Weapon1_CombinedDPS": w1,
            "gems_count": len(gems_r.get("gems") or []),
        }
        assert actual == expected
    finally:
        os.chdir(old_cwd)
