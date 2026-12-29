"""F12 reachability graph, import-wave parsing, and unused-export check."""

from __future__ import annotations

import ast
import importlib.util
from collections import deque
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
_push_ast_children = _FC.push_ast_children

_IMP = _FC.load_sib(__file__, "_fitness_f12_imports.py", "_poa_fitness_f12_imports")
_WAV = _FC.load_sib(__file__, "_fitness_f12_waves.py", "_poa_fitness_f12_waves")
_collect_f12_candidates = _IMP._collect_f12_candidates
_collect_py_files_and_mods = _IMP._collect_py_files_and_mods
_propagate_reexports = _IMP._propagate_reexports
_is_test_py_file = _IMP._is_test_py_file
_format_unused_exports = _IMP._format_unused_exports
_propagate_mod_reexports = _IMP._propagate_mod_reexports
_resolve_mod_chain = _IMP._resolve_mod_chain
_mod_reaches = _WAV._mod_reaches
_build_f12_non_test_re = _WAV._build_f12_non_test_re
_parse_f12_trees = _WAV._parse_f12_trees
_select_f12_non_test_batch = _WAV._select_f12_non_test_batch
_add_mod_parts = _WAV._add_mod_parts
_activate_reexp_mods = _WAV._activate_reexp_mods
_ParseFn = Callable[[str, str], ast.Module]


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


def _resolve_attr_candidate(
    cur: ast.Attribute,
    alias_map: dict[str, str],
    resolved_sym: dict[tuple[str, str], tuple[str, str]],
    sym_map: dict[str, tuple[str, str]] | None = None,
    resolved_mods: dict[tuple[str, str], str] | None = None,
) -> tuple[str, str] | None:
    chain = _attr_chain(cur.value)
    if chain is None:
        return None
    resolved_mod = _resolve_mod_chain(
        chain.removeprefix("backend."), sym_map or {}, alias_map, resolved_mods or {},
    )
    return resolved_sym.get((resolved_mod, cur.attr)) if resolved_mod is not None else None


def _record_candidate_edge(target_cand: tuple[str, str] | None, owner: tuple[str, str] | None, roots: set[tuple[str, str]], edges: dict[tuple[str, str], set[tuple[str, str]]]) -> None:
    if target_cand is None:
        return
    if owner is None:
        roots.add(target_cand)
    elif owner != target_cand:
        edges.setdefault(owner, set()).add(target_cand)


type _F12Ctx = tuple[
    dict[tuple[str, str], tuple[str, int]],
    dict[str, tuple[str, str]],
    dict[str, str],
    dict[tuple[str, str], tuple[str, str]],
    set[str],
    dict[tuple[str, str], str],
]
type _F12State = tuple[dict[tuple[str, str], tuple[str, int]], dict[str, dict[str, tuple[str, str]]], dict[str, dict[str, str]], dict[tuple[str, str], tuple[str, str]]]
type _F12Graph = tuple[set[tuple[str, str]], dict[tuple[str, str], set[tuple[str, str]]]]


def _resolve_load_candidate(cur: ast.Name | ast.Attribute, mod: str, context: _F12Ctx) -> tuple[str, str] | None:
    candidates, sym_map, alias_map, resolved_sym, local_priv, resolved_mods = context
    if isinstance(cur, ast.Attribute):
        return _resolve_attr_candidate(cur, alias_map, resolved_sym, sym_map, resolved_mods)
    if (mod, cur.id) in candidates or cur.id in local_priv:
        return (mod, cur.id)
    mapped = sym_map.get(cur.id)
    return resolved_sym.get(mapped) if mapped is not None else None


def _is_f12_bool_const(expr: ast.expr, value: bool) -> bool:
    return isinstance(expr, ast.Constant) and expr.value is value


_F12_AST_FIELDS: dict[type[ast.AST], tuple[str, ...]] = {}


def _push_if_live_children(stmt: ast.If, stack: list[ast.AST]) -> None:
    stack.append(stmt.test)
    if not _is_f12_bool_const(stmt.test, False):
        stack.extend(stmt.body)
    if not _is_f12_bool_const(stmt.test, True):
        stack.extend(stmt.orelse)


def _scan_scope(node: ast.AST, scope: tuple[str, tuple[str, str] | None], context: _F12Ctx, graph: _F12Graph) -> None:
    mod, owner = scope
    roots, edges = graph
    stack: list[ast.AST] = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.If):
            _push_if_live_children(cur, stack)
            continue
        if isinstance(cur, (ast.Name, ast.Attribute)) and isinstance(cur.ctx, ast.Load):
            _record_candidate_edge(_resolve_load_candidate(cur, mod, context), owner, roots, edges)
        _push_ast_children(cur, stack, _F12_AST_FIELDS)


