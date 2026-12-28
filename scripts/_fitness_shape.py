"""F13 code-shape and signature-ceiling checks shared by scripts/fitness_checks.py."""

from __future__ import annotations

import ast
import hashlib
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol, TypeGuard

F13_MAX_CCN = 8
F13_MAX_NESTING = 3
F13_MAX_NLOC = 59
F13_NLOC_CCN_FLOOR = 3
F13_MAX_POS_PARAMS = 4
F13_MAX_CTOR_POS_PARAMS = 6
F13_SCALAR_TYPES = frozenset({"int", "str", "float", "bool", "bytes"})
F13_ENFORCED_PREFIXES = (
    "backend/app/",
    "backend/mcp_server.py",
    "backend/overlay_app.py",
    "backend/scripts/",
    "backend/evals/",
    "scripts/",
    "installer/",
    ".agents/",
    "tests/",
)
F13_LEGACY_SNAPSHOT: dict[str, tuple[str, int]] = {}

_F13_NESTED_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_F13_BRANCH_NODES = (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.match_case)
_F13_BRANCH_KW_RE = re.compile(r"\b(?:if|elif|for|while|except|case|and|or)\b")
_F13_NEST_KW_RE = re.compile(r"\b(?:if|for|while|with|try|match)\b")
_BRACKET_DELTA: dict[str, int] = {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}
_F13_METHOD_DECL_RE = re.compile(r"(?m)^    (?=(?:async\s+)?def\s+|class\s+|@[A-Za-z_])")
_F13_TRIPLE_STR_RE = re.compile(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'')
_F13_INLINE_SUITE_RE = re.compile(r"\b(?:if|for|while|with|try|match)\b[^:\n]*:[ \t]*[^#\s]")
_F13_TOP_LINE_RE = re.compile(
    r"^(?:(?:async\s+)?def\s+|class\s+|[A-Za-z_]\w*\s*[:=]|@[A-Za-z_]|if\s+__name__\b)"
)
_ScopeDefNode = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
_FuncNode = ast.FunctionDef | ast.AsyncFunctionDef
_AstCache = dict[tuple[str, str], ast.Module]


class _SnapshotLike(Protocol):
    raw_files: Mapping[str, bytes]

    def text(self, rel: str) -> str: ...


def _is_none_annotation(ann: ast.expr) -> bool:
    if isinstance(ann, ast.Constant):
        return ann.value is None
    return isinstance(ann, ast.Name) and ann.id == "None"


def _non_none_union_parts(ann: ast.BinOp) -> list[ast.expr]:
    return [part for part in (ann.left, ann.right) if not _is_none_annotation(part)]


def _is_f13_union_scalar(ann: ast.BinOp) -> bool:
    non_none = _non_none_union_parts(ann)
    return bool(non_none) and all(_is_f13_scalar_annotation(part) for part in non_none)


def _is_optional_subscript(ann: ast.expr | None) -> TypeGuard[ast.Subscript]:
    return isinstance(ann, ast.Subscript) and isinstance(ann.value, ast.Name) and ann.value.id == "Optional"


def _is_bitor_binop(ann: ast.expr | None) -> TypeGuard[ast.BinOp]:
    return isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr)


def _is_f13_scalar_annotation(ann: ast.expr | None) -> bool:
    if isinstance(ann, ast.Name):
        return ann.id in F13_SCALAR_TYPES
    if _is_bitor_binop(ann):
        return _is_f13_union_scalar(ann)
    if _is_optional_subscript(ann):
        return _is_f13_scalar_annotation(ann.slice)
    return False


def _node_ccn_delta(node: ast.AST) -> int:
    if isinstance(node, _F13_BRANCH_NODES):
        return 1
    if isinstance(node, ast.BoolOp):
        return len(node.values) - 1
    if isinstance(node, ast.comprehension):
        return len(node.ifs)
    return 0


def _measure_fn_ccn(fn: _FuncNode) -> int:
    ccn = 1
    stack: list[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, _F13_NESTED_SCOPE_NODES):
            continue
        ccn += _node_ccn_delta(node)
        stack.extend(ast.iter_child_nodes(node))
    return ccn


