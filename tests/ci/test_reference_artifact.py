"""Tests for untracked dist/REFERENCE.md artifact generation and git tracking guards."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
GEN_REF = REPO / "scripts" / "gen_reference.py"


def _run_gen_ref(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(GEN_REF), *args], check=False, capture_output=True, text=True, timeout=30)


def _create_tracked_ref_repo(path: Path) -> Path:
    (path / "backend" / "data").mkdir(parents=True)
    (path / "docs").mkdir(parents=True)
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    (path / "backend" / "data" / "ok.json").write_text('{"ok": true}\n', encoding="utf-8")
    (path / "docs" / "REFERENCE.md").write_text("# tracked\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    return path


def _make_plain_ref_repo(root: Path) -> Path:
    (root / "backend" / "app").mkdir(parents=True)
    (root / "backend" / "data").mkdir(parents=True)
    (root / "backend" / "__pycache__").mkdir(parents=True)
    (root / "backend" / "__pycache__" / "x.py").write_text("x = 1\n", encoding="utf-8")
    (root / "backend" / "data" / "arr.json").write_text("[1, 2]\n", encoding="utf-8")
    (root / "backend" / "data" / "bad.json").write_text("{bad\n", encoding="utf-8")
    (root / "backend" / "app" / "urls.py").write_text(
        'A = "http://127.0.0.1:8000"\n'
        'B = "http://[::1"\n'
        'C = "https://localhost/foo"\n'
        'D = "https://example.org/ok"\n',
        encoding="utf-8",
    )
    return root


def test_gen_reference_validates_head_and_detects_artifact_drift(tmp_path: Path) -> None:
    ok_proc = _run_gen_ref("--check")
    assert ok_proc.returncode == 0, ok_proc.stdout + ok_proc.stderr
    assert "REFERENCE_OK" in ok_proc.stdout

    out_artifact = tmp_path / "REFERENCE.md"
    write_proc = _run_gen_ref("--write", "--output", str(out_artifact), "--check")
    assert write_proc.returncode == 0, write_proc.stdout + write_proc.stderr
    assert "REFERENCE_OK" in write_proc.stdout

    out_artifact.write_text(out_artifact.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
    drift_proc = _run_gen_ref("--output", str(out_artifact), "--check")
    assert drift_proc.returncode != 0
    assert "DRIFT" in drift_proc.stderr


def test_gen_reference_forbids_tracked_reference_and_invalid_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    load_script: Callable[[str], ModuleType],
) -> None:
    gr = load_script("gen_reference")
    repo = _create_tracked_ref_repo(tmp_path / "tracked_repo")
    cli_proc = _run_gen_ref("--root", str(repo), "--check")
    assert cli_proc.returncode != 0
    assert "FORBIDDEN_TRACKED" in cli_proc.stderr

    monkeypatch.setattr(sys, "argv", ["gen_reference.py", "--root", str(repo), "--check"])
    assert gr.main() == 1
    assert "FORBIDDEN_TRACKED" in capsys.readouterr().err

    subprocess.run(["git", "-C", str(repo), "rm", "-qf", "docs/REFERENCE.md"], check=True)
    assert gr.main() == 0
    assert "REFERENCE_OK" in capsys.readouterr().out

    (repo / "backend" / "data" / "bad.json").write_text("{broken\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "backend/data/bad.json"], check=True)
    assert gr.main() == 1
    assert "INVALID_DATA_JSON" in capsys.readouterr().err


def test_gen_reference_external_output_drift_in_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    load_script: Callable[[str], ModuleType],
) -> None:
    gr = load_script("gen_reference")
    repo = _create_tracked_ref_repo(tmp_path / "repo")
    subprocess.run(["git", "-C", str(repo), "rm", "-qf", "docs/REFERENCE.md"], check=True)
    ext_out = tmp_path / "outside" / "REFERENCE.md"

    monkeypatch.setattr(sys, "argv", ["gen_reference.py", "--root", str(repo), "--output", str(ext_out), "--write", "--check"])
    assert gr.main() == 0
    assert str(ext_out.resolve()) in capsys.readouterr().out

    ext_out.write_text("# drifted\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["gen_reference.py", "--root", str(repo), "--output", str(ext_out), "--check"])
    assert gr.main() == 1
    assert "DRIFT" in capsys.readouterr().err


def test_gen_reference_walk_fallback_and_frontend_out(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    gr = load_script("gen_reference")
    repo = _make_plain_ref_repo(tmp_path / "plain_repo")
    md = gr.generate_markdown(repo)
    assert "2 items" in md and "invalid-json" in md and "example.org" in md
    assert "127.0.0.1" not in md

    assert "missing built frontend" in (gr.check_frontend_out(repo) or "")
    fe_out = repo / "frontend" / "out"
    fe_out.mkdir(parents=True)
    (fe_out / "index.html").write_text('<link href="https://fonts.googleapis.com/css">', encoding="utf-8")
    assert "Google Fonts" in (gr.check_frontend_out(repo) or "")
    (fe_out / "index.html").write_text("<script>new EventSource('/x')</script>", encoding="utf-8")
    assert "EventSource" in (gr.check_frontend_out(repo) or "")
    (fe_out / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    assert gr.check_frontend_out(repo) is None
    assert gr._json_record_count(42) == "int"
    assert gr._collect_data_tables(repo, ["backend/data/missing.json"]) == []


def test_gen_reference_cli_check_and_drift_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    gr = load_script("gen_reference")
    repo = _make_plain_ref_repo(tmp_path / "cli_repo")
    fe_out = repo / "frontend" / "out"
    fe_out.mkdir(parents=True)
    (fe_out / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["gen_reference.py", "--root", str(repo), "--check"])
    assert gr.main() == 1
    (repo / "backend" / "data" / "bad.json").unlink()
    monkeypatch.setattr(sys, "argv", ["gen_reference.py", "--root", str(repo), "--check"])
    assert gr.main() == 0
    monkeypatch.setattr(sys, "argv", ["gen_reference.py", "--root", str(repo), "--write", "--check"])
    assert gr.main() == 0
    (repo / "dist" / "REFERENCE.md").write_text("# drifted\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["gen_reference.py", "--root", str(repo), "--output", str(repo / "dist" / "REFERENCE.md"), "--check"])
    assert gr.main() == 1
    monkeypatch.setattr(sys, "argv", ["gen_reference.py", "--root", str(repo), "--check-frontend-out"])
    assert gr.main() == 0
    (fe_out / "index.html").write_text("<script>new EventSource('/x')</script>", encoding="utf-8")
    assert gr.main() == 1
    monkeypatch.setattr(sys, "argv", ["gen_reference.py", "--root", str(repo)])
    assert gr.main() == 0


def test_gen_reference_warns_on_untracked_files_and_clears_when_staged(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import types

    gr = load_script("gen_reference")
    assert gr._git_ls_files(tmp_path / "no_git") is None
    assert gr._list_untracked_source_files(tmp_path / "no_git") == []

    repo = _create_tracked_ref_repo(tmp_path / "untracked_repo")
    subprocess.run(["git", "-C", str(repo), "rm", "-qf", "docs/REFERENCE.md"], check=True)
    (repo / "backend" / "app").mkdir(parents=True)
    (repo / "backend" / "app" / "base.py").write_text("BASE = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "backend/app/base.py"], check=True)

    (repo / "dist").mkdir()
    (repo / "dist" / "ignored.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "backend" / "data" / "extra.json").write_text('{"ok": true}\n', encoding="utf-8")
    for idx in range(6):
        (repo / "backend" / "app" / f"u_{idx}.py").write_text(f"V = {idx}\n", encoding="utf-8")

    gr._warn_untracked_files(repo)
    warn_err = capsys.readouterr().err
    assert "WARN_UNTRACKED: 6" in warn_err
    assert "(+1 more)" in warn_err
    assert "ignored.py" not in warn_err
    assert "extra.json" not in warn_err

    cli_warn = _run_gen_ref("--root", str(repo), "--check")
    assert cli_warn.returncode == 0, cli_warn.stdout + cli_warn.stderr
    assert "WARN_UNTRACKED:" in cli_warn.stderr

    assert gr._run_check(repo / "dist" / "REFERENCE.md", "# ok\n", repo, check_drift=False) == 0
    assert "WARN_UNTRACKED:" in capsys.readouterr().err

    subprocess.run(["git", "-C", str(repo), "add", "backend/app"], check=True)
    assert gr._run_check(repo / "dist" / "REFERENCE.md", "# ok\n", repo, check_drift=False) == 0
    assert "WARN_UNTRACKED" not in capsys.readouterr().err
    cli_clean = _run_gen_ref("--root", str(repo), "--check")
    assert cli_clean.returncode == 0, cli_clean.stdout + cli_clean.stderr
    assert "WARN_UNTRACKED" not in cli_clean.stderr

    with monkeypatch.context() as mp:
        mp.setattr(gr.shutil, "which", lambda _cmd: None)
        assert gr._git_ls_files(repo) is None
        assert gr._list_untracked_source_files(repo) == []

    with monkeypatch.context() as mp:
        mp.setattr(
            gr.subprocess,
            "run",
            lambda *_a, **_k: types.SimpleNamespace(returncode=1, stdout="", stderr="err"),
        )
        assert gr._git_ls_files(repo) is None
        assert gr._list_untracked_source_files(repo) == []


def test_combined_pytest_collect_only_and_register_run_exploits_option() -> None:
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

    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-q",
            "--collect-only",
            "tests/ci/test_reference_artifact.py",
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

