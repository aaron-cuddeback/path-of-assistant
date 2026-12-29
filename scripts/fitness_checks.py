from __future__ import annotations

import argparse
import ast
import functools
import gc
import importlib
import importlib.util
import json
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import TypeGuard

_SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = _SCRIPT_DIR.parent
_EscapeCollector = Callable[..., Counter[str]]
_F13Checker = Callable[[object, Path, dict[tuple[str, str], ast.Module]], str | None]
_F14Checker = Callable[[object, Path], str | None]
__all__ = ["RULES", "RepoSnapshot", "_check_workflow_yaml_hygiene", "_count_exec_call_sites", "_count_exec_call_sites_text", "main"]


def _is_escape_collector(obj: object) -> TypeGuard[_EscapeCollector]:
    return callable(obj)


def _is_f13_checker(obj: object) -> TypeGuard[_F13Checker]:
    return callable(obj)


def _is_f14_checker(obj: object) -> TypeGuard[_F14Checker]:
    return callable(obj)


def _load_sibling_mod(filename: str, mod_name: str) -> ModuleType:
    path = Path(__file__).resolve().with_name(filename)
    existing = sys.modules.get(mod_name)
    existing_file = getattr(existing, "__file__", None)
    if existing is not None and isinstance(existing_file, str) and Path(existing_file).resolve() == path:
        return existing
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _is_obj_tuple(val: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(val, tuple)


def _is_str_tuple(val: object) -> TypeGuard[tuple[str, ...]]:
    return _is_obj_tuple(val) and all(isinstance(x, str) for x in val)


def _load_escape_scan_tuple(mod: ModuleType, attr: str) -> tuple[str, ...]:
    val: object = getattr(mod, attr, None)
    if not _is_str_tuple(val):
        raise RuntimeError(f"Missing {attr} tuple in _escape_scan.py")
    return val


def _load_mod_fn(filename: str, mod_name: str, attr: str) -> Callable[..., object]:
    mod = _load_sibling_mod(filename, mod_name)
    fn: object = getattr(mod, attr, None)
    if not callable(fn):
        raise TypeError(f"Missing callable {attr} in {filename}")
    return fn


_ESCAPE_SCAN_MOD = _load_sibling_mod("_escape_scan.py", "_poa_escape_scan")


def _load_collect_escapes() -> _EscapeCollector:
    mod = _load_sibling_mod("_escape_scan.py", "_poa_escape_scan")
    fn: object = getattr(mod, "collect_escapes", None)
    if not _is_escape_collector(fn):
        raise RuntimeError("Missing callable collect_escapes in _escape_scan.py")
    return fn


def _load_check_f13() -> _F13Checker:
    mod = _load_sibling_mod("_fitness_shape.py", "_poa_fitness_shape")
    fn: object = getattr(mod, "check_f13", None)
    if not _is_f13_checker(fn):
        raise RuntimeError("Missing callable check_f13 in _fitness_shape.py")
    return fn


def _load_check_f14() -> _F14Checker:
    mod = _load_sibling_mod("_fitness_file_size.py", "_poa_fitness_file_size")
    fn: object = getattr(mod, "check_f14", None)
    if not _is_f14_checker(fn):
        raise RuntimeError("Missing callable check_f14 in _fitness_file_size.py")
    return fn


collect_escapes = _load_collect_escapes()
_check_f13 = _load_check_f13()
_check_f14 = _load_check_f14()
_SEC_MOD = _load_sibling_mod("_fitness_security_rules.py", "_poa_fitness_security_rules")
_EXEC_MOD = _load_sibling_mod("_fitness_exec_evasions.py", "_poa_fitness_exec_evasions")
_CI_MOD = _load_sibling_mod("_fitness_ci_evasions.py", "_poa_fitness_ci_evasions")


def _get_typed_fn(mod: ModuleType, attr: str) -> Callable[..., str | None]:
    fn: object = getattr(mod, attr, None)
    if not _is_f14_checker(fn):
        raise RuntimeError(f"Missing callable {attr} in {mod.__name__}")
    return fn


_sec_f01_ast = _get_typed_fn(_SEC_MOD, "check_f01_ast")
_sec_f02_ast = _get_typed_fn(_SEC_MOD, "check_f02_ast")
_sec_f04_ast = _get_typed_fn(_SEC_MOD, "check_f04_ast")
_sec_f05_hardened = _get_typed_fn(_SEC_MOD, "check_f05_hardened")
_sec_f06_ast = _get_typed_fn(_SEC_MOD, "check_f06_ast")
_exec_f03_file = _get_typed_fn(_EXEC_MOD, "check_f03_evasions_in_file")
_exec_f03_extra = _get_typed_fn(_EXEC_MOD, "check_f03_extra_trees")
_ci_f11_script = _get_typed_fn(_CI_MOD, "check_f11_script_evasions")
_ci_f11_if = _get_typed_fn(_CI_MOD, "check_f11_step_if_expr")
_ci_collect_actions = _load_mod_fn("_fitness_ci_evasions.py", "_poa_fitness_ci_evasions", "collect_composite_actions")

_F03A_MOD = _load_sibling_mod("_fitness_f03_aliases.py", "_poa_fitness_f03_aliases")
_F03E_MOD = _load_sibling_mod("_fitness_f03_exec.py", "_poa_fitness_f03_exec")
_F11S_MOD = _load_sibling_mod("_fitness_f11_shell.py", "_poa_fitness_f11_shell")
_F11P_MOD = _load_sibling_mod("_fitness_f11_pipefail.py", "_poa_fitness_f11_pipefail")
_F11Y_MOD = _load_sibling_mod("_fitness_f11_yaml.py", "_poa_fitness_f11_yaml")
_F11C_MOD = _load_sibling_mod("_fitness_f11_ci.py", "_poa_fitness_f11_ci")
_F12I_MOD = _load_sibling_mod("_fitness_f12_imports.py", "_poa_fitness_f12_imports")
_F12E_MOD = _load_sibling_mod("_fitness_f12_exports.py", "_poa_fitness_f12_exports")

# Re-exported F03/F11/F12 helpers used directly by tests/ci/
def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _as_str_dict(val: object) -> dict[str, object] | None:
    if not _is_obj_dict(val) or not all(isinstance(k, str) for k in val):
        return None
    return {k: v for k, v in val.items() if isinstance(k, str)}


_blank_quotes = _F11S_MOD._blank_quotes
_strip_shell_comment = _F11S_MOD._strip_shell_comment
_strip_shell_comments_and_join = _F11S_MOD._strip_shell_comments_and_join
_has_pytest_rs_flag = _F11S_MOD._has_pytest_rs_flag
_is_pure_pipefail_enable = _F11S_MOD._is_pure_pipefail_enable
_iter_pytest_args_from_line = _F11P_MOD._iter_pytest_args_from_line
_defaults_run_shell = _F11P_MOD._defaults_run_shell
_check_nested_shell_c = _F11Y_MOD._check_nested_shell_c
_resolve_import_from_module = _F12I_MOD._resolve_import_from_module
_extract_file_imports = _F12I_MOD._extract_file_imports
_resolve_attr_candidate = _F12E_MOD._resolve_attr_candidate
_push_child_stmts = _F12I_MOD._push_child_stmts
EXEC_CALL_CEILINGS: dict[str, int] = _F03E_MOD._EXEC_CALL_CEILINGS
EXTRA_F03_FILES: tuple[str, ...] = _F03E_MOD._EXTRA_F03_FILES
BANNED_CLI_TOKENS: tuple[str, ...] = _F03E_MOD._BANNED_CLI_TOKENS
_F03_ALLOW_ENVIRON: frozenset[str] = _F03E_MOD._F03_ALLOW_ENVIRON
_f12_check_fn = _get_typed_fn(_F12E_MOD, "check_f12")

TCB_PYTHON_FILES: tuple[str, ...] = _load_escape_scan_tuple(_ESCAPE_SCAN_MOD, "TCB_PYTHON_FILES")
TCB_ALL_FILES: tuple[str, ...] = _load_escape_scan_tuple(_ESCAPE_SCAN_MOD, "TCB_ALL_FILES")
DELETED_LEGACY_FILES: tuple[str, ...] = ("backend/app/tools/registry.py", "backend/app/tools/page_reader.py", "backend/app/tools/tavily_search.py")
BIDI_CHARS_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c]")
TEXT_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".css", ".md", ".lua", ".sh", ".ps1", ".yml", ".yaml", ".json", ".iss"})
SNAPSHOT_SUFFIXES = TEXT_SUFFIXES | frozenset({".txt"})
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
    names: tuple[list[str], list[str]],
    entries: list[tuple[str, Path]],
    symlinks: list[str],
) -> None:
    dirnames, filenames = names
    kept_dirs: list[str] = []
    for dname in sorted(dirnames):
        if dname in _WALK_SKIP_DIRS:
            continue
        dp_sub = dp / dname
        if dp_sub.is_symlink():
            symlinks.append(dp_sub.relative_to(root).as_posix())
        else:
            kept_dirs.append(dname)
    dirnames[:] = kept_dirs
    for fname in sorted(filenames):
        p = dp / fname
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            symlinks.append(rel)
        elif _is_snapshot_candidate(rel, fname, p):
            entries.append((rel, p))


