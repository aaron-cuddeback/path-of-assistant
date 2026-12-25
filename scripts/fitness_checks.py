from __future__ import annotations

import argparse
import ast
import hashlib
import importlib
import importlib.util
import json
import re
import shlex
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import TypeGuard

_SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = _SCRIPT_DIR.parent

def _is_escape_collector(obj: object) -> TypeGuard[Callable[[Path], Counter[str]]]:
    return callable(obj)


def _load_collect_escapes() -> Callable[[Path], Counter[str]]:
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
SKIP_DIRS = frozenset({".git", "node_modules", ".next", "out", ".venv", "__pycache__", ".quarantine", "dist"})


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _is_obj_tuple(val: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(val, tuple)


def _as_str_dict(val: object) -> dict[str, object] | None:
    if not _is_obj_dict(val):
        return None
    return {str(k): v for k, v in val.items()}


_AST_CACHE: dict[tuple[str, str], ast.Module] = {}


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


def _check_f01_routes_auth(root: Path) -> str | None:
    main_py = root / "backend" / "app" / "main.py"
    guard_py = root / "backend" / "app" / "security" / "http_guard.py"
    if not main_py.is_file() or not guard_py.is_file():
        return "missing backend/app/main.py or backend/app/security/http_guard.py"
    main_src = _read(main_py)
    if "_same_site_request" in main_src:
        return "legacy _same_site_request still present in main.py"
    if "install_security_middleware(" not in main_src:
        return "main.py does not call install_security_middleware()"

    guard_tree = _parse_py(_read(guard_py), str(guard_py))
    cors_line = -1
    local_line = -1
    for node in ast.walk(guard_tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_middleware" and node.args:
            arg0 = node.args[0]
            if isinstance(arg0, ast.Name):
                if arg0.id == "CORSMiddleware":
                    cors_line = node.lineno
                elif arg0.id == "LocalhostSecurityMiddleware":
                    local_line = node.lineno
    if cors_line == -1 or local_line == -1 or local_line < cors_line:
        return "LocalhostSecurityMiddleware must be registered after CORSMiddleware (outermost)"

    tree = _parse_py(main_src, str(main_py))
    api_routes: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("get", "post", "put", "patch", "delete") and node.args:
                first_arg = node.args[0]
                if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str) and first_arg.value.startswith("/api/"):
                    api_routes.append(first_arg.value)
    if len(api_routes) < 10:
        return f"unexpectedly few /api/ routes found via AST: {len(api_routes)}"
    return None


def _check_f02_cors_strict(root: Path) -> str | None:
    app_dir = root / "backend" / "app"
    if not app_dir.is_dir():
        return "missing backend/app"
    for p in sorted(app_dir.rglob("*.py")):
        src = _read(p)
        rel = p.relative_to(root).as_posix()
        if "allow_origin_regex" in src:
            return f"banned allow_origin_regex found in {rel}"
        if re.search(r"allow_credentials\s*=\s*True", src):
            return f"banned allow_credentials=True found in {rel}"
    return None


_DYNAMIC_IMPORT_PREFIXES = ("subprocess", "pty", "asyncio", "os", "posix", "nt")
_EXEC_PREFILTER_RE = re.compile(
    r"\b(?:subprocess|pty|create_subprocess_exec|create_subprocess_shell|"
    + "|".join(sorted(OS_EXEC_FUNCS))
    + r")\b"
)
_ESCAPED_CALL_RE = re.compile(r"\\(?:x|u|U)")
_DYN_DISPATCH_RE = re.compile(r"\b(?:getattr|__getattribute__|__import__|import_module)\b")


def _count_exec_call_sites(py_path: Path, src: str | None = None) -> list[tuple[int, str]]:
    text = src if src is not None else _read(py_path)
    if _EXEC_PREFILTER_RE.search(text) is None and not (
        _DYN_DISPATCH_RE.search(text)
        and ("asyncio" in text or "import_module" in text or "__import__" in text or _ESCAPED_CALL_RE.search(text))
    ):
        return []
    tree = _parse_py(text, str(py_path))
    sub_aliases: set[str] = set()
    sub_func_aliases: set[str] = set()
    os_aliases: set[str] = set()
    os_func_aliases: set[str] = set()
    asyncio_aliases: set[str] = set()
    asyncio_sub_aliases: set[str] = set()
    asyncio_func_aliases: set[str] = set()
    pty_aliases: set[str] = set()
    pty_func_aliases: set[str] = set()
    importlib_aliases: set[str] = set()
    import_module_aliases: set[str] = set()
    calls: list[ast.Call] = []
    value_roots: list[ast.expr] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name == "asyncio.subprocess" and alias.asname:
                    asyncio_sub_aliases.add(alias.asname)
                    continue
                if alias.asname is None:
                    top = name.split(".", 1)[0]
                    if top == "subprocess":
                        sub_aliases.add("subprocess")
                    elif top in ("os", "posix", "nt"):
                        os_aliases.add(top)
                    elif top == "asyncio":
                        asyncio_aliases.add("asyncio")
                    elif top == "pty":
                        pty_aliases.add("pty")
                    elif top == "importlib":
                        importlib_aliases.add("importlib")
                else:
                    if name == "subprocess":
                        sub_aliases.add(alias.asname)
                    elif name in ("os", "posix", "nt"):
                        os_aliases.add(alias.asname)
                    elif name == "asyncio":
                        asyncio_aliases.add(alias.asname)
                    elif name == "pty":
                        pty_aliases.add(alias.asname)
                    elif name == "importlib":
                        importlib_aliases.add(alias.asname)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    if mod == "subprocess":
                        sub_func_aliases.update(SUBPROCESS_FUNCS)
                    elif mod in ("os", "posix", "nt"):
                        os_func_aliases.update(OS_EXEC_FUNCS)
                    elif mod in ("asyncio", "asyncio.subprocess"):
                        asyncio_func_aliases.update(ASYNCIO_SUBPROCESS_FUNCS)
                    elif mod == "pty":
                        pty_func_aliases.update(PTY_EXEC_FUNCS)
                    elif mod == "importlib":
                        import_module_aliases.add("import_module")
                    continue
                bound = alias.asname or alias.name
                if mod == "subprocess" and alias.name in SUBPROCESS_FUNCS:
                    sub_func_aliases.add(bound)
                elif mod in ("os", "posix", "nt") and alias.name in OS_EXEC_FUNCS:
                    os_func_aliases.add(bound)
                elif mod == "asyncio" and alias.name == "subprocess":
                    asyncio_sub_aliases.add(bound)
                elif mod in ("asyncio", "asyncio.subprocess") and alias.name in ASYNCIO_SUBPROCESS_FUNCS:
                    asyncio_func_aliases.add(bound)
                elif mod == "pty" and alias.name in PTY_EXEC_FUNCS:
                    pty_func_aliases.add(bound)
                elif mod == "importlib" and alias.name == "import_module":
                    import_module_aliases.add(bound)
        elif isinstance(node, ast.Call):
            calls.append(node)
        elif isinstance(node, ast.Assign):
            value_roots.append(node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            value_roots.append(node.value)
        elif isinstance(node, ast.Return) and node.value is not None:
            value_roots.append(node.value)

    if os_aliases and "getattr" not in text and _OS_EXEC_NAME_RE.search(text) is None:
        os_aliases.clear()

    has_exec_aliases = bool(
        sub_aliases
        or sub_func_aliases
        or os_aliases
        or os_func_aliases
        or asyncio_aliases
        or asyncio_sub_aliases
        or asyncio_func_aliases
        or pty_aliases
        or pty_func_aliases
    )
    has_dyn_import = bool(importlib_aliases or import_module_aliases or "__import__" in text)
    if not has_exec_aliases and not has_dyn_import:
        return []

    def _is_asyncio_sub_expr(expr: ast.expr) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in asyncio_sub_aliases
        return (
            isinstance(expr, ast.Attribute)
            and isinstance(expr.value, ast.Name)
            and expr.value.id in asyncio_aliases
            and expr.attr == "subprocess"
        )

    def _exec_ref_kind(expr: ast.expr) -> str | None:
        if isinstance(expr, ast.Attribute):
            if isinstance(expr.value, ast.Name):
                vid, attr = expr.value.id, expr.attr
                if vid in sub_aliases and attr in SUBPROCESS_FUNCS:
                    return f"subprocess.{attr}"
                if vid in os_aliases and attr in OS_EXEC_FUNCS:
                    return f"os.{attr}"
                if vid in asyncio_aliases and attr in ASYNCIO_SUBPROCESS_FUNCS:
                    return f"asyncio.{attr}"
                if vid in asyncio_sub_aliases and attr in ASYNCIO_SUBPROCESS_FUNCS:
                    return f"asyncio.subprocess.{attr}"
                if vid in pty_aliases and attr in PTY_EXEC_FUNCS:
                    return f"pty.{attr}"
            elif _is_asyncio_sub_expr(expr.value) and expr.attr in ASYNCIO_SUBPROCESS_FUNCS:
                return f"asyncio.subprocess.{expr.attr}"
        elif isinstance(expr, ast.Name):
            if expr.id in sub_func_aliases:
                return f"from_subprocess:{expr.id}"
            if expr.id in os_func_aliases:
                return f"from_os:{expr.id}"
            if expr.id in asyncio_func_aliases:
                return f"from_asyncio:{expr.id}"
            if expr.id in pty_func_aliases:
                return f"from_pty:{expr.id}"
        return None

    def _getattr_target(expr: ast.expr) -> tuple[str, frozenset[str], bool] | None:
        if isinstance(expr, ast.Name):
            if expr.id in sub_aliases:
                return ("subprocess", SUBPROCESS_FUNCS, True)
            if expr.id in os_aliases:
                return ("os", OS_EXEC_FUNCS, False)
            if expr.id in asyncio_aliases:
                return ("asyncio", ASYNCIO_SUBPROCESS_FUNCS, True)
            if expr.id in asyncio_sub_aliases:
                return ("asyncio.subprocess", ASYNCIO_SUBPROCESS_FUNCS, True)
            if expr.id in pty_aliases:
                return ("pty", PTY_EXEC_FUNCS, True)
        elif _is_asyncio_sub_expr(expr):
            return ("asyncio.subprocess", ASYNCIO_SUBPROCESS_FUNCS, True)
        return None

    def _dynamic_import_target(call: ast.Call) -> str | None:
        is_importer = (
            isinstance(call.func, ast.Name) and (call.func.id == "__import__" or call.func.id in import_module_aliases)
        ) or (
            isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id in importlib_aliases
            and call.func.attr == "import_module"
        )
        if not is_importer:
            return None
        target_expr: ast.expr | None = call.args[0] if call.args else None
        if target_expr is None:
            for kw in call.keywords:
                if kw.arg == "name":
                    target_expr = kw.value
                    break
        if isinstance(target_expr, ast.Constant) and isinstance(target_expr.value, str):
            val = target_expr.value
            if val in _DYNAMIC_IMPORT_PREFIXES or val.startswith(tuple(f"{p}." for p in _DYNAMIC_IMPORT_PREFIXES)):
                return val
        return None

    seen: set[tuple[int, int]] = set()
    hits: list[tuple[int, str]] = []

    def _record(expr: ast.expr, kind: str) -> None:
        key = (expr.lineno, expr.col_offset)
        if key not in seen:
            seen.add(key)
            hits.append((expr.lineno, kind))

    def _collect_value_refs(expr: ast.expr) -> None:
        kind = _exec_ref_kind(expr)
        if kind is not None:
            _record(expr, kind)
            return
        if isinstance(expr, ast.Call):
            return
        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                _collect_value_refs(child)

    for call in calls:
        if has_exec_aliases:
            kind = _exec_ref_kind(call.func)
            if kind is not None:
                _record(call.func, kind)
        if has_dyn_import:
            dyn_mod = _dynamic_import_target(call)
            if dyn_mod is not None:
                _record(call, f"dynamic_import:{dyn_mod}")
        if has_exec_aliases:
            ga_pair: tuple[ast.expr, ast.expr] | None = None
            if isinstance(call.func, ast.Name) and call.func.id == "getattr" and len(call.args) >= 2:
                ga_pair = (call.args[0], call.args[1])
            elif isinstance(call.func, ast.Attribute) and call.func.attr == "__getattribute__" and len(call.args) >= 1:
                ga_pair = (call.func.value, call.args[0])
            if ga_pair is not None:
                tgt = _getattr_target(ga_pair[0])
                if tgt is not None:
                    label, func_set, allow_dynamic = tgt
                    attr_arg = ga_pair[1]
                    if isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str):
                        if attr_arg.value in func_set:
                            _record(call, f"getattr:{label}.{attr_arg.value}")
                    elif allow_dynamic:
                        _record(call, f"getattr:{label}.<dynamic>")
            for arg in call.args:
                _collect_value_refs(arg)
            for kw in call.keywords:
                _collect_value_refs(kw.value)
    if has_exec_aliases:
        for expr in value_roots:
            _collect_value_refs(expr)
    return sorted(hits)


def _check_f03_no_banned_cli_or_env(root: Path) -> str | None:
    app_dir = root / "backend" / "app"
    if not app_dir.is_dir():
        return "missing backend/app"
    app_sources: dict[str, str] = {}
    for p in sorted(app_dir.rglob("*.py")):
        src = _read(p)
        rel = p.relative_to(root).as_posix()
        app_sources[rel] = src
        for tok in BANNED_CLI_TOKENS:
            if tok in src:
                return f"banned CLI token {tok!r} in {rel}"
        if "{**os.environ" in src:
            return f"raw os.environ spread found in {rel}"
    for restricted in ("backend/app/agent.py", "backend/app/cli_models.py"):
        src = app_sources.get(restricted)
        if src is not None and ("subprocess" in src or "create_subprocess_exec" in src):
            tree = _parse_py(src, str(root / restricted))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import) and any(alias.name == "subprocess" for alias in node.names):
                    return f"subprocess import forbidden in {restricted}"
                if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                    return f"subprocess import forbidden in {restricted}"
                if isinstance(node, ast.Attribute) and node.attr == "create_subprocess_exec":
                    return f"create_subprocess_exec forbidden in {restricted}"
    targets: set[str] = set(TCB_PYTHON_FILES) | set(EXEC_CALL_CEILINGS.keys()) | set(EXTRA_F03_FILES) | set(app_sources.keys())
    scripts_dir = root / "backend" / "scripts"
    if scripts_dir.is_dir():
        for sp in sorted(scripts_dir.glob("*.py")):
            targets.add(sp.relative_to(root).as_posix())
    for rel in sorted(targets):
        path = root / rel
        if not path.is_file():
            continue
        hits = _count_exec_call_sites(path, app_sources.get(rel))
        limit = EXEC_CALL_CEILINGS.get(rel, 0)
        if len(hits) > limit:
            summary = ", ".join(f"{line}:{kind}" for line, kind in hits)
            return f"exec call-site ceiling exceeded in {rel}: {len(hits)} > {limit} ({summary})"
    return None


