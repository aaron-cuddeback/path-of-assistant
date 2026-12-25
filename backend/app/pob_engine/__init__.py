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
from pathlib import Path
from typing import Any, TypeGuard

from app.pob_engine.worker import find_luajit_library
from app.security.pob_sandbox import (
    attach_windows_job_object,
    build_linux_fs_args,
    close_windows_job_object,
    sandbox_spawn_spec,
)

logger = logging.getLogger(__name__)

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
# After PoB2 fails to start (e.g. a PoB2 update changed its internals) stop retrying for a while,
# so every in-game Ctrl+C does not wait on a doomed boot.
FAILURE_BACKOFF_S = 600.0


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _as_dict_list(val: object) -> list[dict[str, object]] | None:
    if not _is_obj_list(val):
        return None
    out: list[dict[str, object]] = []
    for item in val:
        if not _is_obj_dict(item) or not all(isinstance(k, str) for k in item):
            return None
        out.append({str(k): v for k, v in item.items()})
    return out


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
    candidates = [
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
    return candidates


def find_pob2_install() -> Path | None:
    """Locate a Path of Building 2 install (Windows PoB2, Linux Rusty PoB / Flatpak / Wine, or custom)."""
    candidates: list[Path] = []
    for custom in (_configured_install_dir(), os.environ.get("POB2_INSTALL_DIR", "").strip()):
        if custom:
            candidates.append(Path(custom).expanduser())

    if sys.platform == "win32":
        for env_name, sub in (
            ("APPDATA", "Path of Building Community (PoE2)"),
            ("LOCALAPPDATA", "Programs/Path of Building Community (PoE2)"),
            ("PROGRAMDATA", "Path of Building Community (PoE2)"),
            ("PROGRAMFILES", "Path of Building Community (PoE2)"),
        ):
            base = os.environ.get(env_name)
            if base:
                candidates.append(Path(base) / sub)
    elif sys.platform.startswith("linux"):
        candidates.extend(_linux_pob2_candidates())
    elif sys.platform == "darwin":
        home = Path.home()
        candidates.extend([
            home / "Library" / "Application Support" / "RustyPathOfBuilding2",
            home / "Library" / "Application Support" / "Path of Building Community (PoE2)",
        ])

    for path in candidates:
        if _is_valid_pob2_dir(path):
            return path
        if sys.platform != "win32":
            src = path / "src"
            if _is_valid_pob2_dir(src):
                return src
    return None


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
    lines: list[str] = []
    for line in header.split("\n"):
        if line.strip() and not line.isascii() and ":" not in line:
            line = ascii_item_name(line) or "Item"
        lines.append(line)
    return "\n".join(lines) + sep + rest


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

    # -- process management -------------------------------------------------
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

    def _read_json(self, timeout: float) -> dict[str, object]:
        while True:
            try:
                line = self._lines.get(timeout=timeout)
            except queue.Empty as exc:
                raise PobEngineError("PoB2 worker timed out") from exc
            if line is None:
                tail = " | ".join(list(self._stderr_tail)[-3:])
                raise PobEngineError("PoB2 worker exited" + (f": {tail}" if tail else ""))
            line = line.strip()
            if line.startswith("{"):
                try:
                    decoded: object = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise PobEngineError(f"PoB2 worker emitted invalid JSON: {exc}") from exc
                if not _is_obj_dict(decoded) or not all(isinstance(k, str) for k in decoded):
                    raise PobEngineError("PoB2 worker emitted non-object JSON")
                return {str(k): v for k, v in decoded.items()}

    def _ensure_started(self) -> None:
        if self._proc and self._proc.poll() is None:
            return
        if self._proc is not None or self._job_handle is not None or self._user_dir is not None:
            self._kill()
        if time.monotonic() < self._disabled_until:
            raise PobEngineError(self.last_error or "PoB2 calc engine is paused after prior failure")
        install = find_pob2_install()
        if not install:
            raise PobEngineError("Path of Building 2 is not installed")
        line_queue: queue.Queue[str | None] = queue.Queue()
        stderr_tail: collections.deque[str] = collections.deque(maxlen=20)
        self._lines = line_queue
        self._loaded_key = None
        self._stderr_tail = stderr_tail
        proc: subprocess.Popen[str] | None = None
        job_handle: int | None = None
        try:
            install_resolved = install.resolve()
            lib_path = find_luajit_library(install_resolved)
            lib_resolved = str(Path(lib_path).resolve()) if lib_path else None
            user_dir = Path(tempfile.mkdtemp(prefix="poa_pob2_")).resolve()
            self._user_dir = user_dir
            worker_args = [str(WORKER), str(install_resolved), "--user-dir", str(user_dir)]
            if lib_resolved:
                worker_args.extend(["--luajit-lib", lib_resolved])
            if sys.platform.startswith("linux"):
                worker_args.extend(build_linux_fs_args(install_resolved, luajit_lib=lib_resolved, user_dir=user_dir))
            elif sys.platform == "win32":
                worker_args.append("--windows-job-sandbox")
            spec = sandbox_spawn_spec(sys.executable, worker_args)
            proc = subprocess.Popen(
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
            job_handle = attach_windows_job_object(proc)
            self._proc = proc
            self._job_handle = job_handle
            threading.Thread(target=self._reader, args=(proc, line_queue), daemon=True).start()
            threading.Thread(target=self._stderr_reader, args=(proc, stderr_tail), daemon=True).start()
            ready = self._read_json(BOOT_TIMEOUT_S)
        except BaseException as exc:
            self._cleanup_resources(proc, job_handle)
            if isinstance(exc, Exception):
                self._fail("engine", exc)
                self._back_off(exc)
            if isinstance(exc, PobEngineError):
                raise
            if isinstance(exc, Exception):
                raise PobEngineError(str(exc)) from exc
            raise
        if not ready.get("ready"):
            self._kill()
            self._back_off(ready.get("error"))
            raise PobEngineError(str(ready.get("error") or "PoB2 failed to start"))
        logger.info("PoB2 calc engine started (sandboxed) from %s", install)

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[str] | None) -> None:
        if proc is not None and proc.poll() is None:
            proc.kill()
            if hasattr(proc, "wait"):
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass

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

    def _request(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        assert self._proc and self._proc.stdin
        try:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
        except OSError as exc:  # the worker died since the last request
            raise PobEngineError(f"PoB2 worker exited: {exc}") from exc
        return self._read_json(timeout)

    # -- public API -----------------------------------------------------------
    def available(self) -> bool:
        if time.monotonic() < self._disabled_until:
            return False
        install = find_pob2_install()
        return install is not None and has_luajit_runtime(install)

    def paused_for_s(self) -> float:
        """Seconds left of the pause after repeated failures (0 when the engine is not paused)."""
        return max(0.0, self._disabled_until - time.monotonic())

    def unavailable_reason(self) -> dict[str, Any] | None:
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

    def _run_item_op(
        self, build_xml: str, payload: dict[str, Any], timeout: float, verb: str
    ) -> dict[str, Any] | None:
        """Load ``build_xml`` if it is not the loaded build, then send one item request.

        Shared by compare and equip so both have the same locking, retry and back-off: a request
        the worker answers with ``ok: false`` is an item problem (no back-off); a dead or silent
        worker is retried once and then pauses the engine.
        """
        key = hashlib.sha1(build_xml.encode("utf-8")).hexdigest()
        changes_build = payload.get("op") == "equip"
        with self._lock:
            if time.monotonic() < self._disabled_until:
                return None
            for attempt in range(2):
                try:
                    self._ensure_started()
                    if self._loaded_key != key:
                        loaded = self._request({"op": "load", "xml": build_xml}, LOAD_TIMEOUT_S)
                        if not loaded.get("ok"):
                            self._loaded_key = None
                            self._fail("build", loaded.get("error") or "PoB2 could not load the build")
                            logger.warning("PoB2 could not load build: %s", self.last_error)
                            return None
                        self._loaded_key = key
                    if changes_build:
                        # The worker's build is about to change: it is no longer ``key`` whatever happens
                        self._loaded_key = None
                    result = self._request(payload, timeout)
                    if result.get("ok"):
                        if changes_build:
                            new_xml = result.get("xml")
                            if not isinstance(new_xml, str) or not new_xml:
                                self._fail("item", "PoB2 returned no build after equipping the item")
                                return None
                            # The worker re-loaded the build from this exact XML before answering
                            self._loaded_key = hashlib.sha1(new_xml.encode("utf-8")).hexdigest()
                        self.last_error = self.last_error_kind = ""
                        return result
                    # The worker answered but could not equip the item: keep its reason
                    self._fail("item", result.get("error") or "PoB2 could not read this item")
                    logger.warning("PoB2 could not %s the item: %s", verb, self.last_error)
                    return None
                except PobEngineError as exc:
                    logger.warning("PoB2 calc engine error (attempt %d): %s", attempt + 1, exc)
                    self._kill()
                    if "not installed" in str(exc):
                        self._fail("not_installed", exc)
                        return None
                    self._fail("engine", exc)
                    if time.monotonic() < self._disabled_until:
                        return None
            self._back_off("PoB2 failed twice in a row")
            return None

    def compare_item(self, build_xml: str, item_text: str) -> dict[str, Any] | None:
        """Equip ``item_text`` in ``build_xml`` with PoB2 and return before/after stats per slot."""
        if not build_xml or not item_text or not self.available():
            return None
        payload = {"op": "compare", "item": pob_safe_item_text(item_text)}
        return self._run_item_op(build_xml, payload, COMPARE_TIMEOUT_S, "compare")

    def audit_items(self, build_xml: str) -> dict[str, Any] | None:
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
        results = (result or {}).get("results")
        if not _is_obj_list(results) or len(results) != len(variants):
            return None
        out: list[dict[str, object] | None] = []
        for item in results:
            if not item:
                out.append(None)
            elif _is_obj_dict(item) and all(isinstance(k, str) for k in item):
                out.append({str(k): v for k, v in item.items()})
            else:
                return None
        return out

    def equip_item(self, build_xml: str, item_text: str, slot: str) -> dict[str, Any] | None:
        """Put ``item_text`` into ``slot`` (a PoB2 slot name such as "Ring 2") of ``build_xml``.

        A non-ASCII item name is sent as its ASCII form (``ascii_item_name``): PoB2 would store
        '?' for every such byte. The caller keeps the player's own spelling for display.

        Returns ``{"ok", "item", "slot", "replaced", "dps_stat", "stats", "xml"}`` where ``xml`` is
        the updated build, or None with ``last_error`` set. Nothing is written to disk. Afterwards
        the worker holds the updated build under the hash of ``xml``, so the next call with any
        other XML (the old build, or another session's build) loads that XML first.
        """
        if not build_xml or not item_text or not slot or not self.available():
            return None
        return self._run_item_op(
            build_xml, {"op": "equip", "item": pob_safe_item_text(item_text), "slot": slot}, EQUIP_TIMEOUT_S, "equip"
        )

    def shutdown(self) -> None:
        with self._lock:
            self._kill()


pob_engine = PobEngine()
