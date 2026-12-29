"""Hardened AST checks for F01, F02, F04, F05, and F06."""

from __future__ import annotations

import ast
import functools
import importlib.util
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts import _fitness_common as _FC
else:
    _FC_SPEC = importlib.util.spec_from_file_location("_poa_fc", Path(__file__).resolve().with_name("_fitness_common.py"))
    if _FC_SPEC is None or _FC_SPEC.loader is None:
        raise RuntimeError("Missing _fitness_common.py")
    _FC = importlib.util.module_from_spec(_FC_SPEC)
    _FC_SPEC.loader.exec_module(_FC)

_BANNED_UPDATER_IMPORTS = frozenset({"httpx", "urllib", "requests", "zipfile", "tarfile", "aiohttp"})
_CORS_BANNED_KW = frozenset({"allow_origin_regex"})
_LUA_BLOCK_COMMENT_RE = re.compile(r"--\[(=*)\[[\s\S]*?\]\1\]")
_LUA_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_CSS_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
_FE_CHECK_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".css")
_FONT_HEX_RE = re.compile(r"\\66\s*onts|\\46\s*onts", re.IGNORECASE)
_REMOTE_URL_RE = re.compile(r"(?:url\s*\(\s*['\"]?|@import\s+['\"]?)https?://", re.IGNORECASE)
_ES_PATTERN_RE = re.compile(
    r"\bEventSource\b|['\"]EventSource['\"]|['\"]Event['\"]\s*\+\s*['\"]Source['\"]|\\x45ventSource|\\u0045ventSource",
    re.IGNORECASE,
)
_BEACON_PATTERN_RE = re.compile(r"\bsendBeacon\b|['\"]sendBeacon['\"]", re.IGNORECASE)
_GOOGLE_FONT_RE = re.compile(
    r"next/font/google|next/font/['\"`]\s*\+?\s*(?:\$\{)?['\"]?google|fonts\.googleapis\.com|fonts\.gstatic\.com",
    re.IGNORECASE,
)
_STMT_CONTAINERS = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, ast.TryStar)


def _is_bool_const(expr: ast.expr, value: bool) -> bool:
    return isinstance(expr, ast.Constant) and expr.value is value


def _middleware_target(call: ast.Call) -> str | None:
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "add_middleware"):
        return None
    if call.args and isinstance(call.args[0], ast.Name):
        return call.args[0].id
    for kw in call.keywords:
        if kw.arg == "middleware_class" and isinstance(kw.value, ast.Name):
            return kw.value.id
    return None


def _collect_container_calls(stmt: ast.stmt, out: list[ast.Call]) -> None:
    if isinstance(stmt, ast.If):
        if not _is_bool_const(stmt.test, False):
            _collect_reachable_calls(stmt.body, out)
        if not _is_bool_const(stmt.test, True):
            _collect_reachable_calls(stmt.orelse, out)
        return
    for child in ast.iter_child_nodes(stmt):
        if isinstance(child, ast.stmt):
            _collect_reachable_calls([child], out)
        elif isinstance(child, ast.ExceptHandler):
            _collect_reachable_calls(child.body, out)


def _collect_reachable_calls(stmts: list[ast.stmt], out: list[ast.Call]) -> None:
    for stmt in stmts:
        if isinstance(stmt, _STMT_CONTAINERS):
            _collect_container_calls(stmt, out)
        else:
            out.extend(node for node in ast.walk(stmt) if isinstance(node, ast.Call))


def _middleware_lines_in_fn(fn: ast.FunctionDef) -> tuple[list[int], list[int]]:
    calls: list[ast.Call] = []
    _collect_reachable_calls(fn.body, calls)
    cors_lines: list[int] = []
    local_lines: list[int] = []
    for call in calls:
        name = _middleware_target(call)
        if name == "CORSMiddleware":
            cors_lines.append(call.lineno)
        elif name == "LocalhostSecurityMiddleware":
            local_lines.append(call.lineno)
    return cors_lines, local_lines


