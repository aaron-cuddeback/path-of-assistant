"""Behavioral invariant tests for scripts/gen_reference.py and scripts/sync_game_data.py."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load_script(name: str):
    scripts_dir = str(REPO / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    return __import__(name)


def test_gen_reference_ignores_untracked_files(tmp_path: Path) -> None:
    gr = _load_script("gen_reference")
    repo = tmp_path / "repo"
    (repo / "backend" / "app").mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    tracked_py = repo / "backend" / "app" / "tracked.py"
    tracked_py.write_text('URL = "https://www.poe2wiki.net/wiki/Main_Page"\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "backend/app/tracked.py"], check=True)

    before = gr.generate_markdown(repo)
    (repo / "backend" / "app" / "untracked.py").write_text(
        'import ctypes\nctypes.CDLL("x")\nURL = "https://untracked.example.test"\n',
        encoding="utf-8",
    )
    after = gr.generate_markdown(repo)
    assert after == before
    assert "untracked.example.test" not in after
    assert "untracked.py" not in after


def test_gen_reference_excludes_template_domains() -> None:
    gr = _load_script("gen_reference")
    md = gr.generate_markdown(REPO)
    assert "`{val`" not in md
    assert "`{" not in md


@pytest.mark.parametrize(
    "rel_path",
    [
        "backend/data/app_settings.json",
        "backend/data/item_translations.json",
        "backend/data/server_token",
    ],
)
def test_sync_game_data_rejects_protected_paths(rel_path: str) -> None:
    sd = _load_script("sync_game_data")
    assert sd._is_valid_data_path(rel_path) is False


def test_sync_game_data_allows_regular_game_data_json() -> None:
    sd = _load_script("sync_game_data")
    assert sd._is_valid_data_path("backend/data/weapon_bases.json") is True


def test_sync_game_data_rejects_symlink_destination(tmp_path: Path) -> None:
    sd = _load_script("sync_game_data")
    upstream = tmp_path / "upstream"
    (upstream / "backend" / "data").mkdir(parents=True)
    subprocess.run(["git", "-C", str(upstream), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(upstream), "config", "user.email", "test@example.test"], check=True)
    subprocess.run(["git", "-C", str(upstream), "config", "user.name", "Test"], check=True)
    (upstream / "backend" / "data" / "weapon_bases.json").write_text('{"ok": true}\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(upstream), "add", "."], check=True)
    subprocess.run(["git", "-C", str(upstream), "commit", "-q", "-m", "init"], check=True)

    import shutil

    dest_repo = tmp_path / "dest"
    for rel in (
        "backend/app/__init__.py",
        "backend/app/updater.py",
        "backend/app/security/__init__.py",
        "backend/app/security/updater_guard.py",
    ):
        dst = dest_repo / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, dst)
    (dest_repo / "backend" / "data").mkdir(parents=True)
    subprocess.run(["git", "-C", str(dest_repo), "init", "-q"], check=True)
    outside = tmp_path / "outside.json"
    outside.write_text('{"secret": true}\n', encoding="utf-8")
    (dest_repo / "backend" / "data" / "weapon_bases.json").symlink_to(outside)

    with pytest.raises(RuntimeError, match="symlink"):
        sd.sync_data(
            dest_repo,
            upstream_url=str(upstream),
            source_ref="HEAD",
            dry_run=False,
            allow_dirty=True,
            update_reference=False,
        )
