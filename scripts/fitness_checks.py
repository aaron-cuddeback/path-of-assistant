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
from pathlib import Path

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
    r"\b(?:pytest|npm\s+(?:test|run\s+build)|test:mutate|fitness_checks\.py|gen_reference\.py|"
    r"check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b"
)
_PIPE_VERIFY_RE = re.compile(
    r"\b(?:pytest|npm\s+(?:test|run\s+build)|test:mutate|fitness_checks\.py|gen_reference\.py|"
    r"check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b[^|\n]*\|\s*"
    r"(?:tee|head|tail|grep|rg|sed|awk|cat)\b"
)
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
_PYTHON_BIN_RE = re.compile(r"^(?:python(?:3(?:\.\d+)?)?|py)$", re.IGNORECASE)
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


_WIN_PATH_TOKEN_RE = re.compile(
    r'(["\'])((?:[A-Za-z]:\\|\\\\)[^"\']*)\1'
    r"|((?:[A-Za-z]:\\|\\\\)[^\s\"']+)"
)


def _cmd_basename(tok: str) -> str:
    base = tok.replace("\\", "/").rsplit("/", 1)[-1]
    if base.lower().endswith(".exe"):
        return base[:-4]
    return base


def _is_python_bin(tok: str) -> bool:
    return _PYTHON_BIN_RE.match(_cmd_basename(tok)) is not None