def _list_snapshot_entries(root: Path) -> tuple[list[tuple[str, Path]], tuple[str, ...]]:
    entries: list[tuple[str, Path]] = []
    symlinks: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        _append_dir_snapshot_entries(root, Path(dirpath), (dirnames, filenames), entries, symlinks)
    return entries, tuple(sorted(symlinks))


def _read_snapshot_entry(item: tuple[str, Path]) -> tuple[str, bytes]:
    return item[0], item[1].read_bytes()


def _is_escape_scan_rel(rel: str, tcb_set: frozenset[str]) -> bool:
    if rel in tcb_set:
        return True
    if rel.startswith("backend/"):
        return rel.endswith(".py")
    return rel.startswith("frontend/src/") and rel.lower().endswith((".ts", ".tsx", ".mts", ".cts"))


class RepoSnapshot:
    def __init__(self, root: Path, raw_files: dict[str, bytes], symlinks: tuple[str, ...] = ()) -> None:
        self.root = root
        self.raw_files = raw_files
        self.symlinks = symlinks
        self._texts: dict[str, str] = {}

    @classmethod
    def load(cls, root: Path) -> RepoSnapshot:
        entries, symlinks = _list_snapshot_entries(root)
        return cls(root, dict(map(_read_snapshot_entry, entries)), symlinks=symlinks)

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


