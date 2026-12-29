from __future__ import annotations

import ast
import functools
import importlib.util
import os
import re
from collections import Counter
from collections.abc import Callable, Mapping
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

PY_SUP_RE = re.compile(
    r"#[ \t]*(?:(?:ruff|flake8):[ \t]*)?noqa\b"
    r"|#[ \t]*(?:type|pyright):[ \t]*ignore\b"
    r"|#[ \t]*pyright:[ \t]*(?:basic|standard|report\w+[ \t]*=[ \t]*false)\b"
    r"|#[ \t]*mypy:[ \t]*ignore-errors\b",
    re.IGNORECASE,
)

TCB_PYTHON_FILES: tuple[str, ...] = (
    "backend/app/ai/__init__.py",
    "backend/app/ai/mcp_chat.py",
    "backend/app/pob_engine/__init__.py",
    "backend/app/pob_engine/worker.py",
    "backend/app/security/__init__.py",
    "backend/app/security/_os_keyrings.py",
    "backend/app/security/env_scrub.py",
    "backend/app/security/http_guard.py",
    "backend/app/security/pob_sandbox.py",
    "backend/app/security/secret_store.py",
    "backend/app/security/updater_guard.py",
    "installer/build_release.py",
    "scripts/_call_contracts_index.py",
    "scripts/_escape_scan.py",
    "scripts/_fitness_ci_evasions.py",
    "scripts/_fitness_common.py",
    "scripts/_fitness_exec_evasions.py",
    "scripts/_fitness_f03_aliases.py",
    "scripts/_fitness_f03_exec.py",
    "scripts/_fitness_f11_ci.py",
    "scripts/_fitness_f11_pipefail.py",
    "scripts/_fitness_f11_shell.py",
    "scripts/_fitness_f11_yaml.py",
    "scripts/_fitness_f12_exports.py",
    "scripts/_fitness_f12_imports.py",
    "scripts/_fitness_f12_waves.py",
    "scripts/_fitness_file_size.py",
    "scripts/_fitness_security_rules.py",
    "scripts/_fitness_shape.py",
    "scripts/check_call_contracts.py",
    "scripts/check_diagnostic_ratchet.py",
    "scripts/fitness_checks.py",
)
TCB_ALL_FILES: tuple[str, ...] = (
    *TCB_PYTHON_FILES,
    "backend/app/pob_engine/capability_jail.lua",
)
_SKIP_WALK_DIRS = frozenset({".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".hypothesis", "node_modules", ".git"})
_TS_SUFFIXES = (".ts", ".tsx", ".mts", ".cts")
_TS_SUP_RE = re.compile(r"@ts-(?:ignore|expect-error|nocheck)|eslint-disable|biome-ignore|oxlint-disable")
_TS_BLOCK_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
_TS_LINE_COMMENT_RE = re.compile(r"(?m)//[^\n]*")
_TS_STR_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'')
_TS_CAST_RE = re.compile(r"\bas\s+any\b|\bas\s+unknown\s+as\b|<\s*any\s*>")
_TS_NN_RE = re.compile(r"[A-Za-z0-9_\)\]][ \t]*!(?=[.\[\(;,\)\}]|$)")


def _prune_skip_dirs(dirnames: list[str]) -> None:
    dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_WALK_DIRS)


def _matching_files(dirpath: str, filenames: list[str], suffixes: tuple[str, ...]) -> list[Path]:
    dp = Path(dirpath)
    return [dp / fname for fname in sorted(filenames) if fname.lower().endswith(suffixes)]


def _walk_suffixes(base: Path, suffixes: tuple[str, ...]) -> list[Path]:
    if not base.is_dir():
        return []
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(base):
        _prune_skip_dirs(dirnames)
        out.extend(_matching_files(dirpath, filenames, suffixes))
    return out


def _collect_python_targets(root: Path) -> list[Path]:
    py_set: set[Path] = set(_walk_suffixes(root / "backend", (".py",)))
    for rel in TCB_ALL_FILES:
        cand = root / rel
        if cand.is_file():
            py_set.add(cand)
    return sorted(py_set)


def _read_rel_text(root: Path, p: Path) -> tuple[str, str]:
    return p.relative_to(root).as_posix(), p.read_text(encoding="utf-8", errors="ignore")


def _record_from_aliases(node: ast.ImportFrom, any_names: set[str], cast_names: set[str]) -> None:
    if node.module not in ("typing", "typing_extensions"):
        return
    for al in node.names:
        bound = al.asname or al.name
        if al.name == "Any":
            any_names.add(bound)
        elif al.name == "cast":
            cast_names.add(bound)


