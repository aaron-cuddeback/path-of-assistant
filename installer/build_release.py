"""Build Windows, Linux & macOS release assets for Path of Assistant:

1. dist/PathOfAssistant-win.zip       (app files + prebuilt frontend/out, used by the in-app updater)
2. dist/PathOfAssistant-Setup.exe     (one-click Inno Setup installer, when ISCC.exe is available)
3. dist/PathOfAssistant-linux.tar.gz  (Linux bundle + prebuilt frontend/out with executable .sh scripts)
4. dist/PathOfAssistant-macos.tar.gz  (macOS bundle + prebuilt frontend/out with executable .sh scripts)

Usage:
    python installer/build_release.py                      # builds assets for the current OS
    python installer/build_release.py --platform linux     # builds PathOfAssistant-linux.tar.gz
    python installer/build_release.py --platform macos     # builds PathOfAssistant-macos.tar.gz
    python installer/build_release.py --platform all       # builds Windows, Linux and macOS archives
    python installer/build_release.py --build-frontend     # builds frontend/out first
    python installer/build_release.py --require-inno       # fail if Inno Setup (ISCC.exe) is missing
"""

from __future__ import annotations

import argparse
import errno
import functools
import importlib.util
import io
import os
import posixpath
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import lru_cache
from itertools import starmap
from pathlib import Path
from types import ModuleType
from typing import BinaryIO, NamedTuple

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"
STAGE_ROOT = DIST_DIR / "stage"
BUNDLE_TOP_DIR = "PathOfAssistant"
ZIP_NAME = "PathOfAssistant-win.zip"
TAR_NAME = "PathOfAssistant-linux.tar.gz"
MACOS_TAR_NAME = "PathOfAssistant-macos.tar.gz"

_VERSION_RE = re.compile(r'^\s*version="([^"]+)"', re.MULTILINE)

# Repo paths not needed at runtime (website, CI, drafts, promotional media).
EXCLUDED_PREFIXES = (
    "docs/", "drafts/", "promo/", ".github/", ".claude/", ".agents/", ".quarantine/",
    ".playwright-mcp/", ".hypothesis/", ".pytest_cache/", ".ruff_cache/", "dist/", "formal/",
    "tests/", "backend/tests/", "frontend/tests/", "frontend/scripts/", "scripts/", "policy/",
)
EXCLUDED_EXACT = frozenset(
    {
        ".env", ".gitignore", ".gitattributes", ".agystack-cloud-policy.json",
        "AGENTS.md", "CLAUDE.md", "Dockerfile", "docker-compose.yml", "glama.json",
        "backend/pyproject.toml", "backend/data/server_token", "frontend/tsconfig.test.json",
        "assets/demo-thumbnail.jpg", "assets/overlay-demo-thumbnail.jpg",
        "assets/install-thumbnail.jpg", "assets/screenshot.jpg",
        "assets/path-of-assistant-demo.mp4", "assets/screen-overlay-raw.png",
    }
)
_EXCLUDED_PREFIXES_CF: tuple[str, ...] = tuple(p.casefold() for p in EXCLUDED_PREFIXES)
_EXCLUDED_EXACT_CF: frozenset[str] = frozenset(p.casefold() for p in EXCLUDED_EXACT)
ALLOWED_RELEASE_PREFIXES: tuple[str, ...] = (
    "assets/",
    "backend/app/",
    "backend/data/",
    "backend/evals/",
    "backend/scripts/",
    "frontend/",
    "installer/",
)
ALLOWED_RELEASE_EXACT: frozenset[str] = frozenset(
    {
        "CODE_OF_CONDUCT.md",
        "CONTRIBUTING.md",
        "LICENSE",
        "LOCAL-AI-GUIDE.md",
        "README.md",
        "SECURITY.md",
        "SETUP.md",
        "backend/.env.example",
        "backend/Dockerfile",
        "backend/mcp_server.py",
        "backend/overlay_app.py",
        "backend/pytest.ini",
        "backend/requirements.lock.txt",
        "backend/requirements.txt",
        "launch_app.ps1",
        "launch_app.sh",
        "launch_app.vbs",
        "launch_overlay.ps1",
        "launch_overlay.vbs",
        "mcp-setup.md",
        "stop_app.ps1",
        "stop_app.sh",
    }
)
REQUIRED_UNIX_EXEC_SCRIPTS: tuple[str, ...] = (
    "launch_app.sh",
    "stop_app.sh",
    "installer/setup.sh",
)