def _is_obj_set(val: object) -> TypeGuard[set[object] | frozenset[object]]:
    return isinstance(val, (set, frozenset))


def _parse_py(text: str, filename: str) -> ast.Module:
    key = (filename, text)
    if (cached := _AST_CACHE.get(key)) is not None:
        return cached
    tree = ast.parse(text, filename=filename)
    _AST_CACHE[key] = tree
    return tree


def _parse_rel_py(root: Path, text: str, rel: str) -> ast.Module:
    return _parse_py(text, str(root / rel))


def _check_f01_routes_auth(root: Path) -> str | None:
    return _sec_f01_ast(root / "backend" / "app" / "main.py", root / "backend" / "app" / "security" / "http_guard.py", parse_fn=_parse_py)


def _check_f02_cors_strict(root: Path) -> str | None:
    return _sec_f02_ast(root, parse_fn=_parse_py, snap=_get_snapshot(root))




def _count_exec_call_sites_text(filename: str, text: str) -> list[tuple[int, str]]:
    return _F03E_MOD.count_exec_call_sites_text(filename, text, _parse_py)


def _count_exec_call_sites(py_path: Path, src: str | None = None) -> list[tuple[int, str]]:
    return _F03E_MOD.count_exec_call_sites(py_path, src, _parse_py)


