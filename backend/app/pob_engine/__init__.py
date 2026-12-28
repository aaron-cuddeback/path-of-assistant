"""Exact item-swap stats from the user's own Path of Building 2 install.

``PobEngine`` keeps one ``worker.py`` process alive with PoB2 booted and the
current build loaded, so a Ctrl+C compare costs a few milliseconds. ``equip_item``
puts an item into a slot and returns the updated build XML (see headless.lua ``poa_equip``).
Supports Windows (PoB2's bundled ``lua51.dll``) and Linux/macOS (Rusty Path of Building,
Flatpak, Wine/Proton, or source installs using system ``libluajit-5.1``). When PoB2
or LuaJIT is not installed every call returns ``None`` and the overlay falls back
to its weapon-only comparison.
"""

from __future__ import annotations

import collections
import hashlib
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, TypeGuard

from app.pob_engine.worker import find_luajit_library
from app.security.pob_sandbox import (
    attach_windows_job_object,
    build_linux_fs_args,
    close_windows_job_object,
    sandbox_spawn_spec,
)

logger = logging.getLogger(__name__)


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _as_str_dict(val: object) -> dict[str, object] | None:
    if not _is_obj_dict(val) or not all(isinstance(k, str) for k in val):
        return None
    return {str(k): v for k, v in val.items()}


def _as_dict_list(val: object) -> list[dict[str, object]] | None:
    if not _is_obj_list(val):
        return None
    out: list[dict[str, object]] = []
    for item in val:
        parsed = _as_str_dict(item)
        if parsed is None:
            return None
        out.append(parsed)
    return out


@dataclass(frozen=True)
class _ItemOpSpec:
    build_xml: str
    key: str
    payload: dict[str, object]
    timeout: float
    verb: str


BACKEND_DIR = Path(__file__).resolve().parents[2]
WORKER = Path(__file__).resolve().parent / "worker.py"
BOOT_TIMEOUT_S = 60.0
LOAD_TIMEOUT_S = 30.0
COMPARE_TIMEOUT_S = 10.0
# An equip recalculates, saves and re-loads the build inside the worker
EQUIP_TIMEOUT_S = 30.0
# An audit runs one removal calculation per equipped item
AUDIT_TIMEOUT_S = 30.0
# Describes every gem of the game once
GEMS_TIMEOUT_S = 60.0
# One calculation per skill of the build
SKILLS_TIMEOUT_S = 30.0
# One calculation per variant
TRY_MODS_TIMEOUT_S = 60.0
# One calculation per mod the slot can have. The worker gives up by itself after the budget, so a slow
# PC costs this one answer and not the engine (a silent worker is killed and pauses the engine)
TRADE_WEIGHTS_BUDGET_S = 25.0
TRADE_WEIGHTS_TIMEOUT_S = 45.0
# Describes the passive tree around the build / recalculates one changed tree from scratch
TREE_TIMEOUT_S = 30.0
# After PoB2 fails to start (e.g. a PoB2 update changed its internals) stop retrying for a while,
# so every in-game Ctrl+C does not wait on a doomed boot.
FAILURE_BACKOFF_S = 600.0


def _configured_install_dir() -> str:
    try:
        from app.config import get_settings

        return (get_settings().pob2_install_dir or "").strip()
    except (ImportError, OSError, RuntimeError, AttributeError, TypeError, ValueError):
        return ""


def _is_valid_pob2_dir(path: Path) -> bool:
    if not ((path / "Launch.lua").is_file() and (path / "Modules").is_dir()):
        return False
    if sys.platform == "win32":
        return (path / "lua51.dll").is_file()
    return True


def _linux_pob2_candidates() -> list[Path]:
    home = Path.home()
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
    user = os.environ.get("USER") or home.name
    return [
        xdg_data / "RustyPathOfBuilding2",
        home / ".local" / "share" / "RustyPathOfBuilding2",
        home / ".var" / "app" / "community.pathofbuilding.PathOfBuilding" / "data" / "RustyPathOfBuilding2",
        home / ".var" / "app" / "community.pathofbuilding.PathOfBuilding" / "data" / "Path of Building Community (PoE2)",
        home / ".var" / "app" / "community.pathofbuilding.PathOfBuilding" / "data" / "Path of Building (PoE2)",
        xdg_data / "Path of Building Community (PoE2)",
        xdg_data / "Path of Building (PoE2)",
        home / ".wine" / "drive_c" / "users" / user / "AppData" / "Roaming" / "Path of Building Community (PoE2)",
        home / ".wine" / "drive_c" / "ProgramData" / "Path of Building Community (PoE2)",
    ]


