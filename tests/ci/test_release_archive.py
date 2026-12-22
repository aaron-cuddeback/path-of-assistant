"""Behavioral tests for single-source release archive verification."""

from __future__ import annotations

import io
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Callable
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
    sh_create_system: int = 3,
    sh_mode: int = 0o100755,
    extra_infos: list[tuple[zipfile.ZipInfo, bytes]] | None = None,
) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name in entries:
            info = zipfile.ZipInfo(name)
            if name.lower().endswith(".sh"):
                info.create_system = sh_create_system
                info.external_attr = (sh_mode & 0xFFFF) << 16
                zf.writestr(info, b"#!/bin/sh\n")
            else:
                info.create_system = create_system
                info.external_attr = (0o100644 & 0xFFFF) << 16
                zf.writestr(info, b"ok")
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
def test_verify_archive_rejects_excluded_or_unlisted_zip_entries(
    tmp_path: Path, load_installer: Callable[[str], ModuleType], bad_entry: str
) -> None:
    br = load_installer("build_release")
    archive = _make_zip(tmp_path / "bad.zip", [*_base_zip_entries(), bad_entry])
    with pytest.raises(ValueError, match="build_release.py|must start with"):
        br.verify_archive(archive)


def test_verify_archive_rejects_bad_zip_metadata_and_paths(
    tmp_path: Path, load_installer: Callable[[str], ModuleType]
) -> None:
    br = load_installer("build_release")

    cs0 = _make_zip(tmp_path / "cs0.zip", _base_zip_entries(), sh_create_system=0)
    with pytest.raises(ValueError, match="create_system=3"):
        br.verify_archive(cs0)

    non_sh_cs0 = _make_zip(
        tmp_path / "non_sh_cs0.zip",
        [*_base_zip_entries(), "PathOfAssistant/backend/app/win.py"],
        create_system=0,
    )
    with pytest.raises(ValueError, match="create_system=3"):
        br.verify_archive(non_sh_cs0)

    no_exec = _make_zip(tmp_path / "no_exec.zip", _base_zip_entries(), sh_mode=0o100644)
    with pytest.raises(ValueError, match="executable mode bits"):
        br.verify_archive(no_exec)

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

    setuid_sh = _make_zip(tmp_path / "setuid.zip", _base_zip_entries(), sh_mode=0o104755)
    with pytest.raises(ValueError, match="setuid"):
        br.verify_archive(setuid_sh)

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

    # Bypass ZipInfo.__init__, which normalizes '\' to '/' when os.sep == '\\' on Windows.
    bs_info = zipfile.ZipInfo("placeholder")
    bs_info.filename = "PathOfAssistant/backend\\app\\main.py"
    bs_info.create_system = 3
    bs_info.external_attr = (0o100644 & 0xFFFF) << 16
    backslash = _make_zip(tmp_path / "bs.zip", _base_zip_entries(), extra_infos=[(bs_info, b"ok")])
    with pytest.raises(ValueError, match="backslash"):
        br.verify_archive(backslash)
    with pytest.raises(ValueError, match="backslash"):
        br.verify_archive_entries([*_base_zip_entries(), "PathOfAssistant/backend\\app\\main.py"])

    nb_info = zipfile.ZipInfo("placeholder")
    nb_info.filename = "PathOfAssistant/backend/app/main.py\x00.txt"
    nb_info.create_system = 3
    nb_info.external_attr = (0o100644 & 0xFFFF) << 16
    null_zip = _make_zip(tmp_path / "null.zip", _base_zip_entries(), extra_infos=[(nb_info, b"ok")])
    with pytest.raises(ValueError, match="null byte"):
        br.verify_archive(null_zip)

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

    unicode_coll = _make_zip(
        tmp_path / "unicode_case.zip",
        [*_base_zip_entries(), "PathOfAssistant/backend/app/straße.py", "PathOfAssistant/backend/app/STRASSE.py"],
    )
    with pytest.raises(ValueError, match="Case-insensitive collision"):
        br.verify_archive(unicode_coll)

    file_dir_coll = _make_zip(
        tmp_path / "file_dir.zip",
        [*_base_zip_entries(), "PathOfAssistant/backend/app/x", "PathOfAssistant/backend/app/x/y.py"],
    )
    with pytest.raises(ValueError, match="File/directory collision"):
        br.verify_archive(file_dir_coll)

    sym_info = zipfile.ZipInfo("PathOfAssistant/backend/evil")
    sym_info.create_system = 3
    sym_info.external_attr = (0o120777 & 0xFFFF) << 16
    sym_zip = _make_zip(tmp_path / "sym.zip", _base_zip_entries(), extra_infos=[(sym_info, b"/etc/passwd")])
    with pytest.raises(ValueError, match="symlink"):
        br.verify_archive(sym_zip)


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
) -> None:
    stage, br = release_stage_factory(launch_sh=b"#!/bin/sh\necho ok\n")
    dist_dir = br.DIST_DIR
    worker = (
        "import importlib.util, sys\n"
        "from pathlib import Path\n"
        "script, stage_s, dist_s, kind = sys.argv[1:]\n"
        "spec = importlib.util.spec_from_file_location('br_conc', script)\n"
        "assert spec is not None and spec.loader is not None\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "mod.DIST_DIR = Path(dist_s)\n"
        "out = mod.create_zip(Path(stage_s)) if kind == 'zip' else mod.create_tar_gz(Path(stage_s))\n"
        "assert mod.verify_archive(out) == 4\n"
    )
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", worker, str(BUILD_SCRIPT), str(stage), str(dist_dir), kind],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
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
) -> None:
    br = load_installer("build_release")
    lock_path = tmp_path / "dist.lock"
    holder_code = (
        "import importlib.util, sys\n"
        "from pathlib import Path\n"
        "script, lock_s = sys.argv[1:]\n"
        "spec = importlib.util.spec_from_file_location('br_hold', script)\n"
        "assert spec is not None and spec.loader is not None\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "with mod._exclusive_file_lock(Path(lock_s), timeout_s=5.0):\n"
        "    sys.stdout.write('LOCKED\\n')\n"
        "    sys.stdout.flush()\n"
        "    sys.stdin.readline()\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(BUILD_SCRIPT), str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "LOCKED"
        with pytest.raises(TimeoutError, match="Timed out waiting for lock"):
            with br._exclusive_file_lock(lock_path, timeout_s=0.15):
                pass
    finally:
        if holder.stdin is not None:
            holder.stdin.write("\n")
            holder.stdin.flush()
            holder.stdin.close()
        assert holder.wait(timeout=5) == 0



_LOCK_HOLDER = (
    "import importlib.util, sys\n"
    "from pathlib import Path\n"
    "script, lock_s = sys.argv[1:]\n"
    "spec = importlib.util.spec_from_file_location('lock_hold', script)\n"
    "assert spec is not None and spec.loader is not None\n"
    "mod = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(mod)\n"
    "with mod._exclusive_file_lock(Path(lock_s), timeout_s=5.0):\n"
    "    sys.stdout.write('LOCKED\\n')\n"
    "    sys.stdout.flush()\n"
    "    sys.stdin.readline()\n"
)
_LOCK_PROBE = (
    "import importlib.util, sys\n"
    "from pathlib import Path\n"
    "script, lock_s, timeout_s = sys.argv[1:]\n"
    "spec = importlib.util.spec_from_file_location('lock_probe', script)\n"
    "assert spec is not None and spec.loader is not None\n"
    "mod = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(mod)\n"
    "try:\n"
    "    with mod._exclusive_file_lock(Path(lock_s), timeout_s=float(timeout_s)):\n"
    "        raise SystemExit('acquired')\n"
    "except TimeoutError as exc:\n"
    "    sys.stderr.write(str(exc))\n"
    "    raise SystemExit(2)\n"
)


def test_build_release_posix_lock_times_out_when_held_past_timeout_s(tmp_path: Path) -> None:
    lock_path = tmp_path / "dist.lock"
    holder = subprocess.Popen(
        [sys.executable, "-c", _LOCK_HOLDER, str(BUILD_SCRIPT), str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    timed_out = False
    probe: subprocess.CompletedProcess[str] | None = None
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "LOCKED"
        try:
            probe = subprocess.run(
                [sys.executable, "-c", _LOCK_PROBE, str(BUILD_SCRIPT), str(lock_path), "0.15"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
        except subprocess.TimeoutExpired:
            timed_out = True
    finally:
        if holder.stdin is not None:
            holder.stdin.write("\n")
            holder.stdin.flush()
            holder.stdin.close()
        assert holder.wait(timeout=5) == 0
    assert timed_out is False
    assert probe is not None
    assert probe.returncode == 2
    assert probe.stdout == ""
    assert probe.stderr == f"Timed out waiting for lock: {lock_path}"

