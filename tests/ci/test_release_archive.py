"""Behavioral tests for single-source release archive verification."""

from __future__ import annotations

import io
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
BUILD_SCRIPT = REPO / "installer" / "build_release.py"


def _make_zip(
    path: Path,
    entries: list[str],
    *,
    create_system: int = 3,
    sh_mode: int = 0o100755,
    extra_infos: list[tuple[zipfile.ZipInfo, bytes]] | None = None,
) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name in entries:
            info = zipfile.ZipInfo(name)
            info.create_system = create_system
            mode = sh_mode if name.lower().endswith(".sh") else 0o100644
            info.external_attr = (mode & 0xFFFF) << 16
            zf.writestr(info, b"#!/bin/sh\n" if name.lower().endswith(".sh") else b"ok")
        for info, data in extra_infos or ():
            zf.writestr(info, data)
    return path


def _make_zip_with_sh_cs(path: Path, entries: list[str], sh_create_system: int) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name in entries:
            info = zipfile.ZipInfo(name)
            is_sh = name.lower().endswith(".sh")
            info.create_system = sh_create_system if is_sh else 3
            info.external_attr = ((0o100755 if is_sh else 0o100644) & 0xFFFF) << 16
            zf.writestr(info, b"#!/bin/sh\n" if is_sh else b"ok")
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
        check=False,
        capture_output=True,
        text=True,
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
def test_verify_archive_rejects_excluded_or_unlisted_zip_entries(
    tmp_path: Path, load_installer: Callable[[str], ModuleType], bad_entry: str
) -> None:
    br = load_installer("build_release")
    archive = _make_zip(tmp_path / "bad.zip", [*_base_zip_entries(), bad_entry])
    with pytest.raises(ValueError, match="build_release.py|must start with"):
        br.verify_archive(archive)


def test_verify_archive_rejects_bad_zip_modes_and_create_system(
    tmp_path: Path, load_installer: Callable[[str], ModuleType]
) -> None:
    br = load_installer("build_release")
    with pytest.raises(ValueError, match="create_system=3"):
        br.verify_archive(_make_zip_with_sh_cs(tmp_path / "cs0.zip", _base_zip_entries(), 0))
    with pytest.raises(ValueError, match="create_system=3"):
        br.verify_archive(_make_zip(tmp_path / "non_sh_cs0.zip", [*_base_zip_entries(), "PathOfAssistant/backend/app/win.py"], create_system=0))
    with pytest.raises(ValueError, match="executable mode bits"):
        br.verify_archive(_make_zip(tmp_path / "no_exec.zip", _base_zip_entries(), sh_mode=0o100644))

    upper_sh_cs0 = zipfile.ZipInfo("PathOfAssistant/installer/EVIL.SH")
    upper_sh_cs0.create_system = 0
    upper_sh_cs0.external_attr = (0o100644 & 0xFFFF) << 16
    with pytest.raises(ValueError, match="create_system=3"):
        br.verify_archive(_make_zip(tmp_path / "upper_sh_cs0.zip", _base_zip_entries(), extra_infos=[(upper_sh_cs0, b"#!/bin/sh\n")]))

    upper_sh_noexec = zipfile.ZipInfo("PathOfAssistant/installer/EVIL.SH")
    upper_sh_noexec.create_system = 3
    upper_sh_noexec.external_attr = (0o100644 & 0xFFFF) << 16
    with pytest.raises(ValueError, match="executable mode bits"):
        br.verify_archive(_make_zip(tmp_path / "upper_sh_noexec.zip", _base_zip_entries(), extra_infos=[(upper_sh_noexec, b"#!/bin/sh\n")]))
    with pytest.raises(ValueError, match="setuid"):
        br.verify_archive(_make_zip(tmp_path / "setuid.zip", _base_zip_entries(), sh_mode=0o104755))