def _next_expr_depth(cur: ast.AST, depth: int) -> int:
    return depth + 1 if isinstance(cur, ast.IfExp) else depth


_F13_LEAF_NODES = (ast.Constant, ast.Name, ast.Load, ast.Store, ast.Del, ast.alias)


def _expr_nesting_depth(root_expr: ast.AST, base_depth: int) -> int:
    best = base_depth
    stack: list[tuple[ast.AST, int]] = [(root_expr, base_depth)]
    while stack:
        cur, depth = stack.pop()
        if isinstance(cur, _F13_NESTED_SCOPE_NODES):
            continue
        next_depth = _next_expr_depth(cur, depth)
        best = max(best, next_depth)
        if isinstance(cur, _F13_LEAF_NODES):
            continue
        stack.extend((child, next_depth) for child in ast.iter_child_nodes(cur))
    return best


def _is_elif_chain(stmt: ast.If) -> bool:
    return len(stmt.orelse) == 1 and isinstance(stmt.orelse[0], ast.If)


def _push_children(stack: list[tuple[ast.stmt, int]], children: tuple[ast.stmt, ...] | list[ast.stmt], depth: int) -> None:
    stack.extend((child, depth) for child in children)


def _push_if_nesting(
    stmt: ast.If,
    depth: int,
    stack: list[tuple[ast.stmt, int]],
    *,
    has_ternary: bool,
) -> int:
    next_depth = depth + 1
    _push_children(stack, stmt.body, next_depth)
    if _is_elif_chain(stmt):
        stack.append((stmt.orelse[0], depth))
    else:
        _push_children(stack, stmt.orelse, next_depth)
    return max(next_depth, _expr_nesting_depth(stmt.test, depth)) if has_ternary else next_depth


def _push_match_cases(stmt: ast.Match, next_depth: int, stack: list[tuple[ast.stmt, int]]) -> int:
    for case in stmt.cases:
        _push_children(stack, case.body, next_depth)
    return next_depth


def _push_try_or_match_nesting(
    stmt: ast.Try | ast.TryStar | ast.Match,
    depth: int,
    stack: list[tuple[ast.stmt, int]],
) -> int:
    next_depth = depth + 1
    if isinstance(stmt, ast.Match):
        return _push_match_cases(stmt, next_depth, stack)
    _push_children(stack, (*stmt.body, *stmt.orelse, *stmt.finalbody), next_depth)
    for handler in stmt.handlers:
        _push_children(stack, handler.body, next_depth)
    return next_depth


def _push_loop_or_with_nesting(
    stmt: ast.For | ast.AsyncFor | ast.While | ast.With | ast.AsyncWith,
    depth: int,
    stack: list[tuple[ast.stmt, int]],
) -> int:
    next_depth = depth + 1
    stack.extend((child, next_depth) for child in stmt.body)
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        stack.extend((child, next_depth) for child in stmt.orelse)
    return next_depth


def _stmt_fallback_depth(stmt: ast.stmt, depth: int, *, has_ternary: bool) -> int:
    return _expr_nesting_depth(stmt, depth) if has_ternary else depth


def _push_stmt_nesting(
    stmt: ast.stmt,
    depth: int,
    stack: list[tuple[ast.stmt, int]],
    *,
    has_ternary: bool,
) -> int:
    if isinstance(stmt, ast.If):
        return _push_if_nesting(stmt, depth, stack, has_ternary=has_ternary)
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
        return _push_loop_or_with_nesting(stmt, depth, stack)
    if isinstance(stmt, (ast.Try, ast.TryStar, ast.Match)):
        return _push_try_or_match_nesting(stmt, depth, stack)
    return _stmt_fallback_depth(stmt, depth, has_ternary=has_ternary)


def _measure_fn_nesting(fn: _FuncNode, *, has_ternary: bool = True) -> int:
    best = 0
    stack: list[tuple[ast.stmt, int]] = [(stmt, 0) for stmt in fn.body]
    while stack:
        stmt, depth = stack.pop()
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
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


def _is_nloc_line(lineno: int, doc_span: tuple[int, int], lines: list[str]) -> bool:
    return not (doc_span[0] <= lineno <= doc_span[1]) and _is_counted_code_line(lines[lineno - 1])


