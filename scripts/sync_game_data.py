"""Manual data-only sync helper that imports strictly backend/data/*.json from upstream."""

from __future__ import annotations

import argparse
import errno
import functools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
DEFAULT_UPSTREAM_URL = "https://github.com/ariftahab/path-of-assistant.git"
ALLOWED_DATA_RE = re.compile(r"^backend/data/[A-Za-z0-9._-]+\.json$")
TMP_REF = "refs/remotes/poa-data-sync/source"
_LOCK_POLL_INTERVAL_S = 0.02


@dataclass(frozen=True, slots=True)
class SyncOptions:
    dry_run: bool = False
    allow_dirty: bool = False
    update_reference: bool = False


@dataclass(frozen=True, slots=True)
class _SyncLockBackend:
    try_acquire: Callable[[BinaryIO], None]
    release: Callable[[BinaryIO], None]
    transient_codes: tuple[int, ...] = ()


def _git_bin() -> str:
    found = shutil.which("git")
    if not found:
        raise RuntimeError("git executable not found on PATH.")
    return found


def _git(root: Path, args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_git_bin(), "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _git_batch_blobs(root: Path, candidates: list[str]) -> dict[str, bytes]:
    stdin_payload = "".join(f"{TMP_REF}:{rel}\n" for rel in candidates).encode("utf-8")
    proc = subprocess.run(
        [_git_bin(), "-C", str(root), "cat-file", "--batch"],
        input=stdin_payload,
        capture_output=True,
        check=True,
    )
    return _decode_cat_file_output(proc.stdout, candidates)


def _parse_cat_blob_len(header_line: bytes, rel: str) -> int:
    tokens = header_line.decode("utf-8", errors="replace").split()
    if len(tokens) < 3 or tokens[1] != "blob":
        raise RuntimeError(f"Unexpected git cat-file object header for {rel}: {tokens!r}")
    return int(tokens[2])


def _read_cat_blob(raw_stream: bytes, cursor: int, rel: str) -> tuple[bytes, int]:
    header_end = raw_stream.find(b"\n", cursor)
    if header_end < 0:
        raise RuntimeError(f"Truncated git cat-file header for {rel}")
    blob_len = _parse_cat_blob_len(raw_stream[cursor:header_end], rel)
    start = header_end + 1
    end = start + blob_len
    if end > len(raw_stream):
        raise RuntimeError(f"Truncated git cat-file payload for {rel}")
    return raw_stream[start:end], end + int(raw_stream[end : end + 1] == b"\n")


def _decode_cat_file_output(raw_stream: bytes, candidates: list[str]) -> dict[str, bytes]:
    blobs: dict[str, bytes] = {}
    cursor = 0
    for rel in candidates:
        blobs[rel], cursor = _read_cat_blob(raw_stream, cursor, rel)
    return blobs


def _is_protected_path(rel_path: str, root: Path = ROOT) -> bool:
    if _SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, _SCRIPTS_DIR)
    import _updater_policy

    mod = _updater_policy.load_updater_module(root, "_poa_sync_updater")
    fn = getattr(mod, "is_protected_path", None)
    if not callable(fn):
        raise TypeError(f"{root / 'backend' / 'app' / 'updater.py'} does not export is_protected_path")
    return bool(fn(rel_path))


def _is_valid_data_path(rel_path: str, root: Path = ROOT) -> bool:
    if ".." in rel_path or rel_path.startswith("/") or "\\" in rel_path:
        return False
    if ALLOWED_DATA_RE.match(rel_path) is None:
        return False
    return not _is_protected_path(rel_path, root)


def _safe_data_dest(root: Path, rel: str) -> Path:
    data_root = root / "backend" / "data"
    dest = root / rel
    cur = root
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            raise RuntimeError(f"Refusing symlink path component in backend/data: {rel!r} ({cur})")
    if not dest.resolve().is_relative_to(data_root.resolve()):
        raise RuntimeError(f"Refusing destination outside backend/data: {rel!r}")
    if dest.exists() and not dest.is_symlink() and dest.stat().st_nlink > 1:
        raise RuntimeError(f"Refusing hardlinked destination in backend/data: {rel!r} (st_nlink={dest.stat().st_nlink})")
    return dest


def _try_lock_step(
    acquire_fn: Callable[[], None],
    retry_errnos: tuple[int, ...],
) -> bool:
    try:
        acquire_fn()
        return True
    except OSError as exc:
        if retry_errnos and exc.errno not in retry_errnos:
            raise
        return False