def _check_middleware_order(guard_tree: ast.Module) -> str | None:
    cors_lines: list[int] = []
    local_lines: list[int] = []
    for node in ast.walk(guard_tree):
        if isinstance(node, ast.FunctionDef) and node.name == "install_security_middleware":
            c_ln, l_ln = _middleware_lines_in_fn(node)
            cors_lines.extend(c_ln)
            local_lines.extend(l_ln)
    if not cors_lines or not local_lines:
        return "LocalhostSecurityMiddleware and CORSMiddleware must be registered in install_security_middleware"
    if any(ln < max(cors_lines) for ln in local_lines) or max(local_lines) <= max(cors_lines):
        return "LocalhostSecurityMiddleware must be registered after CORSMiddleware (outermost)"
    return None


def _call_matches_name(fn: ast.expr, name: str) -> bool:
    return fn.id == name if isinstance(fn, ast.Name) else isinstance(fn, ast.Attribute) and fn.attr == name


def _has_reachable_call(stmts: list[ast.stmt], name: str) -> bool:
    calls: list[ast.Call] = []
    _collect_reachable_calls(stmts, calls)
    return any(_call_matches_name(call.func, name) for call in calls)


def _is_api_route_call(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr not in ("get", "post", "put", "patch", "delete") or not node.args:
        return False
    arg0 = node.args[0]
    return isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and arg0.value.startswith("/api/")


_ParseFn = Callable[[str, str], ast.Module]


def _parse_src(src: str, filename: str, parse_fn: _ParseFn | None) -> ast.Module:
    return parse_fn(src, filename) if parse_fn is not None else ast.parse(src, filename=filename)


def check_f01_ast(main_py: Path, guard_py: Path, *, parse_fn: _ParseFn | None = None) -> str | None:
    if not main_py.is_file() or not guard_py.is_file():
        return "missing backend/app/main.py or backend/app/security/http_guard.py"
    main_src = main_py.read_text(encoding="utf-8", errors="ignore")
    if "_same_site_request" in main_src:
        return "legacy _same_site_request still present in main.py"
    main_tree = _parse_src(main_src, str(main_py), parse_fn)
    if not _has_reachable_call(main_tree.body, "install_security_middleware"):
        return "main.py does not call install_security_middleware()"
    guard_tree = _parse_src(guard_py.read_text(encoding="utf-8", errors="ignore"), str(guard_py), parse_fn)
    if (mw_err := _check_middleware_order(guard_tree)) is not None:
        return mw_err
    route_count = sum(1 for node in ast.walk(main_tree) if _is_api_route_call(node))
    return f"unexpectedly few /api/ routes found via AST: {route_count}" if route_count < 10 else None


def _check_cors_call_kwargs(call: ast.Call, rel: str) -> str | None:
    for kw in call.keywords:
        if kw.arg is None:
            return f"banned **kwargs unpacking on CORSMiddleware in {rel}:{call.lineno}"
        if kw.arg in _CORS_BANNED_KW:
            return f"banned {kw.arg} found in {rel}:{call.lineno}"
        if kw.arg == "allow_credentials" and _is_bool_const(kw.value, True):
            return f"banned allow_credentials=True found in {rel}:{call.lineno}"
    return None


def _check_cors_tree(tree: ast.Module, rel: str) -> str | None:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        is_cors = _middleware_target(node) == "CORSMiddleware" or (isinstance(node.func, ast.Name) and node.func.id == "CORSMiddleware")
        if is_cors and (err := _check_cors_call_kwargs(node, rel)) is not None:
            return err
    return None


def _has_allow_credentials_kw(tree: ast.Module, rel: str) -> str | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "allow_credentials" and _is_bool_const(node.value, True):
            return f"banned allow_credentials=True found in {rel}:{node.lineno}"
    return None


def _check_cors_file_text(src: str, rel: str, filename: str, parse_fn: _ParseFn | None = None) -> str | None:
    if "allow_origin_regex" in src:
        return f"banned allow_origin_regex found in {rel}"
    if "CORSMiddleware" not in src and "allow_credentials" not in src:
        return None
    tree = _parse_src(src, filename, parse_fn)
    return _check_cors_tree(tree, rel) or _has_allow_credentials_kw(tree, rel)


_F02_SKIP_PARTS = frozenset({"tests", "__pycache__", ".venv", "scripts", "evals"})


def _is_f02_rel(k: object) -> bool:
    return isinstance(k, str) and k.startswith("backend/") and k.endswith(".py") and not _F02_SKIP_PARTS.intersection(k.split("/"))

def _iter_f02_entries(root: Path, snap: object) -> list[tuple[str, str]]:
    raw_files, text_fn = getattr(snap, "raw_files", None), getattr(snap, "text", None)
    if _FC.is_obj_dict(raw_files) and callable(text_fn):
        return [(rel, txt if isinstance(txt := text_fn(rel), str) else "") for rel in sorted(k for k in raw_files if isinstance(k, str) and _is_f02_rel(k))]
    paths = [p for p in sorted((root / "backend").rglob("*.py")) if not _F02_SKIP_PARTS.intersection(p.parts)]
    return list(map(functools.partial(_FC.read_rel_text, root), paths))


def check_f02_ast(root: Path, *, parse_fn: _ParseFn | None = None, snap: object = None) -> str | None:
    if not (root / "backend").is_dir():
        return "missing backend/"
    for rel, src in _iter_f02_entries(root, snap):
        if (err := _check_cors_file_text(src, rel, str(root / rel), parse_fn)) is not None:
            return err
    return None


def _banned_import_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name.split(".", 1)[0] in _BANNED_UPDATER_IMPORTS:
                return alias.name
    elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".", 1)[0] in _BANNED_UPDATER_IMPORTS:
        return node.module
    return None