def _check_f04_tcb_and_updater(root: Path) -> str | None:
    for rel in DELETED_LEGACY_FILES:
        if (root / rel).exists():
            return f"deleted legacy file still exists: {rel}"
    for req_rel in ("backend/requirements.txt", "backend/requirements.lock.txt"):
        rp = root / req_rel
        if rp.is_file() and re.search(r"(?im)^anthropic(?:\b|==|>=|<=)", _read(rp)):
            return f"anthropic dependency still present in {req_rel}"
    updater_py = root / "backend" / "app" / "updater.py"
    if not updater_py.is_file():
        return "missing backend/app/updater.py"
    src = _read(updater_py)
    if "def is_protected_path" not in src:
        return "updater.py must continue exporting is_protected_path"
    guard_py = root / "backend" / "app" / "security" / "updater_guard.py"
    for check_p in (updater_py, guard_py):
        if not check_p.is_file():
            continue
        c_src = _read(check_p)
        for banned in ("httpx.", "zipfile.", "urllib.request"):
            if banned in c_src:
                return f"{check_p.relative_to(root).as_posix()} still contains remote/zip primitive {banned!r}"
    return None


def _check_f05_frontend_sse_and_fonts(root: Path) -> str | None:
    fe_src = root / "frontend" / "src"
    if not fe_src.is_dir():
        return "missing frontend/src"
    for p in sorted(fe_src.rglob("*")):
        if p.suffix not in (".ts", ".tsx", ".js", ".jsx"):
            continue
        src = _read(p)
        rel = p.relative_to(root).as_posix()
        if "new EventSource(" in src:
            return f"raw EventSource found in {rel}"
        if "next/font/google" in src:
            return f"online next/font/google import found in {rel}"
    return None


