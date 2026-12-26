"""Behavioral tests for single-source release archive verification."""

from __future__ import annotations

import io
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BUILD_SCRIPT = REPO / "installer" / "build_release.py"


def _load_build_release():
    installer_dir = str(REPO / "installer")
    if installer_dir not in sys.path:
        sys.path.insert(0, installer_dir)
    import build_release

    return build_release


def _make_zip(path: Path, entries: list[str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name in entries:
            zf.writestr(name, b"ok")
    return path


def _make_tar(path: Path, entries: list[tuple[str, int]]) -> Path:
    with tarfile.open(path, "w:gz") as tf:
        for name, mode in entries:
            data = b"#!/bin/sh\n"
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))
    return path


def test_verify_archive_allows_backend_scripts_and_frontend_out(tmp_path: Path) -> None:
    archive = _make_zip(
        tmp_path / "good.zip",
        [
            "PathOfAssistant/README.md",
            "PathOfAssistant/backend/scripts/poe2_tool.py",
            "PathOfAssistant/frontend/out/index.html",
        ],
    )
    proc = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--verify-archive", str(archive)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ARCHIVE_OK good.zip files=3" in proc.stdout


@pytest.mark.parametrize(
    "bad_entry",
    [
        "PathOfAssistant/scripts/fitness_checks.py",
        "PathOfAssistant/tests/x.py",
        "PathOfAssistant/backend/data/server_token",
        "PathOfAssistant/AGENTS.md",
        "PathOfAssistant/unlisted.txt",
        "OtherRoot/README.md",
    ],
)
def test_verify_archive_rejects_excluded_or_unlisted_zip_entries(tmp_path: Path, bad_entry: str) -> None:
    br = _load_build_release()
    archive = _make_zip(
        tmp_path / "bad.zip",
        [
            "PathOfAssistant/frontend/out/index.html",
            bad_entry,
        ],
    )
    with pytest.raises(ValueError, match="build_release.py|must start with"):
        br.verify_archive(archive)


def test_verify_archive_rejects_tar_missing_exec_bit(tmp_path: Path) -> None:
    br = _load_build_release()
    archive = _make_tar(
        tmp_path / "bad.tar.gz",
        [
            ("PathOfAssistant/frontend/out/index.html", 0o644),
            ("PathOfAssistant/launch_app.sh", 0o644),
            ("PathOfAssistant/stop_app.sh", 0o755),
            ("PathOfAssistant/installer/setup.sh", 0o755),
        ],
    )
    with pytest.raises(ValueError, match="launch_app.sh"):
        br.verify_archive(archive)


def test_verify_archive_accepts_valid_tar_with_exec_scripts(tmp_path: Path) -> None:
    br = _load_build_release()
    archive = _make_tar(
        tmp_path / "good.tar.gz",
        [
            ("PathOfAssistant/frontend/out/index.html", 0o644),
            ("PathOfAssistant/launch_app.sh", 0o755),
            ("PathOfAssistant/stop_app.sh", 0o755),
            ("PathOfAssistant/installer/setup.sh", 0o755),
        ],
    )
    assert br.verify_archive(archive) == 4