def _measure_fn_nloc(fn: _FuncNode, lines: list[str]) -> int:
    doc_span = _docstring_line_span(fn)
    end_line = min(len(lines), fn.end_lineno or fn.lineno)
    return sum(1 for lineno in range(fn.lineno, end_line + 1) if _is_nloc_line(lineno, doc_span, lines))


def _strip_receiver_arg(pos: list[ast.arg]) -> list[ast.arg]:
    return pos[1:] if (pos and pos[0].arg in ("self", "cls")) else pos


def _count_typed_args(pos: list[ast.arg]) -> int:
    return sum(1 for arg in pos if arg.annotation is not None)


def _count_scalar_args(pos: list[ast.arg]) -> int:
    return sum(1 for arg in pos if _is_f13_scalar_annotation(arg.annotation))


def _measure_positional_scalars(fn: _FuncNode) -> tuple[int, int, int]:
    pos = _strip_receiver_arg([*fn.args.posonlyargs, *fn.args.args])
    counted = max(0, len(pos) - len(fn.args.defaults))
    return counted, _count_scalar_args(pos), _count_typed_args(pos)


def _is_sig_exempt(rel: str, fn_name: str) -> bool:
    return rel.startswith(("tests/", "backend/tests/")) or fn_name.startswith("test_")


def _within_param_limit(counts: tuple[int, int, int], limit: int) -> bool:
    counted, scalars, typed = counts
    return counted <= limit or (typed > 0 and scalars * 2 <= typed)


def _check_fn_signature_ceiling(rel: str, fn: _FuncNode) -> str | None:
    if _is_sig_exempt(rel, fn.name):
        return None
    counts = _measure_positional_scalars(fn)
    limit = F13_MAX_CTOR_POS_PARAMS if fn.name == "__init__" else F13_MAX_POS_PARAMS
    if _within_param_limit(counts, limit):
        return None
    counted, scalars, typed = counts
    return (
        f"{rel}:{fn.lineno}: {fn.name} takes {counted} > ceiling {limit} positional parameters "
        f"({scalars}/{typed} scalar/str; group related scalars into a frozen @dataclass; "
        "do NOT insert bare '*' for keyword-only params on functions/methods with positional callers — check scripts/check_call_contracts.py)"
    )


def _check_fn_ccn_violation(rel: str, fn: _FuncNode, ccn: int) -> str | None:
    if ccn <= F13_MAX_CCN:
        return None
    return (
        f"{rel}:{fn.lineno}: {fn.name} has CCN {ccn} > ceiling {F13_MAX_CCN} "
        "(extract a focused helper or replace the if/elif chain with a dispatch table)"
    )


def _check_fn_nesting_violation(rel: str, fn: _FuncNode, fn_src: str) -> str | None:
    if not _chunk_may_exceed_nesting(fn_src):
        return None
    nesting = _measure_fn_nesting(
        fn,
        has_ternary=("else" in fn_src and _F13_TERNARY_ELSE_RE.search(fn_src) is not None),
    )
    if nesting <= F13_MAX_NESTING:
        return None
    return (
        f"{rel}:{fn.lineno}: {fn.name} has nesting depth {nesting} > ceiling {F13_MAX_NESTING} "
        "(use early-return guard clauses or extract the inner loop/branch into a helper)"
    )


def _check_fn_nloc_violation(rel: str, fn: _FuncNode, lines: list[str], span_ccn: tuple[int, int]) -> str | None:
    span, ccn = span_ccn
    if span <= F13_MAX_NLOC or ccn < F13_NLOC_CCN_FLOOR:
        return None
    nloc = _measure_fn_nloc(fn, lines)
    if nloc <= F13_MAX_NLOC:
        return None
    return (
        f"{rel}:{fn.lineno}: {fn.name} has code lines {nloc} > ceiling {F13_MAX_NLOC} "
        "(split phases into focused helpers under 60 NLOC)"
    )