def _wait_for_lock(
    acquire_fn: Callable[[], None],
    lock_path: Path,
    timeout_s: float,
    retry_errnos: tuple[int, ...],
) -> None:
    stop_at = time.monotonic() + max(0.0, timeout_s)
    while not _try_lock_step(acquire_fn, retry_errnos):
        if time.monotonic() >= stop_at:
            raise TimeoutError(f"Timed out waiting for lock: {lock_path}")
        time.sleep(_LOCK_POLL_INTERVAL_S)


@contextmanager
def _hold_backend_lock(
    backend: _SyncLockBackend,
    handle: BinaryIO,
    lock_path: Path,
    timeout_s: float,
) -> Generator[None]:
    _wait_for_lock(lambda: backend.try_acquire(handle), lock_path, timeout_s, backend.transient_codes)
    try:
        yield
    finally:
        backend.release(handle)


def _prime_single_byte_lockfile(handle: BinaryIO) -> None:
    fd = handle.fileno()
    if os.fstat(fd).st_size != 0:
        return
    try:
        os.write(fd, b"\0")
    except PermissionError as exc:
        if exc.errno not in (None, errno.EACCES):
            raise


@contextmanager
def _win32_file_lock(fh: BinaryIO, lock_path: Path, timeout_s: float) -> Generator[None]:
    if sys.platform != "win32":
        raise RuntimeError("win32 file lock requires Windows")
    try:
        import msvcrt
    except ImportError as exc:
        raise RuntimeError("win32 file lock requires Windows") from exc

    _prime_single_byte_lockfile(fh)
    backend = _SyncLockBackend(
        try_acquire=lambda h: (h.seek(0), msvcrt.locking(h.fileno(), msvcrt.LK_NBLCK, 1))[1],
        release=lambda h: (h.seek(0), msvcrt.locking(h.fileno(), msvcrt.LK_UNLCK, 1))[1],
    )
    with _hold_backend_lock(backend, fh, lock_path, timeout_s):
        yield


@contextmanager
def _posix_file_lock(fh: BinaryIO, lock_path: Path, timeout_s: float) -> Generator[None]:
    import fcntl

    backend = _SyncLockBackend(
        try_acquire=lambda h: fcntl.flock(h.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB),
        release=lambda h: fcntl.flock(h.fileno(), fcntl.LOCK_UN),
        transient_codes=(errno.EACCES, errno.EAGAIN),
    )
    with _hold_backend_lock(backend, fh, lock_path, timeout_s):
        yield


@contextmanager
def _exclusive_file_lock(lock_path: Path, timeout_s: float = 30.0) -> Generator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    strategy = _win32_file_lock if sys.platform == "win32" else _posix_file_lock
    with lock_path.open("a+b") as handle, strategy(handle, lock_path, timeout_s):
        yield


def _sync_lock_path(root: Path) -> Path:
    common_raw = _git(root, ["rev-parse", "--git-common-dir"]).stdout.strip()
    common_dir = Path(common_raw)
    if not common_dir.is_absolute():
        common_dir = (root / common_dir).resolve()
    return common_dir / "poa-sync-game-data.lock"


def _safe_data_dir_for_cleanup(root: Path) -> Path | None:
    backend_dir = root / "backend"
    data_dir = backend_dir / "data"
    if root.is_symlink() or backend_dir.is_symlink() or data_dir.is_symlink():
        return None
    if not backend_dir.is_dir() or not data_dir.is_dir():
        return None
    if not data_dir.resolve().is_relative_to(root.resolve()):
        return None
    return data_dir


def _unlink_stale_temp(candidate: Path) -> None:
    if not candidate.is_symlink() and candidate.is_file():
        candidate.unlink(missing_ok=True)


def _cleanup_stale_sync_temps(root: Path) -> None:
    data_dir = _safe_data_dir_for_cleanup(root)
    if data_dir is None:
        return
    list(map(_unlink_stale_temp, data_dir.glob(".poa_sync_*.tmp")))


