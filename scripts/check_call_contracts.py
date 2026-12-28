"""Cross-module positional call-contract and export gate for backend/app."""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("backend/app", "backend/tests", "tests", "scripts", "installer")
SKIP_DIRS = frozenset({".venv", "__pycache__"})
_ADVICE = "do NOT insert bare '*' without updating callers or using a typed config"

type FuncSig = tuple[str, int, int]
type ClassInfo = tuple[str, int, dict[str, FuncSig]]
type ModuleInfo = tuple[str, set[str], dict[str, FuncSig], dict[str, ClassInfo], dict[str, tuple[str, str]]]
type ScopeBindings = tuple[dict[str, str], dict[str, tuple[str, FuncSig]], dict[str, ClassInfo], dict[str, ClassInfo]]
type ScanCtx = tuple[str, dict[str, ModuleInfo], list[str]]

def _norm_mod(mod: str) -> str:
    return "app" if mod == "backend.app" else (mod[8:] if mod.startswith("backend.app.") else mod)

def _is_protocol(base: ast.expr) -> bool:
    while isinstance(base, ast.Subscript):
        base = base.value
    return (isinstance(base, ast.Name) and base.id == "Protocol") or (isinstance(base, ast.Attribute) and base.attr == "Protocol")

def _pos_arity(fn: ast.FunctionDef | ast.AsyncFunctionDef, *, strip_self: bool) -> int | None:
    if fn.args.vararg is not None:
        return None
    total = len(fn.args.posonlyargs) + len(fn.args.args)
    return max(0, total - 1) if strip_self else total

def _index_class(stmt: ast.ClassDef, info: ModuleInfo) -> None:
    rel, exports, _, classes, _ = info
    exports.add(stmt.name)
    if any(_is_protocol(b) for b in stmt.bases):
        return
    methods: dict[str, FuncSig] = {}
    for item in stmt.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not (item.name.startswith("__") and item.name.endswith("__")):
            is_static = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in item.decorator_list)
            if (arity := _pos_arity(item, strip_self=not is_static)) is not None:
                methods[item.name] = (rel, item.lineno, arity)
    classes[stmt.name] = (rel, stmt.lineno, methods)

def _from_src(node: ast.ImportFrom, mod_name: str, is_pkg: bool) -> str:
    raw = _norm_mod(node.module or "")
    if node.level == 0:
        return raw
    base = mod_name.split(".") if is_pkg else mod_name.split(".")[:-1]
    prefix = base[: max(0, len(base) - (node.level - 1))]
    return ".".join([*prefix, raw]) if raw else ".".join(prefix)

def _index_import_from(node: ast.ImportFrom, mod_name: str, is_pkg: bool, info: ModuleInfo) -> None:
    src = _from_src(node, mod_name, is_pkg)
    is_app = src == "app" or src.startswith("app.")
    for alias in node.names:
        if alias.name != "*":
            bound = alias.asname or alias.name
            info[1].add(bound)
            if is_app:
                info[4][bound] = (src, alias.name)

def _index_value_export(stmt: ast.stmt, info: ModuleInfo) -> None:
    if isinstance(stmt, ast.TypeAlias):
        info[1].add(stmt.name.id)
    elif isinstance(stmt, ast.Import):
        info[1].update(a.asname or a.name.split(".", 1)[0] for a in stmt.names)
    elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        for tgt in stmt.targets if isinstance(stmt, ast.Assign) else (stmt.target,):
            info[1].update(n.id for n in ast.walk(tgt) if isinstance(n, ast.Name))

def _index_stmt(stmt: ast.stmt, mod_name: str, is_pkg: bool, info: ModuleInfo) -> None:
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        info[1].add(stmt.name)
        if (arity := _pos_arity(stmt, strip_self=False)) is not None:
            info[2][stmt.name] = (info[0], stmt.lineno, arity)
    elif isinstance(stmt, ast.ClassDef):
        _index_class(stmt, info)
    elif isinstance(stmt, ast.ImportFrom):
        _index_import_from(stmt, mod_name, is_pkg, info)
    else:
        _index_value_export(stmt, info)

