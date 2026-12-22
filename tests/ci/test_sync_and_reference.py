"""Tests for scripts/gen_reference.py drift detection and scripts/sync_game_data.py data-only safety."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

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


def test_sync_game_data_imports_only_valid_json_and_ignores_code_changes(tmp_path: Path) -> None:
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

    (fork / "backend" / "data").mkdir(parents=True)
    (fork / "backend" / "app").mkdir(parents=True)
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


def test_sync_game_data_rejects_invalid_json(tmp_path: Path) -> None:
    upstream = tmp_path / "upstream_bad"
    fork = tmp_path / "fork_bad"
    _init_git_repo(upstream)
    _init_git_repo(fork)

    (upstream / "backend" / "data").mkdir(parents=True)
    (upstream / "backend" / "data" / "tree.json").write_text("{broken json\n", encoding="utf-8")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "bad json")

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
