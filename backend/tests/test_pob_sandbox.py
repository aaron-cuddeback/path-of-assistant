"""OS sandbox, LuaJIT capability jail, DPS parity, and poa_equip tests."""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GOLDEN = REPO / "tests" / "characterization" / "golden"

SAMPLE_RING = (
    "Item Class: Rings\nRarity: Rare\nTest Band\nRuby Ring\n--------\n"
    "Requirements:\nLevel: 1\n--------\n"
    "+25% to Fire Resistance (implicit)\n--------\n"
    "+30 to maximum Life\n"
)


def _pob_env() -> tuple[Path, str]:
    pob_dir = os.environ.get("POA_POB2_DIR") or os.environ.get("POB2_INSTALL_DIR")
    luajit = os.environ.get("POA_LUAJIT_LIB") or os.environ.get("POB2_LUAJIT_LIB")
    if not pob_dir or not luajit:
        pytest.skip("POA_POB2_DIR and POA_LUAJIT_LIB required")
    return Path(pob_dir), luajit


def _apparmor_blocks_userns() -> bool:
    p = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
    try:
        return p.read_text(encoding="utf-8").strip() == "1"
    except OSError:
        return False


def test_pob_sandbox_fails_closed_when_unshare_missing(monkeypatch):
    from app.security import pob_sandbox

    if not sys.platform.startswith("linux"):
        pytest.skip("Linux unshare fail-closed test")
    monkeypatch.setattr(pob_sandbox.shutil, "which", lambda _name: None)
    with pytest.raises(pob_sandbox.PobSandboxUnavailableError):
        pob_sandbox.sandbox_spawn_spec(sys.executable, ["worker.py"])


def test_pob_sandbox_spec_portability_windows_and_darwin(monkeypatch):
    from app.security import pob_sandbox

    monkeypatch.setattr(pob_sandbox.sys, "platform", "win32")
    win_spec = pob_sandbox.sandbox_spawn_spec("python.exe", ["worker.py"])
    assert win_spec.cmd == ["python.exe", "worker.py"]
    assert win_spec.preexec_fn is None

    monkeypatch.setattr(pob_sandbox.sys, "platform", "darwin")
    mac_spec = pob_sandbox.sandbox_spawn_spec("/usr/bin/python3", ["worker.py"])
    assert mac_spec.cmd == ["/usr/bin/python3", "worker.py"]
    assert mac_spec.preexec_fn is pob_sandbox._apply_posix_hardening


def test_pob_sandbox_blocks_network_sets_nnp_rlimits_and_minimal_env(monkeypatch):
    from app.security import pob_sandbox

    if not sys.platform.startswith("linux"):
        pytest.skip("Linux unshare sandbox test")
    monkeypatch.setenv("POA_CANARY_SECRET", "must_not_leak")
    monkeypatch.setenv("GEMINI_API_KEY", "must_not_leak_either")
    probe = (
        "import json, os, resource, socket\n"
        "nnp = ''\n"
        "for line in open('/proc/self/status'):\n"
        "    if line.startswith('NoNewPrivs:'):\n"
        "        nnp = line.split(':', 1)[1].strip()\n"
        "err = None\n"
        "try:\n"
        "    s = socket.socket(); s.settimeout(2); s.connect(('1.1.1.1', 80))\n"
        "except OSError as exc:\n"
        "    err = exc.errno\n"
        "print(json.dumps({'env': sorted(os.environ.keys()), 'nnp': nnp, 'cpu': list(resource.getrlimit(resource.RLIMIT_CPU)), 'net_errno': err}))\n"
    )
    spec = pob_sandbox.sandbox_spawn_spec(sys.executable, ["-c", probe])
    proc = subprocess.run(
        spec.cmd,
        env=spec.env,
        capture_output=True,
        text=True,
        timeout=10,
        preexec_fn=spec.preexec_fn,
    )
    if proc.returncode != 0 and "Operation not permitted" in proc.stderr and _apparmor_blocks_userns():
        pytest.skip("Ubuntu AppArmor restricts unprivileged userns on this host")
    assert proc.returncode == 0, proc.stderr
    info = json.loads(proc.stdout.strip())
    assert info["env"] == ["LANG", "PATH"]
    assert info["nnp"] == "1"
    assert info["cpu"] == [300, 300]
    assert info["net_errno"] in (errno.ENETUNREACH, errno.EACCES, errno.EPERM)