def _priv_assign_names(stmt: ast.stmt) -> list[str]:
    if isinstance(stmt, ast.Assign):
        return _priv_plain_assign_names(stmt)
    if isinstance(stmt, ast.AnnAssign):
        return _priv_ann_assign_names(stmt)
    return []


def _priv_plain_assign_names(stmt: ast.Assign) -> list[str]:
    if isinstance(stmt.value, ast.Call) or not stmt.targets:
        return []
    if all(isinstance(t, ast.Name) and t.id.startswith("_") for t in stmt.targets):
        return [t.id for t in stmt.targets if isinstance(t, ast.Name)]
    return []


def _priv_ann_assign_names(stmt: ast.AnnAssign) -> list[str]:
    if stmt.value is None or isinstance(stmt.value, ast.Call):
        return []
    if isinstance(stmt.target, ast.Name) and stmt.target.id.startswith("_"):
        return [stmt.target.id]
    return []


def _iter_branch_stmts(stmt: ast.If | ast.Try | ast.TryStar) -> list[ast.stmt]:
    if isinstance(stmt, ast.If):
        out: list[ast.stmt] = []
        if not _is_f12_bool_const(stmt.test, False):
            out.extend(stmt.body)
        if not _is_f12_bool_const(stmt.test, True):
            out.extend(stmt.orelse)
        return out
    out = list(stmt.body)
    for h in stmt.handlers:
        out.extend(h.body)
    out.extend(stmt.orelse)
    out.extend(stmt.finalbody)
    return out


def _iter_top_stmts(stmts: list[ast.stmt]) -> list[ast.stmt]:
    found: list[ast.stmt] = []
    stack = list(reversed(stmts))
    while stack:
        stmt = stack.pop()
        if isinstance(stmt, (ast.If, ast.Try, ast.TryStar)):
            stack.extend(reversed(_iter_branch_stmts(stmt)))
        else:
            found.append(stmt)
    return found


def _file_may_reference_candidates(
    mod: str,
    mod_sets: tuple[set[str], set[str]],
    maps: tuple[dict[str, tuple[str, str]], dict[str, str]],
    resolved_sym: dict[tuple[str, str], tuple[str, str]],
    resolved_mods: dict[tuple[str, str], str],
) -> bool:
    cand_mods, target_mods = mod_sets
    if mod in cand_mods:
        return True
    sym_map, alias_map = maps
    if any(tgt in resolved_sym or tgt in resolved_mods for tgt in sym_map.values()):
        return True
    all_targets = target_mods | {owner for (owner, _name), tgt in resolved_mods.items() if _mod_reaches(tgt, target_mods)}
    return any(_mod_reaches(vm, all_targets) for vm in alias_map.values())


def _scan_cand_def_stmt(stmt: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef, mod: str, context: _F12Ctx, graph: _F12Graph) -> None:
    owner_scope = (mod, (mod, stmt.name))
    for dec in stmt.decorator_list:
        _scan_scope(dec, (mod, None), context, graph)
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        _scan_scope(stmt.args, owner_scope, context, graph)
        if stmt.returns is not None:
            _scan_scope(stmt.returns, owner_scope, context, graph)
    else:
        for base in stmt.bases:
            _scan_scope(base, owner_scope, context, graph)
        for kw in stmt.keywords:
            _scan_scope(kw.value, owner_scope, context, graph)
    for child in stmt.body:
        _scan_scope(child, owner_scope, context, graph)


def _cand_assign_target(stmt: ast.Assign | ast.AnnAssign, mod: str, candidates: dict[tuple[str, str], tuple[str, int]]) -> str | None:
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        name = stmt.targets[0].id
        return name if (mod, name) in candidates else None
    return None


def _scan_assign_like_stmt(stmt: ast.Assign | ast.AnnAssign, mod: str, context: _F12Ctx, graph: _F12Graph) -> bool:
    priv_names = _priv_assign_names(stmt)
    if priv_names and stmt.value is not None:
        if isinstance(stmt, ast.AnnAssign):
            _scan_scope(stmt.annotation, (mod, None), context, graph)
        for name in priv_names:
            _scan_scope(stmt.value, (mod, (mod, name)), context, graph)
        return True
    cand_name = _cand_assign_target(stmt, mod, context[0])
    if cand_name is not None and stmt.value is not None:
        _scan_scope(stmt.value, (mod, (mod, cand_name)), context, graph)
        return True
    return False


