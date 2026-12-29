"""F03 dynamic import, exec call-site counting, and ceiling checks."""

from __future__ import annotations

import ast
import importlib.util
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

__all__ = [
    "_BANNED_CLI_TOKENS", "_EXEC_CALL_CEILINGS", "_EXTRA_F03_FILES", "_F03_ALLOW_ENVIRON",
    "_scan_banned_tokens_in_file", "_scan_restricted_subprocess",
    "count_exec_call_sites", "count_exec_call_sites_text",
]

if TYPE_CHECKING:
    from scripts import _fitness_common as _FC
else:
    _FC_SPEC = importlib.util.spec_from_file_location("_poa_fc", Path(__file__).resolve().with_name("_fitness_common.py"))
    if _FC_SPEC is None or _FC_SPEC.loader is None:
        raise RuntimeError("Missing _fitness_common.py")
    _FC = importlib.util.module_from_spec(_FC_SPEC)
    _FC_SPEC.loader.exec_module(_FC)

_A = _FC.load_sib(__file__, "_fitness_f03_aliases.py", "_poa_fitness_f03_aliases")
_DYNAMIC_IMPORT_PREFIXES = _A._DYNAMIC_IMPORT_PREFIXES
_ExecAliases = _A._ExecAliases
_walk_ast_fast = _A._walk_ast_fast
_has_backslash_continuation = _A._has_backslash_continuation
_should_scan_exec_ast = _A._should_scan_exec_ast
_record_exec_import = _A._record_exec_import
_record_exec_import_from = _A._record_exec_import_from
_collect_ast_exec_inputs = _A._collect_ast_exec_inputs
_exec_ref_kind = _A._exec_ref_kind
_getattr_target = _A._getattr_target

_BANNED_CLI_TOKENS: tuple[str, ...] = (
    "--dangerously-skip-permissions", "--yolo", "--force", "--allow-all-tools",
    "--allow-all-urls", "--dangerously-allow-all", "OPENCODE_PERMISSION",
)
_EXTRA_F03_FILES: tuple[str, ...] = ("backend/mcp_server.py", "backend/evals/run_eval.py")
_EXEC_CALL_CEILINGS: dict[str, int] = {
    "backend/app/main.py": 1,
    "backend/app/pob_engine/__init__.py": 1,
    "backend/overlay_app.py": 1,
    "installer/build_release.py": 4,
    "scripts/check_diagnostic_ratchet.py": 3,
}
_F03_ALLOW_ENVIRON = frozenset({"backend/app/security/env_scrub.py", "backend/app/pob_engine/__init__.py", "backend/app/security/pob_sandbox.py"})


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
    out: tuple[set[tuple[int, int]], list[tuple[int, str]]],
) -> None:
    seen, hits = out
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
        _scan_exec_call(call, aliases, flags, (seen, hits))
    if flags[0]:
        for expr in value_roots:
            _collect_value_refs(expr, aliases, seen, hits)
    return sorted(hits)


_NONTOP_IMPORT_RE = re.compile(
    r"(?m)(?:^[ \t]+|[;:][ \t]*)(?:import\s+(?:[^\n#\\]|\\\r?\n)*\b(?:subprocess|os|posix|nt|asyncio|pty|importlib|builtins)\b|from\s+(?:subprocess|os|posix|nt|asyncio(?:\.subprocess)?|pty|importlib|builtins)\b)"
)


def _collect_top_aliases(tree: ast.Module) -> _ExecAliases:
    aliases = _ExecAliases()
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            _record_exec_import(stmt, aliases)
        elif isinstance(stmt, ast.ImportFrom):
            _record_exec_import_from(stmt, aliases)
    return aliases


def _scan_dyn_calls_only(tree: ast.Module, aliases: _ExecAliases) -> list[tuple[int, str]]:
    return _gather_exec_hits([n for n in _walk_ast_fast(tree, (ast.Call,)) if isinstance(n, ast.Call)], [], aliases, (False, True))

def _top_exec_fast_path(tree: ast.Module, text: str) -> list[tuple[int, str]] | None:
    if _has_backslash_continuation(text) or _NONTOP_IMPORT_RE.search(text) is not None:
        return None
    aliases = _collect_top_aliases(tree)
    aliases.prune_unused_os(text)
    aliases.prune_unused_asyncio(text)
    has_e, has_d = aliases.has_exec(), aliases.has_dyn_import(text)
    return [] if (not has_e and not has_d) else (_scan_dyn_calls_only(tree, aliases) if not has_e else None)

def count_exec_call_sites_text(filename: str, text: str, parse_fn: Callable[[str, str], ast.Module] = ast.parse) -> list[tuple[int, str]]:
    if not _should_scan_exec_ast(text):
        return []
    tree = parse_fn(text, filename)
    if (fast := _top_exec_fast_path(tree, text)) is not None:
        return fast
    aliases, calls, value_roots = _collect_ast_exec_inputs(tree)
    aliases.prune_unused_os(text)
    aliases.prune_unused_asyncio(text)
    flags = (aliases.has_exec(), aliases.has_dyn_import(text))
    return _gather_exec_hits(calls, value_roots, aliases, flags) if any(flags) else []


def count_exec_call_sites(py_path: Path, src: str | None = None, parse_fn: Callable[[str, str], ast.Module] = ast.parse) -> list[tuple[int, str]]:
    text = src if src is not None else py_path.read_text(encoding="utf-8", errors="ignore")
    return count_exec_call_sites_text(str(py_path), text, parse_fn)


def _scan_banned_tokens_in_file(src: str, rel: str) -> str | None:
    for tok in _BANNED_CLI_TOKENS:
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


def _scan_restricted_subprocess(root: Path, restricted: str, src: str | None, parse_fn: Callable[[str, str], ast.Module]) -> str | None:
    if src is None or ("subprocess" not in src and "create_subprocess_exec" not in src):
        return None
    for node in ast.walk(parse_fn(src, str(root / restricted))):
        if (err := _is_forbidden_subprocess_node(node, restricted)) is not None:
            return err
    return None
