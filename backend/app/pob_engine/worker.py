"""Path of Building 2 calc worker (Windows & Linux/macOS via LuaJIT).

Runs in its own sandboxed process so a Lua error or hostile PoB2 XML/Lua cannot
access the network, parent secrets, or files outside the PoB2 install folder.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import json
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TypeGuard

HEADLESS_LUA = Path(__file__).resolve().parent / "headless.lua"
CAPABILITY_JAIL_LUA = Path(__file__).resolve().parent / "capability_jail.lua"
LUA_GLOBALSINDEX = -10002
# Passive respec: these take the whole request as their JSON argument
_TREE_FUNCTIONS = {"tree_state": "poa_tree_state", "try_tree": "poa_try_tree", "tree_apply": "poa_tree_apply"}

_POSIX_LUAJIT_PATHS = (
    "/usr/lib/x86_64-linux-gnu/libluajit-5.1.so.2",
    "/usr/lib/x86_64-linux-gnu/libluajit-5.1.so",
    "/usr/lib/aarch64-linux-gnu/libluajit-5.1.so.2",
    "/usr/lib/aarch64-linux-gnu/libluajit-5.1.so",
    "/usr/lib64/libluajit-5.1.so.2",
    "/usr/lib64/libluajit-5.1.so",
    "/usr/lib/libluajit-5.1.so.2",
    "/usr/lib/libluajit-5.1.so",
    "/usr/local/lib/libluajit-5.1.so.2",
    "/usr/local/lib/libluajit-5.1.so",
    "/opt/homebrew/lib/libluajit-5.1.dylib",
    "/usr/local/lib/libluajit-5.1.dylib",
)

_POSIX_LUAJIT_SONAMES = (
    "libluajit-5.1.so.2",
    "libluajit-5.1.so",
    "libluajit-5.1.dylib",
)

_LUA_CFUNC = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)


def _find_win32_luajit(install_dir: Path | None) -> str | None:
    if install_dir is None:
        return None
    dll = install_dir / "lua51.dll"
    return str(dll) if dll.is_file() else None


def _find_env_luajit() -> str | None:
    for env_name in ("POB2_LUAJIT_LIB", "POA_LUAJIT_LIB"):
        custom = os.environ.get(env_name, "").strip()
        if custom and Path(custom).is_file():
            return custom
    return None


def _find_system_luajit() -> str | None:
    for name in ("luajit-5.1", "luajit"):
        found = ctypes.util.find_library(name)
        if found:
            return found
    return next((cand for cand in _POSIX_LUAJIT_PATHS if Path(cand).is_file()), None)


def _try_load_first_cdll(candidates: tuple[str, ...] | list[str]) -> str | None:
    for candidate in candidates:
        try:
            ctypes.CDLL(candidate)
            return candidate
        except OSError:
            continue
    return None


def _find_macos_bundled_luajit(install_dir: Path | None) -> str | None:
    if sys.platform != "darwin" or install_dir is None:
        return None
    bundled = [str(p) for p in sorted((install_dir.parent.parent / "Frameworks").glob("libluajit-5.1*.dylib"))]
    return _try_load_first_cdll(bundled)


def find_luajit_library(install_dir: Path | None = None) -> str | None:
    """Locate the LuaJIT 5.1 shared library for the current platform."""
    if sys.platform == "win32":
        return _find_win32_luajit(install_dir)
    return (
        _find_env_luajit()
        or _find_system_luajit()
        or _try_load_first_cdll(_POSIX_LUAJIT_SONAMES)
        or _find_macos_bundled_luajit(install_dir)
    )


def _is_relative_subpath_syntax(rel: str) -> bool:
    if not rel or "\x00" in rel:
        return False
    norm = rel.replace("\\", "/")
    if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
        return False
    return ".." not in norm.split("/")


def _is_safe_relative_pob_path(root: Path, raw: bytes | None) -> bool:
    if not raw:
        return False
    try:
        rel = raw.decode("utf-8")
        if not _is_relative_subpath_syntax(rel):
            return False
        resolved = (root / rel.replace("\\", "/")).resolve(strict=False)
        return resolved == root or resolved.is_relative_to(root)
    except (OSError, ValueError, UnicodeDecodeError):
        return False


class LuaJit:
    def __init__(self, install_dir: Path, *, luajit_lib: str | None = None) -> None:
        self._callbacks: list[object] = []
        if sys.platform == "win32":
            os.add_dll_directory(str(install_dir))
            lib = ctypes.CDLL(str(install_dir / "lua51.dll"))
        else:
            lib_path = luajit_lib or find_luajit_library(install_dir)
            if not lib_path:
                raise RuntimeError(
                    "LuaJIT shared library (libluajit-5.1) was not found. "
                    "Install it (e.g. libluajit-5.1-2 / luajit) or set POB2_LUAJIT_LIB."
                )
            rtld_global = getattr(ctypes, "RTLD_GLOBAL", 0)
            lib = ctypes.CDLL(lib_path, mode=rtld_global)
        lib.luaL_newstate.restype = ctypes.c_void_p
        lib.luaL_openlibs.argtypes = [ctypes.c_void_p]
        lib.luaL_loadbuffer.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p]
        lib.lua_pcall.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_size_t)]
        lib.lua_tolstring.restype = ctypes.c_char_p
        lib.lua_settop.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.lua_getfield.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]
        lib.lua_setfield.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]
        lib.lua_pushlstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        lib.lua_pushboolean.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.lua_pushcclosure.argtypes = [ctypes.c_void_p, _LUA_CFUNC, ctypes.c_int]
        self.lib = lib
        self.state = lib.luaL_newstate()
        lib.luaL_openlibs(self.state)

    def _error(self) -> str:
        err = self.lib.lua_tolstring(self.state, -1, None)
        self.lib.lua_settop(self.state, 0)
        return err.decode("utf-8", errors="replace") if err else "unknown Lua error"

    def register_path_checker(self, install_dir: Path) -> None:
        """Expose _poa_check_path(rel) verifying realpath containment inside install_dir."""
        root = install_dir.resolve()

        def _check(state: ctypes.c_void_p) -> int:
            raw: bytes | None = self.lib.lua_tolstring(state, 1, None)
            allowed = _is_safe_relative_pob_path(root, raw)
            self.lib.lua_pushboolean(state, 1 if allowed else 0)
            return 1

        cb = _LUA_CFUNC(_check)
        self._callbacks.append(cb)
        self.lib.lua_pushcclosure(self.state, cb, 0)
        self.lib.lua_setfield(self.state, LUA_GLOBALSINDEX, b"_poa_check_path")

    def set_global_string(self, name: str, value: str) -> None:
        """Bind a UTF-8 string global directly via the Lua C API (never interpolated into code)."""
        data = value.encode("utf-8")
        self.lib.lua_pushlstring(self.state, data, len(data))
        self.lib.lua_setfield(self.state, LUA_GLOBALSINDEX, name.encode("ascii"))

    def run(self, code: str) -> None:
        data = code.encode("utf-8")
        if self.lib.luaL_loadbuffer(self.state, data, len(data), b"poa") != 0:
            raise RuntimeError(self._error())
        if self.lib.lua_pcall(self.state, 0, 0, 0) != 0:
            raise RuntimeError(self._error())

    def call(self, function: str, arg: str) -> str:
        self.lib.lua_getfield(self.state, LUA_GLOBALSINDEX, function.encode("ascii"))
        data = arg.encode("utf-8")
        self.lib.lua_pushlstring(self.state, data, len(data))
        if self.lib.lua_pcall(self.state, 1, 1, 0) != 0:
            raise RuntimeError(self._error())
        out = self.lib.lua_tolstring(self.state, -1, None)
        self.lib.lua_settop(self.state, 0)
        return out.decode("utf-8", errors="replace") if out else "{}"


def _ascii_path(path: Path) -> str | None:
    """LuaJIT opens files with the ANSI API, so hand it an ASCII (8.3 short) path or nothing."""
    text = str(path)
    if text.isascii():
        return text
    try:
        buf = ctypes.create_unicode_buffer(1024)
        windll = getattr(ctypes, "windll", None)
        if windll is not None and windll.kernel32.GetShortPathNameW(text, buf, len(buf)) and buf.value.isascii():
            return buf.value
    except (AttributeError, OSError):
        return None
    return None


def _user_path(explicit_dir: Path | None = None) -> str:
    """A throwaway scratch folder for PoB2's user files, so real Settings.xml is never touched."""
    folder = explicit_dir or (Path(tempfile.gettempdir()) / "path-of-assistant-pob2")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return ""
    if sys.platform != "win32":
        return str(folder).rstrip("/") + "/"
    ascii_folder = _ascii_path(folder)
    return (ascii_folder.replace("\\", "/") + "/") if ascii_folder else ""