def _windows_pob2_candidates() -> list[Path]:
    candidates: list[Path] = []
    for env_name, sub in (
        ("APPDATA", "Path of Building Community (PoE2)"),
        ("LOCALAPPDATA", "Programs/Path of Building Community (PoE2)"),
        ("PROGRAMDATA", "Path of Building Community (PoE2)"),
        ("PROGRAMFILES", "Path of Building Community (PoE2)"),
    ):
        base = os.environ.get(env_name)
        if base:
            candidates.append(Path(base) / sub)
    return candidates


def _macos_pob2_candidates() -> list[Path]:
    home = Path.home()
    return [
        home / "Library" / "Application Support" / "RustyPathOfBuilding2",
        home / "Library" / "Application Support" / "Path of Building Community (PoE2)",
        home / "Applications" / "Path of Building (PoE2).app",
        Path("/Applications/Path of Building (PoE2).app"),
    ]


def _platform_pob2_candidates() -> list[Path]:
    if sys.platform == "win32":
        return _windows_pob2_candidates()
    if sys.platform.startswith("linux"):
        return _linux_pob2_candidates()
    if sys.platform == "darwin":
        return _macos_pob2_candidates()
    return []


def _custom_pob2_candidates() -> list[Path]:
    candidates: list[Path] = []
    for custom in (_configured_install_dir(), os.environ.get("POB2_INSTALL_DIR", "").strip()):
        if custom:
            candidates.append(Path(custom).expanduser())
    return candidates


def _resolve_pob2_candidate(path: Path) -> Path | None:
    if path.suffix == ".app":
        path = path / "Contents" / "Resources"
    if _is_valid_pob2_dir(path):
        return path
    if sys.platform != "win32":
        src = path / "src"
        if _is_valid_pob2_dir(src):
            return src
    return None


def find_pob2_install() -> Path | None:
    """Locate a Path of Building 2 install (Windows PoB2, Linux Rusty PoB / Flatpak / Wine, macOS app, or custom)."""
    for path in _custom_pob2_candidates() + _platform_pob2_candidates():
        resolved = _resolve_pob2_candidate(path)
        if resolved is not None:
            return resolved
    return None


def installed_pob2_stamp() -> str:
    """Changes when PoB2 is updated or another install is used ("" without one)."""
    install = find_pob2_install()
    if install is None:
        return ""
    stamps: list[str] = []
    for name in ("manifest.xml", "changelog.txt", "Launch.lua"):  # not every port ships all of them
        try:
            stamps.append(str((install / name).stat().st_mtime_ns))
        except OSError:
            stamps.append("")
    return "|".join([str(install), *stamps])


def has_luajit_runtime(install_dir: Path | None = None) -> bool:
    """True when LuaJIT can be loaded for ``install_dir`` on this OS."""
    if sys.platform == "win32":
        return install_dir is not None
    return find_luajit_library(install_dir) is not None


_ASCII_FOLD = str.maketrans({
    "ı": "i", "İ": "I", "ß": "ss", "ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE",
    "đ": "d", "Đ": "D", "ł": "l", "Ł": "L", "þ": "th", "Þ": "Th", "ð": "d", "Ð": "D",
    "’": "'", "‘": "'",
})
_SECTION_SEP = "--------"


def ascii_item_name(name: str) -> str:
    """'Engerek Halkası' -> 'Engerek Halkasi': an item name PoB2 can hold.

    PoB2 replaces every byte above ASCII with '?' (``sanitiseText``), which turns a Turkish name
    into 'Engerek Halkas??' in the build XML. Letters are folded to their base letter; what has
    no ASCII form at all (another script) is dropped.
    """
    folded = unicodedata.normalize("NFKD", name.translate(_ASCII_FOLD))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch)).translate(_ASCII_FOLD)
    return " ".join(folded.encode("ascii", "ignore").decode("ascii").split())


