"""Fast (<2.0s) CI architectural fitness checks for path-of-assistant.

Supports ``--root <path>`` so mutation tests can run every rule against detached
``upstream-base`` (551689a) and single-file regression mutants.
"""

from __future__ import annotations

import argparse
import ast
import base64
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
    r"\b(?:pytest|py\.test|npm\s+(?:test|run\s+(?:build|test|test:mutate))|test:mutate|fitness_checks\.py|gen_reference\.py|"
    r"check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b"
)
_PIPE_VERIFY_RE = re.compile(
    r"\b(?:pytest|npm\s+(?:test|run\s+build)|test:mutate|fitness_checks\.py|gen_reference\.py|"
    r"check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b[^|\n]*\|\s*"
    r"(?:tee|head|tail|grep|rg|sed|awk|cat)\b"
)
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


def _safe_shlex_split(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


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
        if tok == "-m":
            return tokens[j:]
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
    cmd_base_lower = cmd.rsplit("/", 1)[-1].lower().removesuffix(".exe").removesuffix(".cmd")
    if cmd_base_lower == "npx":
        sub = _unwrap_npx_target(tokens)
        if sub:
            sub_base = sub[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe").removesuffix(".cmd")
            if sub_base in ("pytest", "py.test"):
                invocations.append(sub[1:])
        return invocations
    if cmd_base_lower == "coverage":
        sub = _unwrap_coverage_run(tokens)
        if len(sub) >= 2 and sub[0] == "-m" and sub[1] in ("pytest", "py.test"):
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

    if cmd == "pytest" or cmd.endswith("/pytest"):
        invocations.append(tokens[i + 1 :])
        return invocations

    if _PYTHON_BIN_RE.match(cmd):
        j = i + 1
        while j < len(tokens):
            tok = tokens[j]
            if tok == "-m":
                if j + 1 < len(tokens) and tokens[j + 1] == "pytest":
                    invocations.append(tokens[j + 2 :])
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


def _split_shell_commands_for_cwd(script: str) -> list[tuple[str, str, str]]:
    events: list[tuple[str, str, str]] = []
    buf: list[str] = []
    in_sq = False
    in_dq = False
    escaped = False
    i = 0
    n = len(script)

    def _flush(sep: str) -> None:
        seg = "".join(buf).strip()
        buf.clear()
        if seg:
            events.append((seg, sep, "cmd"))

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
            if ch == "(":
                prev_ch = script[i - 1] if i > 0 else ""
                if prev_ch in {"$", "<", ">"}:
                    buf.append(ch)
                    i += 1
                    continue
                _flush("(")
                events.append(("", "", "open"))
                i += 1
                continue
            if ch == ")":
                if any(tok in "".join(buf) for tok in ("$(", "<(", ">(")):
                    buf.append(ch)
                    i += 1
                    continue
                _flush(")")
                events.append(("", "", "close"))
                i += 1
                continue
            if ch in ("\n", ";", "{", "}"):
                _flush(ch)
                i += 1
                continue
            if script[i : i + 2] in ("&&", "||"):
                _flush(script[i : i + 2])
                i += 2
                continue
            if ch == "&":
                prev_ch = script[i - 1] if i > 0 else ""
                next_ch = script[i + 1] if i + 1 < n else ""
                if prev_ch not in (">", "<", "|") and next_ch != ">":
                    _flush("&")
                    i += 1
                    continue
        buf.append(ch)
        i += 1
    _flush("\n")
    return events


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
    base = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    base = base.removesuffix(".exe")
    return base in _PWSH_SHELLS


def _extract_inline_shell_scripts(stage: str, current_errexit: bool) -> list[tuple[str, bool, bool]]:
    scripts: list[tuple[str, bool, bool]] = []
    rem = _unwrap_workflow_launchers(_safe_shlex_split(stage.lstrip("({ ")))
    if not rem:
        return scripts
    cmd_base = rem[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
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
        payload = _shell_inline_payload(rem)
        if payload is not None:
            scripts.append((payload, True, True))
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
_ALLOWED_VERIFY_GIT_SUBCOMMANDS = frozenset({"diff", "ls-files", "status", "rev-parse"})
_ALLOWED_WORKFLOW_GIT_SUBCOMMANDS = frozenset(
    {
        "add",
        "checkout",
        "clone",
        "commit",
        "config",
        "diff",
        "ls-files",
        "push",
        "rev-parse",
        "status",
    }
)
_GIT_VALUE_FLAGS = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env", "--exec-path"}
)
_GIT_CONFIG_ENV_PREFIX = "GIT_CONFIG"
_FIND_EXEC_FLAGS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_FIND_EXEC_TERMINATORS = frozenset({";", "+", "\\;"})
_XARGS_VALUE_FLAGS = frozenset(
    {
        "-a",
        "--arg-file",
        "-d",
        "--delimiter",
        "-E",
        "-I",
        "-L",
        "-n",
        "--max-args",
        "-P",
        "--max-procs",
        "-s",
        "--max-chars",
        "--process-slot-var",
    }
)
_XARGS_OPTIONAL_VALUE_FLAGS = frozenset({"-e", "--eof", "-i", "--replace", "-l", "--max-lines"})
_SETSID_VALUE_FLAGS: frozenset[str] = frozenset()
_GIT_CONFIG_SUBCOMMANDS = frozenset({"get", "set", "unset", "rename-section", "remove-section", "list", "edit"})
_GIT_CONFIG_READ_SUBCOMMANDS = frozenset({"get", "list"})
_GIT_CONFIG_WRITE_SUBCOMMANDS = frozenset({"set", "unset", "rename-section", "remove-section", "edit"})
_ALLOWED_GIT_CONFIG_KEYS = frozenset({"user.name", "user.email"})
_GIT_CONFIG_READ_FLAGS = frozenset(
    {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l", "--name-only"}
)
_GIT_CONFIG_WRITE_FLAGS = frozenset(
    {"--add", "--replace-all", "--unset", "--unset-all", "--rename-section", "--remove-section", "--edit", "-e"}
)
_FLOCK_VALUE_FLAGS = frozenset({"-w", "--timeout", "-E", "--conflict-exit-code"})
_PWSH_VALUE_FLAGS = frozenset(
    {
        "-executionpolicy",
        "/executionpolicy",
        "-ep",
        "-encodedcommand",
        "/encodedcommand",
        "-inputformat",
        "/inputformat",
        "-outputformat",
        "/outputformat",
        "-windowstyle",
        "/windowstyle",
        "-workingdirectory",
        "/workingdirectory",
    }
)
_HELPER_SCRIPT_SUFFIXES = (".sh", ".bash")
_INTERP_HELPER_SUFFIXES = (".py", ".pyw", ".js", ".mjs", ".cjs", ".pl", ".rb")
_INTERP_FILE_BINS = frozenset({"perl", "ruby", "node", "nodejs"})
_PY_LAUNCH_NAMES = frozenset(
    {
        "run",
        "call",
        "Popen",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
        "system",
        "popen",
        "execv",
        "execvp",
        "execve",
        "execvpe",
        "spawnv",
        "spawnvp",
        "spawnve",
        "spawnl",
        "spawnlp",
        "create_subprocess_exec",
        "create_subprocess_shell",
    }
)
_BASH_ENV_ASSIGN_RE = re.compile(r"(?:^|[\s;|&])(?:export\s+)?(?:BASH_ENV|ENV)=([^\s;|&]+)")
_GIT_SCAN_LIMIT = "scan-limit"
_AWK_VALUE_FLAGS = frozenset({"-v", "-F", "--assign", "--field-separator"})
_SHELL_REDIR_OP_ONLY = frozenset({">", ">>", "<", "<<", "<<<", "<>", ">&", "<&", "&>", "&>>", ">|"})
_SHELL_REDIR_TOKEN_RE = re.compile(r"^(?:[0-9]+|&)?(?:>>?|<<<?|<>|>&|<&|&>>?|>\|)")
_PY_GIT_SHELL_RE = re.compile(r"(?i)(?:^|[^A-Za-z0-9_.-])(?:[^\s'\"]*[\\/])?git(?:\.exe)?\b")
_PY_GIT_ARGV_RE = re.compile(
    r"""(?ix)[\[\(]\s*(?:[rRbBuU]{1,2})?['\"](?:[^'\"]*[\\/])?git(?:\.exe)?['\"](?P<rest>(?:\s*,\s*(?:[rRbBuU]{1,2})?['\"][^'\"]*['\"])+)\s*[\])]"""
)
_PY_QUOTED_ARG_RE = re.compile(r"""(?:[rRbBuU]{1,2})?['\"]([^'\"]+)['\"]""")
_PY_GIT_CALL_RE = re.compile(
    r"""(?ix)(?:[rRbBuU]{1,2})?['\"](?:[^'\"]*[\\/])?git(?:\.exe)?['\"]\s*,\s*(?:\[|\()? (?P<rest>(?:(?:[rRbBuU]{1,2})?['\"][^'\"]*['\"]\s*,?\s*)+)"""
)
_GIT_ALIAS_KEY_RE = re.compile(r"(?i)^alias(?:\.|$)")
_GIT_INCLUDE_KEY_RE = re.compile(r"(?i)^include(?:if\..+)?\.path$")
_GIT_CONFIG_VALUE_FLAGS = frozenset({"-f", "--file", "--blob", "--type", "--default", "--comment", "--value"})
_GIT_CONFIG_WRITE_CMDS = frozenset(
    {"tee", "cp", "mv", "install", "dd", "sponge", "set-content", "add-content", "out-file"}
)
_GIT_CONFIG_ENV_ASSIGN_RE = re.compile(r"(?i)\b(GIT_CONFIG[A-Z0-9_]*)\s*=")
_GIT_ALIAS_SECTION_RE = re.compile(r"(?i)\[alias\]")
_SHELL_HEREDOC_OR_STRING_OPS = frozenset({"<<<", "<<"})
_INLINE_INTERP_EVAL_FLAGS = {
    "perl": frozenset({"-e", "-E"}),
    "ruby": frozenset({"-e"}),
    "node": frozenset({"-e", "--eval", "-p", "--print"}),
    "nodejs": frozenset({"-e", "--eval", "-p", "--print"}),
}
_INTERP_SHORT_BOOL_FLAGS = {
    "perl": frozenset("aclnpstTuUvwWX"),
    "ruby": frozenset("acdlnpsSvywW"),
    "node": frozenset(),
    "nodejs": frozenset(),
}
_INTERP_SHORT_VALUE_FLAGS = {
    "perl": frozenset("CdDFIiMmx"),
    "ruby": frozenset("CEFIKrx"),
    "node": frozenset("r"),
    "nodejs": frozenset("r"),
}
_INTERP_OPTIONAL_OCTAL_FLAGS = {
    "perl": frozenset("0l"),
    "ruby": frozenset("0"),
    "node": frozenset(),
    "nodejs": frozenset(),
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


def _parse_git_subcommand(args: list[str]) -> str | None:
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            return args[i + 1] if i + 1 < len(args) else None
        if arg in _GIT_VALUE_FLAGS:
            i += 2
            continue
        if arg.startswith("-C") and arg != "-C" and not arg.startswith("--"):
            i += 1
            continue
        if any(arg.startswith(f"{flag}=") for flag in _GIT_VALUE_FLAGS if flag.startswith("--")):
            i += 1
            continue
        if arg.startswith("-"):
            i += 1
            continue
        return arg.rstrip(";").strip("\"'")
    return None


def _command_basename(token: str) -> str:
    return token.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe").removesuffix(".cmd")


def _skip_leading_shell_redirections(tokens: list[str]) -> list[str]:
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if re.fullmatch(r"[0-9]+", tok) and i + 1 < n and _SHELL_REDIR_TOKEN_RE.match(tokens[i + 1]):
            i += 1
            tok = tokens[i]
        if tok in _SHELL_REDIR_OP_ONLY or re.fullmatch(
            r"(?:[0-9]+|&)?(?:>>?|<<<?|<>|>&|<&|&>>?|>\|)", tok
        ):
            i += 2 if i + 1 < n else 1
            continue
        if _SHELL_REDIR_TOKEN_RE.match(tok):
            i += 1
            continue
        break
    return tokens[i:]


def _git_subcommand_from_tokens(tokens: list[str]) -> str | None:
    if not tokens or _command_basename(tokens[0]) != "git":
        return None
    parsed = _parse_git_subcommand(tokens[1:])
    return parsed if parsed is not None else ""


def _xargs_command_tokens(tokens: list[str]) -> list[str]:
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            return tokens[i + 1 :]
        if tok in _XARGS_OPTIONAL_VALUE_FLAGS:
            i += 1
            continue
        if tok in _XARGS_VALUE_FLAGS:
            i += 2
            continue
        attached = False
        for flag in (*_XARGS_VALUE_FLAGS, *_XARGS_OPTIONAL_VALUE_FLAGS):
            if flag.startswith("--") and tok.startswith(f"{flag}="):
                attached = True
                break
            if not flag.startswith("--") and tok.startswith(flag) and tok != flag:
                attached = True
                break
        if attached or (tok.startswith("-") and tok != "-"):
            i += 1
            continue
        return tokens[i:]
    return []


def _python_inline_payload(tokens: list[str]) -> str | None:
    if not tokens:
        return None
    base = _command_basename(tokens[0])
    if not (_PYTHON_BIN_RE.match(base) or base == "py"):
        return None
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-c", "-"):
            return tokens[i + 1] if i + 1 < len(tokens) else ""
        if tok.startswith("-c") and tok != "-c" and not tok.startswith("--"):
            return tok[2:]
        if tok in _PY_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        break
    return None


def _clean_python_git_arg(token: str) -> str:
    return token.strip().strip("\"'").rstrip(")];,}\"'")


def _fold_python_string_concats(payload: str) -> str:
    try:
        tree = ast.parse(payload)
    except SyntaxError:
        folded = payload
        pattern = re.compile(
            r"""(?P<q1>['\"])(?P<a>[^'\"]*)(?P=q1)\s*\+\s*(?P<q2>['\"])(?P<b>[^'\"]*)(?P=q2)"""
        )
        for _ in range(8):
            nxt = pattern.sub(lambda m: f"'{m.group('a')}{m.group('b')}'", folded)
            if nxt == folded:
                break
            folded = nxt
        return folded

    class _Fold(ast.NodeTransformer):
        def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
            self.generic_visit(node)
            if (
                isinstance(node.op, ast.Add)
                and isinstance(node.left, ast.Constant)
                and isinstance(node.right, ast.Constant)
                and isinstance(node.left.value, str)
                and isinstance(node.right.value, str)
            ):
                return ast.Constant(node.left.value + node.right.value)
            return node

    try:
        return ast.unparse(_Fold().visit(tree))
    except Exception:
        return payload


def _git_subcommands_from_python_payload(payload: str) -> list[str]:
    folded = _fold_python_string_concats(payload)
    if folded != payload:
        found = _git_subcommands_from_python_payload_raw(folded)
        if found:
            return found
    return _git_subcommands_from_python_payload_raw(payload)


def _git_argvs_from_python_payload_raw(payload: str) -> list[list[str]]:
    found: list[list[str]] = []
    for match in _PY_GIT_SHELL_RE.finditer(payload):
        git_at = match.start() + match.group(0).lower().rfind("git")
        prev = payload[git_at - 1] if git_at > 0 else ""
        after = payload[match.end() :].lstrip()
        if after[:1] in "\"'" or (prev in "\"'" and after[:1] in "\"',"):
            continue
        rest = payload[match.end() :]
        args = [_clean_python_git_arg(tok) for tok in _safe_shlex_split(rest)]
        cleaned: list[str] = []
        for arg in args:
            if not arg or arg in {")", ";", ",", "]", "}"}:
                break
            cleaned.append(arg)
        found.append(cleaned)
    for match in _PY_GIT_ARGV_RE.finditer(payload):
        found.append(_PY_QUOTED_ARG_RE.findall(match.group("rest")))
    for match in _PY_GIT_CALL_RE.finditer(payload):
        found.append(_PY_QUOTED_ARG_RE.findall(match.group("rest")))
    return found


def _git_subcommands_from_python_payload_raw(payload: str) -> list[str]:
    found: list[str] = []
    for args in _git_argvs_from_python_payload_raw(payload):
        parsed = _parse_git_subcommand(args)
        found.append(parsed if parsed is not None else "")
    return found


def _python_payload_configures_git_alias(payload: str) -> bool:
    folded = _fold_python_string_concats(payload)
    for text in (payload, folded):
        if _payload_configures_git_alias(text):
            return True
        if any(_git_args_configure_alias(args) for args in _git_argvs_from_python_payload_raw(text)):
            return True
    return False


def _skip_setsid_or_cmd(tokens: list[str]) -> list[str]:
    if not tokens:
        return tokens
    base = _command_basename(tokens[0])
    if base == "setsid":
        i = 1
        while i < len(tokens):
            tok = tokens[i]
            if tok == "--":
                return tokens[i + 1 :]
            if tok in _SETSID_VALUE_FLAGS:
                i += 2
                continue
            if tok.startswith("-") and tok != "-":
                i += 1
                continue
            return tokens[i:]
        return []
    if base in {"cmd", "cmd.exe"}:
        i = 1
        while i < len(tokens) and tokens[i].startswith("/"):
            flag = tokens[i].lower()
            i += 1
            if flag in {"/c", "/k"}:
                payload = tokens[i:]
                if len(payload) == 1 and any(ch.isspace() for ch in payload[0]):
                    return _safe_shlex_split(payload[0])
                return payload
        rest = tokens[i:]
        if len(rest) == 1 and any(ch.isspace() for ch in rest[0]):
            return _safe_shlex_split(rest[0])
        return rest
    if base == "flock":
        i = 1
        saw_lock = False
        while i < len(tokens):
            tok = tokens[i]
            if tok == "--":
                i += 1
                break
            if tok in {"-c", "--command"}:
                payload = tokens[i + 1] if i + 1 < len(tokens) else ""
                return ["bash", "-c", payload]
            if tok.startswith("--command="):
                return ["bash", "-c", tok.split("=", 1)[1]]
            if tok.startswith("-c") and tok != "-c" and not tok.startswith("--"):
                return ["bash", "-c", tok[2:]]
            if tok in _FLOCK_VALUE_FLAGS:
                i += 2
                continue
            if tok.startswith("-") and tok != "-":
                i += 1
                continue
            if not saw_lock:
                saw_lock = True
                i += 1
                continue
            return tokens[i:]
        return tokens[i:]
    return tokens


def _unwrap_workflow_launchers(tokens: list[str]) -> list[str]:
    rem = _skip_leading_shell_redirections(tokens)
    unwrapped = _unwrap_command_wrappers(rem, allow_command_query=True)
    if unwrapped is None:
        return []
    rem = _skip_leading_shell_redirections(unwrapped)
    for _ in range(8):
        nxt = _skip_setsid_or_cmd(rem)
        if nxt == rem:
            break
        rem = _skip_leading_shell_redirections(nxt)
        unwrapped = _unwrap_command_wrappers(rem, allow_command_query=True)
        if unwrapped is None:
            return []
        rem = _skip_leading_shell_redirections(unwrapped)
        if not rem:
            return []
    return rem


def _pwsh_command_flag(tok: str) -> bool:
    lowered = tok.lower()
    if lowered in {"-c", "/c", "-command", "/command"}:
        return True
    if lowered.startswith(("-", "/")) and not lowered.startswith("--"):
        name = lowered[1:]
        return len(name) >= 2 and "command".startswith(name)
    return False


def _pwsh_value_flag(tok: str) -> bool:
    lowered = tok.lower()
    if lowered in _PWSH_VALUE_FLAGS:
        return True
    return any(lowered.startswith(f"{flag}:") or lowered.startswith(f"{flag}=") for flag in _PWSH_VALUE_FLAGS)


def _pwsh_encoded_flag(tok: str) -> bool:
    lowered = tok.lower()
    if not lowered.startswith(("-", "/")) or lowered.startswith("--"):
        return False
    name = lowered[1:].split(":", 1)[0].split("=", 1)[0]
    return len(name) >= 3 and "encodedcommand".startswith(name)


def _decode_pwsh_encoded_command(payload: str) -> str | None:
    try:
        raw = base64.b64decode(payload, validate=False)
        return raw.decode("utf-16le")
    except (ValueError, UnicodeDecodeError):
        return None


def _pwsh_encoded_payload(tok: str, next_tok: str) -> str | None:
    if ":" in tok or "=" in tok:
        attached = tok.split(":", 1)[1] if ":" in tok else tok.split("=", 1)[1]
        decoded = _decode_pwsh_encoded_command(attached)
        return decoded if decoded is not None else ""
    decoded = _decode_pwsh_encoded_command(next_tok)
    return decoded if decoded is not None else ""


def _shell_inline_payload(tokens: list[str]) -> str | None:
    if not tokens:
        return None
    base = _command_basename(tokens[0])
    if base not in _POSIX_SHELLS and base not in _PWSH_SHELLS:
        return None
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if base in _PWSH_SHELLS:
            if _pwsh_encoded_flag(tok):
                next_tok = tokens[i + 1] if i + 1 < len(tokens) else ""
                return _pwsh_encoded_payload(tok, next_tok)
            if _pwsh_command_flag(tok):
                return tokens[i + 1] if i + 1 < len(tokens) else ""
            if _pwsh_value_flag(tok) and ":" not in tok and "=" not in tok:
                i += 2
                continue
            if tok.startswith(("-", "/")):
                i += 1
                continue
            break
        if tok == "--command" or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]):
            return tokens[i + 1] if i + 1 < len(tokens) else ""
        if tok in _POSIX_SHELL_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith(("-", "+")):
            i += 1
            continue
        break
    return None


def _interp_eval_letters(base: str) -> frozenset[str]:
    flags = _INLINE_INTERP_EVAL_FLAGS.get(base, frozenset())
    return frozenset(flag[1] for flag in flags if len(flag) == 2 and flag.startswith("-") and not flag.startswith("--"))


def _interp_short_flag_letters(base: str) -> frozenset[str]:
    return (
        _interp_eval_letters(base)
        | _INTERP_SHORT_BOOL_FLAGS.get(base, frozenset())
        | _INTERP_SHORT_VALUE_FLAGS.get(base, frozenset())
        | _INTERP_OPTIONAL_OCTAL_FLAGS.get(base, frozenset())
    )


def _clustered_interp_eval_payload(base: str, tok: str, next_tok: str) -> str | None:
    if not tok.startswith("-") or tok.startswith("--") or tok == "-":
        return None
    cluster = tok[1:]
    eval_letters = _interp_eval_letters(base)
    bool_letters = _INTERP_SHORT_BOOL_FLAGS.get(base, frozenset())
    value_letters = _INTERP_SHORT_VALUE_FLAGS.get(base, frozenset())
    octal_letters = _INTERP_OPTIONAL_OCTAL_FLAGS.get(base, frozenset())
    saw_eval = False
    i = 0
    while i < len(cluster):
        ch = cluster[i]
        rest = cluster[i + 1 :]
        if ch in octal_letters:
            i += 1
            while i < len(cluster) and cluster[i] in "01234567":
                i += 1
            continue
        if ch in value_letters:
            return next_tok if saw_eval else None
        if ch in eval_letters:
            saw_eval = True
            if not rest:
                return next_tok
            if all(letter in eval_letters or letter in bool_letters for letter in rest):
                i += 1
                continue
            return rest
        if ch in bool_letters:
            i += 1
            continue
        return next_tok if saw_eval else None
    return next_tok if saw_eval else None


def _inline_interp_payload(tokens: list[str]) -> str | None:
    if not tokens:
        return None
    base = _command_basename(tokens[0])
    flags = _INLINE_INTERP_EVAL_FLAGS.get(base)
    if flags is not None:
        i = 1
        while i < len(tokens):
            tok = tokens[i]
            if tok in flags:
                return tokens[i + 1] if i + 1 < len(tokens) else ""
            clustered = _clustered_interp_eval_payload(
                base, tok, tokens[i + 1] if i + 1 < len(tokens) else ""
            )
            if clustered is not None:
                return clustered
            for flag in flags:
                if flag.startswith("--") and tok.startswith(f"{flag}="):
                    return tok.split("=", 1)[1]
                if not flag.startswith("--") and tok.startswith(flag) and tok != flag:
                    attached = tok[len(flag) :]
                    if attached and all(ch in _interp_short_flag_letters(base) for ch in attached):
                        continue
                    return attached
            if tok.startswith("-"):
                i += 1
                continue
            break
        return None
    if base in {"awk", "gawk", "mawk", "nawk"}:
        i = 1
        while i < len(tokens):
            tok = tokens[i]
            if tok in {"-f", "--file"}:
                return None
            if tok in _AWK_VALUE_FLAGS:
                i += 2
                continue
            if any(tok.startswith(f"{flag}=") for flag in _AWK_VALUE_FLAGS if flag.startswith("--")):
                i += 1
                continue
            if tok.startswith(("-v", "-F")) and tok not in {"-v", "-F"}:
                i += 1
                continue
            if tok.startswith("-"):
                i += 1
                continue
            return tok
    return None


def _git_config_key_has_expansion(key: str) -> bool:
    return any(marker in key for marker in ("$", "`"))


def _git_config_key_is_restricted(key: str) -> bool:
    cleaned = key.strip().strip("\"'")
    if not cleaned:
        return True
    if _git_config_key_has_expansion(cleaned):
        return True
    if _GIT_ALIAS_KEY_RE.match(cleaned) or _GIT_INCLUDE_KEY_RE.match(cleaned):
        return True
    return cleaned.lower() not in _ALLOWED_GIT_CONFIG_KEYS


def _skip_git_config_flag(args: list[str], i: int) -> int | None:
    arg = args[i]
    if arg in _GIT_CONFIG_VALUE_FLAGS:
        return i + 2 if i + 1 < len(args) else i + 1
    if any(arg.startswith(f"{flag}=") for flag in _GIT_CONFIG_VALUE_FLAGS if flag.startswith("--")):
        return i + 1
    if arg.startswith("-f") and arg != "-f" and not arg.startswith("--"):
        return i + 1
    if arg.startswith("-"):
        return i + 1
    return None


def _git_args_configure_alias(args: list[str]) -> bool:
    i = 0
    saw_config = False
    while i < len(args):
        arg = args[i]
        if arg in {"-c", "--config-env"} and i + 1 < len(args):
            if _git_config_key_is_restricted(args[i + 1].split("=", 1)[0]):
                return True
            i += 2
            continue
        if arg.startswith("-c") and arg != "-c" and not arg.startswith("--"):
            attached = arg[2:]
            if _git_config_key_is_restricted(attached.split("=", 1)[0]) or "alias." in arg.lower():
                return True
            i += 1
            continue
        if arg.startswith("--config-env="):
            if _git_config_key_is_restricted(arg.split("=", 1)[1].split("=", 1)[0]):
                return True
            i += 1
            continue
        if arg == "--":
            i += 1
            continue
        if arg in _GIT_VALUE_FLAGS:
            i += 2
            continue
        if arg.startswith("-C") and arg != "-C" and not arg.startswith("--"):
            i += 1
            continue
        if any(arg.startswith(f"{flag}=") for flag in _GIT_VALUE_FLAGS if flag.startswith("--")):
            i += 1
            continue
        if arg.startswith("-"):
            i += 1
            continue
        if arg == "config":
            saw_config = True
            i += 1
        break
    if not saw_config:
        return False
    write_mode = False
    while i < len(args):
        if args[i] in _GIT_CONFIG_WRITE_FLAGS:
            write_mode = True
        if args[i] in _GIT_CONFIG_READ_FLAGS:
            return False
        skipped = _skip_git_config_flag(args, i)
        if skipped is not None:
            i = skipped
            continue
        if args[i] == "--":
            i += 1
            continue
        key = args[i].split("=", 1)[0]
        if key in _GIT_CONFIG_READ_SUBCOMMANDS:
            return False
        if key in _GIT_CONFIG_WRITE_SUBCOMMANDS:
            write_mode = True
            i += 1
            continue
        if key in _GIT_CONFIG_SUBCOMMANDS:
            i += 1
            continue
        write = write_mode or i + 1 < len(args) or "=" in args[i] or key.startswith("!")
        if key.startswith("!"):
            return True
        if not write:
            return _git_config_key_has_expansion(key) or bool(_GIT_ALIAS_KEY_RE.match(key) or _GIT_INCLUDE_KEY_RE.match(key))
        return _git_config_key_is_restricted(key)
    return write_mode


def _payload_configures_git_alias(payload: str) -> bool:
    lowered = payload.lower()
    if "git" not in lowered:
        return False
    if "alias." in lowered and ("config" in lowered or "-c" in lowered):
        return True
    return "config" in lowered and any(
        marker in lowered for marker in ("diff.external", "include.path", "includeif.", "$", "`")
    )


def _normalize_git_path(token: str) -> str:
    return token.strip().strip("\"'").replace("\\", "/").rstrip("/")


def _is_git_config_path(token: str) -> bool:
    path = _normalize_git_path(token).lower()
    if not path:
        return False
    if path in {
        ".git/config",
        ".git/config.worktree",
        ".gitconfig",
        "/etc/gitconfig",
        ".config/git/config",
        ".config/git/config.worktree",
    }:
        return True
    if path.endswith(
        (
            "/.git/config",
            "/.git/config.worktree",
            "/etc/gitconfig",
            "/.config/git/config",
            "/.config/git/config.worktree",
            ".config/git/config",
            ".config/git/config.worktree",
        )
    ):
        return True
    return path.rsplit("/", 1)[-1] == ".gitconfig"


def _stage_tokens(stage: str) -> list[str]:
    return _safe_shlex_split(stage.lstrip("({ ").rstrip(")} "))


def _redirection_targets(tokens: list[str]) -> list[str]:
    targets: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _SHELL_REDIR_OP_ONLY or re.fullmatch(r"(?:[0-9]+|&)?(?:>>?|<<<?|<>|>&|<&|&>>?|>\|)", tok):
            if i + 1 < len(tokens):
                targets.append(tokens[i + 1])
                i += 2
                continue
        match = _SHELL_REDIR_TOKEN_RE.match(tok)
        if match and match.end() < len(tok) and tok[match.end() :] not in {"", "&"}:
            targets.append(tok[match.end() :])
        i += 1
    return targets


def _stage_writes_git_config(stage: str) -> bool:
    tokens = _stage_tokens(stage)
    if any(_is_git_config_path(target) for target in _redirection_targets(tokens)):
        return True
    rem = _unwrap_workflow_launchers(tokens)
    if not rem:
        return False
    base = _command_basename(rem[0])
    if base in _GIT_CONFIG_WRITE_CMDS and any(_is_git_config_path(tok) for tok in rem[1:]):
        return True
    if base == "dd" and any(tok.lower().startswith("of=") and _is_git_config_path(tok.split("=", 1)[1]) for tok in rem[1:]):
        return True
    payload = _python_inline_payload(rem)
    if payload is None:
        payload = _inline_interp_payload(rem)
    if payload is not None:
        normalized = payload.replace("\\", "/").lower()
        if ".git/config" in normalized or ".gitconfig" in normalized or ".config/git/config" in normalized:
            return True
    if _GIT_ALIAS_SECTION_RE.search(stage):
        targets = _redirection_targets(tokens)
        if any(_is_git_config_path(target) for target in targets):
            return True
        if base in _GIT_CONFIG_WRITE_CMDS and any(_is_git_config_path(tok) for tok in rem[1:]):
            return True
        if payload is not None:
            normalized = payload.replace("\\", "/").lower()
            if ".git/config" in normalized or ".gitconfig" in normalized or ".config/git/config" in normalized:
                return True
    return False


def _inner_stage_payloads(stage: str) -> list[str]:
    tokens = _unwrap_workflow_launchers(_stage_tokens(stage))
    if not tokens:
        return []
    payloads: list[str] = []
    base = _command_basename(tokens[0])
    if base == "trap":
        j = 1
        while j < len(tokens) and tokens[j] in {"-p", "-l", "--"}:
            if tokens[j] in {"-p", "-l"}:
                return []
            j += 1
        if j < len(tokens) and tokens[j] != "-":
            payloads.append(tokens[j])
    elif base == "eval" and len(tokens) > 1:
        payloads.append(" ".join(tokens[1:]))
    elif base == "xargs":
        cmd = _xargs_command_tokens(tokens)
        if cmd:
            payloads.append(" ".join(cmd))
    elif base == "find":
        i = 1
        while i < len(tokens):
            if tokens[i] in _FIND_EXEC_FLAGS:
                j = i + 1
                exec_tokens: list[str] = []
                while j < len(tokens) and tokens[j] not in _FIND_EXEC_TERMINATORS:
                    exec_tokens.append(tokens[j])
                    j += 1
                if exec_tokens:
                    payloads.append(" ".join(exec_tokens))
                i = j
                continue
            i += 1
    shell_payload = _shell_inline_payload(tokens)
    if shell_payload is not None:
        payloads.append(shell_payload)
    stdin_script = _shell_stdin_script(tokens)
    if stdin_script is not None:
        payloads.append(stdin_script)
    interp = _python_inline_payload(tokens)
    if interp is None:
        interp = _inline_interp_payload(tokens)
    if interp is not None:
        payloads.append(interp)
    return payloads


def _stage_writes_git_config_deep(stage: str, *, depth: int = 0) -> bool:
    if depth > _MAX_SHELL_DEPTH + 2:
        return bool(_GIT_ALIAS_SECTION_RE.search(stage) or ".git" in stage.lower())
    if _stage_writes_git_config(stage):
        return True
    for payload in _inner_stage_payloads(stage):
        if _stage_writes_git_config(payload) or _stage_writes_git_config_deep(payload, depth=depth + 1):
            return True
        masked, extracted = _extract_and_mask_substitutions(payload, depth)
        for sub in extracted:
            if _stage_writes_git_config_deep(sub, depth=depth + 1):
                return True
        for cmd in _split_shell_commands(masked):
            for inner in _split_pipe_stages(cmd):
                if inner != payload and _stage_writes_git_config_deep(inner, depth=depth + 1):
                    return True
    return False


def _check_stage_git_config_env(stage: str) -> str | None:
    match = _GIT_CONFIG_ENV_ASSIGN_RE.search(stage)
    if match:
        return f"disallowed env override '{match.group(1)}'"
    tokens = _stage_tokens(stage)
    rem = _skip_leading_shell_redirections(tokens)
    unwrapped = _unwrap_command_wrappers(rem, allow_command_query=True)
    if unwrapped:
        rem = unwrapped
    if rem and _command_basename(rem[0]) in _VAR_DECL_CMDS:
        for arg in rem[1:]:
            if arg.startswith("-"):
                continue
            name = arg.split("=", 1)[0].rstrip("+")
            if name.upper().startswith(_GIT_CONFIG_ENV_PREFIX):
                return f"disallowed env override '{name}'"
    for pwsh_match in _PWSH_ENV_ASSIGN_RE.finditer(stage):
        name = pwsh_match.group(1)
        if name.upper().startswith(_GIT_CONFIG_ENV_PREFIX):
            return f"disallowed env override '{name}'"
    return None


def _shell_stdin_script(tokens: list[str]) -> str | None:
    if not tokens:
        return None
    base = _command_basename(tokens[0])
    if base not in _POSIX_SHELLS:
        return None
    if _shell_inline_payload(tokens) is not None:
        return None
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "<<<" and i + 1 < len(tokens):
            return tokens[i + 1]
        if tok.startswith("<<<") and tok != "<<<":
            return tok[3:]
        i += 1
    return None


def _shell_has_stdin_flag(tokens: list[str]) -> bool:
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            return False
        if tok in _POSIX_SHELL_VALUE_FLAGS:
            i += 2
            continue
        if tok == "-s" or (
            tok.startswith("-") and not tok.startswith("--") and "s" in tok[1:] and "c" not in tok[1:]
        ):
            return True
        if tok.startswith(("-", "+")):
            i += 1
            continue
        break
    return False


def _stage_is_stdin_shell(stage: str) -> bool:
    tokens = _unwrap_workflow_launchers(_stage_tokens(stage))
    if not tokens:
        return False
    base = _command_basename(tokens[0])
    if base not in _POSIX_SHELLS:
        return False
    if _shell_inline_payload(tokens) is not None:
        return False
    if _shell_has_stdin_flag(tokens):
        return True
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in _SHELL_HEREDOC_OR_STRING_OPS or tok.startswith(("<<<", "<<")):
            return True
        if tok in _POSIX_SHELL_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith(("-", "+")):
            i += 1
            continue
        return False
    return True


def _producer_git_subcommands(stage: str, *, depth: int) -> list[str]:
    found = _stage_git_subcommands(stage, depth=depth)
    tokens = _stage_tokens(stage)
    rem = _unwrap_workflow_launchers(tokens)
    if rem and _command_basename(rem[0]) in {"echo", "printf", "yes"}:
        payload = " ".join(arg.replace("\\n", " ").replace("\n", " ") for arg in rem[1:])
        if payload:
            found.extend(_git_subcommands_from_script(payload, depth=depth + 1))
    for i, tok in enumerate(tokens):
        if _command_basename(tok) == "git":
            parsed = _parse_git_subcommand(tokens[i + 1 :])
            found.append(parsed if parsed is not None else "")
            if _git_args_configure_alias(tokens[i + 1 :]):
                found.append("config-alias")
    return found


def _static_producer_args(stage: str) -> list[str]:
    tokens = _stage_tokens(stage)
    rem = _unwrap_workflow_launchers(tokens)
    if rem and _command_basename(rem[0]) in {"echo", "printf", "yes"}:
        args = rem[1:]
        while args and args[0].startswith("-") and args[0] != "--":
            args = args[1:]
        if args and args[0] == "--":
            args = args[1:]
        return [part for arg in args for part in arg.replace("\\n", " ").split()]
    return []


def _stage_xargs_git_tokens(stage: str) -> list[str] | None:
    tokens = _unwrap_workflow_launchers(_stage_tokens(stage))
    if not tokens or _command_basename(tokens[0]) != "xargs":
        return None
    cmd = _xargs_command_tokens(tokens)
    if cmd and _command_basename(cmd[0]) == "git":
        return cmd
    return None


def _pipe_stdin_shell_git_subcommands(stages: list[str], *, depth: int = 0) -> list[str]:
    if len(stages) < 2:
        return []
    found: list[str] = []
    for idx, stage in enumerate(stages[1:], start=1):
        if _stage_is_stdin_shell(stage):
            for producer in stages[:idx]:
                found.extend(_producer_git_subcommands(producer, depth=depth + 1))
        git_tokens = _stage_xargs_git_tokens(stage)
        if git_tokens is None:
            continue
        extra: list[str] = []
        for producer in stages[:idx]:
            extra.extend(_static_producer_args(producer))
        combined = [*git_tokens, *extra]
        parsed = _parse_git_subcommand(combined[1:])
        found.append(parsed if parsed is not None else _GIT_SCAN_LIMIT)
        if _git_args_configure_alias(combined[1:]):
            found.append("config-alias")
    return found


def _git_subcommands_from_script(script: str, *, depth: int) -> list[str]:
    if depth > _MAX_SHELL_DEPTH + 2:
        return [_GIT_SCAN_LIMIT] if re.search(r"(?i)(?:^|[^A-Za-z0-9_.-])git(?:\.exe)?\b", script) else []
    found: list[str] = []
    masked, extracted = _extract_and_mask_substitutions(script, depth)
    for sub in extracted:
        found.extend(_git_subcommands_from_script(sub, depth=depth + 1))
    for cmd in _split_shell_commands(masked):
        stages = _split_pipe_stages(cmd)
        for stage in stages:
            found.extend(_stage_git_subcommands(stage, depth=depth + 1))
        found.extend(_pipe_stdin_shell_git_subcommands(stages, depth=depth + 1))
    return found


def _git_tokens_from_argv(tokens: list[str]) -> list[str]:
    for i, tok in enumerate(tokens):
        if _command_basename(tok) == "git":
            return tokens[i:]
    return []


def _launched_git_subcommands(tokens: list[str], *, depth: int = 0) -> list[str]:
    if depth > _MAX_SHELL_DEPTH + 2:
        return [_GIT_SCAN_LIMIT] if any(_command_basename(tok) == "git" or "git" in tok.lower() for tok in tokens) else []
    if not tokens:
        return []
    rem = _unwrap_workflow_launchers(tokens)
    if not rem:
        return []
    if rem[0] == "&":
        return _launched_git_subcommands(rem[1:], depth=depth + 1)
    base = _command_basename(rem[0])
    if base == "coproc":
        rest = rem[1:]
        if rest and rest[0] == "{":
            rest = rest[1:]
        elif len(rest) > 1 and rest[1] == "{":
            rest = rest[2:]
        return _launched_git_subcommands(rest, depth=depth + 1)
    if base == "trap":
        j = 1
        while j < len(rem) and rem[j] in {"-p", "-l", "--"}:
            if rem[j] in {"-p", "-l"}:
                return []
            j += 1
        if j < len(rem) and rem[j] != "-":
            return _git_subcommands_from_script(rem[j], depth=depth + 1)
        return []
    if base == "eval" and len(rem) > 1:
        return _git_subcommands_from_script(" ".join(rem[1:]), depth=depth + 1)
    stdin_script = _shell_stdin_script(rem)
    if stdin_script is not None:
        return _git_subcommands_from_script(stdin_script, depth=depth + 1)
    direct = _git_subcommand_from_tokens(rem)
    if direct is not None:
        found = [direct]
        if _git_args_configure_alias(rem[1:]):
            found.append("config-alias")
        return found
    if base == "xargs":
        launched = _launched_git_subcommands(_xargs_command_tokens(rem), depth=depth + 1)
        if launched == [""]:
            return [_GIT_SCAN_LIMIT]
        return launched
    if base == "find":
        found = []
        i = 1
        while i < len(rem):
            if rem[i] in _FIND_EXEC_FLAGS:
                j = i + 1
                exec_tokens: list[str] = []
                while j < len(rem) and rem[j] not in _FIND_EXEC_TERMINATORS:
                    exec_tokens.append(rem[j])
                    j += 1
                found.extend(_launched_git_subcommands(exec_tokens, depth=depth + 1))
                i = j
                continue
            i += 1
        return found
    shell_payload = _shell_inline_payload(rem)
    if shell_payload is not None:
        return _git_subcommands_from_script(shell_payload, depth=depth + 1)
    payload = _python_inline_payload(rem)
    if payload is None:
        payload = _inline_interp_payload(rem)
    if payload is not None:
        found = _git_subcommands_from_python_payload(payload)
        if _python_payload_configures_git_alias(payload):
            found.append("config-alias")
        return found
    hidden = _git_tokens_from_argv(rem[1:])
    if hidden:
        return _launched_git_subcommands(hidden, depth=depth + 1)
    return []


def _stage_git_subcommands(stage: str, *, depth: int = 0) -> list[str]:
    tokens = _safe_shlex_split(stage.lstrip("({ ").rstrip(")} "))
    i = 0
    while i < len(tokens) and tokens[i] in (
        "then",
        "do",
        "else",
        "elif",
        "if",
        "while",
        "until",
        "!",
        "{",
        "(",
        "time",
        "-p",
        "&",
    ):
        i += 1
    return _launched_git_subcommands(tokens[i:], depth=depth)


def _git_subcommand_error(subcmd: str) -> str | None:
    if subcmd == "config-alias":
        return "disallowed git alias configuration"
    if subcmd == _GIT_SCAN_LIMIT:
        return "disallowed git invocation with unresolved arguments"
    if not subcmd:
        return None
    if subcmd not in _ALLOWED_WORKFLOW_GIT_SUBCOMMANDS:
        return f"disallowed git subcommand '{subcmd}'"
    return None


def _helper_script_is_syntax_check(tokens: list[str]) -> bool:
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            return False
        if tok in _POSIX_SHELL_VALUE_FLAGS:
            i += 2
            continue
        if tok == "-n" or (tok.startswith("-") and not tok.startswith("--") and "n" in tok[1:] and "c" not in tok[1:]):
            return True
        if tok.startswith(("-", "+")):
            i += 1
            continue
        return False
    return False


def _looks_like_helper_ref(token: str) -> bool:
    if not token or token in {"-", "{}", "{", "}"}:
        return token == "{}"
    if any(marker in token for marker in ("$", "`", "*", "?", "[")):
        return True
    if "/" in token or "\\" in token or token.startswith("."):
        return True
    lowered = token.lower()
    return lowered.endswith(_HELPER_SCRIPT_SUFFIXES) or lowered.endswith(_INTERP_HELPER_SUFFIXES)


def _first_script_operand(tokens: list[str], *, value_flags: frozenset[str], skip_modules: bool = False) -> str | None:
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in {"-c", "-"} or (tok.startswith("-c") and tok != "-c" and not tok.startswith("--")):
            return None
        if skip_modules and (tok == "-m" or (tok.startswith("-m") and len(tok) > 2)):
            return None
        if tok == "--":
            return tokens[i + 1] if i + 1 < len(tokens) else None
        if tok in value_flags:
            i += 2
            continue
        if tok.startswith(("-", "+")):
            i += 1
            continue
        if tok in _SHELL_REDIR_OP_ONLY or _SHELL_REDIR_TOKEN_RE.match(tok):
            return None
        return tok
    return None


def _python_script_operand(tokens: list[str]) -> str | None:
    if not tokens:
        return None
    base = _command_basename(tokens[0])
    if not (_PYTHON_BIN_RE.match(base) or base == "py"):
        return None
    return _first_script_operand(tokens, value_flags=_PY_VALUE_FLAGS, skip_modules=True)


def _interp_script_operand(tokens: list[str]) -> str | None:
    if not tokens:
        return None
    base = _command_basename(tokens[0])
    if base not in _INTERP_FILE_BINS:
        return None
    if _inline_interp_payload(tokens) is not None:
        return None
    return _first_script_operand(tokens, value_flags=frozenset())


def _stage_env_helper_files(stage: str) -> list[str]:
    found: list[str] = []
    for match in _BASH_ENV_ASSIGN_RE.finditer(stage):
        found.append(match.group(1).strip("\"'"))
    tokens = _stage_tokens(stage)
    for tok in tokens:
        if tok.startswith(("BASH_ENV=", "ENV=")):
            found.append(tok.split("=", 1)[1])
    return found


def _find_exec_helper_scripts(tokens: list[str]) -> list[str]:
    starts: list[str] = []
    name: str | None = None
    found: list[str] = []
    i = 1
    saw_expr = False
    while i < len(tokens):
        tok = tokens[i]
        if tok in _FIND_EXEC_FLAGS:
            saw_expr = True
            j = i + 1
            exec_tokens: list[str] = []
            while j < len(tokens) and tokens[j] not in _FIND_EXEC_TERMINATORS:
                exec_tokens.append(tokens[j])
                j += 1
            exec_helpers = _stage_helper_scripts(" ".join(exec_tokens)) if exec_tokens else []
            if "{}" in exec_tokens or any(item == "{}" for item in exec_helpers):
                if name is None or any(marker in name for marker in ("$", "`", "*", "?", "[")):
                    found.append("?")
                else:
                    for start in starts or ["."]:
                        if any(marker in start for marker in ("$", "`", "*", "?", "[")):
                            found.append("?")
                        elif start in {".", "./"}:
                            found.append(name)
                        else:
                            found.append(f"{start.rstrip('/')}/{name}")
            found.extend(item for item in exec_helpers if item != "{}")
            i = j
            continue
        if tok == "-name" and i + 1 < len(tokens):
            saw_expr = True
            name = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("-") or tok in {"(", ")", "!"}:
            saw_expr = True
            i += 1
            continue
        if not saw_expr:
            starts.append(tok)
        i += 1
    return found


def _stage_helper_scripts(stage: str) -> list[str]:
    found: list[str] = []
    found.extend(_stage_env_helper_files(stage))
    tokens = _unwrap_workflow_launchers(_stage_tokens(stage))
    if not tokens:
        return found
    if _command_basename(tokens[0]) == "xargs":
        tokens = _xargs_command_tokens(tokens)
        if not tokens:
            return found
    base = _command_basename(tokens[0])
    if base in _POSIX_SHELLS:
        if (
            _shell_inline_payload(tokens) is not None
            or _helper_script_is_syntax_check(tokens)
            or _shell_has_stdin_flag(tokens)
        ):
            found.extend(_stage_stdin_redirect_files(stage))
            return found
        i = 1
        helper: str | None = None
        while i < len(tokens):
            tok = tokens[i]
            if tok == "--":
                if i + 1 < len(tokens) and not tokens[i + 1].startswith(("<", ">")):
                    helper = tokens[i + 1]
                break
            if tok in _POSIX_SHELL_VALUE_FLAGS:
                i += 2
                continue
            if tok.startswith(("-", "+")):
                i += 1
                continue
            if tok in _SHELL_REDIR_OP_ONLY or _SHELL_REDIR_TOKEN_RE.match(tok):
                break
            helper = tok
            break
        if helper is not None:
            found.append(helper)
        else:
            found.extend(_stage_stdin_redirect_files(stage))
        return found
    if base in {".", "source"} and len(tokens) > 1:
        found.append(tokens[1])
        return found
    py_script = _python_script_operand(tokens)
    if py_script is not None:
        found.append(py_script)
        return found
    interp_script = _interp_script_operand(tokens)
    if interp_script is not None:
        found.append(interp_script)
        return found
    if base == "find":
        found.extend(_find_exec_helper_scripts(tokens))
        return found
    if (
        tokens[0].endswith(_HELPER_SCRIPT_SUFFIXES)
        or base.endswith(_HELPER_SCRIPT_SUFFIXES)
        or tokens[0].endswith(_INTERP_HELPER_SUFFIXES)
        or tokens[0].startswith(("./", "../", ".\\", "..\\"))
    ):
        found.append(tokens[0])
    return found


def _helper_scan_cwd(root: Path, workdir: str | None) -> tuple[Path | None, str | None]:
    if workdir is None or workdir.strip() in {"", "."}:
        return root, None
    if any(marker in workdir for marker in ("$", "`", "*", "?", "[")):
        return None, "disallowed helper script path"
    candidate = Path(workdir)
    resolved = candidate if candidate.is_absolute() else (root / candidate)
    try:
        resolved = resolved.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return None, "disallowed helper script outside repository"
    return resolved, None


def _join_helper_workdir(root: Path, workdir: str | None, target: str) -> tuple[str | None, str | None]:
    if target.strip() in {"", "-"} or any(marker in target for marker in ("$", "`", "*", "?", "[")):
        return None, "disallowed helper script path"
    cwd, cwd_err = _helper_scan_cwd(root, workdir)
    if cwd_err:
        return None, cwd_err
    if cwd is None:
        return None, "disallowed helper script path"
    candidate = Path(target)
    resolved = candidate if candidate.is_absolute() else (cwd / candidate)
    try:
        resolved = resolved.resolve()
        rel = resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return None, "disallowed helper script outside repository"
    text = rel.as_posix()
    return ("." if text == "." else text), None


def _stage_stdin_redirect_files(stage: str) -> list[str]:
    tokens = _stage_tokens(stage)
    found: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in {"<", "0<"}:
            if i + 1 < len(tokens):
                found.append(tokens[i + 1])
            i += 2
            continue
        if tok.startswith("0<") and not tok.startswith("0<<") and tok != "0<":
            found.append(tok[2:])
        elif tok.startswith("<") and not tok.startswith("<<") and tok != "<":
            found.append(tok[1:])
        i += 1
    return found


def _skip_prefixes_before_env(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if _ENV_ASSIGN_RE.match(tok):
            i += 1
            continue
        if tok in _SHELL_PREFIX_WORDS:
            if tok == "command":
                j = i + 1
                while j < len(tokens) and tokens[j] in ("-p", "-v", "-V", "--"):
                    if tokens[j] in ("-v", "-V"):
                        return []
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
            return tokens[i:]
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
        return tokens[i:]
    return []


def _stage_env_chdir(stage: str) -> str | None:
    tokens = _skip_leading_shell_redirections(_stage_tokens(stage))
    for _ in range(8):
        nxt = _skip_setsid_or_cmd(tokens)
        if nxt != tokens:
            tokens = _skip_leading_shell_redirections(nxt)
            continue
        prefixed = _skip_prefixes_before_env(tokens)
        if prefixed != tokens:
            tokens = _skip_leading_shell_redirections(prefixed)
            continue
        break
    if not tokens or _command_basename(tokens[0]) != "env":
        return None
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            return None
        if tok in {"-C", "--chdir"}:
            return tokens[i + 1] if i + 1 < len(tokens) else ""
        if tok.startswith("--chdir="):
            return tok.split("=", 1)[1]
        if tok.startswith("-C") and tok != "-C" and not tok.startswith("--"):
            return tok[2:]
        if tok in _ENV_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-") and tok != "-":
            i += 1
            continue
        if "=" in tok:
            i += 1
            continue
        return None
    return None


def _stage_directory_change(stage: str) -> tuple[str, str | None] | None:
    if stage.lstrip().startswith("("):
        return None
    tokens = _unwrap_workflow_launchers(_stage_tokens(stage))
    if not tokens:
        return None
    base = _command_basename(tokens[0])
    if base not in {"cd", "pushd", "popd"}:
        return None
    if base == "popd":
        return ("popd", None)
    i = 1
    while i < len(tokens) and tokens[i].startswith("-") and tokens[i] != "-":
        if tokens[i] == "--":
            i += 1
            break
        i += 1
    if i >= len(tokens):
        return (base, None)
    return (base, tokens[i])


def _apply_directory_change(
    root: Path,
    workdir: str | None,
    stack: list[str | None],
    stage: str,
) -> tuple[str | None, str | None]:
    change = _stage_directory_change(stage)
    if change is None:
        return workdir, None
    kind, target = change
    if kind == "popd":
        if not stack:
            return "?", None
        return stack.pop(), None
    if target is None or target.strip() in {"", "-"}:
        return "?", None
    if any(marker in target for marker in ("$", "`", "*", "?", "[")):
        return target, None
    new_workdir, err = _join_helper_workdir(root, workdir, target)
    if err:
        return target, None
    cwd, cwd_err = _helper_scan_cwd(root, new_workdir)
    if cwd_err or cwd is None or not cwd.is_dir():
        return workdir, None
    if kind == "pushd":
        stack.append(workdir)
    return new_workdir, None


def _stage_scan_workdir(root: Path | None, workdir: str | None, stage: str) -> tuple[str | None, str | None]:
    if root is None:
        return workdir, None
    chdir = _stage_env_chdir(stage)
    if chdir is None:
        return workdir, None
    return _join_helper_workdir(root, workdir, chdir)


def _ast_const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _ast_argv(node: ast.AST) -> list[str] | None:
    if isinstance(node, (ast.List, ast.Tuple)):
        values: list[str] = []
        for elt in node.elts:
            text = _ast_const_str(elt)
            if text is None:
                return None
            values.append(text)
        return values
    text = _ast_const_str(node)
    if text is None:
        return None
    return _safe_shlex_split(text)


def _git_error_from_argv(argv: list[str]) -> str | None:
    if not argv or _command_basename(argv[0]) != "git":
        return None
    if _git_args_configure_alias(argv[1:]):
        return "disallowed git alias configuration"
    parsed = _parse_git_subcommand(argv[1:])
    return _git_subcommand_error(parsed if parsed is not None else "")


def _scan_python_source_for_disallowed_git(payload: str) -> str | None:
    try:
        tree = ast.parse(payload)
    except SyntaxError:
        return "disallowed git invocation with unresolved arguments"
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        if name not in _PY_LAUNCH_NAMES:
            continue
        candidates: list[ast.AST] = list(node.args)
        for keyword in node.keywords:
            if keyword.arg in {None, "args"}:
                candidates.append(keyword.value)
        for candidate in candidates:
            argv = _ast_argv(candidate)
            if argv is None:
                continue
            err = _git_error_from_argv(argv)
            if err:
                return err
            if argv and _command_basename(argv[0]) != "git":
                nested = _scan_script_for_disallowed_git(" ".join(argv))
                if nested:
                    return nested
    return None


def _scan_interp_source_for_disallowed_git(payload: str) -> str | None:
    for subcmd in _git_subcommands_from_python_payload(payload):
        err = _git_subcommand_error(subcmd)
        if err:
            return err
    if _python_payload_configures_git_alias(payload):
        return "disallowed git alias configuration"
    return _scan_script_for_disallowed_git(payload)


def _is_python_shell(shell_spec: object) -> bool:
    if not isinstance(shell_spec, str) or not shell_spec.strip():
        return False
    base = _shell_base_name(shell_spec)
    return bool(_PYTHON_BIN_RE.match(base) or base == "py")


def _scan_helper_script(
    root: Path,
    script_ref: str,
    seen: set[str],
    *,
    workdir: str | None = None,
) -> str | None:
    if any(marker in script_ref for marker in ("$", "`", "*", "?", "[")):
        return "disallowed helper script path"
    cwd, cwd_err = _helper_scan_cwd(root, workdir)
    if cwd_err:
        return cwd_err
    if cwd is None:
        return "disallowed helper script path"
    candidate = Path(script_ref)
    resolved = candidate if candidate.is_absolute() else (cwd / candidate)
    try:
        resolved = resolved.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return "disallowed helper script outside repository"
    key = resolved.as_posix()
    if key in seen:
        return None
    seen.add(key)
    if not resolved.is_file():
        return None
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError:
        return "disallowed unreadable helper script"
    suffix = resolved.suffix.lower()
    if suffix in {".py", ".pyw"}:
        return _scan_python_source_for_disallowed_git(text)
    if suffix in {".js", ".mjs", ".cjs", ".pl", ".rb"}:
        return _scan_interp_source_for_disallowed_git(text)
    return _scan_script_for_disallowed_git(text, root=root, seen_helpers=seen, workdir=workdir)


def _check_workflow_git_stage(
    stage: str,
    *,
    root: Path | None = None,
    seen_helpers: set[str] | None = None,
    workdir: str | None = None,
) -> str | None:
    env_err = _check_stage_git_config_env(stage)
    if env_err:
        return env_err
    if re.search(r"(?i)\bgit\b(?:\s+\S+)*\s+config\b", stage) and ("$(" in stage or "`" in stage):
        return "disallowed git alias configuration"
    if _stage_writes_git_config_deep(stage):
        return "disallowed git config file write"
    for subcmd in _stage_git_subcommands(stage):
        err = _git_subcommand_error(subcmd)
        if err:
            return err
    if root is not None:
        helpers = seen_helpers if seen_helpers is not None else set()
        helper_refs = _stage_helper_scripts(stage)
        scan_workdir = workdir
        if helper_refs:
            scan_workdir, workdir_err = _stage_scan_workdir(root, workdir, stage)
            if workdir_err:
                return workdir_err
        for script_ref in helper_refs:
            err = _scan_helper_script(root, script_ref, helpers, workdir=scan_workdir)
            if err:
                return err
    return None


def _stage_feeds_stdin_shell(stage: str) -> bool:
    if _stage_is_stdin_shell(stage):
        return True
    tokens = _unwrap_workflow_launchers(_stage_tokens(stage))
    if not tokens or _command_basename(tokens[0]) != "xargs":
        return False
    cmd = _xargs_command_tokens(tokens)
    if not cmd:
        return False
    return _stage_is_stdin_shell(" ".join(shlex.quote(tok) for tok in cmd))


def _producer_named_helper_files(stage: str) -> list[str]:
    tokens = _unwrap_workflow_launchers(_stage_tokens(stage))
    if not tokens:
        return []
    found: list[str] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            found.extend(item for item in tokens[i + 1 :] if _looks_like_helper_ref(item))
            break
        if tok in _SHELL_REDIR_OP_ONLY or _SHELL_REDIR_TOKEN_RE.match(tok):
            break
        if tok.startswith("-") and tok != "-":
            i += 1
            continue
        if _looks_like_helper_ref(tok):
            found.append(tok)
        i += 1
    return found


def _pipe_stdin_cat_files(stages: list[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for idx, stage in enumerate(stages[1:], start=1):
        if not _stage_feeds_stdin_shell(stage):
            continue
        for producer in stages[:idx]:
            found.extend((item, producer) for item in _producer_named_helper_files(producer))
    return found


def _check_workflow_git_pipe(
    stages: list[str],
    *,
    root: Path | None = None,
    seen_helpers: set[str] | None = None,
    workdir: str | None = None,
) -> str | None:
    for subcmd in _pipe_stdin_shell_git_subcommands(stages):
        err = _git_subcommand_error(subcmd)
        if err:
            return err
    if root is not None:
        helpers = seen_helpers if seen_helpers is not None else set()
        cat_files = _pipe_stdin_cat_files(stages)
        for script_ref, producer in cat_files:
            producer_workdir, workdir_err = _stage_scan_workdir(root, workdir, producer)
            if workdir_err:
                return workdir_err
            err = _scan_helper_script(root, script_ref, helpers, workdir=producer_workdir)
            if err:
                return err
        for stage in stages:
            err = _check_workflow_git_stage(stage, root=root, seen_helpers=helpers, workdir=workdir)
            if err:
                return err
    return None


def _scan_script_for_disallowed_git(
    script: str,
    *,
    root: Path | None = None,
    seen_helpers: set[str] | None = None,
    workdir: str | None = None,
) -> str | None:
    pending = [(script, workdir)]
    seen = 0
    helpers = seen_helpers if seen_helpers is not None else set()
    while pending and seen < 32:
        current, current_workdir = pending.pop()
        seen += 1
        cwd = current_workdir
        dir_stack: list[str | None] = []
        paren_cwd_stack: list[tuple[str | None, list[str | None]]] = []
        prev_sep = "\n"
        for cmd, sep, event in _split_shell_commands_for_cwd(current):
            if event == "open":
                paren_cwd_stack.append((cwd, list(dir_stack)))
                prev_sep = "\n"
                continue
            if event == "close":
                if paren_cwd_stack:
                    cwd, restored_stack = paren_cwd_stack.pop()
                    dir_stack[:] = restored_stack
                prev_sep = "\n"
                continue
            masked_cmd, extracted = _extract_and_mask_substitutions(cmd, 0)
            pending.extend((item, cwd) for item in extracted)
            stages = _split_pipe_stages(masked_cmd)
            err = _check_workflow_git_pipe(stages, root=root, seen_helpers=helpers, workdir=cwd)
            if err:
                return err
            for stage in stages:
                err = _check_workflow_git_stage(stage, root=root, seen_helpers=helpers, workdir=cwd)
                if err:
                    return err
                inner_cwd = cwd
                if root is not None:
                    inner_cwd, inner_err = _stage_scan_workdir(root, cwd, stage)
                    if inner_err and (
                        _extract_inline_shell_scripts(stage, True) or _stage_helper_scripts(stage)
                    ):
                        return inner_err
                for inner_script, _, _ in _extract_inline_shell_scripts(stage, True):
                    pending.append((inner_script, inner_cwd))
                for payload in _inner_stage_payloads(stage):
                    pending.append((payload, inner_cwd))
            if root is not None and len(stages) == 1:
                if sep == "&":
                    pass
                elif prev_sep in {"&&", "||"} and _stage_directory_change(stages[0]) is not None:
                    cwd = "?"
                else:
                    cwd, cwd_err = _apply_directory_change(root, cwd, dir_stack, stages[0])
                    if cwd_err:
                        return cwd_err
            prev_sep = sep
    if pending:
        return "disallowed git scan limit exceeded"
    return None


def _scan_script_substitutions_for_git(
    script: str,
    *,
    root: Path,
    workdir: str | None = None,
) -> str | None:
    cwd = workdir
    dir_stack: list[str | None] = []
    paren_cwd_stack: list[tuple[str | None, list[str | None]]] = []
    prev_sep = "\n"
    for cmd, sep, event in _split_shell_commands_for_cwd(script):
        if event == "open":
            paren_cwd_stack.append((cwd, list(dir_stack)))
            prev_sep = "\n"
            continue
        if event == "close":
            if paren_cwd_stack:
                cwd, restored_stack = paren_cwd_stack.pop()
                dir_stack[:] = restored_stack
            prev_sep = "\n"
            continue
        _, extracted = _extract_and_mask_substitutions(cmd, 0)
        for sub_cmd in extracted:
            err = _scan_script_for_disallowed_git(sub_cmd, root=root, workdir=cwd)
            if err:
                return err
            nested = _scan_script_substitutions_for_git(sub_cmd, root=root, workdir=cwd)
            if nested:
                return nested
        stages = _split_pipe_stages(cmd)
        if len(stages) == 1:
            if sep == "&":
                pass
            elif prev_sep in {"&&", "||"} and _stage_directory_change(stages[0]) is not None:
                cwd = "?"
            else:
                cwd, cwd_err = _apply_directory_change(root, cwd, dir_stack, stages[0])
                if cwd_err:
                    return cwd_err
        prev_sep = sep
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
    cmd_base = rem[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe").removesuffix(".cmd")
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
            if tok == "-m" or (tok.startswith("-m") and len(tok) > 2):
                if tok == "-m":
                    mod_name = rem[j + 1] if j + 1 < len(rem) else ""
                    mod_args = rem[j + 2 :]
                else:
                    mod_name = tok[2:]
                    mod_args = rem[j + 1 :]
                if mod_name in ("pytest", "py.test"):
                    return _check_pytest_args(mod_args)
                if mod_name == "pip":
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
            sub_base = sub[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe").removesuffix(".cmd")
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
        if len(sub) >= 2 and sub[0] == "-m" and sub[1] in ("pytest", "py.test"):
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
    cmd_base = rem[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe").removesuffix(".cmd")
    if cmd_base in ("pytest", "py.test") or cmd_base in _VERIFY_SCRIPT_NAMES:
        return True
    if cmd_base == "build_release.py":
        return _has_verify_archive_flag(rem[1:])
    if cmd_base == "npx":
        sub = _unwrap_npx_target(rem)
        if sub:
            sub_base = sub[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe").removesuffix(".cmd")
            return sub_base in ("pytest", "py.test")
        return False
    if cmd_base == "coverage":
        sub = _unwrap_coverage_run(rem)
        if len(sub) >= 2 and sub[0] == "-m" and sub[1] in ("pytest", "py.test"):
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
            if tok == "-m":
                return j + 1 < len(rem) and rem[j + 1] in ("pytest", "py.test")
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
    cmd_base = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    cmd_base = cmd_base.removesuffix(".exe")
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
    root: Path | None = None,
    workdir: str | None = None,
) -> str | None:
    if depth > _MAX_SHELL_DEPTH:
        if enforce_allowlist or outer_verify or _VERIFY_KW_RE.search(script):
            return f"shell nesting depth exceeded on verification step in {rel} ({job_id}#{idx})"
        git_err = _scan_script_for_disallowed_git(script, root=root, workdir=workdir)
        if git_err:
            return f"{git_err} in {rel} ({job_id}#{idx})"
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
    if root is not None:
        subst_err = _scan_script_substitutions_for_git(script, root=root, workdir=workdir)
        if subst_err:
            return f"{subst_err} in {rel} ({job_id}#{idx})"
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
            root=None,
            workdir=workdir,
        )
        if err:
            return err

    pipefail_stack: list[bool] = [False]
    errexit_enabled_stack: list[bool] = [errexit_initial]
    cond_depth_stack: list[int] = [0]
    seen_verify_stack: list[bool] = [False]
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
    cwd_workdir = workdir
    dir_stack: list[str | None] = []
    paren_cwd_stack: list[tuple[str | None, list[str | None]]] = []

    def _flush_pipe(next_sep: str = "\n") -> str | None:
        nonlocal last_negated, last_pwsh_cond_kw, cwd_workdir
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
        git_pipe_err = _check_workflow_git_pipe(stages, root=root, workdir=cwd_workdir)
        if git_pipe_err:
            return f"{git_pipe_err} in {rel} ({job_id}#{idx}): {raw_pipe}"
        for stage in stages:
            git_err = _check_workflow_git_stage(stage, root=root, workdir=cwd_workdir)
            if git_err:
                return f"{git_err} in {rel} ({job_id}#{idx}): {stage}"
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
            inner_workdir = cwd_workdir
            if root is not None:
                inner_workdir, inner_wd_err = _stage_scan_workdir(root, cwd_workdir, stage)
                if inner_wd_err and _extract_inline_shell_scripts(stage, errexit_enabled_stack[-1]):
                    return f"{inner_wd_err} in {rel} ({job_id}#{idx}): {stage}"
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
                    root=root,
                    workdir=inner_workdir,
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
        if not pipefail_stack[-1] and _PIPE_VERIFY_RE.search(pipe_check_text):
            return (
                f"verification command piped without pipefail in {rel} ({job_id}#{idx}) "
                "(remove the pipe or add 'set -eo pipefail')"
            )
        if has_verify:
            seen_verify_stack[-1] = True
            scope_has_verify_stack[-1] = True
        scope_all_text[-1].append(raw_pipe.replace("|", " "))
        if root is not None and len(stages) == 1:
            if next_sep == "&":
                pass
            elif prev_sep in {"&&", "||"} and _stage_directory_change(stages[0]) is not None:
                cwd_workdir = "?"
            else:
                cwd_workdir, cwd_err = _apply_directory_change(root, cwd_workdir, dir_stack, stages[0])
                if cwd_err:
                    return f"{cwd_err} in {rel} ({job_id}#{idx}): {stages[0]}"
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
        inner_has_verify = scope_has_verify_stack.pop()
        if len(prev_sep_stack) > 1:
            prev_sep_stack.pop()
        else:
            prev_sep_stack[:] = ["\n"]
        seen_verify_stack[-1] = seen_verify_stack[-1] or inner_seen_verify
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
                scope_has_verify_stack.append(False)
                buf_has_verify_stack.append(False)
                prev_sep_stack.append("\n")
                scope_bufs.append("")
                scope_check_bufs.append("")
                scope_all_text.append([])
                paren_cwd_stack.append((cwd_workdir, list(dir_stack)))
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
                    if paren_cwd_stack:
                        cwd_workdir, restored_stack = paren_cwd_stack.pop()
                        dir_stack[:] = restored_stack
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
            if paren_cwd_stack:
                cwd_workdir, restored_stack = paren_cwd_stack.pop()
                dir_stack[:] = restored_stack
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
    return tokens[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")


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
                has_verify_kw = bool(_VERIFY_KW_RE.search(cleaned))
                step_is_verify = has_verify_kw or _script_has_verify(
                    cleaned, 0, is_pwsh=_is_pwsh_shell(step.shell)
                )
                for env_name in (*doc.env_keys, *job.env_keys, *step.env_keys):
                    if env_name.upper().startswith(_GIT_CONFIG_ENV_PREFIX):
                        return (
                            f"disallowed env override '{env_name}' in {rel} ({job_id}#{step.index})"
                        )
                    if env_name in {"BASH_ENV", "ENV"}:
                        return (
                            f"disallowed helper script path in {rel} ({job_id}#{step.index})"
                        )
                if _is_python_shell(step.shell):
                    py_err = _scan_python_source_for_disallowed_git(cleaned)
                    if py_err is None:
                        py_err = _scan_interp_source_for_disallowed_git(cleaned)
                    if py_err:
                        return f"{py_err} in {rel} ({job_id}#{step.index})"
                if step_is_verify:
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
                    is_pwsh=_is_pwsh_shell(step.shell),
                    root=root,
                    workdir=step.working_directory,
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
