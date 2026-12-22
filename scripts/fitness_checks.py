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


_MASK_EXIT_RE = re.compile(r"\|\|\s*(?:true\b|exit\s+0\b|:(?=$|[\s;&|)#]))")
_VERIFY_KW_RE = re.compile(
    r"\b(?:pytest|npm\s+(?:test|run\s+build)|test:mutate|fitness_checks\.py|gen_reference\.py|"
    r"check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b"
)
_PIPE_VERIFY_RE = re.compile(
    r"\b(?:pytest|npm\s+(?:test|run\s+build)|test:mutate|fitness_checks\.py|gen_reference\.py|"
    r"check_diagnostic_ratchet\.py|verify_pob_tla_traces\.py|verify-archive)\b[^|\n]*\|\s*"
    r"(?:tee|head|tail|grep|rg|sed|awk|cat)\b"
)
_SET_PIPEFAIL_RE = re.compile(r"\bset\b[^\n;&|]*-[a-zA-Z]*o\s+pipefail\b")
_PYTEST_CMD_RE = re.compile(r"(?:^|[;&|]\s*|\bpython(?:3(?:\.\d+)?)?\s+-m\s+)pytest\b([^\n;&|]*)")
_PYTEST_RS_RE = re.compile(
    r"(?:^|\s)(?:-(?:[a-zA-Z]*r[a-zA-Z]*s[a-zA-Z]*|r\s+[a-zA-Z]*s[a-zA-Z]*)|--reportchars(?:=|\s+)[a-zA-Z]*s[a-zA-Z]*)\b"
)


def _strip_shell_comments(script: str) -> str:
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
            elif ch == "#" and not in_sq and not in_dq and (i == 0 or raw[i - 1].isspace()):
                cut = i
                break
        line = raw[:cut].strip()
        if line:
            kept.append(line)
    return "\n".join(kept)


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
        jobs: object = doc.get("jobs")
        if not isinstance(jobs, dict):
            continue
        for job_id, job in jobs.items():
            if not isinstance(job, dict):
                continue
            steps: object = job.get("steps")
            if not isinstance(steps, list):
                continue
            job_coe = job.get("continue-on-error") is True
            for idx, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                raw_run: object = step.get("run")
                if not isinstance(raw_run, str):
                    continue
                cleaned = _strip_shell_comments(raw_run)
                step_coe = step.get("continue-on-error") is True
                if (job_coe or step_coe) and _VERIFY_KW_RE.search(cleaned):
                    scope = "job" if job_coe else "step"
                    return f"continue-on-error: true on verification {scope} in {rel} ({job_id}#{idx})"
                lines = cleaned.splitlines()
                for line in lines:
                    if _MASK_EXIT_RE.search(line):
                        return (
                            f"exit-code masking ('|| true', '|| :', or '|| exit 0') found in {rel} ({job_id}#{idx}): "
                            f"{line} (remove the fallback so failures stop the job)"
                        )
                has_pipefail = bool(_SET_PIPEFAIL_RE.search(cleaned))
                if not has_pipefail and _PIPE_VERIFY_RE.search(cleaned):
                    return (
                        f"verification command piped without pipefail in {rel} ({job_id}#{idx}) "
                        "(remove the pipe or add 'set -eo pipefail')"
                    )
                for line in lines:
                    for m in _PYTEST_CMD_RE.finditer(line):
                        args_str = m.group(1)
                        if not _PYTEST_RS_RE.search(args_str):
                            return (
                                f"pytest call missing -rs skip summary in {rel} ({job_id}#{idx}): pytest{args_str} "
                                "(add '-rs' or include 's' in '--reportchars=...')"
                            )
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