def _fold_header_line(line: str) -> str:
    if not line.strip() or line.isascii() or ":" in line:
        return line
    return ascii_item_name(line) or "Item"


def pob_safe_item_text(item_text: str) -> str:
    """The item text with ASCII name lines in its header (see ``ascii_item_name``).

    Only the name / base type lines change: 'Label: value' lines and everything below the first
    separator are the English text PoB2 parses and stay as they are.
    """
    if not item_text or item_text.isascii():
        return item_text
    header, sep, rest = item_text.replace("\r\n", "\n").partition(_SECTION_SEP)
    if header.isascii():
        return item_text
    lines = [_fold_header_line(line) for line in header.split("\n")]
    return "\n".join(lines) + sep + rest


def _decode_worker_json(line: str) -> dict[str, object]:
    try:
        decoded: object = json.loads(line)
    except json.JSONDecodeError as exc:
        raise PobEngineError(f"PoB2 worker emitted invalid JSON: {exc}") from exc
    obj = _as_str_dict(decoded)
    if obj is None:
        raise PobEngineError("PoB2 worker emitted non-object JSON")
    return obj


def _build_worker_args(install_resolved: Path, lib_resolved: str | None, user_dir: Path) -> list[str]:
    worker_args = [str(WORKER), str(install_resolved), "--user-dir", str(user_dir)]
    if lib_resolved:
        worker_args.extend(["--luajit-lib", lib_resolved])
    if sys.platform.startswith("linux"):
        worker_args.extend(build_linux_fs_args(install_resolved, luajit_lib=lib_resolved, user_dir=user_dir))
    elif sys.platform == "win32":
        worker_args.append("--windows-job-sandbox")
    return worker_args


def _worker_python_executable() -> str:
    if sys.platform == "win32":
        base_exe: object = getattr(sys, "_base_executable", "")
        if isinstance(base_exe, str) and base_exe and Path(base_exe).is_file():
            return base_exe
    return sys.executable


def _spawn_worker(install: Path, user_dir: Path) -> subprocess.Popen[str]:
    install_resolved = install.resolve()
    lib_path = find_luajit_library(install_resolved)
    lib_resolved = str(Path(lib_path).resolve()) if lib_path else None
    worker_args = _build_worker_args(install_resolved, lib_resolved, user_dir)
    spec = sandbox_spawn_spec(_worker_python_executable(), worker_args)
    return subprocess.Popen(
        spec.cmd,
        cwd=str(BACKEND_DIR),
        env=spec.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=spec.creationflags,
        preexec_fn=spec.preexec_fn,
    )


def _normalize_try_mods_results(raw: object, expected_len: int) -> list[dict[str, object] | None] | None:
    if not _is_obj_list(raw) or len(raw) != expected_len:
        return None
    out: list[dict[str, object] | None] = []
    for item in raw:
        if not item:
            out.append(None)
            continue
        parsed = _as_str_dict(item)
        if parsed is None:
            return None
        out.append(parsed)
    return out


def _normalize_optional_dict_list(raw: object, expected_len: int) -> list[dict[str, object] | None] | None:
    if not _is_obj_list(raw) or len(raw) != expected_len:
        return None
    return [_as_str_dict(item) for item in raw]


class PobEngineError(RuntimeError):
    pass