def _check_f06_pob_sandbox_and_jail(root: Path) -> str | None:
    sandbox_py = root / "backend" / "app" / "security" / "pob_sandbox.py"
    jail_lua = root / "backend" / "app" / "pob_engine" / "capability_jail.lua"
    worker_py = root / "backend" / "app" / "pob_engine" / "worker.py"
    init_py = root / "backend" / "app" / "pob_engine" / "__init__.py"
    for p in (sandbox_py, jail_lua, worker_py, init_py):
        if not p.is_file():
            return f"missing required sandbox file: {p.relative_to(root).as_posix()}"
    jail_src = _read(jail_lua)
    if 'find("%.%.", 1, true)' in jail_src:
        return 'capability_jail.lua uses regex pattern "%.%." with plain=true'
    for req in (
        'find("..", 1, true)',
        'package.path = ""',
        "package.loaders[2] = _jailed_lua_loader",
        "io.stdout = nil",
        "io.write = nil",
        "byte(1) == 27",
    ):
        if req not in jail_src:
            return f"capability_jail.lua missing required hardening clause: {req}"
    if "CAPABILITY_JAIL_LUA" not in _read(worker_py):
        return "worker.py does not load CAPABILITY_JAIL_LUA"
    if "verify_worker_sandbox_enforced" not in _read(worker_py):
        return "worker.py does not call verify_worker_sandbox_enforced"
    sandbox_src = _read(sandbox_py)
    for req in ("--mount", "--map-root-user", "CREATE_SUSPENDED", "IsProcessInJob", "apply_linux_fs_isolation"):
        if req not in sandbox_src:
            return f"pob_sandbox.py missing required OS sandbox clause: {req}"
    if "pob_sandbox" not in _read(init_py):
        return "pob_engine/__init__.py does not use pob_sandbox"
    return None


def _check_f07_trojan_source_bidi(root: Path) -> str | None:
    import os

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        dp = Path(dirpath)
        for fname in sorted(filenames):
            p = dp / fname
            if p.suffix not in TEXT_SUFFIXES:
                continue
            rel = p.relative_to(root).as_posix()
            if rel.startswith("backend/data/") and rel.endswith(".json"):
                continue
            if BIDI_CHARS_RE.search(_read(p)):
                return f"Trojan Source bidi control character found in {rel}"
    return None