def _pop_app_modules() -> dict[str, ModuleType]:
    saved: dict[str, ModuleType] = {}
    for k in [name for name in sys.modules if name == "app" or name.startswith("app.")]:
        saved[k] = sys.modules.pop(k)
    return saved


def _restore_app_modules(saved: dict[str, ModuleType]) -> None:
    for k in [name for name in sys.modules if name == "app" or name.startswith("app.")]:
        del sys.modules[k]
    sys.modules.update(saved)


@contextmanager
def _isolated_updater_import(backend_dir: Path) -> Generator[None]:
    saved_path = list(sys.path)
    saved_bytecode = sys.dont_write_bytecode
    saved_mods = _pop_app_modules()
    try:
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(backend_dir))
        yield
    finally:
        sys.dont_write_bytecode = saved_bytecode
        sys.path[:] = saved_path
        _restore_app_modules(saved_mods)


@lru_cache(maxsize=4)
def _load_is_protected_path(backend_dir: Path) -> Callable[[str], bool]:
    updater_py = backend_dir / "app" / "updater.py"
    if not updater_py.is_file():
        raise RuntimeError(f"Missing updater policy module: {updater_py}")
    spec = importlib.util.spec_from_file_location("_poa_build_updater", updater_py)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load updater module from {updater_py}")
    with _isolated_updater_import(backend_dir):
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn: object = getattr(mod, "is_protected_path", None)
        if not callable(fn):
            raise TypeError(f"{updater_py} does not export is_protected_path")

        def _check(rel_posix: str) -> bool:
            return bool(fn(rel_posix))

        return _check


def _is_protected_path(rel_posix: str) -> bool:
    return _load_is_protected_path(ROOT / "backend")(rel_posix)


def read_app_version() -> str:
    main_py = (ROOT / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    match = _VERSION_RE.search(main_py)
    if not match:
        raise RuntimeError("Could not read app version from backend/app/main.py.")
    return match.group(1)


_NESTED_EXCLUDED_SEGMENTS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".hypothesis"})


def _should_include_tracked(rel_posix: str) -> bool:
    if _is_protected_path(rel_posix):
        return False
    rel_cf = rel_posix.casefold()
    if rel_cf in _EXCLUDED_EXACT_CF:
        return False
    if any(rel_cf.startswith(prefix) for prefix in _EXCLUDED_PREFIXES_CF):
        return False
    if any(seg in _NESTED_EXCLUDED_SEGMENTS for seg in rel_cf.split("/")[:-1]):
        return False
    return not rel_cf.endswith((".pyc", ".pyo"))


def _collect_untracked_installer_files(merged: set[str]) -> None:
    installer_dir = ROOT / "installer"
    if installer_dir.is_symlink():
        raise ValueError("Refusing symlink in release staging path: 'installer'")
    if not installer_dir.is_dir():
        return
    for f in installer_dir.rglob("*"):
        rel = f.relative_to(ROOT).as_posix()
        if f.is_symlink():
            raise ValueError(f"Refusing symlink in release staging path: {rel!r}")
        if f.is_file():
            merged.add(rel)


def _add_untracked_release_files(tracked: list[str]) -> list[str]:
    merged = set(tracked)
    _collect_untracked_installer_files(merged)
    for root_script in ("launch_app.sh", "stop_app.sh"):
        script_path = ROOT / root_script
        if script_path.is_symlink():
            raise ValueError(f"Refusing symlink in release staging path: {root_script!r}")
        if script_path.is_file():
            merged.add(root_script)
    return sorted(merged)


