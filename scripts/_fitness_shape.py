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
F13_LEGACY_SNAPSHOT: dict[str, tuple[str, int]] = {
    "backend/app/agent.py": ("5c71c32945562127", 29),
    "backend/app/ai/mcp_chat.py": ("4ae66ad5798475fd", 5),
    "backend/app/app_settings.py": ("a7619067269304ca", 1),
    "backend/app/build_guide.py": ("4877d4e4b9e6efb2", 7),
    "backend/app/client_log.py": ("82f0b2724f9f01c5", 4),
    "backend/app/item_compare.py": ("bd3eb4a2a70a9cda", 9),
    "backend/app/item_parser.py": ("3fd50fff3fb2f7cf", 6),
    "backend/app/item_ratings.py": ("27667e952a80d2ef", 2),
    "backend/app/item_text_table.py": ("9d466c6a4f8d4e18", 14),
    "backend/app/item_translate.py": ("1d5cdc4b44be16a1", 5),
    "backend/app/item_upgrades.py": ("fab1748dab820f0f", 3),
    "backend/app/item_value.py": ("461a2c63767378e5", 3),
    "backend/app/main.py": ("5b5677dcadcd3445", 27),
    "backend/app/mobalytics_parser.py": ("eb613e11c3c8ccbf", 10),
    "backend/app/passive_respec.py": ("060e41bd23e7ec5b", 14),
    "backend/app/passive_tree.py": ("7b67c29bb9634e67", 11),
    "backend/app/pob_details.py": ("3bdabb5435b314ca", 8),
    "backend/app/pob_engine/worker.py": ("526fe79bd82aa59e", 3),
    "backend/app/pob_gems.py": ("2d4325688dc36949", 2),
    "backend/app/pob_parser.py": ("4f84ddc30c12c919", 28),
    "backend/app/rune_advice.py": ("f94ea73017dd5b4d", 5),
    "backend/app/security/pob_sandbox.py": ("8b7b251554afbe37", 7),
    "backend/app/sessions.py": ("b19845d00564fd19", 7),
    "backend/app/squire.py": ("6e4eb2d5ec0f31fe", 13),
    "backend/app/support_advice.py": ("4768933bb904f0e6", 3),
    "backend/app/tools/equip_compared.py": ("2f31fa81eabe7cae", 1),
    "backend/app/tools/trade.py": ("bf4097893068daa5", 17),
    "backend/app/tools/trade_price.py": ("613472f08b741f70", 12),
    "backend/app/tools/wiki.py": ("15619a612b9c479b", 5),
    "backend/app/weapon_dps.py": ("a40b737231923cb0", 1),
    "backend/app/weighted_trade.py": ("5dd1579cad25655f", 2),
    "backend/evals/run_eval.py": ("854219d33b8f3a46", 6),
    "backend/mcp_server.py": ("d6cd4dc58b7f29b2", 3),
    "backend/overlay_app.py": ("b3519e405faf0577", 11),
    "backend/scripts/poe2_tool.py": ("212a9d4d1b5b31ff", 3),
    "backend/scripts/update_gem_passive_text.py": ("556d53edc83ceb4a", 2),
    "backend/scripts/update_item_translations.py": ("5b0184318865fbe7", 3),
    "backend/scripts/update_tree.py": ("36b4e89c618cfc23", 7),
    "backend/scripts/update_weapon_bases.py": ("d6d2635f1e480a1c", 2),
    "backend/tests/test_overlay_equip.py": ("c2d973271f69584c", 2),
    "backend/tests/test_passive_respec.py": ("cca9c8fbf2af8d8b", 7),
    "backend/tests/test_passive_tree.py": ("75f12f5423ddd3ca", 1),
    "backend/tests/test_pob_engine.py": ("9807868683882ed3", 3),
    "backend/tests/test_pob_sandbox.py": ("80f355618126b417", 2),
}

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


def _expr_nesting_depth(root_expr: ast.AST, base_depth: int) -> int:
    best = base_depth
    stack: list[tuple[ast.AST, int]] = [(root_expr, base_depth)]
    while stack:
        cur, depth = stack.pop()
        if isinstance(cur, _F13_NESTED_SCOPE_NODES):
            continue
        next_depth = _next_expr_depth(cur, depth)
        best = max(best, next_depth)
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
        f"({scalars}/{typed} scalar/str; group related scalars into a frozen @dataclass or make trailing flags keyword-only after '*')"
    )


def _check_fn_ccn_violation(rel: str, fn: _FuncNode, ccn: int) -> str | None:
    if ccn <= F13_MAX_CCN:
        return None
    return (
        f"{rel}:{fn.lineno}: {fn.name} has CCN {ccn} > ceiling {F13_MAX_CCN} "
        "(extract a focused helper or replace the if/elif chain with a dispatch table)"
    )


def _check_fn_nesting_violation(rel: str, fn: _FuncNode, fn_src: str) -> str | None:
    if len(_F13_NEST_KW_RE.findall(fn_src)) <= F13_MAX_NESTING:
        return None
    nesting = _measure_fn_nesting(fn, has_ternary=" else " in fn_src)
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
    fn_src = "\n".join(lines[fn.lineno - 1 : end_ln])
    ccn = _fn_ccn_if_needed(fn, fn_src, span)
    checks = (
        _check_fn_ccn_violation(rel, fn, ccn),
        _check_fn_nesting_violation(rel, fn, fn_src),
        _check_fn_nloc_violation(rel, fn, lines, (span, ccn)),
        _check_fn_signature_ceiling(rel, fn),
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
        depth += _BRACKET_DELTA.get(ch, 0)
        if depth == 0:
            return commas
        commas += int(ch == "," and depth == 1)
    return F13_MAX_POS_PARAMS


def _def_param_comma_bound(chunk: str) -> int:
    open_idx = chunk.find("(")
    return F13_MAX_POS_PARAMS if open_idx < 0 else _count_balanced_commas(chunk[open_idx:])


def _blank_triple_quotes(match: re.Match[str]) -> str:
    return "\n" * match.group(0).count("\n")


def _distinct_code_indents(stripped: str) -> int:
    return len({len(ln) - len(ln.lstrip()) for ln in stripped.splitlines() if _is_counted_code_line(ln)})


def _chunk_may_exceed_nesting(stripped: str) -> bool:
    if len(_F13_NEST_KW_RE.findall(stripped)) <= F13_MAX_NESTING:
        return False
    if " else " in stripped or _F13_INLINE_SUITE_RE.search(stripped) is not None:
        return True
    return _distinct_code_indents(stripped) > F13_MAX_NESTING + 1


def _body_chunk_exceeds_bounds(stripped: str) -> bool:
    if stripped.count("def ") > 1 or stripped.count("\n") > F13_MAX_NLOC:
        return True
    return len(_F13_BRANCH_KW_RE.findall(stripped)) >= F13_MAX_CCN or _chunk_may_exceed_nesting(stripped)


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
    violations: list[str] = []
    for start_idx, end_idx in spans:
        raw_chunk = "\n".join(lines[start_idx:end_idx])
        try:
            chunk_tree = ast.parse(raw_chunk, filename=filename)
        except SyntaxError:
            return None
        if start_idx:
            ast.increment_lineno(chunk_tree, start_idx)
        violations.extend(_scan_f13_tree(rel, chunk_tree, lines))
    return violations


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
