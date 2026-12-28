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
