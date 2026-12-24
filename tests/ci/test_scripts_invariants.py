"""Behavioral invariant tests for scripts/gen_reference.py and scripts/sync_game_data.py."""

from __future__ import annotations

import importlib.util
import shutil
import stat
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
            sys.modules.pop("_poa_escape_scan", None)
            spec = importlib.util.spec_from_file_location(mod_name, REPO / "scripts" / script_name)
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            assert mod._load_collect_escapes() is mod.collect_escapes
            counts = mod.collect_escapes(repo)
            assert counts["escape|backend/bad.py|py_suppression"] == 1
            if script_name == "fitness_checks.py":
                err = mod._check_f10_escape_ceilings(repo)
                assert err is not None and "backend/bad.py" in err
                (repo / "policy" / "diagnostic-baseline.json").write_text(
                    '{"counts": {"escape|backend/bad.py|py_suppression": 1}}\n',
                    encoding="utf-8",
                )
                assert mod._check_f10_escape_ceilings(repo) is None
        assert sys.path[0] == str(shadow)
        assert "_escape_scan" not in sys.modules
    finally:
        sys.path[:] = saved_path
        sys.modules.pop("_poa_escape_scan", None)
        if saved_escape_mod is not None:
            sys.modules["_escape_scan"] = saved_escape_mod
        if saved_poa_mod is not None:
            sys.modules["_poa_escape_scan"] = saved_poa_mod


def test_collect_escapes_python_typescript_and_venv_exclusion(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("_test_escape_scan_direct", REPO / "scripts" / "_escape_scan.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    repo = tmp_path / "repo"
    (repo / "backend" / ".venv").mkdir(parents=True)
    (repo / "backend" / ".venv" / "ignored.py").write_text("x: Any = 1  # type: ignore\n", encoding="utf-8")
    (repo / "backend" / "app").mkdir(parents=True)
    (repo / "backend" / "app" / "sample.py").write_text(
        "from typing import Any, cast\nx: Any = cast(int, 1)  # noqa: F401\n",
        encoding="utf-8",
    )
    (repo / "frontend" / "src").mkdir(parents=True)
    ts_body = "// @ts-ignore\nconst a = x as any;\nconst b = obj!.prop;\nconst ok = (a !== b && a != null);\n"
    (repo / "frontend" / "src" / "sample.ts").write_text(ts_body, encoding="utf-8")
    (repo / "frontend" / "src" / "view.tsx").write_text(ts_body, encoding="utf-8")

    counts = mod.collect_escapes(repo)
    assert not any(key.startswith("escape|backend/.venv/") for key in counts)
    assert dict(counts) == {
        "escape|backend/app/sample.py|py_any_or_cast": 2,
        "escape|backend/app/sample.py|py_suppression": 1,
        "escape|frontend/src/sample.ts|ts_non_null": 1,
        "escape|frontend/src/sample.ts|ts_suppression": 1,
        "escape|frontend/src/sample.ts|ts_unsafe_cast": 1,
        "escape|frontend/src/view.tsx|ts_non_null": 1,
        "escape|frontend/src/view.tsx|ts_suppression": 1,
        "escape|frontend/src/view.tsx|ts_unsafe_cast": 1,
    }


def test_check_diagnostic_ratchet_collect_all_synthetic_repo(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location(
        "_test_ratchet_collect", REPO / "scripts" / "check_diagnostic_ratchet.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved_poa_mod = sys.modules.pop("_poa_escape_scan", None)
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("_poa_escape_scan", None)
        if saved_poa_mod is not None:
            sys.modules["_poa_escape_scan"] = saved_poa_mod

    repo = tmp_path / "repo"
    (repo / "backend" / "app").mkdir(parents=True)
    shutil.copy2(REPO / "backend" / "pyproject.toml", repo / "backend" / "pyproject.toml")
    (repo / "backend" / "app" / "sample.py").write_text("x = 1  # type: ignore\n", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    explicit_python = bin_dir / "python"
    explicit_python.write_text("", encoding="utf-8")

    real_ruff = Path(sys.executable).with_name("ruff")
    if not real_ruff.is_file():
        which_ruff = shutil.which("ruff")
        assert which_ruff is not None
        real_ruff = Path(which_ruff)
    (bin_dir / "ruff").symlink_to(real_ruff)

    fake_pyright = bin_dir / "pyright"
    fake_pyright.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "proj = pathlib.Path(args[args.index('--project') + 1])\n"
        "sample = proj.parent / 'app' / 'sample.py'\n"
        "print(json.dumps({'generalDiagnostics': ["
        "{'file': str(sample), 'severity': 'error', 'rule': 'reportGeneralTypeIssues'},"
        "{'file': str(sample), 'severity': 'warning', 'rule': 'reportUnusedVariable'}"
        "]}))\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )
    fake_pyright.chmod(fake_pyright.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    counts = mod.collect_all(repo, str(explicit_python), None)
    assert counts == {
        "escape|backend/app/sample.py|py_suppression": 1,
        "pyright|backend/app/sample.py|reportGeneralTypeIssues": 1,
    }