def _collect_f03_targets(root: Path, app_sources: dict[str, str], snap: RepoSnapshot | None = None) -> list[str]:
    targets = set(TCB_PYTHON_FILES) | set(EXEC_CALL_CEILINGS) | set(EXTRA_F03_FILES) | set(app_sources)
    if snap is not None:
        targets.update(r for r in snap.raw_files if r.startswith("backend/scripts/") and r.endswith(".py") and r.count("/") == 2)
    elif (scripts_dir := root / "backend" / "scripts").is_dir():
        targets.update(sp.relative_to(root).as_posix() for sp in sorted(scripts_dir.glob("*.py")))
    return sorted(targets)


def _check_f03_exec_ceilings(root: Path, app_sources: dict[str, str], snap: RepoSnapshot | None = None) -> str | None:
    snap = snap if snap is not None else _get_snapshot(root)
    for rel in _collect_f03_targets(root, app_sources, snap):
        if rel not in snap.raw_files and not (root / rel).is_file():
            continue
        src = app_sources.get(rel) or (snap.text(rel) if rel in snap.raw_files else None)
        hits = _count_exec_call_sites(root / rel, src)
        limit = EXEC_CALL_CEILINGS.get(rel, 0)
        if len(hits) > limit:
            return f"exec call-site ceiling exceeded in {rel}: {len(hits)} > {limit} ({', '.join(f'{ln}:{k}' for ln, k in hits)})"
    return None


def _check_f03_no_banned_cli_or_env(root: Path) -> str | None:
    if not (root / "backend" / "app").is_dir():
        return "missing backend/app"
    snap, parse_fn = _get_snapshot(root), functools.partial(_parse_rel_py, root)
    app_sources: dict[str, str] = {}
    for rel in snap.paths_under("backend/app/", (".py",)):
        src = app_sources.setdefault(rel, snap.text(rel))
        if (err := _F03E_MOD._scan_banned_tokens_in_file(src, rel) or _exec_f03_file(
            src, rel, allow_environ=(rel in _F03_ALLOW_ENVIRON), allow_exec=(rel in EXEC_CALL_CEILINGS), parse_fn=parse_fn,
        )) is not None:
            return err
    for restricted in ("backend/app/agent.py", "backend/app/cli_models.py"):
        if (err := _F03E_MOD._scan_restricted_subprocess(root, restricted, app_sources.get(restricted), _parse_py)) is not None:
            return err
    return _check_f03_exec_ceilings(root, app_sources, snap) or _exec_f03_extra(root, frozenset(EXEC_CALL_CEILINGS), parse_fn=parse_fn, snap=snap)


def _check_f04_tcb_and_updater(root: Path) -> str | None:
    return _sec_f04_ast(root, DELETED_LEGACY_FILES, parse_fn=_parse_py)


def _check_f05_frontend_sse_and_fonts(root: Path) -> str | None:
    snap = _get_snapshot(root)
    return _sec_f05_hardened(root, snap.symlinks, snap)


def _check_f06_pob_sandbox_and_jail(root: Path) -> str | None:
    return _sec_f06_ast(root, parse_fn=_parse_py)


def _has_bidi_bytes(raw: bytes) -> bool:
    if b"\xe2\x80" not in raw and b"\xe2\x81" not in raw and b"\xd8\x9c" not in raw:
        return False
    return bool(BIDI_CHARS_RE.search(raw.decode("utf-8", errors="ignore")))