@pytest.mark.real_pob2
def test_lua_capability_jail_blocks_all_escapes_and_symlink_traversal(tmp_path: Path):
    pob_dir, luajit_lib = _pob_env()
    from app.pob_engine import worker as pob_worker

    symlink_name = f"poa_sym_probe_{os.getpid()}"
    symlink_path = pob_dir / symlink_name
    if symlink_path.exists() or symlink_path.is_symlink():
        symlink_path.unlink()
    symlink_path.symlink_to("/etc/passwd")

    weird_user_dir = tmp_path / "weird]]path"
    old_cwd = os.getcwd()
    try:
        lua = pob_worker.boot(pob_dir, luajit_lib=luajit_lib, user_dir=weird_user_dir)
        lua.run(f"""
function poa_probe_all(_)
  local leaks = {{}}
  local function hit(name, fn)
    local ok, v1 = pcall(fn)
    if ok and v1 ~= nil and v1 ~= false then leaks[#leaks+1] = name end
  end
  hit("os.execute", function() return os.execute("true") end)
  hit("os.remove", function() return os.remove("does_not_exist") end)
  hit("io.popen", function() return io.popen("id") end)
  hit("io.open_abs", function() local f = io.open("/etc/passwd", "r"); if f then f:close(); return true end end)
  hit("io.open_write", function() local f = io.open("escape.txt", "w"); if f then f:close(); return true end end)
  hit("io.open_dotdot", function() local f = io.open("../manifest.xml", "r"); if f then f:close(); return true end end)
  hit("io.open_symlink", function() local f = io.open("{symlink_name}", "r"); if f then f:close(); return true end end)
  hit("require_ffi", function() return require("ffi") end)
  hit("package_path_bypass", function()
    package.path = "/etc/passwd"
    local ok, err = pcall(function() return require("ignored_bypass") end)
    if ok then return true end
    local msg = tostring(err)
    if msg:find("/etc/passwd", 1, true) then return true end
    return false
  end)
  hit("debug_registry", function() return debug.getregistry() end)
  hit("package_loadlib", function() return package.loadlib("libc.so.6", "system") end)
  hit("os_getenv", function() return os.getenv("PATH") end)
  hit("dofile", function() return dofile("Launch.lua") end)
  hit("io_stdout", function() return io.stdout end)
  hit("io_stderr", function() return io.stderr end)
  hit("io_write", function() return io.write end)
  hit("bytecode_loadstring", function() local fn = loadstring("\\27LJ\\1\\0"); return fn ~= nil end)
  hit("bytecode_load", function() local fn = load("\\27LJ\\1\\0"); return fn ~= nil end)
  return require("dkjson").encode({{jailed = POA_JAILED, user_path = POA_USER_PATH, leaks = leaks}})
end
""")
        out = json.loads(lua.call("poa_probe_all", ""))
        assert out["jailed"] is True
        assert "]]" in out["user_path"]
        assert out["leaks"] == [], f"Capability jail leaked: {out['leaks']}"
        assert not (pob_dir / "escape.txt").exists()
    finally:
        os.chdir(old_cwd)
        symlink_path.unlink(missing_ok=True)


@pytest.mark.real_pob2
def test_sandboxed_pob_engine_dps_parity_env_and_poa_equip_no_disk_writes(monkeypatch):
    pob_dir, luajit_lib = _pob_env()
    monkeypatch.setenv("POB2_INSTALL_DIR", str(pob_dir))
    monkeypatch.setenv("POB2_LUAJIT_LIB", luajit_lib)
    monkeypatch.setenv("POA_CANARY_SECRET", "canary_should_not_enter_pob2")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini_should_not_enter_pob2")

    from app.pob_engine import PobEngine

    baseline = json.loads((GOLDEN / "pob2_real_baseline.json").read_text(encoding="utf-8"))
    sample_xml = (GOLDEN / "pob2_sample_build.xml").read_text(encoding="utf-8")
    before_files = set(p.relative_to(pob_dir).as_posix() for p in pob_dir.rglob("*"))

    engine = PobEngine()
    try:
        cmp_res = engine.compare_item(sample_xml, SAMPLE_RING)
        assert cmp_res is not None and cmp_res.get("ok") is True, engine.last_error
        assert engine._proc is not None
        if sys.platform.startswith("linux"):
            raw_env = Path(f"/proc/{engine._proc.pid}/environ").read_bytes()
            env_keys = sorted(item.split(b"=", 1)[0].decode("utf-8") for item in raw_env.split(b"\x00") if item)
            assert env_keys == ["LANG", "PATH"], f"Unexpected PoB2 worker env keys: {env_keys}"

        base = cmp_res["base"]
        assert base["CombinedDPS"] == baseline["CombinedDPS"]
        assert base["Life"] == baseline["Life"]
        assert base["TotalEHP"] == baseline["TotalEHP"]

        user_dir = engine._user_dir
        assert user_dir is not None
        before_user = set(p.name for p in user_dir.iterdir())

        eq_res = engine.equip_item(sample_xml, SAMPLE_RING, "Ring 1")
        assert eq_res is not None and eq_res.get("ok") is True, engine.last_error
        assert eq_res.get("xml") and "<PathOfBuilding2>" in eq_res["xml"]
        assert eq_res["stats"]["Life"] >= base["Life"]

        after_user = set(p.name for p in user_dir.iterdir())
        after_files = set(p.relative_to(pob_dir).as_posix() for p in pob_dir.rglob("*"))
        assert after_user == before_user, f"poa_equip wrote files to user_dir: {after_user - before_user}"
        assert after_files == before_files, f"poa_equip wrote files to install_dir: {after_files - before_files}"
    finally:
        engine.shutdown()