def _record_typing_aliases(node: ast.AST, any_names: set[str], cast_names: set[str], typing_mods: set[str]) -> None:
    if isinstance(node, ast.Import):
        typing_mods.update((al.asname or al.name) for al in node.names if al.name in ("typing", "typing_extensions"))
    elif isinstance(node, ast.ImportFrom):
        _record_from_aliases(node, any_names, cast_names)


def _collect_typing_aliases(nodes: list[ast.AST]) -> tuple[set[str], set[str], set[str]]:
    any_names: set[str] = {"Any"}
    cast_names: set[str] = {"cast"}
    typing_mods: set[str] = {"typing", "typing_extensions"}
    for node in nodes:
        _record_typing_aliases(node, any_names, cast_names, typing_mods)
    return any_names, cast_names, typing_mods


def _is_typing_attr(node: ast.AST, typing_mods: set[str], names: set[str]) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in typing_mods
        and node.attr in names
    )


def _count_aliased_typing_imports(node: ast.AST) -> int:
    if not (isinstance(node, ast.ImportFrom) and node.module in ("typing", "typing_extensions")):
        return 0
    return sum(1 for al in node.names if al.name in ("Any", "cast") and al.asname is not None)


def _is_bare_cast_call(node: ast.AST, cast_names: set[str]) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in cast_names


def _is_bare_any_load(node: ast.AST, any_names: set[str]) -> bool:
    return isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in any_names


def _node_any_or_cast_hits(node: ast.AST, any_names: set[str], cast_names: set[str], typing_mods: set[str]) -> int:
    hits = _count_aliased_typing_imports(node)
    if _is_bare_cast_call(node, cast_names) or _is_typing_attr(node, typing_mods, {"Any", "cast"}) or _is_bare_any_load(node, any_names):
        hits += 1
    return hits


_PY_ANY_RE = re.compile(r"""(?<!["'])\bAny\b(?!["'])""")
_PY_CAST_RE = re.compile(r"cast\s*\(|\.cast\b|\bimport\b[^\n]*\bcast\b")
_PY_TYPING_MULTILINE_CAST_RE = re.compile(r"\bfrom\s+typing(?:_extensions)?\s+import\s*\([^)]*\bcast\b", re.S)
_TYPING_LEAF = (ast.Constant, ast.Load, ast.Store, ast.Del, ast.alias)
_TYPING_KEEP = (ast.Import, ast.ImportFrom, ast.Call, ast.Attribute, ast.Name)
_CHILD_FIELDS: dict[type[ast.AST], tuple[str, ...]] = {}


def _py_typing_nodes(tree: ast.Module) -> list[ast.AST]:
    found: list[ast.AST] = []
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, _TYPING_KEEP):
            found.append(node)
        if not isinstance(node, _TYPING_LEAF):
            _FC.push_ast_children(node, stack, _CHILD_FIELDS)
    return found


def _needs_py_any_ast(text: str) -> bool:
    if "Any" in text and _PY_ANY_RE.search(text) is not None:
        return True
    if "cast" not in text:
        return False
    if _PY_CAST_RE.search(text) is not None:
        return True
    return "from typing" in text and _PY_TYPING_MULTILINE_CAST_RE.search(text) is not None


def _count_py_any_or_cast_ast(rel: str, text: str, parse_fn: Callable[[str, str], ast.Module] | None = None) -> int:
    if not _needs_py_any_ast(text):
        return 0
    try:
        tree = parse_fn(text, rel) if parse_fn is not None else ast.parse(text, filename=rel)
    except SyntaxError:
        return 0
    nodes = _py_typing_nodes(tree)
    any_names, cast_names, typing_mods = _collect_typing_aliases(nodes)
    return sum(_node_any_or_cast_hits(node, any_names, cast_names, typing_mods) for node in nodes)


def _count_py_suppressions(text: str) -> int:
    low = text.lower()
    if "noqa" not in low and "ignore" not in low and "pyright" not in low and "mypy" not in low:
        return 0
    return len(PY_SUP_RE.findall(text))


def _scan_python_text(
    rel: str, text: str, _tcb_py_set: frozenset[str], counts: Counter[str],
    parse_fn: Callable[[str, str], ast.Module] | None = None,
) -> None:
    sup_hits = _count_py_suppressions(text)
    if sup_hits:
        counts[f"escape|{rel}|py_suppression"] += sup_hits
    if rel.endswith(".py"):
        any_hits = _count_py_any_or_cast_ast(rel, text, parse_fn)
        if any_hits:
            counts[f"escape|{rel}|py_any_or_cast"] += any_hits


