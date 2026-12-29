"""Live golden-master characterization baseline verified against hardened upstream v1.10.3."""

from __future__ import annotations

import ctypes
import functools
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


def _health_ok(url: str) -> bool:
    try:
        return httpx.get(url, timeout=1.0).status_code == 200
    except httpx.HTTPError:
        time.sleep(0.1)
        return False


def _stop_child(proc: subprocess.Popen[bytes] | subprocess.Popen[str]) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(scope="module")
def live_server(tmp_path_factory: pytest.TempPathFactory):
    tmp = tmp_path_factory.mktemp("poa_char_srv")
    port = _free_port()
    token_file = tmp / "server_token"
    env = {
        **{k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"},
        "TMPDIR": str(tmp),
        "TEMP": str(tmp),
        "TMP": str(tmp),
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
        if not any(_health_ok(f"{base}/api/health") for _ in range(60)):
            raise RuntimeError("uvicorn failed to reach /api/health 200")
        token = token_file.read_text(encoding="utf-8").strip()
        assert token
        if sys.platform != "win32":
            assert (token_file.stat().st_mode & 0o777) == 0o600
        yield base, {"X-POA-Token": token}
    finally:
        _stop_child(proc)


def _read_rpc_response(stdout: object, mid: int) -> dict:
    assert isinstance(stdout, object) and hasattr(stdout, "readline")
    while True:
        ln = stdout.readline()
        if not ln:
            raise RuntimeError("EOF from stdio MCP server")
        data = json.loads(ln)
        if data.get("id") == mid:
            return data


def _mcp_rpc(
    proc: subprocess.Popen[str],
    mid: int | None,
    method: str,
    *,
    params: dict | None = None,
) -> dict | None:
    msg: dict = {"jsonrpc": "2.0", "method": method}
    if mid is not None:
        msg["id"] = mid
    if params is not None:
        msg["params"] = params
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()
    if mid is None:
        return None
    return _read_rpc_response(proc.stdout, mid)


def _mcp_call_sequence(calls: list[tuple[str, dict]]) -> tuple[list[str], list[dict]]:
    tmp = Path(tempfile.mkdtemp(prefix="poa_mcp_char_"))
    mcp_env = {
        k: os.environ[k]
        for k in ("PATH", "HOME", "SYSTEMROOT", "COMSPEC", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATHEXT")
        if k in os.environ
    }
    mcp_env.update({"HOME": os.environ.get("HOME", ""), "TMPDIR": str(tmp), "TEMP": str(tmp), "TMP": str(tmp)})
    proc = subprocess.Popen(
        [sys.executable, str(BACKEND / "mcp_server.py")],
        cwd=str(BACKEND),
        env=mcp_env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _mcp_rpc(
            proc,
            1,
            "initialize",
            params={"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "char", "version": "1.0"}},
        )
        _mcp_rpc(proc, None, "notifications/initialized")
        tools_resp = _mcp_rpc(proc, 2, "tools/list")
        assert tools_resp is not None
        tool_names = sorted(t["name"] for t in tools_resp["result"]["tools"])
        results = []
        for idx, (name, args) in enumerate(calls, 3):
            r = _mcp_rpc(proc, idx, "tools/call", params={"name": name, "arguments": args})
            assert r is not None
            results.append(r["result"])
        return tool_names, results
    finally:
        _stop_child(proc)


def test_http_health(live_server: tuple[str, dict[str, str]]) -> None:
    base, _ = live_server
    expected = json.loads((GOLDEN / "http_health.json").read_text(encoding="utf-8"))
    actual = httpx.get(f"{base}/api/health", timeout=5.0).json()
    assert actual == expected


def test_http_passive_tree_layout(live_server: tuple[str, dict[str, str]]) -> None:
    base, headers = live_server
    expected = json.loads((GOLDEN / "http_passive_tree_summary.json").read_text(encoding="utf-8"))
    tree = httpx.get(f"{base}/api/passive-tree/layout", headers=headers, timeout=10.0).json()
    assert tree.get("version") == expected["version"]
    assert len(tree.get("nodes", [])) == expected["node_count"] == 4500
    assert sorted(tree.keys()) == expected["keys"]


def test_http_parse_item_bow(live_server: tuple[str, dict[str, str]]) -> None:
    base, headers = live_server
    expected = json.loads((GOLDEN / "http_parse_item_bow.json").read_text(encoding="utf-8"))
    resp = httpx.post(f"{base}/api/parse-item", headers=headers, json={"raw_text": BOW_TEXT}, timeout=5.0)
    assert resp.status_code == expected["status"] == 200
    assert resp.json() == expected["body"]


def test_sse_overlay_events_connected(live_server: tuple[str, dict[str, str]]) -> None:
    base, headers = live_server
    expected = json.loads((GOLDEN / "sse_connected_frame.json").read_text(encoding="utf-8"))
    with httpx.stream("GET", f"{base}/api/overlay/events", headers=headers, timeout=5.0) as resp:
        assert resp.status_code == 200
        frame = ""
        for line in resp.iter_lines():
            if line.startswith("data:"):
                frame = line[5:].strip()
                break
    assert json.loads(frame) == expected


def _fetch_ui_route(base: str, route: str) -> tuple[str, httpx.Response]:
    return route, httpx.get(f"{base}{route}", timeout=5.0)


def test_static_ui_routes(live_server: tuple[str, dict[str, str]]) -> None:
    base, _ = live_server
    if not (REPO / "frontend" / "out" / "index.html").is_file():
        pytest.skip("frontend/out static export not built")
    expected = json.loads((GOLDEN / "ui_routes_summary.json").read_text(encoding="utf-8"))
    responses = dict(map(functools.partial(_fetch_ui_route, base), expected))
    for route, spec in expected.items():
        r = responses[route]
        assert r.status_code == spec["status"] == 200
        assert ("<html" in r.text.lower()) is spec["has_html"]


def test_mcp_stdio_golden() -> None:
    expected_tools = json.loads((GOLDEN / "mcp_tools_list.json").read_text(encoding="utf-8"))
    expected_search = json.loads((GOLDEN / "mcp_tree_search.json").read_text(encoding="utf-8"))
    expected_path = json.loads((GOLDEN / "mcp_tree_path.json").read_text(encoding="utf-8"))
    expected_parse = json.loads((GOLDEN / "mcp_parse_items.json").read_text(encoding="utf-8"))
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
    expected = json.loads((GOLDEN / "cli_poe2_tool.json").read_text(encoding="utf-8"))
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


_LUA_ABI_SPECS: tuple[tuple[str, list[type], type | None], ...] = (
    ("luaL_newstate", [], ctypes.c_void_p),
    ("luaL_openlibs", [ctypes.c_void_p], None),
    ("luaL_loadbuffer", [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p], ctypes.c_int),
    ("lua_pcall", [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int], ctypes.c_int),
    ("lua_tolstring", [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_size_t)], ctypes.c_char_p),
    ("lua_settop", [ctypes.c_void_p, ctypes.c_int], None),
    ("lua_getfield", [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p], None),
    ("lua_pushlstring", [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t], None),
)


def _init_luajit_state(luajit_lib: str) -> tuple[ctypes.CDLL, int]:
    lib = ctypes.CDLL(luajit_lib, mode=getattr(ctypes, "RTLD_GLOBAL", 0))
    for sym_name, arg_types, res_type in _LUA_ABI_SPECS:
        c_fn = getattr(lib, sym_name)
        c_fn.argtypes = arg_types
        if res_type is not None:
            c_fn.restype = res_type
    vm_handle = lib.luaL_newstate()
    lib.luaL_openlibs(vm_handle)
    return lib, vm_handle


def _weapon1_dps(slots: list[dict]) -> object:
    return next((s["stats"].get("CombinedDPS") for s in slots if s["slot"] == "Weapon 1"), None)


def _summarize_pob2_math(load_r: dict, cmp_r: dict, gems_r: dict) -> dict:
    stats = load_r.get("stats") or {}
    return {
        "load_ok": load_r.get("ok"),
        "dps_stat": load_r.get("dps_stat"),
        "CombinedDPS": stats.get("CombinedDPS"),
        "Life": stats.get("Life"),
        "TotalEHP": stats.get("TotalEHP"),
        "Weapon1_CombinedDPS": _weapon1_dps(cmp_r.get("slots") or []),
        "gems_count": len(gems_r.get("gems") or []),
    }


@pytest.mark.real_pob2
def test_pob2_unstubbed_math_golden(tmp_path: Path) -> None:
    pob_dir = os.environ.get("POA_POB2_DIR")
    luajit_lib = os.environ.get("POA_LUAJIT_LIB")
    if not pob_dir or not luajit_lib:
        pytest.skip("POA_POB2_DIR and POA_LUAJIT_LIB not set")
    expected = json.loads((GOLDEN / "pob2_real_baseline.json").read_text(encoding="utf-8"))
    sample_xml = (GOLDEN / "pob2_sample_build.xml").read_text(encoding="utf-8")
    upgrade_bow = (
        "Item Class: Bows\nRarity: Rare\nStorm Song\nDualstring Bow\n--------\n"
        "Quality: +20% (augmented)\nPhysical Damage: 120-180 (augmented)\n"
        "Critical Strike Chance: 6.50%\nAttacks per Second: 1.65\n"
    )
    headless = (BACKEND / "app" / "pob_engine" / "headless.lua").read_text(encoding="utf-8")
    old_cwd = os.getcwd()
    try:
        os.chdir(pob_dir)
        if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
            os.add_dll_directory(pob_dir)
        lib, state = _init_luajit_state(luajit_lib)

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

        cpath_ext = "dll" if sys.platform == "win32" else "so"
        lua_user_path = str(tmp_path).replace("\\", "/")
        run(
            'package.path = "lua/?.lua;lua/?/init.lua;runtime/lua/?.lua;runtime/lua/?/init.lua;'
            '../runtime/lua/?.lua;../runtime/lua/?/init.lua;" .. package.path\n'
            f'package.cpath = "./?.{cpath_ext};" .. package.cpath\nPOA_USER_PATH = [[{lua_user_path}/]]\n'
        )
        run(headless)
        actual = _summarize_pob2_math(call("poa_load_build", sample_xml), call("poa_compare", upgrade_bow), call("poa_gems", ""))
        assert actual == expected
    finally:
        os.chdir(old_cwd)
