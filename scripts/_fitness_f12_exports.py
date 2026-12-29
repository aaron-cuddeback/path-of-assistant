"""F12 reachability graph, import-wave parsing, and unused-export check."""

from __future__ import annotations

import ast
import importlib.util
import re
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
_is_obj_dict = _FC.is_obj_dict
_push_ast_children = _FC.push_ast_children

_IMP = _FC.load_sib(__file__, "_fitness_f12_imports.py", "_poa_fitness_f12_imports")
_module_from_rel = _IMP._module_from_rel
_collect_f12_candidates = _IMP._collect_f12_candidates
_collect_py_files_and_mods = _IMP._collect_py_files_and_mods
_extract_file_imports = _IMP._extract_file_imports
_propagate_reexports = _IMP._propagate_reexports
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


def _resolve_attr_candidate(cur: ast.Attribute, alias_map: dict[str, str], resolved_sym: dict[tuple[str, str], tuple[str, str]]) -> tuple[str, str] | None:
    chain = _attr_chain(cur.value)
    if chain is None:
        return None
    chain = chain.removeprefix("backend.")
    resolved_mod = alias_map.get(chain)
    if resolved_mod is None and "." in chain:
        head, rest = chain.split(".", 1)
        if head in alias_map:
            resolved_mod = f"{alias_map[head]}.{rest}"
    return resolved_sym.get((resolved_mod, cur.attr)) if resolved_mod is not None else None


def _record_candidate_edge(target_cand: tuple[str, str] | None, owner: tuple[str, str] | None, roots: set[tuple[str, str]], edges: dict[tuple[str, str], set[tuple[str, str]]]) -> None:
    if target_cand is None:
        return
    if owner is None:
        roots.add(target_cand)
    elif owner != target_cand:
        edges.setdefault(owner, set()).add(target_cand)


type _F12Ctx = tuple[dict[tuple[str, str], tuple[str, int]], dict[str, tuple[str, str]], dict[str, str], dict[tuple[str, str], tuple[str, str]], set[str]]
type _F12State = tuple[dict[tuple[str, str], tuple[str, int]], dict[str, dict[str, tuple[str, str]]], dict[str, dict[str, str]], dict[tuple[str, str], tuple[str, str]]]
type _F12Graph = tuple[set[tuple[str, str]], dict[tuple[str, str], set[tuple[str, str]]]]


def _resolve_load_candidate(cur: ast.Name | ast.Attribute, mod: str, context: _F12Ctx) -> tuple[str, str] | None:
    candidates, sym_map, alias_map, resolved_sym, local_priv = context
    if isinstance(cur, ast.Attribute):
        return _resolve_attr_candidate(cur, alias_map, resolved_sym)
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


def _priv_assign_name(stmt: ast.stmt) -> str | None:
    if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
        return None
    tgt = stmt.targets[0]
    if not isinstance(tgt, ast.Name) or not tgt.id.startswith("_"):
        return None
    return None if isinstance(stmt.value, ast.Call) else tgt.id


def _file_may_reference_candidates(
    mod: str,
    mod_sets: tuple[set[str], set[str]],
    maps: tuple[dict[str, tuple[str, str]], dict[str, str]],
    resolved_sym: dict[tuple[str, str], tuple[str, str]],
) -> bool:
    cand_mods, target_mods = mod_sets
    if mod in cand_mods:
        return True
    sym_map, alias_map = maps
    if any(tgt in resolved_sym for tgt in sym_map.values()):
        return True
    return any(tm == vm or tm.startswith(vm + ".") for vm in alias_map.values() for tm in target_mods)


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


def _scan_assign_stmt(stmt: ast.Assign, mod: str, context: _F12Ctx, graph: _F12Graph) -> bool:
    if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
        return False
    name = stmt.targets[0].id
    if (mod, name) in context[0] or _priv_assign_name(stmt) is not None:
        _scan_scope(stmt.value, (mod, (mod, name)), context, graph)
        return True
    return False


def _scan_file_tree(tree: ast.Module, mod: str, context: _F12Ctx, graph: _F12Graph) -> None:
    candidates = context[0]
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and (mod, stmt.name) in candidates:
            _scan_cand_def_stmt(stmt, mod, context, graph)
        elif not (isinstance(stmt, ast.Assign) and _scan_assign_stmt(stmt, mod, context, graph)):
            _scan_scope(stmt, (mod, None), context, graph)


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


