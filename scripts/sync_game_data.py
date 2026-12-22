"""Manual data-only sync helper that imports strictly backend/data/*.json from upstream."""

from __future__ import annotations

import argparse
import errno
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_UPSTREAM_URL = "https://github.com/ariftahab/path-of-assistant.git"
ALLOWED_DATA_RE = re.compile(r"^backend/data/[A-Za-z0-9._-]+\.json$")
TMP_REF = "refs/remotes/poa-data-sync/source"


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


def _git_bytes(root: Path, args: list[str]) -> bytes:
    proc = subprocess.run(
        [_git_bin(), "-C", str(root), *args],
        capture_output=True,
        check=True,
    )
    return proc.stdout


def _is_protected_path(rel_path: str, root: Path = ROOT) -> bool:
    backend_dir = root / "backend"
    updater_py = backend_dir / "app" / "updater.py"
    if not updater_py.is_file():
        raise RuntimeError(f"Missing updater policy module: {updater_py}")
    spec = importlib.util.spec_from_file_location("_poa_sync_updater", updater_py)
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
        return bool(fn(rel_path))
    finally:
        sys.dont_write_bytecode = saved_bytecode
        sys.path[:] = saved_path
        for k in list(sys.modules):
            if k == "app" or k.startswith("app."):
                del sys.modules[k]
        sys.modules.update(saved_mods)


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


def _sync_lock_path(root: Path) -> Path:
    common_raw = _git(root, ["rev-parse", "--git-common-dir"]).stdout.strip()
    common_dir = Path(common_raw)
    if not common_dir.is_absolute():
        common_dir = (root / common_dir).resolve()
    return common_dir / "poa-sync-game-data.lock"


def _cleanup_stale_sync_temps(root: Path) -> None:
    backend_dir = root / "backend"
    data_dir = backend_dir / "data"
    if root.is_symlink() or backend_dir.is_symlink() or data_dir.is_symlink():
        return
    if not backend_dir.is_dir() or not data_dir.is_dir():
        return
    if not data_dir.resolve().is_relative_to(root.resolve()):
        return
    for candidate in data_dir.glob(".poa_sync_*.tmp"):
        if not candidate.is_symlink() and candidate.is_file():
            candidate.unlink(missing_ok=True)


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
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return dest


def sync_data(
    root: Path,
    *,
    upstream_url: str,
    source_ref: str,
    dry_run: bool,
    allow_dirty: bool,
    update_reference: bool,
) -> dict[str, object]:
    lock_path = _sync_lock_path(root)
    with _exclusive_file_lock(lock_path):
        _cleanup_stale_sync_temps(root)
        if not allow_dirty:
            status = _git(root, ["status", "--porcelain"]).stdout.strip()
            if status:
                raise RuntimeError("Working tree is dirty; commit or stash changes before syncing game data.")

        _git(root, ["fetch", "--no-tags", upstream_url, f"+{source_ref}:{TMP_REF}"])
        try:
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

            # Reject symlinks inside backend/data so upstream cannot escape the data directory.
            mode_proc = _git(root, ["ls-tree", "-r", TMP_REF, "--", *candidates])
            for line in mode_proc.stdout.splitlines():
                mode = line.split(" ", 1)[0]
                if mode != "100644":
                    raise RuntimeError(f"Refusing non-regular file mode in upstream data tree: {line!r}")

            changed: list[str] = []
            unchanged: list[str] = []
            for rel in candidates:
                src_bytes = _git_bytes(root, ["show", f"{TMP_REF}:{rel}"])
                try:
                    json.loads(src_bytes.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    raise RuntimeError(f"Invalid JSON in upstream {rel}: {exc}") from exc

                dest = _safe_data_dest(root, rel)
                cur_bytes = dest.read_bytes() if dest.is_file() else None
                if cur_bytes == src_bytes:
                    unchanged.append(rel)
                else:
                    changed.append(rel)
                    if not dry_run:
                        _atomic_write_data_file(root, rel, src_bytes)

            non_data_changes: list[str] = []
            if not dry_run:
                diff_names = [
                    p for p in _git(root, ["diff", "--name-only", "-z", "--no-renames"]).stdout.split("\0") if p
                ]
                untracked = [
                    p for p in _git(root, ["ls-files", "--others", "--exclude-standard", "-z"]).stdout.split("\0") if p
                ]
                for rel in sorted(set(diff_names + untracked)):
                    if not _is_valid_data_path(rel, root):
                        non_data_changes.append(rel)
                if non_data_changes:
                    raise RuntimeError(f"Unexpected non-data files modified: {non_data_changes}")

                if update_reference and changed:
                    gen_script = root / "scripts" / "gen_reference.py"
                    subprocess.run([sys.executable, str(gen_script), "--root", str(root), "--write"], check=True)

            return {
                "dry_run": dry_run,
                "source_ref": source_ref,
                "changed_files": changed,
                "unchanged_files": unchanged,
                "verified_json_count": len(candidates),
                "non_data_changes": non_data_changes,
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

    try:
        summary = sync_data(
            args.root.resolve(),
            upstream_url=args.upstream_url,
            source_ref=args.source_ref,
            dry_run=bool(args.dry_run),
            allow_dirty=bool(args.allow_dirty),
            update_reference=bool(args.update_reference),
        )
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, **summary}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
