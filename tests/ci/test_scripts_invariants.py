"""Behavioral invariant tests for scripts/gen_reference.py and scripts/sync_game_data.py."""

from __future__ import annotations

import importlib.util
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

    dest_repo = tmp_path / "dest"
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


def test_escape_scanner_ignores_sys_path_shadowing(tmp_path: Path) -> None:
    shadow = tmp_path / "shadow"
    shadow.mkdir()
    (shadow / "_escape_scan.py").write_text(
        "from collections import Counter\n\ndef collect_escapes(root):\n    return Counter()\n",
        encoding="utf-8",
    )

    repo = tmp_path / "repo"
    (repo / "backend").mkdir(parents=True)
    (repo / "backend" / "bad.py").write_text("x = 1  # type: ignore\n", encoding="utf-8")
    (repo / "policy").mkdir()
    (repo / "policy" / "diagnostic-baseline.json").write_text('{"counts": {}}\n', encoding="utf-8")

    saved_path = list(sys.path)
    saved_escape_mod = sys.modules.pop("_escape_scan", None)
    saved_poa_mod = sys.modules.pop("_poa_escape_scan", None)
    try:
        sys.path.insert(0, str(shadow))
        for mod_name, script_name in (
            ("_test_fitness_shadow", "fitness_checks.py"),
            ("_test_ratchet_shadow", "check_diagnostic_ratchet.py"),
        ):
            spec = importlib.util.spec_from_file_location(mod_name, REPO / "scripts" / script_name)
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            counts = mod.collect_escapes(repo)
            assert counts["escape|backend/bad.py|py_suppression"] == 1
            if script_name == "fitness_checks.py":
                err = mod._check_f10_escape_ceilings(repo)
                assert err is not None and "backend/bad.py" in err
        assert sys.path[0] == str(shadow)
        assert "_escape_scan" not in sys.modules
    finally:
        sys.path[:] = saved_path
        sys.modules.pop("_poa_escape_scan", None)
        if saved_escape_mod is not None:
            sys.modules["_escape_scan"] = saved_escape_mod
        if saved_poa_mod is not None:
            sys.modules["_poa_escape_scan"] = saved_poa_mod
