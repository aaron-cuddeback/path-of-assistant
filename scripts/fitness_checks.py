from __future__ import annotations

import argparse
import ast
import functools
import hashlib
import importlib
import importlib.util
import json
import os
import re
import shlex
import sys
import time
from collections import Counter, deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import TypeGuard

_SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = _SCRIPT_DIR.parent
_EscapeCollector = Callable[..., Counter[str]]
__all__ = ["RULES", "RepoSnapshot", "_count_exec_call_sites", "main"]


def _is_escape_collector(obj: object) -> TypeGuard[_EscapeCollector]:
    return callable(obj)


def _load_collect_escapes() -> _EscapeCollector:
    path = Path(__file__).resolve().with_name("_escape_scan.py")
    existing = sys.modules.get("_poa_escape_scan")
    existing_file = getattr(existing, "__file__", None)
    if existing is not None and isinstance(existing_file, str) and Path(existing_file).resolve() == path:
        fn: object = getattr(existing, "collect_escapes", None)
        if _is_escape_collector(fn):
            return fn
    spec = importlib.util.spec_from_file_location("_poa_escape_scan", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules["_poa_escape_scan"] = mod
    fn = getattr(mod, "collect_escapes", None)
    if not _is_escape_collector(fn):
        raise RuntimeError(f"Missing callable collect_escapes in {path}")
    return fn


collect_escapes = _load_collect_escapes()

TCB_PYTHON_FILES: tuple[str, ...] = (
    "backend/app/ai/__init__.py",
    "backend/app/ai/mcp_chat.py",
    "backend/app/pob_engine/__init__.py",
    "backend/app/pob_engine/worker.py",
    "backend/app/security/__init__.py",
    "backend/app/security/env_scrub.py",
    "backend/app/security/http_guard.py",
    "backend/app/security/pob_sandbox.py",
    "backend/app/security/updater_guard.py",
    "installer/build_release.py",
    "scripts/fitness_checks.py",
)
TCB_ALL_FILES: tuple[str, ...] = (
    *TCB_PYTHON_FILES,
    "backend/app/pob_engine/capability_jail.lua",
)
EXEC_CALL_CEILINGS: dict[str, int] = {
    "backend/app/main.py": 1,
    "backend/app/pob_engine/__init__.py": 1,
    "backend/overlay_app.py": 1,
    "installer/build_release.py": 4,
}
SUBPROCESS_FUNCS = frozenset({"Popen", "run", "call", "check_call", "check_output", "getoutput", "getstatusoutput"})
ASYNCIO_SUBPROCESS_FUNCS = frozenset({"create_subprocess_exec", "create_subprocess_shell"})
OS_EXEC_FUNCS = frozenset(
    {
        "system",
        "popen",
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
        "posix_spawn",
        "posix_spawnp",
        "fork",
        "forkpty",
        "startfile",
    }
)
_OS_EXEC_NAME_RE = re.compile(r"\b(?:" + "|".join(sorted(OS_EXEC_FUNCS)) + r")\b")
PTY_EXEC_FUNCS = frozenset({"spawn"})
EXTRA_F03_FILES: tuple[str, ...] = (
    "backend/mcp_server.py",
    "backend/evals/run_eval.py",
)

BANNED_CLI_TOKENS: tuple[str, ...] = (
    "--dangerously-skip-permissions",
    "--yolo",
    "--force",
    "--allow-all-tools",
    "--allow-all-urls",
    "--dangerously-allow-all",
    "OPENCODE_PERMISSION",
)
DELETED_LEGACY_FILES: tuple[str, ...] = (
    "backend/app/tools/registry.py",
    "backend/app/tools/page_reader.py",
    "backend/app/tools/tavily_search.py",
)
BIDI_CHARS_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c]")
TEXT_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".mjs", ".lua", ".sh", ".ps1", ".yml", ".yaml", ".json", ".iss"})
SNAPSHOT_SUFFIXES = TEXT_SUFFIXES | frozenset({".jsx", ".txt"})
SKIP_DIRS = frozenset({".git", "node_modules", ".next", "out", ".venv", "__pycache__", ".quarantine", "dist"})
_WALK_SKIP_DIRS = SKIP_DIRS | frozenset({".pytest_cache", ".ruff_cache", ".hypothesis"})

_AST_CACHE: dict[tuple[str, str], ast.Module] = {}


def _is_regular_snapshot_file(path: Path) -> bool:
    return path.suffix.lower() in SNAPSHOT_SUFFIXES and not path.is_symlink() and path.is_file()


def _is_snapshot_candidate(rel: str, fname: str, path: Path) -> bool:
    if rel.startswith("backend/data/") and fname.endswith(".json"):
        return False
    return _is_regular_snapshot_file(path)


def _append_dir_snapshot_entries(
    root: Path,
    dp: Path,
    filenames: list[str],
    entries: list[tuple[str, Path]],
) -> None:
    for fname in sorted(filenames):
        p = dp / fname
        rel = p.relative_to(root).as_posix()
        if _is_snapshot_candidate(rel, fname, p):
            entries.append((rel, p))


def _list_snapshot_entries(root: Path) -> list[tuple[str, Path]]:
    entries: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _WALK_SKIP_DIRS)
        _append_dir_snapshot_entries(root, Path(dirpath), filenames, entries)
    return entries


def _read_snapshot_entry(item: tuple[str, Path]) -> tuple[str, bytes]:
    return item[0], item[1].read_bytes()


def _is_escape_scan_rel(rel: str, tcb_set: frozenset[str]) -> bool:
    if rel in tcb_set:
        return True
    if rel.startswith("backend/"):
        return rel.endswith(".py")
    return rel.startswith("frontend/src/") and rel.endswith((".ts", ".tsx"))


class RepoSnapshot:
    def __init__(self, root: Path, raw_files: dict[str, bytes]) -> None:
        self.root = root
        self.raw_files = raw_files
        self._texts: dict[str, str] = {}

    @classmethod
    def load(cls, root: Path) -> RepoSnapshot:
        return cls(root, dict(map(_read_snapshot_entry, _list_snapshot_entries(root))))

    def has_file(self, rel: str) -> bool:
        return rel in self.raw_files

    def text(self, rel: str) -> str:
        cached = self._texts.get(rel)
        if cached is not None:
            return cached
        raw = self.raw_files.get(rel)
        if raw is None:
            return ""
        decoded = raw.decode("utf-8", errors="ignore")
        self._texts[rel] = decoded
        return decoded

    def escape_texts(self, tcb_set: frozenset[str]) -> dict[str, str]:
        return {rel: self.text(rel) for rel in self.raw_files if _is_escape_scan_rel(rel, tcb_set)}

    def paths_under(self, prefix: str, suffixes: tuple[str, ...]) -> list[str]:
        return [rel for rel in sorted(self.raw_files) if rel.startswith(prefix) and rel.endswith(suffixes)]


_ACTIVE_SNAPSHOT: dict[Path, RepoSnapshot] = {}


def _get_snapshot(root: Path) -> RepoSnapshot:
    resolved = root.resolve()
    active = _ACTIVE_SNAPSHOT.get(resolved)
    return active if active is not None else RepoSnapshot.load(resolved)


def _is_obj_tuple(val: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(val, tuple)


def _is_obj_set(val: object) -> TypeGuard[set[object] | frozenset[object]]:
    return isinstance(val, (set, frozenset))


def _parse_py(text: str, filename: str) -> ast.Module:
    key = (filename, text)
    cached = _AST_CACHE.get(key)
    if cached is not None:
        return cached
    tree = ast.parse(text, filename=filename)
    _AST_CACHE[key] = tree
    return tree


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def _middleware_name_from_call(node: ast.AST) -> str | None:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return None
    if node.func.attr != "add_middleware" or not node.args:
        return None
    arg0 = node.args[0]
    return arg0.id if isinstance(arg0, ast.Name) else None


def _find_middleware_lines(guard_tree: ast.AST) -> tuple[int, int]:
    cors_line = -1
    local_line = -1
    for node in ast.walk(guard_tree):
        name = _middleware_name_from_call(node)
        if name == "CORSMiddleware":
            cors_line = getattr(node, "lineno", -1)
        elif name == "LocalhostSecurityMiddleware":
            local_line = getattr(node, "lineno", -1)
    return cors_line, local_line


def _is_api_route_call(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr not in ("get", "post", "put", "patch", "delete") or not node.args:
        return False
    arg0 = node.args[0]
    return isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and arg0.value.startswith("/api/")


def _count_api_routes(main_tree: ast.AST) -> int:
    return sum(1 for node in ast.walk(main_tree) if _is_api_route_call(node))


def _check_f01_middleware(guard_src: str, guard_label: str) -> str | None:
    cors_line, local_line = _find_middleware_lines(_parse_py(guard_src, guard_label))
    if cors_line == -1 or local_line == -1 or local_line < cors_line:
        return "LocalhostSecurityMiddleware must be registered after CORSMiddleware (outermost)"
    return None


def _check_f01_routes_auth(root: Path) -> str | None:
    snap = _get_snapshot(root)
    main_rel = "backend/app/main.py"
    guard_rel = "backend/app/security/http_guard.py"
    if not snap.has_file(main_rel) or not snap.has_file(guard_rel):
        return "missing backend/app/main.py or backend/app/security/http_guard.py"
    main_src = snap.text(main_rel)
    if "_same_site_request" in main_src:
        return "legacy _same_site_request still present in main.py"
    if "install_security_middleware(" not in main_src:
        return "main.py does not call install_security_middleware()"
    mw_err = _check_f01_middleware(snap.text(guard_rel), str(root / guard_rel))
    if mw_err:
        return mw_err
    route_count = _count_api_routes(_parse_py(main_src, str(root / main_rel)))
    if route_count < 10:
        return f"unexpectedly few /api/ routes found via AST: {route_count}"
    return None


def _check_f02_cors_strict(root: Path) -> str | None:
    if not (root / "backend" / "app").is_dir():
        return "missing backend/app"
    snap = _get_snapshot(root)
    for rel in snap.paths_under("backend/app/", (".py",)):
        src = snap.text(rel)
        if "allow_origin_regex" in src:
            return f"banned allow_origin_regex found in {rel}"
        if re.search(r"allow_credentials\s*=\s*True", src):
            return f"banned allow_credentials=True found in {rel}"
    return None


_DYNAMIC_IMPORT_PREFIXES = ("subprocess", "pty", "asyncio", "os", "posix", "nt")
_SUBPROC_PREFILTER_RE = re.compile(r"\b(?:subprocess|pty|create_subprocess_exec|create_subprocess_shell)\b")
_OS_MOD_HINT_RE = re.compile(r"\b(?:os|posix|nt)\b")
_OS_EXEC_PREFILTER_RE = re.compile(r"\b(?:" + "|".join(sorted(OS_EXEC_FUNCS)) + r")\b")
_ESCAPED_CALL_RE = re.compile(r"\\(?:x|u|U)")
_DYN_DISPATCH_RE = re.compile(r"\b(?:getattr|__getattribute__|__import__|import_module)\b")
_EXEC_IMPORT_HINT_RE = re.compile(r"\b(?:subprocess|pty|asyncio|os|posix|nt|importlib|__import__)\b")
_DYN_HINT_TOKENS = ("asyncio", "import_module", "__import__")


class _ExecAliases:
    def __init__(self) -> None:
        self.sub_mods: set[str] = set()
        self.sub_funcs: set[str] = set()
        self.os_mods: set[str] = set()
        self.os_funcs: set[str] = set()
        self.asyncio_mods: set[str] = set()
        self.asyncio_sub_mods: set[str] = set()
        self.asyncio_funcs: set[str] = set()
        self.pty_mods: set[str] = set()
        self.pty_funcs: set[str] = set()
        self.importlib_mods: set[str] = set()
        self.import_module_funcs: set[str] = set()

    def has_exec(self) -> bool:
        return any(
            (
                self.sub_mods,
                self.sub_funcs,
                self.os_mods,
                self.os_funcs,
                self.asyncio_mods,
                self.asyncio_sub_mods,
                self.asyncio_funcs,
                self.pty_mods,
                self.pty_funcs,
            )
        )

    def has_dyn_import(self, text: str) -> bool:
        return bool(self.importlib_mods or self.import_module_funcs or "__import__" in text)

    def prune_unused_os(self, text: str) -> None:
        if self.os_mods and not _os_aliases_may_exec(self.os_mods, text):
            self.os_mods.clear()


_OS_EXEC_ALT = "|".join(sorted(OS_EXEC_FUNCS))


def _os_aliases_may_exec(os_mods: set[str], text: str) -> bool:
    mods = "|".join(re.escape(m) for m in sorted(os_mods))
    pat = rf"\b(?:{mods})\b\s*(?:\.\s*(?:__getattribute__|{_OS_EXEC_ALT})\b|[,\)\]\}}])|=\s*(?:{mods})\b"
    return re.search(pat, text) is not None


_OS_FROM_OR_AS_RE = re.compile(r"\bfrom\s+(?:os|posix|nt)\s+import\b|\bimport\s+[^\n]*\b(?:os|posix|nt)\s+as\b")


def _may_use_os_exec(text: str) -> bool:
    if _OS_EXEC_PREFILTER_RE.search(text) is None:
        return False
    if _OS_FROM_OR_AS_RE.search(text) is not None or _DYN_DISPATCH_RE.search(text) is not None:
        return True
    return _os_aliases_may_exec({"os", "posix", "nt"}, text)


def _should_scan_exec_ast(text: str) -> bool:
    if _EXEC_IMPORT_HINT_RE.search(text) is None:
        return False
    if _SUBPROC_PREFILTER_RE.search(text) is not None:
        return True
    if _OS_MOD_HINT_RE.search(text) is not None and _may_use_os_exec(text):
        return True
    if _DYN_DISPATCH_RE.search(text) is None:
        return False
    return any(tok in text for tok in _DYN_HINT_TOKENS) or _ESCAPED_CALL_RE.search(text) is not None


def _mod_target_set(aliases: _ExecAliases, mod_name: str) -> set[str] | None:
    if mod_name == "subprocess":
        return aliases.sub_mods
    if mod_name in ("os", "posix", "nt"):
        return aliases.os_mods
    if mod_name == "asyncio":
        return aliases.asyncio_mods
    if mod_name == "pty":
        return aliases.pty_mods
    if mod_name == "importlib":
        return aliases.importlib_mods
    return None


def _record_exec_import(node: ast.Import, aliases: _ExecAliases) -> None:
    for alias in node.names:
        if alias.name == "asyncio.subprocess" and alias.asname:
            aliases.asyncio_sub_mods.add(alias.asname)
            continue
        mod_key = alias.name if alias.asname is not None else alias.name.split(".", 1)[0]
        target_set = _mod_target_set(aliases, mod_key)
        if target_set is not None:
            target_set.add(alias.asname or mod_key)


def _record_star_import(mod: str, aliases: _ExecAliases) -> None:
    if mod == "importlib":
        aliases.import_module_funcs.add("import_module")
        return
    table = (
        (("subprocess",), aliases.sub_funcs, SUBPROCESS_FUNCS),
        (("os", "posix", "nt"), aliases.os_funcs, OS_EXEC_FUNCS),
        (("asyncio", "asyncio.subprocess"), aliases.asyncio_funcs, ASYNCIO_SUBPROCESS_FUNCS),
        (("pty",), aliases.pty_funcs, PTY_EXEC_FUNCS),
    )
    for mods, dest, funcs in table:
        if mod in mods:
            dest.update(funcs)
            return


def _from_import_target_set(mod: str, orig: str, aliases: _ExecAliases) -> set[str] | None:
    if mod == "asyncio" and orig == "subprocess":
        return aliases.asyncio_sub_mods
    table = (
        (("subprocess",), SUBPROCESS_FUNCS, aliases.sub_funcs),
        (("os", "posix", "nt"), OS_EXEC_FUNCS, aliases.os_funcs),
        (("asyncio", "asyncio.subprocess"), ASYNCIO_SUBPROCESS_FUNCS, aliases.asyncio_funcs),
        (("pty",), PTY_EXEC_FUNCS, aliases.pty_funcs),
        (("importlib",), frozenset({"import_module"}), aliases.import_module_funcs),
    )
    for mods, allowed, dest in table:
        if mod in mods and orig in allowed:
            return dest
    return None


def _record_exec_import_from(node: ast.ImportFrom, aliases: _ExecAliases) -> None:
    mod = node.module or ""
    for alias in node.names:
        if alias.name == "*":
            _record_star_import(mod, aliases)
            continue
        dest = _from_import_target_set(mod, alias.name, aliases)
        if dest is not None:
            dest.add(alias.asname or alias.name)


def _collect_ast_exec_inputs(tree: ast.Module) -> tuple[_ExecAliases, list[ast.Call], list[ast.expr]]:
    aliases = _ExecAliases()
    calls: list[ast.Call] = []
    value_roots: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            _record_exec_import(node, aliases)
            continue
        if isinstance(node, ast.ImportFrom):
            _record_exec_import_from(node, aliases)
            continue
        if isinstance(node, ast.Call):
            calls.append(node)
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.Return)) and node.value is not None:
            value_roots.append(node.value)
    return aliases, calls, value_roots