def _check_f07_trojan_source_bidi(root: Path) -> str | None:
    snap = _get_snapshot(root)
    for sym_rel in snap.symlinks:
        if sym_rel.startswith("backend/data/") and sym_rel.lower().endswith(".json"):
            continue
        if Path(sym_rel).suffix.lower() in TEXT_SUFFIXES:
            return f"symlinked text file disallowed by F07: {sym_rel}"
    for rel in sorted(snap.raw_files):
        if Path(rel).suffix.lower() not in TEXT_SUFFIXES:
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
    ".env",
    "backend/data/server_token",
    "backend/data/.server_token.123.tmp",
    "backend/data/app_settings.json",
    "backend/data/.app_settings.json.123.tmp",
    "backend/data/gemini_key",
    "backend/data/.gemini_key.123.tmp",
    "backend/.env",
    "backend/app/.pytest_cache/x.py",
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


_F08_INSTALLER_FILES = (
    "installer/setup.sh",
    "installer/setup.ps1",
    "installer/install-linux.sh",
    "installer/install-macos.sh",
    "installer/PathOfAssistant.iss",
)
_F08_BANNED_SETUP_TOKENS = (
    "antigravity.google",
    "Google.AntigravityCLI",
    "CLI_PROVIDER=agy",
)
_F08_WRAPPER_REQUIRED_EXCLUDES = (
    ".quarantine",
    ".agents",
    ".claude",
    "server_token",
)


def _strip_script_comments(text: str) -> str:
    return "\n".join(_strip_shell_comment(ln) for ln in text.splitlines())


def _check_one_setup_script(rel: str, text: str) -> str | None:
    if "ariftahab/path-of-assistant" in text:
        return (
            f"{rel} references upstream 'ariftahab/path-of-assistant' "
            "(use fork slug 'aaron-cuddeback/path-of-assistant')"
        )
    for banned in _F08_BANNED_SETUP_PATHS:
        if banned in text:
            return f"{rel} leaks quarantined/agent-config path {banned!r} (remove non-shipped path from setup script)"
    for token in _F08_BANNED_SETUP_TOKENS:
        if token in text:
            return f"{rel} still references removed CLI token {token!r}"
    active = _strip_script_comments(text)
    if "--require-hashes" not in active or "requirements.lock.txt" not in active:
        return f"{rel} must install hash-locked dependencies from requirements.lock.txt with --require-hashes"
    return None


def _check_one_installer_wrapper(rel: str, text: str) -> str | None:
    if "ariftahab/path-of-assistant" in text:
        return (
            f"{rel} references upstream 'ariftahab/path-of-assistant' "
            "(use fork slug 'aaron-cuddeback/path-of-assistant')"
        )
    active = _strip_script_comments(text)
    for req in _F08_WRAPPER_REQUIRED_EXCLUDES:
        if req not in active:
            return f"{rel} missing required preserve/exclude pattern {req!r}"
    return None


def _check_inno_script(rel: str, text: str) -> str | None:
    if "ariftahab/path-of-assistant" in text:
        return (
            f"{rel} references upstream 'ariftahab/path-of-assistant' "
            "(use fork slug 'aaron-cuddeback/path-of-assistant')"
        )
    if "Antigravity sign-in" in text:
        return f"{rel} still mentions removed 'Antigravity sign-in'"
    return None


def _check_f08_installer_file(rel: str, text: str) -> str | None:
    if rel in ("installer/setup.sh", "installer/setup.ps1"):
        return _check_one_setup_script(rel, text)
    if rel in ("installer/install-linux.sh", "installer/install-macos.sh"):
        return _check_one_installer_wrapper(rel, text)
    return _check_inno_script(rel, text)


def _check_f08_setup_scripts(snap: RepoSnapshot) -> str | None:
    for rel in _F08_INSTALLER_FILES:
        if snap.has_file(rel):
            err = _check_f08_installer_file(rel, snap.text(rel))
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


