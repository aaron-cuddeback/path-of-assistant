"""Tests for Linux build support: PoB2 LuaJIT engine, Linux paths, packaging, and scripts."""

from __future__ import annotations

import os
import stat
import sys
import tarfile
from pathlib import Path

import pytest

from app import client_log, pob_parser, updater
from app.item_compare import character_unavailable
from app.pob_engine import PobEngine, find_pob2_install, has_luajit_runtime
from app.pob_engine import worker as pob_worker


def _make_pob2_lua_tree(root: Path) -> None:
    (root / "Modules").mkdir(parents=True, exist_ok=True)
    (root / "Launch.lua").write_text("-- stub Launch.lua\n", encoding="utf-8")


def test_find_pob2_install_on_linux_finds_rusty_pob(monkeypatch, tmp_path: Path):
    import app.pob_engine as engine_mod

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(engine_mod, "_configured_install_dir", lambda: "")
    monkeypatch.delenv("POB2_INSTALL_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local" / "share"))

    rusty_dir = tmp_path / ".local" / "share" / "RustyPathOfBuilding2"
    _make_pob2_lua_tree(rusty_dir)

    assert find_pob2_install() == rusty_dir


def test_find_pob2_install_on_linux_finds_flatpak_and_src_layout(monkeypatch, tmp_path: Path):
    import app.pob_engine as engine_mod

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(engine_mod, "_configured_install_dir", lambda: "")
    monkeypatch.delenv("POB2_INSTALL_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local" / "share"))

    flatpak_dir = (
        tmp_path
        / ".var"
        / "app"
        / "community.pathofbuilding.PathOfBuilding"
        / "data"
        / "RustyPathOfBuilding2"
    )
    _make_pob2_lua_tree(flatpak_dir)
    assert find_pob2_install() == flatpak_dir

    # Source checkout pointed via POB2_INSTALL_DIR resolves <repo>/src
    repo_root = tmp_path / "PathOfBuilding-PoE2"
    _make_pob2_lua_tree(repo_root / "src")
    monkeypatch.setenv("POB2_INSTALL_DIR", str(repo_root))
    assert find_pob2_install() == repo_root / "src"


def test_find_pob2_install_rejects_incomplete_directories(monkeypatch, tmp_path: Path):
    import app.pob_engine as engine_mod

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(engine_mod, "_configured_install_dir", lambda: "")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local" / "share"))

    only_modules = tmp_path / "only_modules"
    (only_modules / "Modules").mkdir(parents=True)
    monkeypatch.setenv("POB2_INSTALL_DIR", str(only_modules))
    assert find_pob2_install() is None

    only_launch = tmp_path / "only_launch"
    only_launch.mkdir()
    (only_launch / "Launch.lua").write_text("-- stub\n", encoding="utf-8")
    monkeypatch.setenv("POB2_INSTALL_DIR", str(only_launch))
    assert find_pob2_install() is None


def test_worker_user_path_preserves_utf8_on_linux(monkeypatch, tmp_path: Path):
    import tempfile

    utf8_tmp = tmp_path / "türkçe"
    utf8_tmp.mkdir()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(utf8_tmp))

    path_str = pob_worker._user_path()
    assert "türkçe" in path_str
    assert path_str.endswith("path-of-assistant-pob2/")


def test_worker_boot_sets_linux_package_paths_and_cpath(monkeypatch, tmp_path: Path):
    ran: list[str] = []

    class _FakeLua:
        def __init__(self, _install_dir: Path) -> None:
            pass

        def run(self, code: str) -> None:
            ran.append(code)

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(pob_worker, "LuaJit", _FakeLua)
    prev_cwd = os.getcwd()
    try:
        pob_worker.boot(tmp_path)
    finally:
        os.chdir(prev_cwd)

    assert len(ran) >= 2
    preamble = ran[0]
    assert "runtime/lua/?.lua" in preamble
    assert "../runtime/lua/?.lua" in preamble
    assert "./?.so;" in preamble
    assert "./?.dll;" not in preamble