def test_verify_archive_rejects_bad_zip_member_types_and_missing_scripts(
    tmp_path: Path, load_installer: Callable[[str], ModuleType]
) -> None:
    br = load_installer("build_release")
    fifo_info = zipfile.ZipInfo("PathOfAssistant/backend/pipe")
    fifo_info.create_system = 3
    fifo_info.external_attr = (0o010644 & 0xFFFF) << 16
    with pytest.raises(ValueError, match="non-regular"):
        br.verify_archive(_make_zip(tmp_path / "fifo.zip", _base_zip_entries(), extra_infos=[(fifo_info, b"")]))

    dir_payload = zipfile.ZipInfo("PathOfAssistant/backend/app/")
    dir_payload.create_system = 3
    dir_payload.external_attr = (0o040755 & 0xFFFF) << 16
    with pytest.raises(ValueError, match="directory entry must be empty"):
        br.verify_archive(_make_zip(tmp_path / "dir_payload.zip", _base_zip_entries(), extra_infos=[(dir_payload, b"sneaky")]))

    missing_sh = _make_zip(tmp_path / "missing_sh.zip", ["PathOfAssistant/frontend/out/index.html", "PathOfAssistant/launch_app.sh"])
    with pytest.raises(ValueError, match="stop_app.sh"):
        br.verify_archive(missing_sh)

    sym_info = zipfile.ZipInfo("PathOfAssistant/backend/evil")
    sym_info.create_system = 3
    sym_info.external_attr = (0o120777 & 0xFFFF) << 16
    with pytest.raises(ValueError, match="symlink"):
        br.verify_archive(_make_zip(tmp_path / "sym.zip", _base_zip_entries(), extra_infos=[(sym_info, b"/etc/passwd")]))


def test_verify_archive_rejects_bad_zip_paths_and_collisions(
    tmp_path: Path, load_installer: Callable[[str], ModuleType]
) -> None:
    br = load_installer("build_release")
    for label, entry, match in [
        ("dotslash", "PathOfAssistant/./backend/app/main.py", "non-normalized"),
        ("dotdot", "PathOfAssistant/../evil.py", "non-normalized"),
        ("abs", "/PathOfAssistant/backend/app/main.py", "must start with"),
    ]:
        with pytest.raises(ValueError, match=match):
            br.verify_archive(_make_zip(tmp_path / f"{label}.zip", [*_base_zip_entries(), entry]))

    bs_info = zipfile.ZipInfo("placeholder")
    bs_info.filename = "PathOfAssistant/backend\\app\\main.py"
    bs_info.create_system = 3
    bs_info.external_attr = (0o100644 & 0xFFFF) << 16
    with pytest.raises(ValueError, match="backslash"):
        br.verify_archive(_make_zip(tmp_path / "bs.zip", _base_zip_entries(), extra_infos=[(bs_info, b"ok")]))
    with pytest.raises(ValueError, match="backslash"):
        br.verify_archive_entries([*_base_zip_entries(), "PathOfAssistant/backend\\app\\main.py"])

    nb_info = zipfile.ZipInfo("placeholder")
    nb_info.filename = "PathOfAssistant/backend/app/main.py\x00.txt"
    nb_info.create_system = 3
    nb_info.external_attr = (0o100644 & 0xFFFF) << 16
    with pytest.raises(ValueError, match="null byte"):
        br.verify_archive(_make_zip(tmp_path / "null.zip", _base_zip_entries(), extra_infos=[(nb_info, b"ok")]))

    for label, extra, match in [
        ("dup", ["PathOfAssistant/backend/app/main.py", "PathOfAssistant/backend/app/main.py"], "Duplicate"),
        ("case", ["PathOfAssistant/backend/app/main.py", "PathOfAssistant/Backend/App/Main.py"], "Case-insensitive collision"),
        ("unicode", ["PathOfAssistant/backend/app/straße.py", "PathOfAssistant/backend/app/STRASSE.py"], "Case-insensitive collision"),
        ("file_dir", ["PathOfAssistant/backend/app/x", "PathOfAssistant/backend/app/x/y.py"], "File/directory collision"),
    ]:
        with pytest.raises(ValueError, match=match):
            br.verify_archive(_make_zip(tmp_path / f"{label}.zip", [*_base_zip_entries(), *extra]))


def test_verify_archive_rejects_tar_missing_exec_bit(
    tmp_path: Path, load_installer: Callable[[str], ModuleType]
) -> None:
    br = load_installer("build_release")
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