def _fn_calls_any(fn_node: ast.FunctionDef, names: frozenset[str]) -> bool:
    return any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in names
        for n in ast.walk(fn_node)
    )


def _check_archive_builders_verify(src: str, filename: str = "installer/build_release.py") -> str | None:
    tree = _parse_py(src, filename)
    defs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    atomic = defs.get("_atomic_archive_build")
    atomic_verifies = atomic is not None and _fn_calls_any(atomic, frozenset({"verify_archive"}))
    for builder in ("create_zip", "create_tar_gz"):
        fn = defs.get(builder)
        if fn is None:
            return f"installer/build_release.py missing {builder}()"
        calls_direct = _fn_calls_any(fn, frozenset({"verify_archive"}))
        calls_atomic = atomic_verifies and _fn_calls_any(fn, frozenset({"_atomic_archive_build"}))
        if not (calls_direct or calls_atomic):
            return f"installer/build_release.py {builder}() must invoke verify_archive() via _atomic_archive_build()"
    return None


def _check_f08_required_exclusions(src: str, filename: str = "installer/build_release.py") -> str | None:
    for req in _F08_REQUIRED_EXCLUSIONS:
        if req not in src:
            return f"installer/build_release.py missing exclusion entry {req!r}"
    return _check_archive_builders_verify(src, filename)


def _exec_build_release_mod(root: Path, build_py: Path) -> str | None:
    spec = importlib.util.spec_from_file_location("_poa_build_release_check", build_py)
    if spec is None or spec.loader is None:
        return "could not load installer/build_release.py"
    with _isolated_backend_import(root / "backend"):
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return _validate_build_release_mod(mod)


def _check_f08_release_exclusions(root: Path) -> str | None:
    snap = _get_snapshot(root)
    build_rel = "installer/build_release.py"
    if not snap.has_file(build_rel):
        return "missing installer/build_release.py"
    err = _check_f08_required_exclusions(snap.text(build_rel), str(root / build_rel)) or _check_f08_workflow_calls(snap) or _check_f08_setup_scripts(snap)
    return err if err else _exec_build_release_mod(root, root / build_rel)


def _norm_f09_mod(raw: str) -> str:
    return "app" if raw == "backend.app" else (raw[8:] if raw.startswith("backend.app.") else raw)


def _fold_f09_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _fold_f09_str(node.left), _fold_f09_str(node.right)
        return (left + right) if (left is not None and right is not None) else None
    return None


def _resolve_f09_from_mod(pkg_parts: list[str], node: ast.ImportFrom) -> str:
    resolved_mod = _norm_f09_mod(node.module or "")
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


def _f09_dyn_targets(node: ast.Call) -> list[str]:
    if not node.args:
        return []
    fn = node.func
    is_dyn = (isinstance(fn, ast.Attribute) and fn.attr in ("import_module", "__import__")) or (
        isinstance(fn, ast.Name) and fn.id in ("import_module", "__import__")
    )
    val = _fold_f09_str(node.args[0]) if is_dyn else None
    return [_norm_f09_mod(val)] if val else []


def _f09_node_targets(pkg_parts: list[str], node: ast.AST) -> list[str]:
    if isinstance(node, ast.ImportFrom):
        return _f09_import_from_targets(pkg_parts, node)
    if isinstance(node, ast.Import):
        return [_norm_f09_mod(al.name) for al in node.names]
    if isinstance(node, ast.Call):
        return _f09_dyn_targets(node)
    return []


def _f09_record_target(tgt: str, mod_name: str, deps: set[str]) -> str | None:
    is_sec = mod_name == "app.security" or mod_name.startswith("app.security.")
    if is_sec and tgt in ("app.main", "app.agent"):
        return f"{mod_name} must not import {tgt}"
    if tgt == "app" or tgt.startswith("app."):
        deps.add(tgt)
    return None


