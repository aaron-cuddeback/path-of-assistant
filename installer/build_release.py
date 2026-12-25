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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"
STAGE_ROOT = DIST_DIR / "stage"
BUNDLE_TOP_DIR = "PathOfAssistant"
ZIP_NAME = "PathOfAssistant-win.zip"
TAR_NAME = "PathOfAssistant-linux.tar.gz"
MACOS_TAR_NAME = "PathOfAssistant-macos.tar.gz"


@lru_cache(maxsize=4)
def _load_is_protected_path(backend_dir: Path) -> Callable[[str], bool]:
    updater_py = backend_dir / "app" / "updater.py"
    if not updater_py.is_file():
        raise RuntimeError(f"Missing updater policy module: {updater_py}")
    spec = importlib.util.spec_from_file_location("_poa_build_updater", updater_py)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load updater module from {updater_py}")
    saved_path = list(sys.path)
    saved_bytecode = sys.dont_write_bytecode
    saved_mods = {k: v for k, v in sys.modules.items() if k == "app" or k.startswith("app.")}
    try:
        sys.dont_write_bytecode = True
        for k in list(saved_mods):
            del sys.modules[k]
        sys.path.insert(0, str(backend_dir))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, "is_protected_path", None)
        if not callable(fn):
            raise RuntimeError(f"{updater_py} does not export is_protected_path")

        def _check(rel_posix: str) -> bool:
            return bool(fn(rel_posix))

        return _check
    finally:
        sys.dont_write_bytecode = saved_bytecode
        sys.path[:] = saved_path
        for k in list(sys.modules):
            if k == "app" or k.startswith("app."):
                del sys.modules[k]
        sys.modules.update(saved_mods)


def _is_protected_path(rel_posix: str) -> bool:
    return _load_is_protected_path(ROOT / "backend")(rel_posix)

_VERSION_RE = re.compile(r'^\s*version="([^"]+)"', re.MULTILINE)