def _list_repo_files() -> list[str]:
    git_bin = shutil.which("git")
    if git_bin and (ROOT / ".git").exists():
        res = subprocess.run([git_bin, "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
        tracked = [p for p in res.stdout.decode("utf-8").split("\0") if p]
        return _add_untracked_release_files(tracked)
    return sorted(f.relative_to(ROOT).as_posix() for f in ROOT.rglob("*") if f.is_file())


def build_frontend() -> None:
    npm_bin = shutil.which("npm")
    if not npm_bin:
        raise RuntimeError("npm is not installed on PATH.")
    frontend_dir = ROOT / "frontend"
    env = {**os.environ, "NEXT_PUBLIC_API_URL": ""}
    if not (frontend_dir / "node_modules").is_dir():
        subprocess.run([npm_bin, "ci", "--no-audit", "--no-fund"], cwd=frontend_dir, env=env, check=True)
    subprocess.run([npm_bin, "run", "build"], cwd=frontend_dir, env=env, check=True)


def _copy_stage_file(src: Path, dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return dst


def _validate_stage_source(rel: str, resolved_root: Path) -> Path | None:
    cur = ROOT
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Refusing symlink in release staging path: {rel!r}")
    if not cur.is_file():
        return None
    resolved_src = cur.resolve()
    if not resolved_src.is_relative_to(resolved_root):
        raise ValueError(f"Refusing release source outside repo root: {rel!r}")
    resolved_rel = resolved_src.relative_to(resolved_root).as_posix()
    if _is_protected_path(resolved_rel) or not _should_include_tracked(resolved_rel):
        raise ValueError(f"Refusing protected or excluded release source: {rel!r}")
    return cur


def _plan_tracked_copies(stage_dir: Path) -> tuple[list[tuple[Path, Path]], set[str]]:
    pairs: list[tuple[Path, Path]] = []
    seen: set[str] = set()
    resolved_root = ROOT.resolve()
    for rel in _list_repo_files():
        if not _should_include_tracked(rel):
            continue
        src = _validate_stage_source(rel, resolved_root)
        if src is None:
            continue
        seen.add(rel)
        pairs.append((src, stage_dir / rel))
    return pairs, seen


def _stage_tracked_files(stage_dir: Path) -> tuple[list[Path], set[str]]:
    pairs, seen = _plan_tracked_copies(stage_dir)
    return list(starmap(_copy_stage_file, pairs)), seen


def _plan_frontend_copies(frontend_out: Path, stage_dir: Path, seen: set[str]) -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []
    resolved_root = ROOT.resolve()
    for f in sorted(frontend_out.rglob("*")):
        rel = f.relative_to(ROOT).as_posix()
        if rel in seen or _is_protected_path(rel):
            continue
        src = _validate_stage_source(rel, resolved_root)
        if src is None:
            continue
        seen.add(rel)
        pairs.append((src, stage_dir / rel))
    return pairs


def _stage_frontend_out(frontend_out: Path, stage_dir: Path, seen: set[str]) -> list[Path]:
    return list(starmap(_copy_stage_file, _plan_frontend_copies(frontend_out, stage_dir, seen)))


def stage_bundle() -> tuple[Path, list[Path]]:
    frontend_out = ROOT / "frontend" / "out"
    if _validate_stage_source("frontend/out/index.html", ROOT.resolve()) is None:
        raise RuntimeError(
            "frontend/out/index.html is missing. Run with --build-frontend or build the frontend first."
        )
    stage_dir = STAGE_ROOT / BUNDLE_TOP_DIR
    if STAGE_ROOT.exists():
        shutil.rmtree(STAGE_ROOT)
    stage_dir.mkdir(parents=True)
    staged_files, seen = _stage_tracked_files(stage_dir)
    staged_files.extend(_stage_frontend_out(frontend_out, stage_dir, seen))
    return stage_dir, staged_files


def _file_bytes_for_archive(path: Path) -> bytes:
    data = path.read_bytes()
    if path.suffix.lower() == ".sh":
        data = data.replace(b"\r\n", b"\n")
    return data


def _strip_archive_prefix(raw: str, prefix: str) -> str:
    if "\\" in raw:
        raise ValueError(f"Release archive entry contains backslash: {raw!r}")
    if raw.startswith("/") or not raw.startswith(prefix):
        raise ValueError(f"Release archive entries must start with {prefix!r}: {raw!r}")
    return raw[len(prefix) :]


def _normalize_archive_rel(raw: str, prefix: str) -> tuple[str, bool]:
    sub = _strip_archive_prefix(raw, prefix)
    if not sub:
        return "", True
    is_dir = sub.endswith("/")
    body = sub.removesuffix("/")
    if any(part in ("", ".", "..") for part in body.split("/")):
        raise ValueError(f"Release archive entry has non-normalized path segment: {raw!r}")
    if posixpath.normpath(body) != body:
        raise ValueError(f"Release archive entry is not normalized: {raw!r}")
    return body, is_dir


def _register_archive_parents(
    rel_path: str,
    label: str,
    seen_files_cf: dict[str, str],
    seen_dirs_cf: dict[str, str],
) -> None:
    parts = rel_path.split("/")
    for i in range(1, len(parts)):
        parent_cf = "/".join(parts[:i]).casefold()
        if parent_cf in seen_files_cf:
            raise ValueError(
                f"File/directory collision in release archive: {seen_files_cf[parent_cf]!r} vs {label!r}"
            )
        seen_dirs_cf.setdefault(parent_cf, label)


def _record_archive_dir(rel: str, seen_files_cf: dict[str, str], seen_dirs_cf: dict[str, str]) -> None:
    rel_cf = rel.casefold()
    label = f"{rel}/"
    if rel_cf in seen_files_cf:
        raise ValueError(f"File/directory collision in release archive: {seen_files_cf[rel_cf]!r} vs {label!r}")
    _register_archive_parents(rel, label, seen_files_cf, seen_dirs_cf)
    seen_dirs_cf.setdefault(rel_cf, label)


def _record_archive_file(
    rel: str,
    seen_exact: set[str],
    seen_files_cf: dict[str, str],
    seen_dirs_cf: dict[str, str],
) -> None:
    rel_cf = rel.casefold()
    if rel in seen_exact:
        raise ValueError(f"Duplicate release archive entry: {rel!r}")
    if rel_cf in seen_files_cf:
        raise ValueError(f"Case-insensitive collision in release archive: {rel!r} vs {seen_files_cf[rel_cf]!r}")
    if rel_cf in seen_dirs_cf:
        raise ValueError(f"File/directory collision in release archive: {rel!r} vs {seen_dirs_cf[rel_cf]!r}")
    _register_archive_parents(rel, rel, seen_files_cf, seen_dirs_cf)
    seen_exact.add(rel)
    seen_files_cf[rel_cf] = rel


def _is_allowlisted_rel(rel: str) -> bool:
    return rel in ALLOWED_RELEASE_EXACT or any(rel.startswith(p) for p in ALLOWED_RELEASE_PREFIXES)


def _verify_entry_allowlist(rels: list[str]) -> None:
    bad_excl = [r for r in rels if not _should_include_tracked(r)]
    if bad_excl:
        raise ValueError(
            "Release archive contains excluded or protected paths "
            "(update installer/build_release.py EXCLUDED_PREFIXES/EXCLUDED_EXACT or "
            f"backend/app/updater.py:is_protected_path): {bad_excl[:10]}"
        )
    bad_allow = [r for r in rels if not _is_allowlisted_rel(r)]
    if bad_allow:
        raise ValueError(
            "Release archive contains non-allowlisted paths "
            "(update installer/build_release.py ALLOWED_RELEASE_PREFIXES/ALLOWED_RELEASE_EXACT): "
            f"{bad_allow[:10]}"
        )


def _verify_required_scripts(seen_exact: set[str], exec_modes: dict[str, int] | None) -> None:
    if exec_modes is None:
        return
    missing_exec = [
        script
        for script in REQUIRED_UNIX_EXEC_SCRIPTS
        if script not in seen_exact or not (exec_modes.get(script, 0) & 0o111)
    ]
    if missing_exec:
        raise ValueError(f"Release archive is missing executable Unix scripts ({missing_exec}).")


def verify_archive_entries(
    names: list[str],
    *,
    require_frontend_index: bool = True,
    exec_modes: dict[str, int] | None = None,
) -> int:
    """Validate release archive entries against build_release.py rules."""
    if not names:
        raise ValueError("Release archive is empty.")
    prefix = f"{BUNDLE_TOP_DIR}/"
    rels: list[str] = []
    seen_exact: set[str] = set()
    seen_files_cf: dict[str, str] = {}
    seen_dirs_cf: dict[str, str] = {}
    for name in names:
        rel, is_dir = _normalize_archive_rel(name, prefix)
        if not rel:
            continue
        if is_dir:
            _record_archive_dir(rel, seen_files_cf, seen_dirs_cf)
            continue
        _record_archive_file(rel, seen_exact, seen_files_cf, seen_dirs_cf)
        rels.append(rel)
    _verify_entry_allowlist(rels)
    if require_frontend_index and "frontend/out/index.html" not in seen_exact:
        raise ValueError("Release archive is missing frontend/out/index.html.")
    _verify_required_scripts(seen_exact, exec_modes)
    return len(rels)


def _validate_0x7075_payload(raw_name: str, payload: bytes) -> None:
    if len(payload) < 5 or payload[0] != 1:
        raise ValueError(f"Release zip has malformed 0x7075 extra field: {raw_name!r}")
    try:
        upath = payload[5:].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Release zip has invalid UTF-8 0x7075 extra field: {raw_name!r}") from exc
    if upath != raw_name:
        raise ValueError(f"Release zip 0x7075 extra field mismatch (orig={raw_name!r}, extra={upath!r})")


def _check_zip_unicode_extra(raw_name: str, extra: bytes) -> None:
    pos = 0
    n = len(extra)
    while pos + 4 <= n:
        header_id, data_size = struct.unpack_from("<HH", extra, pos)
        pos += 4
        if pos + data_size > n:
            if header_id == 0x7075:
                raise ValueError(f"Release zip has truncated 0x7075 extra field: {raw_name!r}")
            return
        if header_id == 0x7075:
            _validate_0x7075_payload(raw_name, extra[pos : pos + data_size])
        pos += data_size


def _validate_zip_member_names(info: zipfile.ZipInfo) -> tuple[str, str]:
    raw_val: object = getattr(info, "orig_filename", info.filename)
    raw_name = raw_val if isinstance(raw_val, str) else info.filename
    extract_name = info.filename
    if "\x00" in raw_name or "\x00" in extract_name:
        raise ValueError(f"Release zip entry contains null byte: {raw_name!r}")
    if "\\" in raw_name or "\\" in extract_name:
        raise ValueError(f"Release archive entry contains backslash: {raw_name!r}")
    if extract_name != raw_name:
        raise ValueError(f"Release zip entry filename mismatch (orig={raw_name!r}, extract={extract_name!r})")
    _check_zip_unicode_extra(raw_name, info.extra)
    return raw_name, extract_name


def _validate_zip_regular_mode(rel: str, extract_name: str, info: zipfile.ZipInfo, mode: int) -> int:
    if info.create_system != 3:
        raise ValueError(f"Release zip entry must use Unix create_system=3 (got {info.create_system}): {rel!r}")
    if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
        raise ValueError(f"Release zip contains non-regular member: {extract_name!r}")
    if mode & 0o7000:
        raise ValueError(f"Release zip entry has forbidden setuid/setgid/sticky bits: {rel!r}")
    if rel.lower().endswith(".sh") and not (mode & 0o111):
        raise ValueError(f"Release zip .sh entry is missing executable mode bits: {rel!r}")
    return mode & 0o7777


def _collect_zip_member(info: zipfile.ZipInfo, prefix: str) -> tuple[str | None, int | None]:
    _raw_name, extract_name = _validate_zip_member_names(info)
    mode = (info.external_attr >> 16) & 0o177777
    if stat.S_ISLNK(mode):
        raise ValueError(f"Release archive contains forbidden symlink: {extract_name!r}")
    rel, is_dir = _normalize_archive_rel(extract_name, prefix)
    if info.is_dir() or is_dir:
        if info.file_size != 0:
            raise ValueError(f"Release zip directory entry must be empty: {extract_name!r}")
        return (f"{prefix}{rel}/", None) if rel else (None, None)
    return extract_name, _validate_zip_regular_mode(rel, extract_name, info, mode)


def _verify_zip_archive(archive_path: Path, require_frontend_index: bool) -> int:
    prefix = f"{BUNDLE_TOP_DIR}/"
    names: list[str] = []
    exec_modes: dict[str, int] = {}
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            entry_name, entry_mode = _collect_zip_member(info, prefix)
            if entry_name is None:
                continue
            names.append(entry_name)
            if entry_mode is not None:
                rel, _ = _normalize_archive_rel(entry_name, prefix)
                exec_modes[rel] = entry_mode
    return verify_archive_entries(names, require_frontend_index=require_frontend_index, exec_modes=exec_modes)


def _check_tar_member_safety(member: tarfile.TarInfo) -> None:
    if member.issym() or member.islnk():
        raise ValueError(f"Release archive contains forbidden link member: {member.name!r}")
    if member.type == tarfile.GNUTYPE_SPARSE:
        raise ValueError(f"Release archive contains forbidden sparse tar member: {member.name!r}")
    if member.mode & 0o7000:
        raise ValueError(f"Release tar entry has forbidden setuid/setgid/sticky bits: {member.name!r}")


def _collect_tar_member(member: tarfile.TarInfo, prefix: str) -> tuple[str | None, int | None]:
    _check_tar_member_safety(member)
    if member.isdir():
        rel, _ = _normalize_archive_rel(member.name, prefix)
        return (f"{prefix}{rel}/", None) if rel else (None, None)
    if not member.isreg():
        raise ValueError(f"Release archive contains non-regular tar member: {member.name!r}")
    _rel, is_dir = _normalize_archive_rel(member.name, prefix)
    if is_dir:
        raise ValueError(f"Release archive regular tar member ends with '/': {member.name!r}")
    return member.name, member.mode & 0o7777


def _verify_tar_archive(archive_path: Path, require_frontend_index: bool) -> int:
    prefix = f"{BUNDLE_TOP_DIR}/"
    names: list[str] = []
    exec_modes: dict[str, int] = {}
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            entry_name, entry_mode = _collect_tar_member(member, prefix)
            if entry_name is None:
                continue
            names.append(entry_name)
            if entry_mode is not None:
                rel, _ = _normalize_archive_rel(entry_name, prefix)
                exec_modes[rel] = entry_mode
    return verify_archive_entries(names, require_frontend_index=require_frontend_index, exec_modes=exec_modes)


def verify_archive(archive_path: Path, *, require_frontend_index: bool = True) -> int:
    """Verify a .zip or .tar.gz release archive using the single-source rules."""
    if not archive_path.is_file():
        raise ValueError(f"Release archive not found: {archive_path}")
    lower = archive_path.name.lower()
    if lower.endswith(".zip"):
        return _verify_zip_archive(archive_path, require_frontend_index)
    if lower.endswith((".tar.gz", ".tgz")):
        return _verify_tar_archive(archive_path, require_frontend_index)
    raise ValueError(f"Unsupported archive format: {archive_path.name}")


def _should_retry_lock_error(exc: OSError, retry_errnos: tuple[int, ...], deadline: float) -> bool:
    if retry_errnos and exc.errno not in retry_errnos:
        return False
    return time.monotonic() < deadline


def _wait_for_lock(
    acquire_fn: Callable[[], None],
    lock_path: Path,
    timeout_s: float,
    retry_errnos: tuple[int, ...],
) -> None:
    stop_at = time.monotonic() + max(0.0, timeout_s)
    while True:
        try:
            acquire_fn()
            return
        except OSError as exc:
            if retry_errnos and exc.errno not in retry_errnos:
                raise
            if not _should_retry_lock_error(exc, retry_errnos, stop_at):
                raise TimeoutError(f"Timed out waiting for lock: {lock_path}") from None
            time.sleep(0.02)


def _seed_lock_byte(handle: BinaryIO) -> int:
    fd = handle.fileno()
    if os.fstat(fd).st_size == 0:
        try:
            os.write(fd, b"\0")
        except PermissionError as exc:
            if exc.errno not in (None, errno.EACCES):
                raise
    return fd


@contextmanager
def _win32_file_lock(fh: BinaryIO, lock_path: Path, timeout_s: float) -> Generator[None]:
    if sys.platform != "win32":
        raise RuntimeError("win32 file lock requires Windows")
    try:
        import msvcrt
    except ImportError as exc:
        raise RuntimeError("win32 file lock requires Windows") from exc
    fd = _seed_lock_byte(fh)

    def _lock_region(mode: int) -> None:
        fh.seek(0)
        msvcrt.locking(fd, mode, 1)

    _wait_for_lock(lambda: _lock_region(msvcrt.LK_NBLCK), lock_path, timeout_s, ())
    try:
        yield
    finally:
        _lock_region(msvcrt.LK_UNLCK)


@contextmanager
def _posix_file_lock(fh: BinaryIO, lock_path: Path, timeout_s: float) -> Generator[None]:
    if sys.platform == "win32":
        raise RuntimeError("posix file lock requires POSIX")
    import fcntl

    fd = fh.fileno()
    flags = fcntl.LOCK_EX | fcntl.LOCK_NB
    contended = (errno.EACCES, errno.EAGAIN)
    _wait_for_lock(lambda: fcntl.flock(fd, flags), lock_path, timeout_s, contended)
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def _exclusive_file_lock(lock_path: Path, timeout_s: float = 30.0) -> Generator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    impl = _win32_file_lock if sys.platform == "win32" else _posix_file_lock
    with lock_path.open("a+b") as handle, impl(handle, lock_path, timeout_s):
        yield


class _ArchiveMemberPayload(NamedTuple):
    arcname: str
    is_shell: bool
    mtime: int
    data: bytes


def _iter_stage_files(stage_dir: Path) -> Generator[Path]:
    for f in sorted(stage_dir.rglob("*")):
        if f.is_symlink():
            raise ValueError(f"Refusing to package symlink: {f}")
        if f.is_file():
            yield f


def _load_archive_member(stage_dir: Path, path: Path) -> _ArchiveMemberPayload:
    rel_posix = path.relative_to(stage_dir).as_posix()
    return _ArchiveMemberPayload(
        arcname=f"{BUNDLE_TOP_DIR}/{rel_posix}",
        is_shell=path.suffix.lower() == ".sh",
        mtime=int(path.stat().st_mtime),
        data=_file_bytes_for_archive(path),
    )


def _read_stage_members(stage_dir: Path) -> list[_ArchiveMemberPayload]:
    files = list(_iter_stage_files(stage_dir))
    return list(map(functools.partial(_load_archive_member, stage_dir), files))


def _write_zip_contents(stage_dir: Path, tmp_path: Path) -> None:
    members = _read_stage_members(stage_dir)
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for member in members:
            info = zipfile.ZipInfo(member.arcname)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            mode = 0o100755 if member.is_shell else 0o100644
            info.external_attr = (mode & 0xFFFF) << 16
            zf.writestr(info, member.data)


def _write_tar_contents(stage_dir: Path, tmp_path: Path) -> None:
    members = _read_stage_members(stage_dir)
    with tarfile.open(tmp_path, "w:gz", compresslevel=9) as tf:
        for member in members:
            info = tarfile.TarInfo(name=member.arcname)
            info.size = len(member.data)
            info.mtime = member.mtime
            info.mode = 0o755 if member.is_shell else 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tf.addfile(info, io.BytesIO(member.data))


def _atomic_archive_build(out_name: str, suffix: str, writer: Callable[[Path], None]) -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DIST_DIR / out_name
    with _exclusive_file_lock(DIST_DIR / f".{out_name}.lock"):
        fd, tmp_name = tempfile.mkstemp(dir=DIST_DIR, prefix=f".{out_name}.", suffix=suffix)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            writer(tmp_path)
            verify_archive(tmp_path)
            if sys.platform != "win32":
                os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, out_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
    return out_path


def create_zip(stage_dir: Path) -> Path:
    return _atomic_archive_build(ZIP_NAME, ".tmp.zip", lambda tmp_path: _write_zip_contents(stage_dir, tmp_path))


def create_tar_gz(stage_dir: Path, tar_name: str = TAR_NAME) -> Path:
    return _atomic_archive_build(tar_name, ".tmp.tar.gz", lambda tmp_path: _write_tar_contents(stage_dir, tmp_path))


def find_iscc() -> str | None:
    found = shutil.which("iscc") or shutil.which("ISCC")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if not base:
            continue
        for rel in (Path("Inno Setup 6") / "ISCC.exe", Path("Programs") / "Inno Setup 6" / "ISCC.exe"):
            candidate = Path(base) / rel
            if candidate.is_file():
                return str(candidate)
    return None


def compile_inno(iscc_path: str, version: str, stage_dir: Path) -> Path:
    iss_path = ROOT / "installer" / "PathOfAssistant.iss"
    cmd = [
        iscc_path,
        f"/DMyAppVersion={version}",
        f"/DSourceDir={stage_dir}",
        f"/DOutputDir={DIST_DIR}",
        str(iss_path),
    ]
    subprocess.run(cmd, cwd=ROOT, check=True)
    exe_path = DIST_DIR / "PathOfAssistant-Setup.exe"
    if not exe_path.is_file():
        raise RuntimeError(f"Inno Setup finished without creating {exe_path}.")
    return exe_path


def _parse_args() -> argparse.Namespace:
    default_platform = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    parser = argparse.ArgumentParser(description="Build Path of Assistant release assets.")
    parser.add_argument(
        "--platform",
        choices=("windows", "linux", "macos", "all"),
        default=default_platform,
        help=f"Target release assets to build (default: {default_platform}).",
    )
    parser.add_argument("--build-frontend", action="store_true", help="Run npm run build before packaging.")
    parser.add_argument("--require-inno", action="store_true", help="Fail if Inno Setup (ISCC.exe) is not found.")
    parser.add_argument(
        "--verify-archive",
        metavar="PATH",
        help="Verify an existing .zip or .tar.gz release archive against single-source exclusions and allowlist.",
    )
    return parser.parse_args()


def _run_verify_cli(archive_arg: str) -> int:
    archive_path = Path(archive_arg)
    try:
        count = verify_archive(archive_path)
    except ValueError as exc:
        print(f"ARCHIVE_FAIL {archive_path.name}: {exc}", file=sys.stderr)
        return 1
    print(f"ARCHIVE_OK {archive_path.name} files={count}")
    return 0


def _build_tar_asset(stage_dir: Path, tar_name: str) -> None:
    tar_path = create_tar_gz(stage_dir, tar_name)
    tar_mb = tar_path.stat().st_size / (1024 * 1024)
    print(f"Created {tar_path} ({tar_mb:.2f} MB)")


def _build_windows_assets(stage_dir: Path, version: str, *, require_inno: bool) -> int:
    zip_path = create_zip(stage_dir)
    zip_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"Created {zip_path} ({zip_mb:.2f} MB)")
    iscc = find_iscc()
    if iscc:
        print(f"Compiling Inno Setup installer with {iscc}...")
        exe_path = compile_inno(iscc, version, stage_dir)
        print(f"Created {exe_path} ({exe_path.stat().st_size / (1024 * 1024):.2f} MB)")
        return 0
    if require_inno:
        print("ERROR: Inno Setup 6 (ISCC.exe) not found.", file=sys.stderr)
        return 1
    print("Note: Inno Setup (ISCC.exe) not installed locally; skipped PathOfAssistant-Setup.exe.")
    print("      Install Inno Setup 6 or run the GitHub Release workflow to build the .exe.")
    return 0


def main() -> int:
    args = _parse_args()
    if args.verify_archive:
        return _run_verify_cli(args.verify_archive)
    version = read_app_version()
    print(f"Building Path of Assistant v{version} release package ({args.platform})...")
    if args.build_frontend:
        print("Building static frontend...")
        build_frontend()
    stage_dir, staged_files = stage_bundle()
    print(f"Staged {len(staged_files)} files into {stage_dir}")
    if args.platform in ("linux", "all"):
        _build_tar_asset(stage_dir, TAR_NAME)
    if args.platform in ("macos", "all"):
        _build_tar_asset(stage_dir, MACOS_TAR_NAME)
    if args.platform in ("windows", "all"):
        return _build_windows_assets(stage_dir, version, require_inno=args.require_inno)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