def _is_asyncio_sub_expr(expr: ast.expr, aliases: _ExecAliases) -> bool:
    if isinstance(expr, ast.Name):
        return expr.id in aliases.asyncio_sub_mods
    return (
        isinstance(expr, ast.Attribute)
        and isinstance(expr.value, ast.Name)
        and expr.value.id in aliases.asyncio_mods
        and expr.attr == "subprocess"
    )


_ALL_EXEC_ATTRS = SUBPROCESS_FUNCS | OS_EXEC_FUNCS | ASYNCIO_SUBPROCESS_FUNCS | PTY_EXEC_FUNCS


def _exec_attr_ref_kind(expr: ast.Attribute, aliases: _ExecAliases) -> str | None:
    attr = expr.attr
    if attr not in _ALL_EXEC_ATTRS:
        return None
    if isinstance(expr.value, ast.Name):
        vid = expr.value.id
        for mod_set, func_set, prefix in (
            (aliases.sub_mods, SUBPROCESS_FUNCS, "subprocess"),
            (aliases.os_mods, OS_EXEC_FUNCS, "os"),
            (aliases.asyncio_mods, ASYNCIO_SUBPROCESS_FUNCS, "asyncio"),
            (aliases.asyncio_sub_mods, ASYNCIO_SUBPROCESS_FUNCS, "asyncio.subprocess"),
            (aliases.pty_mods, PTY_EXEC_FUNCS, "pty"),
        ):
            if vid in mod_set and attr in func_set:
                return f"{prefix}.{attr}"
    elif _is_asyncio_sub_expr(expr.value, aliases) and attr in ASYNCIO_SUBPROCESS_FUNCS:
        return f"asyncio.subprocess.{attr}"
    return None


def _exec_ref_kind(expr: ast.expr, aliases: _ExecAliases) -> str | None:
    if isinstance(expr, ast.Attribute):
        return _exec_attr_ref_kind(expr, aliases)
    if isinstance(expr, ast.Name):
        eid = expr.id
        if eid not in _ALL_EXEC_ATTRS:
            return None
        for func_set, prefix in (
            (aliases.sub_funcs, "from_subprocess"),
            (aliases.os_funcs, "from_os"),
            (aliases.asyncio_funcs, "from_asyncio"),
            (aliases.pty_funcs, "from_pty"),
        ):
            if eid in func_set:
                return f"{prefix}:{eid}"
    return None


def _getattr_target(expr: ast.expr, aliases: _ExecAliases) -> tuple[str, frozenset[str], bool] | None:
    if isinstance(expr, ast.Name):
        table = (
            (aliases.sub_mods, "subprocess", SUBPROCESS_FUNCS, True),
            (aliases.os_mods, "os", OS_EXEC_FUNCS, False),
            (aliases.asyncio_mods, "asyncio", ASYNCIO_SUBPROCESS_FUNCS, True),
            (aliases.asyncio_sub_mods, "asyncio.subprocess", ASYNCIO_SUBPROCESS_FUNCS, True),
            (aliases.pty_mods, "pty", PTY_EXEC_FUNCS, True),
        )
        for mod_set, label, func_set, allow_dyn in table:
            if expr.id in mod_set:
                return (label, func_set, allow_dyn)
    elif _is_asyncio_sub_expr(expr, aliases):
        return ("asyncio.subprocess", ASYNCIO_SUBPROCESS_FUNCS, True)
    return None


def _is_dynamic_importer(func: ast.expr, aliases: _ExecAliases) -> bool:
    if isinstance(func, ast.Name):
        return func.id == "__import__" or func.id in aliases.import_module_funcs
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id in aliases.importlib_mods
        and func.attr == "import_module"
    )


def _call_name_arg(call: ast.Call) -> ast.expr | None:
    if call.args:
        return call.args[0]
    for kw in call.keywords:
        if kw.arg == "name":
            return kw.value
    return None


def _dynamic_import_target(call: ast.Call, aliases: _ExecAliases) -> str | None:
    if not _is_dynamic_importer(call.func, aliases):
        return None
    target_expr = _call_name_arg(call)
    if isinstance(target_expr, ast.Constant) and isinstance(target_expr.value, str):
        val = target_expr.value
        if val in _DYNAMIC_IMPORT_PREFIXES or val.startswith(tuple(f"{p}." for p in _DYNAMIC_IMPORT_PREFIXES)):
            return val
    return None


def _record_exec_hit(
    expr: ast.expr,
    kind: str,
    seen: set[tuple[int, int]],
    hits: list[tuple[int, str]],
) -> None:
    key = (expr.lineno, expr.col_offset)
    if key not in seen:
        seen.add(key)
        hits.append((expr.lineno, kind))


def _collect_value_refs(
    expr: ast.expr,
    aliases: _ExecAliases,
    seen: set[tuple[int, int]],
    hits: list[tuple[int, str]],
) -> None:
    if isinstance(expr, ast.Constant):
        return
    kind = _exec_ref_kind(expr, aliases)
    if kind is not None:
        _record_exec_hit(expr, kind, seen, hits)
        return
    if isinstance(expr, (ast.Call, ast.Name)):
        return
    for child in ast.iter_child_nodes(expr):
        if isinstance(child, ast.expr):
            _collect_value_refs(child, aliases, seen, hits)


def _extract_getattr_pair(call: ast.Call) -> tuple[ast.expr, ast.expr] | None:
    if isinstance(call.func, ast.Name) and call.func.id == "getattr" and len(call.args) >= 2:
        return (call.args[0], call.args[1])
    if isinstance(call.func, ast.Attribute) and call.func.attr == "__getattribute__" and len(call.args) >= 1:
        return (call.func.value, call.args[0])
    return None


def _check_getattr_call(
    call: ast.Call,
    aliases: _ExecAliases,
    seen: set[tuple[int, int]],
    hits: list[tuple[int, str]],
) -> None:
    ga_pair = _extract_getattr_pair(call)
    if ga_pair is None:
        return
    tgt = _getattr_target(ga_pair[0], aliases)
    if tgt is None:
        return
    label, func_set, allow_dynamic = tgt
    attr_arg = ga_pair[1]
    if isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str):
        if attr_arg.value in func_set:
            _record_exec_hit(call, f"getattr:{label}.{attr_arg.value}", seen, hits)
    elif allow_dynamic:
        _record_exec_hit(call, f"getattr:{label}.<dynamic>", seen, hits)


def _scan_exec_call(
    call: ast.Call,
    aliases: _ExecAliases,
    flags: tuple[bool, bool],
    seen: set[tuple[int, int]],
    hits: list[tuple[int, str]],
) -> None:
    has_exec, has_dyn_import = flags
    if has_dyn_import:
        dyn_mod = _dynamic_import_target(call, aliases)
        if dyn_mod is not None:
            _record_exec_hit(call, f"dynamic_import:{dyn_mod}", seen, hits)
    if not has_exec:
        return
    kind = _exec_ref_kind(call.func, aliases)
    if kind is not None:
        _record_exec_hit(call.func, kind, seen, hits)
    _check_getattr_call(call, aliases, seen, hits)
    for arg in call.args:
        _collect_value_refs(arg, aliases, seen, hits)
    for kw in call.keywords:
        _collect_value_refs(kw.value, aliases, seen, hits)


def _gather_exec_hits(
    calls: list[ast.Call],
    value_roots: list[ast.expr],
    aliases: _ExecAliases,
    flags: tuple[bool, bool],
) -> list[tuple[int, str]]:
    seen: set[tuple[int, int]] = set()
    hits: list[tuple[int, str]] = []
    for call in calls:
        _scan_exec_call(call, aliases, flags, seen, hits)
    if flags[0]:
        for expr in value_roots:
            _collect_value_refs(expr, aliases, seen, hits)
    return sorted(hits)


_NONTOP_IMPORT_RE = re.compile(r"(?m)(?:^[ \t]+|;[ \t]*)(?:import|from)\b")


def _collect_top_aliases(tree: ast.Module) -> _ExecAliases:
    aliases = _ExecAliases()
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            _record_exec_import(stmt, aliases)
        elif isinstance(stmt, ast.ImportFrom):
            _record_exec_import_from(stmt, aliases)
    return aliases


def _top_imports_lack_exec(tree: ast.Module, text: str) -> bool:
    if _NONTOP_IMPORT_RE.search(text) is not None:
        return False
    aliases = _collect_top_aliases(tree)
    aliases.prune_unused_os(text)
    return not (aliases.has_exec() or aliases.has_dyn_import(text))


def _count_exec_call_sites_text(filename: str, text: str) -> list[tuple[int, str]]:
    if not _should_scan_exec_ast(text):
        return []
    tree = _parse_py(text, filename)
    if _top_imports_lack_exec(tree, text):
        return []
    aliases, calls, value_roots = _collect_ast_exec_inputs(tree)
    aliases.prune_unused_os(text)
    flags = (aliases.has_exec(), aliases.has_dyn_import(text))
    return _gather_exec_hits(calls, value_roots, aliases, flags) if any(flags) else []


def _count_exec_call_sites(py_path: Path, src: str | None = None) -> list[tuple[int, str]]:
    text = src if src is not None else _read(py_path)
    return _count_exec_call_sites_text(str(py_path), text)


def _scan_banned_tokens_in_file(src: str, rel: str) -> str | None:
    for tok in BANNED_CLI_TOKENS:
        if tok in src:
            return f"banned CLI token {tok!r} in {rel}"
    if "{**os.environ" in src:
        return f"raw os.environ spread found in {rel}"
    return None


def _is_forbidden_subprocess_node(node: ast.AST, restricted: str) -> str | None:
    if isinstance(node, ast.Import) and any(alias.name == "subprocess" for alias in node.names):
        return f"subprocess import forbidden in {restricted}"
    if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
        return f"subprocess import forbidden in {restricted}"
    if isinstance(node, ast.Attribute) and node.attr == "create_subprocess_exec":
        return f"create_subprocess_exec forbidden in {restricted}"
    return None


def _scan_restricted_subprocess(root: Path, restricted: str, src: str | None = None) -> str | None:
    if src is None:
        return None
    if "subprocess" not in src and "create_subprocess_exec" not in src:
        return None
    tree = _parse_py(src, str(root / restricted))
    for node in ast.walk(tree):
        err = _is_forbidden_subprocess_node(node, restricted)
        if err:
            return err
    return None


def _collect_f03_targets(snap: RepoSnapshot, app_sources: dict[str, str]) -> list[str]:
    targets: set[str] = (
        set(TCB_PYTHON_FILES) | set(EXEC_CALL_CEILINGS.keys()) | set(EXTRA_F03_FILES) | set(app_sources.keys())
    )
    for rel in snap.paths_under("backend/scripts/", (".py",)):
        if "/" not in rel[len("backend/scripts/") :]:
            targets.add(rel)
    return sorted(targets)


def _check_f03_exec_ceilings(
    root: Path,
    app_sources: dict[str, str],
    snap: RepoSnapshot | None = None,
) -> str | None:
    cur_snap = snap if snap is not None else _get_snapshot(root)
    for rel in _collect_f03_targets(cur_snap, app_sources):
        if not cur_snap.has_file(rel):
            continue
        src = app_sources[rel] if rel in app_sources else cur_snap.text(rel)
        hits = _count_exec_call_sites_text(str(root / rel), src)
        limit = EXEC_CALL_CEILINGS.get(rel, 0)
        if len(hits) > limit:
            summary = ", ".join(f"{line}:{kind}" for line, kind in hits)
            return f"exec call-site ceiling exceeded in {rel}: {len(hits)} > {limit} ({summary})"
    return None


def _check_f03_no_banned_cli_or_env(root: Path) -> str | None:
    if not (root / "backend" / "app").is_dir():
        return "missing backend/app"
    snap = _get_snapshot(root)
    app_sources: dict[str, str] = {}
    for rel in snap.paths_under("backend/app/", (".py",)):
        src = snap.text(rel)
        app_sources[rel] = src
        err = _scan_banned_tokens_in_file(src, rel)
        if err:
            return err
    for restricted in ("backend/app/agent.py", "backend/app/cli_models.py"):
        err = _scan_restricted_subprocess(root, restricted, app_sources.get(restricted))
        if err:
            return err
    return _check_f03_exec_ceilings(root, app_sources, snap)


def _check_updater_guards(snap: RepoSnapshot) -> str | None:
    updater_rel = "backend/app/updater.py"
    if not snap.has_file(updater_rel):
        return "missing backend/app/updater.py"
    if "def is_protected_path" not in snap.text(updater_rel):
        return "updater.py must continue exporting is_protected_path"
    for rel in (updater_rel, "backend/app/security/updater_guard.py"):
        if not snap.has_file(rel):
            continue
        c_src = snap.text(rel)
        for banned in ("httpx.", "zipfile.", "urllib.request"):
            if banned in c_src:
                return f"{rel} still contains remote/zip primitive {banned!r}"
    return None


def _check_f04_tcb_and_updater(root: Path) -> str | None:
    for rel in DELETED_LEGACY_FILES:
        if (root / rel).exists():
            return f"deleted legacy file still exists: {rel}"
    snap = _get_snapshot(root)
    for req_rel in ("backend/requirements.txt", "backend/requirements.lock.txt"):
        if snap.has_file(req_rel) and re.search(r"(?im)^anthropic(?:\b|==|>=|<=)", snap.text(req_rel)):
            return f"anthropic dependency still present in {req_rel}"
    return _check_updater_guards(snap)


def _check_f05_frontend_sse_and_fonts(root: Path) -> str | None:
    if not (root / "frontend" / "src").is_dir():
        return "missing frontend/src"
    snap = _get_snapshot(root)
    for rel in snap.paths_under("frontend/src/", (".ts", ".tsx", ".js", ".jsx")):
        src = snap.text(rel)
        if "new EventSource(" in src:
            return f"raw EventSource found in {rel}"
        if "next/font/google" in src:
            return f"online next/font/google import found in {rel}"
    return None