def _build_repo_index(root: Path) -> dict[str, ModuleInfo]:
    app_dir, modules = root / "backend" / "app", dict[str, ModuleInfo]()
    if not app_dir.is_dir():
        return modules
    for path in sorted(app_dir.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        parts = list(path.relative_to(app_dir).with_suffix("").parts)
        is_pkg = bool(parts and parts[-1] == "__init__")
        mod_parts = parts[:-1] if is_pkg else parts
        mod_name = "app" if not mod_parts else "app." + ".".join(mod_parts)
        info: ModuleInfo = (path.relative_to(root).as_posix(), set(), {}, {}, {})
        for stmt in ast.parse(path.read_text(encoding="utf-8", errors="ignore"), filename=str(path)).body:
            _index_stmt(stmt, mod_name, is_pkg, info)
        modules[mod_name] = info
    return modules

def _resolve_sym(modules: dict[str, ModuleInfo], mod_name: str, sym: str, seen: set[tuple[str, str]]) -> tuple[FuncSig | None, ClassInfo | None]:
    if (mod_name, sym) in seen or mod_name not in modules:
        return None, None
    seen.add((mod_name, sym))
    _, _, funcs, classes, reexports = modules[mod_name]
    if sym in funcs:
        return funcs[sym], None
    if sym in classes:
        return None, classes[sym]
    return _resolve_sym(modules, reexports[sym][0], reexports[sym][1], seen) if sym in reexports else (None, None)

def _resolve_mod(expr: ast.expr, bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> str | None:
    if isinstance(expr, ast.Name):
        return bindings[0].get(expr.id)
    if isinstance(expr, ast.Attribute) and (parent := _resolve_mod(expr.value, bindings, modules)) is not None:
        return cand if (cand := f"{parent}.{expr.attr}") in modules else None
    return None

def _resolve_cls(expr: ast.expr | None, bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> ClassInfo | None:
    if isinstance(expr, ast.Name):
        return bindings[2].get(expr.id)
    if isinstance(expr, ast.Attribute) and (mod_name := _resolve_mod(expr.value, bindings, modules)) is not None:
        return _resolve_sym(modules, mod_name, expr.attr, set())[1]
    return None

def _bind_import(node: ast.Import, bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> None:
    for alias in node.names:
        norm = _norm_mod(alias.name)
        if norm == "app" or norm.startswith("app."):
            key = alias.asname or norm.split(".", 1)[0]
            if (target := norm if alias.asname else key) in modules:
                bindings[0][key] = target

def _bind_import_from(ctx: ScanCtx, node: ast.ImportFrom, bindings: ScopeBindings) -> None:
    if node.level != 0 or (src := _norm_mod(node.module or "")) not in ctx[1]:
        return
    for alias in node.names:
        if alias.name != "*":
            _bind_alias_from(ctx, node.lineno, src, alias, bindings)

def _bind_alias_from(ctx: ScanCtx, lineno: int, src: str, alias: ast.alias, bindings: ScopeBindings) -> None:
    caller_rel, modules, violations = ctx
    bound, submod = alias.asname or alias.name, f"{src}.{alias.name}"
    mod_rel, exports, _, _, _ = modules[src]
    if alias.name not in exports and submod not in modules:
        violations.append(f"{caller_rel}:{lineno}: missing export '{alias.name}' in {src} ({mod_rel}); {_ADVICE}")
    elif submod in modules and alias.name not in exports:
        bindings[0][bound] = submod
    else:
        fn_sig, cls_info = _resolve_sym(modules, src, alias.name, set())
        if fn_sig is not None:
            bindings[1][bound] = (submod, fn_sig)
        elif cls_info is not None:
            bindings[2][bound] = cls_info

def _check_pos_call(ctx: ScanCtx, call: ast.Call, target_name: str, sig: FuncSig) -> None:
    if any(isinstance(arg, ast.Starred) for arg in call.args) or len(call.args) <= sig[2]:
        return
    ctx[2].append(f"{ctx[0]}:{call.lineno}: call to {target_name}(...) passes {len(call.args)} positional args > max {sig[2]} defined at {sig[0]}:{sig[1]}; {_ADVICE}")

def _check_mod_call(ctx: ScanCtx, call: ast.Call, mod_name: str, sym: str) -> None:
    mod_rel, exports, _, _, _ = ctx[1][mod_name]
    if not (sym.startswith("__") and sym.endswith("__")) and sym not in exports and f"{mod_name}.{sym}" not in ctx[1]:
        ctx[2].append(f"{ctx[0]}:{call.lineno}: missing export '{sym}' in {mod_name} ({mod_rel}); {_ADVICE}")
    elif (fn_sig := _resolve_sym(ctx[1], mod_name, sym, set())[0]) is not None:
        _check_pos_call(ctx, call, f"{mod_name}.{sym}", fn_sig)

def _check_call(ctx: ScanCtx, call: ast.Call, bindings: ScopeBindings) -> None:
    if isinstance(call.func, ast.Name) and call.func.id in bindings[1]:
        _check_pos_call(ctx, call, *bindings[1][call.func.id])
    elif isinstance(call.func, ast.Attribute):
        if (mod_name := _resolve_mod(call.func.value, bindings, ctx[1])) is not None:
            _check_mod_call(ctx, call, mod_name, call.func.attr)
        elif isinstance(call.func.value, ast.Name) and (cls_info := bindings[3].get(call.func.value.id)) is not None:
            if (sig := cls_info[2].get(call.func.attr)) is not None:
                _check_pos_call(ctx, call, call.func.attr, sig)

def _set_var(vars_cls: dict[str, ClassInfo], name: str, cls_info: ClassInfo | None) -> None:
    if cls_info is not None:
        vars_cls[name] = cls_info
    else:
        vars_cls.pop(name, None)

def _update_var(stmt: ast.Assign | ast.AnnAssign, bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> None:
    target = stmt.target if isinstance(stmt, ast.AnnAssign) else (stmt.targets[0] if len(stmt.targets) == 1 else None)
    if not isinstance(target, ast.Name):
        return
    cls_info = _resolve_cls(stmt.annotation, bindings, modules) if isinstance(stmt, ast.AnnAssign) else None
    if cls_info is None and isinstance(stmt.value, ast.Call):
        cls_info = _resolve_cls(stmt.value.func, bindings, modules)
    _set_var(bindings[3], target.id, cls_info)

def _scan_def(ctx: ScanCtx, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef, bindings: ScopeBindings) -> None:
    for d in bindings:
        d.pop(node.name, None)
    inner: ScopeBindings = (dict(bindings[0]), dict(bindings[1]), dict(bindings[2]), dict(bindings[3]))
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            _set_var(inner[3], arg.arg, _resolve_cls(arg.annotation, bindings, ctx[1]))
    for stmt in node.body:
        _scan_node(ctx, stmt, inner)

def _scan_node(ctx: ScanCtx, node: ast.AST, bindings: ScopeBindings) -> None:
    if isinstance(node, ast.Import):
        _bind_import(node, bindings, ctx[1])
    elif isinstance(node, ast.ImportFrom):
        _bind_import_from(ctx, node, bindings)
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        _scan_def(ctx, node, bindings)
    else:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            _update_var(node, bindings, ctx[1])
        elif isinstance(node, ast.Call):
            _check_call(ctx, node, bindings)
        for child in ast.iter_child_nodes(node):
            _scan_node(ctx, child, bindings)

def check_call_contracts(root: Path) -> tuple[int, list[str]]:
    resolved, modules, violations = root.resolve(), _build_repo_index(root.resolve()), list[str]()
    files = [p for d in SCAN_DIRS if (resolved / d).is_dir() for p in sorted((resolved / d).rglob("*.py")) if not any(part in SKIP_DIRS for part in p.parts)]
    for path in files:
        _scan_node((path.relative_to(resolved).as_posix(), modules, violations), ast.parse(path.read_text(encoding="utf-8", errors="ignore"), filename=str(path)), ({}, {}, {}, {}))
    return len(files), violations

def main() -> int:
    parser = argparse.ArgumentParser(description="Check cross-module positional call contracts and exports.")
    parser.add_argument("--root", type=Path, default=ROOT)
    file_count, violations = check_call_contracts(parser.parse_args().root)
    if violations:
        print("\n".join(violations), file=sys.stderr)
        return 1
    print(f"CALL_CONTRACTS_OK files={file_count}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