def test_verify_archive_rejects_tar_links_and_non_regular_members(
    tmp_path: Path, load_installer: Callable[[str], ModuleType]
) -> None:
    br = load_installer("build_release")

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

    sparse = tarfile.TarInfo("PathOfAssistant/backend/sparse")
    sparse.type = tarfile.GNUTYPE_SPARSE
    with pytest.raises(ValueError, match="sparse"):
        br.verify_archive(_make_tar(tmp_path / "sparse.tar.gz", _base_tar_entries(), extra_members=[sparse]))


def test_verify_archive_accepts_valid_tar_with_exec_scripts(
    tmp_path: Path, load_installer: Callable[[str], ModuleType]
) -> None:
    br = load_installer("build_release")
    archive = _make_tar(tmp_path / "good.tar.gz", _base_tar_entries())
    assert br.verify_archive(archive) == 4


def test_create_zip_stamps_unix_metadata_and_refuses_symlinks(
    tmp_path: Path, release_stage_factory: Callable[..., tuple[Path, ModuleType]]
) -> None:
    stage, br = release_stage_factory(launch_sh=b"#!/bin/sh\r\necho ok\r\n")
    zip_path = br.create_zip(stage)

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
    with pytest.raises(ValueError, match="symlink"):
        br.create_zip(stage)
    assert outside.read_text(encoding="utf-8") == "secret"


def test_create_tar_gz_refuses_symlinks_and_leaves_target_unchanged(
    tmp_path: Path, release_stage_factory: Callable[..., tuple[Path, ModuleType]]
) -> None:
    stage, br = release_stage_factory()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (stage / "backend").mkdir(parents=True)
    (stage / "backend" / "link.txt").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        br.create_tar_gz(stage)
    assert outside.read_text(encoding="utf-8") == "secret"


def test_uppercase_sh_scripts_normalize_crlf_in_zip_and_tar(
    release_stage_factory: Callable[..., tuple[Path, ModuleType]]
) -> None:
    stage, br = release_stage_factory(
        extra_files={"installer/HELPER.SH": b"#!/bin/sh\r\necho ok\r\n"},
        launch_sh=b"#!/bin/sh\r\necho ok\r\n",
    )

    assert br._file_bytes_for_archive(stage / "installer" / "HELPER.SH") == b"#!/bin/sh\necho ok\n"

    zip_path = br.create_zip(stage)
    tar_path = br.create_tar_gz(stage)

    with zipfile.ZipFile(zip_path, "r") as zf:
        assert zf.read("PathOfAssistant/installer/HELPER.SH") == b"#!/bin/sh\necho ok\n"

    with tarfile.open(tar_path, "r:gz") as tf:
        extracted = tf.extractfile("PathOfAssistant/installer/HELPER.SH")
        assert extracted is not None
        assert extracted.read() == b"#!/bin/sh\necho ok\n"


def test_should_include_and_verify_archive_reject_case_variant_frontend_exclusions(
    load_installer: Callable[[str], ModuleType]
) -> None:
    br = load_installer("build_release")
    for rel in (
        "frontend/Tests/auth.test.ts",
        "frontend/Scripts/mutate-lib.mjs",
        "frontend/TSCONFIG.TEST.JSON",
    ):
        assert br._should_include_tracked(rel) is False, rel
        with pytest.raises(ValueError, match="excluded or protected"):
            br.verify_archive_entries(
                ["PathOfAssistant/frontend/out/index.html", f"PathOfAssistant/{rel}"],
                require_frontend_index=True,
            )

    assert br._should_include_tracked("backend/Dockerfile") is True