def _normalize_windows_path_seps(text: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        return match.group(0).replace("\\", "/")

    return _WIN_PATH_TOKEN_RE.sub(_repl, text)


def _safe_shlex_split(text: str) -> list[str]:
    normalized = _normalize_windows_path_seps(text)
    try:
        return shlex.split(normalized)
    except ValueError:
        return normalized.split()


def _find_matching_paren(text: str, start: int) -> tuple[int, bool]:
    depth = 1
    in_sq = False
    in_dq = False
    escaped = False
    i = start + 1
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


def _find_matching_cmd_subst(text: str, start: int) -> tuple[int, bool]:
    return _find_matching_paren(text, start + 1)


def _extract_and_mask_substitutions(script: str, depth: int = 0) -> tuple[str, list[str], list[str]]:
    masked: list[str] = []
    extracted: list[str] = []
    procsubs: list[str] = []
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
        if not in_sq and script[i : i + 2] == "$(":
            end, closed = _find_matching_cmd_subst(script, i)
            inner = script[i + 2 : end - 1] if closed else script[i + 2 : end]
            if script[i : i + 3] == "$((":
                if depth < _MAX_SHELL_DEPTH:
                    _, nested, nested_proc = _extract_and_mask_substitutions(inner, depth + 1)
                    extracted.extend(nested)
                    procsubs.extend(nested_proc)
            else:
                extracted.append(inner)
            masked.append(" ")
            i = end
            continue
        if not in_sq and script[i : i + 2] in ("<(", ">("):
            end, closed = _find_matching_paren(script, i + 1)
            inner = script[i + 2 : end - 1] if closed else script[i + 2 : end]
            procsubs.append(inner)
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
    return "".join(masked), extracted, procsubs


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


def _unwrap_stage_tokens(stage: str) -> list[str]:
    tokens = _safe_shlex_split(stage.lstrip("({ "))
    i = 0
    env_expansions = 0
    while i < len(tokens):
        tok = tokens[i]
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
        base = _cmd_basename(tok).lower()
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


def _tokens_from_launcher(stage: str) -> list[str]:
    rem = _unwrap_stage_tokens(stage)
    if not rem:
        return rem
    base = _cmd_basename(rem[0]).lower()
    if (
        base in _POSIX_SHELLS
        or base in _PWSH_SHELLS
        or base in {"eval", "source", ".", "hash", "coproc"}
        or _is_python_bin(rem[0])
    ):
        return rem
    for i, tok in enumerate(rem[1:], start=1):
        nested = _cmd_basename(tok).lower()
        if (
            nested in _POSIX_SHELLS
            or nested in _PWSH_SHELLS
            or nested in {"eval", "source", "hash", "coproc"}
            or _is_python_bin(tok)
        ):
            return rem[i:]
    return rem


def _command_is_negated(unquoted_words: list[str]) -> bool:
    saw_bang = False
    i = 0
    while i < len(unquoted_words):
        tok = unquoted_words[i]
        if tok == "!":
            saw_bang = True
            i += 1
            continue
        if tok in _SHELL_PREFIX_WORDS or _ENV_ASSIGN_RE.match(tok):
            i += 1
            continue
        break
    return saw_bang


def _is_brace_group_open(text: str, i: int) -> bool:
    if i >= len(text) or text[i] != "{":
        return False
    prev = text[i - 1] if i > 0 else ""
    nxt = text[i + 1] if i + 1 < len(text) else ""
    if prev not in ("", " ", "\t", "\n", ";", "&", "|", "(", ")", "{", "}"):
        return False
    return nxt in ("", " ", "\t", "\n", ";")


def _is_brace_group_close(text: str, i: int) -> bool:
    if i >= len(text) or text[i] != "}":
        return False
    prev = text[i - 1] if i > 0 else ""
    nxt = text[i + 1] if i + 1 < len(text) else ""
    if prev not in ("", " ", "\t", "\n", ";", "&", "|", "(", ")"):
        return False
    return nxt in ("", " ", "\t", "\n", ";", "&", "|", ")", "}")


def _python_short_cluster_has_c(tok: str) -> bool:
    if not tok.startswith("-") or tok.startswith("--"):
        return False
    for ch in tok[1:]:
        if ch in "WXm":
            return False
        if ch == "c":
            return True
    return False


def _python_c_code(stage: str) -> str | None:
    rem = _tokens_from_launcher(stage)
    if not rem or not _is_python_bin(rem[0]):
        return None
    j = 1
    while j < len(rem):
        tok = rem[j]
        if tok == "-c" and j + 1 < len(rem):
            return rem[j + 1]
        if _python_short_cluster_has_c(tok):
            after_c = tok.split("c", 1)[1]
            if after_c:
                return after_c
            if j + 1 < len(rem):
                return rem[j + 1]
            return ""
        if tok in _PY_VALUE_FLAGS or tok in ("-m",):
            j += 2
            continue
        if tok.startswith(("-W", "-X")) and tok not in _PY_VALUE_FLAGS:
            j += 1
            continue
        if tok.startswith("-"):
            j += 1
            continue
        return None
    return None


def _python_script_file_from_stage(stage: str) -> str | None:
    rem = _tokens_from_launcher(stage)
    if not rem or not _is_python_bin(rem[0]):
        return None
    j = 1
    while j < len(rem):
        tok = rem[j]
        if tok in ("-c", "-m") or _python_short_cluster_has_c(tok):
            return None
        if tok in _PY_VALUE_FLAGS or tok == "-m":
            j += 2
            continue
        if tok.startswith(("-W", "-X")) and tok not in _PY_VALUE_FLAGS:
            j += 1
            continue
        if tok.startswith("-"):
            j += 1
            continue
        if tok.endswith(".py"):
            return tok
        return None
    return None


def _shell_is_python(shell_spec: object) -> bool:
    if not isinstance(shell_spec, str):
        return False
    tokens = _safe_shlex_split(shell_spec)
    return bool(tokens) and _is_python_bin(tokens[0])


def _sourced_path_from_stage(stage: str) -> str | None:
    rem = _tokens_from_launcher(stage)
    if len(rem) >= 2 and rem[0] in ("source", "."):
        return rem[1]
    if rem and rem[0] in ("source", "."):
        return ""
    return None


def _resolve_sourced_script(root: Path, cwd: Path, raw_path: str) -> Path | None:
    if not raw_path or raw_path.startswith("$") or any(ch in raw_path for ch in "*?[]"):
        return None
    raw = Path(raw_path)
    candidate = raw.resolve() if raw.is_absolute() else (cwd / raw_path).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    if candidate.is_file():
        return candidate
    return None


def _hash_rebinds_command(stage: str) -> bool:
    rem = _tokens_from_launcher(stage)
    if not rem or _cmd_basename(rem[0]).lower() != "hash":
        return False
    return "-p" in rem[1:]


def _stage_is_coproc(stage: str) -> bool:
    rem = _tokens_from_launcher(stage)
    return bool(rem) and rem[0] == "coproc"


def _eval_args_are_dynamic(stage: str) -> bool:
    rem = _tokens_from_launcher(stage)
    if not rem or rem[0] != "eval":
        return False
    if len(rem) == 1:
        return True
    return any("$" in arg or "`" in arg for arg in rem[1:])


def _script_has_dynamic_eval(script: str) -> bool:
    for raw_cmd in _split_shell_commands(script):
        if _eval_args_are_dynamic(raw_cmd):
            return True
        if "eval" in raw_cmd and ("$" in raw_cmd or "`" in raw_cmd):
            rem = _tokens_from_launcher(raw_cmd)
            if rem and rem[0] == "eval":
                return True
    return False


def _arg_is_dynamic(arg: str) -> bool:
    return "$" in arg or "`" in arg


def _body_is_unexpanded(arg: str) -> bool:
    stripped = arg.strip()
    if not stripped:
        return True
    if stripped.startswith("$") or stripped.startswith("`"):
        return True
    return "$(" in stripped or "`" in stripped


def _inline_shell_args_are_dynamic(stage: str) -> bool:
    rem = _tokens_from_launcher(stage)
    if not rem:
        return False
    cmd_base = _cmd_basename(rem[0]).lower()
    if cmd_base not in _POSIX_SHELLS and cmd_base not in _PWSH_SHELLS:
        return False
    for inner_script, _errexit in _extract_inline_shell_scripts(stage, True):
        if _body_is_unexpanded(inner_script) or _arg_is_dynamic(inner_script):
            return True
    if ("-c" in rem or "--command" in rem or any(_python_short_cluster_has_c(tok) for tok in rem[1:])) and (
        "$" in stage or "`" in stage
    ):
        return True
    return False


def _inline_shell_body_is_unexpanded(stage: str) -> bool:
    rem = _tokens_from_launcher(stage)
    if not rem:
        return False
    cmd_base = _cmd_basename(rem[0]).lower()
    if cmd_base not in _POSIX_SHELLS and cmd_base not in _PWSH_SHELLS:
        return False
    scripts = _extract_inline_shell_scripts(stage, True)
    if not scripts and ("$" in stage or "`" in stage) and (
        "-c" in rem or "--command" in rem or any(_python_short_cluster_has_c(tok) for tok in rem[1:])
    ):
        return True
    return any(_body_is_unexpanded(inner_script) for inner_script, _errexit in scripts)


def _shell_script_invocation(stage: str) -> tuple[str, bool] | None:
    rem = _tokens_from_launcher(stage)
    if not rem:
        return None
    cmd_base = _cmd_basename(rem[0]).lower()
    if cmd_base not in _POSIX_SHELLS:
        return None
    flag_toks: list[str] = []
    j = 1
    while j < len(rem):
        tok = rem[j]
        if tok == "--":
            j += 1
            break
        if tok in _POSIX_SHELL_VALUE_FLAGS or (
            tok.startswith(("-", "+")) and not tok.startswith("--") and tok[-1] in "oO" and len(tok) > 2
        ):
            flag_toks.extend(rem[j : j + 2])
            j += 2
            continue
        if tok.startswith(("--rcfile=", "--init-file=")):
            flag_toks.append(tok)
            j += 1
            continue
        if tok == "--command" or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]):
            return None
        if tok == "-n" or tok == "--noexec" or (tok.startswith("-") and not tok.startswith("--") and "n" in tok[1:]):
            return None
        if tok.startswith(("-", "+")):
            flag_toks.append(tok)
            j += 1
            continue
        return tok, _posix_flags_enable_errexit(flag_toks)
    if j < len(rem) and not rem[j].startswith(("-", "+")):
        return rem[j], _posix_flags_enable_errexit(flag_toks)
    return None