def _iter_f09_nodes(tree: ast.Module, src: str) -> list[ast.AST]:
    if "import_module" in src or "__import__" in src:
        return list(ast.walk(tree))
    found: list[ast.AST] = []
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found.append(node)
        else:
            _push_child_stmts(stack, node)
    return found


def _collect_f09_file_deps(p: Path, mod_name: str, rel: str, snap: RepoSnapshot) -> tuple[set[str], str | None]:
    src = snap.text(rel)
    if "import" not in src:
        return set(), None
    pkg_parts = mod_name.split(".") if p.name == "__init__.py" else mod_name.split(".")[:-1]
    deps: set[str] = set()
    for node in _iter_f09_nodes(_parse_py(src, str(p)), src):
        for tgt in _f09_node_targets(pkg_parts, node):
            if (err := _f09_record_target(tgt, mod_name, deps)) is not None:
                return deps, err
    return deps, None


_F09Ctx = tuple[Path, RepoSnapshot, dict[str, set[str]]]


def _f09_deps_for(u: str, mod_paths: dict[str, Path], ctx: _F09Ctx) -> tuple[set[str], str | None]:
    root, snap, cache = ctx
    if (cached := cache.get(u)) is not None:
        return cached, None
    p = mod_paths[u]
    deps, err = _collect_f09_file_deps(p, u, p.relative_to(root).as_posix(), snap)
    if err is None:
        cache[u] = deps
    return deps, err


def _dfs_f09(u: str, mod_paths: dict[str, Path], state: dict[str, int], ctx: _F09Ctx) -> str | None:
    state[u] = 1
    deps, err = _f09_deps_for(u, mod_paths, ctx)
    if err is not None:
        return err
    for v in deps:
        if v not in mod_paths:
            continue
        if state.get(v) == 1:
            return f"circular import cycle involving {u} -> {v}"
        if state.get(v, 0) == 0 and (dfs_err := _dfs_f09(v, mod_paths, state, ctx)) is not None:
            return dfs_err
    state[u] = 2
    return None