def test_headless_lua_normalizes_backslashes_and_falls_back_on_missing_lua_utf8(tmp_path: Path):
    """Run headless.lua's LoadModule and require('lua-utf8') wrapper in a real LuaJIT VM."""
    import subprocess

    pob_dir = find_pob2_install()
    if sys.platform == "win32":
        if pob_dir is None:
            pytest.skip("Path of Building 2 lua51.dll not installed")
        target_dir = pob_dir
    else:
        if pob_worker.find_luajit_library() is None:
            pytest.skip("libluajit-5.1 not installed")
        target_dir = tmp_path

    backend_dir = Path(__file__).resolve().parents[1]
    headless_path = backend_dir / "app" / "pob_engine" / "headless.lua"
    runner = tmp_path / "run_lua_shim.py"
    runner.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(backend_dir)!r})\n"
        "from pathlib import Path\n"
        "from app.pob_engine import worker as pob_worker\n"
        f"lua = pob_worker.LuaJit(Path({str(target_dir)!r}))\n"
        f"headless = Path({str(headless_path)!r}).read_text(encoding='utf-8')\n"
        "bootstrap = headless.split('dofile(\"Launch.lua\")', 1)[0]\n"
        "lua_tail = r'''\n"
        "local seen_loadfile = nil\n"
        "loadfile = function(path)\n"
        "    seen_loadfile = path\n"
        "    if path:find(\"\\\\\") then return nil, \"backslash not allowed\" end\n"
        "    return function() return \"loaded:\" .. path end\n"
        "end\n"
        "function poa_test_linux_shims(_)\n"
        "    local u = require(\"lua-utf8\")\n"
        "    local formatted = u.reverse(u.gsub(u.reverse(\"1234567\"), \"(%d%d%d)\", \"%1,\"))\n"
        "    local loaded = LoadModule(\"Modules\\\\Common\")\n"
        "    return formatted .. \"|\" .. loaded .. \"|\" .. tostring(seen_loadfile)\n"
        "end\n"
        "'''\n"
        "lua.run('package.loaded[\"lua-utf8\"] = nil\\npackage.cpath = \"\"\\npackage.path = \"\"\\n' + bootstrap + lua_tail)\n"
        "print(lua.call('poa_test_linux_shims', ''))\n",
        encoding="utf-8",
    )
    res = subprocess.run(
        [sys.executable, str(runner)],
        cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "1,234,567|loaded:Modules/Common.lua|Modules/Common.lua"


def test_detect_client_txt_discovers_custom_library_via_flatpak_steam_vdf(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("POE2_CLIENT_TXT", raising=False)

    custom_lib = tmp_path / "NVMeSteam"
    client_txt = custom_lib / "steamapps" / "common" / "Path of Exile 2" / "logs" / "Client.txt"
    client_txt.parent.mkdir(parents=True)
    client_txt.write_text("2026/12/20 12:00:00 1 [INFO Client 1] : You have entered Clearfell.\n", encoding="utf-8")

    vdf = (
        tmp_path
        / ".var"
        / "app"
        / "com.valvesoftware.Steam"
        / ".local"
        / "share"
        / "Steam"
        / "steamapps"
        / "libraryfolders.vdf"
    )
    vdf.parent.mkdir(parents=True)
    vdf.write_text(f'"libraryfolders"\n{{\n\t"1"\n\t{{\n\t\t"path"\t\t"{custom_lib.as_posix()}"\n\t}}\n}}\n', encoding="utf-8")

    assert client_log.detect_client_txt_path() == client_txt


def test_agent_posix_process_group_isolation_and_kill_guard(monkeypatch):
    import signal

    from app import agent

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(signal, "SIGKILL", getattr(signal, "SIGKILL", 9), raising=False)
    assert agent._cli_subprocess_kwargs() == {"start_new_session": True}

    killed_groups: list[tuple[int, int]] = []
    killed_procs: list[int] = []

    class _Proc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def kill(self) -> None:
            killed_procs.append(self.pid)

    monkeypatch.setattr(os, "getpgrp", lambda: 100, raising=False)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: killed_groups.append((pgid, sig)), raising=False)

    # Child in its own session -> must kill process group
    monkeypatch.setattr(os, "getpgid", lambda pid: pid, raising=False)
    agent._kill_cli(_Proc(200))
    assert killed_groups == [(200, signal.SIGKILL)]
    assert killed_procs == [200]

    # Child sharing our process group -> must NOT killpg (would kill the server itself!)
    killed_groups.clear()
    killed_procs.clear()
    monkeypatch.setattr(os, "getpgid", lambda _pid: 100, raising=False)
    agent._kill_cli(_Proc(201))
    assert killed_groups == []
    assert killed_procs == [201]

    monkeypatch.setattr(sys, "platform", "win32")
    assert agent._cli_subprocess_kwargs() == {}


def test_windows_zip_bundle_sets_unix_exec_bits_and_lf_on_sh(tmp_path: Path):
    import zipfile

    repo_root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(repo_root / "installer"))
    import build_release

    stage = tmp_path / "stage" / "PathOfAssistant"
    stage.mkdir(parents=True)
    (stage / "launch_app.sh").write_bytes(b"#!/usr/bin/env bash\r\necho hi\r\n")

    old_dist = build_release.DIST_DIR
    try:
        build_release.DIST_DIR = tmp_path / "dist"
        zip_path = build_release.create_zip(stage)
    finally:
        build_release.DIST_DIR = old_dist

    with zipfile.ZipFile(zip_path, "r") as zf:
        info = zf.getinfo("PathOfAssistant/launch_app.sh")
        assert info.create_system == 3
        assert ((info.external_attr >> 16) & 0o777) == 0o755
        assert zf.read(info) == b"#!/usr/bin/env bash\necho hi\n"