def boot(install_dir: Path, *, luajit_lib: str | None = None, user_dir: Path | None = None) -> LuaJit:
    os.chdir(install_dir)
    lua = LuaJit(install_dir, luajit_lib=luajit_lib) if luajit_lib is not None else LuaJit(install_dir)
    if hasattr(lua, "register_path_checker"):
        lua.register_path_checker(install_dir)
    if sys.platform == "win32":
        cpath_prefix = "./?.dll;"
    else:
        cpath_prefix = "./?.so;/usr/local/lib/lua/5.1/?.so;/usr/lib/lua/5.1/?.so;"
    user_path_val = _user_path(user_dir)
    if hasattr(lua, "set_global_string"):
        lua.set_global_string("POA_USER_PATH", user_path_val)
    lua.run(
        'package.path = "lua/?.lua;lua/?/init.lua;runtime/lua/?.lua;runtime/lua/?/init.lua;'
        '../runtime/lua/?.lua;../runtime/lua/?/init.lua;" .. package.path\n'
        f'package.cpath = "{cpath_prefix}" .. package.cpath\n'
    )
    lua.run(HEADLESS_LUA.read_text(encoding="utf-8"))
    lua.run(CAPABILITY_JAIL_LUA.read_text(encoding="utf-8"))
    return lua