def test_verify_archive_rejects_zip_unicode_extra_field_mismatch(
    tmp_path: Path, load_installer: Callable[[str], ModuleType]
) -> None:
    import struct
    import zlib

    br = load_installer("build_release")
    safe_name = "PathOfAssistant/backend/app/ok.py"
    evil_target = b"PathOfAssistant/backend/data/server_token"
    traversal_target = b"PathOfAssistant/../evil.py"

    def _build_spoofed_zip(path: Path, target: bytes, *, valid_crc: bool) -> Path:
        info = zipfile.ZipInfo(safe_name)
        info.create_system = 3
        info.external_attr = (0o100644 & 0xFFFF) << 16
        crc = zlib.crc32(safe_name.encode("utf-8")) if valid_crc else 0xDEADBEEF
        payload = struct.pack("<BI", 1, crc) + target
        info.extra = struct.pack("<HH", 0x7075, len(payload)) + payload
        return _make_zip(path, _base_zip_entries(), extra_infos=[(info, b"x = 1\n")])

    spoof_valid_crc = _build_spoofed_zip(tmp_path / "spoof_crc.zip", evil_target, valid_crc=True)
    with pytest.raises(ValueError, match="filename mismatch"):
        br.verify_archive(spoof_valid_crc)

    spoof_traversal = _build_spoofed_zip(tmp_path / "spoof_trav.zip", traversal_target, valid_crc=True)
    with pytest.raises(ValueError, match="filename mismatch"):
        br.verify_archive(spoof_traversal)

    spoof_bad_crc = _build_spoofed_zip(tmp_path / "spoof_badcrc.zip", evil_target, valid_crc=False)
    with pytest.raises(ValueError, match="0x7075"):
        br.verify_archive(spoof_bad_crc)

    matching_info = zipfile.ZipInfo(safe_name)
    matching_info.create_system = 3
    matching_info.external_attr = (0o100644 & 0xFFFF) << 16
    ok_payload = struct.pack("<BI", 1, zlib.crc32(safe_name.encode("utf-8"))) + safe_name.encode("utf-8")
    matching_info.extra = struct.pack("<HH", 0x7075, len(ok_payload)) + ok_payload
    matching_zip = _make_zip(tmp_path / "matching_upath.zip", _base_zip_entries(), extra_infos=[(matching_info, b"x = 1\n")])
    assert br.verify_archive(matching_zip) == 5


@pytest.mark.parametrize("kind", ["zip", "tar"])
def test_create_archive_handles_four_concurrent_processes(
    release_stage_factory: Callable[..., tuple[Path, ModuleType]],
    kind: str,
    spawn_module_subprocess: Callable[..., subprocess.Popen[str]],
) -> None:
    stage, br = release_stage_factory(launch_sh=b"#!/bin/sh\necho ok\n")
    dist_dir = br.DIST_DIR
    worker = (
        "stage_s, dist_s, kind = sys.argv[2:]\n"
        "mod.DIST_DIR = Path(dist_s)\n"
        "out = mod.create_zip(Path(stage_s)) if kind == 'zip' else mod.create_tar_gz(Path(stage_s))\n"
        "assert mod.verify_archive(out) == 4\n"
    )
    procs = [
        spawn_module_subprocess(BUILD_SCRIPT, worker, str(stage), str(dist_dir), kind)
        for _ in range(4)
    ]
    results = [(p.communicate(), p.returncode) for p in procs]
    for (out, err), rc in results:
        assert rc == 0, f"concurrent {kind} worker failed rc={rc}: stdout={out!r} stderr={err!r}"
    archive_path = dist_dir / (br.ZIP_NAME if kind == "zip" else br.TAR_NAME)
    assert br.verify_archive(archive_path) == 4
    if sys.platform != "win32":
        assert (archive_path.stat().st_mode & 0o777) == 0o644


def test_build_release_exclusive_lock_times_out_when_held_by_peer(
    tmp_path: Path,
    load_installer: Callable[[str], ModuleType],
    hold_exclusive_lock: Callable[..., AbstractContextManager[subprocess.Popen[str]]],
) -> None:
    br = load_installer("build_release")
    lock_path = tmp_path / "dist.lock"
    with (
        hold_exclusive_lock(BUILD_SCRIPT, lock_path),
        pytest.raises(TimeoutError, match="Timed out waiting for lock"),
        br._exclusive_file_lock(lock_path, timeout_s=0.15),
    ):
        pass


