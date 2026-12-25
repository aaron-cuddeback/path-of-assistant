from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path


def _load_collect_escapes() -> Callable[[Path], Counter[str]]:
    path = Path(__file__).resolve().with_name("_escape_scan.py")
    existing = sys.modules.get("_poa_escape_scan")
    existing_file = getattr(existing, "__file__", None)
    if existing is not None and isinstance(existing_file, str) and Path(existing_file).resolve() == path:
        return existing.collect_escapes
    spec = importlib.util.spec_from_file_location("_poa_escape_scan", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules["_poa_escape_scan"] = mod
    return mod.collect_escapes


collect_escapes = _load_collect_escapes()

ROOT = Path(__file__).resolve().parent.parent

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

    guard_tree = ast.parse(_read(guard_py), filename=str(guard_py))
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

    tree = ast.parse(main_src, filename=str(main_py))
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


def _check_f03_no_banned_cli_or_env(root: Path) -> str | None:
    app_dir = root / "backend" / "app"
    if not app_dir.is_dir():
        return "missing backend/app"
    for p in sorted(app_dir.rglob("*.py")):
        src = _read(p)
        rel = p.relative_to(root).as_posix()
        for tok in BANNED_CLI_TOKENS:
            if tok in src:
                return f"banned CLI token {tok!r} in {rel}"
        if "{**os.environ" in src:
            return f"raw os.environ spread found in {rel}"
    for restricted in ("backend/app/agent.py", "backend/app/cli_models.py"):
        rp = root / restricted
        if rp.is_file():
            tree = ast.parse(_read(rp), filename=str(rp))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import) and any(alias.name == "subprocess" for alias in node.names):
                    return f"subprocess import forbidden in {restricted}"
                if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                    return f"subprocess import forbidden in {restricted}"
                if isinstance(node, ast.Attribute) and node.attr == "create_subprocess_exec":
                    return f"create_subprocess_exec forbidden in {restricted}"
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
        if not isinstance(allow_prefixes, tuple) or not isinstance(allow_exact, (set, frozenset)):
            return "installer/build_release.py must define ALLOWED_RELEASE_PREFIXES and ALLOWED_RELEASE_EXACT"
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
            if rel in allow_exact or any(rel.startswith(p) for p in allow_prefixes):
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
            tree = ast.parse(_read(p), filename=str(p))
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
    for key, val in sorted(counts.items()):
        limit = int(baseline.get(key, 0))
        if val > limit:
            return f"escape ceiling exceeded: {key} {val} > {limit}"
    return None


_MASK_OR_TRUE_RE = re.compile(r"\|\|\s*(?:true\b|:(?=$|[\s;&|)#]))")
_PIPE_VERIFY_RE = re.compile(
    r"\b(?:pytest|npm\s+run\s+build|fitness_checks\.py|gen_reference\.py|check_diagnostic_ratchet\.py)\b[^|\n]*\|\s*(?:tee|head|tail|grep|rg|sed|awk|cat)\b"
)
_PYTEST_CMD_RE = re.compile(r"(?:^|[;&|]\s*|\bpython(?:3(?:\.\d+)?)?\s+-m\s+)pytest\b([^\n;&|]*)")
_PYTEST_RS_RE = re.compile(
    r"(?:^|\s)(?:-(?:[a-zA-Z]*r[a-zA-Z]*s[a-zA-Z]*|r\s+[a-zA-Z]*s[a-zA-Z]*)|--reportchars(?:=|\s+)[a-zA-Z]*s[a-zA-Z]*)\b"
)


def _iter_workflow_run_blocks(yaml_text: str) -> list[str]:
    lines = yaml_text.splitlines()
    blocks: list[str] = []
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)run:\s*(.*)$", lines[i])
        if not m:
            i += 1
            continue
        indent = len(m.group(1))
        inline = m.group(2).strip()
        if inline in ("|", ">", "|-", ">-", "|+", ">+"):
            buf: list[str] = []
            i += 1
            while i < len(lines):
                if not lines[i].strip():
                    buf.append("")
                    i += 1
                    continue
                if len(lines[i]) - len(lines[i].lstrip(" ")) <= indent:
                    break
                buf.append(lines[i].strip())
                i += 1
            blocks.append("\n".join(buf))
            continue
        blocks.append(inline)
        i += 1
    return blocks


def _check_f11_ci_no_exit_masking(root: Path) -> str | None:
    wf_dir = root / ".github" / "workflows"
    if not wf_dir.is_dir():
        return None
    for wf in sorted(wf_dir.glob("*.yml")):
        rel = wf.relative_to(root).as_posix()
        text = _read(wf)
        for block in _iter_workflow_run_blocks(text):
            for raw_line in block.splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if _MASK_OR_TRUE_RE.search(line):
                    return (
                        f"exit-code masking ('|| true' or '|| :') found in {rel}: {line} "
                        "(remove the fallback so failures stop the job)"
                    )
            has_pipefail = "pipefail" in block
            if not has_pipefail and _PIPE_VERIFY_RE.search(block):
                return (
                    f"verification command piped without pipefail in {rel} "
                    "(remove the pipe or add 'set -eo pipefail')"
                )
            for m in _PYTEST_CMD_RE.finditer(block):
                args_str = m.group(1)
                if not _PYTEST_RS_RE.search(args_str):
                    return (
                        f"pytest call missing -rs skip summary in {rel}: pytest{args_str} "
                        "(add '-rs' or include 's' in '--reportchars=...')"
                    )
    return None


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
            tree = ast.parse(_read(p), filename=str(p))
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
        tree = ast.parse(text, filename=str(p))
        parsed_trees.append((rel, mod, tree))
        sym_map: dict[str, tuple[str, str]] = {}
        alias_map: dict[str, str] = {}
        for node in ast.walk(tree):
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
            elif isinstance(node, ast.ImportFrom):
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

    for rel, mod, tree in parsed_trees:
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