def _fn_ccn_if_needed(fn: _FuncNode, fn_src: str, span: int) -> int:
    b_ub = len(_F13_BRANCH_KW_RE.findall(fn_src))
    if b_ub >= F13_MAX_CCN or (span > F13_MAX_NLOC and b_ub >= F13_NLOC_CCN_FLOOR - 1):
        return _measure_fn_ccn(fn)
    return 1


def _collect_fn_shape_violations(rel: str, fn: _FuncNode, lines: list[str]) -> list[str]:
    end_ln = min(len(lines), fn.end_lineno or fn.lineno)
    span = end_ln - fn.lineno + 1
    sig_err = _check_fn_signature_ceiling(rel, fn)
    fn_src = "\n".join(lines[fn.lineno - 1 : end_ln])
    ccn = _fn_ccn_if_needed(fn, fn_src, span)
    checks = (
        _check_fn_ccn_violation(rel, fn, ccn),
        _check_fn_nesting_violation(rel, fn, fn_src),
        _check_fn_nloc_violation(rel, fn, lines, (span, ccn)),
        sig_err,
    )
    return [err for err in checks if err is not None]


def _nested_scope_defs(body: list[ast.stmt]) -> list[_ScopeDefNode]:
    return [s for s in body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]


def _collect_module_functions(tree: ast.Module) -> list[_FuncNode]:
    fns: list[_FuncNode] = []
    stack: list[_ScopeDefNode] = _nested_scope_defs(tree.body)
    while stack:
        stmt = stack.pop()
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fns.append(stmt)
        stack.extend(_nested_scope_defs(stmt.body))
    fns.sort(key=lambda node: node.lineno)
    return fns


def _count_balanced_commas(tail: str) -> int:
    depth = 0
    commas = 0
    for ch in tail:
        if ch in "#\"'":
            return F13_MAX_POS_PARAMS
        depth += _BRACKET_DELTA.get(ch, 0)
        if depth == 0:
            return commas
        commas += int(ch == "," and depth == 1)
    return F13_MAX_POS_PARAMS


def _single_line_sig_commas(first_line: str) -> int | None:
    if first_line.count("(") != 1 or first_line.count(")") != 1 or any(ch in first_line for ch in "#\"'"):
        return None
    commas = first_line[: first_line.find(")") + 1].count(",")
    return commas if commas < F13_MAX_POS_PARAMS else None


def _def_param_comma_bound(chunk: str) -> int:
    open_idx = chunk.find("(")
    if open_idx < 0 or "[" in chunk[:open_idx]:
        return F13_MAX_POS_PARAMS
    nl_idx = chunk.find("\n", open_idx)
    first_line = chunk[open_idx : nl_idx if nl_idx > open_idx else len(chunk)]
    fast = _single_line_sig_commas(first_line)
    return fast if fast is not None else _count_balanced_commas(chunk[open_idx:])


def _blank_triple_quotes(match: re.Match[str]) -> str:
    return "\n" * match.group(0).count("\n")


_F13_CTRL_LINE_RE = re.compile(r"^[ \t]*(?:(?:async[ \t]+)?(?:for|with)\b|if\b|while\b|try\b|match\b)")
_F13_TERNARY_ELSE_RE = re.compile(r"\belse\b(?!\s*:)")


def _chunk_may_exceed_nesting(stripped: str) -> bool:
    if "\\\n" in stripped or "\\\r\n" in stripped:
        return True
    if ":" in stripped and _F13_INLINE_SUITE_RE.search(stripped) is not None:
        return True
    ctrl_indents = {len(ln) - len(ln.lstrip()) for ln in stripped.splitlines() if _F13_CTRL_LINE_RE.match(ln)}
    ternary_ub = len(_F13_TERNARY_ELSE_RE.findall(stripped)) if "else" in stripped else 0
    return len(ctrl_indents) + ternary_ub > F13_MAX_NESTING


def _body_chunk_exceeds_bounds(stripped: str) -> bool:
    if stripped.count("def ") > 1 or stripped.count("\n") > F13_MAX_NLOC:
        return True
    if len(stripped) >= 40 and len(_F13_BRANCH_KW_RE.findall(stripped)) >= F13_MAX_CCN:
        return True
    return _chunk_may_exceed_nesting(stripped)


