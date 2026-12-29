#!/usr/bin/env python3
"""Drive live Path of Assistant entrypoints with isolated state and preserved evidence."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TypeGuard

REPO = Path(__file__).resolve().parents[4]
BACKEND = REPO / "backend"
FEATURE_NAMES: tuple[str, ...] = (
    "auth-boundaries", "passive-tree", "item-parsing", "overlay-sse", "mcp-tools", "web-ui")
_ALLOWED_ENV_KEYS: tuple[str, ...] = (
    "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "COMSPEC", "LOCALAPPDATA", "APPDATA", "WINDIR", "LANG", "LC_ALL", "PYTHONPATH",
)
BOW_SAMPLE = (
    "Item Class: Bows\nRarity: Rare\nStorm Song\nDualstring Bow\n--------\n"
    "Quality: +20% (augmented)\nPhysical Damage: 80-120 (augmented)\n"
    "Critical Strike Chance: 5.00%\nAttacks per Second: 1.50\n"
)


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _as_str_dict(val: object) -> dict[str, object]:
    if not _is_obj_dict(val):
        raise ValueError("Expected JSON object")
    return {str(k): v for k, v in val.items()}


def _minimal_env(extra: dict[str, str]) -> dict[str, str]:
    env = {key: os.environ[key] for key in _ALLOWED_ENV_KEYS if key in os.environ}
    env.update(extra)
    return env


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _http_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def _http_json(
    url: str,
    data: dict[str, object] | None = None,
    token: str | None = None,
) -> tuple[int, dict[str, object]]:
    headers: dict[str, str] = {}
    body: bytes | None = None
    method = "GET"
    if token:
        headers["X-POA-Token"] = token
    if data is not None:
        method = "POST"
        headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode("utf-8")
    status, raw = _http_request(url, method=method, headers=headers, body=body)
    decoded: object = json.loads(raw.decode("utf-8"))
    return status, _as_str_dict(decoded)


def _raw_http_probe(port: int, method: str, path: str, headers: dict[str, str]) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    try:
        conn.putrequest(method, path, skip_host=True)
        if not any(k.lower() == "host" for k in headers):
            conn.putheader("Host", f"127.0.0.1:{port}")
        for key, value in headers.items():
            conn.putheader(key, value)
        conn.endheaders()
        resp = conn.getresponse()
        return int(resp.status), resp.read().decode("utf-8", errors="replace")
    finally:
        conn.close()


def _read_state(path: Path) -> dict[str, object]:
    decoded: object = json.loads(path.read_text(encoding="utf-8"))
    return _as_str_dict(decoded)


def _require_token(state: dict[str, object]) -> str:
    raw_tf = state.get("token_file")
    if not isinstance(raw_tf, str) or not raw_tf.strip():
        raise RuntimeError("Missing token_file in state JSON; refusing unauthenticated drive.")
    tf = Path(raw_tf)
    if not tf.is_file():
        raise RuntimeError(f"Missing or empty server token file: {tf}")
    token = tf.read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError(f"Missing or empty server token file: {tf}")
    return token


def _wait_for_server(proc: subprocess.Popen[bytes], url: str, token_file: Path) -> bool:
    for _ in range(80):
        if proc.poll() is not None:
            return False
        if _server_ready(url, token_file):
            return True
        time.sleep(0.1)
    return False


def _server_ready(url: str, token_file: Path) -> bool:
    try:
        code, payload = _http_json(f"{url}/api/health")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return False
    return code == 200 and payload.get("status") == "ok" and token_file.is_file() and bool(token_file.read_text(encoding="utf-8").strip())


def _try_kill(pid: int, sig: int) -> bool:
    try:
        os.kill(pid, sig)
    except OSError:
        return not _pid_alive(pid)
    return True


def _stop_pid(pid: int) -> bool:
    if not _pid_alive(pid) or not _try_kill(pid, signal.SIGTERM):
        return True
    for _ in range(30):
        if not _pid_alive(pid):
            return True
        time.sleep(0.1)
    _try_kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    return not _pid_alive(pid)


def cmd_launch(args: argparse.Namespace) -> int:
    state_file = Path(args.state_file).resolve()
    evidence_dir = Path(args.evidence_dir).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    python_bin = str(args.python or sys.executable)
    port = _free_port()
    tmpdir = Path(tempfile.mkdtemp(prefix="poa_verify_"))
    token_file = tmpdir / "server_token"
    log_path = tmpdir / "uvicorn.log"
    env = _minimal_env(
        {"TMPDIR": str(tmpdir), "TEMP": str(tmpdir), "TMP": str(tmpdir), "POA_TOKEN_FILE": str(token_file), "PYTHONUNBUFFERED": "1"}
    )
    popen_extra = {"start_new_session": True} if os.name != "nt" else {}
    with open(log_path, "wb") as log_fp:
        proc = subprocess.Popen(
            [python_bin, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(BACKEND),
            env=env,
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            **popen_extra,
        )
    url = f"http://127.0.0.1:{port}"
    if not _wait_for_server(proc, url, token_file):
        _stop_pid(proc.pid)
        detail = log_path.read_text(encoding="utf-8", errors="replace")[-500:]
        shutil.rmtree(tmpdir, ignore_errors=True)
        print(f"ERROR: uvicorn failed to reach usable /api/health with token file: {detail}", file=sys.stderr)
        return 1
    state = {"pid": proc.pid, "port": port, "url": url, "tmpdir": str(tmpdir), "token_file": str(token_file), "python": python_bin}
    state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"action": "launch", "ok": True, **state}))
    return 0


def _doctor_token_present(state: dict[str, object]) -> bool:
    try:
        _require_token(state)
    except RuntimeError:
        return False
    return True


def _doctor_token_mode_ok(state: dict[str, object]) -> bool:
    if os.name == "nt":
        return True
    raw_tf = state.get("token_file")
    try:
        return all((isinstance(raw_tf, str), bool(str(raw_tf).strip()), (Path(str(raw_tf)).stat().st_mode & 0o777) == 0o600))
    except OSError:
        return False


def _doctor_ui_status(url: str) -> tuple[bool, bool]:
    has_ui = (REPO / "frontend" / "out" / "index.html").is_file()
    if not has_ui:
        return False, True
    status, body = _http_request(f"{url}/")
    return True, status == 200 and b"<html" in body.lower()


def _doctor_tree_status(code: int, health: dict[str, object]) -> tuple[bool, object]:
    pt = health.get("passive_tree")
    nodes = pt.get("nodes") if _is_obj_dict(pt) else None
    return (code == 200 and health.get("status") == "ok" and nodes == 5443), nodes


def cmd_doctor(args: argparse.Namespace) -> int:
    state = _read_state(Path(args.state_file))
    pid = int(str(state["pid"]))
    if not _pid_alive(pid):
        print(json.dumps({"action": "doctor", "ok": False, "reason": "pid_not_alive"}))
        return 1
    url = str(state["url"])
    token_present = _doctor_token_present(state)
    token_mode_ok = _doctor_token_mode_ok(state)
    code, health = _http_json(f"{url}/api/health")
    tree_ok, nodes = _doctor_tree_status(code, health)
    unauth_code, _ = _http_request(f"{url}/api/passive-tree/layout")
    auth_enforced = unauth_code == 401
    ui_checked, ui_ok = _doctor_ui_status(url)
    ok = all((token_present, token_mode_ok, tree_ok, auth_enforced, ui_ok))
    result = {
        "action": "doctor", "ok": ok, "pid": pid, "token_present": token_present, "token_mode_ok": token_mode_ok,
        "nodes": nodes, "auth_enforced": auth_enforced, "unauth_status": unauth_code, "ui_checked": ui_checked, "ui_ok": ui_ok,
    }
    print(json.dumps(result))
    return 0 if ok else 1


def _drive_auth_boundaries(state: dict[str, object], token: str) -> tuple[bool, dict[str, object]]:
    port = int(str(state["port"]))
    probes: tuple[tuple[str, str, str, dict[str, str], int], ...] = (
        ("missing_token_api", "GET", "/api/passive-tree/layout", {}, 401),
        ("bad_token_api", "GET", "/api/passive-tree/layout", {"X-POA-Token": "invalid-verify-token"}, 401),
        ("missing_token_sse", "GET", "/api/overlay/events", {}, 401),
        ("evil_host_header", "GET", "/api/health", {"Host": f"evil.example.com:{port}"}, 403),
        ("cross_origin_header", "GET", "/api/health", {"Origin": "http://evil.example.com"}, 403),
        ("wrong_port_origin", "GET", "/api/health", {"Origin": "http://127.0.0.1:1"}, 403),
        ("disabled_updater", "POST", "/api/update", {"X-POA-Token": token}, 410),
        ("disabled_updater_restart", "POST", "/api/update/restart", {"X-POA-Token": token}, 410),
        ("disabled_updater_on_close", "POST", "/api/update/on-close", {"X-POA-Token": token}, 410),
    )
    checks: dict[str, dict[str, object]] = {}
    all_ok = True
    for name, method, path, headers, expected in probes:
        status, _body = _raw_http_probe(port, method, path, headers)
        passed = status == expected
        all_ok = all_ok and passed
        checks[name] = {"expected": expected, "actual": status, "ok": passed}
    return all_ok, {"feature": "auth-boundaries", "ok": all_ok, "checks": checks}


def _drive_passive_tree(state: dict[str, object], token: str) -> tuple[bool, dict[str, object]]:
    code, data = _http_json(f"{state['url']}/api/passive-tree/layout", token=token)
    raw_nodes, raw_edges = data.get("nodes"), data.get("edges")
    nodes = len(raw_nodes) if _is_obj_list(raw_nodes) else 0
    edges = len(raw_edges) if _is_obj_list(raw_edges) else 0
    version = data.get("version")
    ok = all((code == 200, version == "1_0", nodes == 4500, edges > 0))
    return ok, {
        "feature": "passive-tree", "ok": ok, "status": code, "version": version, "node_count": nodes, "edge_count": edges,
    }


def _extract_physical_dps(data: dict[str, object]) -> float | None:
    items = data.get("items")
    if not _is_obj_list(items) or not items or not _is_obj_dict(items[0]):
        return None
    dps = items[0].get("dps")
    val = dps.get("physical_dps") if _is_obj_dict(dps) else None
    return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None


def _drive_item_parsing(state: dict[str, object], token: str) -> tuple[bool, dict[str, object]]:
    code, data = _http_json(f"{state['url']}/api/parse-item", data={"raw_text": BOW_SAMPLE}, token=token)
    dps = _extract_physical_dps(data)
    ok = code == 200 and dps == 150.0
    return ok, {"feature": "item-parsing", "ok": ok, "status": code, "physical_dps": dps, "body": data}


def _read_first_sse_data(resp: http.client.HTTPResponse) -> str:
    for raw in resp:
        line = raw.decode("utf-8", errors="replace").strip()
        if line.startswith("data:"):
            return line[5:].strip()
    return ""


def _drive_overlay_sse(state: dict[str, object], token: str) -> tuple[bool, dict[str, object]]:
    req = urllib.request.Request(f"{state['url']}/api/overlay/events", headers={"X-POA-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            status, first_data = int(resp.status), _read_first_sse_data(resp)
    except urllib.error.HTTPError as exc:
        return False, {"feature": "overlay-sse", "ok": False, "status": int(exc.code), "first_event": {}}
    parsed = _as_str_dict(json.loads(first_data)) if first_data else {}
    ok = all((status == 200, parsed.get("type") == "connected"))
    return ok, {"feature": "overlay-sse", "ok": ok, "status": status, "first_event": parsed}


def _await_mcp_id(stdout: object, mid: int) -> dict[str, object]:
    readline = getattr(stdout, "readline", None)
    while callable(readline):
        ln = str(readline())
        if not ln:
            break
        decoded = _as_str_dict(json.loads(ln))
        if decoded.get("id") == mid:
            return decoded
    raise RuntimeError("EOF from MCP")


def _mcp_rpc(
    proc: subprocess.Popen[str],
    mid: int | None,
    method: str,
    params: dict[str, object] | None = None,
) -> dict[str, object]:
    if proc.stdin is None or proc.stdout is None:
        raise RuntimeError("MCP stdio pipes are not open")
    msg: dict[str, object] = {"jsonrpc": "2.0", "method": method}
    if mid is not None:
        msg["id"] = mid
    if params is not None:
        msg["params"] = params
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()
    return {} if mid is None else _await_mcp_id(proc.stdout, mid)


def _extract_mcp_tools(list_resp: dict[str, object]) -> list[str]:
    result = _as_str_dict(list_resp.get("result"))
    raw_tools = result.get("tools")
    if not _is_obj_list(raw_tools):
        return []
    return sorted(str(t.get("name")) for t in raw_tools if _is_obj_dict(t) and t.get("name"))


def _drive_mcp_tools(state: dict[str, object], _token: str) -> tuple[bool, dict[str, object]]:
    tmpdir = Path(tempfile.mkdtemp(prefix="poa_mcp_drv_"))
    env = _minimal_env({"TMPDIR": str(tmpdir), "TEMP": str(tmpdir), "TMP": str(tmpdir)})
    proc = subprocess.Popen(
        [str(state["python"]), str(BACKEND / "mcp_server.py")],
        cwd=str(BACKEND),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _mcp_rpc(proc, 1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "verify", "version": "1.0"}})
        _mcp_rpc(proc, None, "notifications/initialized")
        tools = _extract_mcp_tools(_mcp_rpc(proc, 2, "tools/list"))
        srch_resp = _mcp_rpc(proc, 3, "tools/call", {"name": "poe2_tree_search", "arguments": {"query": "Chaos Inoculation", "limit": 1}})
        srch = _as_str_dict(srch_resp.get("result"))
        ok = len(tools) == 18 and not bool(srch.get("isError"))
        return ok, {"feature": "mcp-tools", "ok": ok, "tool_count": len(tools), "tools": tools, "search_is_error": srch.get("isError")}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmpdir, ignore_errors=True)


def _check_html_route(url: str) -> dict[str, object]:
    status, raw = _http_request(url)
    text = raw.decode("utf-8", errors="replace")
    lower = text.lower()
    has_html = "<html" in lower
    has_google_fonts = "fonts.googleapis.com" in lower
    has_raw_es = "new EventSource(" in text
    ok = status == 200 and has_html and not has_google_fonts and not has_raw_es
    return {"status": status, "has_html": has_html, "has_google_fonts": has_google_fonts, "has_raw_event_source": has_raw_es, "ok": ok}


def _has_static_frontend(frontend_out: Path) -> bool:
    has_index = (frontend_out / "index.html").is_file()
    has_overlay = (frontend_out / "overlay.html").is_file() or (frontend_out / "overlay" / "index.html").is_file()
    return has_index and has_overlay


def _drive_web_ui(
    state: dict[str, object],
    _token: str,
    frontend_out: Path | None = None,
) -> tuple[bool, dict[str, object]]:
    out_dir = frontend_out if frontend_out is not None else (REPO / "frontend" / "out")
    if not _has_static_frontend(out_dir):
        msg = "Static export missing. Run: npm ci --ignore-scripts --no-audit --no-fund && NEXT_PUBLIC_API_URL=\"\" npm run build in frontend/."
        return False, {"feature": "web-ui", "ok": False, "error": msg}
    url = str(state["url"])
    root_res = _check_html_route(f"{url}/")
    overlay_res = _check_html_route(f"{url}/overlay")
    ok = bool(root_res["ok"]) and bool(overlay_res["ok"])
    return ok, {"feature": "web-ui", "ok": ok, "routes": {"/": root_res, "/overlay": overlay_res}}


_DRIVERS = {
    "auth-boundaries": _drive_auth_boundaries,
    "passive-tree": _drive_passive_tree,
    "item-parsing": _drive_item_parsing,
    "overlay-sse": _drive_overlay_sse,
    "mcp-tools": _drive_mcp_tools,
    "web-ui": _drive_web_ui,
}


def _run_one_feature(
    feature: str,
    state: dict[str, object],
    token: str,
    evidence_dir: Path,
) -> tuple[bool, Path]:
    ok, out = _DRIVERS[feature](state, token)
    ev_file = evidence_dir / f"{feature}.json"
    ev_file.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return ok, ev_file


def cmd_drive(args: argparse.Namespace) -> int:
    state = _read_state(Path(args.state_file))
    evidence_dir = Path(args.evidence_dir).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    token = _require_token(state)
    feature = str(args.feature)
    if feature == "all":
        results: dict[str, bool] = {}
        for name in FEATURE_NAMES:
            ok, _ev = _run_one_feature(name, state, token, evidence_dir)
            results[name] = ok
        all_ok = all(results.values())
        summary = {"feature": "all", "ok": all_ok, "results": results}
        ev_file = evidence_dir / "all.json"
        ev_file.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps({"action": "drive", "feature": "all", "ok": all_ok, "evidence": str(ev_file)}))
        return 0 if all_ok else 1
    ok, ev_file = _run_one_feature(feature, state, token, evidence_dir)
    print(json.dumps({"action": "drive", "feature": feature, "ok": ok, "evidence": str(ev_file)}))
    return 0 if ok else 1


def cmd_cleanup(args: argparse.Namespace) -> int:
    state_file = Path(args.state_file).resolve()
    if not state_file.is_file():
        print(json.dumps({"action": "cleanup", "ok": True, "already_clean": True}))
        return 0
    state = _read_state(state_file)
    pid = int(str(state["pid"]))
    exited = _stop_pid(pid)
    shutil.rmtree(str(state["tmpdir"]), ignore_errors=True)
    state_file.unlink(missing_ok=True)
    print(json.dumps({"action": "cleanup", "ok": exited, "pid": pid, "exited": exited}))
    return 0 if exited else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_l = sub.add_parser("launch")
    p_l.add_argument("--python", default=None)
    p_l.add_argument("--state-file", required=True)
    p_l.add_argument("--evidence-dir", required=True)
    p_l.set_defaults(func=cmd_launch)
    p_d = sub.add_parser("doctor")
    p_d.add_argument("--state-file", required=True)
    p_d.set_defaults(func=cmd_doctor)
    p_dr = sub.add_parser("drive")
    p_dr.add_argument("feature", choices=[*FEATURE_NAMES, "all"])
    p_dr.add_argument("--state-file", required=True)
    p_dr.add_argument("--evidence-dir", required=True)
    p_dr.set_defaults(func=cmd_drive)
    p_c = sub.add_parser("cleanup")
    p_c.add_argument("--state-file", required=True)
    p_c.set_defaults(func=cmd_cleanup)
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
