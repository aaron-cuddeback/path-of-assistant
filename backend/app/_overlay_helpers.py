"""Pure narrowing, JSON, port, geometry, and Win32-dispatch helpers for ``backend/overlay_app.py``."""

from __future__ import annotations

import ctypes
import json
import queue
import socket
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import TypeGuard

AnchorTuple = tuple[int, int, str]


def is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def is_obj_mapping(val: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(val, Mapping)


def is_obj_seq(val: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(val, (list, tuple))


def as_str_dict(val: object) -> dict[str, object] | None:
    if not is_obj_mapping(val):
        return None
    return {str(k): v for k, v in val.items()}


def _parse_int_str(raw: str, default: int) -> int:
    try:
        return int(raw)
    except ValueError:
        return default


def as_int(value: object, default: int = 0) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        return _parse_int_str(value, default)
    return default


def _parse_int_or_none(raw: int | float | str) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _parse_coord(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float, str)):
        return _parse_int_or_none(raw)
    return None


def _coords_pair(x_raw: object, y_raw: object) -> tuple[int, int] | None:
    x = _parse_coord(x_raw)
    y = _parse_coord(y_raw)
    if x is None or y is None:
        return None
    return (x, y)


def _valid_anchor_seq(pair: object, valid_sides: frozenset[str]) -> tuple[object, object, str] | None:
    if not is_obj_seq(pair) or len(pair) != 3:
        return None
    if pair[2] not in valid_sides:
        return None
    return (pair[0], pair[1], str(pair[2]))


def parse_anchor_payload(parsed: object, valid_sides: frozenset[str]) -> AnchorTuple | None:
    raw = as_str_dict(parsed)
    if raw is None:
        return None
    parts = _valid_anchor_seq(raw.get("anchor"), valid_sides)
    if parts is None:
        return None
    coords = _coords_pair(parts[0], parts[1])
    return None if coords is None else (coords[0], coords[1], parts[2])


def read_json_dict(path: Path) -> dict[str, object]:
    try:
        parsed = as_str_dict(json.loads(path.read_text(encoding="utf-8")))
        return parsed if parsed is not None else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def _is_hotkey_scalar(value: object) -> bool:
    return isinstance(value, (int, float, str)) and not isinstance(value, bool)


def parse_hotkey_ints(vk: object, mods: object) -> tuple[int, int]:
    if not _is_hotkey_scalar(vk) or not _is_hotkey_scalar(mods):
        raise ValueError("Unrecognised key.")
    try:
        return int(str(vk)), int(str(mods))
    except (TypeError, ValueError):
        raise ValueError("Unrecognised key.") from None


def decode_json_dict(raw: bytes) -> dict[str, object] | None:
    parsed: object = json.loads(raw.decode("utf-8"))
    return as_str_dict(parsed) if is_obj_dict(parsed) else None


def _read_saved_port(port_file: Path) -> int | None:
    try:
        saved = port_file.read_text(encoding="utf-8").strip()
        return int(saved) if saved.isdigit() else None
    except OSError:
        return None


def candidate_ports(port_file: Path) -> list[int]:
    saved = _read_saved_port(port_file)
    base = [saved] if saved is not None else []
    base.extend(p for p in range(8765, 8776) if p != saved)
    return base


def _try_bind_port(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def find_free_port() -> int:
    for port in range(8765, 8776):
        if _try_bind_port(port):
            return port
    return 8765


def record_server_port(port_file: Path, port: int) -> None:
    try:
        port_file.parent.mkdir(parents=True, exist_ok=True)
        port_file.write_text(str(port), encoding="utf-8")
    except OSError:
        return


def resolve_python_exe(python_exe: str, *, is_windows: bool) -> str:
    if is_windows and python_exe.lower().endswith("pythonw.exe"):
        candidate = Path(python_exe).with_name("python.exe")
        if candidate.is_file():
            return str(candidate)
    return python_exe


def compute_anchor_geometry(
    work: tuple[int, int, int, int],
    base: tuple[int, int],
    mode: str,
    scale: float = 1.0,
) -> tuple[int, int, int, int]:
    left, top, right, bottom = work
    base_w, base_h = base
    margin = int(round(12 * scale))
    avail_w = max(320, right - left)
    avail_h = max(200, bottom - top)
    w = min(int(round(base_w * scale)), avail_w - margin * 2)
    h = min(int(round(base_h * scale)), avail_h - margin * 2)
    if mode == "mini":
        return (left + (avail_w - w) // 2, top + int(round(8 * scale)), w, h)
    return (right - w - margin, top + margin, w, h)


def win32_call(lib: object, name: str, *args: object) -> object:
    return getattr(lib, name)(*args)


def _read_process_image(kernel32: object, wt_mod: ModuleType, handle: object) -> str:
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt_mod.DWORD(len(buf))
        if win32_call(kernel32, "QueryFullProcessImageNameW", handle, 0, buf, ctypes.byref(size)):
            return Path(str(buf.value)).name
        return ""
    finally:
        win32_call(kernel32, "CloseHandle", handle)


def query_process_exe(kernel32: object, wt_mod: ModuleType, pid_value: int, access: int) -> str:
    if not pid_value:
        return ""
    handle = win32_call(kernel32, "OpenProcess", access, False, pid_value)
    if not handle:
        return ""
    return _read_process_image(kernel32, wt_mod, handle)


def read_hglobal_text(kernel32: object, handle: object) -> str:
    ptr = win32_call(kernel32, "GlobalLock", handle)
    if not ptr:
        return ""
    try:
        return ctypes.wstring_at(ptr) if isinstance(ptr, int) else ""
    finally:
        win32_call(kernel32, "GlobalUnlock", handle)


def read_open_clipboard(user32: object, kernel32: object, fmt: int) -> str:
    try:
        handle = win32_call(user32, "GetClipboardData", fmt)
        return read_hglobal_text(kernel32, handle) if handle else ""
    finally:
        win32_call(user32, "CloseClipboard")


def drain_queue_latest(clip_queue: queue.Queue[str], initial: str) -> str:
    latest = initial
    while True:
        try:
            latest = clip_queue.get_nowait()
        except queue.Empty:
            return latest


def auto_hide_transition(*, is_poe_or_self: bool, hidden_by_focus: bool) -> str | None:
    if is_poe_or_self:
        return "show" if hidden_by_focus else None
    return None if hidden_by_focus else "hide"


def build_overlay_url(port: int, token: str) -> str:
    url = f"http://127.0.0.1:{port}/overlay?native=1"
    return f"{url}#token={token}" if token else url


def auth_headers(token: str, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    headers = dict(extra or {})
    if token:
        headers["X-POA-Token"] = token
    return headers


def last_win32_error() -> int:
    getter: object = getattr(ctypes, "get_last_error", None)
    return as_int(getter()) if callable(getter) else 0


def wait_for_backend(
    poll_fn: Callable[[], int | None],
    sleep_fn: Callable[[float], object],
    check_fn: Callable[[], object],
    port: int,
) -> bool:
    for _ in range(40):
        sleep_fn(0.35)
        if check_fn():
            return True
        if poll_fn() is not None:
            raise RuntimeError(f"Backend server exited early on port {port}.")
    raise RuntimeError("Timed out waiting for local FastAPI server to start.")


def opt_float_pref(prefs: Mapping[str, object], key: str) -> float | None:
    value = prefs.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def should_release_hotkey(registered: object, hotkey: object, *, want: bool) -> bool:
    if registered is None:
        return False
    return not want or registered != hotkey


def resolve_geometry_origin(
    anchor: AnchorTuple | None,
    size: tuple[int, int],
    default: tuple[int, int],
    work_at: Callable[[int, int], tuple[int, int, int, int] | None],
) -> tuple[int, int]:
    if anchor is None:
        return default
    saved = (anchor[0] - size[0], anchor[1]) if anchor[2] == "right" else (anchor[0], anchor[1])
    work = work_at(saved[0] + size[0] // 2, saved[1] + 8)
    if work is None:
        return default
    return (max(work[0], min(saved[0], work[2] - size[0])), max(work[1], min(saved[1], work[3] - size[1])))