def test_pob_engine_reports_missing_luajit_on_linux(monkeypatch, tmp_path: Path):
    import app.pob_engine as engine_mod

    _make_pob2_lua_tree(tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(engine_mod, "find_pob2_install", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "find_luajit_library", lambda _d=None: None)

    engine = PobEngine()
    assert has_luajit_runtime(tmp_path) is False
    assert engine.available() is False
    assert engine.unavailable_reason() == {"code": "luajit_not_installed"}

    reason = character_unavailable("luajit_not_installed")
    assert "libluajit-5.1" in reason["message"]

    monkeypatch.setattr(engine_mod, "find_luajit_library", lambda _d=None: "/usr/lib/libluajit-5.1.so.2")
    assert has_luajit_runtime(tmp_path) is True
    assert engine.available() is True
    assert engine.unavailable_reason() is None


def test_find_luajit_library_respects_env_override_on_linux(monkeypatch, tmp_path: Path):
    fake_so = tmp_path / "libluajit-5.1.so.2"
    fake_so.write_bytes(b"")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("POB2_LUAJIT_LIB", str(fake_so))

    assert pob_worker.find_luajit_library() == str(fake_so)


def test_find_local_pob2_builds_reads_xdg_documents_and_flatpak(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("POB2_BUILDS_DIR", raising=False)
    monkeypatch.delenv("USERPROFILE", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setattr(pob_parser, "_get_windows_documents_dirs", lambda: [])

    xdg_cfg = tmp_path / ".config"
    xdg_cfg.mkdir(parents=True)
    (xdg_cfg / "user-dirs.dirs").write_text('XDG_DOCUMENTS_DIR="$HOME/Dokumente"\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_cfg))

    xdg_build = tmp_path / "Dokumente" / "Path of Building (PoE2)" / "Builds" / "deadeye.xml"
    xdg_build.parent.mkdir(parents=True)
    xdg_build.write_text("<PathOfBuilding2/>", encoding="utf-8")

    flatpak_build = (
        tmp_path
        / ".var"
        / "app"
        / "community.pathofbuilding.PathOfBuilding"
        / "data"
        / "Path of Building (PoE2)"
        / "Builds"
        / "monk.xml"
    )
    flatpak_build.parent.mkdir(parents=True)
    flatpak_build.write_text("<PathOfBuilding2/>", encoding="utf-8")

    names = {b["name"] for b in pob_parser.find_local_pob2_builds()}
    assert {"deadeye", "monk"} <= names


def test_detect_client_txt_finds_flatpak_steam(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("POE2_CLIENT_TXT", raising=False)

    client_txt = (
        tmp_path
        / ".var"
        / "app"
        / "com.valvesoftware.Steam"
        / ".local"
        / "share"
        / "Steam"
        / "steamapps"
        / "common"
        / "Path of Exile 2"
        / "logs"
        / "Client.txt"
    )
    client_txt.parent.mkdir(parents=True)
    client_txt.write_text("2026/12/20 12:00:00 1 [INFO Client 1] : You have entered Clearfell.\n", encoding="utf-8")

    assert client_log.detect_client_txt_path() == client_txt


def test_linux_tar_gz_bundle_sets_executable_bits_and_lf(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(repo_root / "installer"))
    import build_release

    stage = tmp_path / "stage" / "PathOfAssistant"
    stage.mkdir(parents=True)
    (stage / "launch_app.sh").write_bytes(b"#!/usr/bin/env bash\r\necho hi\r\n")
    (stage / "backend").mkdir()
    (stage / "backend" / "main.py").write_bytes(b"print('ok')\n")

    old_dist = build_release.DIST_DIR
    try:
        build_release.DIST_DIR = tmp_path / "dist"
        tar_path = build_release.create_tar_gz(stage)
    finally:
        build_release.DIST_DIR = old_dist

    assert tar_path.name == "PathOfAssistant-linux.tar.gz"
    with tarfile.open(tar_path, "r:gz") as tf:
        sh_member = tf.getmember("PathOfAssistant/launch_app.sh")
        py_member = tf.getmember("PathOfAssistant/backend/main.py")
        assert sh_member.mode == 0o755
        assert py_member.mode == 0o644
        sh_bytes = tf.extractfile(sh_member).read()
        assert b"\r\n" not in sh_bytes
        assert sh_bytes == b"#!/usr/bin/env bash\necho hi\n"


def test_linux_shell_scripts_use_lf_and_exist():
    repo_root = Path(__file__).resolve().parents[2]
    for rel in ("launch_app.sh", "stop_app.sh", "installer/setup.sh", "installer/install-linux.sh"):
        path = repo_root / rel
        assert path.is_file(), f"Missing {rel}"
        raw = path.read_bytes()
        assert raw.startswith(b"#!/usr/bin/env bash\n"), f"{rel} must start with bash shebang and LF"
        assert b"\r\n" not in raw, f"{rel} contains CRLF line endings"


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or pob_worker.find_luajit_library() is None,
    reason="Requires Linux with libluajit-5.1 installed",
)
def test_real_linux_luajit_runs_utf8_fallback(tmp_path: Path):
    lua = pob_worker.LuaJit(tmp_path)
    headless = (Path(__file__).resolve().parents[1] / "app" / "pob_engine" / "headless.lua").read_text(encoding="utf-8")
    # Extract and run the pure-Lua utf8 fallback block directly in real Linux LuaJIT
    start = headless.index("local _utf8_fallback = {")
    end = headless.index("local l_require = require")
    snippet = headless[start:end] + """
function test_utf8(s)
    return _utf8_fallback.reverse(_utf8_fallback.gsub(_utf8_fallback.reverse(s), "(%d%d%d)", "%1,"))
end
"""
    lua.run(snippet)
    assert lua.call("test_utf8", "1234567") == "1,234,567"