def test_build_release_unicode_extra_and_archive_edge_cases(
    tmp_path: Path, load_installer: Callable[[str], ModuleType]
) -> None:
    import struct

    br = load_installer("build_release")
    with pytest.raises(ValueError, match="empty"):
        br.verify_archive_entries([])
    with pytest.raises(ValueError, match="missing frontend/out/index.html"):
        br.verify_archive_entries(["PathOfAssistant/README.md"], require_frontend_index=True)
    with pytest.raises(ValueError, match="not found"):
        br.verify_archive(tmp_path / "missing.zip")
    bad_ext = tmp_path / "bad.rar"
    bad_ext.write_bytes(b"rar")
    with pytest.raises(ValueError, match="Unsupported archive format"):
        br.verify_archive(bad_ext)

    br._check_zip_unicode_extra("a", struct.pack("<HH", 0x1234, 100))
    with pytest.raises(ValueError, match="truncated 0x7075"):
        br._check_zip_unicode_extra("a", struct.pack("<HH", 0x7075, 100))
    with pytest.raises(ValueError, match="malformed 0x7075"):
        br._check_zip_unicode_extra("a", struct.pack("<HH", 0x7075, 2) + b"\x01\x00")
    with pytest.raises(ValueError, match="invalid UTF-8 0x7075"):
        br._check_zip_unicode_extra("a", struct.pack("<HHBI", 0x7075, 7, 1, 0) + b"\xff\xfe")

    reg_slash = tarfile.TarInfo("PathOfAssistant/backend/app/")
    reg_slash.type = tarfile.REGTYPE
    with pytest.raises(ValueError, match="ends with '/'"):
        br.verify_archive(_make_tar(tmp_path / "reg_slash.tar.gz", _base_tar_entries(), extra_members=[reg_slash]))


def test_build_release_staging_version_and_lock_helpers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_installer: Callable[[str], ModuleType],
) -> None:
    br = load_installer("build_release")
    fake_root = tmp_path / "repo"
    (fake_root / "backend" / "app").mkdir(parents=True)
    (fake_root / "backend" / "app" / "main.py").write_text('version="1.2.3"\n', encoding="utf-8")
    (fake_root / "backend" / "app" / "updater.py").write_text(
        "def is_protected_path(rel_posix: str) -> bool:\n    return rel_posix.endswith('.env')\n",
        encoding="utf-8",
    )
    (fake_root / "installer").mkdir(parents=True)
    (fake_root / "installer" / "setup.sh").write_bytes(b"#!/bin/sh\n")
    (fake_root / "launch_app.sh").write_bytes(b"#!/bin/sh\n")
    (fake_root / "stop_app.sh").write_bytes(b"#!/bin/sh\n")
    (fake_root / "README.md").write_text("hi\n", encoding="utf-8")
    (fake_root / ".env").write_text("SECRET=1\n", encoding="utf-8")

    monkeypatch.setattr(br, "ROOT", fake_root)
    monkeypatch.setattr(br, "DIST_DIR", fake_root / "dist")
    monkeypatch.setattr(br, "STAGE_ROOT", fake_root / "dist" / "stage")
    assert br.read_app_version() == "1.2.3"
    assert "README.md" in br._list_repo_files()
    with pytest.raises(RuntimeError, match="frontend/out/index.html is missing"):
        br.stage_bundle()

    (fake_root / "frontend" / "out").mkdir(parents=True)
    (fake_root / "frontend" / "out" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    stage_dir, staged = br.stage_bundle()
    assert stage_dir.is_dir() and len(staged) >= 4
    assert not (stage_dir / ".env").exists()

    (fake_root / "backend" / "app" / "main.py").write_text("no_version\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Could not read app version"):
        br.read_app_version()


def test_build_release_win32_and_wait_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_installer: Callable[[str], ModuleType],
) -> None:
    import errno
    import types

    br = load_installer("build_release")
    with pytest.raises(OSError, match="bad fd"):
        br._wait_for_lock(lambda: (_ for _ in ()).throw(OSError(errno.EBADF, "bad fd")), tmp_path / "x.lock", 0.1, (errno.EAGAIN,))
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "msvcrt", None)
        for plat in ("linux", "win32"):
            mp.setattr(br.sys, "platform", plat)
            with (
                open(tmp_path / "w.lock", "a+b") as fh,
                pytest.raises(RuntimeError, match="requires Windows"),
                br._win32_file_lock(fh, tmp_path / "w.lock", 0.1),
            ):
                pass

    calls: list[tuple[int, int]] = []
    fake_msvcrt = types.SimpleNamespace(LK_NBLCK=1, LK_UNLCK=2, locking=lambda _fd, m, n: calls.append((m, n)))
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(br.sys, "platform", "win32")
    with br._exclusive_file_lock(tmp_path / "win.lock", timeout_s=0.1):
        pass
    assert calls == [(1, 1), (2, 1)]

    calls.clear()
    empty_lock = tmp_path / "win_race.lock"

    def _raise_perm(_fd: int, _data: bytes) -> int:
        raise PermissionError(errno.EACCES, "locked by peer")

    monkeypatch.setattr(br.os, "write", _raise_perm)
    with br._exclusive_file_lock(empty_lock, timeout_s=0.1):
        pass
    assert calls == [(1, 1), (2, 1)]

    def _raise_eperm(_fd: int, _data: bytes) -> int:
        raise PermissionError(errno.EPERM, "unexpected")

    monkeypatch.setattr(br.os, "write", _raise_eperm)
    with (
        pytest.raises(PermissionError, match="unexpected"),
        br._exclusive_file_lock(tmp_path / "win_eperm.lock", timeout_s=0.1),
    ):
        pass