def _scan_try_stmt(stmt: ast.Try | ast.TryStar, mod: str, context: _F12Ctx, graph: _F12Graph) -> None:
    for handler in stmt.handlers:
        if handler.type is not None:
            _scan_scope(handler.type, (mod, None), context, graph)
    _scan_stmt_list(_iter_branch_stmts(stmt), mod, context, graph)


def _scan_single_top_stmt(stmt: ast.stmt, mod: str, context: _F12Ctx, graph: _F12Graph) -> None:
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return
    if isinstance(stmt, ast.If):
        _scan_scope(stmt.test, (mod, None), context, graph)
        _scan_stmt_list(_iter_branch_stmts(stmt), mod, context, graph)
    elif isinstance(stmt, (ast.Try, ast.TryStar)):
        _scan_try_stmt(stmt, mod, context, graph)
    elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and (mod, stmt.name) in context[0]:
        _scan_cand_def_stmt(stmt, mod, context, graph)
    elif isinstance(stmt, (ast.Assign, ast.AnnAssign)) and _scan_assign_like_stmt(stmt, mod, context, graph):
        return
    else:
        _scan_scope(stmt, (mod, None), context, graph)


def _scan_stmt_list(stmts: list[ast.stmt], mod: str, context: _F12Ctx, graph: _F12Graph) -> None:
    for stmt in stmts:
        _scan_single_top_stmt(stmt, mod, context, graph)


def _reachable_candidates(
    roots: set[tuple[str, str]],
    edges: dict[tuple[str, str], set[tuple[str, str]]],
) -> set[tuple[str, str]]:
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
    return live


def _parse_non_test_waves(
    candidates: dict[tuple[str, str], tuple[str, int]], non_test_files: list[tuple[str, Path, bytes]],
    cand_mods: set[str], known_mods: set[str], parse_fn: _ParseFn, snap: object = None,
) -> tuple[list[tuple[str, str, ast.Module]], dict[str, dict[str, tuple[str, str]]], dict[str, dict[str, str]], dict[tuple[str, str], tuple[str, str]]]:
    active_mods: set[str] = {"ai", "security"}
    active_pkgs: set[str] = set()
    for m in cand_mods:
        _add_mod_parts(m, active_mods, active_pkgs)
    parsed_rels: set[str] = set()
    parsed_trees: list[tuple[str, str, ast.Module]] = []
    file_sym_imports: dict[str, dict[str, tuple[str, str]]] = {}
    file_aliases: dict[str, dict[str, str]] = {}
    resolved_sym: dict[tuple[str, str], tuple[str, str]] = {}
    priv_state: tuple[set[tuple[str, str]], dict[str, set[str]]] = (set(), {})
    while batch := _select_f12_non_test_batch(non_test_files, parsed_rels, (cand_mods, active_pkgs), _build_f12_non_test_re(active_mods)):
        parsed_rels.update(it[0] for it in batch)
        b_trees, b_sym, b_alias = _parse_f12_trees(batch, known_mods, parse_fn, snap)
        parsed_trees.extend(b_trees)
        file_sym_imports.update(b_sym)
        file_aliases.update(b_alias)
        resolved_sym = _propagate_reexports(candidates, parsed_trees, file_sym_imports, priv_state[0])
        resolved_mods = _propagate_mod_reexports(parsed_trees, file_sym_imports, file_aliases)
        if _add_active_priv_mods(parsed_trees, (candidates, file_sym_imports, file_aliases, resolved_sym), resolved_mods, (active_mods, active_pkgs), priv_state):
            resolved_sym = _propagate_reexports(candidates, parsed_trees, file_sym_imports, priv_state[0])
        target_mods = set(cand_mods) | {m for m, _ in resolved_sym}
        for m in target_mods:
            _add_mod_parts(m, active_mods, active_pkgs)
        _activate_reexp_mods(resolved_mods, target_mods, active_mods, active_pkgs)
    return parsed_trees, file_sym_imports, file_aliases, resolved_sym


def _expr_refs_active(expr: ast.AST, mod: str, ctx: _F12Ctx) -> bool:
    stack: list[ast.AST] = [expr]
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.Name, ast.Attribute)) and isinstance(cur.ctx, ast.Load) and _resolve_load_candidate(cur, mod, ctx) is not None:
            return True
        _push_ast_children(cur, stack, _F12_AST_FIELDS)
    return False