def _direct_shell_script_path(stage: str) -> str | None:
    rem = _tokens_from_launcher(stage)
    if not rem:
        return None
    tok = rem[0]
    base = _cmd_basename(tok).lower()
    if base in _POSIX_SHELLS or base in _PWSH_SHELLS or _is_python_bin(tok):
        return None
    if tok.endswith(".sh"):
        return tok
    return None


def _stage_is_bare_shell(stage: str) -> bool:
    rem = _tokens_from_launcher(stage)
    if not rem:
        return False
    cmd_base = _cmd_basename(rem[0]).lower()
    if cmd_base not in _POSIX_SHELLS:
        return False
    return _shell_script_invocation(stage) is None and not _extract_inline_shell_scripts(stage, True)


def _cat_file_from_stage(stage: str) -> str | None:
    rem = _tokens_from_launcher(stage)
    if len(rem) >= 2 and _cmd_basename(rem[0]).lower() == "cat":
        return rem[1]
    return None


def _python_file_swallows_verification(body: str) -> bool:
    launches_verify = re.search(
        r"""(?:['"]pytest['"]|-m['",\s]+pytest|python['",\s]+-m['",\s]+pytest)""",
        body,
    )
    if launches_verify is None:
        return False
    return bool(re.search(r"(?:subprocess\.(?:call|run|Popen)|os\.system)\s*\(", body))


def _read_resolved_script(path: Path) -> str:
    return "\n".join(_join_line_continuations(_strip_shell_comments(path.read_text(encoding="utf-8", errors="ignore"))))


def _f11_text_has_verification(root: Path, cwd: Path, script: str, depth: int = 0) -> bool:
    if _VERIFY_KW_RE.search(script):
        return True
    if depth > _MAX_SHELL_DEPTH:
        return False
    for match in re.finditer(r"""['"]([^'"]+\.(?:sh|py))['"]""", script):
        resolved = _resolve_sourced_script(root, cwd, match.group(1))
        if resolved is None:
            continue
        followed = (
            _read_resolved_script(resolved)
            if match.group(1).endswith(".sh")
            else resolved.read_text(encoding="utf-8", errors="ignore")
        )
        if _VERIFY_KW_RE.search(followed) or _f11_text_has_verification(root, cwd, followed, depth + 1):
            return True
    for raw_cmd in _split_shell_commands(script):
        sourced = _sourced_path_from_stage(raw_cmd)
        if sourced is not None:
            resolved = _resolve_sourced_script(root, cwd, sourced)
            if resolved is not None and _f11_text_has_verification(root, cwd, _read_resolved_script(resolved), depth + 1):
                return True
        invocation = _shell_script_invocation(raw_cmd)
        if invocation is not None:
            resolved = _resolve_sourced_script(root, cwd, invocation[0])
            if resolved is not None and _f11_text_has_verification(root, cwd, _read_resolved_script(resolved), depth + 1):
                return True
        direct = _direct_shell_script_path(raw_cmd)
        if direct is not None:
            resolved = _resolve_sourced_script(root, cwd, direct)
            if resolved is not None and _f11_text_has_verification(root, cwd, _read_resolved_script(resolved), depth + 1):
                return True
        py_file = _python_script_file_from_stage(raw_cmd)
        if py_file is not None:
            resolved = _resolve_sourced_script(root, cwd, py_file)
            if resolved is not None:
                py_body = resolved.read_text(encoding="utf-8", errors="ignore")
                if _VERIFY_KW_RE.search(py_body) or _python_file_swallows_verification(py_body):
                    return True
        py_code = _python_c_code(raw_cmd)
        if py_code is not None and _VERIFY_KW_RE.search(py_code):
            return True
        if py_code is not None:
            for match in re.finditer(r"""['"]([^'"]+\.(?:sh|py))['"]""", py_code):
                resolved = _resolve_sourced_script(root, cwd, match.group(1))
                if resolved is None:
                    continue
                followed = (
                    _read_resolved_script(resolved)
                    if match.group(1).endswith(".sh")
                    else resolved.read_text(encoding="utf-8", errors="ignore")
                )
                if _VERIFY_KW_RE.search(followed) or _f11_text_has_verification(root, cwd, followed, depth + 1):
                    return True
        for inner_script, _errexit in _extract_inline_shell_scripts(raw_cmd, True):
            if _f11_text_has_verification(root, cwd, inner_script, depth + 1):
                return True
        rem = _tokens_from_launcher(raw_cmd)
        if rem and rem[0] == "eval" and len(rem) > 1 and _f11_text_has_verification(root, cwd, " ".join(rem[1:]), depth + 1):
            return True
    return False