def test_build_release_cli_platforms(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_installer: Callable[[str], ModuleType],
) -> None:
    br = load_installer("build_release")
    repo = tmp_path / "repo"
    monkeypatch.setattr(br, "ROOT", repo)
    monkeypatch.setattr(br, "DIST_DIR", repo / "dist")
    monkeypatch.setattr(br, "STAGE_ROOT", repo / "dist" / "stage")
    for d in ("backend/app", "frontend/out", "installer"):
        (repo / d).mkdir(parents=True)
    (repo / "backend" / "app" / "main.py").write_text('version="9.9.9"\n', encoding="utf-8")
    (repo / "backend" / "app" / "updater.py").write_text(
        "def is_protected_path(rel_posix: str) -> bool:\n    return rel_posix.endswith('.env')\n",
        encoding="utf-8",
    )
    (repo / "frontend" / "out" / "index.html").write_text("<html></html>", encoding="utf-8")
    for s in ("installer/setup.sh", "launch_app.sh", "stop_app.sh"):
        (repo / s).write_bytes(b"#!/bin/sh\n")

    monkeypatch.setattr(sys, "argv", ["build_release.py", "--platform", "all"])
    monkeypatch.setattr(br, "find_iscc", lambda: None)
    assert br.main() == 0
    assert (repo / "dist" / br.TAR_NAME).is_file()
    assert (repo / "dist" / br.MACOS_TAR_NAME).is_file()
    assert (repo / "dist" / br.ZIP_NAME).is_file()

    monkeypatch.setattr(sys, "argv", ["build_release.py", "--verify-archive", str(repo / "dist" / br.ZIP_NAME)])
    assert br.main() == 0
    monkeypatch.setattr(sys, "argv", ["build_release.py", "--verify-archive", str(tmp_path / "missing.zip")])
    assert br.main() == 1
    monkeypatch.setattr(sys, "argv", ["build_release.py", "--platform", "windows", "--require-inno"])
    assert br.main() == 1
    monkeypatch.setattr(br, "build_frontend", lambda: None)
    monkeypatch.setattr(sys, "argv", ["build_release.py", "--platform", "linux", "--build-frontend"])
    assert br.main() == 0


def test_build_release_inno_lookup_and_compile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_installer: Callable[[str], ModuleType],
) -> None:
    br = load_installer("build_release")
    repo = tmp_path / "repo"
    monkeypatch.setattr(br, "ROOT", repo)
    monkeypatch.setattr(br, "DIST_DIR", repo / "dist")
    (repo / "dist").mkdir(parents=True)
    monkeypatch.setattr(br.shutil, "which", lambda _n: None)
    for env_var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        monkeypatch.delenv(env_var, raising=False)
    assert br.find_iscc() is None
    pf = tmp_path / "pf"
    (pf / "Inno Setup 6").mkdir(parents=True)
    iscc_exe = pf / "Inno Setup 6" / "ISCC.exe"
    iscc_exe.write_text("exe", encoding="utf-8")
    monkeypatch.setenv("ProgramFiles(x86)", str(pf))
    assert br.find_iscc() == str(iscc_exe)

    def _fake_inno(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        (repo / "dist" / "PathOfAssistant-Setup.exe").write_bytes(b"MZ")
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(br.subprocess, "run", _fake_inno)
    assert br.compile_inno(str(iscc_exe), "9.9.9", repo / "dist" / "stage" / "PathOfAssistant").is_file()
    monkeypatch.setattr(br.subprocess, "run", lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0))
    (repo / "dist" / "PathOfAssistant-Setup.exe").unlink()
    with pytest.raises(RuntimeError, match="without creating"):
        br.compile_inno(str(iscc_exe), "9.9.9", repo / "dist" / "stage" / "PathOfAssistant")


