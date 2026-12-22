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


def _make_zip(
    path: Path,
    entries: list[str],
    *,
    sh_create_system: int = 3,
    sh_mode: int = 0o100755,
    extra_infos: list[tuple[zipfile.ZipInfo, bytes]] | None = None,
) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name in entries:
            if name.endswith(".sh"):
                info = zipfile.ZipInfo(name)
                info.create_system = sh_create_system
                info.external_attr = (sh_mode & 0xFFFF) << 16
                zf.writestr(info, b"#!/bin/sh\n")
            else:
                zf.writestr(name, b"ok")
        for info, data in extra_infos or ():
            zf.writestr(info, data)
    return path


def _base_zip_entries() -> list[str]:
    return [
        "PathOfAssistant/frontend/out/index.html",
        "PathOfAssistant/launch_app.sh",
        "PathOfAssistant/stop_app.sh",
        "PathOfAssistant/installer/setup.sh",
    ]


def _make_tar(path: Path, entries: list[tuple[str, int]], *, extra_members: list[tarfile.TarInfo] | None = None) -> Path:
    with tarfile.open(path, "w:gz") as tf:
        for name, mode in entries:
            data = b"#!/bin/sh\n"
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))
        for member in extra_members or ():
            tf.addfile(member)
    return path


def _base_tar_entries() -> list[tuple[str, int]]:
    return [
        ("PathOfAssistant/frontend/out/index.html", 0o644),
        ("PathOfAssistant/launch_app.sh", 0o755),
        ("PathOfAssistant/stop_app.sh", 0o755),
        ("PathOfAssistant/installer/setup.sh", 0o755),
    ]


def test_verify_archive_allows_backend_scripts_and_frontend_out(tmp_path: Path) -> None:
    archive = _make_zip(
        tmp_path / "good.zip",
        [
            "PathOfAssistant/README.md",
            "PathOfAssistant/backend/scripts/poe2_tool.py",
            *_base_zip_entries(),
        ],
    )
    proc = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--verify-archive", str(archive)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ARCHIVE_OK good.zip files=6" in proc.stdout


@pytest.mark.parametrize(
    "bad_entry",
    [
        "PathOfAssistant/scripts/fitness_checks.py",
        "PathOfAssistant/tests/x.py",
        "PathOfAssistant/backend/data/server_token",
        "PathOfAssistant/AGENTS.md",
        "PathOfAssistant/.hypothesis/cache.bin",
        "PathOfAssistant/.ruff_cache/0.17.8/entry",
        "PathOfAssistant/formal/pob.tla",
        "PathOfAssistant/frontend/tests/example.test.ts",
        "PathOfAssistant/frontend/scripts/check.mjs",
        "PathOfAssistant/frontend/tsconfig.test.json",
        "PathOfAssistant/unlisted.txt",
        "OtherRoot/README.md",
    ],
)
def test_verify_archive_rejects_excluded_or_unlisted_zip_entries(tmp_path: Path, bad_entry: str) -> None:
    br = _load_build_release()
    archive = _make_zip(tmp_path / "bad.zip", [*_base_zip_entries(), bad_entry])
    with pytest.raises(ValueError, match="build_release.py|must start with"):
        br.verify_archive(archive)