def _record_active_priv_from_tree(
    item: tuple[str, str, ast.Module], state: _F12State, resolved_mods: dict[tuple[str, str], str],
    active_sets: tuple[set[str], set[str]], priv_state: tuple[set[tuple[str, str]], dict[str, set[str]]],
) -> bool:
    rel, mod, tree = item
    candidates, file_sym_imports, file_aliases, resolved_sym = state
    active_mods, active_pkgs = active_sets
    active_priv, local_defs = priv_state
    rel_defs = local_defs.setdefault(rel, set())
    ctx: _F12Ctx = (candidates, file_sym_imports.get(rel, {}), file_aliases.get(rel, {}), resolved_sym, rel_defs, resolved_mods)
    changed = False
    for stmt in _iter_top_stmts(tree.body):
        names = [n for n in _priv_assign_names(stmt) if (mod, n) not in candidates and n not in rel_defs]
        if not names or not isinstance(stmt, (ast.Assign, ast.AnnAssign)) or stmt.value is None:
            continue
        if _expr_refs_active(stmt.value, mod, ctx):
            rel_defs.update(names)
            active_priv.update((mod, n) for n in names)
            _add_mod_parts(mod, active_mods, active_pkgs)
            changed = True
    return changed


def _add_active_priv_mods(
    trees: list[tuple[str, str, ast.Module]], state: _F12State, resolved_mods: dict[tuple[str, str], str],
    active_sets: tuple[set[str], set[str]], priv_state: tuple[set[tuple[str, str]], dict[str, set[str]]],
) -> bool:
    ever = False
    while any(_record_active_priv_from_tree(it, state, resolved_mods, active_sets, priv_state) for it in trees):
        ever = True
    return ever


def _collect_local_priv_defs(
    trees_to_scan: list[tuple[str, str, ast.Module]], candidates: dict[tuple[str, str], tuple[str, int]],
) -> tuple[dict[str, set[str]], set[tuple[str, str]]]:
    local_defs: dict[str, set[str]] = {}
    owners: set[tuple[str, str]] = set()
    for rel, mod, tree in trees_to_scan:
        names = {n for stmt in _iter_top_stmts(tree.body) for n in _priv_assign_names(stmt) if (mod, n) not in candidates}
        if names:
            local_defs[rel] = names
            owners.update((mod, n) for n in names)
    return local_defs, owners


def _scan_f12_trees(trees_to_scan: list[tuple[str, str, ast.Module]], cand_mods: set[str], state: _F12State, graph: _F12Graph) -> None:
    candidates, file_sym_imports, file_aliases, _resolved_sym = state
    local_defs, priv_owners = _collect_local_priv_defs(trees_to_scan, candidates)
    resolved_sym = _propagate_reexports(candidates, trees_to_scan, file_sym_imports, priv_owners)
    resolved_mods = _propagate_mod_reexports(trees_to_scan, file_sym_imports, file_aliases)
    target_mods = {m for m, _ in resolved_sym}
    for rel, mod, tree in trees_to_scan:
        maps = (file_sym_imports.get(rel, {}), file_aliases.get(rel, {}))
        if _file_may_reference_candidates(mod, (cand_mods, target_mods), maps, resolved_sym, resolved_mods):
            _scan_stmt_list(tree.body, mod, (candidates, maps[0], maps[1], resolved_sym, local_defs.get(rel, set()), resolved_mods), graph)


def check_f12(root: Path, parse_fn: _ParseFn, snap: object = None) -> str | None:
    candidates, cand_mods = _collect_f12_candidates(root, parse_fn)
    if not candidates:
        return None
    py_files, known_mods = _collect_py_files_and_mods(root, cand_mods, snap)
    non_test_files = [item for item in py_files if not _is_test_py_file(item[0], item[1])]
    parsed_trees, file_sym_imports, file_aliases, resolved_sym = _parse_non_test_waves(
        candidates, non_test_files, cand_mods, known_mods, parse_fn, snap
    )
    roots: set[tuple[str, str]] = set()
    edges: dict[tuple[str, str], set[tuple[str, str]]] = {k: set() for k in candidates}
    _scan_f12_trees(parsed_trees, cand_mods, (candidates, file_sym_imports, file_aliases, resolved_sym), (roots, edges))
    return _format_unused_exports(candidates, _reachable_candidates(roots, edges))