def test_build_release_frontend_and_archive_edge_helpers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_installer: Callable[[str], ModuleType],
) -> None:
    br = load_installer("build_release")
    monkeypatch.setattr(br, "ROOT", tmp_path)
    monkeypatch.setattr(br.shutil, "which", lambda _n: "/usr/bin/npm")
    monkeypatch.setattr(br.subprocess, "run", lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0))
    br.build_frontend()

    monkeypatch.setattr(br.shutil, "which", lambda _n: None)
    with pytest.raises(RuntimeError, match="npm is not installed"):
        br.build_frontend()

    monkeypatch.undo()
    with pytest.raises(ValueError, match="File/directory collision"):
        br.verify_archive_entries(["PathOfAssistant/backend/app/a", "PathOfAssistant/backend/app/a/"])
    with pytest.raises(ValueError, match="non-normalized"):
        br._normalize_archive_rel("PathOfAssistant/backend//app/a.py", "PathOfAssistant/")
    dir_member = tarfile.TarInfo("PathOfAssistant/backend/app/")
    dir_member.type = tarfile.DIRTYPE
    tar_with_dir = _make_tar(tmp_path / "with_dir.tar.gz", _base_tar_entries(), extra_members=[dir_member])
    assert br.verify_archive(tar_with_dir) == 4
    zip_with_dir = _make_zip(tmp_path / "with_dir.zip", _base_zip_entries(), extra_infos=[(zipfile.ZipInfo("PathOfAssistant/backend/app/"), b"")])
    assert br.verify_archive(zip_with_dir) == 4
    assert br._is_protected_path("backend/.env") is True
    assert br._is_protected_path("backend/app/main.py") is False


def _restore_sys_app_modules(orig_path: list[str], orig_app: ModuleType | None, orig_sub: ModuleType | None) -> None:
    sys.path[:] = orig_path
    if orig_app is None:
        sys.modules.pop("app", None)
    else:
        sys.modules["app"] = orig_app
    if orig_sub is None:
        sys.modules.pop("app.keep", None)
    else:
        sys.modules["app.keep"] = orig_sub