def _has_banned_updater_import(tree: ast.Module) -> str | None:
    for node in ast.walk(tree):
        if (hit := _banned_import_name(node)) is not None:
            return hit
    return None


def _check_req_no_anthropic(root: Path) -> str | None:
    for req_rel in ("backend/requirements.txt", "backend/requirements.lock.txt"):
        rp = root / req_rel
        if not rp.is_file():
            continue
        for line in rp.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not (s := line.lstrip()).startswith("#") and re.match(r"(?i)^anthropic(?:\b|==|>=|<=|\[)", s):
                return f"anthropic dependency still present in {req_rel}"
    return None


def _check_updater_file(root: Path, check_p: Path, parse_fn: _ParseFn | None, pre_parsed: tuple[str, ast.Module] | None = None) -> str | None:
    if not check_p.is_file():
        return None
    rel = check_p.relative_to(root).as_posix()
    c_src, tree = pre_parsed if pre_parsed is not None else ((raw := check_p.read_text(encoding="utf-8", errors="ignore")), _parse_src(raw, str(check_p), parse_fn))
    if (bad_imp := _has_banned_updater_import(tree)) is not None:
        return f"{rel} imports banned remote/zip module {bad_imp!r}"
    for banned in ("httpx.", "zipfile.", "urllib.request"):
        if banned in c_src:
            return f"{rel} still contains remote/zip primitive {banned!r}"
    return None


def check_f04_ast(root: Path, deleted_legacy: tuple[str, ...], *, parse_fn: _ParseFn | None = None) -> str | None:
    for rel in deleted_legacy:
        if (root / rel).exists():
            return f"deleted legacy file still exists: {rel}"
    if (req_err := _check_req_no_anthropic(root)) is not None:
        return req_err
    updater_py = root / "backend" / "app" / "updater.py"
    if not updater_py.is_file():
        return "missing backend/app/updater.py"
    up_src = updater_py.read_text(encoding="utf-8", errors="ignore")
    up_tree = _parse_src(up_src, str(updater_py), parse_fn)
    if not any(isinstance(n, ast.FunctionDef) and n.name == "is_protected_path" for n in up_tree.body):
        return "updater.py must define top-level is_protected_path"
    guard_py = root / "backend" / "app" / "security" / "updater_guard.py"
    return _check_updater_file(root, updater_py, parse_fn, (up_src, up_tree)) or _check_updater_file(root, guard_py, parse_fn)