def _count_ts_sup_lines(text: str) -> int:
    low = text.lower()
    if "@ts-" not in low and "disable" not in low and "biome-ignore" not in low:
        return 0
    return len(_TS_SUP_RE.findall(low))


_TS_AS_ANY_RE = re.compile(r"as\s+any\b")
_TS_AS_UNK_RE = re.compile(r"as\s+unknown\s+as\b")
_TS_ANGLE_ANY_RE = re.compile(r"<\s*any\s*>")
_TS_CAST_HINT_RULES = (("any", _TS_AS_ANY_RE), ("any", _TS_ANGLE_ANY_RE), ("unknown", _TS_AS_UNK_RE))


def _has_ts_cast_hint(low: str) -> bool:
    return any(tok in low and pat.search(low) is not None for tok, pat in _TS_CAST_HINT_RULES)


def _count_ts_cast_hits(text: str) -> int:
    low = text.lower()
    if "any" not in low and "unknown" not in low:
        return 0
    if "/*" not in text and not _has_ts_cast_hint(low):
        return 0
    no_block = _TS_BLOCK_COMMENT_RE.sub(" ", text) if "/*" in text else text
    if not _has_ts_cast_hint(no_block.lower()):
        return 0
    no_comments = _TS_LINE_COMMENT_RE.sub("", no_block) if "//" in no_block else no_block
    return len(_TS_CAST_RE.findall(_TS_STR_RE.sub('""', no_comments).lower()))


def _line_has_ts_nn(ln: str) -> bool:
    if "!" not in ln:
        return False
    cleaned = _TS_STR_RE.sub('""', _TS_LINE_COMMENT_RE.sub("", ln))
    cln = cleaned.replace("!==", "").replace("!=", "")
    return "!" in cln and _TS_NN_RE.search(cln) is not None


def _count_ts_nn_lines(text: str) -> int:
    if "!" not in text:
        return 0
    body = _TS_BLOCK_COMMENT_RE.sub(" ", text) if "/*" in text else text
    return sum(1 for ln in body.splitlines() if _line_has_ts_nn(ln))


def _scan_ts_text(rel: str, text: str, counts: Counter[str]) -> None:
    for kind, hits in (
        ("ts_suppression", _count_ts_sup_lines(text)),
        ("ts_unsafe_cast", _count_ts_cast_hits(text)),
        ("ts_non_null", _count_ts_nn_lines(text)),
    ):
        if hits:
            counts[f"escape|{rel}|{kind}"] += hits


def _is_preloaded_py_target(rel: str, tcb_all_set: frozenset[str]) -> bool:
    return (rel.startswith("backend/") and rel.endswith(".py")) or rel in tcb_all_set


def _is_preloaded_ts_target(rel: str) -> bool:
    return rel.startswith("frontend/src/") and rel.lower().endswith(_TS_SUFFIXES)


def _entries_from_preloaded(
    preloaded: Mapping[str, str],
    tcb_all_set: frozenset[str],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    py_entries: list[tuple[str, str]] = []
    ts_entries: list[tuple[str, str]] = []
    for rel in sorted(preloaded):
        if _is_preloaded_py_target(rel, tcb_all_set):
            py_entries.append((rel, preloaded[rel]))
        elif _is_preloaded_ts_target(rel):
            ts_entries.append((rel, preloaded[rel]))
    return py_entries, ts_entries


def collect_escapes(
    root: Path, preloaded: Mapping[str, str] | None = None, *, parse_fn: Callable[[str, str], ast.Module] | None = None
) -> Counter[str]:
    counts: Counter[str] = Counter()
    tcb_py_set = frozenset(TCB_PYTHON_FILES)
    if preloaded is not None:
        py_entries, ts_entries = _entries_from_preloaded(preloaded, frozenset(TCB_ALL_FILES))
    else:
        reader = functools.partial(_read_rel_text, root)
        py_entries = list(map(reader, _collect_python_targets(root)))
        ts_entries = list(map(reader, sorted(_walk_suffixes(root / "frontend" / "src", _TS_SUFFIXES))))
    for rel, text in py_entries:
        _scan_python_text(rel, text, tcb_py_set, counts, parse_fn)
    for rel, text in ts_entries:
        _scan_ts_text(rel, text, counts)
    return counts
