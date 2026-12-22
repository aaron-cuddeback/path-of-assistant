"""Tests for scripts/gen_reference.py drift detection and scripts/sync_game_data.py data-only safety."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import types
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
GEN_REF = REPO / "scripts" / "gen_reference.py"
SYNC_DATA = REPO / "scripts" / "sync_game_data.py"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.test")


def test_gen_reference_matches_head_and_detects_drift(tmp_path: Path) -> None:
    ok_proc = subprocess.run([sys.executable, str(GEN_REF), "--check"], capture_output=True, text=True, timeout=30)
    assert ok_proc.returncode == 0, ok_proc.stdout + ok_proc.stderr
    assert "REFERENCE_OK" in ok_proc.stdout

    drifted = tmp_path / "REFERENCE.md"
    drifted.write_text((REPO / "docs" / "REFERENCE.md").read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
    bad_proc = subprocess.run(
        [sys.executable, str(GEN_REF), "--check", "--output", str(drifted)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert bad_proc.returncode != 0
    assert "DRIFT" in bad_proc.stderr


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
            dry_run=False,
            allow_dirty=True,
            update_reference=False,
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


def test_gen_reference_index_free_tracks_new_upstream_json(
    tmp_path: Path, install_updater_policy: Callable[[Path], None]
) -> None:
    upstream = tmp_path / "upstream_new"
    fork = tmp_path / "fork_new"
    _init_git_repo(upstream)
    _init_git_repo(fork)

    install_updater_policy(fork)
    for rel in ("scripts/sync_game_data.py", "scripts/gen_reference.py"):
        dst = fork / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, dst)

    (fork / "backend" / "data").mkdir(parents=True)
    (fork / "backend" / "data" / "weapon_bases.json").write_text('{"a": 1}\n', encoding="utf-8")
    _git(fork, "add", "-A")
    subprocess.run([sys.executable, str(fork / "scripts" / "gen_reference.py"), "--root", str(fork), "--write"], check=True)
    _git(fork, "add", "-A")
    subprocess.run([sys.executable, str(fork / "scripts" / "gen_reference.py"), "--root", str(fork), "--write"], check=True)
    _git(fork, "add", "-A")
    _git(fork, "commit", "-m", "fork init")

    (fork / "backend" / "data" / "sub").mkdir(parents=True)
    (fork / "backend" / "data" / "sub" / "nested.json").write_text('{"nested": true}\n', encoding="utf-8")
    nested_check = subprocess.run(
        [sys.executable, str(fork / "scripts" / "gen_reference.py"), "--root", str(fork), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert nested_check.returncode == 0, nested_check.stdout + nested_check.stderr
    (fork / "backend" / "data" / "sub" / "nested.json").unlink()
    (fork / "backend" / "data" / "sub").rmdir()

    (upstream / "backend" / "data").mkdir(parents=True)
    (upstream / "backend" / "data" / "weapon_bases.json").write_text('{"a": 1}\n', encoding="utf-8")
    (upstream / "backend" / "data" / "new_table.json").write_text('{"new": true}\n', encoding="utf-8")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "upstream new table")

    subprocess.run(
        [
            sys.executable,
            str(fork / "scripts" / "sync_game_data.py"),
            "--root",
            str(fork),
            "--upstream-url",
            str(upstream),
            "--source-ref",
            "main",
            "--update-reference",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    status = subprocess.run(["git", "-C", str(fork), "status", "--porcelain"], check=True, capture_output=True, text=True).stdout
    assert "?? backend/data/new_table.json" in status
    assert "M docs/REFERENCE.md" in status or " M docs/REFERENCE.md" in status

    pre_add = subprocess.run(
        [sys.executable, str(fork / "scripts" / "gen_reference.py"), "--root", str(fork), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert pre_add.returncode == 0, pre_add.stdout + pre_add.stderr

    _git(fork, "add", "backend/data/new_table.json", "docs/REFERENCE.md")
    post_add = subprocess.run(
        [sys.executable, str(fork / "scripts" / "gen_reference.py"), "--root", str(fork), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert post_add.returncode == 0, post_add.stdout + post_add.stderr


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


def test_sync_data_acquires_lock_blocks_peer_and_rechecks_dirty_tree(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    install_updater_policy: Callable[[Path], None],
) -> None:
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
    sd = load_script("sync_game_data")
    lock_path = sd._sync_lock_path(fork)
    script_path = str(REPO / "scripts" / "sync_game_data.py")

    stale_tmp = fork / "backend" / "data" / ".poa_sync_stale.tmp"
    stale_tmp.write_text("leftover", encoding="utf-8")

    holder_code = (
        "import importlib.util, sys\n"
        "from pathlib import Path\n"
        "script, lock_s = sys.argv[1:]\n"
        "spec = importlib.util.spec_from_file_location('sd_hold', script)\n"
        "assert spec is not None and spec.loader is not None\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "with mod._exclusive_file_lock(Path(lock_s), timeout_s=5.0):\n"
        "    sys.stdout.write('LOCKED\\n')\n"
        "    sys.stdout.flush()\n"
        "    sys.stdin.readline()\n"
    )
    runner_code = (
        "import importlib.util, sys\n"
        "from pathlib import Path\n"
        "script, fork_s, up_s = sys.argv[1:]\n"
        "spec = importlib.util.spec_from_file_location('sd_run', script)\n"
        "assert spec is not None and spec.loader is not None\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "mod.sync_data(Path(fork_s), upstream_url=up_s, source_ref='main', dry_run=False, allow_dirty=False, update_reference=False)\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_code, script_path, str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    waiter: subprocess.Popen[str] | None = None
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "LOCKED"
        with pytest.raises(TimeoutError, match="Timed out waiting for lock"):
            with sd._exclusive_file_lock(lock_path, timeout_s=0.15):
                pass
        waiter = subprocess.Popen(
            [sys.executable, "-c", runner_code, script_path, str(fork), str(upstream)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        with pytest.raises(subprocess.TimeoutExpired):
            waiter.wait(timeout=0.2)
    finally:
        if holder.stdin is not None:
            holder.stdin.write("\n")
            holder.stdin.flush()
            holder.stdin.close()
        assert holder.wait(timeout=5) == 0

    assert waiter is not None
    w_out, w_err = waiter.communicate(timeout=10)
    assert waiter.returncode == 0, f"waiter failed: stdout={w_out!r} stderr={w_err!r}"
    assert not stale_tmp.exists()
    dest = fork / "backend" / "data" / "items.json"
    assert dest.read_bytes() == b'{"v": 2}\n'
    if sys.platform != "win32":
        assert (dest.stat().st_mode & 0o777) == 0o644

    _git(fork, "add", "backend/data/items.json")
    _git(fork, "commit", "-m", "synced")
    holder2 = subprocess.Popen(
        [sys.executable, "-c", holder_code, script_path, str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    waiter2: subprocess.Popen[str] | None = None
    try:
        assert holder2.stdout is not None and holder2.stdout.readline().strip() == "LOCKED"
        waiter2 = subprocess.Popen(
            [sys.executable, "-c", runner_code, script_path, str(fork), str(upstream)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        with pytest.raises(subprocess.TimeoutExpired):
            waiter2.wait(timeout=0.2)
        (fork / "backend" / "data" / "items.json").write_text('{"dirty": true}\n', encoding="utf-8")
    finally:
        if holder2.stdin is not None:
            holder2.stdin.write("\n")
            holder2.stdin.flush()
            holder2.stdin.close()
        assert holder2.wait(timeout=5) == 0

    assert waiter2 is not None
    _w2_out, w2_err = waiter2.communicate(timeout=10)
    assert waiter2.returncode != 0
    assert "Working tree is dirty" in w2_err



def _clear_git_config_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key == "GIT_CONFIG_COUNT" or key.startswith("GIT_CONFIG_KEY_") or key.startswith("GIT_CONFIG_VALUE_"):
            monkeypatch.delenv(key, raising=False)


def _prepare_sync_pair(tmp_path: Path, install_updater_policy: Callable[[Path], None], label: str) -> tuple[Path, Path]:
    upstream = tmp_path / f"upstream_{label}"
    fork = tmp_path / f"fork_{label}"
    _init_git_repo(upstream)
    _init_git_repo(fork)
    (upstream / "backend" / "data").mkdir(parents=True)
    (upstream / "backend" / "data" / "tree.json").write_text('{"v": 2}\n', encoding="utf-8")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "upstream data")
    install_updater_policy(fork)
    (fork / "backend" / "data").mkdir(parents=True)
    (fork / "backend" / "data" / "tree.json").write_text('{"v": 1}\n', encoding="utf-8")
    (fork / "scripts").mkdir(parents=True)
    _git(fork, "config", "core.quotepath", "true")
    _git(fork, "config", "diff.renames", "true")
    return upstream, fork


@pytest.mark.parametrize(
    "rel_path",
    [
        "scripts/evil café file.py",
        "scripts/evil file.py",
        pytest.param(
            "scripts/evil\tfile.py",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="Windows filenames cannot contain tab"),
        ),
    ],
)
def test_sync_game_data_rejects_quoted_and_special_character_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
    install_updater_policy: Callable[[Path], None],
    rel_path: str,
) -> None:
    sd = load_script("sync_game_data")
    _clear_git_config_env(monkeypatch)
    upstream, fork = _prepare_sync_pair(tmp_path, install_updater_policy, "special")
    target = fork / rel_path
    target.write_text("before\n", encoding="utf-8")
    _git(fork, "add", "-A")
    _git(fork, "commit", "-m", "fork base")
    target.write_text("after\n", encoding="utf-8")
    with pytest.raises(RuntimeError) as caught:
        sd.sync_data(
            fork,
            upstream_url=str(upstream),
            source_ref="main",
            dry_run=False,
            allow_dirty=True,
            update_reference=False,
        )
    assert str(caught.value) == f"Unexpected non-data files modified: {[rel_path]}"


def test_sync_game_data_rejects_untracked_non_ascii_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
    install_updater_policy: Callable[[Path], None],
) -> None:
    sd = load_script("sync_game_data")
    _clear_git_config_env(monkeypatch)
    upstream, fork = _prepare_sync_pair(tmp_path, install_updater_policy, "untracked")
    (fork / "scripts" / "keep.py").write_text("keep\n", encoding="utf-8")
    _git(fork, "add", "-A")
    _git(fork, "commit", "-m", "fork base")
    rel_path = "scripts/untracked café.py"
    (fork / rel_path).write_text("new\n", encoding="utf-8")
    with pytest.raises(RuntimeError) as caught:
        sd.sync_data(
            fork,
            upstream_url=str(upstream),
            source_ref="main",
            dry_run=False,
            allow_dirty=True,
            update_reference=False,
        )
    assert str(caught.value) == f"Unexpected non-data files modified: {[rel_path]}"


def test_sync_game_data_rejects_rename_of_non_data_file_onto_data_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
    install_updater_policy: Callable[[Path], None],
) -> None:
    sd = load_script("sync_game_data")
    _clear_git_config_env(monkeypatch)
    upstream, fork = _prepare_sync_pair(tmp_path, install_updater_policy, "rename")
    source = fork / "scripts" / "tool.py"
    source.write_text("payload-content-same-0123456789-ABCDEFG\n", encoding="utf-8")
    _git(fork, "add", "-A")
    _git(fork, "commit", "-m", "fork base")
    dest = fork / "backend" / "data" / "tool.json"
    source.replace(dest)
    _git(fork, "add", "-N", "backend/data/tool.json")
    name_only = subprocess.run(
        ["git", "-C", str(fork), "diff", "--name-only"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert name_only == ["backend/data/tool.json"]
    with pytest.raises(RuntimeError) as caught:
        sd.sync_data(
            fork,
            upstream_url=str(upstream),
            source_ref="main",
            dry_run=False,
            allow_dirty=True,
            update_reference=False,
        )
    assert str(caught.value) == "Unexpected non-data files modified: ['scripts/tool.py']"
    assert dest.is_file()
    assert not source.exists()


def test_nul_separated_paths_drop_empty_trailing_segments(
    load_script: Callable[[str], ModuleType],
) -> None:
    sd = load_script("sync_game_data")
    assert sd._nul_separated_paths(b"") == []
    assert sd._nul_separated_paths(b"backend/data/tree.json\x00") == ["backend/data/tree.json"]
    assert sd._nul_separated_paths(b"backend/data/tree.json\x00scripts/evil file.py\x00") == [
        "backend/data/tree.json",
        "scripts/evil file.py",
    ]


