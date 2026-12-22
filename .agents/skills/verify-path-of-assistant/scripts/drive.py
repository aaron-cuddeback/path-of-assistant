#!/usr/bin/env python3
"""Drive live Path of Assistant entrypoints with isolated state and preserved evidence."""

from __future__ import annotations

import argparse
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

REPO = Path(__file__).resolve().parents[4]
BACKEND = REPO / "backend"

BOW_SAMPLE = (
    "Item Class: Bows\nRarity: Rare\nStorm Song\nDualstring Bow\n--------\n"
    "Quality: +20% (augmented)\nPhysical Damage: 80-120 (augmented)\n"
    "Critical Strike Chance: 5.00%\nAttacks per Second: 1.50\n"
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _http_json(url: str, data: dict | None = None, timeout: float = 5.0, token: str | None = None) -> tuple[int, dict]:
    body = None
    headers: dict[str, str] = {}
    if token:
        headers["X-POA-Token"] = token
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _read_state(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def cmd_launch(args: argparse.Namespace) -> int:
    state_file = Path(args.state_file).resolve()
    evidence_dir = Path(args.evidence_dir).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    state_file.parent.mkdir(parents=True, exist_ok=True)

    python_bin = args.python or sys.executable
    port = _free_port()
    tmpdir = Path(tempfile.mkdtemp(prefix="poa_verify_"))
    token_file = tmpdir / "server_token"
    log_path = tmpdir / "uvicorn.log"
    env = {
        **os.environ,
        "TMPDIR": str(tmpdir),
        "TEMP": str(tmpdir),
        "TMP": str(tmpdir),
        "POA_TOKEN_FILE": str(token_file),
        "PYTHONUNBUFFERED": "1",
    }

    with open(log_path, "wb") as log_fp:
        proc = subprocess.Popen(
            [python_bin, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(BACKEND),
            env=env,
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    url = f"http://127.0.0.1:{port}"
    ready = False
    for _ in range(60):
        if proc.poll() is not None:
            break
        try:
            code, payload = _http_json(f"{url}/api/health", timeout=1.0)
            if code == 200 and payload.get("status") == "ok":
                ready = True
                break
        except (urllib.error.URLError, TimeoutError, ValueError):
            time.sleep(0.1)

    if not ready:
        try:
            os.kill(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        detail = log_path.read_text(encoding="utf-8", errors="replace")[-500:]
        shutil.rmtree(tmpdir, ignore_errors=True)
        print(f"ERROR: uvicorn failed to reach usable /api/health: {detail}", file=sys.stderr)
        return 1

    state = {"pid": proc.pid, "port": port, "url": url, "tmpdir": str(tmpdir), "token_file": str(token_file), "python": python_bin}
    state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"action": "launch", "ok": True, **state}))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    state = _read_state(Path(args.state_file))
    alive = _pid_alive(int(state["pid"]))
    if not alive:
        print(json.dumps({"action": "doctor", "ok": False, "reason": "pid_not_alive"}))
        return 1
    code, health = _http_json(f"{state['url']}/api/health", timeout=5.0)
    nodes = (health.get("passive_tree") or {}).get("nodes")
    has_ui = (REPO / "frontend" / "out" / "index.html").is_file()
    ui_ok = True
    if has_ui:
        with urllib.request.urlopen(f"{state['url']}/", timeout=5.0) as resp:
            ui_ok = resp.status == 200 and b"<html" in resp.read().lower()
    ok = code == 200 and health.get("status") == "ok" and nodes == 5422 and ui_ok
    print(json.dumps({"action": "doctor", "ok": ok, "pid": state["pid"], "nodes": nodes, "ui_checked": has_ui, "ui_ok": ui_ok}))
    return 0 if ok else 1


def cmd_drive(args: argparse.Namespace) -> int:
    state = _read_state(Path(args.state_file))
    evidence_dir = Path(args.evidence_dir).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    url = state["url"]
    feature = args.feature
    tf = Path(state["token_file"]) if state.get("token_file") else (BACKEND / "data" / "server_token")
    token = tf.read_text(encoding="utf-8").strip() if tf.is_file() else None

    if feature == "passive-tree":
        code, data = _http_json(f"{url}/api/passive-tree/layout", timeout=10.0, token=token)
        nodes = len(data.get("nodes") or [])
        out = {"feature": feature, "status": code, "version": data.get("version"), "node_count": nodes}
        ok = code == 200 and nodes == 4481
    elif feature == "item-parsing":
        code, data = _http_json(f"{url}/api/parse-item", data={"raw_text": BOW_SAMPLE}, timeout=5.0, token=token)
        dps = ((data.get("items") or [{}])[0].get("dps") or {}).get("physical_dps")
        out = {"feature": feature, "status": code, "physical_dps": dps, "body": data}
        ok = code == 200 and dps == 150.0
    elif feature == "overlay-sse":
        hdrs = {"X-POA-Token": token} if token else {}
        req = urllib.request.Request(f"{url}/api/overlay/events", headers=hdrs)
        first_data = ""
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            status = resp.status
            for raw in resp:
                line = raw.decode("utf-8", errors="replace").strip()
                if line.startswith("data:"):
                    first_data = line[5:].strip()
                    break
        parsed = json.loads(first_data) if first_data else {}
        out = {"feature": feature, "status": status, "first_event": parsed}
        ok = status == 200 and parsed.get("type") == "connected"
    elif feature == "mcp-tools":
        tmpdir = Path(tempfile.mkdtemp(prefix="poa_mcp_drv_"))
        proc = subprocess.Popen(
            [state["python"], str(BACKEND / "mcp_server.py")],
            cwd=str(BACKEND),
            env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", ""), "TMPDIR": str(tmpdir)},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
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
                        raise RuntimeError("EOF from MCP")
                    d = json.loads(ln)
                    if d.get("id") == mid:
                        return d

            rpc(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "verify", "version": "1.0"}})
            rpc(None, "notifications/initialized")
            tools = sorted(t["name"] for t in rpc(2, "tools/list")["result"]["tools"])
            srch = rpc(3, "tools/call", {"name": "poe2_tree_search", "arguments": {"query": "Chaos Inoculation", "limit": 1}})["result"]
            out = {"feature": feature, "tool_count": len(tools), "tools": tools, "search_is_error": srch.get("isError")}
            ok = len(tools) == 17 and not srch.get("isError")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            shutil.rmtree(tmpdir, ignore_errors=True)
    else:
        print(f"ERROR: unknown feature {feature}", file=sys.stderr)
        return 2

    ev_file = evidence_dir / f"{feature}.json"
    ev_file.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"action": "drive", "feature": feature, "ok": ok, "evidence": str(ev_file)}))
    return 0 if ok else 1


def cmd_cleanup(args: argparse.Namespace) -> int:
    state_file = Path(args.state_file).resolve()
    if not state_file.is_file():
        print(json.dumps({"action": "cleanup", "ok": True, "already_clean": True}))
        return 0
    state = _read_state(state_file)
    pid = int(state["pid"])
    if _pid_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        for _ in range(30):
            if not _pid_alive(pid):
                break
            time.sleep(0.1)
        if _pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    shutil.rmtree(state["tmpdir"], ignore_errors=True)
    state_file.unlink(missing_ok=True)
    exited = not _pid_alive(pid)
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
    p_dr.add_argument("feature", choices=["passive-tree", "item-parsing", "overlay-sse", "mcp-tools"])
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
