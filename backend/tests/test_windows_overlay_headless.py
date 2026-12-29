"""Windows-only live Job Object, DPAPI/ACL, PowerShell AST, and headless overlay harness."""

from __future__ import annotations

import base64
import ctypes
import importlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LAUNCH_OVERLAY_PS1 = REPO / "launch_overlay.ps1"

pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows-only live Job Object, DPAPI/ACL, and headless overlay harness",
)


class _HeadlessWindow:
    def __init__(self) -> None:
        self.events: list[tuple[object, ...]] = []

    def show(self) -> None:
        self.events.append(("show",))

    def hide(self) -> None:
        self.events.append(("hide",))

    def resize(self, width: int, height: int) -> None:
        self.events.append(("resize", width, height))

    def move(self, x: int, y: int) -> None:
        self.events.append(("move", x, y))

    def destroy(self) -> None:
        self.events.append(("destroy",))

    def evaluate_js(self, script: str) -> None:
        self.events.append(("js", script))


def _query_owner_only_acl(path: Path) -> dict[str, object]:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell is not None, "PowerShell required on Windows CI"
    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "$acl = Get-Acl -LiteralPath $env:POA_ACL_PATH; "
        "$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
        "$sids = @($acl.Access | ForEach-Object { "
        "$_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value }); "
        "@{ protected = [bool]$acl.AreAccessRulesProtected; me = $me; sids = $sids } | ConvertTo-Json -Compress"
    )
    env = dict(os.environ)
    env["POA_ACL_PATH"] = str(path)
    proc = subprocess.run([shell, "-NoProfile", "-Command", ps_script], env=env, capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return json.loads(proc.stdout.strip())


def test_windows_live_job_object_limits_and_kill_on_close() -> None:
    from app.security import pob_sandbox

    child_code = (
        "import ctypes, json, sys\n"
        "k32 = ctypes.windll.kernel32\n"
        "k32.GetCurrentProcess.argtypes = []\n"
        "k32.GetCurrentProcess.restype = ctypes.c_void_p\n"
        "k32.IsProcessInJob.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]\n"
        "k32.IsProcessInJob.restype = ctypes.c_int\n"
        "in_job = ctypes.c_int(0)\n"
        "ok = k32.IsProcessInJob(k32.GetCurrentProcess(), None, ctypes.byref(in_job))\n"
        "print(json.dumps({'ok': bool(ok), 'in_job': bool(in_job.value)}), flush=True)\n"
        "sys.stdin.readline()\n"
        "print('EXITED_AFTER_STDIN', flush=True)\n"
    )
    spec = pob_sandbox.sandbox_spawn_spec(sys.executable, ["-c", child_code])
    proc = subprocess.Popen(
        spec.cmd,
        env=spec.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=spec.creationflags,
    )
    job_handle = None
    try:
        job_handle = pob_sandbox.attach_windows_job_object(proc)
        assert job_handle
        windll = getattr(ctypes, "windll", None)
        assert windll is not None
        k32 = windll.kernel32
        k32.QueryInformationJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
        ]
        k32.QueryInformationJobObject.restype = ctypes.c_int
        info = pob_sandbox._ExtendedLimits()
        ret_len = ctypes.c_uint32(0)
        ok = int(k32.QueryInformationJobObject(
            ctypes.c_void_p(job_handle), pob_sandbox.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(ret_len),
        ))
        assert ok != 0
        flags = int(info.BasicLimitInformation.LimitFlags)
        expected = (
            pob_sandbox.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | pob_sandbox.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | pob_sandbox.JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | pob_sandbox.JOB_OBJECT_LIMIT_PROCESS_TIME
        )
        assert (flags & expected) == expected
        assert int(info.BasicLimitInformation.ActiveProcessLimit) == 1
        assert int(info.ProcessMemoryLimit) == pob_sandbox.WORKER_MEMORY_LIMIT_BYTES
        assert proc.stdout is not None
        assert json.loads(proc.stdout.readline().strip()) == {"ok": True, "in_job": True}
        pob_sandbox.close_windows_job_object(job_handle)
        job_handle = None
        assert proc.wait(timeout=5) is not None
        assert "EXITED_AFTER_STDIN" not in proc.stdout.read()
    finally:
        if job_handle is not None:
            pob_sandbox.close_windows_job_object(job_handle)
        if proc.poll() is None:
            proc.kill()
        if proc.stdin is not None:
            proc.stdin.close()