def _check_f08_release_exclusions(root: Path) -> str | None:
    build_py = root / "installer" / "build_release.py"
    if not build_py.is_file():
        return "missing installer/build_release.py"
    src = _read(build_py)
    for req in (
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
    ):
        if req not in src:
            return f"installer/build_release.py missing exclusion entry {req!r}"
    for wf_rel in (".github/workflows/ci.yml", ".github/workflows/release.yml"):
        wf_path = root / wf_rel
        if not wf_path.is_file():
            continue
        wf_text = _read(wf_path)
        if "build_release.py --verify-archive" not in wf_text:
            return f"{wf_rel} must verify release bundles with 'python installer/build_release.py --verify-archive'"
        if "zipfile.ZipFile(" in wf_text:
            return f"{wf_rel} contains inline zipfile.ZipFile check; use 'python installer/build_release.py --verify-archive'"
        if 'test ! -e "$TMP_CHECK/PathOfAssistant/.quarantine"' in wf_text:
            return f"{wf_rel} contains inline tar exclusion checks; use 'python installer/build_release.py --verify-archive'"
    spec = importlib.util.spec_from_file_location("_poa_build_release_check", build_py)
    if spec is None or spec.loader is None:
        return "could not load installer/build_release.py"
    saved_path = list(sys.path)
    saved_updater = sys.modules.get("app.updater")
    saved_app = sys.modules.get("app")
    try:
        for k in list(sys.modules):
            if k == "app" or k.startswith("app."):
                del sys.modules[k]
        sys.path.insert(0, str(root / "backend"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        allow_prefixes = getattr(mod, "ALLOWED_RELEASE_PREFIXES", None)
        allow_exact = getattr(mod, "ALLOWED_RELEASE_EXACT", None)
        verify_fn = getattr(mod, "verify_archive", None)
        if not _is_obj_tuple(allow_prefixes) or not isinstance(allow_exact, (set, frozenset)):
            return "installer/build_release.py must define ALLOWED_RELEASE_PREFIXES and ALLOWED_RELEASE_EXACT"
        prefixes = [p for p in allow_prefixes if isinstance(p, str)]
        if len(prefixes) != len(allow_prefixes):
            return "installer/build_release.py ALLOWED_RELEASE_PREFIXES entries must be strings"
        if not callable(verify_fn):
            return "installer/build_release.py must define verify_archive()"
        fn = mod._should_include_tracked
        must_exclude = (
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
        for sample in must_exclude:
            if fn(sample):
                return f"_should_include_tracked allowed excluded path {sample!r}"
        for rel in mod._list_repo_files():
            if not fn(rel):
                continue
            if rel in allow_exact or any(rel.startswith(p) for p in prefixes):
                continue
            return f"_should_include_tracked allowed non-allowlisted path {rel!r}"
    finally:
        sys.path[:] = saved_path
        for k in list(sys.modules):
            if k == "app" or k.startswith("app."):
                del sys.modules[k]
        if saved_app is not None:
            sys.modules["app"] = saved_app
        if saved_updater is not None:
            sys.modules["app.updater"] = saved_updater
    return None


def _check_f09_acyclic_security_ai(root: Path) -> str | None:
    nodes: dict[str, set[str]] = {}
    for pkg in ("security", "ai"):
        pkg_dir = root / "backend" / "app" / pkg
        if not pkg_dir.is_dir():
            continue
        for p in sorted(pkg_dir.glob("*.py")):
            mod_name = f"app.{pkg}" if p.stem == "__init__" else f"app.{pkg}.{p.stem}"
            pkg_parts = mod_name.split(".") if p.stem == "__init__" else mod_name.split(".")[:-1]
            deps: set[str] = set()
            tree = _parse_py(_read(p), str(p))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    resolved_mod = node.module or ""
                    if node.level > 0:
                        trim = node.level - 1
                        base_parts = pkg_parts[: len(pkg_parts) - trim] if trim <= len(pkg_parts) else []
                        resolved_mod = ".".join(base_parts + ([resolved_mod] if resolved_mod else []))
                    targets = [resolved_mod] if resolved_mod else []
                    for alias in node.names:
                        if resolved_mod and alias.name != "*":
                            targets.append(f"{resolved_mod}.{alias.name}")
                    for tgt in targets:
                        if pkg == "security" and tgt in ("app.main", "app.agent"):
                            return f"{mod_name} must not import {tgt}"
                        if tgt.startswith(("app.security.", "app.ai.")):
                            deps.add(tgt)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if pkg == "security" and alias.name in ("app.main", "app.agent"):
                            return f"{mod_name} must not import {alias.name}"
                        if alias.name.startswith(("app.security.", "app.ai.")):
                            deps.add(alias.name)
            nodes[mod_name] = deps

    state: dict[str, int] = {}

    def dfs(u: str) -> str | None:
        state[u] = 1
        for v in nodes.get(u, ()):
            if v not in nodes:
                continue
            if state.get(v) == 1:
                return f"circular import cycle involving {u} -> {v}"
            if state.get(v, 0) == 0:
                err = dfs(v)
                if err:
                    return err
        state[u] = 2
        return None

    for n in sorted(nodes):
        if state.get(n, 0) == 0:
            err = dfs(n)
            if err:
                return err
    return None


def _check_f10_escape_ceilings(root: Path) -> str | None:
    baseline_path = root / "policy" / "diagnostic-baseline.json"
    if not baseline_path.is_file():
        return "missing policy/diagnostic-baseline.json"
    baseline = json.loads(_read(baseline_path)).get("counts", {})
    counts = collect_escapes(root)
    tcb_set = frozenset(TCB_ALL_FILES)
    for key, val in sorted(counts.items()):
        parts = key.split("|", 2)
        if len(parts) == 3 and parts[1] in tcb_set:
            if val > 0:
                return f"TCB zero-debt escape violated: {key} {val} > 0"
            continue
        limit = int(baseline.get(key, 0))
        if val > limit:
            return f"escape ceiling exceeded: {key} {val} > {limit}"
    return None


_EXIT_WRAPPER_PREFIX = r"(?:(?:command|builtin)(?:\s+(?:-p|--))*\s+)*"
_EXIT_ZERO_TAIL = r"exit(?:\s+[\"']?0+[\"']?(?=$|[\s;&|)#}])|(?=\s*(?:$|[;&|)#}])))"
_SEMI_EXIT_ZERO_RE = re.compile(rf";\s*{_EXIT_WRAPPER_PREFIX}{_EXIT_ZERO_TAIL}", re.IGNORECASE)
_LINE_EXIT_ZERO_RE = re.compile(rf"^{_EXIT_WRAPPER_PREFIX}{_EXIT_ZERO_TAIL}", re.IGNORECASE)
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


def _blank_quotes(line: str) -> str:
    out: list[str] = []
    in_sq = False
    in_dq = False
    escaped = False
    for ch in line:
        if escaped:
            escaped = False
            out.append(" " if (in_sq or in_dq) else ch)
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            out.append(" " if in_dq else ch)
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append(ch)
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append(ch)
            continue
        out.append(" " if (in_sq or in_dq) else ch)
    return "".join(out)


def _strip_shell_comments_and_join(script: str) -> list[str]:
    stripped_lines: list[str] = []
    for raw in script.splitlines():
        in_sq = False
        in_dq = False
        escaped = False
        cut = len(raw)
        for i, ch in enumerate(raw):
            if escaped:
                escaped = False
                continue
            if ch == "\\" and not in_sq:
                escaped = True
                continue
            if ch == "'" and not in_dq:
                in_sq = not in_sq
                continue
            if ch == '"' and not in_sq:
                in_dq = not in_dq
                continue
            if ch == "#" and not in_sq and not in_dq and (i == 0 or raw[i - 1] in " \t;()|&"):
                cut = i
                break
        stripped_lines.append(raw[:cut].rstrip())
    joined: list[str] = []
    buf = ""
    for line in stripped_lines:
        s = line.strip()
        if not s and not buf:
            continue
        if s.endswith("\\"):
            bs_count = len(s) - len(s.rstrip("\\"))
            if bs_count % 2 == 1:
                buf += s[:-1] + " "
                continue
        if buf:
            joined.append((buf + s).strip())
            buf = ""
        else:
            joined.append(s)
    if buf:
        joined.append(buf.strip())
    return joined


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
        val = _unwrap_expr(raw)
        return val not in ("", "false", "0")
    return True


def _is_always_false_if(raw: object) -> bool:
    if raw is False:
        return True
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw == 0
    if isinstance(raw, str):
        return _unwrap_expr(raw) in ("false", "0")
    return False


def _has_pytest_rs_flag(args: list[str]) -> bool:
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            return False
        if tok == "--reportchars":
            if i + 1 < len(args) and "s" in args[i + 1]:
                return True
            i += 2
            continue
        if tok.startswith("--reportchars="):
            if "s" in tok.split("=", 1)[1]:
                return True
            i += 1
            continue
        if tok in _PYTEST_VALUE_FLAGS:
            i += 2
            continue
        if len(tok) > 2 and tok[:2] in _PYTEST_VALUE_FLAGS:
            i += 1
            continue
        if tok.startswith("-") and not tok.startswith("--") and len(tok) >= 2:
            chars = tok[1:]
            for idx, ch in enumerate(chars):
                if ch == "r":
                    tail = chars[idx + 1 :]
                    if tail:
                        if "s" in tail:
                            return True
                        break
                    if i + 1 < len(args) and "s" in args[i + 1]:
                        return True
                    i += 1
                    break
                if ch in _PYTEST_SHORT_VALUE_CHARS:
                    break
        i += 1
    return False


def _split_line_segments_with_sep(line: str, *, split_pipes: bool = True) -> list[tuple[str, str]]:
    segs: list[tuple[str, str]] = []
    buf: list[str] = []
    prev_sep = ""
    in_sq = False
    in_dq = False
    escaped = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if escaped:
            escaped = False
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            buf.append(ch)
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            buf.append(ch)
            i += 1
            continue
        if not in_sq and not in_dq:
            if line[i : i + 2] in ("&&", "||"):
                segs.append((prev_sep, "".join(buf)))
                prev_sep = line[i : i + 2]
                buf = []
                i += 2
                continue
            if ch == ";" or (split_pipes and ch == "|"):
                segs.append((prev_sep, "".join(buf)))
                prev_sep = ch
                buf = []
                i += 1
                continue
        buf.append(ch)
        i += 1
    segs.append((prev_sep, "".join(buf)))
    return segs


def _split_line_segments(line: str, *, split_pipes: bool = True) -> list[str]:
    return [seg for _sep, seg in _split_line_segments_with_sep(line, split_pipes=split_pipes)]


def _is_pure_pipefail_enable(seg: str) -> bool:
    stripped = seg.strip()
    if not stripped or any(ch in _PURE_PIPEFAIL_BAD_CHARS for ch in stripped):
        return False
    tokens = stripped.split()
    if len(tokens) < 3 or tokens[0] != "set":
        return False
    has_pipefail = False
    k = 1
    while k < len(tokens):
        tok = tokens[k]
        if _PURE_OPT_FLAG_RE.fullmatch(tok) is None:
            return False
        if tok.endswith("o"):
            if k + 1 >= len(tokens):
                return False
            opt = tokens[k + 1]
            if _PURE_OPT_NAME_RE.fullmatch(opt) is None:
                return False
            if opt == "pipefail":
                has_pipefail = True
            k += 2
            continue
        k += 1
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
    if run_cfg is None:
        return None
    return run_cfg.get("shell")


def _resolve_step_shell(
    raw_doc: dict[object, object],
    job_dict: dict[str, object],
    step_dict: dict[str, object],
) -> object:
    if "shell" in step_dict and step_dict["shell"] is not None:
        return step_dict["shell"]
    job_shell = _defaults_run_shell(job_dict)
    if job_shell is not None:
        return job_shell
    doc_shell = _defaults_run_shell(raw_doc)
    if doc_shell is not None:
        return doc_shell
    if "windows" in str(job_dict.get("runs-on") or "").lower():
        return "pwsh"
    return None


def _check_step_pipefail(
    logical_lines: list[str],
    eff_shell: object,
    env_keys: set[str],
    rel: str,
    job_id: str,
    idx: int,
) -> str | None:
    unquoted_lines = [_blank_quotes(line) for line in logical_lines]
    if not any(_PIPE_VERIFY_RE.search(uq) for uq in unquoted_lines):
        return None
    if eff_shell is not None and (not isinstance(eff_shell, str) or eff_shell.lower() != "bash"):
        return (
            f"verification command piped without pipefail in {rel} ({job_id}#{idx}) "
            "(unsupported shell for POSIX pipefail)"
        )
    if env_keys & {"BASH_ENV", "ENV", "SHELLOPTS"}:
        return (
            f"verification command piped without pipefail in {rel} ({job_id}#{idx}) "
            "(shell startup/option env override disallowed)"
        )
    if any(_PIPEFAIL_STEP_META_RE.search(uq) for uq in unquoted_lines):
        return (
            f"verification command piped without pipefail in {rel} ({job_id}#{idx}) "
            "(shell metaprogramming disallowed in piped verification step)"
        )
    pipefail_on = False
    pending_cond = False
    for line, uq in zip(logical_lines, unquoted_lines, strict=True):
        for prev_sep, seg in _split_line_segments_with_sep(line, split_pipes=False):
            unquoted_seg = _blank_quotes(seg)
            seg_stripped = unquoted_seg.strip()
            if not seg_stripped:
                continue
            unconditional = not pending_cond and prev_sep in ("", ";")
            pending_cond = False
            if _PIPE_VERIFY_RE.search(unquoted_seg):
                if (
                    not (pipefail_on and unconditional)
                    or _PIPE_VERIFY_CTRL_PREFIX_RE.match(seg_stripped)
                    or bool(_BACKGROUND_AMP_RE.search(unquoted_seg))
                ):
                    return (
                        f"verification command piped without pipefail in {rel} ({job_id}#{idx}) "
                        "(remove the pipe or put 'set -eo pipefail' immediately before it)"
                    )
                pipefail_on = False
            elif unconditional and _is_pure_pipefail_enable(seg):
                pipefail_on = True
            else:
                pipefail_on = False
        pending_cond = uq.rstrip().endswith(("&&", "||"))
    return None


def _check_no_local_yaml_shadow(root: Path) -> str | None:
    for rel in ("scripts/yaml.py", "scripts/yaml", "yaml.py", "yaml"):
        candidate = root / rel
        if candidate.exists() or candidate.is_symlink():
            return f"disallowed local yaml shadow module: {rel}"
    return None


def _load_pyyaml(target_root: Path) -> tuple[ModuleType, type[Exception]]:
    resolved_target = target_root.resolve()
    blocked_dirs = {_SCRIPT_DIR, ROOT, resolved_target, (resolved_target / "scripts").resolve()}

    def _is_shadowed_path(file_path: object) -> bool:
        if not isinstance(file_path, str):
            return True
        rp = Path(file_path).resolve()
        return rp.parent in blocked_dirs or rp.parent.parent in blocked_dirs

    def _is_blocked_entry(entry: str) -> bool:
        try:
            rp = (Path.cwd() if entry == "" else Path(entry)).resolve()
        except OSError:
            return False
        return rp in blocked_dirs

    saved_path = list(sys.path)
    existing = sys.modules.get("yaml")
    if existing is not None and _is_shadowed_path(getattr(existing, "__file__", None)):
        del sys.modules["yaml"]
    sys.path[:] = [p for p in saved_path if not _is_blocked_entry(p)]
    try:
        mod = importlib.import_module("yaml")
    finally:
        sys.path[:] = saved_path
    if _is_shadowed_path(getattr(mod, "__file__", None)):
        raise RuntimeError("PyYAML unavailable or shadowed")
    if not callable(getattr(mod, "safe_load", None)):
        raise RuntimeError("PyYAML unavailable or shadowed")
    yaml_err = getattr(mod, "YAMLError", None)
    if not (isinstance(yaml_err, type) and issubclass(yaml_err, Exception)):
        raise RuntimeError("PyYAML unavailable or shadowed")
    return mod, yaml_err


def _iter_pytest_args_from_line(line: str) -> list[list[str]]:
    found: list[list[str]] = []
    for seg in _split_line_segments(line):
        seg = seg.strip()
        if not seg:
            continue
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if _ENV_ASSIGN_RE.match(tok) or tok in _SIMPLE_WRAPPERS:
                i += 1
                continue
            base = tok.replace("\\", "/").rsplit("/", 1)[-1].lower()
            if base == "timeout":
                i += 1
                while i < len(tokens) and tokens[i].startswith("-"):
                    if tokens[i] in _TIMEOUT_VALUE_FLAGS:
                        i += 2
                    else:
                        i += 1
                if i < len(tokens):
                    i += 1
                continue
            break
        rem = tokens[i:]
        if not rem:
            continue
        cmd_base = rem[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe").removesuffix(".cmd")
        if cmd_base in ("pytest", "py.test"):
            found.append(rem[1:])
            continue
        if _PYTHON_BIN_RE.match(cmd_base) or cmd_base == "py":
            j = 1
            while j < len(rem):
                tok = rem[j]
                if tok in _PY_VALUE_FLAGS:
                    j += 2
                    continue
                if tok == "-m":
                    if j + 1 < len(rem) and rem[j + 1] in ("pytest", "py.test"):
                        found.append(rem[j + 2 :])
                    break
                if tok.startswith("-m") and tok[2:] in ("pytest", "py.test"):
                    found.append(rem[j + 1 :])
                    break
                if tok.startswith("-"):
                    j += 1
                    continue
                break
    return found


def _check_workflow_yaml_hygiene(text: str, rel: str, *, target_root: Path = ROOT) -> str | None:
    yaml_mod, yaml_err_cls = _load_pyyaml(target_root)
    safe_load = getattr(yaml_mod, "safe_load", None)
    if not callable(safe_load):
        return "PyYAML unavailable or shadowed"
    try:
        raw_doc: object = safe_load(text)
    except yaml_err_cls as exc:
        return f"invalid workflow YAML in {rel}: {exc}"
    if not _is_obj_dict(raw_doc):
        return f"invalid workflow YAML in {rel}: root must be a mapping"
    raw_jobs = raw_doc.get("jobs")
    if not _is_obj_dict(raw_jobs):
        return None
    doc_env = _env_key_set(raw_doc.get("env"))
    for raw_job_id, raw_job in raw_jobs.items():
        job_id = raw_job_id if isinstance(raw_job_id, str) else str(raw_job_id)
        job_dict = _as_str_dict(raw_job)
        if job_dict is None:
            continue
        job_env = doc_env | _env_key_set(job_dict.get("env"))
        job_coe = _is_continue_on_error_enabled(job_dict.get("continue-on-error"))
        job_if_false = _is_always_false_if(job_dict.get("if"))
        raw_steps = job_dict.get("steps")
        if not _is_obj_list(raw_steps):
            continue
        for idx, raw_step in enumerate(raw_steps):
            step_dict = _as_str_dict(raw_step)
            if step_dict is None:
                continue
            raw_run = step_dict.get("run")
            if not isinstance(raw_run, str):
                continue
            step_env = job_env | _env_key_set(step_dict.get("env"))
            eff_shell = _resolve_step_shell(raw_doc, job_dict, step_dict)
            logical_lines = _strip_shell_comments_and_join(raw_run)
            cleaned = "\n".join(logical_lines)
            if _VERIFY_KW_RE.search(cleaned):
                if job_coe or _is_continue_on_error_enabled(step_dict.get("continue-on-error")):
                    scope = "job" if job_coe else "step"
                    return f"continue-on-error: true on verification {scope} in {rel} ({job_id}#{idx})"
                if job_if_false or _is_always_false_if(step_dict.get("if")):
                    scope = "job" if job_if_false else "step"
                    return f"always-false 'if' condition on verification {scope} in {rel} ({job_id}#{idx})"
                if eff_shell is not None and (not isinstance(eff_shell, str) or eff_shell.lower() not in ("bash", "pwsh")):
                    return (
                        f"unsupported shell {eff_shell!r} on verification step in {rel} ({job_id}#{idx}) "
                        "(use default, 'bash', or 'pwsh')"
                    )
            saw_verify = False
            for line in logical_lines:
                unquoted = _blank_quotes(line)
                if "||" in unquoted:
                    return (
                        f"exit-code masking ('||') found in {rel} ({job_id}#{idx}): "
                        f"{line} (remove the fallback so failures stop the job)"
                    )
                if saw_verify and _LINE_EXIT_ZERO_RE.match(line.strip()):
                    return (
                        f"exit-code masking ('exit 0') found in {rel} ({job_id}#{idx}): "
                        f"{line} (remove the fallback so failures stop the job)"
                    )
                v_match = _VERIFY_KW_RE.search(unquoted)
                if v_match:
                    saw_verify = True
                    if _SEMI_EXIT_ZERO_RE.search(line[v_match.end() :]):
                        return (
                            f"exit-code masking ('; exit 0') found in {rel} ({job_id}#{idx}): "
                            f"{line} (remove the fallback so failures stop the job)"
                        )
            pf_err = _check_step_pipefail(logical_lines, eff_shell, step_env, rel, job_id, idx)
            if pf_err:
                return pf_err
            for line in logical_lines:
                for pytest_args in _iter_pytest_args_from_line(line):
                    if not _has_pytest_rs_flag(pytest_args):
                        return (
                            f"pytest call missing -rs skip summary in {rel} ({job_id}#{idx}): "
                            f"pytest {' '.join(pytest_args)} "
                            "(add '-rs' or include 's' in '--reportchars=...')"
                        )
    return None


def _workflow_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _check_workflow_hashes(root: Path, workflows: list[Path]) -> str | None:
    policy_dir = root / "policy"
    if policy_dir.is_symlink():
        return "policy directory must not be a symlink"
    lock_path = policy_dir / "workflow-hashes.json"
    if lock_path.is_symlink() or not lock_path.is_file():
        return "missing or symlinked policy/workflow-hashes.json"
    try:
        raw_lock: object = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return f"invalid policy/workflow-hashes.json: {exc}"
    lock_dict = _as_str_dict(raw_lock)
    if lock_dict is None:
        return "invalid policy/workflow-hashes.json: root must be a mapping"
    raw_entries = lock_dict.get("workflows")
    entries = _as_str_dict(raw_entries)
    if entries is None:
        return "invalid policy/workflow-hashes.json: 'workflows' must be a mapping"
    expected: dict[str, str] = {}
    seen_cf: set[str] = set()
    for key, val in entries.items():
        if _WORKFLOW_KEY_RE.fullmatch(key) is None:
            return f"invalid workflow lockfile key '{key}' in policy/workflow-hashes.json"
        key_cf = key.casefold()
        if key_cf in seen_cf:
            return f"duplicate case-folded workflow lockfile key '{key}' in policy/workflow-hashes.json"
        seen_cf.add(key_cf)
        if not isinstance(val, str) or _SHA256_HEX_RE.fullmatch(val) is None:
            return f"invalid sha256 digest for '{key}' in policy/workflow-hashes.json"
        expected[key] = val
    actual = {wf.relative_to(root).as_posix(): _workflow_sha256(wf) for wf in workflows}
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


def _check_f11_ci_no_exit_masking(root: Path) -> str | None:
    shadow_err = _check_no_local_yaml_shadow(root)
    if shadow_err:
        return shadow_err
    wf_dir = root / ".github" / "workflows"
    if wf_dir.is_symlink() or not wf_dir.is_dir():
        return "missing or symlinked .github/workflows directory"
    workflows: list[Path] = []
    for entry in sorted(wf_dir.iterdir()):
        rel = entry.relative_to(root).as_posix()
        if entry.is_symlink():
            return f"symlinked workflow entry disallowed: {rel}"
        if not entry.is_file():
            return f"non-file entry disallowed in .github/workflows: {rel}"
        if entry.suffix.lower() not in (".yml", ".yaml"):
            return f"unexpected non-workflow file in .github/workflows: {rel}"
        try:
            text = entry.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return f"unreadable workflow file {rel}: {exc}"
        err = _check_workflow_yaml_hygiene(text, rel, target_root=root)
        if err:
            return err
        workflows.append(entry)
    return _check_workflow_hashes(root, workflows)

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
    if rel.startswith("backend/"):
        rel = rel[len("backend/") :]
    if rel.endswith("/__init__.py"):
        rel = rel[: -len("/__init__.py")]
    elif rel.endswith(".py"):
        rel = rel[:-3]
    return rel.replace("/", ".")


def _resolve_import_from_module(cur_mod: str, is_pkg: bool, node: ast.ImportFrom) -> str:
    base = node.module or ""
    if node.level == 0:
        return base[len("backend.") :] if base.startswith("backend.") else base
    parts = cur_mod.split(".") if cur_mod else []
    trim = node.level if not is_pkg else (node.level - 1)
    if trim > 0:
        parts = parts[: max(0, len(parts) - trim)]
    if base:
        parts.extend(base.split("."))
    return ".".join(p for p in parts if p)


def _check_f12_no_unreferenced_ai_security_exports(root: Path) -> str | None:
    import os
    from collections import deque

    scan_dirs = ("backend", "scripts", "installer", "tests")
    candidates: dict[tuple[str, str], tuple[str, int]] = {}
    cand_mods: set[str] = set()
    for pkg in ("ai", "security"):
        pkg_dir = root / "backend" / "app" / pkg
        if not pkg_dir.is_dir():
            continue
        for p in sorted(pkg_dir.rglob("*.py")):
            rel = p.relative_to(root).as_posix()
            mod = _module_from_rel(rel)
            tree = _parse_py(_read(p), str(p))
            for node in tree.body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if node.name.startswith("_") or _is_route_decorated(node):
                    continue
                if (rel, node.name) in ALLOWED_EXPORT_HELPERS:
                    continue
                candidates[(mod, node.name)] = (rel, node.lineno)
                cand_mods.add(mod)
    if not candidates:
        return None

    py_files: list[tuple[str, Path, str]] = []
    known_mods: set[str] = set()
    for mod in cand_mods:
        parts = mod.split(".")
        for i in range(1, len(parts) + 1):
            known_mods.add(".".join(parts[:i]))
    for sdir in scan_dirs:
        base = root / sdir
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and d != ".pytest_cache")
            dp = Path(dirpath)
            for fname in sorted(filenames):
                if not fname.endswith(".py"):
                    continue
                p = dp / fname
                rel = p.relative_to(root).as_posix()
                text = _read(p)
                py_files.append((rel, p, text))
                mod = _module_from_rel(rel)
                parts = mod.split(".")
                for i in range(1, len(parts) + 1):
                    known_mods.add(".".join(parts[:i]))

    # Build per-file import bindings and symbol-to-candidate re-export map
    file_sym_imports: dict[str, dict[str, tuple[str, str]]] = {}
    file_aliases: dict[str, dict[str, str]] = {}
    parsed_trees: list[tuple[str, str, ast.Module]] = []
    for rel, p, text in py_files:
        mod = _module_from_rel(rel)
        is_pkg = rel.endswith("/__init__.py")
        tree = _parse_py(text, str(p))
        parsed_trees.append((rel, mod, tree))
        sym_map: dict[str, tuple[str, str]] = {}
        alias_map: dict[str, str] = {}
        stack: list[ast.AST] = list(tree.body)
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                pass
            elif isinstance(node, (ast.ExceptHandler, ast.match_case)):
                stack.extend(node.body)
                continue
            else:
                for field in ("body", "orelse", "handlers", "finalbody", "cases"):
                    sub: object = getattr(node, field, None)
                    if _is_obj_list(sub):
                        for item in sub:
                            if isinstance(item, ast.AST):
                                stack.append(item)
                continue
            if isinstance(node, ast.Import):
                for al in node.names:
                    mname = al.name[len("backend.") :] if al.name.startswith("backend.") else al.name
                    if al.asname is not None:
                        alias_map[al.asname] = mname
                    else:
                        parts = mname.split(".")
                        for i in range(1, len(parts) + 1):
                            prefix = ".".join(parts[:i])
                            alias_map[prefix] = prefix
            else:
                src_mod = _resolve_import_from_module(mod, is_pkg, node)
                for al in node.names:
                    if al.name == "*":
                        continue
                    local = al.asname or al.name
                    sub_mod = f"{src_mod}.{al.name}" if src_mod else al.name
                    if sub_mod in known_mods:
                        alias_map[local] = sub_mod
                    sym_map[local] = (src_mod, al.name)
        file_sym_imports[rel] = sym_map
        file_aliases[rel] = alias_map

    # Propagate cross-file re-exports (e.g. from app.ai.mod import fn as pub -> from reexp import pub)
    resolved_sym: dict[tuple[str, str], tuple[str, str]] = {k: k for k in candidates}
    for _ in range(len(parsed_trees) + 1):
        changed = False
        for rel, mod, _tree in parsed_trees:
            for local_sym, target in file_sym_imports[rel].items():
                if (mod, local_sym) in resolved_sym:
                    continue
                if target in resolved_sym:
                    resolved_sym[(mod, local_sym)] = resolved_sym[target]
                    changed = True
        if not changed:
            break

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

    roots: set[tuple[str, str]] = set()
    edges: dict[tuple[str, str], set[tuple[str, str]]] = {k: set() for k in candidates}

    def _scan_scope(rel: str, mod: str, node: ast.AST, owner: tuple[str, str] | None) -> None:
        sym_map = file_sym_imports.get(rel, {})
        alias_map = file_aliases.get(rel, {})
        for cur in ast.walk(node):
            target_cand: tuple[str, str] | None = None
            if isinstance(cur, ast.Name) and isinstance(cur.ctx, ast.Load):
                if (mod, cur.id) in candidates:
                    target_cand = (mod, cur.id)
                elif cur.id in sym_map:
                    target_cand = resolved_sym.get(sym_map[cur.id])
            elif isinstance(cur, ast.Attribute) and isinstance(cur.ctx, ast.Load):
                chain = _attr_chain(cur.value)
                if chain is not None:
                    if chain.startswith("backend."):
                        chain = chain[len("backend.") :]
                    resolved_mod = alias_map.get(chain)
                    if resolved_mod is None and "." in chain:
                        head, rest = chain.split(".", 1)
                        if head in alias_map:
                            resolved_mod = f"{alias_map[head]}.{rest}"
                    if resolved_mod is not None:
                        target_cand = resolved_sym.get((resolved_mod, cur.attr))
            if target_cand is not None:
                if owner is None:
                    roots.add(target_cand)
                elif owner != target_cand:
                    edges[owner].add(target_cand)

    target_mods = {m for m, _ in resolved_sym}
    for rel, mod, tree in parsed_trees:
        sym_map = file_sym_imports.get(rel, {})
        alias_map = file_aliases.get(rel, {})
        has_sym = any(tgt in resolved_sym for tgt in sym_map.values())
        has_alias = any(
            any(tm == vm or tm.startswith(vm + ".") for tm in target_mods)
            for vm in alias_map.values()
        )
        if not has_sym and not has_alias and mod not in cand_mods:
            continue
        for stmt in tree.body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            owner: tuple[str, str] | None = None
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and (mod, stmt.name) in candidates:
                owner = (mod, stmt.name)
                for dec in stmt.decorator_list:
                    _scan_scope(rel, mod, dec, None)
                _scan_scope(rel, mod, stmt.args, owner)
                if stmt.returns is not None:
                    _scan_scope(rel, mod, stmt.returns, owner)
                for child in stmt.body:
                    _scan_scope(rel, mod, child, owner)
            else:
                _scan_scope(rel, mod, stmt, None)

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

    unused = sorted(
        (rel, lineno, name)
        for key, (rel, lineno) in candidates.items()
        if key not in live
        for name in (key[1],)
    )
    if not unused:
        return None
    details = [
        f"{rel}:{lineno}: {rel}::{name} is unreferenced "
        "(delete the unused helper or add it to ALLOWED_EXPORT_HELPERS with a caller justification)"
        for rel, lineno, name in unused
    ]
    return "; ".join(details)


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
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    target = args.root.resolve()
    _AST_CACHE.clear()
    t0 = time.monotonic()
    failures: list[str] = []
    for rule_id, fn in RULES:
        err = fn(target)
        if err:
            failures.append(f"FAIL {rule_id}: {err}")
        else:
            print(f"PASS {rule_id}")
    elapsed = time.monotonic() - t0
    if failures:
        print("\n".join(failures))
        print(f"FITNESS_FAILED count={len(failures)} elapsed={elapsed:.3f}s")
        return 1
    print(f"FITNESS_PASSED rules={len(RULES)} elapsed={elapsed:.3f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