def _def_chunk_needs_ast(stripped: str, *, check_sig: bool) -> bool:
    if not stripped.startswith(("def ", "async def ")):
        return stripped.startswith("class ")
    if _body_chunk_exceeds_bounds(stripped):
        return True
    return check_sig and _def_param_comma_bound(stripped) >= F13_MAX_POS_PARAMS


def _chunk_needs_ast(chunk: str, *, check_sig: bool) -> bool:
    stripped = chunk.lstrip()
    if stripped.startswith("class "):
        parts = _F13_METHOD_DECL_RE.split(chunk)[1:]
        return any(_def_chunk_needs_ast(part.lstrip(), check_sig=check_sig) for part in parts)
    return _def_chunk_needs_ast(stripped, check_sig=check_sig)


def _split_top_line_spans(masked_lines: list[str]) -> list[tuple[int, int]]:
    starts = [idx for idx, line in enumerate(masked_lines) if _F13_TOP_LINE_RE.match(line)]
    if not starts:
        return []
    ends = [*starts[1:], len(masked_lines)]
    return list(zip(starts, ends, strict=True))


def _scan_f13_tree(rel: str, tree: ast.Module, lines: list[str]) -> list[str]:
    violations: list[str] = []
    for fn in _collect_module_functions(tree):
        violations.extend(_collect_fn_shape_violations(rel, fn, lines))
    return violations


def _scan_f13_candidate_spans(
    rel: str,
    lines: list[str],
    spans: list[tuple[int, int]],
    filename: str,
) -> list[str] | None:
    sparse_lines = [""] * len(lines)
    for start_idx, end_idx in spans:
        sparse_lines[start_idx:end_idx] = lines[start_idx:end_idx]
    try:
        chunk_tree = ast.parse("\n".join(sparse_lines), filename=filename)
    except SyntaxError:
        return None
    return _scan_f13_tree(rel, chunk_tree, lines)


def _mask_triple_strings(src: str, lines: list[str]) -> list[str]:
    if '"""' not in src and "'''" not in src:
        return lines
    return _F13_TRIPLE_STR_RE.sub(_blank_triple_quotes, src).splitlines()


def _candidate_spans_for_source(src: str, lines: list[str], *, check_sig: bool) -> list[tuple[int, int]]:
    masked_lines = _mask_triple_strings(src, lines)
    return [
        (s, e)
        for s, e in _split_top_line_spans(masked_lines)
        if _chunk_needs_ast("\n".join(masked_lines[s:e]), check_sig=check_sig)
    ]


def _get_or_parse(src: str, filename: str, ast_cache: _AstCache) -> ast.Module:
    key = (filename, src)
    cached = ast_cache.get(key)
    if cached is not None:
        return cached
    tree = ast.parse(src, filename=filename)
    ast_cache[key] = tree
    return tree


def _check_f13_file(rel: str, src: str, filename: str, ast_cache: _AstCache) -> list[str]:
    lines = src.splitlines()
    cached = ast_cache.get((filename, src))
    if cached is not None:
        return _scan_f13_tree(rel, cached, lines)
    is_test = rel.startswith(("tests/", "backend/tests/"))
    cand_spans = _candidate_spans_for_source(src, lines, check_sig=not is_test)
    if not cand_spans:
        return []
    chunk_res = _scan_f13_candidate_spans(rel, lines, cand_spans, filename)
    return chunk_res if chunk_res is not None else _scan_f13_tree(rel, _get_or_parse(src, filename, ast_cache), lines)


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


def check_f13(snap: _SnapshotLike, root: Path, ast_cache: _AstCache) -> str | None:
    """Enforce F13 code-shape and signature ceilings across snap using shared ast_cache."""
    for rel in sorted(snap.raw_files):
        if not _is_f13_target_rel(rel, snap.raw_files[rel]):
            continue
        violations = _check_f13_file(rel, snap.text(rel), str(root / rel), ast_cache)
        ceiling = _f13_file_ceiling(rel)
        if len(violations) > ceiling:
            return f"{rel} exceeded code-shape ceiling ({len(violations)} > {ceiling}): {'; '.join(violations)}"
    return None