_CSS_HINT_TOKENS = ("http", "font", "\\66", "\\46")
_JS_HINT_TOKENS = ("event", "source", "google", "font", "beacon")


def _strip_frontend_comments(src: str, _is_css: bool) -> str:
    return _CSS_COMMENT_RE.sub("", src) if "/*" in src else src


_CSS_RULES = (
    (("\\66", "\\46"), _FONT_HEX_RE),
    (("next/font/", "fonts.google", "fonts.gstatic"), _GOOGLE_FONT_RE),
    (("http",), _REMOTE_URL_RE),
)
_FONT_HINTS = ("next/font/", "fonts.google", "fonts.gstatic")


def _has_any(text: str, needles: tuple[str, ...]) -> bool:
    return any(tok in text for tok in needles)


def _es_hint_hit(low: str) -> bool:
    return "ventsource" in low or ("event" in low and "source" in low)


def _check_css_file(clean: str, clean_low: str, rel: str) -> str | None:
    for needles, pat in _CSS_RULES:
        if _has_any(clean_low, needles) and pat.search(clean):
            return f"external font/url import found in {rel}"
    return None


def _check_js_file(clean: str, clean_low: str, rel: str) -> str | None:
    if _es_hint_hit(clean_low) and _ES_PATTERN_RE.search(clean):
        return f"raw EventSource reference found in {rel}"
    if _has_any(clean_low, _FONT_HINTS) and _GOOGLE_FONT_RE.search(clean):
        return f"online next/font/google or Google Fonts reference found in {rel}"
    if "sendbeacon" in clean_low and _BEACON_PATTERN_RE.search(clean):
        return f"unauthenticated sendBeacon reference found in {rel}"
    return None


def _check_frontend_file(src: str, rel: str) -> str | None:
    is_css = rel.lower().endswith(".css")
    if not _has_any(src.lower(), _CSS_HINT_TOKENS if is_css else _JS_HINT_TOKENS):
        return None
    clean = _strip_frontend_comments(src, is_css)
    clean_low = clean.lower()
    return _check_css_file(clean, clean_low, rel) if is_css else _check_js_file(clean, clean_low, rel)


def _check_f05_symlinks(symlinks: tuple[str, ...]) -> str | None:
    for sym_rel in sorted(symlinks):
        if sym_rel.startswith("frontend/src/") and sym_rel.lower().endswith(_FE_CHECK_SUFFIXES):
            return f"symlinked frontend source disallowed by F05: {sym_rel}"
    return None


def _iter_f05_from_snap(raw_files: dict[object, object], text_fn: Callable[[str], object]) -> list[tuple[str, str]]:
    rels = sorted(k for k in raw_files if isinstance(k, str) and k.startswith("frontend/src/") and k.lower().endswith(_FE_CHECK_SUFFIXES))
    return [(rel, txt if isinstance(txt := text_fn(rel), str) else "") for rel in rels]


def _read_f05_entry(root: Path, path: Path) -> tuple[str, str] | str:
    rel = path.relative_to(root).as_posix()
    if path.is_symlink():
        return f"symlinked frontend source disallowed by F05: {rel}"
    return rel, path.read_text(encoding="utf-8", errors="ignore")