def test_verify_archive_rejects_bad_zip_metadata_and_paths(tmp_path: Path) -> None:
    br = _load_build_release()

    cs0 = _make_zip(tmp_path / "cs0.zip", _base_zip_entries(), sh_create_system=0)
    with pytest.raises(ValueError, match="create_system=3"):
        br.verify_archive(cs0)

    no_exec = _make_zip(tmp_path / "no_exec.zip", _base_zip_entries(), sh_mode=0o100644)
    with pytest.raises(ValueError, match="executable mode bits"):
        br.verify_archive(no_exec)

    missing_sh = _make_zip(
        tmp_path / "missing_sh.zip",
        ["PathOfAssistant/frontend/out/index.html", "PathOfAssistant/launch_app.sh"],
    )
    with pytest.raises(ValueError, match="stop_app.sh"):
        br.verify_archive(missing_sh)

    dotslash = _make_zip(tmp_path / "dotslash.zip", [*_base_zip_entries(), "PathOfAssistant/./backend/app/main.py"])
    with pytest.raises(ValueError, match="non-normalized"):
        br.verify_archive(dotslash)

    dotdot = _make_zip(tmp_path / "dotdot.zip", [*_base_zip_entries(), "PathOfAssistant/../evil.py"])
    with pytest.raises(ValueError, match="non-normalized"):
        br.verify_archive(dotdot)

    leading_slash = _make_zip(tmp_path / "abs.zip", [*_base_zip_entries(), "/PathOfAssistant/backend/app/main.py"])
    with pytest.raises(ValueError, match="must start with"):
        br.verify_archive(leading_slash)

    backslash = _make_zip(tmp_path / "bs.zip", [*_base_zip_entries(), "PathOfAssistant/backend\\app\\main.py"])
    with pytest.raises(ValueError, match="backslash"):
        br.verify_archive(backslash)

    dup = _make_zip(
        tmp_path / "dup.zip",
        [*_base_zip_entries(), "PathOfAssistant/backend/app/main.py", "PathOfAssistant/backend/app/main.py"],
    )
    with pytest.raises(ValueError, match="Duplicate"):
        br.verify_archive(dup)

    case_coll = _make_zip(
        tmp_path / "case.zip",
        [*_base_zip_entries(), "PathOfAssistant/backend/app/main.py", "PathOfAssistant/Backend/App/Main.py"],
    )
    with pytest.raises(ValueError, match="Case-insensitive collision"):
        br.verify_archive(case_coll)

    sym_info = zipfile.ZipInfo("PathOfAssistant/backend/evil")
    sym_info.create_system = 3
    sym_info.external_attr = (0o120777 & 0xFFFF) << 16
    sym_zip = _make_zip(tmp_path / "sym.zip", _base_zip_entries(), extra_infos=[(sym_info, b"/etc/passwd")])
    with pytest.raises(ValueError, match="symlink"):
        br.verify_archive(sym_zip)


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


def test_verify_archive_rejects_tar_links_and_non_regular_members(tmp_path: Path) -> None:
    br = _load_build_release()

    sym = tarfile.TarInfo("PathOfAssistant/backend/evil")
    sym.type = tarfile.SYMTYPE
    sym.linkname = "/etc/passwd"
    with pytest.raises(ValueError, match="link"):
        br.verify_archive(_make_tar(tmp_path / "sym.tar.gz", _base_tar_entries(), extra_members=[sym]))

    hard = tarfile.TarInfo("PathOfAssistant/backend/hard")
    hard.type = tarfile.LNKTYPE
    hard.linkname = "PathOfAssistant/frontend/out/index.html"
    with pytest.raises(ValueError, match="link"):
        br.verify_archive(_make_tar(tmp_path / "hard.tar.gz", _base_tar_entries(), extra_members=[hard]))

    fifo = tarfile.TarInfo("PathOfAssistant/backend/pipe")
    fifo.type = tarfile.FIFOTYPE
    with pytest.raises(ValueError, match="non-regular"):
        br.verify_archive(_make_tar(tmp_path / "fifo.tar.gz", _base_tar_entries(), extra_members=[fifo]))


def test_verify_archive_accepts_valid_tar_with_exec_scripts(tmp_path: Path) -> None:
    br = _load_build_release()
    archive = _make_tar(tmp_path / "good.tar.gz", _base_tar_entries())
    assert br.verify_archive(archive) == 4


def test_create_zip_stamps_unix_metadata_and_refuses_symlinks(tmp_path: Path) -> None:
    br = _load_build_release()
    stage = tmp_path / "stage" / "PathOfAssistant"
    (stage / "frontend" / "out").mkdir(parents=True)
    (stage / "frontend" / "out" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    (stage / "installer").mkdir(parents=True)
    for rel in ("launch_app.sh", "stop_app.sh", "installer/setup.sh"):
        (stage / rel).write_bytes(b"#!/bin/sh\r\necho ok\r\n")

    old_dist = br.DIST_DIR
    try:
        br.DIST_DIR = tmp_path / "dist"
        zip_path = br.create_zip(stage)
    finally:
        br.DIST_DIR = old_dist

    with zipfile.ZipFile(zip_path, "r") as zf:
        html_info = zf.getinfo("PathOfAssistant/frontend/out/index.html")
        assert html_info.create_system == 3
        assert ((html_info.external_attr >> 16) & 0o177777) == 0o100644
        assert html_info.date_time == (1980, 1, 1, 0, 0, 0)
        sh_info = zf.getinfo("PathOfAssistant/launch_app.sh")
        assert sh_info.create_system == 3
        assert ((sh_info.external_attr >> 16) & 0o177777) == 0o100755
        assert zf.read(sh_info) == b"#!/bin/sh\necho ok\n"

    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (stage / "backend").mkdir(parents=True)
    (stage / "backend" / "link.txt").symlink_to(outside)
    try:
        br.DIST_DIR = tmp_path / "dist"
        with pytest.raises(ValueError, match="symlink"):
            br.create_zip(stage)
    finally:
        br.DIST_DIR = old_dist