WORKER_RECOVERABLE_ERRORS = (
    ImportError,
    OSError,
    RuntimeError,
    ValueError,
    TypeError,
    AttributeError,
    LookupError,
    ctypes.ArgumentError,
)
_SIMPLE_LUA_OPS: dict[str, tuple[str, str | None]] = {
    "load": ("poa_load_build", "xml"),
    "compare": ("poa_compare", "item"),
    "audit": ("poa_audit", None),
    "gems": ("poa_gems", None),
    "skills": ("poa_skills", None),
    "without_barrage": ("poa_without_barrage", None),
    "item_mods": ("poa_item_mods", "item"),
}


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _reply(payload: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _parse_worker_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("install_dir")
    parser.add_argument("--luajit-lib", default=None)
    parser.add_argument("--user-dir", default=None)
    parser.add_argument("--linux-fs-sandbox", action="store_true")
    parser.add_argument("--windows-job-sandbox", action="store_true")
    parser.add_argument("--mask-dir", action="append", default=[])
    parser.add_argument("--allow-ro", action="append", default=[])
    parser.add_argument("--allow-rw", action="append", default=[])
    return parser.parse_args()


def _apply_linux_sandbox_if_needed(args: argparse.Namespace) -> None:
    if not (sys.platform.startswith("linux") and args.linux_fs_sandbox):
        return
    from app.security.pob_sandbox import apply_linux_fs_isolation

    mask_dirs = [Path(str(p)) for p in args.mask_dir]
    allow_ro = [Path(str(p)) for p in args.allow_ro]
    allow_rw = [Path(str(p)) for p in args.allow_rw]
    apply_linux_fs_isolation(mask_dirs, allow_ro, allow_rw)


def _boot_sandboxed_worker(args: argparse.Namespace) -> LuaJit:
    backend_root = str(Path(__file__).resolve().parents[2])
    if backend_root not in sys.path:
        sys.path.insert(0, backend_root)
    from app.security.pob_sandbox import verify_worker_sandbox_enforced

    _apply_linux_sandbox_if_needed(args)
    verify_worker_sandbox_enforced(
        linux_fs_isolated=bool(args.linux_fs_sandbox),
        windows_job_flag=bool(args.windows_job_sandbox),
    )
    user_dir = Path(str(args.user_dir)) if args.user_dir else None
    lib_arg = str(args.luajit_lib) if args.luajit_lib is not None else None
    return boot(Path(str(args.install_dir)), luajit_lib=lib_arg, user_dir=user_dir)


def _str_field(req: dict[str, object], key: str) -> str:
    val = req.get(key)
    return str(val) if val else ""


_STRUCTURED_LUA_OPS: dict[str, tuple[str, Callable[[dict[str, object]], object]]] = {
    "equip": ("poa_equip", lambda req: {"item": _str_field(req, "item"), "slot": _str_field(req, "slot")}),
    "try_mods": ("poa_try_mods", lambda req: {"slot": _str_field(req, "slot"), "variants": req.get("variants") or []}),
    "damage_skill": ("poa_damage_skill", lambda req: {"prefer": _str_field(req, "prefer")}),
    "try_supports": ("poa_try_supports", lambda req: {k: req.get(k) for k in ("group", "variants", "budget_ms")}),
    "support_conditions": ("poa_support_conditions", lambda req: {"group": req.get("group")}),
    "runes": ("poa_runes", lambda req: {k: req[k] for k in ("variants", "budget_ms") if k in req}),
    "trade_weights": ("poa_trade_weights", lambda req: req.get("params") or {}),
}


def _structured_op_call(op: str, req: dict[str, object]) -> tuple[str, str] | None:
    entry = _STRUCTURED_LUA_OPS.get(op)
    if entry is not None:
        lua_fn, build_payload = entry
        return lua_fn, json.dumps(build_payload(req))
    if op in _TREE_FUNCTIONS:
        return _TREE_FUNCTIONS[op], json.dumps({k: v for k, v in req.items() if k != "op"})
    return None


def _worker_op_call(req: dict[str, object]) -> tuple[str, str] | None:
    op = req.get("op")
    if not isinstance(op, str):
        return None
    structured = _structured_op_call(op, req)
    if structured is not None:
        return structured
    entry = _SIMPLE_LUA_OPS.get(op)
    if entry is None:
        return None
    lua_fn, arg_key = entry
    return lua_fn, (_str_field(req, arg_key) if arg_key is not None else "")


def _handle_worker_line(lua: LuaJit, line: str) -> None:
    try:
        parsed: object = json.loads(line)
        if not _is_obj_dict(parsed):
            raise TypeError("worker request must be a JSON object")
        req: dict[str, object] = {str(k): v for k, v in parsed.items()}
        call_spec = _worker_op_call(req)
        if call_spec is None:
            _reply({"ok": False, "error": f"unknown op: {req.get('op')}"})
            return
        lua_fn, arg = call_spec
        reply_obj: object = json.loads(lua.call(lua_fn, arg))
        if not _is_obj_dict(reply_obj):
            raise TypeError("worker Lua reply must be a JSON object")
        _reply({str(k): v for k, v in reply_obj.items()})
    except WORKER_RECOVERABLE_ERRORS as exc:
        _reply({"ok": False, "error": str(exc)[:500]})


def main() -> int:
    args = _parse_worker_args()
    try:
        lua = _boot_sandboxed_worker(args)
    except WORKER_RECOVERABLE_ERRORS as exc:
        _reply({"ok": False, "ready": False, "error": f"PoB2 failed to start: {exc}"})
        return 1
    _reply({"ok": True, "ready": True})

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if line:
            _handle_worker_line(lua, line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
