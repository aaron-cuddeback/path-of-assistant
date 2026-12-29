"""F13 code-shape ceiling checks shared by scripts/fitness_checks.py."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from scripts import _fitness_common as _FC
else:
    _FC_SPEC = importlib.util.spec_from_file_location("_poa_fc", Path(__file__).resolve().with_name("_fitness_common.py"))
    if _FC_SPEC is None or _FC_SPEC.loader is None:
        raise RuntimeError("Missing _fitness_common.py")
    _FC = importlib.util.module_from_spec(_FC_SPEC)
    _FC_SPEC.loader.exec_module(_FC)
_is_obj_list = _FC.is_obj_list

F13_MAX_CCN = 8
F13_MAX_NESTING = 3
F13_MAX_NLOC = 59
F13_NLOC_CCN_FLOOR = 3
F13_ENFORCED_PREFIXES = (
    "backend/app/", "backend/mcp_server.py", "backend/overlay_app.py", "backend/scripts/",
    "backend/evals/", "scripts/", "installer/", ".agents/", "tests/",
)
F13_LEGACY_SNAPSHOT: dict[str, tuple[str, int]] = {}
_F13_NESTED_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_F13_BRANCH_NODES = (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.match_case)
_F13_BRANCH_KW_RE = re.compile(r"\b(?:if|elif|for|while|except|case|and|or)\b")
_F13_NEST_KW_RE = re.compile(r"\b(?:if|for|while|with|try|match)\b")
_F13_TERNARY_ELSE_RE = re.compile(r"\belse\b(?!\s*:)")
_F13_CTRL_LINE_RE = re.compile(r"^[ \t]*(?:(?:async[ \t]+)?(?:for|with)\b|if\b|while\b|try\b|match\b)")
_F13_INLINE_SUITE_RE = re.compile(r"\b(?:if|for|while|with|try|match)\b[^:\n]*:[ \t]*[^#\s]")
_F13_LEAF_NODES = (ast.Constant, ast.Name, ast.Load, ast.Store, ast.Del, ast.alias)
_SHAPE_CHILD_FIELDS: dict[type[ast.AST], tuple[str, ...]] = {}
_FuncNode = ast.FunctionDef | ast.AsyncFunctionDef
_AstCache = dict[tuple[str, str], ast.Module]


class _SnapshotLike(Protocol):
    raw_files: Mapping[str, bytes]

    def text(self, rel: str) -> str: ...


def _shape_child_fields(node_cls: type[ast.AST]) -> tuple[str, ...]:
    if (fields := _SHAPE_CHILD_FIELDS.get(node_cls)) is None:
        fields = _SHAPE_CHILD_FIELDS[node_cls] = tuple(f for f in node_cls._fields if f != "ctx")
    return fields


def _push_shape_children(node: ast.AST, stack: list[ast.AST]) -> None:
    for fname in _shape_child_fields(type(node)):
        val: object = getattr(node, fname, None)
        if isinstance(val, ast.AST):
            stack.append(val)
        elif _is_obj_list(val):
            stack.extend(item for item in val if isinstance(item, ast.AST))


def _push_expr_children(cur: ast.AST, next_depth: int, stack: list[tuple[ast.AST, int]]) -> None:
    for fname in _shape_child_fields(type(cur)):
        val: object = getattr(cur, fname, None)
        if isinstance(val, ast.AST):
            stack.append((val, next_depth))
        elif _is_obj_list(val):
            stack.extend((item, next_depth) for item in val if isinstance(item, ast.AST))


def _node_ccn_delta(node: ast.AST) -> int:
    if isinstance(node, _F13_BRANCH_NODES):
        return 1
    if isinstance(node, ast.BoolOp):
        return len(node.values) - 1
    return len(node.ifs) if isinstance(node, ast.comprehension) else 0


def _measure_fn_ccn(fn: _FuncNode) -> int:
    ccn, stack = 1, list[ast.AST](fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, _F13_NESTED_SCOPE_NODES):
            continue
        ccn += _node_ccn_delta(node)
        if not isinstance(node, _F13_LEAF_NODES):
            _push_shape_children(node, stack)
    return ccn


def _expr_nesting_depth(root_expr: ast.AST, base_depth: int) -> int:
    best, stack = base_depth, [(root_expr, base_depth)]
    while stack:
        cur, depth = stack.pop()
        if isinstance(cur, _F13_NESTED_SCOPE_NODES):
            continue
        next_depth = depth + 1 if isinstance(cur, ast.IfExp) else depth
        best = max(best, next_depth)
        if not isinstance(cur, _F13_LEAF_NODES):
            _push_expr_children(cur, next_depth, stack)
    return best


def _is_elif_chain(stmt: ast.If) -> bool:
    return len(stmt.orelse) == 1 and isinstance(stmt.orelse[0], ast.If)


def _push_children(stack: list[tuple[ast.stmt, int]], children: tuple[ast.stmt, ...] | list[ast.stmt], depth: int) -> None:
    stack.extend((child, depth) for child in children)


def _push_if_nesting(stmt: ast.If, depth: int, stack: list[tuple[ast.stmt, int]], *, has_ternary: bool) -> int:
    next_depth = depth + 1
    _push_children(stack, stmt.body, next_depth)
    if _is_elif_chain(stmt):
        stack.append((stmt.orelse[0], depth))
    else:
        _push_children(stack, stmt.orelse, next_depth)
    return max(next_depth, _expr_nesting_depth(stmt.test, depth)) if has_ternary else next_depth


def _push_try_or_match_nesting(stmt: ast.Try | ast.TryStar | ast.Match, depth: int, stack: list[tuple[ast.stmt, int]]) -> int:
    next_depth = depth + 1
    if isinstance(stmt, ast.Match):
        for case in stmt.cases:
            _push_children(stack, case.body, next_depth)
        return next_depth
    _push_children(stack, (*stmt.body, *stmt.orelse, *stmt.finalbody), next_depth)
    for handler in stmt.handlers:
        _push_children(stack, handler.body, next_depth)
    return next_depth


def _push_loop_or_with_nesting(
    stmt: ast.For | ast.AsyncFor | ast.While | ast.With | ast.AsyncWith, depth: int, stack: list[tuple[ast.stmt, int]]
) -> int:
    next_depth = depth + 1
    stack.extend((child, next_depth) for child in stmt.body)
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        stack.extend((child, next_depth) for child in stmt.orelse)
    return next_depth


def _push_stmt_nesting(stmt: ast.stmt, depth: int, stack: list[tuple[ast.stmt, int]], *, has_ternary: bool) -> int:
    if isinstance(stmt, ast.If):
        return _push_if_nesting(stmt, depth, stack, has_ternary=has_ternary)
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
        return _push_loop_or_with_nesting(stmt, depth, stack)
    if isinstance(stmt, (ast.Try, ast.TryStar, ast.Match)):
        return _push_try_or_match_nesting(stmt, depth, stack)
    return _expr_nesting_depth(stmt, depth) if has_ternary else depth


def _measure_fn_nesting(fn: _FuncNode, *, has_ternary: bool = True) -> int:
    best = 0
    stack: list[tuple[ast.stmt, int]] = [(stmt, 0) for stmt in fn.body]
    while stack:
        stmt, depth = stack.pop()
        if isinstance(stmt, _F13_NESTED_SCOPE_NODES):
            continue
        best = max(best, _push_stmt_nesting(stmt, depth, stack, has_ternary=has_ternary))
    return best


def _is_str_expr_stmt(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def _docstring_line_span(fn: _FuncNode) -> tuple[int, int]:
    if not fn.body or not _is_str_expr_stmt(fn.body[0]):
        return 0, -1
    first = fn.body[0]
    return first.lineno, first.end_lineno or first.lineno


def _is_counted_code_line(raw_line: str) -> bool:
    stripped = raw_line.strip()
    return bool(stripped) and not stripped.startswith("#")


def _measure_fn_nloc(fn: _FuncNode, lines: list[str]) -> int:
    doc_span = _docstring_line_span(fn)
    end_line = min(len(lines), fn.end_lineno or fn.lineno)
    return sum(
        1
        for lineno in range(fn.lineno, end_line + 1)
        if not (doc_span[0] <= lineno <= doc_span[1]) and _is_counted_code_line(lines[lineno - 1])
    )


def _chunk_may_exceed_nesting(stripped: str) -> bool:
    if len(_F13_NEST_KW_RE.findall(stripped)) <= F13_MAX_NESTING:
        return False
    if "\\\n" in stripped or "\\\r\n" in stripped:
        return True
    if ":" in stripped and _F13_INLINE_SUITE_RE.search(stripped) is not None:
        return True
    ctrl_indents = {len(ln) - len(ln.lstrip()) for ln in stripped.splitlines() if _F13_CTRL_LINE_RE.match(ln)}
    ternary_ub = len(_F13_TERNARY_ELSE_RE.findall(stripped)) if "else" in stripped else 0
    return len(ctrl_indents) + ternary_ub > F13_MAX_NESTING


def _check_fn_ccn_violation(rel: str, fn: _FuncNode, ccn: int) -> str | None:
    if ccn <= F13_MAX_CCN:
        return None
    return f"{rel}:{fn.lineno}: {fn.name} has CCN {ccn} > ceiling {F13_MAX_CCN} (extract a focused helper or replace the if/elif chain with a dispatch table)"


def _check_fn_nesting_violation(rel: str, fn: _FuncNode, fn_src: str) -> str | None:
    if not _chunk_may_exceed_nesting(fn_src):
        return None
    nesting = _measure_fn_nesting(fn, has_ternary=("else" in fn_src and _F13_TERNARY_ELSE_RE.search(fn_src) is not None))
    if nesting <= F13_MAX_NESTING:
        return None
    return f"{rel}:{fn.lineno}: {fn.name} has nesting depth {nesting} > ceiling {F13_MAX_NESTING} (use early-return guard clauses or extract the inner loop/branch into a helper)"


def _check_fn_nloc_violation(rel: str, fn: _FuncNode, lines: list[str], span_ccn: tuple[int, int]) -> str | None:
    span, ccn = span_ccn
    if span <= F13_MAX_NLOC or ccn < F13_NLOC_CCN_FLOOR:
        return None
    nloc = _measure_fn_nloc(fn, lines)
    if nloc <= F13_MAX_NLOC:
        return None
    return f"{rel}:{fn.lineno}: {fn.name} has code lines {nloc} > ceiling {F13_MAX_NLOC} (split phases into focused helpers under 60 NLOC)"


def _fn_ccn_if_needed(fn: _FuncNode, fn_src: str, span: int) -> int:
    b_ub = len(_F13_BRANCH_KW_RE.findall(fn_src))
    return _measure_fn_ccn(fn) if (b_ub >= F13_MAX_CCN or (span > F13_MAX_NLOC and b_ub >= F13_NLOC_CCN_FLOOR - 1)) else 1


def _collect_fn_shape_violations(rel: str, fn: _FuncNode, lines: list[str]) -> list[str]:
    end_ln = min(len(lines), fn.end_lineno or fn.lineno)
    span, fn_src = end_ln - fn.lineno + 1, "\n".join(lines[fn.lineno - 1 : end_ln])
    ccn = _fn_ccn_if_needed(fn, fn_src, span)
    checks = (_check_fn_ccn_violation(rel, fn, ccn), _check_fn_nesting_violation(rel, fn, fn_src), _check_fn_nloc_violation(rel, fn, lines, (span, ccn)))
    return [err for err in checks if err is not None]


_STMT_CONTAINERS = (
    ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.If, ast.For,
    ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, ast.TryStar, ast.Match,
)


def _iter_child_stmts(node: ast.AST) -> list[ast.stmt]:
    out: list[ast.stmt] = []
    if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.With, ast.AsyncWith)):
        out.extend(node.body)
    elif isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While)):
        out.extend((*node.body, *node.orelse))
    elif isinstance(node, (ast.Try, ast.TryStar)):
        out.extend((*node.body, *node.orelse, *node.finalbody))
        for h in node.handlers:
            out.extend(h.body)
    elif isinstance(node, ast.Match):
        for case in node.cases:
            out.extend(case.body)
    return out


def _collect_module_functions(tree: ast.Module) -> list[_FuncNode]:
    fns, stack = list[_FuncNode](), list[ast.AST]([tree])
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fns.append(node)
        if isinstance(node, _STMT_CONTAINERS):
            stack.extend(_iter_child_stmts(node))
    fns.sort(key=lambda node: node.lineno)
    return fns


def _scan_f13_tree(rel: str, tree: ast.Module, lines: list[str]) -> list[str]:
    violations: list[str] = []
    for fn in _collect_module_functions(tree):
        violations.extend(_collect_fn_shape_violations(rel, fn, lines))
    return violations


def _get_or_parse(src: str, filename: str, ast_cache: _AstCache) -> ast.Module:
    key = (filename, src)
    if (cached := ast_cache.get(key)) is not None:
        return cached
    tree = ast_cache[key] = ast.parse(src, filename=filename)
    return tree


_F13_TOP_LINE_RE = re.compile(r"^(?:(?:async[ \t]+)?(?:def|for|with)\b|(?:class|if|while|try|match)\b|@)|;[ \t]*(?:async[ \t]+)?def\b")
_F13_START_CHARS = frozenset("adfcwitm@")


def _is_f13_span_start(line: str) -> bool:
    return bool(line) and (line[0] in _F13_START_CHARS or (";" in line and "def" in line)) and _F13_TOP_LINE_RE.match(line) is not None


def _split_f13_spans(lines: list[str]) -> list[tuple[int, int]]:
    starts, in_dec = list[int](), False
    for idx, line in enumerate(lines):
        if _is_f13_span_start(line):
            if not in_dec:
                starts.append(idx)
            in_dec = line[0] == "@"
        elif in_dec and line.strip():
            in_dec = False
    return list(zip(starts, [*starts[1:], len(lines)], strict=True)) if starts else []


def _span_fast_counts(chunk: str) -> tuple[int, int]:
    c_if, c_wh, c_or = chunk.count("if"), chunk.count("while"), chunk.count("or")
    fast_b = c_if + c_wh + chunk.count("except") + chunk.count("case") + chunk.count("and") + c_or
    fast_n = c_if + chunk.count("for") + c_wh + chunk.count("with") + chunk.count("try") + chunk.count("match")
    return fast_b, fast_n


def _span_needs_ccn_or_nloc(chunk: str, span_len: int) -> bool:
    b_ub = len(_F13_BRANCH_KW_RE.findall(chunk))
    return b_ub >= F13_MAX_CCN or (span_len > F13_MAX_NLOC and b_ub >= F13_NLOC_CCN_FLOOR - 1)


def _span_needs_ast(chunk: str, span_len: int) -> bool:
    if "def " not in chunk:
        return False
    fast_b, fast_n = _span_fast_counts(chunk)
    check_b = fast_b >= F13_MAX_CCN or (span_len > F13_MAX_NLOC and fast_b >= F13_NLOC_CCN_FLOOR - 1)
    if check_b and _span_needs_ccn_or_nloc(chunk, span_len):
        return True
    return fast_n > F13_MAX_NESTING and _chunk_may_exceed_nesting(chunk)


def _scan_f13_candidate_spans(rel: str, lines: list[str], spans: list[tuple[int, int]], filename: str) -> list[str] | None:
    sparse = [""] * len(lines)
    for start_idx, end_idx in spans:
        sparse[start_idx:end_idx] = lines[start_idx:end_idx]
    try:
        tree = ast.parse("\n".join(sparse), filename=filename)
    except SyntaxError:
        return None
    return _scan_f13_tree(rel, tree, lines)


def _check_f13_file(rel: str, src: str, filename: str, ast_cache: _AstCache) -> list[str]:
    if "def " not in src:
        return []
    cached = ast_cache.get((filename, src))
    lines = src.splitlines()
    if cached is not None:
        return _scan_f13_tree(rel, cached, lines)
    spans = [(s, e) for s, e in _split_f13_spans(lines) if _span_needs_ast("\n".join(lines[s:e]), e - s)]
    if not spans:
        return []
    res = _scan_f13_candidate_spans(rel, lines, spans, filename)
    return res if res is not None else _scan_f13_tree(rel, _get_or_parse(src, filename, ast_cache), lines)


def _is_f13_target_rel(rel: str, raw: bytes) -> bool:
    if not rel.endswith(".py") or not rel.startswith(F13_ENFORCED_PREFIXES):
        return False
    entry = F13_LEGACY_SNAPSHOT.get(rel)
    if entry is None:
        return True
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()[:16] != entry[0]


def _f13_file_ceiling(rel: str) -> int:
    legacy = F13_LEGACY_SNAPSHOT.get(rel)
    return legacy[1] if legacy is not None else 0


def _check_f13_symlinks(snap: _SnapshotLike) -> str | None:
    return _FC.check_py_symlinks(snap, F13_ENFORCED_PREFIXES, "F13")


def check_f13(snap: _SnapshotLike, root: Path, ast_cache: _AstCache) -> str | None:
    """Enforce F13 code-shape ceilings (CCN <= 8, nesting <= 3, NLOC <= 59) across snap."""
    sym_err = _check_f13_symlinks(snap)
    if sym_err is not None:
        return sym_err
    for rel in sorted(snap.raw_files):
        if not _is_f13_target_rel(rel, snap.raw_files[rel]):
            continue
        violations = _check_f13_file(rel, snap.text(rel), str(root / rel), ast_cache)
        ceiling = _f13_file_ceiling(rel)
        if len(violations) > ceiling:
            return f"{rel} exceeded code-shape ceiling ({len(violations)} > {ceiling}): {'; '.join(violations)}"
    return None