def _is_test_py_file(rel: str, p: Path) -> bool:
    return p.name.startswith("test_") and "/tests/" in f"/{rel}"


def _build_f12_non_test_re(mods: set[str]) -> tuple[re.Pattern[bytes], re.Pattern[bytes]]:
    parts = b"|".join(re.escape(m.encode("utf-8")) for m in sorted(mods))
    wave_re = re.compile(
        rb"(?m)^[ \t]*(?:from\s+\.+\s+import\s*\(|from\s+(?:\.+|(?:backend\.)?app(?:\.(?:"
        + parts
        + rb"))?)\s+import\s*\(|(?:from|import)\b[^\n]*\b(?:"
        + parts
        + rb")\b)"
    )
    token_re = re.compile(rb"\b(?:" + parts + rb")\b|import\s+\*")
    return wave_re, token_re



def _decoded_f12_source(rel: str, raw: bytes, snap: object = None) -> str:
    raw_files: object = getattr(snap, "raw_files", None)
    text_fn: object = getattr(snap, "text", None)
    if _is_obj_dict(raw_files) and callable(text_fn) and raw_files.get(rel) is raw:
        txt = text_fn(rel)
        if isinstance(txt, str):
            return txt
    return raw.decode("utf-8", errors="ignore")


def _parse_f12_trees(
    py_files: list[tuple[str, Path, bytes]], known_mods: set[str], parse_fn: _ParseFn, snap: object = None,
) -> tuple[list[tuple[str, str, ast.Module]], dict[str, dict[str, tuple[str, str]]], dict[str, dict[str, str]]]:
    file_sym_imports: dict[str, dict[str, tuple[str, str]]] = {}
    file_aliases: dict[str, dict[str, str]] = {}
    parsed_trees: list[tuple[str, str, ast.Module]] = []
    for rel, p, raw in py_files:
        mod = _module_from_rel(rel)
        tree = parse_fn(_decoded_f12_source(rel, raw, snap), str(p))
        parsed_trees.append((rel, mod, tree))
        file_sym_imports[rel], file_aliases[rel] = _extract_file_imports(tree, mod, rel.endswith("/__init__.py"), known_mods)
    return parsed_trees, file_sym_imports, file_aliases


def _format_unused_exports(
    candidates: dict[tuple[str, str], tuple[str, int]],
    live: set[tuple[str, str]],
) -> str | None:
    unused = sorted((rel, lineno, key[1]) for key, (rel, lineno) in candidates.items() if key not in live)
    if not unused:
        return None
    return "; ".join(
        f"{rel}:{lineno}: {rel}::{name} is unreferenced "
        "(delete the unused helper or add it to ALLOWED_EXPORT_HELPERS with a caller justification)"
        for rel, lineno, name in unused
    )


_REL_FROM_RE = re.compile(rb"(?m)^[ \t]*from\s+(?:\.+|(?:backend\.)?app)\s+import\b")


def _batch_wants_file(
    mod: str,
    raw: bytes,
    sets: tuple[set[str], set[str]],
    patterns: tuple[re.Pattern[bytes], re.Pattern[bytes]],
) -> bool:
    cand_mods, active_pkgs = sets
    wave_re, token_re = patterns
    if mod in cand_mods:
        return True
    if wave_re.search(raw) is not None and token_re.search(raw) is not None:
        return True
    return any(mod == p or mod.startswith(p + ".") for p in active_pkgs) and _REL_FROM_RE.search(raw) is not None


def _select_f12_non_test_batch(
    non_test_files: list[tuple[str, Path, bytes]],
    parsed_rels: set[str],
    sets: tuple[set[str], set[str]],
    patterns: tuple[re.Pattern[bytes], re.Pattern[bytes]],
) -> list[tuple[str, Path, bytes]]:
    return [
        item
        for item in non_test_files
        if item[0] not in parsed_rels and _batch_wants_file(_module_from_rel(item[0]), item[2], sets, patterns)
    ]