def test_windows_live_dpapi_and_owner_only_acls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.security import http_guard, secret_store

    sample = b"poa-synthetic-dpapi-secret-9988"
    encrypted = secret_store.dpapi_transform(sample, encrypt=True)
    assert encrypted is not None and encrypted != sample
    assert secret_store.dpapi_transform(encrypted, encrypt=False) == sample

    settings_file = tmp_path / "app_settings.json"
    settings_file.write_text("{}", encoding="utf-8")
    secret_store.save_gemini_api_key("synth-win-key-1234", settings_file)
    key_file = tmp_path / "gemini_key"
    stored_text = key_file.read_text(encoding="utf-8")
    assert stored_text.startswith("dpapi-v1:")
    assert "synth-win-key-1234" not in stored_text
    assert base64.b64decode(stored_text.removeprefix("dpapi-v1:")) != b"synth-win-key-1234"
    assert secret_store.load_gemini_api_key(settings_file) == "synth-win-key-1234"
    key_acl = _query_owner_only_acl(key_file)
    assert key_acl["protected"] is True
    assert key_acl["sids"] == [key_acl["me"]]

    tok_file = tmp_path / "server_token"
    monkeypatch.setenv("POA_TOKEN_FILE", str(tok_file))
    monkeypatch.delenv("POA_SERVER_TOKEN", raising=False)
    try:
        tok = http_guard.write_server_token()
        assert tok_file.read_text(encoding="utf-8") == tok
        tok_acl = _query_owner_only_acl(tok_file)
        assert tok_acl["protected"] is True
        assert tok_acl["sids"] == [tok_acl["me"]]
    finally:
        http_guard.cleanup_server_token()


def test_launch_overlay_ps1_ast_syntax_and_no_hidden_flag() -> None:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell is not None, "PowerShell required on Windows CI"
    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "$tokens = $null; $errors = $null; "
        "$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:POA_PS1, [ref]$tokens, [ref]$errors); "
        "$errs = @($errors | ForEach-Object { $_.ToString() }); "
        "$hasHidden = [bool]$ast.Find({ param($n) "
        "$n -is [System.Management.Automation.Language.CommandParameterAst] -and $n.ParameterName -eq 'WindowStyle' }, $true); "
        "@{ errors = $errs; has_window_style = $hasHidden } | ConvertTo-Json -Compress"
    )
    env = dict(os.environ)
    env["POA_PS1"] = str(LAUNCH_OVERLAY_PS1)
    proc = subprocess.run([shell, "-NoProfile", "-Command", ps_script], env=env, capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    info = json.loads(proc.stdout.strip())
    assert info["errors"] == []
    assert info["has_window_style"] is False


def test_windows_overlay_headless_lifecycle_and_sse_contract(tmp_path: Path) -> None:
    from app.overlay_state import OverlayHub

    oa = importlib.import_module("overlay_app")
    prefs_file = tmp_path / "overlay_prefs.json"
    hub = OverlayHub(prefs_path=prefs_file)
    sub = hub.subscribe()
    try:
        hub.update_config(auto_compare_clipboard=False, opacity=0.82, click_through=True)
        ev_cfg = sub.get_nowait()
        assert ev_cfg["type"] == "preferences" and isinstance(ev_cfg["seq"], int)
        assert isinstance(ev_cfg["ts"], float) and isinstance(ev_cfg["payload"], dict)
        assert prefs_file.is_file()

        ev_cmp = hub.record_comparison("Item Class: Rings\n", {"delta": 5}, source="manual")
        assert ev_cmp["type"] == "item_compared" and int(ev_cmp["seq"]) > int(ev_cfg["seq"])
        assert sub.get_nowait()["payload"]["comparison"] == {"delta": 5}

        ev_clr = hub.clear_comparison()
        assert ev_clr["type"] == "comparison_cleared" and sub.get_nowait()["type"] == "comparison_cleared"
    finally:
        hub.unsubscribe(sub)

    win = _HeadlessWindow()
    ctrl = oa.OverlayController(port=0)
    bridge = oa.OverlayBridge(ctrl)
    ctrl.attach_window(win)
    assert bridge.set_mode("mini")["mode"] == "mini"
    assert bridge.close_overlay()["ok"] is True
    ctrl.stop()
    assert ctrl._stop_event.is_set()
    for _ in range(20):
        if ("destroy",) in win.events:
            break
        time.sleep(0.02)
    assert ("destroy",) in win.events