# Repo paths not needed at runtime (website, CI, drafts, promotional media).
EXCLUDED_PREFIXES = (
    "docs/",
    "drafts/",
    "promo/",
    ".github/",
    ".claude/",
    ".agents/",
    ".quarantine/",
    ".playwright-mcp/",
    ".hypothesis/",
    ".ruff_cache/",
    "dist/",
    "formal/",
    "tests/",
    "backend/tests/",
    "frontend/tests/",
    "frontend/scripts/",
    "scripts/",
    "policy/",
)
EXCLUDED_EXACT = frozenset(
    {
        ".gitignore",
        ".gitattributes",
        "AGENTS.md",
        "CLAUDE.md",
        "Dockerfile",
        "docker-compose.yml",
        "glama.json",
        "backend/pyproject.toml",
        "backend/data/server_token",
        "frontend/tsconfig.test.json",
        "assets/demo-thumbnail.jpg",
        "assets/overlay-demo-thumbnail.jpg",
        "assets/install-thumbnail.jpg",
        "assets/screenshot.jpg",
        "assets/path-of-assistant-demo.mp4",
        "assets/screen-overlay-raw.png",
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


def read_app_version() -> str:
    main_py = (ROOT / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    match = _VERSION_RE.search(main_py)
    if not match:
        raise RuntimeError("Could not read app version from backend/app/main.py.")
    return match.group(1)


def _should_include_tracked(rel_posix: str) -> bool:
    if _is_protected_path(rel_posix):
        return False
    rel_cf = rel_posix.casefold()
    if rel_cf in _EXCLUDED_EXACT_CF:
        return False
    if any(rel_cf.startswith(prefix) for prefix in _EXCLUDED_PREFIXES_CF):
        return False
    if "/__pycache__/" in f"/{rel_cf}" or rel_cf.endswith((".pyc", ".pyo")):
        return False
    return True


def _list_repo_files() -> list[str]:
    git_bin = shutil.which("git")
    if git_bin and (ROOT / ".git").exists():
        res = subprocess.run(
            [git_bin, "ls-files", "-z"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        )
        tracked = [p for p in res.stdout.decode("utf-8").split("\0") if p]
        # Also include untracked installer files and root shell launchers in case build_release.py runs before git add
        installer_dir = ROOT / "installer"
        if installer_dir.is_dir():
            for f in installer_dir.rglob("*"):
                if f.is_file():
                    rel = f.relative_to(ROOT).as_posix()
                    if rel not in tracked:
                        tracked.append(rel)
        for root_script in ("launch_app.sh", "stop_app.sh"):
            if (ROOT / root_script).is_file() and root_script not in tracked:
                tracked.append(root_script)
        return sorted(set(tracked))

    files: list[str] = []
    for f in ROOT.rglob("*"):
        if f.is_file():
            files.append(f.relative_to(ROOT).as_posix())
    return sorted(files)


def build_frontend() -> None:
    npm_bin = shutil.which("npm")
    if not npm_bin:
        raise RuntimeError("npm is not installed on PATH.")
    frontend_dir = ROOT / "frontend"
    env = {**os.environ, "NEXT_PUBLIC_API_URL": ""}
    if not (frontend_dir / "node_modules").is_dir():
        subprocess.run([npm_bin, "ci", "--no-audit", "--no-fund"], cwd=frontend_dir, env=env, check=True)
    subprocess.run([npm_bin, "run", "build"], cwd=frontend_dir, env=env, check=True)


def stage_bundle() -> tuple[Path, list[Path]]:
    frontend_out = ROOT / "frontend" / "out"
    if not (frontend_out / "index.html").is_file():
        raise RuntimeError(
            "frontend/out/index.html is missing. Run with --build-frontend or build the frontend first."
        )

    stage_dir = STAGE_ROOT / BUNDLE_TOP_DIR
    if STAGE_ROOT.exists():
        shutil.rmtree(STAGE_ROOT)
    stage_dir.mkdir(parents=True)

    staged_files: list[Path] = []
    seen: set[str] = set()

    for rel in _list_repo_files():
        if not _should_include_tracked(rel):
            continue
        src = ROOT / rel
        if not src.is_file():
            continue
        dst = stage_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        seen.add(rel)
        staged_files.append(dst)

    for f in sorted(frontend_out.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(ROOT).as_posix()
        if rel in seen or _is_protected_path(rel):
            continue
        dst = stage_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst)
        seen.add(rel)
        staged_files.append(dst)

    return stage_dir, staged_files


def _file_bytes_for_archive(path: Path) -> bytes:
    data = path.read_bytes()
    # Ensure shell scripts always have LF line endings inside release archives, even when packaged on Windows.
    if path.suffix.lower() == ".sh":
        data = data.replace(b"\r\n", b"\n")
    return data


def _normalize_archive_rel(raw: str, prefix: str) -> tuple[str, bool]:
    if "\\" in raw:
        raise ValueError(f"Release archive entry contains backslash: {raw!r}")
    if raw.startswith("/") or not raw.startswith(prefix):
        raise ValueError(f"Release archive entries must start with {prefix!r}: {raw!r}")
    sub = raw[len(prefix) :]
    if not sub:
        return "", True
    is_dir = sub.endswith("/")
    body = sub[:-1] if is_dir else sub
    parts = body.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Release archive entry has non-normalized path segment: {raw!r}")
    if posixpath.normpath(body) != body:
        raise ValueError(f"Release archive entry is not normalized: {raw!r}")
    return body, is_dir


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

    def _register_parents(rel_path: str, label: str) -> None:
        parts = rel_path.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            parent_cf = parent.casefold()
            if parent_cf in seen_files_cf:
                raise ValueError(
                    f"File/directory collision in release archive: {seen_files_cf[parent_cf]!r} vs {label!r}"
                )
            seen_dirs_cf.setdefault(parent_cf, label)

    for name in names:
        rel, is_dir = _normalize_archive_rel(name, prefix)
        if not rel:
            continue
        rel_cf = rel.casefold()
        if is_dir:
            if rel_cf in seen_files_cf:
                raise ValueError(f"File/directory collision in release archive: {seen_files_cf[rel_cf]!r} vs {rel + '/'!r}")
            _register_parents(rel, f"{rel}/")
            seen_dirs_cf.setdefault(rel_cf, f"{rel}/")
            continue
        if rel in seen_exact:
            raise ValueError(f"Duplicate release archive entry: {rel!r}")
        if rel_cf in seen_files_cf:
            raise ValueError(f"Case-insensitive collision in release archive: {rel!r} vs {seen_files_cf[rel_cf]!r}")
        if rel_cf in seen_dirs_cf:
            raise ValueError(f"File/directory collision in release archive: {rel!r} vs {seen_dirs_cf[rel_cf]!r}")
        _register_parents(rel, rel)
        seen_exact.add(rel)
        seen_files_cf[rel_cf] = rel
        rels.append(rel)
    bad_excl = [r for r in rels if not _should_include_tracked(r)]
    if bad_excl:
        raise ValueError(
            "Release archive contains excluded or protected paths "
            "(update installer/build_release.py EXCLUDED_PREFIXES/EXCLUDED_EXACT or "
            f"backend/app/updater.py:is_protected_path): {bad_excl[:10]}"
        )
    bad_allow = [
        r
        for r in rels
        if r not in ALLOWED_RELEASE_EXACT and not any(r.startswith(p) for p in ALLOWED_RELEASE_PREFIXES)
    ]
    if bad_allow:
        raise ValueError(
            "Release archive contains non-allowlisted paths "
            "(update installer/build_release.py ALLOWED_RELEASE_PREFIXES/ALLOWED_RELEASE_EXACT): "
            f"{bad_allow[:10]}"
        )
    if require_frontend_index and "frontend/out/index.html" not in seen_exact:
        raise ValueError("Release archive is missing frontend/out/index.html.")
    if exec_modes is not None:
        missing_exec = [
            script
            for script in REQUIRED_UNIX_EXEC_SCRIPTS
            if script not in seen_exact or not (exec_modes.get(script, 0) & 0o111)
        ]
        if missing_exec:
            raise ValueError(
                f"Release archive is missing executable Unix scripts ({missing_exec})."
            )
    return len(rels)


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
            payload = extra[pos : pos + data_size]
            if len(payload) < 5 or payload[0] != 1:
                raise ValueError(f"Release zip has malformed 0x7075 extra field: {raw_name!r}")
            try:
                upath = payload[5:].decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"Release zip has invalid UTF-8 0x7075 extra field: {raw_name!r}") from exc
            if upath != raw_name:
                raise ValueError(f"Release zip 0x7075 extra field mismatch (orig={raw_name!r}, extra={upath!r})")
        pos += data_size


def verify_archive(archive_path: Path, *, require_frontend_index: bool = True) -> int:
    """Verify a .zip or .tar.gz release archive using the single-source rules."""
    if not archive_path.is_file():
        raise ValueError(f"Release archive not found: {archive_path}")
    prefix = f"{BUNDLE_TOP_DIR}/"
    lower = archive_path.name.lower()
    if lower.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            names: list[str] = []
            exec_modes: dict[str, int] = {}
            for info in zf.infolist():
                raw_val: object = getattr(info, "orig_filename", info.filename)
                raw_name = raw_val if isinstance(raw_val, str) else info.filename
                extract_name = info.filename
                if "\x00" in raw_name or "\x00" in extract_name:
                    raise ValueError(f"Release zip entry contains null byte: {raw_name!r}")
                if "\\" in raw_name or "\\" in extract_name:
                    raise ValueError(f"Release archive entry contains backslash: {raw_name!r}")
                if extract_name != raw_name:
                    raise ValueError(
                        f"Release zip entry filename mismatch (orig={raw_name!r}, extract={extract_name!r})"
                    )
                _check_zip_unicode_extra(raw_name, info.extra)
                mode = (info.external_attr >> 16) & 0o177777
                if stat.S_ISLNK(mode):
                    raise ValueError(f"Release archive contains forbidden symlink: {extract_name!r}")
                rel, is_dir = _normalize_archive_rel(extract_name, prefix)
                if info.is_dir() or is_dir:
                    if info.file_size != 0:
                        raise ValueError(f"Release zip directory entry must be empty: {extract_name!r}")
                    if rel:
                        names.append(f"{prefix}{rel}/")
                    continue
                if info.create_system != 3:
                    raise ValueError(
                        f"Release zip entry must use Unix create_system=3 (got {info.create_system}): {rel!r}"
                    )
                if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                    raise ValueError(f"Release zip contains non-regular member: {extract_name!r}")
                if mode & 0o7000:
                    raise ValueError(f"Release zip entry has forbidden setuid/setgid/sticky bits: {rel!r}")
                if rel.lower().endswith(".sh"):
                    if not (mode & 0o111):
                        raise ValueError(f"Release zip .sh entry is missing executable mode bits: {rel!r}")
                exec_modes[rel] = mode & 0o7777
                names.append(extract_name)
            return verify_archive_entries(
                names,
                require_frontend_index=require_frontend_index,
                exec_modes=exec_modes,
            )
    if lower.endswith((".tar.gz", ".tgz")):
        with tarfile.open(archive_path, "r:gz") as tf:
            names = []
            exec_modes = {}
            for member in tf.getmembers():
                if member.issym() or member.islnk():
                    raise ValueError(f"Release archive contains forbidden link member: {member.name!r}")
                if member.type == tarfile.GNUTYPE_SPARSE:
                    raise ValueError(f"Release archive contains forbidden sparse tar member: {member.name!r}")
                if member.isdir():
                    rel, _ = _normalize_archive_rel(member.name, prefix)
                    if rel:
                        names.append(f"{prefix}{rel}/")
                    continue
                if not member.isreg():
                    raise ValueError(f"Release archive contains non-regular tar member: {member.name!r}")
                rel, is_dir = _normalize_archive_rel(member.name, prefix)
                if is_dir:
                    raise ValueError(f"Release archive regular tar member ends with '/': {member.name!r}")
                names.append(member.name)
                exec_modes[rel] = member.mode & 0o7777
            return verify_archive_entries(
                names,
                require_frontend_index=require_frontend_index,
                exec_modes=exec_modes,
            )
    raise ValueError(f"Unsupported archive format: {archive_path.name}")


@contextmanager
def _exclusive_file_lock(lock_path: Path, timeout_s: float = 30.0) -> Generator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as fh:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            deadline = time.monotonic() + timeout_s
            while True:
                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for lock: {lock_path}") from None
                    time.sleep(0.02)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            deadline = time.monotonic() + timeout_s
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for lock: {lock_path}") from None
                    time.sleep(0.02)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def create_zip(stage_dir: Path) -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = DIST_DIR / ZIP_NAME
    lock_path = DIST_DIR / f".{ZIP_NAME}.lock"
    with _exclusive_file_lock(lock_path):
        fd, tmp_name = tempfile.mkstemp(dir=DIST_DIR, prefix=f".{ZIP_NAME}.", suffix=".tmp.zip")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
                for f in sorted(stage_dir.rglob("*")):
                    if f.is_symlink():
                        raise ValueError(f"Refusing to package symlink: {f}")
                    if not f.is_file():
                        continue
                    rel_posix = f.relative_to(stage_dir).as_posix()
                    arcname = f"{BUNDLE_TOP_DIR}/{rel_posix}"
                    info = zipfile.ZipInfo(arcname)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.create_system = 3
                    mode = 0o100755 if f.suffix.lower() == ".sh" else 0o100644
                    info.external_attr = (mode & 0xFFFF) << 16
                    zf.writestr(info, _file_bytes_for_archive(f))
            verify_archive(tmp_path)
            if sys.platform != "win32":
                os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, zip_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
    return zip_path


def create_tar_gz(stage_dir: Path, tar_name: str = TAR_NAME) -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    tar_path = DIST_DIR / tar_name
    lock_path = DIST_DIR / f".{tar_name}.lock"
    with _exclusive_file_lock(lock_path):
        fd, tmp_name = tempfile.mkstemp(dir=DIST_DIR, prefix=f".{tar_name}.", suffix=".tmp.tar.gz")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with tarfile.open(tmp_path, "w:gz", compresslevel=9) as tf:
                for f in sorted(stage_dir.rglob("*")):
                    if f.is_symlink():
                        raise ValueError(f"Refusing to package symlink: {f}")
                    if not f.is_file():
                        continue
                    rel_posix = f.relative_to(stage_dir).as_posix()
                    arcname = f"{BUNDLE_TOP_DIR}/{rel_posix}"
                    data = _file_bytes_for_archive(f)
                    info = tarfile.TarInfo(name=arcname)
                    info.size = len(data)
                    info.mtime = int(f.stat().st_mtime)
                    info.mode = 0o755 if f.suffix.lower() == ".sh" else 0o644
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    tf.addfile(info, io.BytesIO(data))
            verify_archive(tmp_path)
            if sys.platform != "win32":
                os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, tar_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
    return tar_path


def find_iscc() -> str | None:
    found = shutil.which("iscc") or shutil.which("ISCC")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if not base:
            continue
        candidate = Path(base) / "Inno Setup 6" / "ISCC.exe"
        if candidate.is_file():
            return str(candidate)
        candidate_prog = Path(base) / "Programs" / "Inno Setup 6" / "ISCC.exe"
        if candidate_prog.is_file():
            return str(candidate_prog)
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


def main() -> int:
    if sys.platform == "win32":
        default_platform = "windows"
    elif sys.platform == "darwin":
        default_platform = "macos"
    else:
        default_platform = "linux"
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
    args = parser.parse_args()

    if args.verify_archive:
        archive_path = Path(args.verify_archive)
        try:
            count = verify_archive(archive_path)
        except ValueError as exc:
            print(f"ARCHIVE_FAIL {archive_path.name}: {exc}", file=sys.stderr)
            return 1
        print(f"ARCHIVE_OK {archive_path.name} files={count}")
        return 0

    version = read_app_version()
    print(f"Building Path of Assistant v{version} release package ({args.platform})...")

    if args.build_frontend:
        print("Building static frontend...")
        build_frontend()

    stage_dir, staged_files = stage_bundle()
    print(f"Staged {len(staged_files)} files into {stage_dir}")

    if args.platform in ("linux", "all"):
        tar_path = create_tar_gz(stage_dir, TAR_NAME)
        tar_mb = tar_path.stat().st_size / (1024 * 1024)
        print(f"Created {tar_path} ({tar_mb:.2f} MB)")

    if args.platform in ("macos", "all"):
        macos_tar_path = create_tar_gz(stage_dir, MACOS_TAR_NAME)
        macos_tar_mb = macos_tar_path.stat().st_size / (1024 * 1024)
        print(f"Created {macos_tar_path} ({macos_tar_mb:.2f} MB)")

    if args.platform in ("windows", "all"):
        zip_path = create_zip(stage_dir)
        zip_mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"Created {zip_path} ({zip_mb:.2f} MB)")

        iscc = find_iscc()
        if iscc:
            print(f"Compiling Inno Setup installer with {iscc}...")
            exe_path = compile_inno(iscc, version, stage_dir)
            exe_mb = exe_path.stat().st_size / (1024 * 1024)
            print(f"Created {exe_path} ({exe_mb:.2f} MB)")
        elif args.require_inno:
            print("ERROR: Inno Setup 6 (ISCC.exe) not found.", file=sys.stderr)
            return 1
        else:
            print("Note: Inno Setup (ISCC.exe) not installed locally; skipped PathOfAssistant-Setup.exe.")
            print("      Install Inno Setup 6 or run the GitHub Release workflow to build the .exe.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
