"""Tests for scripts/gen_reference.py drift detection and scripts/sync_game_data.py data-only safety."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import types
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
SYNC_DATA = REPO / "scripts" / "sync_game_data.py"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.test")


def test_sync_game_data_imports_only_valid_json_and_ignores_code_changes(
    tmp_path: Path, install_updater_policy: Callable[[Path], None]
) -> None:
    upstream = tmp_path / "upstream"
    fork = tmp_path / "fork"
    _init_git_repo(upstream)
    _init_git_repo(fork)

    (upstream / "backend" / "data").mkdir(parents=True)
    (upstream / "backend" / "app").mkdir(parents=True)
    (upstream / "backend" / "data" / "tree.json").write_text('{"nodes": [1, 2, 3]}\n', encoding="utf-8")
    (upstream / "backend" / "app" / "main.py").write_text("# attacker code\n", encoding="utf-8")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "upstream update")

    install_updater_policy(fork)
    (fork / "backend" / "data").mkdir(parents=True)
    (fork / "backend" / "data" / "tree.json").write_text('{"nodes": [1]}\n', encoding="utf-8")
    (fork / "backend" / "app" / "main.py").write_text("# safe fork code\n", encoding="utf-8")
    _git(fork, "add", "-A")
    _git(fork, "commit", "-m", "fork base")

    dry = subprocess.run(
        [sys.executable, str(SYNC_DATA), "--root", str(fork), "--upstream-url", str(upstream), "--source-ref", "main", "--dry-run"],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert dry.returncode == 0, dry.stdout + dry.stderr
    dry_info = json.loads(dry.stdout)
    assert dry_info["changed_files"] == ["backend/data/tree.json"]
    assert dry_info["non_data_changes"] == []
    assert (fork / "backend" / "data" / "tree.json").read_text(encoding="utf-8") == '{"nodes": [1]}\n'

    real = subprocess.run(
        [sys.executable, str(SYNC_DATA), "--root", str(fork), "--upstream-url", str(upstream), "--source-ref", "main"],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert real.returncode == 0, real.stdout + real.stderr
    assert (fork / "backend" / "data" / "tree.json").read_text(encoding="utf-8") == '{"nodes": [1, 2, 3]}\n'
    assert (fork / "backend" / "app" / "main.py").read_text(encoding="utf-8") == "# safe fork code\n"


def test_sync_game_data_rejects_invalid_json(
    tmp_path: Path, install_updater_policy: Callable[[Path], None]
) -> None:
    upstream = tmp_path / "upstream_bad"
    fork = tmp_path / "fork_bad"
    _init_git_repo(upstream)
    _init_git_repo(fork)

    (upstream / "backend" / "data").mkdir(parents=True)
    (upstream / "backend" / "data" / "tree.json").write_text("{broken json\n", encoding="utf-8")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "bad json")

    install_updater_policy(fork)
    (fork / "backend" / "data").mkdir(parents=True)
    (fork / "backend" / "data" / "tree.json").write_text('{"ok": true}\n', encoding="utf-8")
    _git(fork, "add", "-A")
    _git(fork, "commit", "-m", "fork base")

    proc = subprocess.run(
        [sys.executable, str(SYNC_DATA), "--root", str(fork), "--upstream-url", str(upstream), "--source-ref", "main"],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode != 0
    assert "Invalid JSON" in proc.stderr
    assert (fork / "backend" / "data" / "tree.json").read_text(encoding="utf-8") == '{"ok": true}\n'


def test_sync_game_data_rejects_symlinked_data_ancestor(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    install_updater_policy: Callable[[Path], None],
) -> None:
    sd = load_script("sync_game_data")
    upstream = tmp_path / "upstream_sym"
    fork = tmp_path / "fork_sym"
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    _init_git_repo(upstream)
    _init_git_repo(fork)

    (upstream / "backend" / "data").mkdir(parents=True)
    (upstream / "backend" / "data" / "weapon_bases.json").write_text('{"ok": true}\n', encoding="utf-8")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "init")

    install_updater_policy(fork)
    (fork / "backend" / "data").symlink_to(outside)
    with pytest.raises(RuntimeError, match="symlink"):
        sd.sync_data(
            fork,
            upstream_url=str(upstream),
            source_ref="main",
            options=sd.SyncOptions(dry_run=False, allow_dirty=True),
        )
    assert list(outside.iterdir()) == []


def test_sync_game_data_rejects_hardlinked_dest(
    tmp_path: Path, load_script: Callable[[str], ModuleType]
) -> None:
    sd = load_script("sync_game_data")
    root = tmp_path / "repo_hl"
    (root / "backend" / "data").mkdir(parents=True)
    outside = tmp_path / "outside_hl.json"
    outside.write_text('{"orig": true}\n', encoding="utf-8")
    dest = root / "backend" / "data" / "weapon_bases.json"
    os.link(outside, dest)
    with pytest.raises(RuntimeError, match="hardlink"):
        sd._safe_data_dest(root, "backend/data/weapon_bases.json")
    assert outside.read_text(encoding="utf-8") == '{"orig": true}\n'


def test_sync_game_data_fails_closed_when_updater_missing(
    tmp_path: Path, load_script: Callable[[str], ModuleType]
) -> None:
    sd = load_script("sync_game_data")
    bare_root = tmp_path / "bare"
    bare_root.mkdir()
    with pytest.raises(RuntimeError, match="Missing updater policy module"):
        sd._is_protected_path("backend/data/weapon_bases.json", bare_root)


def test_sync_game_data_rejects_dest_resolve_escape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    sd = load_script("sync_game_data")
    root = tmp_path / "repo"
    (root / "backend" / "data").mkdir(parents=True)
    outside_target = tmp_path / "escaped.json"
    orig_resolve = Path.resolve

    def _fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == root / "backend" / "data" / "weapon_bases.json":
            return outside_target
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _fake_resolve)
    with pytest.raises(RuntimeError, match="outside backend/data"):
        sd._safe_data_dest(root, "backend/data/weapon_bases.json")


def _prepare_reference_fork(fork: Path, install_updater_policy: Callable[[Path], None]) -> None:
    install_updater_policy(fork)
    for rel in ("scripts/_updater_policy.py", "scripts/sync_game_data.py", "scripts/gen_reference.py"):
        dst = fork / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, dst)
    (fork / ".gitignore").write_text("__pycache__/\n*.py[cod]\n", encoding="utf-8")
    (fork / "backend" / "data").mkdir(parents=True)
    (fork / "backend" / "data" / "weapon_bases.json").write_text('{"a": 1}\n', encoding="utf-8")
    _git(fork, "add", "-A")
    _git(fork, "commit", "-m", "fork init")


def _assert_gen_ref_check_ok(fork: Path) -> None:
    proc = subprocess.run([sys.executable, str(fork / "scripts" / "gen_reference.py"), "--root", str(fork), "--check"], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_gen_reference_index_free_tracks_new_upstream_json(
    tmp_path: Path,
    install_updater_policy: Callable[[Path], None],
    load_script: Callable[[str], ModuleType],
) -> None:
    upstream = tmp_path / "upstream_new"
    fork = tmp_path / "fork_new"
    _init_git_repo(upstream)
    _init_git_repo(fork)
    _prepare_reference_fork(fork, install_updater_policy)

    (fork / "backend" / "data" / "sub").mkdir(parents=True)
    (fork / "backend" / "data" / "sub" / "nested.json").write_text('{"nested": true}\n', encoding="utf-8")
    _assert_gen_ref_check_ok(fork)
    (fork / "backend" / "data" / "sub" / "nested.json").unlink()
    (fork / "backend" / "data" / "sub").rmdir()

    (upstream / "backend" / "data").mkdir(parents=True)
    (upstream / "backend" / "data" / "weapon_bases.json").write_text('{"a": 1}\n', encoding="utf-8")
    (upstream / "backend" / "data" / "new_table.json").write_text('{"new": true}\n', encoding="utf-8")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "upstream new table")

    sync_proc = subprocess.run([sys.executable, str(fork / "scripts" / "sync_game_data.py"), "--root", str(fork), "--upstream-url", str(upstream), "--source-ref", "main"], check=False, capture_output=True, text=True)
    assert sync_proc.returncode == 0, sync_proc.stdout + sync_proc.stderr
    status = subprocess.run(["git", "-C", str(fork), "status", "--porcelain"], check=True, capture_output=True, text=True).stdout
    assert "?? backend/data/new_table.json" in status
    assert "docs/REFERENCE.md" not in status
    assert not (fork / "docs" / "REFERENCE.md").exists()
    _assert_gen_ref_check_ok(fork)
    _git(fork, "add", "backend/data/new_table.json")
    _assert_gen_ref_check_ok(fork)
    gr = load_script("gen_reference")
    assert "new_table.json" in gr.generate_markdown(fork)


@pytest.mark.parametrize("prior_flag", [False, True])
def test_sync_game_data_is_protected_path_restores_sys_path_and_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
    prior_flag: bool,
) -> None:
    sd = load_script("sync_game_data")
    custom_root = tmp_path / "custom"
    (custom_root / "backend" / "app").mkdir(parents=True)
    (custom_root / "backend" / "app" / "updater.py").write_text(
        "def is_protected_path(rel_posix: str) -> bool:\n"
        "    return rel_posix.endswith('custom_blocked.json')\n",
        encoding="utf-8",
    )
    sentinel_app = types.ModuleType("app")
    sentinel_sub = types.ModuleType("app.sentinel")
    orig_path = list(sys.path)
    orig_app = sys.modules.get("app")
    orig_sub = sys.modules.get("app.sentinel")
    monkeypatch.setattr(sys, "dont_write_bytecode", prior_flag)
    sys.modules["app"] = sentinel_app
    sys.modules["app.sentinel"] = sentinel_sub
    try:
        assert sd._is_protected_path("backend/data/custom_blocked.json", custom_root) is True
        assert sd._is_protected_path("backend/data/weapon_bases.json", custom_root) is False
        assert sys.path == orig_path
        assert sys.modules.get("app") is sentinel_app
        assert sys.modules.get("app.sentinel") is sentinel_sub
        assert sys.dont_write_bytecode is prior_flag
        assert list(custom_root.rglob("__pycache__")) == []
        assert list(custom_root.rglob("*.pyc")) == []
    finally:
        sys.path[:] = orig_path
        if orig_app is None:
            sys.modules.pop("app", None)
        else:
            sys.modules["app"] = orig_app
        if orig_sub is None:
            sys.modules.pop("app.sentinel", None)
        else:
            sys.modules["app.sentinel"] = orig_sub


@pytest.mark.parametrize("prior_flag", [False, True])
def test_gen_reference_collect_release_exclusions_writes_no_pyc_and_restores_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
    prior_flag: bool,
) -> None:
    gr = load_script("gen_reference")
    custom_root = tmp_path / "ref_root"
    (custom_root / "backend" / "app").mkdir(parents=True)
    (custom_root / "backend" / "app" / "updater.py").write_text(
        'PROTECTED_EXACT = frozenset({".env"})\n'
        'PROTECTED_DATA_PREFIXES = ("server_token",)\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "dont_write_bytecode", prior_flag)

    excluded, protected = gr._collect_release_exclusions(custom_root)

    assert excluded == []
    assert protected == ["PROTECTED_DATA_PREFIXES:server_token", "PROTECTED_EXACT:.env"]
    assert sys.dont_write_bytecode is prior_flag
    assert list(custom_root.rglob("__pycache__")) == []
    assert list(custom_root.rglob("*.pyc")) == []


def test_sync_game_data_atomic_write_blocks_post_check_symlink_swap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    sd = load_script("sync_game_data")
    repo_root = tmp_path / "repo"
    data_dir = repo_root / "backend" / "data"
    data_dir.mkdir(parents=True)
    target = data_dir / "items.json"
    target.write_text('{"v": 1}', encoding="utf-8")

    outside = tmp_path / "outside.txt"
    outside.write_text("KEEP_ME", encoding="utf-8")

    orig_mkstemp = sd.tempfile.mkstemp

    def _swap_before_write(*args: object, **kwargs: object) -> tuple[int, str]:
        result = orig_mkstemp(*args, **kwargs)
        target.unlink()
        target.symlink_to(outside)
        return result

    monkeypatch.setattr(sd.tempfile, "mkstemp", _swap_before_write)

    written = sd._atomic_write_data_file(repo_root, "backend/data/items.json", b'{"v": 2}')

    assert outside.read_text(encoding="utf-8") == "KEEP_ME"
    assert not written.is_symlink()
    assert written.read_bytes() == b'{"v": 2}'
    if sys.platform != "win32":
        assert (written.stat().st_mode & 0o777) == 0o644


_LOCK_WAITER_RUNNER = (
    "from contextlib import contextmanager\n"
    "fork_s, up_s = sys.argv[2:]\n"
    "_orig_lock = mod._exclusive_file_lock\n"
    "@contextmanager\n"
    "def _instrumented_lock(lp, timeout_s=30.0):\n"
    "    sys.stdout.write('WAITING\\n')\n"
    "    sys.stdout.flush()\n"
    "    with _orig_lock(lp, timeout_s=timeout_s):\n"
    "        sys.stdout.write('ACQUIRED\\n')\n"
    "        sys.stdout.flush()\n"
    "        yield\n"
    "mod._exclusive_file_lock = _instrumented_lock\n"
    "mod.sync_data(Path(fork_s), upstream_url=up_s, source_ref='main', options=mod.SyncOptions(dry_run=False, allow_dirty=False))\n"
)


def _setup_lock_repos(tmp_path: Path, install_updater_policy: Callable[[Path], None]) -> tuple[Path, Path]:
    upstream = tmp_path / "upstream"
    fork = tmp_path / "fork"
    _init_git_repo(upstream)
    _init_git_repo(fork)
    (upstream / "backend" / "data").mkdir(parents=True)
    (upstream / "backend" / "data" / "items.json").write_text('{"v": 2}\n', encoding="utf-8")
    _git(upstream, "add", "backend/data/items.json")
    _git(upstream, "commit", "-m", "data bump")
    install_updater_policy(fork)
    (fork / "backend" / "data").mkdir(parents=True)
    (fork / "backend" / "data" / "items.json").write_text('{"v": 1}\n', encoding="utf-8")
    _git(fork, "add", "-A")
    _git(fork, "commit", "-m", "fork base")
    return upstream, fork


def test_sync_data_acquires_lock_blocks_peer_and_rechecks_dirty_tree(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    install_updater_policy: Callable[[Path], None],
    spawn_module_subprocess: Callable[..., subprocess.Popen[str]],
    hold_exclusive_lock: Callable[..., AbstractContextManager[subprocess.Popen[str]]],
) -> None:
    upstream, fork = _setup_lock_repos(tmp_path, install_updater_policy)
    sd = load_script("sync_game_data")
    lock_path = sd._sync_lock_path(fork)
    stale_tmp = fork / "backend" / "data" / ".poa_sync_stale.tmp"
    stale_tmp.write_text("leftover", encoding="utf-8")

    with hold_exclusive_lock(SYNC_DATA, lock_path):
        with pytest.raises(TimeoutError, match="Timed out waiting for lock"), sd._exclusive_file_lock(lock_path, timeout_s=0.15):
            pass
        waiter = spawn_module_subprocess(SYNC_DATA, _LOCK_WAITER_RUNNER, str(fork), str(upstream))
        assert waiter.stdout is not None
        assert waiter.stdout.readline().strip() == "WAITING"
        assert waiter.poll() is None
        assert stale_tmp.exists()

    w_out, w_err = waiter.communicate(timeout=10)
    assert "ACQUIRED" in w_out.splitlines()
    assert waiter.returncode == 0, f"{w_out!r} {w_err!r}"
    assert not stale_tmp.exists()
    assert (fork / "backend" / "data" / "items.json").read_bytes() == b'{"v": 2}\n'

    _git(fork, "add", "backend/data/items.json")
    _git(fork, "commit", "-m", "synced")
    with hold_exclusive_lock(SYNC_DATA, lock_path):
        waiter2 = spawn_module_subprocess(SYNC_DATA, _LOCK_WAITER_RUNNER, str(fork), str(upstream))
        assert waiter2.stdout is not None
        assert waiter2.stdout.readline().strip() == "WAITING"
        assert waiter2.poll() is None
        (fork / "backend" / "data" / "items.json").write_text('{"dirty": true}\n', encoding="utf-8")

    w2_out, w2_err = waiter2.communicate(timeout=10)
    assert "ACQUIRED" in w2_out.splitlines()
    assert waiter2.returncode == 1
    assert "Working tree is dirty" in w2_err


def test_cleanup_stale_sync_temps_refuses_symlinked_backend_dir(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    sd = load_script("sync_game_data")
    outside = tmp_path / "outside"
    (outside / "data").mkdir(parents=True)
    escape_tmp = outside / "data" / ".poa_sync_escape.tmp"
    escape_tmp.write_text("keep", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        (repo / "backend").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    sd._cleanup_stale_sync_temps(repo)
    assert escape_tmp.is_file()


def test_sync_game_data_error_branches_and_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    sd = load_script("sync_game_data")
    assert sd._is_valid_data_path("../x.json", tmp_path) is False
    assert sd._is_valid_data_path("backend/other/x.json", tmp_path) is False

    bad_root = tmp_path / "bad_updater"
    (bad_root / "backend" / "app").mkdir(parents=True)
    (bad_root / "backend" / "app" / "updater.py").write_text("is_protected_path = 123\n", encoding="utf-8")
    with pytest.raises(TypeError, match="does not export is_protected_path"):
        sd._is_protected_path("backend/data/x.json", bad_root)

    sd._cleanup_stale_sync_temps(tmp_path / "nonexistent")
    esc_root = tmp_path / "esc_cleanup"
    (esc_root / "backend" / "data").mkdir(parents=True)
    orig_resolve = Path.resolve
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda self, strict=False: tmp_path / "elsewhere" if self == esc_root / "backend" / "data" else orig_resolve(self, strict=strict),
    )
    assert sd._safe_data_dir_for_cleanup(esc_root) is None
    monkeypatch.undo()

    sym_tmp = esc_root / "backend" / "data" / ".poa_sync_link.tmp"
    sym_tmp.symlink_to(tmp_path / "missing_target")
    sd._cleanup_stale_sync_temps(esc_root)
    assert sym_tmp.is_symlink()

    monkeypatch.setattr(sd.shutil, "which", lambda _name: None)
    with pytest.raises(RuntimeError, match="git executable not found"):
        sd._git_bin()


def test_sync_game_data_atomic_write_cleanup_and_lock_edge_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    import errno

    sd = load_script("sync_game_data")
    repo = tmp_path / "repo_err"
    (repo / "backend" / "data").mkdir(parents=True)
    monkeypatch.setattr(sd.os, "replace", lambda _src, _dst: (_ for _ in ()).throw(OSError("replace failed")))
    with pytest.raises(OSError, match="replace failed"):
        sd._atomic_write_data_file(repo, "backend/data/items.json", b"{}")
    assert list((repo / "backend" / "data").glob(".poa_sync_*")) == []
    monkeypatch.undo()

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "msvcrt", None)
        for plat in ("linux", "win32"):
            mp.setattr(sd.sys, "platform", plat)
            with (
                open(tmp_path / "l.lock", "a+b") as lock_fh,
                pytest.raises(RuntimeError, match="requires Windows"),
                sd._win32_file_lock(lock_fh, tmp_path / "l.lock", 0.1),
            ):
                pass

    def _raise_ebadf() -> None:
        raise OSError(errno.EBADF, "bad fd")

    with pytest.raises(OSError, match="bad fd"):
        sd._wait_for_lock(_raise_ebadf, tmp_path / "l.lock", 0.1, (errno.EAGAIN,))

    calls: list[tuple[int, int]] = []
    fake_msvcrt = types.SimpleNamespace(
        LK_NBLCK=1,
        LK_UNLCK=2,
        locking=lambda _fd, mode, nbytes: calls.append((mode, nbytes)),
    )
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(sd.sys, "platform", "win32")
    with sd._exclusive_file_lock(tmp_path / "win.lock", timeout_s=0.1):
        pass
    assert calls == [(1, 1), (2, 1)]


def test_sync_data_rejects_protected_empty_symlink_and_non_data_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
    install_updater_policy: Callable[[Path], None],
) -> None:
    sd = load_script("sync_game_data")
    upstream = tmp_path / "up_edge"
    fork = tmp_path / "fk_edge"
    _init_git_repo(upstream)
    _init_git_repo(fork)
    (upstream / "backend" / "data").mkdir(parents=True)
    (upstream / "backend" / "data" / "app_settings.json").write_text("{}\n", encoding="utf-8")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "protected")

    install_updater_policy(fork)
    _git(fork, "add", "-A")
    _git(fork, "commit", "-m", "base")
    with pytest.raises(RuntimeError, match="protected path"):
        sd.sync_data(fork, upstream_url=str(upstream), source_ref="main")

    (upstream / "backend" / "data" / "app_settings.json").unlink()
    (upstream / "backend" / "data" / "README.txt").write_text("hi\n", encoding="utf-8")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "no json")
    with pytest.raises(RuntimeError, match="No backend/data/\\*\\.json"):
        sd.sync_data(fork, upstream_url=str(upstream), source_ref="main")

    (upstream / "backend" / "data" / "sym.json").symlink_to("README.txt")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "symlink mode")
    with pytest.raises(RuntimeError, match="non-regular file mode"):
        sd.sync_data(fork, upstream_url=str(upstream), source_ref="main")

    (upstream / "backend" / "data" / "sym.json").unlink()
    (upstream / "backend" / "data" / "good.json").write_text('{"ok": 1}\n', encoding="utf-8")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "good json")
    res1 = sd.sync_data(fork, upstream_url=str(upstream), source_ref="main")
    assert res1["changed_files"] == ["backend/data/good.json"]
    _git(fork, "add", "-A")
    _git(fork, "commit", "-m", "commit good")
    res2 = sd.sync_data(fork, upstream_url=str(upstream), source_ref="main")
    assert res2["unchanged_files"] == ["backend/data/good.json"]

    (fork / "stray.txt").write_text("stray\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Unexpected non-data files modified"):
        sd._verify_only_data_changed(fork)
    (fork / "stray.txt").unlink()

    monkeypatch.setattr(sys, "argv", ["sync_game_data.py", "--root", str(fork), "--upstream-url", str(upstream), "--source-ref", "main", "--allow-dirty"])
    assert sd.main() == 0
    monkeypatch.setattr(sys, "argv", ["sync_game_data.py", "--root", str(tmp_path / "missing_repo")])
    assert sd.main() == 1


def test_prime_single_byte_lockfile_handles_eacces_and_reraises_eperm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    import errno

    sd = load_script("sync_game_data")
    lock_path = tmp_path / "sync.lock"

    def _raise_eacces(_fd: int, _data: bytes) -> int:
        raise PermissionError(errno.EACCES, "locked by peer")

    def _raise_eperm(_fd: int, _data: bytes) -> int:
        raise PermissionError(errno.EPERM, "unexpected permission error")

    with lock_path.open("a+b") as handle:
        monkeypatch.setattr(sd.os, "write", _raise_eacces)
        sd._prime_single_byte_lockfile(handle)

    with lock_path.open("a+b") as handle:
        monkeypatch.setattr(sd.os, "write", _raise_eperm)
        with pytest.raises(PermissionError, match="unexpected permission error"):
            sd._prime_single_byte_lockfile(handle)


def test_gen_reference_check_warns_on_untracked_file_and_clears_when_staged(
    tmp_path: Path,
    install_updater_policy: Callable[[Path], None],
) -> None:
    fork = tmp_path / "fork_untracked"
    _init_git_repo(fork)
    _prepare_reference_fork(fork, install_updater_policy)

    (fork / "dist").mkdir()
    (fork / "dist" / "ignored_artifact.py").write_text("X = 1\n", encoding="utf-8")
    (fork / "backend" / "data" / "untracked_table.json").write_text('{"ok": true}\n', encoding="utf-8")
    untracked_py = fork / "backend" / "app" / "untracked_mod.py"
    untracked_py.write_text("VALUE = 1\n", encoding="utf-8")

    warn_proc = subprocess.run(
        [sys.executable, "-B", str(fork / "scripts" / "gen_reference.py"), "--root", str(fork), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert warn_proc.returncode == 0, warn_proc.stdout + warn_proc.stderr
    assert "WARN_UNTRACKED:" in warn_proc.stderr
    assert "backend/app/untracked_mod.py" in warn_proc.stderr
    assert "ignored_artifact.py" not in warn_proc.stderr
    assert "untracked_table.json" not in warn_proc.stderr

    _git(fork, "add", "backend/app/untracked_mod.py")
    clean_proc = subprocess.run(
        [sys.executable, "-B", str(fork / "scripts" / "gen_reference.py"), "--root", str(fork), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert clean_proc.returncode == 0, clean_proc.stdout + clean_proc.stderr
    assert "WARN_UNTRACKED" not in clean_proc.stderr


def test_combined_pytest_collect_only_deduplicates_run_exploits_option() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-q",
            "--collect-only",
            "tests/ci/test_sync_and_reference.py",
            "backend/tests/test_secret_store.py",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    assert "already added" not in combined


def test_gen_reference_untracked_helpers_in_process_full_branch_coverage(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    install_updater_policy: Callable[[Path], None],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gr = load_script("gen_reference")
    assert gr._is_skipped_untracked("") is True
    assert gr._is_skipped_untracked("backend/data/foo.json") is True
    assert gr._is_skipped_untracked("dist/ignored.py") is True
    assert gr._is_skipped_untracked("backend/app/mod.py") is False
    assert gr._list_untracked_source_files(tmp_path / "no_git_dir") == []

    fork = tmp_path / "fork_in_process"
    _init_git_repo(fork)
    _prepare_reference_fork(fork, install_updater_policy)
    (fork / "dist").mkdir()
    (fork / "dist" / "ignored_artifact.py").write_text("X = 1\n", encoding="utf-8")
    (fork / "backend" / "data" / "untracked_table.json").write_text('{"ok": true}\n', encoding="utf-8")
    for idx in range(6):
        (fork / "backend" / "app" / f"untracked_{idx}.py").write_text(f"V = {idx}\n", encoding="utf-8")

    gr._warn_untracked_files(fork)
    overflow_err = capsys.readouterr().err
    assert "WARN_UNTRACKED: 6" in overflow_err
    assert "(+1 more)" in overflow_err

    assert gr._run_check(fork / "dist" / "REFERENCE.md", "# ok\n", fork, check_drift=False) == 0
    check_err = capsys.readouterr().err
    assert "WARN_UNTRACKED:" in check_err

    _git(fork, "add", "backend/app")
    assert gr._run_check(fork / "dist" / "REFERENCE.md", "# ok\n", fork, check_drift=False) == 0
    capsys.readouterr()

    with monkeypatch.context() as mp:
        mp.setattr(gr.shutil, "which", lambda _cmd: None)
        assert gr._list_untracked_source_files(fork) == []

    with monkeypatch.context() as mp:
        mp.setattr(
            gr.subprocess,
            "run",
            lambda *_a, **_k: types.SimpleNamespace(returncode=1, stdout="", stderr="err"),
        )
        assert gr._list_untracked_source_files(fork) == []


def test_register_run_exploits_option_handles_duplicate_and_reraises_other_value_error() -> None:
    import importlib.util

    support_path = REPO / "tests" / "_support.py"
    spec = importlib.util.spec_from_file_location("_poa_support_cov_test", support_path)
    assert spec is not None and spec.loader is not None
    support = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(support)

    class _DupParser:
        def addoption(self, *_args: object, **_kwargs: object) -> None:
            raise ValueError("option names {'--run-exploits'} already added")

    class _BadParser:
        def addoption(self, *_args: object, **_kwargs: object) -> None:
            raise ValueError("invalid option")

    support.register_run_exploits_option(_DupParser())
    with pytest.raises(ValueError, match="invalid option"):
        support.register_run_exploits_option(_BadParser())