def _iter_f05_from_disk(root: Path) -> list[tuple[str, str]] | str:
    fe_src = root / "frontend" / "src"
    if not fe_src.is_dir():
        return "missing frontend/src"
    paths = [p for p in sorted(fe_src.rglob("*")) if p.name.lower().endswith(_FE_CHECK_SUFFIXES)]
    raw_entries = list(map(functools.partial(_read_f05_entry, root), paths))
    err = next((x for x in raw_entries if isinstance(x, str)), None)
    return err if err is not None else [x for x in raw_entries if not isinstance(x, str)]


def _iter_f05_entries(root: Path, snap: object) -> list[tuple[str, str]] | str:
    if not (root / "frontend" / "src").is_dir():
        return "missing frontend/src"
    raw_files, text_fn = getattr(snap, "raw_files", None), getattr(snap, "text", None)
    if _FC.is_obj_dict(raw_files) and callable(text_fn):
        return _iter_f05_from_snap(raw_files, text_fn)
    return _iter_f05_from_disk(root)


def check_f05_hardened(root: Path, symlinks: tuple[str, ...], snap: object = None) -> str | None:
    if sym_err := _check_f05_symlinks(symlinks):
        return sym_err
    if isinstance(entries := _iter_f05_entries(root, snap), str):
        return entries
    return next((err for rel, src in entries if (err := _check_frontend_file(src, rel))), None)


def _strip_lua_comments(src: str) -> str:
    return _LUA_LINE_COMMENT_RE.sub("", _LUA_BLOCK_COMMENT_RE.sub("", src))


_JAIL_REQUIRED = ('find("..", 1, true)', 'package.path = ""', "package.loaders[2] = _jailed_lua_loader", "io.stdout = nil", "io.write = nil", "byte(1) == 27")
_SANDBOX_REQUIRED = ("--mount", "--map-root-user", "CREATE_SUSPENDED", "IsProcessInJob", "apply_linux_fs_isolation")


def _check_jail_lua_ast(jail_lua: Path) -> str | None:
    jail_clean = _strip_lua_comments(jail_lua.read_text(encoding="utf-8", errors="ignore"))
    if 'find("%.%.", 1, true)' in jail_clean:
        return 'capability_jail.lua uses regex pattern "%.%." with plain=true'
    for req in _JAIL_REQUIRED:
        if req not in jail_clean:
            return f"capability_jail.lua missing required hardening clause: {req}"
    return None


def _check_worker_and_sandbox_clauses(worker_py: Path, sandbox_py: Path, init_py: Path, parse_fn: _ParseFn | None = None) -> str | None:
    worker_src = worker_py.read_text(encoding="utf-8", errors="ignore")
    if "CAPABILITY_JAIL_LUA" not in worker_src:
        return "worker.py does not load CAPABILITY_JAIL_LUA"
    if not _has_reachable_call(_parse_src(worker_src, str(worker_py), parse_fn).body, "verify_worker_sandbox_enforced"):
        return "worker.py does not call verify_worker_sandbox_enforced"
    sandbox_src = sandbox_py.read_text(encoding="utf-8", errors="ignore")
    for req in _SANDBOX_REQUIRED:
        if req not in sandbox_src:
            return f"pob_sandbox.py missing required OS sandbox clause: {req}"
    return None if "pob_sandbox" in init_py.read_text(encoding="utf-8", errors="ignore") else "pob_engine/__init__.py does not use pob_sandbox"

def check_f06_ast(root: Path, *, parse_fn: _ParseFn | None = None) -> str | None:
    paths = [root / "backend" / "app" / "security" / "pob_sandbox.py", root / "backend" / "app" / "pob_engine" / "capability_jail.lua", root / "backend" / "app" / "pob_engine" / "worker.py", root / "backend" / "app" / "pob_engine" / "__init__.py"]
    for p in paths:
        if not p.is_file():
            return f"missing required sandbox file: {p.relative_to(root).as_posix()}"
    return _check_jail_lua_ast(paths[1]) or _check_worker_and_sandbox_clauses(paths[2], paths[0], paths[3], parse_fn)