def _buffer_is_coproc_prefix(buf: str) -> bool:
    rem = _unwrap_stage_tokens(buf)
    return bool(rem) and rem[0] == "coproc"


def _apply_shell_state(script: str, errexit: bool, pipefail: bool) -> tuple[bool, bool, bool]:
    turned_off = False
    for raw_cmd in _split_shell_commands(script):
        unquoted = _blank_quotes(raw_cmd)
        errexit, cmd_off = _update_errexit_enabled(unquoted, errexit)
        if cmd_off:
            turned_off = True
        pipefail = _update_pipefail(unquoted, pipefail)
    return errexit, pipefail, turned_off


def _extract_pytest_invocations_from_stage(stage: str, depth: int = 0) -> list[list[str]]:
    if depth > _MAX_SHELL_DEPTH:
        return []
    invocations: list[list[str]] = []
    tokens = _safe_shlex_split(stage.lstrip("({ "))
    i = 0
    env_expansions = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _SHELL_PREFIX_WORDS or _ENV_ASSIGN_RE.match(tok):
            i += 1
            continue
        base = _cmd_basename(tok).lower()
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

    if i >= len(tokens):
        return invocations

    cmd = tokens[i]
    cmd_base_lower = _cmd_basename(cmd).lower()
    if cmd_base_lower in _POSIX_SHELLS:
        j = i + 1
        while j < len(tokens):
            tok = tokens[j]
            if tok == "--":
                break
            if tok in _POSIX_SHELL_VALUE_FLAGS or (
                tok.startswith(("-", "+")) and not tok.startswith("--") and tok[-1] in "oO" and len(tok) > 2
            ):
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

    if _cmd_basename(cmd).lower() == "pytest":
        invocations.append(tokens[i + 1 :])
        return invocations

    if _is_python_bin(cmd):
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
    masked, extracted, procsubs = _extract_and_mask_substitutions(logical, depth)
    found: list[list[str]] = []
    for sub_cmd in (*extracted, *procsubs):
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
    watched = sigs & {"ERR", "EXIT", "0"}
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
        if "ERR" in watched and verb in ("true", "/bin/true", "/usr/bin/true", ":"):
            return f"ERR trap forces status 0 via '{verb}': {stage}"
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


def _extract_inline_shell_scripts(stage: str, current_errexit: bool) -> list[tuple[str, bool]]:
    scripts: list[tuple[str, bool]] = []
    rem = _tokens_from_launcher(stage)
    if not rem:
        return scripts
    cmd_base = _cmd_basename(rem[0]).lower()
    if cmd_base in _POSIX_SHELLS:
        flag_toks: list[str] = []
        j = 1
        while j < len(rem):
            tok = rem[j]
            if tok == "--":
                break
            if tok in _POSIX_SHELL_VALUE_FLAGS or (
                tok.startswith(("-", "+")) and not tok.startswith("--") and tok[-1] in "oO" and len(tok) > 2
            ):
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
                    scripts.append((rem[j + 1], _posix_flags_enable_errexit(flag_toks)))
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
                scripts.append((rem[j + 1], True))
                break
            j += 1
    return scripts


def _shell_enables_errexit(shell_spec: object) -> bool:
    if _shell_is_python(shell_spec):
        return False
    if not isinstance(shell_spec, str) or "{0}" not in shell_spec:
        return True
    tokens = _safe_shlex_split(shell_spec)
    if not tokens:
        return True
    cmd_base = _cmd_basename(tokens[0]).lower()
    if cmd_base not in _POSIX_SHELLS:
        return True
    before = tokens[1 : tokens.index("{0}")] if "{0}" in tokens else tokens[1:]
    return _posix_flags_enable_errexit(before)


def _update_cond_depth(unquoted_words: list[str], current: int) -> tuple[int, bool]:
    in_cond = current > 0
    negated = False
    for word in unquoted_words:
        if word in ("if", "elif", "while", "until"):
            current += 1
            in_cond = True
        elif word in ("then", "do"):
            if current > 0:
                current -= 1
            in_cond = False
        elif word == "!":
            negated = True
        elif word in ("else", "{", "(", "time", "command", "builtin", "exec", "nohup"):
            continue
        else:
            break
    return current, in_cond or negated