def _check_jail_lua(jail_src: str) -> str | None:
    if 'find("%.%.", 1, true)' in jail_src:
        return 'capability_jail.lua uses regex pattern "%.%." with plain=true'
    required = (
        'find("..", 1, true)',
        'package.path = ""',
        "package.loaders[2] = _jailed_lua_loader",
        "io.stdout = nil",
        "io.write = nil",
        "byte(1) == 27",
    )
    for req in required:
        if req not in jail_src:
            return f"capability_jail.lua missing required hardening clause: {req}"
    return None


def _check_sandbox_clauses(worker_src: str, sandbox_src: str, init_src: str) -> str | None:
    if "CAPABILITY_JAIL_LUA" not in worker_src:
        return "worker.py does not load CAPABILITY_JAIL_LUA"
    if "verify_worker_sandbox_enforced" not in worker_src:
        return "worker.py does not call verify_worker_sandbox_enforced"
    for req in ("--mount", "--map-root-user", "CREATE_SUSPENDED", "IsProcessInJob", "apply_linux_fs_isolation"):
        if req not in sandbox_src:
            return f"pob_sandbox.py missing required OS sandbox clause: {req}"
    if "pob_sandbox" not in init_src:
        return "pob_engine/__init__.py does not use pob_sandbox"
    return None


def _check_f06_pob_sandbox_and_jail(root: Path) -> str | None:
    snap = _get_snapshot(root)
    sandbox_rel = "backend/app/security/pob_sandbox.py"
    jail_rel = "backend/app/pob_engine/capability_jail.lua"
    worker_rel = "backend/app/pob_engine/worker.py"
    init_rel = "backend/app/pob_engine/__init__.py"
    for rel in (sandbox_rel, jail_rel, worker_rel, init_rel):
        if not snap.has_file(rel):
            return f"missing required sandbox file: {rel}"
    return _check_jail_lua(snap.text(jail_rel)) or _check_sandbox_clauses(
        snap.text(worker_rel),
        snap.text(sandbox_rel),
        snap.text(init_rel),
    )


def _has_bidi_bytes(raw: bytes) -> bool:
    if b"\xe2\x80" not in raw and b"\xe2\x81" not in raw and b"\xd8\x9c" not in raw:
        return False
    return bool(BIDI_CHARS_RE.search(raw.decode("utf-8", errors="ignore")))


def _check_f07_trojan_source_bidi(root: Path) -> str | None:
    snap = _get_snapshot(root)
    for rel in sorted(snap.raw_files):
        if Path(rel).suffix not in TEXT_SUFFIXES:
            continue
        if _has_bidi_bytes(snap.raw_files[rel]):
            return f"Trojan Source bidi control character found in {rel}"
    return None


_F08_REQUIRED_EXCLUSIONS = (
    ".quarantine/",
    ".agents/",
    ".claude/",
    "CLAUDE.md",
    "AGENTS.md",
    "backend/data/server_token",
    '"tests/"',
    '"backend/tests/"',
    '"scripts/"',
    '"policy/"',
)
_F08_MUST_EXCLUDE = (
    ".quarantine/agent-configs/CLAUDE.md",
    ".agents/skills/verify-path-of-assistant/SKILL.md",
    ".claude/skills/poe2-oracle/SKILL.md",
    "CLAUDE.md",
    "AGENTS.md",
    "backend/data/server_token",
    "backend/data/app_settings.json",
    "backend/.env",
    "tests/security/test_exploits.py",
    "backend/tests/test_pob_sandbox.py",
    "scripts/fitness_checks.py",
    "policy/diagnostic-baseline.json",
    "backend/pyproject.toml",
    ".gitattributes",
)
_F08_BANNED_SETUP_PATHS = (
    ".quarantine",
    ".agents/",
    ".claude/",
    "CLAUDE.md",
    "AGENTS.md",
)


def _check_one_setup_script(rel: str, text: str) -> str | None:
    if "ariftahab/path-of-assistant" in text:
        return (
            f"{rel} references upstream 'ariftahab/path-of-assistant' "
            "(use fork slug 'aaron-cuddeback/path-of-assistant')"
        )
    for banned in _F08_BANNED_SETUP_PATHS:
        if banned in text:
            return f"{rel} leaks quarantined/agent-config path {banned!r} (remove non-shipped path from setup script)"
    return None


def _check_f08_setup_scripts(snap: RepoSnapshot) -> str | None:
    for rel in ("installer/setup.sh", "installer/setup.ps1"):
        if snap.has_file(rel):
            err = _check_one_setup_script(rel, snap.text(rel))
            if err:
                return err
    return None


def _check_f08_workflow_calls(snap: RepoSnapshot) -> str | None:
    for wf_rel in (".github/workflows/ci.yml", ".github/workflows/release.yml"):
        if not snap.has_file(wf_rel):
            continue
        wf_text = snap.text(wf_rel)
        if "build_release.py --verify-archive" not in wf_text:
            return f"{wf_rel} must verify release bundles with 'python installer/build_release.py --verify-archive'"
        if "zipfile.ZipFile(" in wf_text:
            return f"{wf_rel} contains inline zipfile.ZipFile check; use 'python installer/build_release.py --verify-archive'"
        if 'test ! -e "$TMP_CHECK/PathOfAssistant/.quarantine"' in wf_text:
            return f"{wf_rel} contains inline tar exclusion checks; use 'python installer/build_release.py --verify-archive'"
    return None


@contextmanager
def _isolated_backend_import(backend_dir: Path) -> Generator[None]:
    saved_path = list(sys.path)
    saved_mods = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "app" or k.startswith("app.")}
    try:
        sys.path.insert(0, str(backend_dir))
        yield
    finally:
        sys.path[:] = saved_path
        for k in list(sys.modules):
            if k == "app" or k.startswith("app."):
                del sys.modules[k]
        sys.modules.update(saved_mods)


def _is_allowed_release_path(
    rel: str,
    allow_prefixes: tuple[object, ...],
    allow_exact: set[object] | frozenset[object],
) -> bool:
    if rel in allow_exact:
        return True
    return any(rel.startswith(p) for p in allow_prefixes if isinstance(p, str))


def _check_release_path_allowlist(
    mod: ModuleType,
    allow_prefixes: tuple[object, ...],
    allow_exact: set[object] | frozenset[object],
) -> str | None:
    fn = mod._should_include_tracked
    for sample in _F08_MUST_EXCLUDE:
        if fn(sample):
            return f"_should_include_tracked allowed excluded path {sample!r}"
    for rel in mod._list_repo_files():
        if fn(rel) and not _is_allowed_release_path(rel, allow_prefixes, allow_exact):
            return f"_should_include_tracked allowed non-allowlisted path {rel!r}"
    return None


def _validate_build_release_mod(mod: ModuleType) -> str | None:
    allow_prefixes: object = getattr(mod, "ALLOWED_RELEASE_PREFIXES", None)
    allow_exact: object = getattr(mod, "ALLOWED_RELEASE_EXACT", None)
    verify_fn: object = getattr(mod, "verify_archive", None)
    if not _is_obj_tuple(allow_prefixes) or not _is_obj_set(allow_exact):
        return "installer/build_release.py must define ALLOWED_RELEASE_PREFIXES and ALLOWED_RELEASE_EXACT"
    if not all(isinstance(p, str) for p in allow_prefixes):
        return "installer/build_release.py ALLOWED_RELEASE_PREFIXES entries must be strings"
    if not callable(verify_fn):
        return "installer/build_release.py must define verify_archive()"
    return _check_release_path_allowlist(mod, allow_prefixes, allow_exact)


def _check_f08_release_exclusions(root: Path) -> str | None:
    snap = _get_snapshot(root)
    build_rel = "installer/build_release.py"
    if not snap.has_file(build_rel):
        return "missing installer/build_release.py"
    src = snap.text(build_rel)
    for req in _F08_REQUIRED_EXCLUSIONS:
        if req not in src:
            return f"installer/build_release.py missing exclusion entry {req!r}"
    pre_err = _check_f08_workflow_calls(snap) or _check_f08_setup_scripts(snap)
    if pre_err:
        return pre_err
    build_py = root / build_rel
    spec = importlib.util.spec_from_file_location("_poa_build_release_check", build_py)
    if spec is None or spec.loader is None:
        return "could not load installer/build_release.py"
    with _isolated_backend_import(root / "backend"):
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return _validate_build_release_mod(mod)


def _resolve_f09_from_mod(pkg_parts: list[str], node: ast.ImportFrom) -> str:
    resolved_mod = node.module or ""
    if node.level == 0:
        return resolved_mod
    trim = node.level - 1
    base_parts = pkg_parts[: len(pkg_parts) - trim] if trim <= len(pkg_parts) else []
    return ".".join(base_parts + ([resolved_mod] if resolved_mod else []))


def _f09_import_from_targets(pkg_parts: list[str], node: ast.ImportFrom) -> list[str]:
    resolved_mod = _resolve_f09_from_mod(pkg_parts, node)
    if not resolved_mod:
        return []
    targets = [resolved_mod]
    targets.extend(f"{resolved_mod}.{al.name}" for al in node.names if al.name != "*")
    return targets


def _f09_record_target(tgt: str, pkg: str, mod_name: str, deps: set[str]) -> str | None:
    if pkg == "security" and tgt in ("app.main", "app.agent"):
        return f"{mod_name} must not import {tgt}"
    if tgt.startswith(("app.security.", "app.ai.")):
        deps.add(tgt)
    return None


def _collect_f09_file_deps(src: str, filename: str, pkg: str, mod_name: str) -> tuple[set[str], str | None]:
    is_init = filename.endswith("/__init__.py") or filename.endswith("\\__init__.py")
    pkg_parts = mod_name.split(".") if is_init else mod_name.split(".")[:-1]
    deps: set[str] = set()
    for node in ast.walk(_parse_py(src, filename)):
        targets = (
            _f09_import_from_targets(pkg_parts, node)
            if isinstance(node, ast.ImportFrom)
            else [al.name for al in node.names]
            if isinstance(node, ast.Import)
            else ()
        )
        for tgt in targets:
            err = _f09_record_target(tgt, pkg, mod_name, deps)
            if err:
                return deps, err
    return deps, None


def _dfs_f09(u: str, nodes: dict[str, set[str]], state: dict[str, int]) -> str | None:
    state[u] = 1
    for v in nodes.get(u, ()):
        if v not in nodes:
            continue
        if state.get(v) == 1:
            return f"circular import cycle involving {u} -> {v}"
        if state.get(v, 0) == 0:
            err = _dfs_f09(v, nodes, state)
            if err:
                return err
    state[u] = 2
    return None


def _collect_pkg_f09_deps(root: Path, snap: RepoSnapshot, pkg: str, nodes: dict[str, set[str]]) -> str | None:
    prefix = f"backend/app/{pkg}/"
    for rel in snap.paths_under(prefix, (".py",)):
        tail = rel[len(prefix) :]
        if "/" in tail:
            continue
        stem = tail[:-3]
        mod_name = f"app.{pkg}" if stem == "__init__" else f"app.{pkg}.{stem}"
        deps, err = _collect_f09_file_deps(snap.text(rel), str(root / rel), pkg, mod_name)
        if err:
            return err
        nodes[mod_name] = deps
    return None


def _check_f09_acyclic_security_ai(root: Path) -> str | None:
    snap = _get_snapshot(root)
    nodes: dict[str, set[str]] = {}
    for pkg in ("security", "ai"):
        err = _collect_pkg_f09_deps(root, snap, pkg, nodes)
        if err:
            return err
    state: dict[str, int] = {}
    for n in sorted(nodes):
        if state.get(n, 0) == 0:
            err = _dfs_f09(n, nodes, state)
            if err:
                return err
    return None


def _check_one_escape_ceiling(
    key: str,
    val: int,
    baseline: dict[str, object],
    tcb_set: frozenset[str],
) -> str | None:
    parts = key.split("|", 2)
    if len(parts) == 3 and parts[1] in tcb_set:
        return f"TCB zero-debt escape violated: {key} {val} > 0" if val > 0 else None
    prev = baseline.get(key, 0)
    limit = prev if isinstance(prev, int) and not isinstance(prev, bool) else 0
    return f"escape ceiling exceeded: {key} {val} > {limit}" if val > limit else None


def _check_f10_escape_ceilings(root: Path) -> str | None:
    snap = _get_snapshot(root)
    baseline_rel = "policy/diagnostic-baseline.json"
    if not snap.has_file(baseline_rel):
        return "missing policy/diagnostic-baseline.json"
    raw_doc: object = json.loads(snap.text(baseline_rel))
    raw_counts: object = raw_doc.get("counts") if _is_obj_dict(raw_doc) else None
    baseline = _as_str_dict(raw_counts) or {}
    tcb_set = frozenset(TCB_ALL_FILES)
    counts = collect_escapes(root, snap.escape_texts(tcb_set))
    for key, val in sorted(counts.items()):
        err = _check_one_escape_ceiling(key, val, baseline, tcb_set)
        if err:
            return err
    return None