class PobEngine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._job_handle: int | None = None
        self._user_dir: Path | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._loaded_key: str | None = None
        self._disabled_until = 0.0
        # Why the last compare_item() gave no result ("" after a success); shown on the overlay card
        self.last_error: str = ""
        self.last_error_kind: str = ""  # "", "not_installed", "build", "item" or "engine"
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=20)

    def _reader(self, proc: subprocess.Popen[str], line_queue: queue.Queue[str | None]) -> None:
        if proc.stdout is None:
            line_queue.put(None)
            return
        try:
            for line in proc.stdout:
                line_queue.put(line)
        finally:
            line_queue.put(None)

    def _stderr_reader(self, proc: subprocess.Popen[str], stderr_tail: collections.deque[str]) -> None:
        """Log what the worker (or PoB2's Lua) writes to stderr instead of throwing it away."""
        if proc.stderr is None:
            return
        for line in proc.stderr:
            line = line.rstrip()
            if line:
                stderr_tail.append(line)
                logger.info("PoB2 worker stderr: %s", line[:500])

    def _fail(self, kind: str, message: object) -> None:
        self.last_error_kind = kind
        self.last_error = str(message or "unknown error")[:500]

    def _read_line(self, timeout: float) -> str:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty as exc:
            raise PobEngineError("PoB2 worker timed out") from exc
        if line is None:
            tail = " | ".join(list(self._stderr_tail)[-3:])
            raise PobEngineError("PoB2 worker exited" + (f": {tail}" if tail else ""))
        return line.strip()

    def _read_json(self, timeout: float) -> dict[str, object]:
        while True:
            line = self._read_line(timeout)
            if line.startswith("{"):
                return _decode_worker_json(line)

    def _prepare_for_start(self) -> Path:
        if self._proc is not None or self._job_handle is not None or self._user_dir is not None:
            self._kill()
        if time.monotonic() < self._disabled_until:
            raise PobEngineError(self.last_error or "PoB2 calc engine is paused after prior failure")
        install = find_pob2_install()
        if not install:
            raise PobEngineError("Path of Building 2 is not installed")
        return install

    def _start_reader_threads(
        self,
        proc: subprocess.Popen[str],
        line_queue: queue.Queue[str | None],
        stderr_tail: collections.deque[str],
    ) -> None:
        threading.Thread(target=self._reader, args=(proc, line_queue), daemon=True).start()
        threading.Thread(target=self._stderr_reader, args=(proc, stderr_tail), daemon=True).start()

    def _record_boot_failure(self, exc: Exception) -> NoReturn:
        self._fail("engine", exc)
        self._back_off(exc)
        if isinstance(exc, PobEngineError):
            raise exc
        raise PobEngineError(str(exc)) from exc

    def _boot_worker(
        self,
        install: Path,
        line_queue: queue.Queue[str | None],
        stderr_tail: collections.deque[str],
    ) -> dict[str, object]:
        proc: subprocess.Popen[str] | None = None
        job_handle: int | None = None
        try:
            user_dir = Path(tempfile.mkdtemp(prefix="poa_pob2_")).resolve()
            self._user_dir = user_dir
            proc = _spawn_worker(install, user_dir)
            job_handle = attach_windows_job_object(proc)
            self._proc = proc
            self._job_handle = job_handle
            self._start_reader_threads(proc, line_queue, stderr_tail)
            return self._read_json(BOOT_TIMEOUT_S)
        except BaseException as exc:
            self._cleanup_resources(proc, job_handle)
            if isinstance(exc, Exception):
                self._record_boot_failure(exc)
            raise

    def _ensure_started(self) -> None:
        if self._proc and self._proc.poll() is None:
            return
        install = self._prepare_for_start()
        line_queue: queue.Queue[str | None] = queue.Queue()
        stderr_tail: collections.deque[str] = collections.deque(maxlen=20)
        self._lines = line_queue
        self._loaded_key = None
        self._stderr_tail = stderr_tail
        ready = self._boot_worker(install, line_queue, stderr_tail)
        if not ready.get("ready"):
            self._kill()
            self._back_off(ready.get("error"))
            raise PobEngineError(str(ready.get("error") or "PoB2 failed to start"))
        logger.info("PoB2 calc engine started (sandboxed) from %s", install)

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[str] | None) -> None:
        if proc is None or proc.poll() is not None:
            return
        proc.kill()
        if not hasattr(proc, "wait"):
            return
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired as exc:
            logger.debug("Timed out waiting for killed PoB2 worker to exit: %s", exc)

    def _cleanup_user_dir(self) -> None:
        if self._user_dir is not None:
            shutil.rmtree(self._user_dir, ignore_errors=True)
            self._user_dir = None

    def _cleanup_resources(self, proc: subprocess.Popen[str] | None, job_handle: int | None) -> None:
        self._proc = None
        self._job_handle = None
        self._loaded_key = None
        try:
            try:
                try:
                    self._terminate_proc(proc)
                except OSError as exc:
                    logger.warning("Failed to terminate PoB2 worker: %s", exc)
            finally:
                try:
                    close_windows_job_object(job_handle)
                except OSError as exc:
                    logger.warning("Failed to close PoB2 worker job handle: %s", exc)
        finally:
            self._cleanup_user_dir()

    def _kill(self) -> None:
        self._cleanup_resources(self._proc, self._job_handle)

    def _request(self, payload: dict[str, object], timeout: float) -> dict[str, object]:
        assert self._proc and self._proc.stdin
        try:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
        except OSError as exc:  # the worker died since the last request
            raise PobEngineError(f"PoB2 worker exited: {exc}") from exc
        return self._read_json(timeout)

    def available(self) -> bool:
        if time.monotonic() < self._disabled_until:
            return False
        install = find_pob2_install()
        return install is not None and has_luajit_runtime(install)

    def paused_for_s(self) -> float:
        """Seconds left of the pause after repeated failures (0 when the engine is not paused)."""
        return max(0.0, self._disabled_until - time.monotonic())

    def unavailable_reason(self) -> dict[str, object] | None:
        """Why ``available()`` is False: ``pob2_not_installed``, ``luajit_not_installed``, or ``engine_paused``."""
        paused = self.paused_for_s()
        if paused > 0:
            return {"code": "engine_paused", "retry_in_s": int(paused + 0.999), "error": self.last_error}
        install = find_pob2_install()
        if install is None:
            return {"code": "pob2_not_installed"}
        if not has_luajit_runtime(install):
            return {"code": "luajit_not_installed"}
        return None

    def _back_off(self, reason: object) -> None:
        self._disabled_until = time.monotonic() + FAILURE_BACKOFF_S
        logger.warning(
            "PoB2 calc engine disabled for %d min (overlay falls back to weapon DPS): %s",
            FAILURE_BACKOFF_S // 60, reason,
        )

    def warm_up(self) -> None:
        """Boot PoB2 in the background so the first Ctrl+C is instant."""
        def _go() -> None:
            with self._lock:
                try:
                    self._ensure_started()
                except (PobEngineError, OSError, RuntimeError, ValueError) as exc:
                    self._fail("engine", exc)
                    logger.warning("PoB2 calc engine unavailable: %s", exc)
        if self.available():
            threading.Thread(target=_go, daemon=True).start()

    def _ensure_build_loaded(self, build_xml: str, key: str) -> bool:
        if self._loaded_key == key:
            return True
        loaded = self._request({"op": "load", "xml": build_xml}, LOAD_TIMEOUT_S)
        if not loaded.get("ok"):
            self._loaded_key = None
            self._fail("build", loaded.get("error") or "PoB2 could not load the build")
            logger.warning("PoB2 could not load build: %s", self.last_error)
            return False
        self._loaded_key = key
        return True

    def _accept_item_result(
        self, result: dict[str, object], changes_build: bool, key: str, verb: str
    ) -> dict[str, object] | None:
        if not result.get("ok"):
            self._fail("item", result.get("error") or "PoB2 could not read this item")
            logger.warning("PoB2 could not %s the item: %s", verb, self.last_error)
            return None
        if changes_build and result.get("changed") is False:
            self._loaded_key = key
        elif changes_build:
            new_xml = result.get("xml")
            if not isinstance(new_xml, str) or not new_xml:
                self._fail("item", "PoB2 returned no build after changing it")
                return None
            # The worker re-loaded the build from this exact XML before answering
            self._loaded_key = hashlib.sha256(new_xml.encode("utf-8")).hexdigest()
        self.last_error = self.last_error_kind = ""
        return result

    def _execute_item_attempt(self, op: _ItemOpSpec) -> dict[str, object] | None:
        self._ensure_started()
        if not self._ensure_build_loaded(op.build_xml, op.key):
            return None
        op_name = op.payload.get("op")
        changes_build = op_name in ("equip", "damage_skill")
        changes_and_restores = op_name == "tree_apply"
        if changes_build or changes_and_restores:
            # The worker's build is about to change: it is no longer ``key`` whatever happens
            self._loaded_key = None
        result = self._request(op.payload, op.timeout)
        if changes_and_restores and result.get("restored"):
            self._loaded_key = op.key
        return self._accept_item_result(result, changes_build, op.key, op.verb)

    def _handle_item_op_error(self, attempt: int, exc: PobEngineError) -> bool:
        logger.warning("PoB2 calc engine error (attempt %d): %s", attempt + 1, exc)
        self._kill()
        if "not installed" in str(exc):
            self._fail("not_installed", exc)
            return True
        self._fail("engine", exc)
        return time.monotonic() < self._disabled_until

    def _run_item_op_locked(
        self, build_xml: str, payload: dict[str, object], timeout: float, verb: str
    ) -> dict[str, object] | None:
        if time.monotonic() < self._disabled_until:
            return None
        key = hashlib.sha256(build_xml.encode("utf-8")).hexdigest()
        op = _ItemOpSpec(build_xml=build_xml, key=key, payload=payload, timeout=timeout, verb=verb)
        for attempt in range(2):
            try:
                return self._execute_item_attempt(op)
            except PobEngineError as exc:
                if self._handle_item_op_error(attempt, exc):
                    return None
        self._back_off("PoB2 failed twice in a row")
        return None

    def _run_item_op(
        self, build_xml: str, payload: dict[str, object], timeout: float, verb: str
    ) -> dict[str, object] | None:
        """Load ``build_xml`` if it is not the loaded build, then send one item request.

        Shared by compare and equip so both have the same locking, retry and back-off: a request
        the worker answers with ``ok: false`` is an item problem (no back-off); a dead or silent
        worker is retried once and then pauses the engine.
        """
        with self._lock:
            return self._run_item_op_locked(build_xml, payload, timeout, verb)

    def compare_item(self, build_xml: str, item_text: str) -> dict[str, object] | None:
        """Equip ``item_text`` in ``build_xml`` with PoB2 and return before/after stats per slot."""
        if not build_xml or not item_text or not self.available():
            return None
        payload: dict[str, object] = {"op": "compare", "item": pob_safe_item_text(item_text)}
        return self._run_item_op(build_xml, payload, COMPARE_TIMEOUT_S, "compare")

    def audit_items(self, build_xml: str) -> dict[str, object] | None:
        """Stats of ``build_xml`` with each equipped item removed, plus the mods its base can roll."""
        if not build_xml or not self.available():
            return None
        return self._run_item_op(build_xml, {"op": "audit"}, AUDIT_TIMEOUT_S, "audit")

    def skill_details(self, build_xml: str) -> list[dict[str, object]] | None:
        """Every skill of ``build_xml``: its gems with their effect text, and PoB2's stats with it as main skill."""
        if not build_xml or not self.available():
            return None
        result = self._run_item_op(build_xml, {"op": "skills"}, SKILLS_TIMEOUT_S, "read the skills with")
        return _as_dict_list((result or {}).get("skills"))

    def try_supports(
        self, build_xml: str, group: int, variants: list[list[dict[str, object]]], budget_s: float
    ) -> dict[str, object] | None:
        """PoB2's stats of one skill with other supports in it; the loaded build stays as it is.

        ``group`` is the skill's number in ``skill_details``. A variant is a list of
        ``{"index": <place in the skill's gem list>, "gem": <gem id>}``. ``{"base", "results"}`` with one
        answer per variant; None for one PoB2 could not calculate or did not get to within ``budget_s``.
        """
        if not build_xml or not self.available():
            return None
        payload: dict[str, object] = {
            "op": "try_supports",
            "group": group,
            "variants": variants,
            "budget_ms": int(budget_s * 1000),
        }
        result = self._run_item_op(build_xml, payload, budget_s + SKILLS_TIMEOUT_S, "try supports with")
        if result is None:
            return None
        norm = _normalize_optional_dict_list(result.get("results"), len(variants))
        if norm is None:
            return None
        return {"base": result["base"], "results": norm}

    def support_conditions(self, build_xml: str, group: int) -> list[dict[str, object]] | None:
        """The supports of skill ``group`` that wait for a condition PoB2's Config has off (``poa_support_conditions``).

        ``[{"index", "conditions", "with", "without"}]``: the skill's stats with and without that support
        while its conditions are on.
        """
        if not build_xml or not self.available():
            return None
        result = self._run_item_op(
            build_xml, {"op": "support_conditions", "group": group}, SKILLS_TIMEOUT_S, "read the support conditions with"
        )
        return _as_dict_list((result or {}).get("supports"))

    def rune_slots(self, build_xml: str) -> dict[str, object] | None:
        """Equipped items with sockets, their runes and every rune that fits (``poa_runes``)."""
        if not build_xml or not self.available():
            return None
        return self._run_item_op(build_xml, {"op": "runes"}, SKILLS_TIMEOUT_S, "read the runes with")

    def try_runes(
        self, build_xml: str, variants: list[dict[str, list[str]]], budget_s: float
    ) -> dict[str, object] | None:
        """PoB2's stats with other runes, ``{slot: [rune per socket]}`` each; the loaded build stays as it is.

        ``{"base", "results"}`` with one answer per variant, None for one PoB2 could not calculate in time.
        """
        if not build_xml or not variants or not self.available():
            return None
        payload: dict[str, object] = {"op": "runes", "variants": variants, "budget_ms": int(budget_s * 1000)}
        result = self._run_item_op(build_xml, payload, budget_s + SKILLS_TIMEOUT_S, "try runes with")
        if result is None:
            return None
        norm = _normalize_optional_dict_list(result.get("results"), len(variants))
        if norm is None:
            return None
        return {"base": result["base"], "results": norm}

    def all_gems(self) -> list[dict[str, object]] | None:
        """Every skill and support gem PoB2 knows (see headless.lua ``poa_gems``). Needs no build."""
        if not self.available():
            return None
        with self._lock:
            if time.monotonic() < self._disabled_until:
                return None
            try:
                self._ensure_started()
                result = self._request({"op": "gems"}, GEMS_TIMEOUT_S)
            except PobEngineError as exc:
                logger.warning("PoB2 gem list unavailable: %s", exc)
                self._kill()
                return None
        return _as_dict_list(result.get("gems"))

    def item_mods(self, item_text: str) -> dict[str, object] | None:
        """The mods of a copied item and those its base can roll (``poa_item_mods``). Needs no build."""
        if not item_text or not self.available():
            return None
        with self._lock:
            if time.monotonic() < self._disabled_until:
                return None
            try:
                self._ensure_started()
                result = self._request({"op": "item_mods", "item": pob_safe_item_text(item_text)}, COMPARE_TIMEOUT_S)
            except PobEngineError as exc:
                logger.warning("PoB2 could not list the mods of the item: %s", exc)
                self._kill()
                return None
        return result if result.get("ok") else None

    def try_mods(self, build_xml: str, slot: str, variants: list[list[str]]) -> list[dict[str, object] | None] | None:
        """Stats of ``build_xml`` with the item in ``slot`` rebuilt from each list of explicit mod lines.

        The base, quality, runes and implicits stay. One answer per variant; None for a variant PoB2
        could not calculate.
        """
        if not build_xml or not variants or not self.available():
            return None
        result = self._run_item_op(
            build_xml, {"op": "try_mods", "slot": slot, "variants": variants}, TRY_MODS_TIMEOUT_S, "try mods on"
        )
        if result is None:
            return None
        return _normalize_try_mods_results(result.get("results"), len(variants))

    def trade_weights(
        self, build_xml: str, slot: str, stat_weights: list[dict[str, object]], max_level: int | None = None
    ) -> dict[str, object] | None:
        """PoB2's own weighted trade query for ``slot`` (see headless.lua ``poa_trade_weights``).

        ``{"query", "mods"}``, or ``{"unavailable": code}`` when PoB2 cannot weigh this slot; None when
        the engine gave no answer.
        """
        if not build_xml or not slot or not self.available():
            return None
        params: dict[str, object] = {
            "slot": slot, "stat_weights": stat_weights, "budget_ms": int(TRADE_WEIGHTS_BUDGET_S * 1000),
            **({"max_level": max_level} if max_level else {}),
        }
        return self._run_item_op(
            build_xml, {"op": "trade_weights", "params": params}, TRADE_WEIGHTS_TIMEOUT_S, "weigh mods for"
        )

    def tree_state(self, build_xml: str, depth: int) -> dict[str, object] | None:
        """The allocated passives of ``build_xml`` and those up to ``depth`` points away (``poa_tree_state``)."""
        if not build_xml or not self.available():
            return None
        return self._run_item_op(build_xml, {"op": "tree_state", "depth": depth}, TREE_TIMEOUT_S, "read the tree with")

    def try_tree(
        self, build_xml: str, variants: list[dict[str, object]], budget_s: float, weapon_set: int | None = None
    ) -> list[dict[str, object] | None] | None:
        """PoB2's stats of ``build_xml`` with each change of its passives; the loaded build stays as it is.

        A variant is ``{"add": [{"id", "mode", "attribute"}], "remove": [id]}``. One answer per variant;
        None for one PoB2 could not calculate or did not get to within ``budget_s``.
        """
        if not build_xml or not variants or not self.available():
            return None
        payload: dict[str, object] = {
            "op": "try_tree",
            "variants": variants,
            "budget_ms": int(budget_s * 1000),
            "weapon_set": weapon_set,
        }
        result = self._run_item_op(build_xml, payload, budget_s + TREE_TIMEOUT_S, "try passives with")
        if result is None:
            return None
        return _normalize_optional_dict_list(result.get("results"), len(variants))

    def apply_tree(
        self, build_xml: str, add: list[dict[str, object]], remove: list[int], other_sets: list[int]
    ) -> dict[str, object] | None:
        """``build_xml`` before and after a passive change, both calculated from scratch, and the changed XML.

        The worker loads the original build again before it answers (see headless.lua ``poa_tree_apply``).
        """
        if not build_xml or not self.available():
            return None
        payload: dict[str, object] = {"op": "tree_apply", "xml": build_xml, "add": add, "remove": remove, "other_sets": other_sets}
        return self._run_item_op(build_xml, payload, TREE_TIMEOUT_S, "apply passives with")

    def equip_item(self, build_xml: str, item_text: str, slot: str) -> dict[str, object] | None:
        """Put ``item_text`` into ``slot`` (a PoB2 slot name such as "Ring 2") of ``build_xml``.

        A non-ASCII item name is sent as its ASCII form (``ascii_item_name``): PoB2 would store
        '?' for every such byte. The caller keeps the player's own spelling for display.

        Returns ``{"ok", "item", "slot", "replaced", "dps_stat", "stats", "xml"}`` where ``xml`` is
        the updated build, or None with ``last_error`` set. Nothing is written to disk. Afterwards
        the worker holds the updated build under the hash of ``xml``, so the next call with any
        other XML (the old build, or another session's build) loads that XML first.
        """
        if not build_xml or not item_text or not slot:
            return None
        if not self.available():
            return None
        return self._run_item_op(
            build_xml, {"op": "equip", "item": pob_safe_item_text(item_text), "slot": slot}, EQUIP_TIMEOUT_S, "equip"
        )

    def pick_damage_skill(self, build_xml: str, prefer: str = "") -> dict[str, object] | None:
        """Select a skill that deals damage when ``build_xml``'s main skill deals none.

        That is ``prefer`` (the skill used before) when it deals damage, else the one with the most DPS.

        ``{"changed": False}`` when the main skill deals damage or no skill does, else also ``xml`` (the build
        with the new selection), ``skill``, ``selected`` (the skill chosen in PoB2) and ``dps``. None on failure.
        """
        if not build_xml or not self.available():
            return None
        return self._run_item_op(build_xml, {"op": "damage_skill", "prefer": prefer}, SKILLS_TIMEOUT_S, "choose a damage skill for")

    def dps_without_barrage(self, build_xml: str) -> dict[str, object] | None:
        """``{"dps_stat", "dps"}`` of ``build_xml`` with Barrage switched off; None when it has no active Barrage.

        PoB2 counts Barrage's repeats on every shot and ignores its cooldown, so its own DPS is an upper bound.
        """
        if 'skillId="BarragePlayer"' not in (build_xml or "") or not self.available():
            return None
        result = self._run_item_op(build_xml, {"op": "without_barrage"}, COMPARE_TIMEOUT_S, "calculate without Barrage for")
        return result if result and isinstance(result.get("dps"), (int, float)) else None

    def shutdown(self) -> None:
        with self._lock:
            self._kill()


pob_engine = PobEngine()