def _check_f11_script_body(
    script: str,
    rel: str,
    job_id: str,
    idx: int,
    *,
    root: Path,
    cwd: Path,
    depth: int = 0,
    outer_verify: bool = False,
    errexit_initial: bool = True,
) -> str | None:
    if depth > _MAX_SHELL_DEPTH:
        return f"shell nesting exceeded while following verification scripts in {rel} ({job_id}#{idx})"
    is_verify_block = outer_verify or _f11_text_has_verification(root, cwd, script, depth)
    if _script_has_dynamic_eval(script):
        return f"eval of unexpanded arguments on verification step in {rel} ({job_id}#{idx})"
    for raw_cmd in _split_shell_commands(script):
        for inner_script, _errexit in _extract_inline_shell_scripts(raw_cmd, True):
            if "$(" in inner_script or "`" in inner_script:
                return (
                    f"unexpanded nested shell argument on verification step in {rel} ({job_id}#{idx}): "
                    f"{raw_cmd}"
                )
        py_code = _python_c_code(raw_cmd)
        if py_code is not None and ("$" in py_code or "`" in py_code):
            return (
                f"python -c swallows verification exit status in {rel} ({job_id}#{idx}): "
                f"{raw_cmd}"
            )
    if depth == 0:
        for pytest_args in _scan_shell_script_for_pytest(script, 0):
            if not _has_pytest_rs_flag(pytest_args):
                return (
                    f"pytest call missing -rs skip summary in {rel} ({job_id}#{idx}): "
                    f"pytest {' '.join(pytest_args)} "
                    "(add '-rs' or include 's' in '--reportchars=...')"
                )
    masked, extracted, procsubs = _extract_and_mask_substitutions(script, depth)
    for proc_cmd in procsubs:
        if _VERIFY_KW_RE.search(proc_cmd):
            return (
                f"process substitution discards verification exit status in {rel} ({job_id}#{idx}): "
                f"{proc_cmd}"
            )
        for pytest_args in _scan_shell_script_for_pytest(proc_cmd, depth + 1):
            if not _has_pytest_rs_flag(pytest_args):
                return (
                    f"pytest call missing -rs skip summary in {rel} ({job_id}#{idx}): "
                    f"pytest {' '.join(pytest_args)} "
                    "(add '-rs' or include 's' in '--reportchars=...')"
                )
        err = _check_f11_script_body(
            proc_cmd,
            rel,
            job_id,
            idx,
            root=root,
            cwd=cwd,
            depth=depth + 1,
            outer_verify=False,
            errexit_initial=False,
        )
        if err:
            return err
    for sub_cmd in extracted:
        for pytest_args in _scan_shell_script_for_pytest(sub_cmd, depth + 1):
            if not _has_pytest_rs_flag(pytest_args):
                return (
                    f"pytest call missing -rs skip summary in {rel} ({job_id}#{idx}): "
                    f"pytest {' '.join(pytest_args)} "
                    "(add '-rs' or include 's' in '--reportchars=...')"
                )
        err = _check_f11_script_body(
            sub_cmd,
            rel,
            job_id,
            idx,
            root=root,
            cwd=cwd,
            depth=depth + 1,
            outer_verify=False,
            errexit_initial=False,
        )
        if err:
            return err

    pipefail_stack: list[bool] = [False]
    errexit_enabled_stack: list[bool] = [errexit_initial]
    cond_depth_stack: list[int] = [0]
    seen_verify_stack: list[bool] = [False]
    prev_sep_stack: list[str] = ["\n"]
    scope_bufs: list[str] = [""]
    scope_all_text: list[list[str]] = [[]]
    case_stack: list[str] = []
    in_sq = False
    in_dq = False
    escaped = False
    i = 0
    n = len(masked)

    def _flush_pipe(next_sep: str = "\n") -> str | None:
        raw_pipe = scope_bufs[-1].strip()
        scope_bufs[-1] = ""
        prev_sep = prev_sep_stack[-1]
        prev_sep_stack[-1] = next_sep
        if not raw_pipe:
            return None
        unquoted_pipe = _blank_quotes(raw_pipe)
        unquoted_words = unquoted_pipe.split()
        _update_case_stack(unquoted_words, case_stack)
        cond_before = cond_depth_stack[-1]
        new_cond, is_cond_or_neg = _update_cond_depth(unquoted_words, cond_before)
        cond_depth_stack[-1] = new_cond
        starts_neg = _command_is_negated(unquoted_words)
        stages = _split_pipe_stages(raw_pipe)
        has_verify = bool(_VERIFY_KW_RE.search(unquoted_pipe))
        nested_verify = False
        if len(stages) == 1:
            pipefail_stack[-1] = _update_pipefail(unquoted_pipe, pipefail_stack[-1])
            errexit_enabled_stack[-1], turned_off = _update_errexit_enabled(unquoted_pipe, errexit_enabled_stack[-1])
            if is_verify_block and turned_off:
                return (
                    f"errexit disabled ('set +e' / 'set +o errexit') on verification step in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe} (keep errexit enabled so failures stop the job)"
                )
        if len(stages) > 1 and _stage_is_bare_shell(stages[-1]):
            piped = _cat_file_from_stage(stages[0])
            if piped is None:
                return (
                    f"piped shell body is not visible on verification step in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe}"
                )
            resolved_pipe = _resolve_sourced_script(root, cwd, piped)
            if resolved_pipe is None:
                return (
                    f"unresolved shell script file on verification step in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe}"
                )
            pipe_clean = _read_resolved_script(resolved_pipe)
            if _VERIFY_KW_RE.search(pipe_clean) or _f11_text_has_verification(root, cwd, pipe_clean, depth + 1):
                nested_verify = True
            inner_err = _check_f11_script_body(
                pipe_clean,
                rel,
                job_id,
                idx,
                root=root,
                cwd=cwd,
                depth=depth + 1,
                outer_verify=is_verify_block or nested_verify,
                errexit_initial=False,
            )
            if inner_err:
                return inner_err
        for stage in stages:
            py_code = _python_c_code(stage)
            if py_code is not None and (_body_is_unexpanded(py_code) or (is_verify_block and _arg_is_dynamic(py_code))):
                return (
                    f"python -c swallows verification exit status in {rel} ({job_id}#{idx}): "
                    f"{stage}"
                )
            if py_code is not None and _VERIFY_KW_RE.search(py_code):
                return (
                    f"python -c swallows verification exit status in {rel} ({job_id}#{idx}): "
                    f"{stage}"
                )
            if py_code is not None:
                for match in re.finditer(r"""['"]([^'"]+\.(?:sh|py))['"]""", py_code):
                    followed_path = match.group(1)
                    resolved_followed = _resolve_sourced_script(root, cwd, followed_path)
                    if resolved_followed is None:
                        return (
                            f"unresolved shell script file on verification step in {rel} ({job_id}#{idx}): "
                            f"{stage}"
                        )
                    if followed_path.endswith(".py"):
                        py_body = resolved_followed.read_text(encoding="utf-8", errors="ignore")
                        if _python_file_swallows_verification(py_body):
                            return (
                                f"python -c swallows verification exit status in {rel} ({job_id}#{idx}): "
                                f"{stage}"
                            )
                    else:
                        followed_clean = _read_resolved_script(resolved_followed)
                        if _VERIFY_KW_RE.search(followed_clean):
                            nested_verify = True
                        inner_err = _check_f11_script_body(
                            followed_clean,
                            rel,
                            job_id,
                            idx,
                            root=root,
                            cwd=cwd,
                            depth=depth + 1,
                            outer_verify=True,
                            errexit_initial=False,
                        )
                        if inner_err:
                            return inner_err
            if _inline_shell_body_is_unexpanded(stage) or (is_verify_block and _inline_shell_args_are_dynamic(stage)):
                return (
                    f"unexpanded nested shell argument on verification step in {rel} ({job_id}#{idx}): "
                    f"{stage}"
                )
            if is_verify_block and _hash_rebinds_command(stage):
                return (
                    f"hash -p rebinds a verification command in {rel} ({job_id}#{idx}): "
                    f"{stage}"
                )
            if is_verify_block:
                trap_err = _check_trap_masking(stage)
                if trap_err:
                    return f"exit-code masking ({trap_err}) in {rel} ({job_id}#{idx})"
                if seen_verify_stack[-1] and prev_sep in ("\n", ";") and _is_exit_zero_stage(stage):
                    return (
                        f"exit-code masking (unconditional 'exit 0' after verification command) in {rel} ({job_id}#{idx}): "
                        f"{stage} (remove the forced exit 0 so failures stop the job)"
                    )
            rem = _tokens_from_launcher(stage)
            if rem and rem[0] == "eval" and _eval_args_are_dynamic(stage):
                return (
                    f"eval of unexpanded arguments on verification step in {rel} ({job_id}#{idx}): "
                    f"{stage}"
                )
            elif rem and rem[0] == "eval" and len(rem) > 1:
                inner_script = " ".join(rem[1:])
                if _VERIFY_KW_RE.search(inner_script):
                    nested_verify = True
                inner_err = _check_f11_script_body(
                    inner_script,
                    rel,
                    job_id,
                    idx,
                    root=root,
                    cwd=cwd,
                    depth=depth + 1,
                    outer_verify=is_verify_block,
                    errexit_initial=errexit_enabled_stack[-1],
                )
                if inner_err:
                    return inner_err
                new_errexit, new_pipefail, eval_off = _apply_shell_state(
                    inner_script,
                    errexit_enabled_stack[-1],
                    pipefail_stack[-1],
                )
                errexit_enabled_stack[-1] = new_errexit
                pipefail_stack[-1] = new_pipefail
                if is_verify_block and eval_off:
                    return (
                        f"errexit disabled ('set +e' / 'set +o errexit') on verification step in {rel} ({job_id}#{idx}): "
                        f"{raw_pipe} (keep errexit enabled so failures stop the job)"
                    )
            sourced = _sourced_path_from_stage(stage)
            if sourced is not None:
                resolved = _resolve_sourced_script(root, cwd, sourced)
                if resolved is None:
                    return (
                        f"source/. of unresolved script on verification step in {rel} ({job_id}#{idx}): "
                        f"{stage}"
                    )
                else:
                    sourced_body = resolved.read_text(encoding="utf-8", errors="ignore")
                    sourced_clean = "\n".join(
                        _join_line_continuations(_strip_shell_comments(sourced_body))
                    )
                    if _VERIFY_KW_RE.search(sourced_clean):
                        nested_verify = True
                    inner_err = _check_f11_script_body(
                        sourced_clean,
                        rel,
                        job_id,
                        idx,
                        root=root,
                        cwd=cwd,
                        depth=depth + 1,
                        outer_verify=is_verify_block or bool(_VERIFY_KW_RE.search(sourced_clean)),
                        errexit_initial=errexit_enabled_stack[-1],
                    )
                    if inner_err:
                        return inner_err
                    new_errexit, new_pipefail, source_off = _apply_shell_state(
                        sourced_clean,
                        errexit_enabled_stack[-1],
                        pipefail_stack[-1],
                    )
                    errexit_enabled_stack[-1] = new_errexit
                    pipefail_stack[-1] = new_pipefail
                    if (is_verify_block or nested_verify) and source_off:
                        return (
                            f"errexit disabled ('set +e' / 'set +o errexit') on verification step in {rel} ({job_id}#{idx}): "
                            f"{raw_pipe} (keep errexit enabled so failures stop the job)"
                        )
            invocation = _shell_script_invocation(stage)
            direct_script = _direct_shell_script_path(stage)
            script_path = invocation[0] if invocation is not None else direct_script
            script_errexit = invocation[1] if invocation is not None else False
            if script_path is not None:
                resolved_script = _resolve_sourced_script(root, cwd, script_path)
                if resolved_script is None:
                    if invocation is not None or script_path.endswith(".sh"):
                        return (
                            f"unresolved shell script file on verification step in {rel} ({job_id}#{idx}): "
                            f"{stage}"
                        )
                else:
                    script_clean = _read_resolved_script(resolved_script)
                    if _VERIFY_KW_RE.search(script_clean) or _f11_text_has_verification(root, cwd, script_clean, depth + 1):
                        nested_verify = True
                    inner_err = _check_f11_script_body(
                        script_clean,
                        rel,
                        job_id,
                        idx,
                        root=root,
                        cwd=cwd,
                        depth=depth + 1,
                        outer_verify=is_verify_block or nested_verify,
                        errexit_initial=script_errexit,
                    )
                    if inner_err:
                        return inner_err
            py_file = _python_script_file_from_stage(stage)
            if py_file is not None:
                resolved_py = _resolve_sourced_script(root, cwd, py_file)
                if resolved_py is None:
                    py_body = ""
                else:
                    py_body = resolved_py.read_text(encoding="utf-8", errors="ignore")
                if py_body and _python_file_swallows_verification(py_body):
                    return (
                        f"python -c swallows verification exit status in {rel} ({job_id}#{idx}): "
                        f"{stage}"
                    )
            for inner_script, inner_errexit in _extract_inline_shell_scripts(stage, errexit_enabled_stack[-1]):
                if _VERIFY_KW_RE.search(inner_script):
                    nested_verify = True
                inner_err = _check_f11_script_body(
                    inner_script,
                    rel,
                    job_id,
                    idx,
                    root=root,
                    cwd=cwd,
                    depth=depth + 1,
                    outer_verify=False,
                    errexit_initial=inner_errexit,
                )
                if inner_err:
                    return inner_err
            for pytest_args in _extract_pytest_invocations_from_stage(stage, depth):
                if not _has_pytest_rs_flag(pytest_args):
                    return (
                        f"pytest call missing -rs skip summary in {rel} ({job_id}#{idx}): "
                        f"pytest {' '.join(pytest_args)} "
                        "(add '-rs' or include 's' in '--reportchars=...')"
                    )
        has_verify = has_verify or nested_verify
        if has_verify:
            if any(_stage_is_coproc(stage) for stage in stages) or (
                unquoted_words and unquoted_words[0] == "coproc"
            ):
                return (
                    f"coproc backgrounds verification and masks exit status in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe}"
                )
            if not errexit_enabled_stack[-1]:
                return (
                    f"verification command runs without errexit in {rel} ({job_id}#{idx}): "
                    f"{raw_pipe} (pass '-e' or run 'set -eo pipefail')"
                )
            if is_cond_or_neg or starts_neg:
                if starts_neg:
                    return (
                        f"negated verification command masks exit status in {rel} ({job_id}#{idx}): "
                        f"{raw_pipe}"
                    )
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
        scope_all_text[-1].append(raw_pipe.replace("|", " "))
        return None

    while i < n:
        ch = masked[i]
        if escaped:
            escaped = False
            scope_bufs[-1] += ch
            i += 1
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            scope_bufs[-1] += ch
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            scope_bufs[-1] += ch
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            scope_bufs[-1] += ch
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
            if ch == "(":
                if case_stack and case_stack[-1] == "pattern":
                    scope_bufs[-1] += ch
                    i += 1
                    continue
                if _IDENT_SUFFIX_RE.search(scope_bufs[-1].rstrip()):
                    k = i + 1
                    while k < n and masked[k] in (" ", "\t"):
                        k += 1
                    if k < n and masked[k] == ")":
                        scope_bufs[-1] += "()"
                        i = k + 1
                        continue
                if not _buffer_is_coproc_prefix(scope_bufs[-1]):
                    err = _flush_pipe("(")
                    if err:
                        return err
                pipefail_stack.append(pipefail_stack[-1])
                errexit_enabled_stack.append(errexit_enabled_stack[-1])
                cond_depth_stack.append(cond_depth_stack[-1])
                seen_verify_stack.append(seen_verify_stack[-1])
                prev_sep_stack.append("\n")
                scope_bufs.append("")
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
                inner_all = " ".join(scope_all_text.pop())
                scope_bufs.pop()
                if len(pipefail_stack) > 1:
                    pipefail_stack.pop()
                else:
                    pipefail_stack = [False]
                if len(errexit_enabled_stack) > 1:
                    errexit_enabled_stack.pop()
                else:
                    errexit_enabled_stack = [errexit_initial]
                if len(cond_depth_stack) > 1:
                    cond_depth_stack.pop()
                else:
                    cond_depth_stack = [0]
                inner_seen_verify = seen_verify_stack.pop() if len(seen_verify_stack) > 1 else False
                if len(prev_sep_stack) > 1:
                    prev_sep_stack.pop()
                else:
                    prev_sep_stack = ["\n"]
                if not scope_bufs:
                    scope_bufs.append("")
                    scope_all_text.append([])
                    seen_verify_stack = [inner_seen_verify]
                else:
                    seen_verify_stack[-1] = seen_verify_stack[-1] or inner_seen_verify
                scope_bufs[-1] += f" ({inner_all}) "
                i += 1
                continue
            if ch == "{" and _is_brace_group_open(masked, i):
                if not _buffer_is_coproc_prefix(scope_bufs[-1]):
                    err = _flush_pipe("{")
                    if err:
                        return err
                pipefail_stack.append(pipefail_stack[-1])
                errexit_enabled_stack.append(errexit_enabled_stack[-1])
                cond_depth_stack.append(cond_depth_stack[-1])
                seen_verify_stack.append(seen_verify_stack[-1])
                prev_sep_stack.append("\n")
                scope_bufs.append("")
                scope_all_text.append([])
                i += 1
                continue
            if ch == "}" and _is_brace_group_close(masked, i) and len(scope_bufs) > 1:
                err = _flush_pipe("}")
                if err:
                    return err
                inner_all = " ".join(scope_all_text.pop()) if scope_all_text else ""
                scope_bufs.pop()
                if len(pipefail_stack) > 1:
                    pipefail_stack.pop()
                if len(errexit_enabled_stack) > 1:
                    errexit_enabled_stack.pop()
                if len(cond_depth_stack) > 1:
                    cond_depth_stack.pop()
                inner_seen_verify = seen_verify_stack.pop() if len(seen_verify_stack) > 1 else False
                if len(prev_sep_stack) > 1:
                    prev_sep_stack.pop()
                if not scope_bufs:
                    scope_bufs.append("")
                    scope_all_text.append([])
                    seen_verify_stack = [inner_seen_verify]
                else:
                    if not scope_all_text:
                        scope_all_text.append([])
                    seen_verify_stack[-1] = seen_verify_stack[-1] or inner_seen_verify
                scope_bufs[-1] += f" {{ {inner_all} }} "
                i += 1
                continue
        scope_bufs[-1] += ch
        i += 1

    while len(scope_bufs) > 1:
        err = _flush_pipe("\n")
        if err:
            return err
        inner_all = " ".join(scope_all_text.pop())
        scope_bufs.pop()
        if len(pipefail_stack) > 1:
            pipefail_stack.pop()
        if len(errexit_enabled_stack) > 1:
            errexit_enabled_stack.pop()
        if len(cond_depth_stack) > 1:
            cond_depth_stack.pop()
        inner_seen_verify = seen_verify_stack.pop()
        if len(prev_sep_stack) > 1:
            prev_sep_stack.pop()
        seen_verify_stack[-1] = seen_verify_stack[-1] or inner_seen_verify
        scope_bufs[-1] += f" ({inner_all}) "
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