def _add_mod_parts(mod: str, active_mods: set[str], active_pkgs: set[str]) -> None:
    if not mod:
        return
    active_mods.update(p for p in mod.split(".") if p and p not in ("app", "backend"))
    active_pkgs.add(mod)
    if "." in mod:
        active_pkgs.add(mod.rsplit(".", 1)[0])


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
    while True:
        batch = _select_f12_non_test_batch(non_test_files, parsed_rels, (cand_mods, active_pkgs), _build_f12_non_test_re(active_mods))
        if not batch:
            break
        parsed_rels.update(it[0] for it in batch)
        b_trees, b_sym, b_alias = _parse_f12_trees(batch, known_mods, parse_fn, snap)
        parsed_trees.extend(b_trees)
        file_sym_imports.update(b_sym)
        file_aliases.update(b_alias)
        resolved_sym = _propagate_reexports(candidates, parsed_trees, file_sym_imports, priv_state[0])
        if _add_active_priv_mods(parsed_trees, (candidates, file_sym_imports, file_aliases, resolved_sym), (active_mods, active_pkgs), priv_state):
            resolved_sym = _propagate_reexports(candidates, parsed_trees, file_sym_imports, priv_state[0])
        for m, _ in resolved_sym:
            _add_mod_parts(m, active_mods, active_pkgs)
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
    item: tuple[str, str, ast.Module], state: _F12State, active_sets: tuple[set[str], set[str]], priv_state: tuple[set[tuple[str, str]], dict[str, set[str]]],
) -> bool:
    rel, mod, tree = item
    candidates, file_sym_imports, file_aliases, resolved_sym = state
    active_mods, active_pkgs = active_sets
    active_priv, local_defs = priv_state
    rel_defs = local_defs.setdefault(rel, set())
    ctx: _F12Ctx = (candidates, file_sym_imports.get(rel, {}), file_aliases.get(rel, {}), resolved_sym, rel_defs)
    changed = False
    for stmt in tree.body:
        name = _priv_assign_name(stmt)
        if name is None or not isinstance(stmt, ast.Assign) or (mod, name) in candidates or name in rel_defs:
            continue
        if _expr_refs_active(stmt.value, mod, ctx):
            rel_defs.add(name)
            active_priv.add((mod, name))
            _add_mod_parts(mod, active_mods, active_pkgs)
            changed = True
    return changed


def _add_active_priv_mods(
    trees: list[tuple[str, str, ast.Module]], state: _F12State, active_sets: tuple[set[str], set[str]], priv_state: tuple[set[tuple[str, str]], dict[str, set[str]]],
) -> bool:
    ever = False
    while any(_record_active_priv_from_tree(it, state, active_sets, priv_state) for it in trees):
        ever = True
    return ever


def _collect_local_priv_defs(
    trees_to_scan: list[tuple[str, str, ast.Module]], candidates: dict[tuple[str, str], tuple[str, int]],
) -> tuple[dict[str, set[str]], set[tuple[str, str]]]:
    local_defs: dict[str, set[str]] = {}
    owners: set[tuple[str, str]] = set()
    for rel, mod, tree in trees_to_scan:
        names = {n for stmt in tree.body if (n := _priv_assign_name(stmt)) is not None and (mod, n) not in candidates}
        if names:
            local_defs[rel] = names
            owners.update((mod, n) for n in names)
    return local_defs, owners


def _scan_f12_trees(trees_to_scan: list[tuple[str, str, ast.Module]], cand_mods: set[str], state: _F12State, graph: _F12Graph) -> None:
    candidates, file_sym_imports, file_aliases, _resolved_sym = state
    local_defs, priv_owners = _collect_local_priv_defs(trees_to_scan, candidates)
    resolved_sym = _propagate_reexports(candidates, trees_to_scan, file_sym_imports, priv_owners)
    target_mods = {m for m, _ in resolved_sym}
    for rel, mod, tree in trees_to_scan:
        maps = (file_sym_imports.get(rel, {}), file_aliases.get(rel, {}))
        if _file_may_reference_candidates(mod, (cand_mods, target_mods), maps, resolved_sym):
            _scan_file_tree(tree, mod, (candidates, maps[0], maps[1], resolved_sym, local_defs.get(rel, set())), graph)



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
