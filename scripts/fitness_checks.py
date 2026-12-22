"""Fast (<2.0s) CI architectural fitness checks for path-of-assistant.

Supports ``--root <path>`` so mutation tests can run every rule against detached
``upstream-base`` (551689a) and single-file regression mutants.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import shlex
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

import yaml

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

PY_SUP_RE = re.compile(r"#\s*(?:type:\s*ignore|noqa)\b")
PY_ANY_RE = re.compile(r"(?::\s*Any\b|->\s*Any\b|\bcast\s*\()")
TS_SUP_RE = re.compile(r"@ts-ignore|@ts-expect-error|eslint-disable")
TS_CAST_RE = re.compile(r"\bas any\b|\bas unknown as\b")
TS_NN_RE = re.compile(r"[A-Za-z0-9_\)\]][!][.\[]")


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

    # Verify middleware registration order in AST: LocalhostSecurityMiddleware must be added LAST (outermost).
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
            if rel == "scripts/fitness_checks.py":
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
    # Dynamically verify _should_include_tracked on HEAD (when backend/app/updater.py is loadable).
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
    counts: Counter[str] = Counter()
    backend_dir = root / "backend"
    if backend_dir.is_dir():
        for p in sorted(backend_dir.rglob("*.py")):
            if ".venv" in p.parts:
                continue
            rel = p.relative_to(root).as_posix()
            for line in _read(p).splitlines():
                for _ in PY_SUP_RE.findall(line):
                    counts[f"escape|{rel}|py_suppression"] += 1
                for _ in PY_ANY_RE.findall(line):
                    counts[f"escape|{rel}|py_any_or_cast"] += 1
    fe_src = root / "frontend" / "src"
    if fe_src.is_dir():
        for p in sorted(list(fe_src.rglob("*.ts")) + list(fe_src.rglob("*.tsx"))):
            rel = p.relative_to(root).as_posix()
            for line in _read(p).splitlines():
                if TS_SUP_RE.search(line):
                    counts[f"escape|{rel}|ts_suppression"] += 1
                if TS_CAST_RE.search(line):
                    counts[f"escape|{rel}|ts_unsafe_cast"] += 1
                cleaned = line.replace("!==", "").replace("!=", "")
                if TS_NN_RE.search(cleaned):
                    counts[f"escape|{rel}|ts_non_null"] += 1
    for key, val in sorted(counts.items()):
        limit = int(baseline.get(key, 0))
        if val > limit:
            return f"escape ceiling exceeded: {key} {val} > {limit}"
    return None


_MASK_EXIT_RE = re.compile(
    r"\|\|\s*(?:\{\s*)?(?:(?:/(?:usr/)?bin/)?true\b|exit\s+[\"']?0+[\"']?(?=$|[\s;&|)#}])|:(?=$|[\s;&|)#}]))"
)
_SEMI_EXIT_ZERO_RE = re.compile(r";\s*exit\s+[\"']?0+[\"']?\s*;?\s*$")
_VERIFY_KW_RE = re.compile(
    r"(?:-m(?:py\.test|pytest)\b|\b(?:py\.test|pytest|npm\s+(?:test|run\s+(?:build|test|test:mutate))|test:mutate|"
    r"fitness_checks\.py|gen_reference\.py|check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b)",
    re.IGNORECASE,
)
_PIPE_VERIFY_RE = re.compile(
    r"(?:-m(?:py\.test|pytest)\b|\b(?:py\.test|pytest|npm\s+(?:test|run\s+(?:build|test|test:mutate))|test:mutate|"
    r"fitness_checks\.py|gen_reference\.py|check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b)"
    r"[^|\n]*\|\s*(?:tee|head|tail|grep|rg|sed|awk|cat)\b",
    re.IGNORECASE,
)


def _is_pytest_module(name: str) -> bool:
    return name.lower() in ("pytest", "py.test")


def _python_m_invocation(tokens: list[str], j: int) -> tuple[str, list[str]] | None:
    if j >= len(tokens):
        return None
    tok = tokens[j]
    if tok == "-m":
        if j + 1 >= len(tokens):
            return ("", [])
        return (tokens[j + 1], tokens[j + 2 :])
    if tok.startswith("-m") and len(tok) > 2:
        return (tok[2:], tokens[j + 1 :])
    return None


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
_UV_VALUE_FLAGS = frozenset({"-p", "--python", "--group", "--extra", "--with", "--directory", "--project", "--env-file"})
_SHELL_PREFIX_WORDS = frozenset(
    {"then", "do", "else", "elif", "if", "while", "until", "time", "exec", "command", "builtin", "nohup", "!", "{", "("}
)
_ENV_VALUE_FLAGS = frozenset({"-u", "--unset", "-C", "--chdir"})
_POSIX_SHELL_VALUE_FLAGS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})
_TIMEOUT_VALUE_FLAGS = frozenset({"-k", "--kill-after", "-s", "--signal"})
_NICE_VALUE_FLAGS = frozenset({"-n", "--adjustment"})
_SUDO_VALUE_FLAGS = frozenset({"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"})
_STDBUF_VALUE_FLAGS = frozenset({"-i", "-o", "-e"})
_XVFB_VALUE_FLAGS = frozenset({"-e", "-f", "-n", "-p", "-s", "-w"})
_RUN_TOOL_NAMES = frozenset({"uv", "poetry", "pipenv", "conda", "pdm"})
_POSIX_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh"})
_PWSH_SHELLS = frozenset({"pwsh", "powershell", "powershell.exe"})
_IDENT_SUFFIX_RE = re.compile(r"(?:^|[\s;&|])[A-Za-z_][A-Za-z0-9_]*$")
_MAX_SHELL_DEPTH = 4


def _is_continue_on_error_enabled(val: object) -> bool:
    if val is True:
        return True
    if isinstance(val, str):
        stripped = val.strip()
        return stripped != "" and stripped.lower() != "false"
    return False


def _strip_shell_comments(script: str) -> list[str]:
    kept: list[str] = []
    for raw in script.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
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
            elif ch == '"' and not in_sq:
                in_dq = not in_dq
            elif ch == "#" and not in_sq and not in_dq and (i == 0 or raw[i - 1].isspace() or raw[i - 1] == ";"):
                cut = i
                break
        line = raw[:cut].rstrip()
        if line.strip():
            kept.append(line)
    return kept


def _join_line_continuations(lines: list[str]) -> list[str]:
    joined: list[str] = []
    buf = ""
    for line in lines:
        bs_count = 0
        for ch in reversed(line):
            if ch == "\\":
                bs_count += 1
            else:
                break
        if bs_count % 2 == 1:
            buf += line[:-1] + " "
        else:
            full = (buf + line).strip()
            buf = ""
            if full:
                joined.append(full)
    if buf.strip():
        joined.append(buf.strip())
    return joined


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
            out.append(" ")
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append(" ")
            continue
        out.append(" " if (in_sq or in_dq) else ch)
    return "".join(out)


_WIN_LAUNCHER_RE = (
    r"(?:pytest|py\.test|python(?:3(?:\.\d+)?)?|py|bash|sh|dash|zsh|ksh|"
    r"pwsh|powershell|coverage|npm)"
)
_WIN_PATH_TOKEN_RE = re.compile(
    r'(["\'])((?:[A-Za-z]:[\\/]|\\\\[^\\/\s"\']+\\)[^"\']*)\1'
    r"|((?:[A-Za-z]:[\\/]|\\\\[^\\/\s\"']+\\)[^\s\"']+)"
    r"|(?<![^\s])((?:"
    r"\.{1,2}\\[^\s\"']+"
    r"|(?:[^\\/\s\"']+\\){2,}(?:"
    + _WIN_LAUNCHER_RE
    + r"(?:\.(?:exe|cmd|bat))?|[^\\/\s\"']+\.(?:exe|cmd|bat))"
    r"|[^\\/\s\"']+\\[^\\/\s\"']+\.(?:exe|cmd|bat)"
    r"|[^\\/\s\"']+\\"
    + _WIN_LAUNCHER_RE
    + r"(?:\.(?:exe|cmd|bat))?"
    r")[^\s\"']*)",
    re.IGNORECASE,
)


def _cmd_basename(tok: str) -> str:
    base = tok.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base.removesuffix(".exe").removesuffix(".cmd").removesuffix(".bat")


def _normalize_windows_path_seps(text: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        raw = match.group(0)
        token = raw[1:-1] if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'" else raw
        try:
            unescaped = shlex.split(token)
        except ValueError:
            unescaped = []
        if len(unescaped) == 1:
            base = _cmd_basename(unescaped[0])
            if base in ("pytest", "py.test", "py") or _PYTHON_BIN_RE.match(base):
                return raw
        return raw.replace("\\", "/")

    return _WIN_PATH_TOKEN_RE.sub(_repl, text)


def _safe_shlex_split(text: str) -> list[str]:
    normalized = _normalize_windows_path_seps(text)
    try:
        return shlex.split(normalized)
    except ValueError:
        return normalized.split()


def _find_matching_cmd_subst(text: str, start: int) -> tuple[int, bool]:
    depth = 1
    in_sq = False
    in_dq = False
    escaped = False
    i = start + 2
    n = len(text)
    while i < n and depth > 0:
        ch = text[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            i += 1
            continue
        if not in_sq and not in_dq:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
        i += 1
    return i, depth == 0


def _extract_and_mask_substitutions(script: str, depth: int = 0) -> tuple[str, list[str]]:
    masked: list[str] = []
    extracted: list[str] = []
    in_sq = False
    in_dq = False
    escaped = False
    i = 0
    n = len(script)
    while i < n:
        ch = script[i]
        if escaped:
            escaped = False
            masked.append(ch)
            i += 1
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            masked.append(ch)
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            masked.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            masked.append(ch)
            i += 1
            continue
        if not in_sq and not in_dq and script[i : i + 2] in ("<(", ">("):
            end, closed = _find_matching_cmd_subst(script, i)
            inner = script[i + 2 : end - 1] if closed else script[i + 2 : end]
            extracted.append(inner)
            masked.append(f" {script[i : i + 2]}) ")
            i = end
            continue
        if not in_sq and script[i : i + 2] == "$(":
            end, closed = _find_matching_cmd_subst(script, i)
            inner = script[i + 2 : end - 1] if closed else script[i + 2 : end]
            if script[i : i + 3] == "$((":
                if depth < _MAX_SHELL_DEPTH:
                    _, nested = _extract_and_mask_substitutions(inner, depth + 1)
                    extracted.extend(nested)
            else:
                extracted.append(inner)
            masked.append(" ")
            i = end
            continue
        if not in_sq and ch == "`":
            j = i + 1
            closed = False
            while j < n:
                if script[j] == "\\":
                    j += 2
                    continue
                if script[j] == "`":
                    j += 1
                    closed = True
                    break
                j += 1
            inner = script[i + 1 : j - 1] if closed else script[i + 1 : j]
            extracted.append(inner)
            masked.append(" ")
            i = j
            continue
        masked.append(ch)
        i += 1
    return "".join(masked), extracted


def _has_process_substitution(script: str) -> bool:
    in_sq = False
    in_dq = False
    escaped = False
    i = 0
    n = len(script)
    while i < n:
        ch = script[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            i += 1
            continue
        if not in_sq and not in_dq and script[i : i + 2] in ("<(", ">("):
            return True
        i += 1
    return False


def _strip_cmd_prefixes(tokens: list[str], *, allow_open_paren: bool = True) -> list[str]:
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "(" and not allow_open_paren:
            break
        if tok in _SHELL_PREFIX_WORDS or _ENV_ASSIGN_RE.match(tok):
            if tok == "command":
                i += 1
                while i < len(tokens) and tokens[i] in ("-p", "-v", "-V", "--"):
                    if tokens[i] == "--":
                        i += 1
                        break
                    i += 1
                continue
            if tok == "builtin" and i + 1 < len(tokens) and tokens[i + 1] == "--":
                i += 2
                continue
            i += 1
            continue
        break
    return tokens[i:]


def _update_pipefail(unquoted_seg: str, current: bool) -> bool:
    rem = _strip_cmd_prefixes(_safe_shlex_split(unquoted_seg.lstrip("{ ")), allow_open_paren=False)
    if not rem or rem[0] != "set":
        return current
    tokens = rem[1:]
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            break
        if tok == "-opipefail":
            current = True
            i += 1
            continue
        if tok == "+opipefail":
            current = False
            i += 1
            continue
        if re.fullmatch(r"-[a-zA-Z]*o", tok) and i + 1 < len(tokens):
            if tokens[i + 1] == "pipefail":
                current = True
            i += 2
            continue
        if re.fullmatch(r"\+[a-zA-Z]*o", tok) and i + 1 < len(tokens):
            if tokens[i + 1] == "pipefail":
                current = False
            i += 2
            continue
        i += 1
    return current


def _split_pipe_stages(raw_pipe: str) -> list[str]:
    stages: list[str] = []
    start = 0
    in_sq = False
    in_dq = False
    escaped = False
    i = 0
    n = len(raw_pipe)
    while i < n:
        ch = raw_pipe[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            i += 1
            continue
        if not in_sq and not in_dq and ch == "|":
            stage = raw_pipe[start:i].strip()
            if stage:
                stages.append(stage)
            if i + 1 < n and raw_pipe[i + 1] == "&":
                i += 2
            else:
                i += 1
            start = i
            continue
        i += 1
    tail = raw_pipe[start:].strip()
    if tail:
        stages.append(tail)
    return stages


def _skip_wrapper_flags(
    tokens: list[str],
    start: int,
    value_flags: frozenset[str],
    *,
    stop_at_env_assign: bool = False,
) -> int:
    i = start
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            return i + 1
        if stop_at_env_assign and _ENV_ASSIGN_RE.match(tok):
            i += 1
            continue
        if tok in value_flags:
            i += 2
            continue
        if tok.startswith("-") and tok != "-":
            i += 1
            continue
        return i
    return i


_FUNC_DEF_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\(\)$")


def _unwrap_command_wrappers(tokens: list[str], *, allow_command_query: bool = False) -> list[str] | None:
    i = 0
    env_expansions = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _SHELL_PREFIX_WORDS or _ENV_ASSIGN_RE.match(tok):
            if tok == "command":
                j = i + 1
                while j < len(tokens) and tokens[j] in ("-p", "-v", "-V", "--"):
                    if tokens[j] in ("-v", "-V"):
                        return None if allow_command_query else tokens[i:]
                    if tokens[j] == "--":
                        j += 1
                        break
                    j += 1
                i = j
                continue
            if tok == "builtin" and i + 1 < len(tokens) and tokens[i + 1] == "--":
                i += 2
                continue
            if tok == "time":
                i += 1
                while i < len(tokens) and tokens[i] in ("-p", "--"):
                    if tokens[i] == "--":
                        i += 1
                        break
                    i += 1
                continue
            if tok == "exec":
                i += 1
                while i < len(tokens):
                    et = tokens[i]
                    if et == "--":
                        i += 1
                        break
                    if et == "-a" and i + 1 < len(tokens):
                        i += 2
                        continue
                    if et in ("-c", "-l"):
                        i += 1
                        continue
                    break
                continue
            i += 1
            continue
        base = tok.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if base == "env":
            j = i + 1
            expanded = False
            while j < len(tokens):
                etok = tokens[j]
                if etok == "--":
                    i = j + 1
                    break
                if etok in _ENV_VALUE_FLAGS:
                    j += 2
                    continue
                if etok in ("-S", "--split-string") and j + 1 < len(tokens) and env_expansions < _MAX_SHELL_DEPTH:
                    tokens = [*_safe_shlex_split(tokens[j + 1]), *tokens[j + 2 :]]
                    i = 0
                    env_expansions += 1
                    expanded = True
                    break
                if etok.startswith("--split-string=") and env_expansions < _MAX_SHELL_DEPTH:
                    split_val = etok.split("=", 1)[1]
                    tokens = [*_safe_shlex_split(split_val), *tokens[j + 1 :]]
                    i = 0
                    env_expansions += 1
                    expanded = True
                    break
                if etok.startswith("-S") and len(etok) > 2 and env_expansions < _MAX_SHELL_DEPTH:
                    tokens = [*_safe_shlex_split(etok[2:]), *tokens[j + 1 :]]
                    i = 0
                    env_expansions += 1
                    expanded = True
                    break
                if _ENV_ASSIGN_RE.match(etok) or (etok.startswith("-") and etok != "-"):
                    j += 1
                    continue
                i = j
                break
            else:
                i = j
            if expanded:
                continue
            continue
        if base in ("timeout", "gtimeout"):
            i = _skip_wrapper_flags(tokens, i + 1, _TIMEOUT_VALUE_FLAGS)
            if i < len(tokens):
                i += 1
            continue
        if base == "nice":
            i = _skip_wrapper_flags(tokens, i + 1, _NICE_VALUE_FLAGS)
            continue
        if base == "sudo":
            i = _skip_wrapper_flags(tokens, i + 1, _SUDO_VALUE_FLAGS, stop_at_env_assign=True)
            continue
        if base == "stdbuf":
            i = _skip_wrapper_flags(tokens, i + 1, _STDBUF_VALUE_FLAGS)
            continue
        if base == "xvfb-run":
            i = _skip_wrapper_flags(tokens, i + 1, _XVFB_VALUE_FLAGS)
            continue
        if base in _RUN_TOOL_NAMES and i + 1 < len(tokens) and tokens[i + 1] == "run":
            i = _skip_wrapper_flags(tokens, i + 2, _UV_VALUE_FLAGS, stop_at_env_assign=True)
            continue
        break
    return tokens[i:]


_NPX_VALUE_FLAGS = frozenset({"-p", "--package", "-c", "--call", "--cache", "--prefix"})
_COVERAGE_RUN_VALUE_FLAGS = frozenset(
    {"--source", "--include", "--omit", "--rcfile", "--data-file", "--concurrency", "--context", "--branch"}
)


def _unwrap_npx_target(tokens: list[str]) -> list[str]:
    j = 1
    while j < len(tokens):
        tok = tokens[j]
        if tok == "--":
            return tokens[j + 1 :]
        if tok in _NPX_VALUE_FLAGS:
            j += 2
            continue
        if tok.startswith("-"):
            j += 1
            continue
        return tokens[j:]
    return []


def _unwrap_coverage_run(tokens: list[str]) -> list[str]:
    if len(tokens) < 2 or tokens[1] != "run":
        return []
    j = 2
    while j < len(tokens):
        tok = tokens[j]
        parsed_m = _python_m_invocation(tokens, j)
        if parsed_m is not None:
            mod_name, rest = parsed_m
            return ["-m", mod_name, *rest]
        if tok in _COVERAGE_RUN_VALUE_FLAGS:
            j += 2
            continue
        if tok.startswith("-"):
            j += 1
            continue
        return tokens[j:]
    return []


def _extract_pytest_invocations_from_stage(stage: str, depth: int = 0) -> list[list[str]]:
    if depth > _MAX_SHELL_DEPTH:
        return []
    invocations: list[list[str]] = []
    unwrapped = _unwrap_command_wrappers(_safe_shlex_split(stage.lstrip("({ ")), allow_command_query=True)
    if not unwrapped:
        return invocations
    tokens = unwrapped
    i = 0

    cmd = tokens[i]
    cmd_base_lower = _cmd_basename(cmd)
    if cmd_base_lower == "npx":
        sub = _unwrap_npx_target(tokens)
        if sub:
            sub_base = _cmd_basename(sub[0])
            if sub_base in ("pytest", "py.test"):
                invocations.append(sub[1:])
        return invocations
    if cmd_base_lower == "coverage":
        sub = _unwrap_coverage_run(tokens)
        if len(sub) >= 2 and sub[0] == "-m" and _is_pytest_module(sub[1]):
            invocations.append(sub[2:])
        return invocations
    if cmd_base_lower in _POSIX_SHELLS:
        j = i + 1
        while j < len(tokens):
            tok = tokens[j]
            if tok == "--":
                break
            if tok in _POSIX_SHELL_VALUE_FLAGS:
                j += 2
                continue
            if tok.startswith(("--rcfile=", "--init-file=")):
                j += 1
                continue
            if tok == "--command":
                if j + 1 < len(tokens):
                    invocations.extend(_scan_shell_script_for_pytest(tokens[j + 1], depth + 1))
                break
            if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
                if j + 1 < len(tokens):
                    invocations.extend(_scan_shell_script_for_pytest(tokens[j + 1], depth + 1))
                break
            if tok.startswith(("-", "+")):
                j += 1
                continue
            break
        return invocations

    if cmd_base_lower in _PWSH_SHELLS:
        j = i + 1
        while j < len(tokens):
            tok_lower = tokens[j].lower()
            if tok_lower in ("-c", "-command") and j + 1 < len(tokens):
                invocations.extend(_scan_shell_script_for_pytest(tokens[j + 1], depth + 1))
                break
            j += 1
        return invocations

    if cmd_base_lower in ("pytest", "py.test"):
        invocations.append(tokens[i + 1 :])
        return invocations

    if _PYTHON_BIN_RE.match(cmd_base_lower) or cmd_base_lower == "py":
        j = i + 1
        while j < len(tokens):
            tok = tokens[j]
            parsed_m = _python_m_invocation(tokens, j)
            if parsed_m is not None:
                mod_name, rest = parsed_m
                if _is_pytest_module(mod_name):
                    invocations.append(rest)
                return invocations
            if tok in _PY_VALUE_FLAGS:
                j += 2
                continue
            if tok.startswith("-"):
                j += 1
                continue
            return invocations
    return invocations


def _scan_shell_script_for_pytest(script: str, depth: int) -> list[list[str]]:
    if depth > _MAX_SHELL_DEPTH:
        return []
    logical = "\n".join(_join_line_continuations(_strip_shell_comments(script)))
    masked, extracted = _extract_and_mask_substitutions(logical, depth)
    found: list[list[str]] = []
    for sub_cmd in extracted:
        found.extend(_scan_shell_script_for_pytest(sub_cmd, depth + 1))
    in_sq = False
    in_dq = False
    escaped = False
    buf: list[str] = []
    i = 0
    n = len(masked)

    def _flush_stage() -> None:
        raw = "".join(buf).strip()
        buf.clear()
        if raw:
            for stage in _split_pipe_stages(raw):
                found.extend(_extract_pytest_invocations_from_stage(stage, depth))

    while i < n:
        ch = masked[i]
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
            if ch in ("\n", ";", "(", ")"):
                _flush_stage()
                i += 1
                continue
            if masked[i : i + 2] in ("&&", "||"):
                _flush_stage()
                i += 2
                continue
        buf.append(ch)
        i += 1
    _flush_stage()
    return found


def _update_case_stack(words: list[str], case_stack: list[str]) -> None:
    for word in words:
        if word == "case":
            case_stack.append("word")
        elif word == "in" and case_stack and case_stack[-1] == "word":
            case_stack[-1] = "pattern"
        elif word == "esac" and case_stack:
            case_stack.pop()


def _update_errexit_enabled(unquoted_seg: str, current: bool) -> tuple[bool, bool]:
    rem = _strip_cmd_prefixes(_safe_shlex_split(unquoted_seg.lstrip("{ ")), allow_open_paren=False)
    if not rem:
        return current, False
    if rem[0] == "shopt":
        tokens = rem[1:]
        if "errexit" in tokens:
            if any(re.fullmatch(r"-[a-zA-Z]*u[a-zA-Z]*o|-[a-zA-Z]*ou[a-zA-Z]*", t) for t in tokens):
                return False, True
            if "-u" in tokens and "-o" in tokens:
                return False, True
            if any(re.fullmatch(r"-[a-zA-Z]*s[a-zA-Z]*o|-[a-zA-Z]*os[a-zA-Z]*", t) for t in tokens):
                return True, False
            if "-s" in tokens and "-o" in tokens:
                return True, False
        return current, False
    if rem[0] != "set":
        return current, False
    tokens = rem[1:]
    turned_off = False
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            break
        if len(tok) >= 2 and tok[0] in ("-", "+") and tok[1] not in ("-", "+"):
            enable = tok[0] == "-"
            flags = tok[1:]
            if "o" in flags:
                o_idx = flags.index("o")
                if "e" in flags[:o_idx]:
                    current = enable
                    if not enable:
                        turned_off = True
                opt_name = flags[o_idx + 1 :]
                if opt_name:
                    if opt_name == "errexit":
                        current = enable
                        if not enable:
                            turned_off = True
                    i += 1
                    continue
                if i + 1 < len(tokens):
                    if tokens[i + 1] == "errexit":
                        current = enable
                        if not enable:
                            turned_off = True
                    i += 2
                    continue
            elif "e" in flags:
                current = enable
                if not enable:
                    turned_off = True
        i += 1
    return current, turned_off


def _is_exit_zero_stage(stage: str) -> bool:
    tokens = _safe_shlex_split(stage.lstrip("({ "))
    i = 0
    while i < len(tokens) and tokens[i] in _SHELL_PREFIX_WORDS:
        i += 1
    if i + 1 >= len(tokens):
        return False
    return tokens[i] == "exit" and re.fullmatch(r"\+?0+", tokens[i + 1]) is not None


def _pwsh_preserves_native_status(stage: str) -> bool:
    tokens = _safe_shlex_split(stage.lstrip("({ "))
    return (
        len(tokens) == 2
        and tokens[0].lower() == "exit"
        and tokens[1].lower() in ("$lastexitcode", "${lastexitcode}")
    )


def _split_shell_commands(script: str) -> list[str]:
    cmds: list[str] = []
    buf: list[str] = []
    in_sq = False
    in_dq = False
    escaped = False
    i = 0
    n = len(script)

    def _flush() -> None:
        seg = "".join(buf).strip()
        buf.clear()
        if seg:
            cmds.append(seg)

    while i < n:
        ch = script[i]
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
            if ch in ("\n", ";", "(", ")", "{", "}"):
                _flush()
                i += 1
                continue
            if script[i : i + 2] in ("&&", "||"):
                _flush()
                i += 2
                continue
        buf.append(ch)
        i += 1
    _flush()
    return cmds


def _check_trap_masking(stage: str) -> str | None:
    tokens = _safe_shlex_split(stage.lstrip("({ "))
    i = 0
    while i < len(tokens) and (tokens[i] in _SHELL_PREFIX_WORDS or _ENV_ASSIGN_RE.match(tokens[i])):
        i += 1
    if i >= len(tokens) or tokens[i] != "trap":
        return None
    j = i + 1
    while j < len(tokens):
        tok = tokens[j]
        if tok == "--":
            j += 1
            break
        if tok in ("-p", "-l"):
            return None
        break
    rem = tokens[j:]
    if len(rem) < 2:
        return None
    action = rem[0]
    if action == "-":
        return None
    sigs = {s.upper().removeprefix("SIG") for s in rem[1:]}
    allowed_sigs = {"EXIT", "0", "INT", "2", "TERM", "15"}
    disallowed = sorted(sigs - allowed_sigs)
    if disallowed:
        return f"trap on disallowed signal {'/'.join(disallowed)} (only EXIT/INT/TERM cleanup traps allowed): {stage}"
    watched = sigs & {"EXIT", "0"}
    if not watched:
        return None
    if _MASK_EXIT_RE.search(action):
        return f"trap on {'/'.join(sorted(watched))} masks failure with fallback: {stage}"
    cmds = _split_shell_commands(action)
    for cmd_idx, raw_cmd in enumerate(cmds):
        parts = _safe_shlex_split(raw_cmd)
        k = 0
        while k < len(parts) and parts[k] in _SHELL_PREFIX_WORDS:
            k += 1
        if k >= len(parts):
            continue
        verb = parts[k]
        if verb in ("exit", "return") and k + 1 < len(parts) and re.fullmatch(r"\+?0+", parts[k + 1]):
            return f"trap on {'/'.join(sorted(watched))} forces status 0 via '{verb} {parts[k + 1]}': {stage}"
        if verb == "exit" and k + 1 == len(parts) and cmd_idx > 0:
            return f"trap on {'/'.join(sorted(watched))} runs bare exit after prior command (masks status): {stage}"
    return None


def _posix_flags_enable_errexit(flags: list[str]) -> bool:
    enabled = False
    i = 0
    while i < len(flags):
        tok = flags[i]
        if tok == "--":
            break
        if tok.startswith(("--rcfile=", "--init-file=")):
            i += 1
            continue
        if tok == "-o" and i + 1 < len(flags):
            if flags[i + 1] == "errexit":
                enabled = True
            i += 2
            continue
        if tok == "+o" and i + 1 < len(flags):
            if flags[i + 1] == "errexit":
                enabled = False
            i += 2
            continue
        if tok == "-oerrexit":
            enabled = True
            i += 1
            continue
        if tok == "+oerrexit":
            enabled = False
            i += 1
            continue
        if tok in ("-O", "+O"):
            i += 2
            continue
        if tok.startswith("-") and not tok.startswith("--"):
            if "e" in tok[1:]:
                enabled = True
            i += 1
            continue
        if tok.startswith("+") and not tok.startswith("++"):
            if "e" in tok[1:]:
                enabled = False
            i += 1
            continue
        break
    return enabled


_VERIFY_SCRIPT_NAMES = frozenset(
    {
        "fitness_checks.py",
        "gen_reference.py",
        "check_diagnostic_ratchet.py",
        "verify_pob_tla_traces.py",
    }
)
_NPM_VALUE_FLAGS = frozenset({"--prefix", "-C", "--loglevel", "--userconfig", "--cache", "--workspace", "-w"})


def _is_pwsh_shell(shell_spec: object) -> bool:
    if not isinstance(shell_spec, str) or not shell_spec.strip():
        return False
    tokens = _safe_shlex_split(shell_spec)
    if not tokens:
        return False
    return _cmd_basename(tokens[0]) in _PWSH_SHELLS


def _label_is_windows(label: str) -> bool:
    token = label.strip().lower()
    return token == "windows" or token.startswith("windows-")


def _label_proves_non_windows(label: str) -> bool:
    token = label.strip().lower()
    return token in {"ubuntu", "macos", "linux"} or token.startswith(("ubuntu-", "macos-"))


def _runs_on_mapping_value(runs_on: dict[object, object], key: str) -> object:
    wanted = key.lower()
    for item_key, value in runs_on.items():
        if isinstance(item_key, str) and item_key.lower() == wanted:
            return value
    return None


def _runs_on_labels(runs_on: object) -> list[str]:
    if isinstance(runs_on, str):
        return [runs_on]
    if _is_obj_list(runs_on):
        return [item for item in runs_on if isinstance(item, str)]
    if _is_obj_dict(runs_on):
        raw_labels = _runs_on_mapping_value(runs_on, "labels")
        if isinstance(raw_labels, str):
            return [raw_labels]
        if _is_obj_list(raw_labels):
            return [item for item in raw_labels if isinstance(item, str)]
    return []


def _runs_on_has_group(runs_on: object) -> bool:
    return _is_obj_dict(runs_on) and _runs_on_mapping_value(runs_on, "group") is not None


def _value_has_windows_label(val: object) -> bool:
    if isinstance(val, str):
        return _label_is_windows(val)
    if _is_obj_list(val):
        return any(_value_has_windows_label(item) for item in val)
    if _is_obj_dict(val):
        return any(_value_has_windows_label(item) for item in val.values())
    return False


def _value_has_expression(val: object) -> bool:
    if isinstance(val, str):
        return "${{" in val
    if _is_obj_list(val):
        return any(_value_has_expression(item) for item in val)
    if _is_obj_dict(val):
        return any(_value_has_expression(item) for item in val.values())
    return False


def _value_may_be_windows_runner(val: object) -> bool:
    return _value_has_windows_label(val) or _value_has_expression(val)


def _value_proves_non_windows(val: object) -> bool:
    if isinstance(val, str):
        return _label_proves_non_windows(val)
    if _is_obj_list(val):
        return bool(val) and all(_value_proves_non_windows(item) for item in val)
    return False


_MATRIX_REF_RE = re.compile(
    r"matrix(?:\.([A-Za-z_][A-Za-z0-9_-]*)|\[\s*['\"]([^'\"]+)['\"]\s*\])",
    re.IGNORECASE,
)
_EXPR_BLOCK_RE = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
_PURE_MATRIX_EXPR_RE = re.compile(
    r"""^\s*matrix(?:\.[A-Za-z_][A-Za-z0-9_-]*|\[\s*['"][^'"]+['"]\s*\])\s*$""",
    re.IGNORECASE,
)


def _matrix_keys_in_runs_on(labels: list[str]) -> set[str]:
    keys: set[str] = set()
    for label in labels:
        if "${{" not in label:
            continue
        for match in _MATRIX_REF_RE.finditer(label):
            key = match.group(1) or match.group(2)
            if key:
                keys.add(key.lower())
    return keys


def _dict_values_for_key_ci(mapping: dict[str, object], key: str) -> list[object]:
    wanted = key.lower()
    return [value for item_key, value in mapping.items() if item_key.lower() == wanted]


def _matrix_keys_may_be_windows(job_dict: dict[str, object], keys: set[str]) -> bool:
    if not keys:
        return False
    strategy = _as_str_dict(job_dict.get("strategy"))
    if strategy is None:
        return True
    matrix = strategy.get("matrix")
    matrix_dict = _as_str_dict(matrix)
    if matrix_dict is None:
        return True
    for key in keys:
        values = _dict_values_for_key_ci(matrix_dict, key)
        if not values or any(_value_may_be_windows_runner(value) for value in values):
            return True
    include = matrix_dict.get("include")
    if include is None:
        return False
    if not _is_obj_list(include):
        return True
    for item in include:
        item_dict = _as_str_dict(item)
        if item_dict is None:
            return True
        for key in keys:
            if any(_value_may_be_windows_runner(value) for value in _dict_values_for_key_ci(item_dict, key)):
                return True
    return False


def _matrix_keys_prove_non_windows(job_dict: dict[str, object], keys: set[str]) -> bool:
    if not keys:
        return False
    strategy = _as_str_dict(job_dict.get("strategy"))
    if strategy is None:
        return False
    matrix = strategy.get("matrix")
    matrix_dict = _as_str_dict(matrix)
    if matrix_dict is None:
        return False
    include = matrix_dict.get("include")
    include_items: list[dict[str, object]] = []
    if include is not None:
        if not _is_obj_list(include):
            return False
        for item in include:
            item_dict = _as_str_dict(item)
            if item_dict is None:
                return False
            include_items.append(item_dict)
    for key in keys:
        values = _dict_values_for_key_ci(matrix_dict, key)
        include_values = [value for item in include_items for value in _dict_values_for_key_ci(item, key)]
        resolved = [*values, *include_values]
        if not resolved or not all(_value_proves_non_windows(value) for value in resolved):
            return False
    return True


def _runs_on_is_resolved_matrix_ref(labels: list[str]) -> bool:
    saw_expr = False
    for label in labels:
        stripped = label.strip()
        blocks = _EXPR_BLOCK_RE.findall(stripped)
        if not blocks:
            if "${{" in stripped:
                return False
            continue
        saw_expr = True
        if len(blocks) != 1 or _PURE_MATRIX_EXPR_RE.fullmatch(blocks[0]) is None:
            return False
        if _EXPR_BLOCK_RE.sub("", stripped).strip():
            return False
    return saw_expr


def _runs_on_windows(runs_on: object, job_dict: dict[str, object] | None = None) -> bool:
    labels = _runs_on_labels(runs_on)
    if any(_label_is_windows(label) for label in labels):
        return True
    if not any("${{" in label for label in labels):
        return _runs_on_has_group(runs_on) and not any(_label_proves_non_windows(label) for label in labels)
    if job_dict is None:
        return True
    keys = _matrix_keys_in_runs_on(labels)
    if keys and _runs_on_is_resolved_matrix_ref(labels):
        if _matrix_keys_may_be_windows(job_dict, keys):
            return True
        if not _runs_on_has_group(runs_on):
            return False
        if any(_label_proves_non_windows(label) for label in labels if "${{" not in label):
            return False
        return not _matrix_keys_prove_non_windows(job_dict, keys)
    return True


def _step_is_pwsh(step_shell: object, runs_on_windows: bool) -> bool:
    if isinstance(step_shell, str) and step_shell.strip():
        return _is_pwsh_shell(step_shell)
    return runs_on_windows


def _extract_inline_shell_scripts(stage: str, current_errexit: bool) -> list[tuple[str, bool, bool]]:
    scripts: list[tuple[str, bool, bool]] = []
    rem = _unwrap_command_wrappers(_safe_shlex_split(stage.lstrip("({ ")), allow_command_query=True)
    if not rem:
        return scripts
    cmd_base = _cmd_basename(rem[0])
    if cmd_base == "eval" and len(rem) > 1:
        scripts.append((" ".join(rem[1:]), current_errexit, False))
        return scripts
    if cmd_base in _POSIX_SHELLS:
        flag_toks: list[str] = []
        j = 1
        while j < len(rem):
            tok = rem[j]
            if tok == "--":
                break
            if tok in _POSIX_SHELL_VALUE_FLAGS:
                flag_toks.extend(rem[j : j + 2])
                j += 2
                continue
            if tok.startswith(("--rcfile=", "--init-file=")):
                flag_toks.append(tok)
                j += 1
                continue
            if tok == "--command" or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]):
                if tok != "--command":
                    flag_toks.append(tok)
                if j + 1 < len(rem):
                    scripts.append((rem[j + 1], _posix_flags_enable_errexit(flag_toks), False))
                break
            if tok.startswith(("-", "+")):
                flag_toks.append(tok)
                j += 1
                continue
            break
    elif cmd_base in _PWSH_SHELLS:
        j = 1
        while j < len(rem):
            if rem[j].lower() in ("-c", "-command") and j + 1 < len(rem):
                scripts.append((rem[j + 1], True, True))
                break
            j += 1
    return scripts


_ALLOWED_VERIFY_YAML_ENV_VARS: frozenset[str] = frozenset()
_ALLOWED_VERIFY_SHELL_VARS = frozenset(
    {"NEXT_PUBLIC_API_URL", "TLA2TOOLS", "JAVA", "CHANGED", "CHANGED_PATH", "P", "PY", "FOO"}
)
_ALLOWED_PYTEST_BOOL_FLAGS = frozenset(
    {
        "-q",
        "--quiet",
        "-v",
        "--verbose",
        "-vv",
        "-s",
        "-x",
        "--exitfirst",
        "--strict-markers",
        "--strict-config",
        "--no-header",
        "--no-summary",
        "--full-trace",
    }
)
_ALLOWED_PYTEST_VALUE_FLAGS = frozenset(
    {"-r", "--reportchars", "-k", "--tb", "--maxfail", "--durations", "--color", "-W", "--filterwarnings"}
)
_PYTEST_SHORT_CLUSTER_RE = re.compile(r"^(?:-[qvxs]+(?:r[a-zA-Z]+)?|-r[a-zA-Z]+)$")
_ALLOWED_PYTHON_BOOL_FLAGS = frozenset({"-u", "-B", "-E", "-I", "-s", "-S", "-O", "-OO"})
_ALLOWED_PYTHON_VALUE_FLAGS = frozenset({"-X", "-W"})
_ALLOWED_NPM_CI_FLAGS = frozenset({"--ignore-scripts", "--no-audit", "--no-fund", "--prefer-offline", "--offline"})


def _check_pytest_args(args: list[str]) -> str | None:
    i = 0
    opts_done = False
    while i < len(args):
        tok = args[i]
        if not opts_done and tok == "--":
            opts_done = True
            i += 1
            continue
        if not opts_done and tok.startswith("-"):
            if tok in _ALLOWED_PYTEST_BOOL_FLAGS or _PYTEST_SHORT_CLUSTER_RE.match(tok):
                i += 1
                continue
            if tok in _ALLOWED_PYTEST_VALUE_FLAGS:
                if i + 1 >= len(args):
                    return f"disallowed pytest flag '{tok}' on verification step"
                i += 2
                continue
            if "=" in tok:
                flag = tok.split("=", 1)[0]
                if flag in _ALLOWED_PYTEST_VALUE_FLAGS:
                    i += 1
                    continue
            if (tok.startswith("-r") or tok.startswith("-W") or tok.startswith("-k")) and len(tok) > 2:
                i += 1
                continue
            return f"disallowed pytest flag '{tok}' on verification step"
        if tok in (".", "..") or tok.startswith(("/", "..", "~")):
            return f"disallowed pytest target '{tok}' on verification step"
        i += 1
    return None


def _check_verify_py_script_args(norm: str, script_args: list[str]) -> str | None:
    if norm == "scripts/fitness_checks.py":
        if script_args:
            return f"disallowed fitness_checks.py argument '{script_args[0]}' on verification step"
        return None
    if norm == "scripts/gen_reference.py":
        for arg in script_args:
            if arg not in ("--check", "--check-frontend-out"):
                return f"disallowed gen_reference.py argument '{arg}' on verification step"
        if "--check" not in script_args:
            return "gen_reference.py on verification step requires '--check'"
        return None
    if norm == "scripts/check_diagnostic_ratchet.py":
        saw_check = False
        i = 0
        while i < len(script_args):
            arg = script_args[i]
            if arg == "--check":
                saw_check = True
                i += 1
                continue
            if arg == "--python":
                i += 1
                if i < len(script_args) and not script_args[i].startswith("-"):
                    i += 1
                continue
            return f"disallowed check_diagnostic_ratchet.py argument '{arg}' on verification step"
        if not saw_check:
            return "check_diagnostic_ratchet.py on verification step requires '--check'"
        return None
    if norm == "scripts/verify_pob_tla_traces.py":
        if script_args:
            return f"disallowed verify_pob_tla_traces.py argument '{script_args[0]}' on verification step"
        return None
    if norm == "installer/build_release.py":
        if len(script_args) == 2 and script_args[0] == "--verify-archive":
            target = script_args[1]
            if target and not target.startswith("-"):
                return None
        if len(script_args) == 1 and script_args[0].startswith("--verify-archive="):
            target = script_args[0].split("=", 1)[1]
            if target:
                return None
        if (
            len(script_args) == 2
            and script_args[0] == "--platform"
            and script_args[1] in ("windows", "linux", "macos")
        ):
            return None
        if (
            len(script_args) == 3
            and script_args[0] == "--platform"
            and script_args[1] in ("windows", "linux", "macos")
            and script_args[2] == "--require-inno"
        ):
            return None
        return f"disallowed build_release.py arguments '{' '.join(script_args)}' on verification step"
    return f"disallowed python script '{norm}' on verification step"


_ALLOWED_VERIFY_COMMANDS = frozenset(
    {
        "set",
        "trap",
        "exit",
        "echo",
        "true",
        "false",
        "[",
        "test",
        "[[",
        "]]",
        "which",
        "write-host",
        "get-command",
        "if",
        "elif",
        "else",
        "then",
        "fi",
        "while",
        "until",
        "in",
        "do",
        "done",
        "case",
        "esac",
    }
)
_ALLOWED_SORT_FLAGS = frozenset({"-u", "--unique", "-r", "--reverse", "-n", "-f", "-b", "-d", "-i", "-s", "-V", "-h"})
_ALLOWED_GIT_SUBCMD_FLAGS: dict[str, frozenset[str]] = {
    "diff": frozenset(
        {
            "--name-only",
            "--name-status",
            "--quiet",
            "--exit-code",
            "--cached",
            "--staged",
            "--stat",
            "--no-renames",
            "-z",
            "--no-ext-diff",
            "--no-textconv",
            "--",
        }
    ),
    "ls-files": frozenset({"--others", "--exclude-standard", "--modified", "--deleted", "--cached", "-z", "--"}),
    "status": frozenset(
        {"--porcelain", "--short", "-s", "-z", "--untracked-files=no", "--untracked-files=normal", "--untracked-files=all", "--"}
    ),
    "rev-parse": frozenset(
        {"--short", "--verify", "--abbrev-ref", "--show-toplevel", "--git-dir", "--git-common-dir", "--is-inside-work-tree", "--"}
    ),
}
_PWSH_ENV_ASSIGN_RE = re.compile(r"\$env:([A-Za-z_][A-Za-z0-9_]*)\s*=", re.IGNORECASE)
_PWSH_VAR_ASSIGN_RE = re.compile(r"^\$(?:env:)?[A-Za-z_][A-Za-z0-9_]*$", re.IGNORECASE)
_PWSH_PROP_RE = re.compile(r"^\.[A-Za-z_][A-Za-z0-9_]*$")
_VAR_DECL_CMDS = frozenset({"export", "unset"})
_ALLOWED_VERIFY_PY_SCRIPTS = frozenset(
    {
        "scripts/fitness_checks.py",
        "scripts/gen_reference.py",
        "scripts/check_diagnostic_ratchet.py",
        "scripts/verify_pob_tla_traces.py",
        "installer/build_release.py",
    }
)
_TEE_LOG_RE = re.compile(r"^[A-Za-z0-9._-]+\.log$")
_PARAM_EXP_ASSIGN_RE = re.compile(r"\$\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*:?=")
_ARITH_TARGET_RE = re.compile(
    r"(?:\b([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*(?:(?:<<|>>|[+\-*/%&|^])?=(?!=)|\+\+|--)|(?:\+\+|--)\s*([A-Za-z_][A-Za-z0-9_]*)\b)"
)
_ALLOWED_VERIFY_REDIRECT_TARGETS = frozenset(
    {"/dev/null", "$GITHUB_OUTPUT", '"$GITHUB_OUTPUT"', "${GITHUB_OUTPUT}", '"${GITHUB_OUTPUT}"'}
)
_READ_VALUE_FLAGS = frozenset({"-d", "-i", "-n", "-N", "-p", "-t", "-u"})


def _strip_single_quoted(text: str) -> str:
    out: list[str] = []
    in_sq = False
    in_dq = False
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
            out.append(" " if in_sq else ch)
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            out.append(ch)
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append(" ")
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append(ch)
            continue
        out.append(" " if in_sq else ch)
    return "".join(out)


def _check_verify_output_redirections(stage: str) -> str | None:
    in_sq = False
    in_dq = False
    escaped = False
    i = 0
    n = len(stage)
    while i < n:
        ch = stage[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            i += 1
            continue
        if in_sq or in_dq:
            i += 1
            continue
        if ch == "<":
            if stage[i : i + 3] == "<<<":
                i += 3
            elif stage[i : i + 2] == "<<":
                i += 2
            else:
                i += 1
            continue
        op_len = 0
        if stage[i : i + 3] == "&>>":
            op_len = 3
        elif stage[i : i + 2] in ("&>", ">>", ">|"):
            op_len = 2
        elif ch == ">":
            op_len = 1
        if op_len:
            j = i + op_len
            while j < n and stage[j] in (" ", "\t"):
                j += 1
            start = j
            t_sq = False
            t_dq = False
            t_esc = False
            while j < n:
                tc = stage[j]
                if t_esc:
                    t_esc = False
                    j += 1
                    continue
                if tc == "\\" and not t_sq:
                    t_esc = True
                    j += 1
                    continue
                if tc == "'" and not t_dq:
                    t_sq = not t_sq
                    j += 1
                    continue
                if tc == '"' and not t_sq:
                    t_dq = not t_dq
                    j += 1
                    continue
                if not t_sq and not t_dq and tc in (" ", "\t", ";", "|", "&", "(", ")"):
                    if j == start and tc == "&":
                        j += 1
                        while j < n and (stage[j].isdigit() or stage[j] == "-"):
                            j += 1
                    break
                j += 1
            target = stage[start:j]
            if not re.fullmatch(r"&(?:\d+|-)", target) and target not in _ALLOWED_VERIFY_REDIRECT_TARGETS:
                return f"disallowed output redirection to '{target}' on verification step"
            i = j
            continue
        i += 1
    return None


def _check_verify_env_name(name: str, *, allow_shell_vars: bool = False) -> str | None:
    upper = name.upper()
    if allow_shell_vars and upper in _ALLOWED_VERIFY_SHELL_VARS:
        return None
    if not allow_shell_vars and upper in _ALLOWED_VERIFY_YAML_ENV_VARS:
        return None
    return f"disallowed env override '{name}' on verification step"


def _check_unmasked_verify_expansions(script: str) -> str | None:
    unsq = _strip_single_quoted(script)
    for m in _PARAM_EXP_ASSIGN_RE.finditer(unsq):
        err = _check_verify_env_name(m.group(1), allow_shell_vars=True)
        if err:
            return err
    pos = 0
    while True:
        start = unsq.find("((", pos)
        if start == -1:
            break
        depth = 2
        j = start + 2
        while j < len(unsq) and depth > 0:
            if unsq[j] == "(":
                depth += 1
            elif unsq[j] == ")":
                depth -= 1
            j += 1
        inner = unsq[start + 2 : j - 2] if depth == 0 else unsq[start + 2 :]
        for m in _ARITH_TARGET_RE.finditer(inner):
            target = m.group(1) or m.group(2)
            if target:
                err = _check_verify_env_name(target, allow_shell_vars=True)
                if err:
                    return err
        pos = j if depth == 0 else start + 2
    return None


def _check_shell_env_assignment(tok: str, *, next_tok: str | None) -> str | None:
    lhs, val = tok.split("=", 1)
    var_name = lhs.rstrip("+").split("[", 1)[0]
    if var_name == "IFS" and val == "" and next_tok == "read":
        return None
    upper = var_name.upper()
    if upper == "JAVA":
        if val.strip() != "":
            return f"disallowed env override '{var_name}' on verification step"
        return None
    if upper == "TLA2TOOLS":
        if not val.strip().endswith(".jar"):
            return f"disallowed env override '{var_name}' on verification step"
        return None
    return _check_verify_env_name(var_name, allow_shell_vars=True)


def _unwrap_allowed_verify_wrappers(tokens: list[str]) -> tuple[list[str] | None, str | None]:
    i = 0
    env_expansions = 0
    while i < len(tokens):
        tok = tokens[i]
        if _ENV_ASSIGN_RE.match(tok):
            next_tok = tokens[i + 1] if i + 1 < len(tokens) else None
            err = _check_shell_env_assignment(tok, next_tok=next_tok)
            if err:
                return None, err
            i += 1
            continue
        if tok in _SHELL_PREFIX_WORDS:
            if tok == "command":
                j = i + 1
                while j < len(tokens) and tokens[j] in ("-p", "-v", "-V", "--"):
                    if tokens[j] in ("-v", "-V"):
                        return None, None
                    if tokens[j] == "--":
                        j += 1
                        break
                    j += 1
                i = j
                continue
            if tok == "builtin" and i + 1 < len(tokens) and tokens[i + 1] == "--":
                i += 2
                continue
            if tok == "time":
                i += 1
                while i < len(tokens) and tokens[i] in ("-p", "--"):
                    if tokens[i] == "--":
                        i += 1
                        break
                    i += 1
                continue
            if tok in ("nohup", "exec"):
                return None, f"disallowed wrapper '{tok}' on verification step"
            i += 1
            continue
        base = tok.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if base == "env":
            j = i + 1
            expanded = False
            while j < len(tokens):
                etok = tokens[j]
                if etok == "--":
                    i = j + 1
                    break
                if etok in ("-i", "--ignore-environment", "-", "-C", "--chdir") or etok.startswith(
                    ("-C", "--chdir=")
                ):
                    return None, f"disallowed env flag '{etok}' on verification step"
                if etok.startswith("-u") and len(etok) > 2:
                    err = _check_verify_env_name(etok[2:], allow_shell_vars=False)
                    if err:
                        return None, err
                    j += 1
                    continue
                if etok.startswith("--unset="):
                    err = _check_verify_env_name(etok.split("=", 1)[1], allow_shell_vars=False)
                    if err:
                        return None, err
                    j += 1
                    continue
                if etok in _ENV_VALUE_FLAGS:
                    if etok in ("-u", "--unset") and j + 1 < len(tokens):
                        err = _check_verify_env_name(tokens[j + 1], allow_shell_vars=False)
                        if err:
                            return None, err
                    j += 2
                    continue
                if etok in ("-S", "--split-string") and j + 1 < len(tokens) and env_expansions < _MAX_SHELL_DEPTH:
                    tokens = [*_safe_shlex_split(tokens[j + 1]), *tokens[j + 2 :]]
                    i = 0
                    env_expansions += 1
                    expanded = True
                    break
                if etok.startswith("--split-string=") and env_expansions < _MAX_SHELL_DEPTH:
                    tokens = [*_safe_shlex_split(etok.split("=", 1)[1]), *tokens[j + 1 :]]
                    i = 0
                    env_expansions += 1
                    expanded = True
                    break
                if etok.startswith("-S") and len(etok) > 2 and env_expansions < _MAX_SHELL_DEPTH:
                    tokens = [*_safe_shlex_split(etok[2:]), *tokens[j + 1 :]]
                    i = 0
                    env_expansions += 1
                    expanded = True
                    break
                if _ENV_ASSIGN_RE.match(etok):
                    next_etok = tokens[j + 1] if j + 1 < len(tokens) else None
                    err = _check_shell_env_assignment(etok, next_tok=next_etok)
                    if err:
                        return None, err
                    j += 1
                    continue
                if etok.startswith("-") and etok != "-":
                    j += 1
                    continue
                i = j
                break
            else:
                i = j
            if expanded:
                continue
            continue
        if base in ("timeout", "gtimeout"):
            i = _skip_wrapper_flags(tokens, i + 1, _TIMEOUT_VALUE_FLAGS)
            if i < len(tokens):
                i += 1
            continue
        if base == "nice":
            i = _skip_wrapper_flags(tokens, i + 1, _NICE_VALUE_FLAGS)
            continue
        break
    return tokens[i:], None


def _has_verify_archive_flag(args: list[str]) -> bool:
    return any(a == "--verify-archive" or a.startswith("--verify-archive=") for a in args)


def _check_allowed_verify_stage(stage: str, *, is_pwsh: bool, in_case_pattern: bool) -> str | None:
    if in_case_pattern:
        return None
    redir_err = _check_verify_output_redirections(stage)
    if redir_err:
        return redir_err
    for m in _PWSH_ENV_ASSIGN_RE.finditer(_blank_quotes(stage)):
        err = _check_verify_env_name(m.group(1), allow_shell_vars=True)
        if err:
            return err
    raw_tokens = _safe_shlex_split(stage.lstrip("({ ").rstrip(")} "))
    filtered_tokens: list[str] = []
    ri = 0
    while ri < len(raw_tokens):
        rtok = raw_tokens[ri]
        if re.fullmatch(r"\d*(?:>&(?:\d+|-)|<&(?:\d+|-))", rtok):
            ri += 1
            continue
        if re.fullmatch(r"\d*(?:>>?|>\||&>>?)", rtok):
            ri += 2
            continue
        if re.fullmatch(r"\d*(?:>>?|>\||&>>?)\S+", rtok):
            ri += 1
            continue
        filtered_tokens.append(rtok)
        ri += 1
    raw_tokens = filtered_tokens
    if not raw_tokens:
        return None
    if is_pwsh and _PWSH_PROP_RE.match(raw_tokens[0]) and len(raw_tokens) == 1:
        return None
    if is_pwsh and _PWSH_VAR_ASSIGN_RE.match(raw_tokens[0]) and (
        len(raw_tokens) == 1 or (len(raw_tokens) >= 2 and raw_tokens[1] == "=")
    ):
        return None
    for tok in raw_tokens:
        if tok in ("then", "do", "else", "elif", "if", "while", "until", "!", "{", "(", "time", "-p"):
            continue
        if tok == "coproc":
            return "disallowed command 'coproc' on verification step"
        if tok == "function" or _FUNC_DEF_TOKEN_RE.match(tok):
            return "disallowed shell function definition on verification step"
        break
    rem, wrap_err = _unwrap_allowed_verify_wrappers(raw_tokens)
    if wrap_err:
        return wrap_err
    if not rem:
        return None
    cmd_base = _cmd_basename(rem[0])
    if cmd_base in _VAR_DECL_CMDS:
        for arg in rem[1:]:
            if arg.startswith("-"):
                continue
            name = arg.split("=", 1)[0].rstrip("+").split("[", 1)[0]
            if "$" in name:
                return f"disallowed dynamic env override '{name}' on verification step"
            err = _check_verify_env_name(name, allow_shell_vars=False)
            if err:
                return err
        return None
    if cmd_base == "read":
        j = 1
        opts_done = False
        while j < len(rem):
            arg = rem[j]
            if not opts_done and arg == "--":
                opts_done = True
                j += 1
                continue
            if not opts_done and arg == "-a":
                if j + 1 < len(rem):
                    name = rem[j + 1].split("[", 1)[0]
                    if "$" in name:
                        return f"disallowed dynamic env override '{name}' on verification step"
                    err = _check_verify_env_name(name, allow_shell_vars=True)
                    if err:
                        return err
                j += 2
                continue
            if not opts_done and arg in _READ_VALUE_FLAGS:
                j += 2
                continue
            if not opts_done and arg.startswith("-"):
                j += 1
                continue
            name = arg.split("[", 1)[0]
            if "$" in name:
                return f"disallowed dynamic env override '{name}' on verification step"
            err = _check_verify_env_name(name, allow_shell_vars=True)
            if err:
                return err
            j += 1
        return None
    if cmd_base == "for":
        if len(rem) >= 2:
            name = rem[1].split("[", 1)[0]
            if "$" in name:
                return f"disallowed dynamic env override '{name}' on verification step"
            err = _check_verify_env_name(name, allow_shell_vars=True)
            if err:
                return err
        return None
    if cmd_base == "tee":
        targets: list[str] = []
        for arg in rem[1:]:
            if arg == "-a":
                continue
            if arg.startswith("-"):
                return f"disallowed tee flag '{arg}' on verification step"
            if _TEE_LOG_RE.match(arg) is None:
                return f"disallowed tee target '{arg}' on verification step"
            targets.append(arg)
        if not targets:
            return "disallowed tee target '' on verification step"
        return None
    if cmd_base == "sort":
        for arg in rem[1:]:
            if arg not in _ALLOWED_SORT_FLAGS:
                return f"disallowed sort argument '{arg}' on verification step"
        return None
    if cmd_base == "git":
        subcmd: str | None = None
        j = 1
        while j < len(rem):
            arg = rem[j]
            if arg == "-C":
                if j + 1 >= len(rem):
                    return "disallowed git flag '-C' without directory operand on verification step"
                j += 2
                continue
            if arg.startswith("-C") and len(arg) > 2:
                j += 1
                continue
            if arg in ("-P", "--no-pager", "--no-optional-locks"):
                j += 1
                continue
            if arg.startswith("-"):
                return f"disallowed git flag '{arg}' on verification step"
            subcmd = arg
            break
        if subcmd not in _ALLOWED_GIT_SUBCMD_FLAGS:
            return f"disallowed git subcommand '{subcmd or ''}' on verification step"
        allowed_flags = _ALLOWED_GIT_SUBCMD_FLAGS[subcmd]
        for sarg in rem[j + 1 :]:
            if sarg == "--":
                break
            if sarg.startswith("-") and sarg not in allowed_flags:
                return f"disallowed git {subcmd} flag '{sarg}' on verification step"
        return None
    if cmd_base == "java":
        if rem[1:] in (["-version"], ["--version"]):
            return None
        return "disallowed java invocation on verification step (only '-version'/'--version' allowed)"
    if cmd_base in ("pytest", "py.test"):
        return _check_pytest_args(rem[1:])
    if _PYTHON_BIN_RE.match(cmd_base) or cmd_base == "py":
        j = 1
        while j < len(rem):
            tok = rem[j]
            if tok in ("-c", "-") or tok.startswith("-c"):
                return "disallowed inline python ('-c'/'-') on verification step"
            parsed_m = _python_m_invocation(rem, j)
            if parsed_m is not None:
                mod_name, mod_args = parsed_m
                if _is_pytest_module(mod_name):
                    return _check_pytest_args(mod_args)
                if mod_name.lower() == "pip":
                    if mod_args in (
                        ["install", "--require-hashes", "-r", "backend/requirements.lock.txt"],
                        ["install", "-r", "backend/requirements.lock.txt", "--require-hashes"],
                    ):
                        return None
                    return (
                        "disallowed pip invocation on verification step "
                        "(only hash-locked backend/requirements.lock.txt install allowed)"
                    )
                return f"disallowed python module '{mod_name}' on verification step"
            if tok in _ALLOWED_PYTHON_BOOL_FLAGS:
                j += 1
                continue
            if tok in _ALLOWED_PYTHON_VALUE_FLAGS:
                if j + 1 >= len(rem):
                    return f"disallowed python flag '{tok}' on verification step"
                j += 2
                continue
            if tok.startswith("-"):
                return f"disallowed python flag '{tok}' on verification step"
            norm = tok.replace("\\", "/").removeprefix("./")
            if norm in _ALLOWED_VERIFY_PY_SCRIPTS:
                return _check_verify_py_script_args(norm, rem[j + 1 :])
            return f"disallowed python script '{tok}' on verification step"
        return "disallowed bare python invocation on verification step"
    if cmd_base == "npm":
        if len(rem) < 2:
            return "disallowed bare npm invocation on verification step"
        subcmd = rem[1]
        if subcmd.startswith("-"):
            return f"disallowed npm flag '{subcmd}' on verification step"
        if subcmd == "ci":
            npm_args = rem[2:]
            if "--ignore-scripts" not in npm_args:
                return "disallowed 'npm ci' without '--ignore-scripts' on verification step"
            for arg in npm_args:
                if arg not in _ALLOWED_NPM_CI_FLAGS:
                    return f"disallowed npm flag '{arg}' on verification step"
            return None
        if subcmd == "test":
            if len(rem) != 2:
                return f"disallowed npm flag '{rem[2]}' on verification step"
            return None
        if subcmd == "run":
            if len(rem) < 3 or rem[2] not in ("build", "test", "test:mutate", "lint"):
                return f"disallowed npm command '{' '.join(rem[1:3])}' on verification step"
            if len(rem) != 3:
                return f"disallowed npm flag '{rem[3]}' on verification step"
            return None
        return f"disallowed npm command '{' '.join(rem[1:3])}' on verification step"
    if cmd_base == "npx":
        for arg in rem[1:]:
            if arg == "--":
                break
            if not arg.startswith("-"):
                break
            if arg not in ("--no-install", "--no"):
                return f"disallowed npx flag '{arg}' on verification step"
        sub = _unwrap_npx_target(rem)
        if sub:
            sub_base = _cmd_basename(sub[0])
            if sub_base in ("pytest", "py.test"):
                return _check_pytest_args(sub[1:])
            if sub_base == "tsc":
                tsc_args = sub[1:]
                if "--noEmit" not in tsc_args:
                    return "disallowed tsc argument '' on verification step"
                k = 0
                while k < len(tsc_args):
                    targ = tsc_args[k]
                    if targ == "--noEmit":
                        k += 1
                        continue
                    if targ in ("-p", "--project") and k + 1 < len(tsc_args) and tsc_args[k + 1] in (
                        "tsconfig.json",
                        "tsconfig.test.json",
                    ):
                        k += 2
                        continue
                    return f"disallowed tsc argument '{targ}' on verification step"
                return None
        return "disallowed npx target on verification step"
    if cmd_base == "coverage":
        sub = _unwrap_coverage_run(rem)
        if len(sub) >= 2 and sub[0] == "-m" and _is_pytest_module(sub[1]):
            return _check_pytest_args(sub[2:])
        if sub:
            norm = sub[0].replace("\\", "/").removeprefix("./")
            if norm in _ALLOWED_VERIFY_PY_SCRIPTS:
                return _check_verify_py_script_args(norm, sub[1:])
        return "disallowed coverage command on verification step"
    if cmd_base in _POSIX_SHELLS:
        has_c_or_n = False
        j = 1
        while j < len(rem):
            tok = rem[j]
            if tok == "--":
                break
            if tok in ("--rcfile", "--init-file") or tok.startswith(("--rcfile=", "--init-file=")):
                return f"disallowed nested shell flag '{tok}' on verification step"
            if tok in _POSIX_SHELL_VALUE_FLAGS:
                j += 2
                continue
            if tok == "--command" or (
                tok.startswith("-") and not tok.startswith("--") and ("c" in tok[1:] or "n" in tok[1:])
            ):
                has_c_or_n = True
                break
            if tok == "-s" or (tok.startswith("-") and not tok.startswith("--") and "s" in tok[1:]):
                return "disallowed nested shell stdin ('-s') on verification step"
            if tok.startswith(("-", "+")):
                j += 1
                continue
            break
        if not has_c_or_n:
            return "disallowed nested shell invocation without '-c'/'-n' on verification step"
        return None
    if cmd_base in _PWSH_SHELLS:
        if any(tok.lower() in ("-c", "-command") for tok in rem[1:]):
            return None
        return "disallowed nested PowerShell invocation without '-Command' on verification step"
    if cmd_base in _ALLOWED_VERIFY_COMMANDS:
        return None
    return f"disallowed command '{cmd_base}' on verification step"


def _stage_executes_verify(stage: str, depth: int = 0) -> bool:
    if depth > _MAX_SHELL_DEPTH:
        return False
    tokens = _safe_shlex_split(stage.lstrip("({ "))
    rem = _unwrap_command_wrappers(tokens, allow_command_query=True)
    if not rem:
        return False
    cmd_base = _cmd_basename(rem[0])
    if cmd_base in ("pytest", "py.test") or cmd_base in _VERIFY_SCRIPT_NAMES:
        return True
    if cmd_base == "build_release.py":
        return _has_verify_archive_flag(rem[1:])
    if cmd_base == "npx":
        sub = _unwrap_npx_target(rem)
        if sub:
            sub_base = _cmd_basename(sub[0])
            return sub_base in ("pytest", "py.test")
        return False
    if cmd_base == "coverage":
        sub = _unwrap_coverage_run(rem)
        if len(sub) >= 2 and sub[0] == "-m" and _is_pytest_module(sub[1]):
            return True
        if sub:
            arg_base = sub[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
            return arg_base in _VERIFY_SCRIPT_NAMES or (
                arg_base == "build_release.py" and _has_verify_archive_flag(sub[1:])
            )
        return False
    if _PYTHON_BIN_RE.match(cmd_base) or cmd_base == "py":
        j = 1
        while j < len(rem):
            tok = rem[j]
            parsed_m = _python_m_invocation(rem, j)
            if parsed_m is not None:
                return _is_pytest_module(parsed_m[0])
            if tok in _PY_VALUE_FLAGS:
                j += 2
                continue
            if tok.startswith("-"):
                j += 1
                continue
            arg_base = tok.replace("\\", "/").rsplit("/", 1)[-1].lower()
            if arg_base in _VERIFY_SCRIPT_NAMES:
                return True
            if arg_base == "build_release.py":
                return _has_verify_archive_flag(rem[j + 1 :])
            return False
        return False
    if cmd_base == "npm":
        j = 1
        while j < len(rem):
            tok = rem[j]
            if tok in _NPM_VALUE_FLAGS:
                j += 2
                continue
            if tok.startswith("-"):
                j += 1
                continue
            if tok == "test":
                return True
            if tok == "run" and j + 1 < len(rem):
                return rem[j + 1] in ("build", "test:mutate", "test")
            return False
        return False
    if cmd_base in _POSIX_SHELLS or cmd_base in _PWSH_SHELLS or cmd_base == "eval":
        for inner_script, _, inner_pwsh in _extract_inline_shell_scripts(stage, True):
            if _script_has_verify(inner_script, depth + 1, is_pwsh=inner_pwsh):
                return True
    return False


def _script_has_verify(script: str, depth: int = 0, *, is_pwsh: bool = False) -> bool:
    if depth > _MAX_SHELL_DEPTH:
        return False
    logical = "\n".join(_join_line_continuations(_strip_shell_comments(script)))
    masked, extracted = _extract_and_mask_substitutions(logical, depth)
    for sub_cmd in extracted:
        if _script_has_verify(sub_cmd, depth + 1, is_pwsh=is_pwsh):
            return True
    in_sq = False
    in_dq = False
    escaped = False
    buf: list[str] = []
    i = 0
    n = len(masked)

    def _check_buf() -> bool:
        raw = "".join(buf).strip()
        buf.clear()
        if not raw:
            return False
        for stage in _split_pipe_stages(raw):
            if _stage_executes_verify(stage, depth):
                return True
        return False

    while i < n:
        ch = masked[i]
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
            if ch in ("\n", ";", "(", ")", "{", "}"):
                if _check_buf():
                    return True
                i += 1
                continue
            if masked[i : i + 2] in ("&&", "||"):
                if _check_buf():
                    return True
                i += 2
                continue
            if ch == "&":
                prev_ch = masked[i - 1] if i > 0 else ""
                next_ch = masked[i + 1] if i + 1 < n else ""
                if prev_ch not in (">", "<", "|") and next_ch != ">":
                    if _check_buf():
                        return True
                    i += 1
                    continue
        buf.append(ch)
        i += 1
    return _check_buf()


def _shell_enables_errexit(shell_spec: object) -> bool:
    if not isinstance(shell_spec, str) or "{0}" not in shell_spec:
        return True
    tokens = _safe_shlex_split(shell_spec)
    if not tokens:
        return True
    cmd_base = _cmd_basename(tokens[0])
    if cmd_base not in _POSIX_SHELLS:
        return True
    before = tokens[1 : tokens.index("{0}")] if "{0}" in tokens else tokens[1:]
    return _posix_flags_enable_errexit(before)


_PWSH_COND_KW_RE = re.compile(r"\b(?:if|elseif|while|until)\s*$")
_BRACE_OPEN_PREFIX_WORDS = frozenset({"", "!", "then", "do", "else", "{", "(", "time", "-p", "--"})


def _update_cond_depth(
    unquoted_words: list[str],
    current: int,
    *,
    is_pwsh: bool = False,
) -> tuple[int, bool, bool]:
    in_cond = current > 0
    negated = False
    saw_time = False
    for word in unquoted_words:
        if not is_pwsh and word in ("if", "elif", "while", "until"):
            current += 1
            in_cond = True
            saw_time = False
        elif not is_pwsh and word in ("then", "do"):
            if current > 0:
                current -= 1
            in_cond = False
            saw_time = False
        elif word == "!":
            negated = True
            saw_time = False
        elif word == "time":
            saw_time = True
        elif saw_time and word in ("-p", "--"):
            if word == "--":
                saw_time = False
        elif word in ("else", "{", "("):
            saw_time = False
        else:
            break
    return current, in_cond, negated


def _check_f11_script_body(
    script: str,
    rel: str,
    job_id: str,
    idx: int,
    *,
    depth: int = 0,
    outer_verify: bool = False,
    enforce_allowlist: bool = False,
    errexit_initial: bool = True,
    is_pwsh: bool = False,
) -> str | None:
    if depth > _MAX_SHELL_DEPTH:
        if enforce_allowlist or outer_verify or _VERIFY_KW_RE.search(script):
            return f"shell nesting depth exceeded on verification step in {rel} ({job_id}#{idx})"
        return None
    is_verify_block = (
        outer_verify
        or bool(_VERIFY_KW_RE.search(script))
        or _script_has_verify(script, depth, is_pwsh=is_pwsh)
    )
    check_allowlist = enforce_allowlist or is_verify_block
    if check_allowlist:
        exp_err = _check_unmasked_verify_expansions(script)
        if exp_err:
            return f"{exp_err} in {rel} ({job_id}#{idx})"
    if depth == 0:
        for pytest_args in _scan_shell_script_for_pytest(script, 0):
            if not _has_pytest_rs_flag(pytest_args):
                return (
                    f"pytest call missing -rs skip summary in {rel} ({job_id}#{idx}): "
                    f"pytest {' '.join(pytest_args)} "
                    "(add '-rs' or include 's' in '--reportchars=...')"
                )
    masked, extracted = _extract_and_mask_substitutions(script, depth)
    for sub_cmd in extracted:
        for pytest_args in _scan_shell_script_for_pytest(sub_cmd, depth + 1):
            if not _has_pytest_rs_flag(pytest_args):
                return (
                    f"pytest call missing -rs skip summary in {rel} ({job_id}#{idx}): "
                    f"pytest {' '.join(pytest_args)} "
                    "(add '-rs' or include 's' in '--reportchars=...')"
                )
    if is_verify_block and _has_process_substitution(script):
        return (
            f"process substitution ('<(...)' / '>(...)') is disallowed on verification steps in {rel} ({job_id}#{idx})"
        )
    for sub_cmd in extracted:
        if _script_has_verify(sub_cmd, depth + 1, is_pwsh=is_pwsh):
            return (
                "verification command inside command substitution ('$(...)' / '`...`') "
                f"is disallowed in {rel} ({job_id}#{idx}) because its exit status can be discarded"
            )
        err = _check_f11_script_body(
            sub_cmd,
            rel,
            job_id,
            idx,
            depth=depth + 1,
            outer_verify=is_verify_block,
            enforce_allowlist=check_allowlist,
            errexit_initial=False,
            is_pwsh=is_pwsh,
        )
        if err:
            return err

    pipefail_stack: list[bool] = [False]
    errexit_enabled_stack: list[bool] = [errexit_initial]
    cond_depth_stack: list[int] = [0]
    seen_verify_stack: list[bool] = [False]
    completed_verify_stack: list[bool] = [False]
    scope_has_verify_stack: list[bool] = [False]
    buf_has_verify_stack: list[bool] = [False]
    scope_neg_stack: list[bool] = [False]
    scope_kind_stack: list[str] = ["root"]
    prev_sep_stack: list[str] = ["\n"]
    scope_bufs: list[str] = [""]
    scope_check_bufs: list[str] = [""]
    scope_all_text: list[list[str]] = [[]]
    case_stack: list[str] = []
    last_negated = False
    last_pwsh_cond_kw = False
    in_sq = False
    in_dq = False
    escaped = False
    i = 0
    n = len(masked)

    def _flush_pipe(next_sep: str = "\n") -> str | None:
        nonlocal last_negated, last_pwsh_cond_kw
        raw_pipe = scope_bufs[-1].strip()
        scope_bufs[-1] = ""
        raw_check_pipe = scope_check_bufs[-1].strip()
        scope_check_bufs[-1] = ""
        buf_verify = buf_has_verify_stack[-1]
        buf_has_verify_stack[-1] = False
        prev_sep = prev_sep_stack[-1]
        prev_sep_stack[-1] = next_sep
        if not raw_pipe and not buf_verify:
            last_negated = False
            last_pwsh_cond_kw = False
            return None
        unquoted_pipe = _blank_quotes(raw_pipe)
        unquoted_words = unquoted_pipe.split()
        _update_case_stack(unquoted_words, case_stack)
        cond_before = cond_depth_stack[-1]
        new_cond, is_cond, starts_neg = _update_cond_depth(unquoted_words, cond_before, is_pwsh=is_pwsh)
        cond_depth_stack[-1] = new_cond
        last_negated = starts_neg
        last_pwsh_cond_kw = is_pwsh and bool(_PWSH_COND_KW_RE.search(unquoted_pipe))
        stages = _split_pipe_stages(raw_pipe) if raw_pipe else []
        check_stages = _split_pipe_stages(raw_check_pipe) if raw_check_pipe else []
        if len(stages) == 1:
            pipefail_stack[-1] = _update_pipefail(unquoted_pipe, pipefail_stack[-1])
            errexit_enabled_stack[-1], turned_off = _update_errexit_enabled(unquoted_pipe, errexit_enabled_stack[-1])
            if is_verify_block and turned_off:
                return (
                    f"errexit disabled ('set +e' / 'set +o errexit') on verification step in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe} (keep errexit enabled so failures stop the job)"
                )
        if check_allowlist:
            for cstage in check_stages:
                if not cstage.strip():
                    continue
                allow_err = _check_allowed_verify_stage(
                    cstage,
                    is_pwsh=is_pwsh,
                    in_case_pattern=bool(case_stack and case_stack[-1] == "pattern"),
                )
                if allow_err:
                    return f"{allow_err} in {rel} ({job_id}#{idx}): {cstage}"
        stage_has_verify = False
        for stage in stages:
            if is_verify_block:
                trap_err = _check_trap_masking(stage)
                if trap_err:
                    return f"exit-code masking ({trap_err}) in {rel} ({job_id}#{idx})"
                if seen_verify_stack[-1] and prev_sep in ("\n", ";") and _is_exit_zero_stage(stage):
                    return (
                        f"exit-code masking (unconditional 'exit 0' after verification command) in {rel} ({job_id}#{idx}): "
                        f"{stage} (remove the forced exit 0 so failures stop the job)"
                    )
                if (
                    is_pwsh
                    and completed_verify_stack[-1]
                    and prev_sep in ("\n", ";", "&")
                    and stage.strip()
                    and not _pwsh_preserves_native_status(stage)
                ):
                    return (
                        f"exit-code masking (pwsh continues after verification command) in {rel} ({job_id}#{idx}): "
                        f"{stage} (end the step with pytest's status so a later success cannot hide the failure)"
                    )
            for inner_script, inner_errexit, inner_pwsh in _extract_inline_shell_scripts(
                stage, errexit_enabled_stack[-1]
            ):
                inner_err = _check_f11_script_body(
                    inner_script,
                    rel,
                    job_id,
                    idx,
                    depth=depth + 1,
                    outer_verify=False,
                    enforce_allowlist=check_allowlist,
                    errexit_initial=inner_errexit,
                    is_pwsh=inner_pwsh,
                )
                if inner_err:
                    return inner_err
                if _script_has_verify(inner_script, depth + 1, is_pwsh=inner_pwsh):
                    stage_has_verify = True
            if _stage_executes_verify(stage, depth):
                stage_has_verify = True
            for pytest_args in _extract_pytest_invocations_from_stage(stage, depth):
                if not _has_pytest_rs_flag(pytest_args):
                    return (
                        f"pytest call missing -rs skip summary in {rel} ({job_id}#{idx}): "
                        f"pytest {' '.join(pytest_args)} "
                        "(add '-rs' or include 's' in '--reportchars=...')"
                    )
        has_verify = buf_verify or stage_has_verify
        if has_verify:
            if not errexit_enabled_stack[-1]:
                return (
                    f"verification command runs without errexit in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe} (pass '-e' or run 'set -eo pipefail')"
                )
            if starts_neg or any(scope_neg_stack):
                return (
                    f"negated verification command masks exit status in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe}"
                )
            if is_cond:
                return (
                    f"conditional verification command suppresses errexit in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe}"
                )
            if next_sep == "||":
                return (
                    f"exit-code masking ('||') on verification command in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe} (remove the fallback so failures stop the job)"
                )
            if next_sep == "&&":
                return (
                    f"errexit suppressed on verification command with trailing '&&' in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe} (run on its own line so failures stop the job)"
                )
            if next_sep == "&":
                return (
                    f"backgrounded verification command ('&') masks exit status in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe}"
                )
        pipe_check_text = re.sub(r"\|&", "|", unquoted_pipe)
        piped_verify = bool(_PIPE_VERIFY_RE.search(pipe_check_text)) or (
            has_verify and len(stages) > 1
        )
        if not pipefail_stack[-1] and piped_verify:
            return (
                f"verification command piped without pipefail in {rel} ({job_id}#{idx}) "
                "(remove the pipe or add 'set -eo pipefail')"
            )
        if has_verify:
            seen_verify_stack[-1] = True
            scope_has_verify_stack[-1] = True
            if next_sep in ("\n", ";", ")", "}"):
                completed_verify_stack[-1] = True
        scope_all_text[-1].append(raw_pipe.replace("|", " "))
        return None

    def _pop_scope(open_delim: str, close_delim: str) -> None:
        inner_all = " ".join(scope_all_text.pop())
        scope_bufs.pop()
        scope_check_bufs.pop()
        buf_has_verify_stack.pop()
        kind = scope_kind_stack.pop()
        scope_neg_stack.pop()
        if kind == "paren":
            if len(pipefail_stack) > 1:
                pipefail_stack.pop()
            else:
                pipefail_stack[:] = [False]
            if len(errexit_enabled_stack) > 1:
                errexit_enabled_stack.pop()
            else:
                errexit_enabled_stack[:] = [errexit_initial]
            if len(cond_depth_stack) > 1:
                cond_depth_stack.pop()
            else:
                cond_depth_stack[:] = [0]
        inner_seen_verify = seen_verify_stack.pop()
        inner_completed_verify = completed_verify_stack.pop()
        inner_has_verify = scope_has_verify_stack.pop()
        if len(prev_sep_stack) > 1:
            prev_sep_stack.pop()
        else:
            prev_sep_stack[:] = ["\n"]
        seen_verify_stack[-1] = seen_verify_stack[-1] or inner_seen_verify
        completed_verify_stack[-1] = completed_verify_stack[-1] or inner_completed_verify
        if inner_has_verify:
            buf_has_verify_stack[-1] = True
        scope_bufs[-1] += f" {open_delim}{inner_all}{close_delim} "

    while i < n:
        ch = masked[i]
        if escaped:
            escaped = False
            scope_bufs[-1] += ch
            scope_check_bufs[-1] += ch
            i += 1
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            scope_bufs[-1] += ch
            scope_check_bufs[-1] += ch
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            scope_bufs[-1] += ch
            scope_check_bufs[-1] += ch
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            scope_bufs[-1] += ch
            scope_check_bufs[-1] += ch
            i += 1
            continue
        if not in_sq and not in_dq:
            if ch == "\n" or ch == ";":
                is_case_end = False
                sep_len = 1
                if ch == ";":
                    if masked[i : i + 3] == ";;&":
                        sep_len = 3
                        is_case_end = True
                    elif masked[i : i + 2] in (";;", ";&"):
                        sep_len = 2
                        is_case_end = True
                err = _flush_pipe(ch)
                if err:
                    return err
                if is_case_end and case_stack:
                    case_stack[-1] = "pattern"
                i += sep_len
                continue
            if masked[i : i + 2] in ("&&", "||"):
                err = _flush_pipe(masked[i : i + 2])
                if err:
                    return err
                i += 2
                continue
            if ch == "&":
                prev_ch = masked[i - 1] if i > 0 else ""
                next_ch = masked[i + 1] if i + 1 < n else ""
                if prev_ch not in (">", "<", "|") and next_ch != ">":
                    err = _flush_pipe("&")
                    if err:
                        return err
                    i += 1
                    continue
            if ch == "{":
                prev_ch = masked[i - 1] if i > 0 else ""
                next_ch = masked[i + 1] if i + 1 < n else ""
                prefix_toks = _blank_quotes(scope_bufs[-1]).split()
                is_group_open = (
                    prev_ch != "$"
                    and (next_ch == "" or next_ch in " \t\r\n;|&)}")
                    and (
                        all(tok in _BRACE_OPEN_PREFIX_WORDS or bool(_ENV_ASSIGN_RE.match(tok)) for tok in prefix_toks)
                        or (is_pwsh and bool(prefix_toks))
                    )
                )
                if is_group_open:
                    err = _flush_pipe("{")
                    if err:
                        return err
                    scope_kind_stack.append("brace")
                    scope_neg_stack.append(last_negated)
                    last_negated = False
                    seen_verify_stack.append(seen_verify_stack[-1])
                    completed_verify_stack.append(completed_verify_stack[-1])
                    scope_has_verify_stack.append(False)
                    buf_has_verify_stack.append(False)
                    prev_sep_stack.append("\n")
                    scope_bufs.append("")
                    scope_check_bufs.append("")
                    scope_all_text.append([])
                    i += 1
                    continue
            if ch == "}" and len(scope_kind_stack) > 1 and scope_kind_stack[-1] == "brace":
                next_ch = masked[i + 1] if i + 1 < n else ""
                if next_ch == "" or next_ch in " \t\r\n;|&)}><":
                    err = _flush_pipe("}")
                    if err:
                        return err
                    _pop_scope("{", "}")
                    i += 1
                    continue
            if ch == "(":
                if case_stack and case_stack[-1] == "pattern":
                    scope_bufs[-1] += ch
                    scope_check_bufs[-1] += ch
                    i += 1
                    continue
                if _IDENT_SUFFIX_RE.search(scope_bufs[-1].rstrip()):
                    k = i + 1
                    while k < n and masked[k] in (" ", "\t"):
                        k += 1
                    if k < n and masked[k] == ")":
                        scope_bufs[-1] += "()"
                        scope_check_bufs[-1] += "()"
                        i = k + 1
                        continue
                err = _flush_pipe("(")
                if err:
                    return err
                scope_kind_stack.append("paren")
                scope_neg_stack.append(last_negated)
                last_negated = False
                pipefail_stack.append(pipefail_stack[-1])
                errexit_enabled_stack.append(errexit_enabled_stack[-1])
                cond_depth_stack.append(cond_depth_stack[-1] + (1 if last_pwsh_cond_kw else 0))
                last_pwsh_cond_kw = False
                seen_verify_stack.append(seen_verify_stack[-1])
                completed_verify_stack.append(completed_verify_stack[-1])
                scope_has_verify_stack.append(False)
                buf_has_verify_stack.append(False)
                prev_sep_stack.append("\n")
                scope_bufs.append("")
                scope_check_bufs.append("")
                scope_all_text.append([])
                i += 1
                continue
            if ch == ")":
                err = _flush_pipe(")")
                if err:
                    return err
                if case_stack and case_stack[-1] == "pattern":
                    case_stack[-1] = "body"
                    i += 1
                    continue
                if len(scope_kind_stack) > 1 and scope_kind_stack[-1] == "paren":
                    _pop_scope("(", ")")
                i += 1
                continue
        scope_bufs[-1] += ch
        scope_check_bufs[-1] += ch
        i += 1

    while len(scope_kind_stack) > 1:
        err = _flush_pipe("\n")
        if err:
            return err
        if scope_kind_stack[-1] == "brace":
            _pop_scope("{", "}")
        else:
            _pop_scope("(", ")")
    return _flush_pipe("\n")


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
                    rest = chars[idx + 1 :]
                    if rest:
                        if "s" in rest:
                            return True
                    elif i + 1 < len(args):
                        if "s" in args[i + 1]:
                            return True
                        i += 1
                    break
                if ch in _PYTEST_SHORT_VALUE_CHARS:
                    break
        i += 1
    return False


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


@dataclass(frozen=True)
class WorkflowStep:
    index: int
    run: str | None
    shell: str | None
    continue_on_error: bool
    env_keys: tuple[str, ...] = ()
    if_expr: object = None
    working_directory: str | None = None


@dataclass(frozen=True)
class WorkflowJob:
    job_id: str
    default_shell: str | None
    continue_on_error: bool
    steps: tuple[WorkflowStep, ...]
    env_keys: tuple[str, ...] = ()
    if_expr: object = None
    default_working_directory: str | None = None
    runs_on_windows: bool = False


@dataclass(frozen=True)
class WorkflowDoc:
    default_shell: str | None
    jobs: dict[str, WorkflowJob]
    env_keys: tuple[str, ...] = ()
    default_working_directory: str | None = None


def _extract_env_keys(container: dict[str, object]) -> tuple[str, ...]:
    raw_env = container.get("env")
    if not _is_obj_dict(raw_env):
        return ()
    return tuple(str(k) for k in raw_env)


def _default_shell_from_container(obj: dict[str, object]) -> str | None:
    defaults = _as_str_dict(obj.get("defaults"))
    if defaults is None:
        return None
    run_cfg = _as_str_dict(defaults.get("run"))
    if run_cfg is None:
        return None
    shell = run_cfg.get("shell")
    return shell if isinstance(shell, str) else None


def _default_workdir_from_container(obj: dict[str, object]) -> str | None:
    defaults = _as_str_dict(obj.get("defaults"))
    if defaults is None:
        return None
    run_cfg = _as_str_dict(defaults.get("run"))
    if run_cfg is None:
        return None
    wd = run_cfg.get("working-directory")
    return wd if isinstance(wd, str) else None


_PYTHON_VERIFY_IN_FRONTEND_RE = re.compile(
    r"\b(?:pytest|py\.test|python\d*(?:\.\d+)?|py|coverage|fitness_checks\.py|"
    r"gen_reference\.py|check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|build_release\.py)\b",
    re.IGNORECASE,
)


def _check_verify_if_expr(expr: object, rel: str, scope: str, job_id: str, step_index: int) -> str | None:
    if expr is None:
        return None
    if scope == "step" and rel == ".github/workflows/sync-game-data.yml" and isinstance(expr, str):
        unwrapped = expr.strip()
        m = re.fullmatch(r"\$\{\{\s*(.*?)\s*\}\}", unwrapped)
        if m:
            unwrapped = m.group(1).strip()
        if unwrapped == "inputs.dry_run != true":
            return None
    return f"disallowed conditional 'if' ({expr!r}) on verification {scope} in {rel} ({job_id}#{step_index})"


def _check_verify_workdir(
    wd: str | None, cleaned_script: str, rel: str, job_id: str, step_index: int
) -> str | None:
    if wd is None:
        return None
    norm = wd.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    while norm.endswith("/"):
        norm = norm[:-1]
    if norm in ("", "."):
        return None
    if norm == "frontend" and not _PYTHON_VERIFY_IN_FRONTEND_RE.search(cleaned_script):
        return None
    return f"disallowed working-directory '{wd}' on verification step in {rel} ({job_id}#{step_index})"


def _shell_base_name(shell_spec: str) -> str:
    tokens = _safe_shlex_split(shell_spec)
    if not tokens:
        return ""
    return _cmd_basename(tokens[0])


def _parse_workflow_yaml(text: str, rel: str) -> WorkflowDoc:
    try:
        raw_doc: object = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid workflow YAML in {rel}: {exc}") from exc
    if not _is_obj_dict(raw_doc):
        raise ValueError(f"invalid workflow YAML in {rel}: root must be a mapping")
    doc_dict: dict[str, object] = {}
    for k, v in raw_doc.items():
        if isinstance(k, str):
            doc_dict[k] = v
        elif k is True:
            doc_dict["on"] = v
        elif isinstance(k, (bool, int)):
            doc_dict[str(k)] = v
        else:
            raise ValueError(f"invalid workflow YAML in {rel}: non-string root key {k!r}")
    wf_shell = _default_shell_from_container(doc_dict)
    wf_wd = _default_workdir_from_container(doc_dict)
    wf_env_keys = _extract_env_keys(doc_dict)
    raw_jobs = doc_dict.get("jobs")
    if not _is_obj_dict(raw_jobs):
        return WorkflowDoc(
            default_shell=wf_shell,
            jobs={},
            env_keys=wf_env_keys,
            default_working_directory=wf_wd,
        )
    jobs: dict[str, WorkflowJob] = {}
    for raw_job_id, raw_job in raw_jobs.items():
        if isinstance(raw_job_id, str):
            job_id = raw_job_id
        elif isinstance(raw_job_id, (bool, int)):
            job_id = str(raw_job_id)
        else:
            continue
        job_dict = _as_str_dict(raw_job)
        if job_dict is None:
            continue
        job_shell = _default_shell_from_container(job_dict)
        if job_shell is None:
            job_shell = wf_shell
        job_wd = _default_workdir_from_container(job_dict)
        if job_wd is None:
            job_wd = wf_wd
        job_env_keys = _extract_env_keys(job_dict)
        raw_steps = job_dict.get("steps")
        steps: list[WorkflowStep] = []
        if _is_obj_list(raw_steps):
            for idx, raw_step in enumerate(raw_steps):
                step_dict = _as_str_dict(raw_step)
                if step_dict is None:
                    continue
                raw_run = step_dict.get("run")
                raw_shell = step_dict.get("shell")
                step_shell = raw_shell if isinstance(raw_shell, str) else job_shell
                raw_wd = step_dict.get("working-directory")
                step_wd = raw_wd if isinstance(raw_wd, str) else job_wd
                steps.append(
                    WorkflowStep(
                        index=idx,
                        run=raw_run if isinstance(raw_run, str) else None,
                        shell=step_shell,
                        continue_on_error=_is_continue_on_error_enabled(step_dict.get("continue-on-error")),
                        env_keys=_extract_env_keys(step_dict),
                        if_expr=step_dict.get("if"),
                        working_directory=step_wd,
                    )
                )
        jobs[job_id] = WorkflowJob(
            job_id=job_id,
            default_shell=job_shell,
            continue_on_error=_is_continue_on_error_enabled(job_dict.get("continue-on-error")),
            steps=tuple(steps),
            env_keys=job_env_keys,
            if_expr=job_dict.get("if"),
            default_working_directory=job_wd,
            runs_on_windows=_runs_on_windows(job_dict.get("runs-on"), job_dict),
        )
    return WorkflowDoc(
        default_shell=wf_shell,
        jobs=jobs,
        env_keys=wf_env_keys,
        default_working_directory=wf_wd,
    )


def _check_f11_ci_no_exit_masking(root: Path) -> str | None:
    wf_dir = root / ".github" / "workflows"
    if not wf_dir.is_dir():
        return None
    workflows = sorted({*wf_dir.glob("*.yml"), *wf_dir.glob("*.yaml")})
    for wf in workflows:
        rel = wf.relative_to(root).as_posix()
        try:
            doc = _parse_workflow_yaml(_read(wf), rel)
        except ValueError as exc:
            return str(exc)
        for job_id, job in doc.jobs.items():
            for step in job.steps:
                if step.run is None:
                    continue
                logical_lines = _join_line_continuations(_strip_shell_comments(step.run))
                cleaned = "\n".join(logical_lines)
                step_is_pwsh = _step_is_pwsh(step.shell, job.runs_on_windows)
                has_verify_kw = bool(_VERIFY_KW_RE.search(cleaned)) or _script_has_verify(
                    cleaned, 0, is_pwsh=step_is_pwsh
                )
                if has_verify_kw:
                    for env_key in (*doc.env_keys, *job.env_keys, *step.env_keys):
                        env_err = _check_verify_env_name(env_key, allow_shell_vars=False)
                        if env_err:
                            return f"{env_err} in {rel} ({job_id}#{step.index})"
                    job_if_err = _check_verify_if_expr(job.if_expr, rel, "job", job_id, step.index)
                    if job_if_err:
                        return job_if_err
                    step_if_err = _check_verify_if_expr(step.if_expr, rel, "step", job_id, step.index)
                    if step_if_err:
                        return step_if_err
                    wd_err = _check_verify_workdir(step.working_directory, cleaned, rel, job_id, step.index)
                    if wd_err:
                        return wd_err
                    if job.continue_on_error or step.continue_on_error:
                        scope = "job" if job.continue_on_error else "step"
                        return f"continue-on-error: true on verification {scope} in {rel} ({job_id}#{step.index})"
                    if step.shell is not None:
                        shell_base = _shell_base_name(step.shell)
                        if shell_base not in (_POSIX_SHELLS | _PWSH_SHELLS):
                            return (
                                f"unsupported shell '{step.shell}' on verification step in {rel} ({job_id}#{step.index})"
                            )
                for line in logical_lines:
                    unquoted_line = _blank_quotes(line)
                    if _MASK_EXIT_RE.search(line):
                        return (
                            f"exit-code masking ('|| true', '|| :', or '|| exit 0') found in {rel} ({job_id}#{step.index}): "
                            f"{line} (remove the fallback so failures stop the job)"
                        )
                    v_match = _VERIFY_KW_RE.search(unquoted_line)
                    if v_match and _SEMI_EXIT_ZERO_RE.search(line[v_match.end() :]):
                        return (
                            f"exit-code masking ('; exit 0') found in {rel} ({job_id}#{step.index}): "
                            f"{line} (remove the fallback so failures stop the job)"
                        )
                err = _check_f11_script_body(
                    cleaned,
                    rel,
                    job_id,
                    step.index,
                    errexit_initial=_shell_enables_errexit(step.shell),
                    is_pwsh=step_is_pwsh,
                )
                if err:
                    return err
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