def _atomic_write_data_file(root: Path, rel: str, src_bytes: bytes) -> Path:
    dest = _safe_data_dest(root, rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest = _safe_data_dest(root, rel)
    target_mode = stat.S_IMODE(dest.stat().st_mode) if (dest.exists() and not dest.is_symlink()) else 0o644
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".poa_sync_", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(src_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        if sys.platform != "win32":
            os.chmod(tmp_path, target_mode)
        os.replace(tmp_path, dest)
    except (OSError, ValueError, TypeError, KeyboardInterrupt, SystemExit):
        tmp_path.unlink(missing_ok=True)
        raise
    return dest


def _ensure_clean_tree(root: Path, allow_dirty: bool) -> None:
    if allow_dirty:
        return
    if _git(root, ["status", "--porcelain"]).stdout.strip():
        raise RuntimeError("Working tree is dirty; commit or stash changes before syncing game data.")


def _fetch_valid_candidates(root: Path) -> list[str]:
    ls_proc = _git(root, ["ls-tree", "-r", "--name-only", TMP_REF, "--", "backend/data"])
    candidates = sorted(line.strip() for line in ls_proc.stdout.splitlines() if line.strip().endswith(".json"))
    for rel in candidates:
        if not _is_valid_data_path(rel, root):
            raise RuntimeError(
                "Refusing unexpected or protected path in upstream backend/data "
                f"(checked against backend/app/updater.py:is_protected_path): {rel!r}"
            )
    if not candidates:
        raise RuntimeError("No backend/data/*.json files found in source ref.")
    mode_proc = _git(root, ["ls-tree", "-r", TMP_REF, "--", *candidates])
    for line in mode_proc.stdout.splitlines():
        if line.split(" ", 1)[0] != "100644":
            raise RuntimeError(f"Refusing non-regular file mode in upstream data tree: {line!r}")
    return candidates


def _read_dest_bytes(root: Path, rel: str) -> tuple[str, bytes | None]:
    dest = _safe_data_dest(root, rel)
    return rel, (dest.read_bytes() if dest.is_file() else None)


def _write_changed_pair(root: Path, item: tuple[str, bytes]) -> Path:
    return _atomic_write_data_file(root, item[0], item[1])


def _validate_upstream_json(rel: str, src_bytes: bytes) -> None:
    try:
        json.loads(src_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuntimeError(f"Invalid JSON in upstream {rel}: {exc}") from exc


def _sync_candidates(root: Path, candidates: list[str], *, dry_run: bool) -> tuple[list[str], list[str]]:
    upstream_blobs = _git_batch_blobs(root, candidates)
    for rel in candidates:
        _validate_upstream_json(rel, upstream_blobs[rel])
    existing = dict(map(functools.partial(_read_dest_bytes, root), candidates))
    changed: list[str] = []
    unchanged: list[str] = []
    writes: list[tuple[str, bytes]] = []
    for rel in candidates:
        src_bytes = upstream_blobs[rel]
        if existing.get(rel) == src_bytes:
            unchanged.append(rel)
            continue
        changed.append(rel)
        writes.append((rel, src_bytes))
    if not dry_run and writes:
        list(map(functools.partial(_write_changed_pair, root), writes))
    return changed, unchanged


def _verify_only_data_changed(root: Path) -> None:
    diff_names = [p for p in _git(root, ["diff", "--name-only", "-z", "--no-renames"]).stdout.split("\0") if p]
    untracked = [p for p in _git(root, ["ls-files", "--others", "--exclude-standard", "-z"]).stdout.split("\0") if p]
    bad = [rel for rel in sorted(set(diff_names + untracked)) if not _is_valid_data_path(rel, root)]
    if bad:
        raise RuntimeError(f"Unexpected non-data files modified: {bad}")


def _run_post_sync_checks(root: Path, opts: SyncOptions, changed: list[str]) -> None:
    if opts.dry_run:
        return
    _verify_only_data_changed(root)
    if opts.update_reference and changed:
        gen_script = root / "scripts" / "gen_reference.py"
        subprocess.run([sys.executable, str(gen_script), "--root", str(root), "--write"], check=True)


def sync_data(
    root: Path,
    *,
    upstream_url: str = DEFAULT_UPSTREAM_URL,
    source_ref: str = "main",
    options: SyncOptions | None = None,
) -> dict[str, object]:
    opts = options or SyncOptions()
    with _exclusive_file_lock(_sync_lock_path(root)):
        _cleanup_stale_sync_temps(root)
        _ensure_clean_tree(root, opts.allow_dirty)
        _git(root, ["fetch", "--no-tags", upstream_url, f"+{source_ref}:{TMP_REF}"])
        try:
            candidates = _fetch_valid_candidates(root)
            changed, unchanged = _sync_candidates(root, candidates, dry_run=opts.dry_run)
            _run_post_sync_checks(root, opts, changed)
            return {
                "dry_run": opts.dry_run,
                "source_ref": source_ref,
                "changed_files": changed,
                "unchanged_files": unchanged,
                "verified_json_count": len(candidates),
                "non_data_changes": [],
            }
        finally:
            _git(root, ["update-ref", "-d", TMP_REF], check=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--upstream-url", default=DEFAULT_UPSTREAM_URL)
    parser.add_argument("--source-ref", default="main")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--update-reference", action="store_true")
    args = parser.parse_args()

    opts = SyncOptions(
        dry_run=bool(args.dry_run),
        allow_dirty=bool(args.allow_dirty),
        update_reference=bool(args.update_reference),
    )
    try:
        summary = sync_data(
            args.root.resolve(),
            upstream_url=args.upstream_url,
            source_ref=args.source_ref,
            options=opts,
        )
    except (RuntimeError, TypeError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, **summary}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