_EXIT_WRAPPER_PREFIX = r"(?:(?:command|builtin|env)(?:\s+(?:-p|--))*\s+)*"
_EXIT_ZERO_TAIL = (
    r"(?:exit\s+[\"']?0+[\"']?(?=$|[\s;&|)#}])"
    r"|\[environment\]::exit\(\s*[\"']?0+[\"']?\s*\))"
)
_BARE_EXIT_RE = re.compile(rf"^{_EXIT_WRAPPER_PREFIX}exit(?=$|[\s;&|)#}}])", re.IGNORECASE)
_LINE_EXIT_ZERO_RE = re.compile(rf"^{_EXIT_WRAPPER_PREFIX}{_EXIT_ZERO_TAIL}", re.IGNORECASE)
_ALWAYS_TRUE_CMD_RE = re.compile(
    r"^(?:(?:command|builtin|env)(?:\s+(?:-p|--))*\s+)*(?:(?:/usr)?/bin/)?(?:true(?=$|[\s;&|)#}])|:(?=$|[\s;&|)#}]))"
)
_CTRL_PREFIX_RE = re.compile(r"^(?:then|else|do)\b\s*", re.IGNORECASE)
_HEREDOC_OP_RE = re.compile(r"(?<!<)<<(-?)(?!<)")
_HEREDOC_DELIM_RE = re.compile(r"^(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z0-9_.-]+))")
_SHELL_C_NAMES = frozenset({"sh", "bash", "dash", "zsh", "ksh"})
_BACKGROUND_AMP_RE = re.compile(r"(?<![&><|])&(?![&>])")
_VERIFY_KW_RE = re.compile(
    r"\b(?:pytest|py\.test|npm\s+(?:test|run\s+(?:build|test|test:mutate))|test:mutate|fitness_checks\.py|gen_reference\.py|"
    r"check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b"
)
_PIPE_VERIFY_RE = re.compile(
    r"\b(?:pytest|py\.test|npm\s+(?:test|run\s+(?:build|test|test:mutate))|test:mutate|fitness_checks\.py|gen_reference\.py|"
    r"check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b[^|\n]*\|(?!\|)"
)
_PURE_PIPEFAIL_BAD_CHARS = frozenset("|{}()`$;&'\"\\<>")
_PURE_OPT_FLAG_RE = re.compile(r"^-[A-Za-z]+$")
_PURE_OPT_NAME_RE = re.compile(r"^[a-z]+$")
_PIPEFAIL_STEP_META_RE = re.compile(
    r"\b(?:trap|alias|shopt|function|eval|source|BASH_ENV|SHELLOPTS)\b|\(\s*\)|(?:^|[;&|]\s*)\.(?:\s|$)"
)
_PIPE_VERIFY_CTRL_PREFIX_RE = re.compile(r"^(?:(?:if|elif|while|until)\b|!|[{(])")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
_PYTHON_BIN_RE = re.compile(r"^(?:.*/)?python(?:3(?:\.\d+)?)?(?:\.exe)?$")
_PYTEST_VALUE_FLAGS = frozenset(
    {
        "-k",
        "-m",
        "-c",
        "-o",
        "-p",
        "-n",
        "-W",
        "-b",
        "--maxfail",
        "--tb",
        "--rootdir",
        "--confcutdir",
        "--ignore",
        "--ignore-glob",
        "--deselect",
        "--junitxml",
        "--override-ini",
        "--log-level",
        "--color",
        "--durations",
        "--basetemp",
        "--import-mode",
        "--capture",
        "--reportchars",
    }
)
_PYTEST_SHORT_VALUE_CHARS = frozenset("kmcopnWb")
_PY_VALUE_FLAGS = frozenset({"-X", "-W"})
_SIMPLE_WRAPPERS = frozenset({"if", "then", "do", "else", "elif", "!", "time", "command", "env"})
_TIMEOUT_VALUE_FLAGS = frozenset({"-k", "--kill-after", "-s", "--signal"})
_WORKFLOW_KEY_RE = re.compile(r"^\.github/workflows/[^/\\]+\.(?:yml|yaml)$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_EXPR_WRAP_RE = re.compile(r"^\$\{\{\s*(.*?)\s*\}\}$")


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _as_str_dict(val: object) -> dict[str, object] | None:
    if not _is_obj_dict(val):
        return None
    out: dict[str, object] = {}
    for k, v in val.items():
        if not isinstance(k, str):
            return None
        out[k] = v
    return out


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _toggle_quote_char(ch: str, state: list[bool]) -> bool:
    if ch == "'" and not state[1]:
        state[0] = not state[0]
        return True
    if ch == '"' and not state[0]:
        state[1] = not state[1]
        return True
    return False


def _advance_quote_state(ch: str, state: list[bool]) -> bool:
    if state[2]:
        state[2] = False
        return True
    if ch == "\\" and not state[0]:
        state[2] = True
        return True
    return _toggle_quote_char(ch, state)


def _blank_char(ch: str, state: list[bool]) -> str:
    if state[2]:
        state[2] = False
        return " " if any(state[:2]) else ch
    if ch == "\\" and not state[0]:
        state[2] = True
        return " " if state[1] else ch
    if _toggle_quote_char(ch, state):
        return ch
    return " " if any(state[:2]) else ch


def _blank_quotes(line: str) -> str:
    if "'" not in line and '"' not in line:
        return line
    state = [False, False, False]
    return "".join(_blank_char(ch, state) for ch in line)


def _is_comment_start(raw: str, idx: int, state: list[bool]) -> bool:
    if raw[idx] != "#" or state[0] or state[1]:
        return False
    return idx == 0 or raw[idx - 1] in " \t;()|&"


def _strip_shell_comment(raw: str) -> str:
    if "#" not in raw:
        return raw.rstrip()
    state = [False, False, False]
    for i, ch in enumerate(raw):
        if _advance_quote_state(ch, state):
            continue
        if _is_comment_start(raw, i, state):
            return raw[:i].rstrip()
    return raw.rstrip()


def _has_trailing_continuation(s: str) -> bool:
    if not s.endswith("\\"):
        return False
    return (len(s) - len(s.rstrip("\\"))) % 2 == 1


def _join_continuations(stripped_lines: list[str]) -> list[str]:
    joined: list[str] = []
    buf = ""
    for line in stripped_lines:
        s = line.strip()
        if not s and not buf:
            continue
        if _has_trailing_continuation(s):
            buf += s[:-1] + " "
            continue
        joined.append((buf + s).strip() if buf else s)
        buf = ""
    if buf:
        joined.append(buf.strip())
    return joined


def _extract_heredoc_delims(cleaned: str) -> list[tuple[str, bool]]:
    if "<<" not in cleaned:
        return []
    uq = _blank_quotes(cleaned)
    delims: list[tuple[str, bool]] = []
    for m in _HEREDOC_OP_RE.finditer(uq):
        rest = cleaned[m.end() :].lstrip()
        dm = _HEREDOC_DELIM_RE.match(rest)
        if not dm:
            continue
        delim = dm.group(1) if dm.group(1) is not None else (dm.group(2) if dm.group(2) is not None else dm.group(3))
        if delim:
            delims.append((delim, bool(m.group(1))))
    return delims


def _is_heredoc_end(raw: str, delim: str, strip_tabs: bool) -> bool:
    return (raw.lstrip("\t") if strip_tabs else raw) == delim


def _strip_heredocs_and_comments(script: str) -> list[str]:
    if "<<" not in script:
        return [_strip_shell_comment(raw) for raw in script.splitlines()]
    kept: list[str] = []
    pending: deque[tuple[str, bool]] = deque()
    for raw in script.splitlines():
        if pending:
            delim, strip_tabs = pending[0]
            if _is_heredoc_end(raw, delim, strip_tabs):
                pending.popleft()
            continue
        cleaned = _strip_shell_comment(raw)
        pending.extend(_extract_heredoc_delims(cleaned))
        kept.append(cleaned)
    return kept


def _strip_shell_comments_and_join(script: str) -> list[str]:
    return _join_continuations(_strip_heredocs_and_comments(script))


def _unwrap_expr(raw: str) -> str:
    text = raw.strip()
    m = _EXPR_WRAP_RE.match(text)
    return m.group(1).strip().lower() if m else text.lower()


def _is_continue_on_error_enabled(raw: object) -> bool:
    if raw is None or isinstance(raw, bool):
        return bool(raw)
    if isinstance(raw, int):
        return raw != 0
    if isinstance(raw, str):
        return _unwrap_expr(raw) not in ("", "false", "0")
    return True


def _is_always_false_if(raw: object) -> bool:
    if raw is False:
        return True
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw == 0
    if isinstance(raw, str):
        return _unwrap_expr(raw) in ("false", "0")
    return False


def _short_r_has_s(tail: str, args: list[str], i: int) -> tuple[bool, int]:
    if tail:
        return ("s" in tail), i + 1
    if i + 1 < len(args) and "s" in args[i + 1]:
        return True, i + 2
    return False, i + 2


def _short_flag_has_s(chars: str, args: list[str], i: int) -> tuple[bool, int]:
    for idx, ch in enumerate(chars):
        if ch == "r":
            return _short_r_has_s(chars[idx + 1 :], args, i)
        if ch in _PYTEST_SHORT_VALUE_CHARS:
            return False, i + 1
    return False, i + 1


def _check_reportchars_tok(tok: str, args: list[str], i: int) -> tuple[bool | None, int]:
    if tok == "--reportchars":
        return (True, i) if (i + 1 < len(args) and "s" in args[i + 1]) else (None, i + 2)
    return (True, i) if ("s" in tok.split("=", 1)[1]) else (None, i + 1)


def _step_short_pytest_tok(tok: str, args: list[str], i: int) -> tuple[bool | None, int]:
    has_s, next_i = _short_flag_has_s(tok[1:], args, i)
    return (True, next_i) if has_s else (None, next_i)


def _is_short_flag_tok(tok: str) -> bool:
    return tok.startswith("-") and not tok.startswith("--") and len(tok) >= 2


def _pytest_tok_step(tok: str, args: list[str], i: int) -> tuple[bool | None, int]:
    if tok == "--":
        return False, i
    if tok == "--reportchars" or tok.startswith("--reportchars="):
        return _check_reportchars_tok(tok, args, i)
    if tok in _PYTEST_VALUE_FLAGS:
        return None, i + 2
    if len(tok) > 2 and tok[:2] in _PYTEST_VALUE_FLAGS:
        return None, i + 1
    if _is_short_flag_tok(tok):
        return _step_short_pytest_tok(tok, args, i)
    return None, i + 1


def _has_pytest_rs_flag(args: list[str]) -> bool:
    i = 0
    while i < len(args):
        verdict, i = _pytest_tok_step(args[i], args, i)
        if verdict is not None:
            return verdict
    return False


def _match_unquoted_sep(line: str, i: int, *, split_pipes: bool) -> str | None:
    if line[i : i + 2] in ("&&", "||"):
        return line[i : i + 2]
    ch = line[i]
    if ch == ";" or (split_pipes and ch == "|"):
        return ch
    return None


def _split_line_segments_with_sep(line: str, *, split_pipes: bool = True) -> list[tuple[str, str]]:
    if ";" not in line and "|" not in line and "&" not in line:
        return [("", line)]
    segs: list[tuple[str, str]] = []
    buf: list[str] = []
    prev_sep = ""
    state = [False, False, False]
    i = 0
    while i < len(line):
        ch = line[i]
        if not _advance_quote_state(ch, state) and not any(state[:2]):
            sep = _match_unquoted_sep(line, i, split_pipes=split_pipes)
            if sep is not None:
                segs.append((prev_sep, "".join(buf)))
                prev_sep, buf = sep, []
                i += len(sep)
                continue
        buf.append(ch)
        i += 1
    segs.append((prev_sep, "".join(buf)))
    return segs


def _split_line_segments(line: str, *, split_pipes: bool = True) -> list[str]:
    return [seg for _sep, seg in _split_line_segments_with_sep(line, split_pipes=split_pipes)]


def _consume_set_flag_token(tokens: list[str], k: int) -> tuple[bool, bool, int]:
    tok = tokens[k]
    if _PURE_OPT_FLAG_RE.fullmatch(tok) is None:
        return False, False, k
    if not tok.endswith("o"):
        return True, False, k + 1
    if k + 1 >= len(tokens):
        return False, False, k
    opt = tokens[k + 1]
    if _PURE_OPT_NAME_RE.fullmatch(opt) is None:
        return False, False, k
    return True, opt == "pipefail", k + 2


def _pure_set_tokens(seg: str) -> list[str] | None:
    stripped = seg.strip()
    if not stripped or any(ch in _PURE_PIPEFAIL_BAD_CHARS for ch in stripped):
        return None
    tokens = stripped.split()
    return tokens if len(tokens) >= 3 and tokens[0] == "set" else None


def _is_pure_pipefail_enable(seg: str) -> bool:
    tokens = _pure_set_tokens(seg)
    if tokens is None:
        return False
    has_pipefail = False
    k = 1
    while k < len(tokens):
        ok, saw_pf, k = _consume_set_flag_token(tokens, k)
        if not ok:
            return False
        has_pipefail = has_pipefail or saw_pf
    return has_pipefail


def _env_key_set(raw: object) -> set[str]:
    env_dict = _as_str_dict(raw)
    return set(env_dict.keys()) if env_dict is not None else set()


def _defaults_run_shell(container: object) -> object:
    if not _is_obj_dict(container):
        return None
    defaults = _as_str_dict(container.get("defaults"))
    if defaults is None:
        return None
    run_cfg = _as_str_dict(defaults.get("run"))
    return run_cfg.get("shell") if run_cfg is not None else None


def _resolve_step_shell(
    raw_doc: dict[object, object],
    job_dict: dict[str, object],
    step_dict: dict[str, object],
) -> object:
    if step_dict.get("shell") is not None:
        return step_dict["shell"]
    for candidate in (_defaults_run_shell(job_dict), _defaults_run_shell(raw_doc)):
        if candidate is not None:
            return candidate
    return "pwsh" if "windows" in str(job_dict.get("runs-on") or "").lower() else None


def _check_pipefail_preconditions(
    unquoted_lines: list[str], eff_shell: object, env_keys: set[str], ctx: str
) -> str | None:
    if eff_shell is not None and (not isinstance(eff_shell, str) or eff_shell.lower() != "bash"):
        return f"verification command piped without pipefail in {ctx} (unsupported shell for POSIX pipefail)"
    if env_keys & {"BASH_ENV", "ENV", "SHELLOPTS"}:
        return f"verification command piped without pipefail in {ctx} (shell startup/option env override disallowed)"
    if any(_PIPEFAIL_STEP_META_RE.search(uq) for uq in unquoted_lines):
        return f"verification command piped without pipefail in {ctx} (shell metaprogramming disallowed in piped verification step)"
    return None


def _is_piped_verify_guarded(seg_stripped: str, unquoted_seg: str, pipefail_on: bool, unconditional: bool) -> bool:
    if not (pipefail_on and unconditional):
        return False
    if _PIPE_VERIFY_CTRL_PREFIX_RE.match(seg_stripped):
        return False
    return not _BACKGROUND_AMP_RE.search(unquoted_seg)


def _step_pipefail_line(line: str, state: list[bool], ctx: str) -> str | None:
    for prev_sep, seg in _split_line_segments_with_sep(line, split_pipes=False):
        unquoted_seg = _blank_quotes(seg)
        seg_stripped = unquoted_seg.strip()
        if not seg_stripped:
            continue
        unconditional = not state[1] and prev_sep in ("", ";")
        state[1] = False
        if _PIPE_VERIFY_RE.search(unquoted_seg):
            if not _is_piped_verify_guarded(seg_stripped, unquoted_seg, state[0], unconditional):
                return f"verification command piped without pipefail in {ctx} (remove the pipe or put 'set -eo pipefail' immediately before it)"
            state[0] = False
        else:
            state[0] = unconditional and _is_pure_pipefail_enable(seg)
    return None


def _check_step_pipefail(logical_lines: list[str], eff_shell: object, env_keys: set[str], ctx: str) -> str | None:
    unquoted_lines = [_blank_quotes(line) for line in logical_lines]
    if not any(_PIPE_VERIFY_RE.search(uq) for uq in unquoted_lines):
        return None
    pre_err = _check_pipefail_preconditions(unquoted_lines, eff_shell, env_keys, ctx)
    if pre_err:
        return pre_err
    state = [False, False]  # [pipefail_on, pending_cond]
    for line, uq in zip(logical_lines, unquoted_lines, strict=True):
        err = _step_pipefail_line(line, state, ctx)
        if err:
            return err
        state[1] = uq.rstrip().endswith(("&&", "||"))
    return None


def _check_no_local_yaml_shadow(root: Path) -> str | None:
    for rel in ("scripts/yaml.py", "scripts/yaml", "yaml.py", "yaml"):
        candidate = root / rel
        if candidate.exists() or candidate.is_symlink():
            return f"disallowed local yaml shadow module: {rel}"
    return None


def _is_shadowed_yaml_file(file_path: object, blocked_dirs: set[Path]) -> bool:
    if not isinstance(file_path, str):
        return True
    rp = Path(file_path).resolve()
    return rp.parent in blocked_dirs or rp.parent.parent in blocked_dirs


def _is_blocked_sys_path(entry: str, blocked_dirs: set[Path]) -> bool:
    try:
        rp = (Path.cwd() if entry == "" else Path(entry)).resolve()
    except OSError:
        return False
    return rp in blocked_dirs


def _validate_pyyaml_exports(mod: ModuleType, blocked_dirs: set[Path]) -> type[Exception]:
    if _is_shadowed_yaml_file(getattr(mod, "__file__", None), blocked_dirs):
        raise RuntimeError("PyYAML unavailable or shadowed")
    if not callable(getattr(mod, "safe_load", None)):
        raise TypeError("PyYAML unavailable or shadowed")
    yaml_err = getattr(mod, "YAMLError", None)
    if not (isinstance(yaml_err, type) and issubclass(yaml_err, Exception)):
        raise TypeError("PyYAML unavailable or shadowed")
    return yaml_err


def _load_pyyaml(target_root: Path) -> tuple[ModuleType, type[Exception]]:
    resolved_target = target_root.resolve()
    blocked_dirs = {_SCRIPT_DIR, ROOT, resolved_target, (resolved_target / "scripts").resolve()}
    saved_path = list(sys.path)
    existing = sys.modules.get("yaml")
    if existing is not None and _is_shadowed_yaml_file(getattr(existing, "__file__", None), blocked_dirs):
        del sys.modules["yaml"]
    sys.path[:] = [p for p in saved_path if not _is_blocked_sys_path(p, blocked_dirs)]
    try:
        mod = importlib.import_module("yaml")
    finally:
        sys.path[:] = saved_path
    return mod, _validate_pyyaml_exports(mod, blocked_dirs)


def _skip_timeout_prefix(tokens: list[str], i: int) -> int:
    i += 1
    while i < len(tokens) and tokens[i].startswith("-"):
        i += 2 if tokens[i] in _TIMEOUT_VALUE_FLAGS else 1
    return i + 1 if i < len(tokens) else i


def _strip_cmd_prefixes(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if _ENV_ASSIGN_RE.match(tok) or tok in _SIMPLE_WRAPPERS:
            i += 1
            continue
        if tok.replace("\\", "/").rsplit("/", 1)[-1].lower() == "timeout":
            i = _skip_timeout_prefix(tokens, i)
            continue
        break
    return tokens[i:]


def _match_python_m_pytest(rem: list[str], j: int) -> tuple[bool, list[str] | None]:
    tok = rem[j]
    if tok == "-m":
        ok = j + 1 < len(rem) and rem[j + 1] in ("pytest", "py.test")
        return True, (rem[j + 2 :] if ok else None)
    if tok.startswith("-m"):
        return True, (rem[j + 1 :] if tok[2:] in ("pytest", "py.test") else None)
    return False, None


def _extract_python_pytest_args(rem: list[str]) -> list[str] | None:
    j = 1
    while j < len(rem):
        tok = rem[j]
        if tok in _PY_VALUE_FLAGS:
            j += 2
            continue
        matched, args = _match_python_m_pytest(rem, j)
        if matched:
            return args
        if tok.startswith("-"):
            j += 1
            continue
        return None
    return None


def _extract_seg_pytest_args(seg: str) -> list[str] | None:
    try:
        tokens = shlex.split(seg)
    except ValueError:
        tokens = seg.split()
    rem = _strip_cmd_prefixes(tokens)
    if not rem:
        return None
    cmd_base = rem[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe").removesuffix(".cmd")
    if cmd_base in ("pytest", "py.test"):
        return rem[1:]
    if _PYTHON_BIN_RE.match(cmd_base) or cmd_base == "py":
        return _extract_python_pytest_args(rem)
    return None


def _iter_pytest_args_from_line(line: str) -> list[list[str]]:
    found: list[list[str]] = []
    for raw_seg in _split_line_segments(line):
        seg = raw_seg.strip()
        if not seg:
            continue
        args = _extract_seg_pytest_args(seg)
        if args is not None:
            found.append(args)
    return found


def _fast_safe_yaml_load(yaml_mod: object, safe_load: Callable[..., object], text: str) -> object:
    c_loader = getattr(yaml_mod, "CSafeLoader", None)
    load_fn = getattr(yaml_mod, "load", None)
    if c_loader is not None and callable(load_fn):
        return load_fn(text, Loader=c_loader)
    return safe_load(text)


def _load_workflow_mapping(text: str, rel: str, target_root: Path) -> tuple[dict[object, object] | None, str | None]:
    yaml_mod, yaml_err_cls = _load_pyyaml(target_root)
    safe_load = getattr(yaml_mod, "safe_load", None)
    if not callable(safe_load):
        return None, "PyYAML unavailable or shadowed"
    try:
        raw_doc = _fast_safe_yaml_load(yaml_mod, safe_load, text)
    except yaml_err_cls as exc:
        return None, f"invalid workflow YAML in {rel}: {exc}"
    if not _is_obj_dict(raw_doc):
        return None, f"invalid workflow YAML in {rel}: root must be a mapping"
    return raw_doc, None


def _check_verify_shell(eff_shell: object, ctx: str) -> str | None:
    if eff_shell is None:
        return None
    if not isinstance(eff_shell, str) or eff_shell.lower() not in ("bash", "pwsh"):
        return f"unsupported shell {eff_shell!r} on verification step in {ctx} (use default, 'bash', or 'pwsh')"
    return None


def _check_verify_step_metadata(
    step_dict: dict[str, object],
    job_flags: tuple[bool, bool],
    eff_shell: object,
    ctx: str,
) -> str | None:
    job_coe, job_if_false = job_flags
    if job_coe or _is_continue_on_error_enabled(step_dict.get("continue-on-error")):
        return f"continue-on-error: true on verification {'job' if job_coe else 'step'} in {ctx}"
    if job_if_false or _is_always_false_if(step_dict.get("if")):
        return f"always-false 'if' condition on verification {'job' if job_if_false else 'step'} in {ctx}"
    return _check_verify_shell(eff_shell, ctx)


def _is_short_c_flag(tok: str) -> bool:
    return not tok.startswith("--") and "c" in tok[1:]


def _parse_shell_c_args(rem: list[str]) -> tuple[bool, str] | None:
    has_pf = False
    i = 1
    while i + 1 < len(rem):
        tok = rem[i]
        if tok == "--" or not tok.startswith("-"):
            return None
        if tok.endswith("o"):
            has_pf = has_pf or rem[i + 1] == "pipefail"
            i += 2
            continue
        if _is_short_c_flag(tok):
            return has_pf, rem[i + 1]
        i += 1
    return None


def _extract_shell_c_invocation(seg: str) -> tuple[str, bool, str] | None:
    if "sh" not in seg.lower() or "-" not in seg:
        return None
    try:
        tokens = shlex.split(seg)
    except ValueError:
        return None
    rem = _strip_cmd_prefixes(tokens)
    if not rem:
        return None
    cmd_base = rem[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if cmd_base not in _SHELL_C_NAMES:
        return None
    parsed = _parse_shell_c_args(rem)
    return (cmd_base, parsed[0], parsed[1]) if parsed is not None else None


def _split_unquoted_brace_clauses(seg: str) -> list[str]:
    if "{" not in seg:
        return [seg]
    pieces: list[str] = []
    start = 0
    state = [False, False, False]
    for i, ch in enumerate(seg):
        if _advance_quote_state(ch, state) or any(state[:2]):
            continue
        if ch == "{" and (i == 0 or seg[i - 1] != "$"):
            pieces.append(seg[start:i])
            start = i + 1
    pieces.append(seg[start:])
    return pieces


def _strip_clause_prefix(clause: str) -> str:
    s = clause.strip()
    while s:
        if s.startswith("("):
            s = s[1:].lstrip()
            continue
        m = _CTRL_PREFIX_RE.match(s)
        if m:
            s = s[m.end() :].lstrip()
            continue
        break
    return s


def _is_zero_or_true_clause(clause: str, *, allow_bare_exit: bool) -> str | None:
    stripped = _strip_clause_prefix(clause)
    if not stripped:
        return None
    if _LINE_EXIT_ZERO_RE.match(stripped):
        return "'exit 0'"
    if not allow_bare_exit and _BARE_EXIT_RE.match(stripped):
        return "'exit'"
    if _ALWAYS_TRUE_CMD_RE.match(stripped):
        return "'true'/':'"
    return None


def _check_clause_exit_masking(clause: str, line: str, state: list[bool], ctx: str) -> str | None:
    if _VERIFY_KW_RE.search(_blank_quotes(clause)):
        state[0] = True
        return None
    inv = _extract_shell_c_invocation(clause)
    if inv is not None and _VERIFY_KW_RE.search(inv[2]):
        state[0] = True
        if _BACKGROUND_AMP_RE.search(_blank_quotes(clause)):
            return f"exit-code masking ('&') found in {ctx}: {line} (remove background execution so failures stop the job)"
        return None
    if not state[0]:
        return None
    mask = _is_zero_or_true_clause(clause, allow_bare_exit=state[1])
    if mask:
        return f"exit-code masking ({mask}) found in {ctx}: {line} (remove the fallback so failures stop the job)"
    return None


def _check_pipe_seg_masking(pipe_seg: str, line: str, state: list[bool], ctx: str) -> str | None:
    uq_pipe_seg = _blank_quotes(pipe_seg)
    v_match = _VERIFY_KW_RE.search(uq_pipe_seg)
    if v_match is not None and _BACKGROUND_AMP_RE.search(uq_pipe_seg[v_match.end() :]):
        return f"exit-code masking ('&') found in {ctx}: {line} (remove background execution so failures stop the job)"
    for seg in _split_line_segments(pipe_seg, split_pipes=True):
        for clause in _split_unquoted_brace_clauses(seg):
            err = _check_clause_exit_masking(clause, line, state, ctx)
            if err:
                return err
    return None


def _check_step_exit_masking(logical_lines: list[str], eff_shell: object, ctx: str) -> str | None:
    allow_bare_exit = not (isinstance(eff_shell, str) and eff_shell.lower() == "pwsh")
    state = [False, allow_bare_exit]
    for line in logical_lines:
        if "||" in _blank_quotes(line):
            return f"exit-code masking ('||') found in {ctx}: {line} (remove the fallback so failures stop the job)"
        for pipe_seg in _split_line_segments(line, split_pipes=False):
            err = _check_pipe_seg_masking(pipe_seg, line, state, ctx)
            if err:
                return err
    return None


def _check_step_pytest_rs(logical_lines: list[str], ctx: str) -> str | None:
    for line in logical_lines:
        for pytest_args in _iter_pytest_args_from_line(line):
            if not _has_pytest_rs_flag(pytest_args):
                return (
                    f"pytest call missing -rs skip summary in {ctx}: pytest {' '.join(pytest_args)} "
                    "(add '-rs' or include 's' in '--reportchars=...')"
                )
    return None


def _check_seg_shell_c(seg: str, env_keys: set[str], ctx: str, depth: int) -> str | None:
    for clause in _split_unquoted_brace_clauses(seg):
        inv = _extract_shell_c_invocation(clause)
        if inv is None:
            continue
        sub_shell, has_pf, inner_script = inv
        inner_lines = _strip_shell_comments_and_join(inner_script)
        if has_pf and sub_shell == "bash":
            inner_lines = ["set -eo pipefail", *inner_lines]
        err = _check_shell_lines(inner_lines, sub_shell, env_keys, ctx, depth + 1)
        if err:
            return err
    return None


def _check_nested_shell_c(logical_lines: list[str], env_keys: set[str], ctx: str, depth: int) -> str | None:
    if depth >= 4:
        return None
    for line in logical_lines:
        for seg in _split_line_segments(line, split_pipes=True):
            err = _check_seg_shell_c(seg, env_keys, ctx, depth)
            if err:
                return err
    return None


def _check_shell_lines(
    logical_lines: list[str],
    eff_shell: object,
    env_keys: set[str],
    ctx: str,
    depth: int = 0,
) -> str | None:
    return (
        _check_step_pipefail(logical_lines, eff_shell, env_keys, ctx)
        or _check_step_exit_masking(logical_lines, eff_shell, ctx)
        or _check_step_pytest_rs(logical_lines, ctx)
        or _check_nested_shell_c(logical_lines, env_keys, ctx, depth)
    )


def _check_workflow_step(
    raw_doc: dict[object, object],
    job_dict: dict[str, object],
    step_dict: dict[str, object],
    job_flags: tuple[bool, bool],
    meta: tuple[str, set[str]],
) -> str | None:
    raw_run = step_dict.get("run")
    if not isinstance(raw_run, str):
        return None
    ctx, job_env = meta
    eff_shell = _resolve_step_shell(raw_doc, job_dict, step_dict)
    logical_lines = _strip_shell_comments_and_join(raw_run)
    if _VERIFY_KW_RE.search("\n".join(logical_lines)):
        meta_err = _check_verify_step_metadata(step_dict, job_flags, eff_shell, ctx)
        if meta_err:
            return meta_err
    return _check_shell_lines(logical_lines, eff_shell, job_env | _env_key_set(step_dict.get("env")), ctx)


def _check_workflow_job(
    raw_doc: dict[object, object],
    rel: str,
    job_id: str,
    job_dict: dict[str, object],
    doc_env: set[str],
) -> str | None:
    raw_steps = job_dict.get("steps")
    if not _is_obj_list(raw_steps):
        return None
    job_env = doc_env | _env_key_set(job_dict.get("env"))
    job_flags = (_is_continue_on_error_enabled(job_dict.get("continue-on-error")), _is_always_false_if(job_dict.get("if")))
    for idx, raw_step in enumerate(raw_steps):
        step_dict = _as_str_dict(raw_step)
        if step_dict is None:
            continue
        err = _check_workflow_step(raw_doc, job_dict, step_dict, job_flags, (f"{rel} ({job_id}#{idx})", job_env))
        if err:
            return err
    return None


def _check_workflow_yaml_hygiene(text: str, rel: str, *, target_root: Path = ROOT) -> str | None:
    raw_doc, load_err = _load_workflow_mapping(text, rel, target_root)
    if load_err or raw_doc is None:
        return load_err
    raw_jobs = raw_doc.get("jobs")
    if not _is_obj_dict(raw_jobs):
        return None
    doc_env = _env_key_set(raw_doc.get("env"))
    for raw_job_id, raw_job in raw_jobs.items():
        job_dict = _as_str_dict(raw_job)
        if job_dict is None:
            continue
        job_id = raw_job_id if isinstance(raw_job_id, str) else str(raw_job_id)
        err = _check_workflow_job(raw_doc, rel, job_id, job_dict, doc_env)
        if err:
            return err
    return None


def _workflow_sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def _load_workflow_lock_entries(root: Path) -> tuple[dict[str, object] | None, str | None]:
    policy_dir = root / "policy"
    if policy_dir.is_symlink():
        return None, "policy directory must not be a symlink"
    lock_path = policy_dir / "workflow-hashes.json"
    if lock_path.is_symlink() or not lock_path.is_file():
        return None, "missing or symlinked policy/workflow-hashes.json"
    try:
        raw_lock: object = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"invalid policy/workflow-hashes.json: {exc}"
    lock_dict = _as_str_dict(raw_lock)
    if lock_dict is None:
        return None, "invalid policy/workflow-hashes.json: root must be a mapping"
    entries = _as_str_dict(lock_dict.get("workflows"))
    if entries is None:
        return None, "invalid policy/workflow-hashes.json: 'workflows' must be a mapping"
    return entries, None


def _parse_expected_workflow_hashes(entries: dict[str, object]) -> tuple[dict[str, str] | None, str | None]:
    expected: dict[str, str] = {}
    seen_cf: set[str] = set()
    for key, val in entries.items():
        if _WORKFLOW_KEY_RE.fullmatch(key) is None:
            return None, f"invalid workflow lockfile key '{key}' in policy/workflow-hashes.json"
        key_cf = key.casefold()
        if key_cf in seen_cf:
            return None, f"duplicate case-folded workflow lockfile key '{key}' in policy/workflow-hashes.json"
        seen_cf.add(key_cf)
        if not isinstance(val, str) or _SHA256_HEX_RE.fullmatch(val) is None:
            return None, f"invalid sha256 digest for '{key}' in policy/workflow-hashes.json"
        expected[key] = val
    return expected, None


def _compare_workflow_hashes(expected: dict[str, str], actual: dict[str, str]) -> str | None:
    extra = sorted(set(actual) - set(expected))
    if extra:
        return f"unapproved workflow file(s) missing from policy/workflow-hashes.json: {', '.join(extra)}"
    missing = sorted(set(expected) - set(actual))
    if missing:
        return f"workflow file(s) listed in policy/workflow-hashes.json are missing: {', '.join(missing)}"
    for key in sorted(expected):
        if actual[key] != expected[key]:
            return (
                f"workflow hash mismatch for {key}: expected {expected[key]}, got {actual[key]} "
                "(review the diff and update policy/workflow-hashes.json intentionally)"
            )
    return None


def _check_workflow_hashes(root: Path, workflows: list[Path] | dict[str, bytes]) -> str | None:
    entries, load_err = _load_workflow_lock_entries(root)
    if load_err or entries is None:
        return load_err
    expected, parse_err = _parse_expected_workflow_hashes(entries)
    if parse_err or expected is None:
        return parse_err
    if isinstance(workflows, dict):
        actual = {rel: _workflow_sha256_bytes(raw) for rel, raw in workflows.items()}
    else:
        actual = {wf.relative_to(root).as_posix(): _workflow_sha256_bytes(wf.read_bytes()) for wf in workflows}
    return _compare_workflow_hashes(expected, actual)


def _validate_workflow_dir_entries(root: Path, wf_dir: Path) -> tuple[list[Path], str | None]:
    workflows: list[Path] = []
    for entry in sorted(wf_dir.iterdir()):
        rel = entry.relative_to(root).as_posix()
        if entry.is_symlink():
            return [], f"symlinked workflow entry disallowed: {rel}"
        if not entry.is_file():
            return [], f"non-file entry disallowed in .github/workflows: {rel}"
        if entry.suffix.lower() not in (".yml", ".yaml"):
            return [], f"unexpected non-workflow file in .github/workflows: {rel}"
        workflows.append(entry)
    return workflows, None


def _read_workflow_entry(root: Path, entry: Path) -> tuple[str, bytes, str, str | None]:
    rel = entry.relative_to(root).as_posix()
    try:
        raw = entry.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return rel, b"", "", f"unreadable workflow file {rel}: {exc}"
    return rel, raw, text, None


def _check_f11_ci_no_exit_masking(root: Path) -> str | None:
    shadow_err = _check_no_local_yaml_shadow(root)
    if shadow_err:
        return shadow_err
    wf_dir = root / ".github" / "workflows"
    if wf_dir.is_symlink() or not wf_dir.is_dir():
        return "missing or symlinked .github/workflows directory"
    workflows, dir_err = _validate_workflow_dir_entries(root, wf_dir)
    if dir_err:
        return dir_err
    loaded = list(map(functools.partial(_read_workflow_entry, root), workflows))
    raw_by_rel: dict[str, bytes] = {}
    for rel, raw, text, read_err in loaded:
        if read_err:
            return read_err
        err = _check_workflow_yaml_hygiene(text, rel, target_root=root)
        if err:
            return err
        raw_by_rel[rel] = raw
    return _check_workflow_hashes(root, raw_by_rel)


ALLOWED_EXPORT_HELPERS: dict[tuple[str, str], str] = {
    (
        "backend/app/security/http_guard.py",
        "read_server_token",
    ): "Exported in http_guard.__all__ token API; overlay_app.py keeps a standalone _read_server_token copy",
}
_ROUTE_DECORATOR_ATTRS = frozenset(
    {"get", "post", "put", "patch", "delete", "options", "head", "api_route", "websocket", "middleware", "exception_handler"}
)


def _is_route_decorated(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr in _ROUTE_DECORATOR_ATTRS:
            return True
    return False


def _module_from_rel(rel: str) -> str:
    rel = rel.removeprefix("backend/")
    if rel.endswith("/__init__.py"):
        rel = rel[: -len("/__init__.py")]
    elif rel.endswith(".py"):
        rel = rel[:-3]
    return rel.replace("/", ".")


def _parent_package_parts(cur_mod: str, is_pkg: bool, level: int) -> list[str]:
    parts = cur_mod.split(".") if cur_mod else []
    trim = level if not is_pkg else (level - 1)
    return parts[: max(0, len(parts) - trim)] if trim > 0 else parts


def _resolve_import_from_module(cur_mod: str, is_pkg: bool, node: ast.ImportFrom) -> str:
    base = node.module or ""
    if node.level == 0:
        return base.removeprefix("backend.")
    parts = _parent_package_parts(cur_mod, is_pkg, node.level)
    if base:
        parts.extend(base.split("."))
    return ".".join(p for p in parts if p)


def _register_mod_prefixes(mod: str, known_mods: set[str]) -> None:
    parts = mod.split(".")
    for i in range(1, len(parts) + 1):
        known_mods.add(".".join(parts[:i]))


def _is_candidate_export(node: ast.stmt, rel: str) -> TypeGuard[ast.FunctionDef | ast.AsyncFunctionDef]:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    if node.name.startswith("_") or _is_route_decorated(node):
        return False
    return (rel, node.name) not in ALLOWED_EXPORT_HELPERS


def _collect_pkg_f12_candidates(
    root: Path,
    snap: RepoSnapshot,
    pkg: str,
    out: tuple[dict[tuple[str, str], tuple[str, int]], set[str]],
) -> None:
    candidates, cand_mods = out
    for rel in snap.paths_under(f"backend/app/{pkg}/", (".py",)):
        mod = _module_from_rel(rel)
        for node in _parse_py(snap.text(rel), str(root / rel)).body:
            if _is_candidate_export(node, rel):
                candidates[(mod, node.name)] = (rel, node.lineno)
                cand_mods.add(mod)


def _collect_f12_candidates(root: Path, snap: RepoSnapshot) -> tuple[dict[tuple[str, str], tuple[str, int]], set[str]]:
    candidates: dict[tuple[str, str], tuple[str, int]] = {}
    cand_mods: set[str] = set()
    for pkg in ("ai", "security"):
        _collect_pkg_f12_candidates(root, snap, pkg, (candidates, cand_mods))
    return candidates, cand_mods


_F12_PY_PREFIXES = ("backend/", "scripts/", "installer/", "tests/")


def _collect_py_files_and_mods(
    root: Path,
    snap: RepoSnapshot,
    cand_mods: set[str],
) -> tuple[list[tuple[str, Path, bytes]], set[str]]:
    py_files: list[tuple[str, Path, bytes]] = []
    known_mods: set[str] = set()
    for mod in cand_mods:
        _register_mod_prefixes(mod, known_mods)
    for rel in sorted(snap.raw_files):
        if not rel.endswith(".py") or not rel.startswith(_F12_PY_PREFIXES):
            continue
        py_files.append((rel, root / rel, snap.raw_files[rel]))
        _register_mod_prefixes(_module_from_rel(rel), known_mods)
    return py_files, known_mods


_IMPORT_CONTAINER_TYPES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.TryStar,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Match,
    ast.ExceptHandler,
    ast.match_case,
)


def _push_child_stmts(stack: list[ast.AST], node: ast.AST) -> None:
    if not isinstance(node, _IMPORT_CONTAINER_TYPES):
        return
    if isinstance(node, (ast.ExceptHandler, ast.match_case)):
        stack.extend(node.body)
        return
    for field_name in ("body", "orelse", "handlers", "finalbody", "cases"):
        sub: object = getattr(node, field_name, None)
        if _is_obj_list(sub):
            stack.extend(item for item in sub if isinstance(item, ast.AST))


def _record_import_stmt(node: ast.Import, alias_map: dict[str, str]) -> None:
    for al in node.names:
        mname = al.name.removeprefix("backend.")
        if al.asname is not None:
            alias_map[al.asname] = mname
            continue
        parts = mname.split(".")
        for i in range(1, len(parts) + 1):
            prefix = ".".join(parts[:i])
            alias_map[prefix] = prefix


def _record_import_from_stmt(
    node: ast.ImportFrom,
    mod: str,
    is_pkg: bool,
    known_mods: set[str],
    maps: tuple[dict[str, tuple[str, str]], dict[str, str]],
) -> None:
    sym_map, alias_map = maps
    src_mod = _resolve_import_from_module(mod, is_pkg, node)
    for al in node.names:
        if al.name == "*":
            continue
        local = al.asname or al.name
        sub_mod = f"{src_mod}.{al.name}" if src_mod else al.name
        if sub_mod in known_mods:
            alias_map[local] = sub_mod
        sym_map[local] = (src_mod, al.name)


def _extract_file_imports(
    tree: ast.Module,
    mod: str,
    is_pkg: bool,
    known_mods: set[str],
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    sym_map: dict[str, tuple[str, str]] = {}
    alias_map: dict[str, str] = {}
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Import):
            _record_import_stmt(node, alias_map)
        elif isinstance(node, ast.ImportFrom):
            _record_import_from_stmt(node, mod, is_pkg, known_mods, (sym_map, alias_map))
        else:
            _push_child_stmts(stack, node)
    return sym_map, alias_map


def _propagate_reexports_pass(
    parsed_trees: list[tuple[str, str, ast.Module]],
    file_sym_imports: dict[str, dict[str, tuple[str, str]]],
    resolved_sym: dict[tuple[str, str], tuple[str, str]],
) -> bool:
    changed = False
    for rel, mod, _tree in parsed_trees:
        for local_sym, target in file_sym_imports[rel].items():
            if (mod, local_sym) not in resolved_sym and target in resolved_sym:
                resolved_sym[(mod, local_sym)] = resolved_sym[target]
                changed = True
    return changed


def _propagate_reexports(
    candidates: dict[tuple[str, str], tuple[str, int]],
    parsed_trees: list[tuple[str, str, ast.Module]],
    file_sym_imports: dict[str, dict[str, tuple[str, str]]],
) -> dict[tuple[str, str], tuple[str, str]]:
    resolved_sym: dict[tuple[str, str], tuple[str, str]] = {k: k for k in candidates}
    for _ in range(len(parsed_trees) + 1):
        if not _propagate_reexports_pass(parsed_trees, file_sym_imports, resolved_sym):
            break
    return resolved_sym


def _attr_chain(expr: ast.expr) -> str | None:
    parts: list[str] = []
    cur: ast.expr = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _resolve_attr_candidate(
    cur: ast.Attribute,
    alias_map: dict[str, str],
    resolved_sym: dict[tuple[str, str], tuple[str, str]],
) -> tuple[str, str] | None:
    chain = _attr_chain(cur.value)
    if chain is None:
        return None
    chain = chain.removeprefix("backend.")
    resolved_mod = alias_map.get(chain)
    if resolved_mod is None and "." in chain:
        head, rest = chain.split(".", 1)
        if head in alias_map:
            resolved_mod = f"{alias_map[head]}.{rest}"
    return resolved_sym.get((resolved_mod, cur.attr)) if resolved_mod is not None else None


def _record_candidate_edge(
    target_cand: tuple[str, str] | None,
    owner: tuple[str, str] | None,
    roots: set[tuple[str, str]],
    edges: dict[tuple[str, str], set[tuple[str, str]]],
) -> None:
    if target_cand is None:
        return
    if owner is None:
        roots.add(target_cand)
    elif owner != target_cand:
        edges[owner].add(target_cand)


def _resolve_load_candidate(
    cur: ast.Name | ast.Attribute,
    mod: str,
    context: tuple[
        dict[tuple[str, str], tuple[str, int]],
        dict[str, tuple[str, str]],
        dict[str, str],
        dict[tuple[str, str], tuple[str, str]],
    ],
) -> tuple[str, str] | None:
    candidates, sym_map, alias_map, resolved_sym = context
    if isinstance(cur, ast.Attribute):
        return _resolve_attr_candidate(cur, alias_map, resolved_sym)
    if (mod, cur.id) in candidates:
        return (mod, cur.id)
    mapped = sym_map.get(cur.id)
    return resolved_sym.get(mapped) if mapped is not None else None


def _scan_scope(
    node: ast.AST,
    mod: str,
    owner: tuple[str, str] | None,
    context: tuple[
        dict[tuple[str, str], tuple[str, int]],
        dict[str, tuple[str, str]],
        dict[str, str],
        dict[tuple[str, str], tuple[str, str]],
    ],
    graph: tuple[set[tuple[str, str]], dict[tuple[str, str], set[tuple[str, str]]]],
) -> None:
    roots, edges = graph
    for cur in ast.walk(node):
        if isinstance(cur, (ast.Name, ast.Attribute)) and isinstance(cur.ctx, ast.Load):
            _record_candidate_edge(_resolve_load_candidate(cur, mod, context), owner, roots, edges)


def _file_may_reference_candidates(
    mod: str,
    cand_mods: set[str],
    maps: tuple[dict[str, tuple[str, str]], dict[str, str]],
    resolved_sym: dict[tuple[str, str], tuple[str, str]],
    target_mods: set[str],
) -> bool:
    if mod in cand_mods:
        return True
    sym_map, alias_map = maps
    if any(tgt in resolved_sym for tgt in sym_map.values()):
        return True
    return any(tm == vm or tm.startswith(vm + ".") for vm in alias_map.values() for tm in target_mods)


def _scan_file_tree(
    tree: ast.Module,
    mod: str,
    context: tuple[dict[tuple[str, str], tuple[str, int]], dict[str, tuple[str, str]], dict[str, str], dict[tuple[str, str], tuple[str, str]]],
    graph: tuple[set[tuple[str, str]], dict[tuple[str, str], set[tuple[str, str]]]],
) -> None:
    candidates = context[0]
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and (mod, stmt.name) in candidates:
            owner = (mod, stmt.name)
            for dec in stmt.decorator_list:
                _scan_scope(dec, mod, None, context, graph)
            _scan_scope(stmt.args, mod, owner, context, graph)
            if stmt.returns is not None:
                _scan_scope(stmt.returns, mod, owner, context, graph)
            for child in stmt.body:
                _scan_scope(child, mod, owner, context, graph)
        else:
            _scan_scope(stmt, mod, None, context, graph)


def _reachable_candidates(
    roots: set[tuple[str, str]],
    edges: dict[tuple[str, str], set[tuple[str, str]]],
) -> set[tuple[str, str]]:
    live: set[tuple[str, str]] = set()
    q = deque(roots)
    while q:
        item = q.popleft()
        if item in live:
            continue
        live.add(item)
        for nxt in edges.get(item, ()):
            if nxt not in live:
                q.append(nxt)
    return live


def _is_test_py_file(rel: str, p: Path) -> bool:
    return p.name.startswith("test_") and "/tests/" in f"/{rel}"


def _build_f12_non_test_re(mods: set[str]) -> re.Pattern[bytes]:
    parts = b"|".join(re.escape(m.encode("utf-8")) for m in sorted(mods))
    return re.compile(
        rb"(?m)^[ \t]*(?:from\s+\.+\s+import\s*\(|from\s+(?:\.+|(?:backend\.)?app)[\w.]*\s+import\s*\(|(?:from|import)\b[^\n]*\b(?:"
        + parts
        + rb")\b)"
    )


def _build_f12_test_hint_re(
    cand_mods: set[str],
    resolved_sym: dict[tuple[str, str], tuple[str, str]],
    remaining: set[tuple[str, str]],
) -> re.Pattern[bytes]:
    tokens = {"ai", "security"}
    tokens.update(m.rsplit(".", 1)[-1] for m in cand_mods)
    tokens.update(sym for _, sym in remaining)
    for key, tgt in resolved_sym.items():
        if tgt in remaining:
            tokens.update((key[1], tgt[1]))
    tokens.discard("")
    parts = b"|".join(re.escape(tok.encode("utf-8")) for tok in sorted(tokens))
    return re.compile(rb"\b(?:" + parts + rb")\b|from\s+\.|import\s+\*")


def _decoded_f12_source(rel: str, raw: bytes) -> str:
    for snap in _ACTIVE_SNAPSHOT.values():
        if snap.raw_files.get(rel) is raw:
            return snap.text(rel)
    return raw.decode("utf-8", errors="ignore")


def _parse_f12_trees(
    py_files: list[tuple[str, Path, bytes]],
    known_mods: set[str],
) -> tuple[list[tuple[str, str, ast.Module]], dict[str, dict[str, tuple[str, str]]], dict[str, dict[str, str]]]:
    file_sym_imports: dict[str, dict[str, tuple[str, str]]] = {}
    file_aliases: dict[str, dict[str, str]] = {}
    parsed_trees: list[tuple[str, str, ast.Module]] = []
    for rel, p, raw in py_files:
        mod = _module_from_rel(rel)
        tree = _parse_py(_decoded_f12_source(rel, raw), str(p))
        parsed_trees.append((rel, mod, tree))
        file_sym_imports[rel], file_aliases[rel] = _extract_file_imports(tree, mod, rel.endswith("/__init__.py"), known_mods)
    return parsed_trees, file_sym_imports, file_aliases


def _format_unused_exports(
    candidates: dict[tuple[str, str], tuple[str, int]],
    live: set[tuple[str, str]],
) -> str | None:
    unused = sorted((rel, lineno, key[1]) for key, (rel, lineno) in candidates.items() if key not in live)
    if not unused:
        return None
    return "; ".join(
        f"{rel}:{lineno}: {rel}::{name} is unreferenced "
        "(delete the unused helper or add it to ALLOWED_EXPORT_HELPERS with a caller justification)"
        for rel, lineno, name in unused
    )


def _select_f12_non_test_batch(
    non_test_files: list[tuple[str, Path, bytes]],
    parsed_rels: set[str],
    cand_mods: set[str],
    wave_re: re.Pattern[bytes],
) -> list[tuple[str, Path, bytes]]:
    batch: list[tuple[str, Path, bytes]] = []
    for item in non_test_files:
        rel, _, raw = item
        if rel in parsed_rels:
            continue
        if _module_from_rel(rel) in cand_mods or wave_re.search(raw) is not None:
            batch.append(item)
    return batch


def _parse_non_test_waves(
    candidates: dict[tuple[str, str], tuple[str, int]],
    non_test_files: list[tuple[str, Path, bytes]],
    cand_mods: set[str],
    known_mods: set[str],
) -> tuple[
    list[tuple[str, str, ast.Module]],
    dict[str, dict[str, tuple[str, str]]],
    dict[str, dict[str, str]],
    dict[tuple[str, str], tuple[str, str]],
]:
    active_mods = {"ai", "security"} | {m.rsplit(".", 1)[-1] for m in cand_mods if m}
    parsed_rels: set[str] = set()
    parsed_trees: list[tuple[str, str, ast.Module]] = []
    file_sym_imports: dict[str, dict[str, tuple[str, str]]] = {}
    file_aliases: dict[str, dict[str, str]] = {}
    resolved_sym: dict[tuple[str, str], tuple[str, str]] = {}
    while True:
        batch = _select_f12_non_test_batch(non_test_files, parsed_rels, cand_mods, _build_f12_non_test_re(active_mods))
        if not batch:
            break
        parsed_rels.update(it[0] for it in batch)
        b_trees, b_sym, b_alias = _parse_f12_trees(batch, known_mods)
        parsed_trees.extend(b_trees)
        file_sym_imports.update(b_sym)
        file_aliases.update(b_alias)
        resolved_sym = _propagate_reexports(candidates, parsed_trees, file_sym_imports)
        active_mods.update(m.rsplit(".", 1)[-1] for m, _ in resolved_sym if m)
    return parsed_trees, file_sym_imports, file_aliases, resolved_sym


def _scan_f12_trees(
    trees_to_scan: list[tuple[str, str, ast.Module]],
    cand_mods: set[str],
    state: tuple[
        dict[tuple[str, str], tuple[str, int]],
        dict[str, dict[str, tuple[str, str]]],
        dict[str, dict[str, str]],
        dict[tuple[str, str], tuple[str, str]],
    ],
    graph: tuple[set[tuple[str, str]], dict[tuple[str, str], set[tuple[str, str]]]],
) -> None:
    candidates, file_sym_imports, file_aliases, resolved_sym = state
    target_mods = {m for m, _ in resolved_sym}
    for rel, mod, tree in trees_to_scan:
        maps = (file_sym_imports.get(rel, {}), file_aliases.get(rel, {}))
        if _file_may_reference_candidates(mod, cand_mods, maps, resolved_sym, target_mods):
            _scan_file_tree(tree, mod, (candidates, maps[0], maps[1], resolved_sym), graph)


def _scan_f12_test_fallback(
    py_files: list[tuple[str, Path, bytes]],
    cand_mods: set[str],
    known_mods: set[str],
    remaining: set[tuple[str, str]],
    state: tuple[
        dict[tuple[str, str], tuple[str, int]],
        list[tuple[str, str, ast.Module]],
        dict[str, dict[str, tuple[str, str]]],
        dict[str, dict[str, str]],
        dict[tuple[str, str], tuple[str, str]],
    ],
) -> set[tuple[str, str]]:
    candidates, parsed_trees, file_sym_imports, file_aliases, resolved_sym = state
    hint_re = _build_f12_test_hint_re(cand_mods, resolved_sym, remaining)
    test_files = [item for item in py_files if _is_test_py_file(item[0], item[1]) and hint_re.search(item[2]) is not None]
    if test_files:
        t_trees, t_sym, t_alias = _parse_f12_trees(test_files, known_mods)
        parsed_trees.extend(t_trees)
        file_sym_imports.update(t_sym)
        file_aliases.update(t_alias)
        resolved_sym = _propagate_reexports(candidates, parsed_trees, file_sym_imports)
    roots: set[tuple[str, str]] = set()
    edges: dict[tuple[str, str], set[tuple[str, str]]] = {k: set() for k in candidates}
    _scan_f12_trees(parsed_trees, cand_mods, (candidates, file_sym_imports, file_aliases, resolved_sym), (roots, edges))
    return _reachable_candidates(roots, edges)


def _check_f12_no_unreferenced_ai_security_exports(root: Path) -> str | None:
    snap = _get_snapshot(root)
    candidates, cand_mods = _collect_f12_candidates(root, snap)
    if not candidates:
        return None
    py_files, known_mods = _collect_py_files_and_mods(root, snap, cand_mods)
    non_test_files = [item for item in py_files if not _is_test_py_file(item[0], item[1])]
    parsed_trees, file_sym_imports, file_aliases, resolved_sym = _parse_non_test_waves(
        candidates, non_test_files, cand_mods, known_mods
    )
    roots: set[tuple[str, str]] = set()
    edges: dict[tuple[str, str], set[tuple[str, str]]] = {k: set() for k in candidates}
    _scan_f12_trees(parsed_trees, cand_mods, (candidates, file_sym_imports, file_aliases, resolved_sym), (roots, edges))
    live = _reachable_candidates(roots, edges)
    remaining = set(candidates) - live
    if remaining:
        live = _scan_f12_test_fallback(
            py_files,
            cand_mods,
            known_mods,
            remaining,
            (candidates, parsed_trees, file_sym_imports, file_aliases, resolved_sym),
        )
    return _format_unused_exports(candidates, live)


F13_MAX_CCN = 8
F13_MAX_NESTING = 3
F13_MAX_NLOC = 59
F13_NLOC_CCN_FLOOR = 3
F13_MAX_POS_PARAMS = 4
F13_MAX_CTOR_POS_PARAMS = 6
F13_SCALAR_TYPES = frozenset({"int", "str", "float", "bool", "bytes"})
F13_ENFORCED_PREFIXES = (
    "backend/app/",
    "backend/mcp_server.py",
    "backend/overlay_app.py",
    "backend/scripts/",
    "backend/evals/",
    "scripts/",
    "installer/",
    ".agents/",
    "tests/",
)
F13_LEGACY_SNAPSHOT: dict[str, tuple[str, int]] = {
    "backend/app/agent.py": ("5c71c32945562127", 29),
    "backend/app/ai/mcp_chat.py": ("4ae66ad5798475fd", 5),
    "backend/app/app_settings.py": ("a7619067269304ca", 1),
    "backend/app/build_guide.py": ("4877d4e4b9e6efb2", 7),
    "backend/app/client_log.py": ("82f0b2724f9f01c5", 4),
    "backend/app/item_compare.py": ("bd3eb4a2a70a9cda", 9),
    "backend/app/item_parser.py": ("3fd50fff3fb2f7cf", 6),
    "backend/app/item_ratings.py": ("27667e952a80d2ef", 2),
    "backend/app/item_text_table.py": ("9d466c6a4f8d4e18", 14),
    "backend/app/item_translate.py": ("1d5cdc4b44be16a1", 5),
    "backend/app/item_upgrades.py": ("fab1748dab820f0f", 3),
    "backend/app/item_value.py": ("461a2c63767378e5", 3),
    "backend/app/main.py": ("5b5677dcadcd3445", 27),
    "backend/app/mobalytics_parser.py": ("eb613e11c3c8ccbf", 10),
    "backend/app/passive_respec.py": ("060e41bd23e7ec5b", 14),
    "backend/app/passive_tree.py": ("7b67c29bb9634e67", 11),
    "backend/app/pob_details.py": ("3bdabb5435b314ca", 8),
    "backend/app/pob_engine/worker.py": ("526fe79bd82aa59e", 3),
    "backend/app/pob_gems.py": ("2d4325688dc36949", 2),
    "backend/app/pob_parser.py": ("4f84ddc30c12c919", 28),
    "backend/app/rune_advice.py": ("f94ea73017dd5b4d", 5),
    "backend/app/security/pob_sandbox.py": ("8b7b251554afbe37", 7),
    "backend/app/sessions.py": ("b19845d00564fd19", 7),
    "backend/app/squire.py": ("6e4eb2d5ec0f31fe", 13),
    "backend/app/support_advice.py": ("4768933bb904f0e6", 3),
    "backend/app/tools/equip_compared.py": ("2f31fa81eabe7cae", 1),
    "backend/app/tools/trade.py": ("bf4097893068daa5", 17),
    "backend/app/tools/trade_price.py": ("613472f08b741f70", 12),
    "backend/app/tools/wiki.py": ("15619a612b9c479b", 5),
    "backend/app/weapon_dps.py": ("a40b737231923cb0", 1),
    "backend/app/weighted_trade.py": ("5dd1579cad25655f", 2),
    "backend/evals/run_eval.py": ("854219d33b8f3a46", 6),
    "backend/mcp_server.py": ("d6cd4dc58b7f29b2", 3),
    "backend/overlay_app.py": ("b3519e405faf0577", 11),
    "backend/scripts/poe2_tool.py": ("212a9d4d1b5b31ff", 3),
    "backend/scripts/update_gem_passive_text.py": ("556d53edc83ceb4a", 2),
    "backend/scripts/update_item_translations.py": ("5b0184318865fbe7", 3),
    "backend/scripts/update_tree.py": ("36b4e89c618cfc23", 7),
    "backend/scripts/update_weapon_bases.py": ("d6d2635f1e480a1c", 2),
    "backend/tests/test_overlay_equip.py": ("c2d973271f69584c", 2),
    "backend/tests/test_passive_respec.py": ("cca9c8fbf2af8d8b", 7),
    "backend/tests/test_passive_tree.py": ("75f12f5423ddd3ca", 1),
    "backend/tests/test_pob_engine.py": ("9807868683882ed3", 3),
    "backend/tests/test_pob_sandbox.py": ("80f355618126b417", 2),
}
_F13_NESTED_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_F13_BRANCH_NODES = (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.match_case)
_F13_BRANCH_KW_RE = re.compile(r"\b(?:if|elif|for|while|except|case|and|or)\b")
_F13_NEST_KW_RE = re.compile(r"\b(?:if|for|while|with|try|match)\b")


def _is_none_annotation(ann: ast.expr) -> bool:
    if isinstance(ann, ast.Constant) and ann.value is None:
        return True
    return isinstance(ann, ast.Name) and ann.id == "None"


def _is_f13_union_scalar(ann: ast.BinOp) -> bool:
    non_none = [part for part in (ann.left, ann.right) if not _is_none_annotation(part)]
    return bool(non_none) and all(_is_f13_scalar_annotation(part) for part in non_none)


def _is_optional_subscript(ann: ast.expr | None) -> TypeGuard[ast.Subscript]:
    return isinstance(ann, ast.Subscript) and isinstance(ann.value, ast.Name) and ann.value.id == "Optional"


def _is_bitor_binop(ann: ast.expr | None) -> TypeGuard[ast.BinOp]:
    return isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr)


def _is_f13_scalar_annotation(ann: ast.expr | None) -> bool:
    if isinstance(ann, ast.Name):
        return ann.id in F13_SCALAR_TYPES
    if _is_bitor_binop(ann):
        return _is_f13_union_scalar(ann)
    if _is_optional_subscript(ann):
        return _is_f13_scalar_annotation(ann.slice)
    return False


def _node_ccn_delta(node: ast.AST) -> int:
    if isinstance(node, _F13_BRANCH_NODES):
        return 1
    if isinstance(node, ast.BoolOp):
        return len(node.values) - 1
    if isinstance(node, ast.comprehension):
        return len(node.ifs)
    return 0


def _measure_fn_ccn(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    ccn = 1
    stack: list[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, _F13_NESTED_SCOPE_NODES):
            continue
        ccn += _node_ccn_delta(node)
        stack.extend(ast.iter_child_nodes(node))
    return ccn


def _expr_nesting_depth(root_expr: ast.AST, base_depth: int) -> int:
    best = base_depth
    stack: list[tuple[ast.AST, int]] = [(root_expr, base_depth)]
    while stack:
        cur, depth = stack.pop()
        if isinstance(cur, _F13_NESTED_SCOPE_NODES):
            continue
        next_depth = depth + 1 if isinstance(cur, ast.IfExp) else depth
        best = max(best, next_depth)
        stack.extend((child, next_depth) for child in ast.iter_child_nodes(cur))
    return best


def _push_if_nesting(
    stmt: ast.If,
    depth: int,
    stack: list[tuple[ast.stmt, int]],
    *,
    has_ternary: bool,
) -> int:
    next_depth = depth + 1
    stack.extend((child, next_depth) for child in stmt.body)
    if len(stmt.orelse) == 1 and isinstance(stmt.orelse[0], ast.If):
        stack.append((stmt.orelse[0], depth))
    else:
        stack.extend((child, next_depth) for child in stmt.orelse)
    return max(next_depth, _expr_nesting_depth(stmt.test, depth)) if has_ternary else next_depth


def _push_try_or_match_nesting(
    stmt: ast.Try | ast.TryStar | ast.Match,
    depth: int,
    stack: list[tuple[ast.stmt, int]],
) -> int:
    next_depth = depth + 1
    if isinstance(stmt, ast.Match):
        for case in stmt.cases:
            stack.extend((child, next_depth) for child in case.body)
        return next_depth
    stack.extend((child, next_depth) for child in (*stmt.body, *stmt.orelse, *stmt.finalbody))
    for handler in stmt.handlers:
        stack.extend((child, next_depth) for child in handler.body)
    return next_depth


def _push_loop_or_with_nesting(
    stmt: ast.For | ast.AsyncFor | ast.While | ast.With | ast.AsyncWith,
    depth: int,
    stack: list[tuple[ast.stmt, int]],
) -> int:
    next_depth = depth + 1
    stack.extend((child, next_depth) for child in stmt.body)
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        stack.extend((child, next_depth) for child in stmt.orelse)
    return next_depth


def _push_stmt_nesting(
    stmt: ast.stmt,
    depth: int,
    stack: list[tuple[ast.stmt, int]],
    *,
    has_ternary: bool,
) -> int:
    if isinstance(stmt, ast.If):
        return _push_if_nesting(stmt, depth, stack, has_ternary=has_ternary)
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
        return _push_loop_or_with_nesting(stmt, depth, stack)
    if isinstance(stmt, (ast.Try, ast.TryStar, ast.Match)):
        return _push_try_or_match_nesting(stmt, depth, stack)
    return _expr_nesting_depth(stmt, depth) if has_ternary else depth


def _measure_fn_nesting(fn: ast.FunctionDef | ast.AsyncFunctionDef, *, has_ternary: bool = True) -> int:
    best = 0
    stack: list[tuple[ast.stmt, int]] = [(stmt, 0) for stmt in fn.body]
    while stack:
        stmt, depth = stack.pop()
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        best = max(best, _push_stmt_nesting(stmt, depth, stack, has_ternary=has_ternary))
    return best


def _is_str_expr_stmt(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def _docstring_line_span(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[int, int]:
    if not fn.body or not _is_str_expr_stmt(fn.body[0]):
        return 0, -1
    start = fn.body[0].lineno
    return start, fn.body[0].end_lineno or start


def _is_counted_code_line(raw_line: str) -> bool:
    stripped = raw_line.strip()
    return bool(stripped) and not stripped.startswith("#")


def _measure_fn_nloc(fn: ast.FunctionDef | ast.AsyncFunctionDef, lines: list[str]) -> int:
    doc_start, doc_end = _docstring_line_span(fn)
    end_line = min(len(lines), fn.end_lineno or fn.lineno)
    return sum(
        1
        for lineno in range(fn.lineno, end_line + 1)
        if not (doc_start <= lineno <= doc_end) and _is_counted_code_line(lines[lineno - 1])
    )


def _strip_receiver_arg(pos: list[ast.arg]) -> list[ast.arg]:
    return pos[1:] if (pos and pos[0].arg in ("self", "cls")) else pos


def _measure_positional_scalars(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[int, int, int]:
    pos = _strip_receiver_arg([*fn.args.posonlyargs, *fn.args.args])
    counted = max(0, len(pos) - len(fn.args.defaults))
    typed = sum(1 for arg in pos if arg.annotation is not None)
    scalars = sum(1 for arg in pos if _is_f13_scalar_annotation(arg.annotation))
    return counted, scalars, typed


def _is_sig_exempt(rel: str, fn_name: str) -> bool:
    return rel.startswith(("tests/", "backend/tests/")) or fn_name.startswith("test_")


def _within_param_limit(counts: tuple[int, int, int], limit: int) -> bool:
    counted, scalars, typed = counts
    return counted <= limit or (typed > 0 and scalars * 2 <= typed)


def _check_fn_signature_ceiling(rel: str, fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    if _is_sig_exempt(rel, fn.name):
        return None
    counts = _measure_positional_scalars(fn)
    limit = F13_MAX_CTOR_POS_PARAMS if fn.name == "__init__" else F13_MAX_POS_PARAMS
    if _within_param_limit(counts, limit):
        return None
    counted, scalars, typed = counts
    return (
        f"{rel}:{fn.lineno}: {fn.name} takes {counted} > ceiling {limit} positional parameters "
        f"({scalars}/{typed} scalar/str; group related scalars into a frozen @dataclass or make trailing flags keyword-only after '*')"
    )


def _check_fn_ccn_violation(rel: str, fn: ast.FunctionDef | ast.AsyncFunctionDef, ccn: int) -> str | None:
    if ccn <= F13_MAX_CCN:
        return None
    return (
        f"{rel}:{fn.lineno}: {fn.name} has CCN {ccn} > ceiling {F13_MAX_CCN} "
        "(extract a focused helper or replace the if/elif chain with a dispatch table)"
    )


def _check_fn_nesting_violation(
    rel: str,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    fn_src: str,
) -> str | None:
    if len(_F13_NEST_KW_RE.findall(fn_src)) <= F13_MAX_NESTING:
        return None
    nesting = _measure_fn_nesting(fn, has_ternary=" else " in fn_src)
    if nesting <= F13_MAX_NESTING:
        return None
    return (
        f"{rel}:{fn.lineno}: {fn.name} has nesting depth {nesting} > ceiling {F13_MAX_NESTING} "
        "(use early-return guard clauses or extract the inner loop/branch into a helper)"
    )


def _check_fn_nloc_violation(
    rel: str,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    lines: list[str],
    span_ccn: tuple[int, int],
) -> str | None:
    span, ccn = span_ccn
    if span <= F13_MAX_NLOC or ccn < F13_NLOC_CCN_FLOOR:
        return None
    nloc = _measure_fn_nloc(fn, lines)
    if nloc <= F13_MAX_NLOC:
        return None
    return (
        f"{rel}:{fn.lineno}: {fn.name} has code lines {nloc} > ceiling {F13_MAX_NLOC} "
        "(split phases into focused helpers under 60 NLOC)"
    )


def _fn_ccn_if_needed(fn: ast.FunctionDef | ast.AsyncFunctionDef, fn_src: str, span: int) -> int:
    b_ub = len(_F13_BRANCH_KW_RE.findall(fn_src))
    if b_ub >= F13_MAX_CCN or (span > F13_MAX_NLOC and b_ub >= F13_NLOC_CCN_FLOOR - 1):
        return _measure_fn_ccn(fn)
    return 1


def _collect_fn_shape_violations(
    rel: str,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    lines: list[str],
) -> list[str]:
    end_ln = min(len(lines), fn.end_lineno or fn.lineno)
    span = end_ln - fn.lineno + 1
    fn_src = "\n".join(lines[fn.lineno - 1 : end_ln])
    ccn = _fn_ccn_if_needed(fn, fn_src, span)
    checks = (
        _check_fn_ccn_violation(rel, fn, ccn),
        _check_fn_nesting_violation(rel, fn, fn_src),
        _check_fn_nloc_violation(rel, fn, lines, (span, ccn)),
        _check_fn_signature_ceiling(rel, fn),
    )
    return [err for err in checks if err is not None]


_ScopeDefNode = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


def _nested_scope_defs(body: list[ast.stmt]) -> list[_ScopeDefNode]:
    return [s for s in body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]


def _collect_module_functions(tree: ast.Module) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    fns: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    stack: list[_ScopeDefNode] = _nested_scope_defs(tree.body)
    while stack:
        stmt = stack.pop()
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fns.append(stmt)
        stack.extend(_nested_scope_defs(stmt.body))
    fns.sort(key=lambda node: node.lineno)
    return fns


_BRACKET_DELTA: dict[str, int] = {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}


def _count_balanced_commas(tail: str) -> int:
    depth = 0
    commas = 0
    for ch in tail:
        depth += _BRACKET_DELTA.get(ch, 0)
        if depth == 0:
            return commas
        commas += int(ch == "," and depth == 1)
    return F13_MAX_POS_PARAMS


def _def_param_comma_bound(chunk: str) -> int:
    open_idx = chunk.find("(")
    return F13_MAX_POS_PARAMS if open_idx < 0 else _count_balanced_commas(chunk[open_idx:])


_F13_METHOD_DECL_RE = re.compile(r"(?m)^    (?=(?:async\s+)?def\s+|class\s+|@[A-Za-z_])")
_F13_TRIPLE_STR_RE = re.compile(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'')
_F13_INLINE_SUITE_RE = re.compile(r"\b(?:if|for|while|with|try|match)\b[^:\n]*:[ \t]*[^#\s]")
_F13_TOP_LINE_RE = re.compile(
    r"^(?:(?:async\s+)?def\s+|class\s+|[A-Za-z_]\w*\s*[:=]|@[A-Za-z_]|if\s+__name__\b)"
)


def _blank_triple_quotes(match: re.Match[str]) -> str:
    return "\n" * match.group(0).count("\n")


def _distinct_code_indents(stripped: str) -> int:
    return len({len(ln) - len(ln.lstrip()) for ln in stripped.splitlines() if _is_counted_code_line(ln)})


def _chunk_may_exceed_nesting(stripped: str) -> bool:
    if len(_F13_NEST_KW_RE.findall(stripped)) <= F13_MAX_NESTING:
        return False
    if " else " in stripped or _F13_INLINE_SUITE_RE.search(stripped) is not None:
        return True
    return _distinct_code_indents(stripped) > F13_MAX_NESTING + 1


def _body_chunk_exceeds_bounds(stripped: str) -> bool:
    if stripped.count("def ") > 1 or stripped.count("\n") > F13_MAX_NLOC:
        return True
    return len(_F13_BRANCH_KW_RE.findall(stripped)) >= F13_MAX_CCN or _chunk_may_exceed_nesting(stripped)


def _def_chunk_needs_ast(stripped: str, *, check_sig: bool) -> bool:
    if not stripped.startswith(("def ", "async def ")):
        return stripped.startswith("class ")
    if _body_chunk_exceeds_bounds(stripped):
        return True
    return check_sig and _def_param_comma_bound(stripped) >= F13_MAX_POS_PARAMS


def _chunk_needs_ast(chunk: str, *, check_sig: bool) -> bool:
    stripped = chunk.lstrip()
    if stripped.startswith("class "):
        parts = _F13_METHOD_DECL_RE.split(chunk)[1:]
        return any(_def_chunk_needs_ast(part.lstrip(), check_sig=check_sig) for part in parts)
    return _def_chunk_needs_ast(stripped, check_sig=check_sig)


def _split_top_line_spans(masked_lines: list[str]) -> list[tuple[int, int]]:
    starts = [idx for idx, line in enumerate(masked_lines) if _F13_TOP_LINE_RE.match(line)]
    if not starts:
        return []
    ends = [*starts[1:], len(masked_lines)]
    return list(zip(starts, ends, strict=True))


def _scan_f13_tree(rel: str, tree: ast.Module, lines: list[str]) -> list[str]:
    violations: list[str] = []
    for fn in _collect_module_functions(tree):
        violations.extend(_collect_fn_shape_violations(rel, fn, lines))
    return violations


def _scan_f13_candidate_spans(
    rel: str,
    lines: list[str],
    spans: list[tuple[int, int]],
    filename: str,
) -> list[str] | None:
    violations: list[str] = []
    for start_idx, end_idx in spans:
        raw_chunk = "\n".join(lines[start_idx:end_idx])
        try:
            chunk_tree = ast.parse(raw_chunk, filename=filename)
        except SyntaxError:
            return None
        if start_idx:
            ast.increment_lineno(chunk_tree, start_idx)
        violations.extend(_scan_f13_tree(rel, chunk_tree, lines))
    return violations


def _mask_triple_strings(src: str, lines: list[str]) -> list[str]:
    if '"""' not in src and "'''" not in src:
        return lines
    return _F13_TRIPLE_STR_RE.sub(_blank_triple_quotes, src).splitlines()


def _check_f13_file(rel: str, src: str, filename: str) -> list[str]:
    lines = src.splitlines()
    cached = _AST_CACHE.get((filename, src))
    if cached is not None:
        return _scan_f13_tree(rel, cached, lines)
    is_test = rel.startswith(("tests/", "backend/tests/"))
    masked_lines = _mask_triple_strings(src, lines)
    cand_spans = [
        (s, e)
        for s, e in _split_top_line_spans(masked_lines)
        if _chunk_needs_ast("\n".join(masked_lines[s:e]), check_sig=not is_test)
    ]
    if not cand_spans:
        return []
    chunk_res = _scan_f13_candidate_spans(rel, lines, cand_spans, filename)
    return chunk_res if chunk_res is not None else _scan_f13_tree(rel, _parse_py(src, filename), lines)


def _is_f13_target_rel(rel: str, raw: bytes) -> bool:
    if not rel.endswith(".py") or not rel.startswith(F13_ENFORCED_PREFIXES):
        return False
    entry = F13_LEGACY_SNAPSHOT.get(rel)
    if entry is None:
        return True
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()[:16] != entry[0]


def _f13_file_ceiling(rel: str) -> int:
    legacy = F13_LEGACY_SNAPSHOT.get(rel)
    return legacy[1] if legacy is not None else 0


def _check_f13_code_shape_and_signature_ceilings(root: Path) -> str | None:
    snap = _get_snapshot(root)
    for rel in sorted(snap.raw_files):
        if not _is_f13_target_rel(rel, snap.raw_files[rel]):
            continue
        violations = _check_f13_file(rel, snap.text(rel), str(root / rel))
        ceiling = _f13_file_ceiling(rel)
        if len(violations) > ceiling:
            return f"{rel} exceeded code-shape ceiling ({len(violations)} > {ceiling}): {'; '.join(violations)}"
    return None


RULES = (
    ("F01_routes_auth", _check_f01_routes_auth),
    ("F02_cors_strict", _check_f02_cors_strict),
    ("F03_no_banned_cli_or_env", _check_f03_no_banned_cli_or_env),
    ("F04_tcb_and_updater", _check_f04_tcb_and_updater),
    ("F05_frontend_sse_and_fonts", _check_f05_frontend_sse_and_fonts),
    ("F06_pob_sandbox_and_jail", _check_f06_pob_sandbox_and_jail),
    ("F07_trojan_source_bidi", _check_f07_trojan_source_bidi),
    ("F08_release_exclusions", _check_f08_release_exclusions),
    ("F09_acyclic_security_ai", _check_f09_acyclic_security_ai),
    ("F10_escape_ceilings", _check_f10_escape_ceilings),
    ("F11_ci_no_exit_masking", _check_f11_ci_no_exit_masking),
    ("F12_no_unreferenced_ai_security_exports", _check_f12_no_unreferenced_ai_security_exports),
    ("F13_code_shape_and_signature_ceilings", _check_f13_code_shape_and_signature_ceilings),
)


def _run_all_rules(target: Path) -> list[str]:
    failures: list[str] = []
    for rule_id, fn in RULES:
        err = fn(target)
        if err:
            failures.append(f"FAIL {rule_id}: {err}")
        else:
            print(f"PASS {rule_id}")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    target = args.root.resolve()
    _AST_CACHE.clear()
    _ACTIVE_SNAPSHOT.clear()
    t0 = time.monotonic()
    _ACTIVE_SNAPSHOT[target] = RepoSnapshot.load(target)
    try:
        failures = _run_all_rules(target)
    finally:
        _ACTIVE_SNAPSHOT.clear()
    elapsed = time.monotonic() - t0
    if failures:
        print("\n".join(failures))
        print(f"FITNESS_FAILED count={len(failures)} elapsed={elapsed:.3f}s")
        return 1
    print(f"FITNESS_PASSED rules={len(RULES)} elapsed={elapsed:.3f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