def _default_shell_from_container(obj: dict[object, object]) -> object:
    defaults = obj.get("defaults")
    if isinstance(defaults, dict):
        run_cfg = defaults.get("run")
        if isinstance(run_cfg, dict):
            return run_cfg.get("shell")
    return None


def _default_working_directory_from_container(obj: dict[object, object]) -> object:
    defaults = obj.get("defaults")
    if isinstance(defaults, dict):
        run_cfg = defaults.get("run")
        if isinstance(run_cfg, dict):
            return run_cfg.get("working-directory")
    return None


def _resolve_step_cwd(root: Path, working_directory: object) -> Path:
    if not isinstance(working_directory, str) or not working_directory.strip():
        return root
    raw = Path(working_directory)
    candidate = raw.resolve() if raw.is_absolute() else (root / working_directory).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return root
    return candidate


def _check_f11_ci_no_exit_masking(root: Path) -> str | None:
    wf_dir = root / ".github" / "workflows"
    if not wf_dir.is_dir():
        return None
    workflows = sorted({*wf_dir.glob("*.yml"), *wf_dir.glob("*.yaml")})
    for wf in workflows:
        rel = wf.relative_to(root).as_posix()
        try:
            doc: object = yaml.safe_load(_read(wf))
        except yaml.YAMLError as exc:
            return f"invalid workflow YAML in {rel}: {exc}"
        if not isinstance(doc, dict):
            continue
        wf_shell: object = _default_shell_from_container(doc)
        wf_wd: object = _default_working_directory_from_container(doc)
        jobs: object = doc.get("jobs")
        if not isinstance(jobs, dict):
            continue
        for job_id, job in jobs.items():
            if not isinstance(job, dict):
                continue
            job_shell: object = _default_shell_from_container(job)
            if job_shell is None:
                job_shell = wf_shell
            job_wd: object = _default_working_directory_from_container(job)
            if job_wd is None:
                job_wd = wf_wd
            steps: object = job.get("steps")
            if not isinstance(steps, list):
                continue
            job_coe = _is_continue_on_error_enabled(job.get("continue-on-error"))
            for idx, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                raw_run: object = step.get("run")
                if not isinstance(raw_run, str):
                    continue
                step_shell: object = step.get("shell")
                if step_shell is None:
                    step_shell = job_shell
                step_wd: object = step.get("working-directory")
                if step_wd is None:
                    step_wd = job_wd
                step_cwd = _resolve_step_cwd(root, step_wd)
                logical_lines = _join_line_continuations(_strip_shell_comments(raw_run))
                cleaned = "\n".join(logical_lines)
                step_coe = _is_continue_on_error_enabled(step.get("continue-on-error"))
                has_verify = _f11_text_has_verification(root, step_cwd, cleaned)
                if (job_coe or step_coe) and has_verify:
                    scope = "job" if job_coe else "step"
                    return f"continue-on-error: true on verification {scope} in {rel} ({job_id}#{idx})"
                if _shell_is_python(step_shell) and (has_verify or "subprocess" in cleaned):
                    return (
                        f"shell: python swallows verification exit status in {rel} ({job_id}#{idx})"
                    )
                for line in logical_lines:
                    unquoted_line = _blank_quotes(line)
                    if _MASK_EXIT_RE.search(line):
                        return (
                            f"exit-code masking ('|| true', '|| :', or '|| exit 0') found in {rel} ({job_id}#{idx}): "
                            f"{line} (remove the fallback so failures stop the job)"
                        )
                    v_match = _VERIFY_KW_RE.search(unquoted_line)
                    if v_match and _SEMI_EXIT_ZERO_RE.search(line[v_match.end() :]):
                        return (
                            f"exit-code masking ('; exit 0') found in {rel} ({job_id}#{idx}): "
                            f"{line} (remove the fallback so failures stop the job)"
                        )
                err = _check_f11_script_body(
                    cleaned,
                    rel,
                    job_id,
                    idx,
                    root=root,
                    cwd=step_cwd,
                    errexit_initial=_shell_enables_errexit(step_shell),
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