def _f09_mod_from_path(p: Path, app_dir: Path) -> str:
    parts = list(p.relative_to(app_dir).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return "app" if not parts else "app." + ".".join(parts)


def _collect_f09_mod_paths(app_dir: Path, root: Path, snap: RepoSnapshot) -> dict[str, Path]:
    return {
        _f09_mod_from_path(root / rel, app_dir): root / rel
        for rel in sorted(snap.raw_files)
        if rel.startswith("backend/app/") and rel.endswith(".py") and "/__pycache__/" not in rel
    }


def _check_f09_acyclic_security_ai(root: Path) -> str | None:
    app_dir = root / "backend" / "app"
    if not app_dir.is_dir():
        return None
    snap = _get_snapshot(root)
    mod_paths = _collect_f09_mod_paths(app_dir, root, snap)
    ctx: _F09Ctx = (root, snap, {})
    state: dict[str, int] = {}
    for n in (m for m in sorted(mod_paths) if m in ("app.security", "app.ai") or m.startswith(("app.security.", "app.ai."))):
        if state.get(n, 0) == 0 and (dfs_err := _dfs_f09(n, mod_paths, state, ctx)) is not None:
            return dfs_err
    return None


def _check_one_escape_ceiling(key: str, val: int, baseline: dict[str, object], tcb_set: frozenset[str]) -> str | None:
    parts = key.split("|", 2)
    if len(parts) == 3 and parts[1] in tcb_set:
        return f"TCB zero-debt escape violated: {key} {val} > 0" if val > 0 else None
    prev = baseline.get(key, 0)
    limit = prev if isinstance(prev, int) and not isinstance(prev, bool) else 0
    return f"escape ceiling exceeded: {key} {val} > {limit}" if val > limit else None


def _check_f10_escape_ceilings(root: Path) -> str | None:
    snap = _get_snapshot(root)
    if not snap.has_file("policy/diagnostic-baseline.json"):
        return "missing policy/diagnostic-baseline.json"
    raw_doc: object = json.loads(snap.text("policy/diagnostic-baseline.json"))
    baseline = _as_str_dict(raw_doc.get("counts") if _is_obj_dict(raw_doc) else None) or {}
    tcb_set = frozenset(TCB_ALL_FILES)
    counts = collect_escapes(root, snap.escape_texts(tcb_set), parse_fn=functools.partial(_parse_rel_py, root))
    for key, val in sorted(counts.items()):
        if (err := _check_one_escape_ceiling(key, val, baseline, tcb_set)) is not None:
            return err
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


def _ci_load_yaml(target_root: Path) -> tuple[ModuleType, type[Exception]]:
    return _load_pyyaml(target_root)


def _check_workflow_yaml_hygiene(text: str, rel: str, *, target_root: Path = ROOT) -> str | None:
    return _F11C_MOD.check_workflow_yaml_hygiene(text, rel, target_root, _ci_load_yaml, (_ci_f11_if, _ci_f11_script))


def _check_composite_actions(root: Path) -> str | None:
    return _F11C_MOD.check_composite_actions(root, _ci_collect_actions, _ci_load_yaml, (_ci_f11_if, _ci_f11_script))


def _check_f11_ci_no_exit_masking(root: Path) -> str | None:
    if (shadow_err := _check_no_local_yaml_shadow(root)) is not None:
        return shadow_err
    wf_dir = root / ".github" / "workflows"
    if wf_dir.is_symlink() or not wf_dir.is_dir():
        return "missing or symlinked .github/workflows directory"
    workflows, dir_err = _F11C_MOD._validate_workflow_dir_entries(root, wf_dir)
    if dir_err:
        return dir_err
    raw_by_rel, wf_err = _F11C_MOD.load_and_check_workflows(root, workflows, _ci_load_yaml, (_ci_f11_if, _ci_f11_script))
    return wf_err or _check_composite_actions(root) or _F11C_MOD._check_workflow_hashes(root, raw_by_rel)


def _check_f12_no_unreferenced_ai_security_exports(root: Path) -> str | None:
    return _f12_check_fn(root, _parse_py, _ACTIVE_SNAPSHOT.get(root.resolve()))


def _check_f13_code_shape_and_signature_ceilings(root: Path) -> str | None:
    return _check_f13(_get_snapshot(root), root.resolve(), _AST_CACHE)


def _check_f14_file_line_ratchet(root: Path) -> str | None:
    return _check_f14(_get_snapshot(root), root.resolve())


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
    ("F14_file_line_ratchet", _check_f14_file_line_ratchet),
)


@contextmanager
def _pause_gc() -> Generator[None, None, None]:
    was_on = gc.isenabled()
    if was_on:
        gc.disable()
    try:
        yield
    finally:
        if was_on:
            gc.enable()


def _run_all_rules(target: Path) -> list[str]:
    failures: list[str] = []
    for rule_id, fn in RULES:
        if (err := fn(target)) is not None:
            failures.append(f"FAIL {rule_id}: {err}")
        else:
            print(f"PASS {rule_id}")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    target = parser.parse_args().root.resolve()
    _AST_CACHE.clear()
    _ACTIVE_SNAPSHOT.clear()
    t0 = time.monotonic()
    with _pause_gc():
        _ACTIVE_SNAPSHOT[target] = RepoSnapshot.load(target)
        try:
            failures = _run_all_rules(target)
        finally:
            _ACTIVE_SNAPSHOT.clear()
            _AST_CACHE.clear()
    elapsed = time.monotonic() - t0
    if failures:
        print("\n".join(failures))
        print(f"FITNESS_FAILED count={len(failures)} elapsed={elapsed:.3f}s")
        return 1
    print(f"FITNESS_PASSED rules={len(RULES)} elapsed={elapsed:.3f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