def test_load_is_protected_path_error_paths_and_restores_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_installer: Callable[[str], ModuleType],
) -> None:
    import types

    br = load_installer("build_release")
    br._load_is_protected_path.cache_clear()

    missing_backend = tmp_path / "missing"
    missing_backend.mkdir()
    with pytest.raises(RuntimeError, match="Missing updater policy module"):
        br._load_is_protected_path(missing_backend)

    bad_spec_backend = tmp_path / "bad_spec"
    (bad_spec_backend / "app").mkdir(parents=True)
    (bad_spec_backend / "app" / "updater.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(br.importlib.util, "spec_from_file_location", lambda *_a, **_k: None)
    with pytest.raises(RuntimeError, match="Could not load updater module"):
        br._load_is_protected_path(bad_spec_backend)
    monkeypatch.undo()

    no_export_backend = tmp_path / "no_export"
    (no_export_backend / "app").mkdir(parents=True)
    (no_export_backend / "app" / "updater.py").write_text("X = 1\n", encoding="utf-8")
    sentinel_app, sentinel_sub = types.ModuleType("app"), types.ModuleType("app.keep")
    orig_path = list(sys.path)
    orig_app, orig_sub, orig_bcode = sys.modules.get("app"), sys.modules.get("app.keep"), sys.dont_write_bytecode
    sys.modules["app"], sys.modules["app.keep"] = sentinel_app, sentinel_sub
    try:
        with pytest.raises(TypeError, match="does not export is_protected_path"):
            br._load_is_protected_path(no_export_backend)
        assert sys.path == orig_path
        assert sys.modules.get("app") is sentinel_app
        assert sys.modules.get("app.keep") is sentinel_sub
        assert sys.dont_write_bytecode is orig_bcode
    finally:
        br._load_is_protected_path.cache_clear()
        _restore_sys_app_modules(orig_path, orig_app, orig_sub)


@pytest.mark.parametrize("special_mode", [0o4755, 0o2755, 0o1755])
def test_verify_archive_rejects_tar_special_mode_bits(
    tmp_path: Path,
    load_installer: Callable[[str], ModuleType],
    special_mode: int,
) -> None:
    br = load_installer("build_release")
    tar_path = _make_tar(
        tmp_path / f"special_{oct(special_mode)}.tar.gz",
        [
            ("PathOfAssistant/frontend/out/index.html", 0o644),
            ("PathOfAssistant/launch_app.sh", special_mode),
            ("PathOfAssistant/stop_app.sh", 0o755),
            ("PathOfAssistant/installer/setup.sh", 0o755),
        ],
    )
    with pytest.raises(ValueError, match="setuid/setgid/sticky"):
        br.verify_archive(tar_path)

    dir_member = tarfile.TarInfo("PathOfAssistant/backend/app/")
    dir_member.type = tarfile.DIRTYPE
    dir_member.mode = special_mode
    dir_tar = _make_tar(tmp_path / f"special_dir_{oct(special_mode)}.tar.gz", _base_tar_entries(), extra_members=[dir_member])
    with pytest.raises(ValueError, match="setuid/setgid/sticky"):
        br.verify_archive(dir_tar)


def test_stage_bundle_rejects_symlinks_in_allowlisted_or_parent_dirs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_installer: Callable[[str], ModuleType],
) -> None:
    import os

    if os.name == "nt":
        return
    br = load_installer("build_release")
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("SECRET=1\n", encoding="utf-8")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "leak.sh").write_text("#!/bin/sh\n", encoding="utf-8")

    repo = tmp_path / "repo"
    for d in ("backend/app", "frontend/out", "installer"):
        (repo / d).mkdir(parents=True)
    (repo / "backend" / "app" / "main.py").write_text('version="1.2.3"\n', encoding="utf-8")
    (repo / "backend" / "app" / "updater.py").write_text(
        "def is_protected_path(rel_posix: str) -> bool:\n    return rel_posix.endswith('.env')\n",
        encoding="utf-8",
    )
    (repo / "frontend" / "out" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    for s in ("installer/setup.sh", "launch_app.sh", "stop_app.sh"):
        (repo / s).write_bytes(b"#!/bin/sh\n")
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")

    monkeypatch.setattr(br, "ROOT", repo)
    monkeypatch.setattr(br, "DIST_DIR", repo / "dist")
    monkeypatch.setattr(br, "STAGE_ROOT", repo / "dist" / "stage")

    sym_file = repo / "installer" / "leak.sh"
    sym_file.symlink_to(repo / ".env")
    with pytest.raises(ValueError, match="symlink"):
        br.stage_bundle()
    sym_file.unlink()

    sym_outside = repo / "installer" / "out_leak.sh"
    sym_outside.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        br.stage_bundle()
    sym_outside.unlink()

    sym_parent = repo / "installer" / "linked_sub"
    sym_parent.symlink_to(outside_dir)
    monkeypatch.setattr(br, "_list_repo_files", lambda: ["installer/linked_sub/leak.sh"])
    with pytest.raises(ValueError, match="symlink"):
        br.stage_bundle()
    sym_parent.unlink()
    monkeypatch.undo()

    monkeypatch.setattr(br, "ROOT", repo)
    monkeypatch.setattr(br, "DIST_DIR", repo / "dist")
    monkeypatch.setattr(br, "STAGE_ROOT", repo / "dist" / "stage")
    sym_fe = repo / "frontend" / "out" / "leak.txt"
    sym_fe.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        br.stage_bundle()

