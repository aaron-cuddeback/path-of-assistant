"""Hardened cross-module positional call-contract and export gate for backend/app."""

from __future__ import annotations

import argparse
import ast
import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("backend/app", "backend/tests", "backend/scripts", "backend/evals", "tests", "scripts", "installer")
SCAN_FILES = ("backend/mcp_server.py", "backend/overlay_app.py")
SKIP_DIRS = frozenset({".venv", "__pycache__"})
_ADVICE = "do NOT insert bare '*' or '*vararg' shim without updating callers or using a typed config"


def _load_index_mod() -> ModuleType:
    path = Path(__file__).resolve().with_name("_call_contracts_index.py")
    existing = sys.modules.get("_poa_call_contracts_index")
    existing_file = getattr(existing, "__file__", None)
    if existing is not None and isinstance(existing_file, str) and Path(existing_file).resolve() == path:
        return existing
    spec = importlib.util.spec_from_file_location("_poa_call_contracts_index", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_poa_call_contracts_index"] = mod
    spec.loader.exec_module(mod)
    return mod


_IDX = _load_index_mod()
ClassInfo = _IDX.ClassInfo
FuncSig = _IDX.FuncSig
ModuleInfo = _IDX.ModuleInfo
ScanCtx = _IDX.ScanCtx
ScopeBindings = _IDX.ScopeBindings
_build_repo_index = _IDX.build_repo_index
_from_src = _IDX.from_src
_module_identity = _IDX.module_identity
_norm_mod = _IDX.norm_mod
_resolve_cls = _IDX.resolve_cls
_resolve_func = _IDX.resolve_func
_resolve_mod = _IDX.resolve_mod
_resolve_sym = _IDX.resolve_sym


def _is_vararg_kwonly_dodge(fn: ast.FunctionDef | ast.AsyncFunctionDef, *, is_method: bool) -> bool:
    if fn.args.vararg is None or not fn.args.kwonlyargs:
        return False
    pos_count = len(fn.args.posonlyargs) + len(fn.args.args)
    return (max(0, pos_count - 1) if is_method else pos_count) >= 1


def _bind_backend_app_prefixes(parts: list[str], bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> None:
    bindings.mod_prefixes["backend"] = "backend"
    if "app" in modules:
        bindings.mods["backend.app"] = "app"
        bindings.mod_prefixes["backend.app"] = "app"
    for i in range(3, len(parts) + 1):
        prefix_raw = ".".join(parts[:i])
        prefix_norm = _norm_mod(prefix_raw)
        if prefix_norm in modules:
            bindings.mods[prefix_raw] = prefix_norm
            bindings.mod_prefixes[prefix_raw] = prefix_norm


def _bind_app_prefixes(parts: list[str], bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> None:
    for i in range(1, len(parts) + 1):
        prefix = ".".join(parts[:i])
        if prefix in modules:
            bindings.mods[prefix] = prefix
            bindings.mod_prefixes[prefix] = prefix


def _bind_import_alias(alias: ast.alias, bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> None:
    norm = _norm_mod(alias.name)
    if not (norm == "app" or norm.startswith("app.")):
        return
    if alias.asname is not None:
        if norm in modules:
            bindings.clear_name(alias.asname)
            bindings.mods[alias.asname] = norm
        return
    parts = alias.name.split(".")
    if parts[0] == "backend" and len(parts) >= 2 and parts[1] == "app":
        _bind_backend_app_prefixes(parts, bindings, modules)
    else:
        _bind_app_prefixes(parts, bindings, modules)


def _bind_import(node: ast.Import, bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> None:
    for alias in node.names:
        _bind_import_alias(alias, bindings, modules)


@dataclass(frozen=True)
class _BindingTarget:
    src: str
    alias_name: str
    bound: str


def _bind_resolved_symbol(ctx: ScanCtx, target: _BindingTarget, bindings: ScopeBindings) -> None:
    submod = f"{target.src}.{target.alias_name}"
    fn_sig, cls_info, reexp_mod = _resolve_sym(ctx.modules, target.src, target.alias_name, set())
    if fn_sig is not None:
        bindings.funcs[target.bound] = (submod, fn_sig)
    elif cls_info is not None:
        bindings.classes[target.bound] = cls_info
    elif reexp_mod is not None:
        bindings.mods[target.bound] = reexp_mod
        bindings.mod_prefixes[target.bound] = reexp_mod


def _bind_alias_from(ctx: ScanCtx, lineno: int, src: str, alias: ast.alias, bindings: ScopeBindings) -> None:
    bound, submod, mod_info = alias.asname or alias.name, f"{src}.{alias.name}", ctx.modules[src]
    bindings.clear_name(bound)
    if alias.name not in mod_info.exports and submod not in ctx.modules:
        ctx.violations.append(f"{ctx.caller_rel}:{lineno}: missing export '{alias.name}' in {src} ({mod_info.rel}); {_ADVICE}")
    elif submod in ctx.modules and alias.name not in mod_info.exports:
        bindings.mods[bound] = submod
        bindings.mod_prefixes[bound] = submod
    else:
        _bind_resolved_symbol(ctx, _BindingTarget(src=src, alias_name=alias.name, bound=bound), bindings)


def _bind_import_from(ctx: ScanCtx, node: ast.ImportFrom, bindings: ScopeBindings) -> None:
    src = _from_src(node, ctx.mod_name, ctx.is_pkg)
    if not src or src not in ctx.modules:
        return
    for alias in node.names:
        if alias.name != "*":
            _bind_alias_from(ctx, node.lineno, src, alias, bindings)


def _effective_pos_count(call: ast.Call, bindings: ScopeBindings) -> int | None:
    total = 0
    for arg in call.args:
        if not isinstance(arg, ast.Starred):
            total += 1
        elif isinstance(arg.value, (ast.Tuple, ast.List)):
            total += len(arg.value.elts)
        elif isinstance(arg.value, ast.Name) and arg.value.id in bindings.seq_lens:
            total += bindings.seq_lens[arg.value.id]
        else:
            return None
    return total


def _check_pos_call(ctx: ScanCtx, call: ast.Call, bindings: ScopeBindings, target_name: str, sig: FuncSig) -> None:
    if sig.has_vararg:
        return
    count = _effective_pos_count(call, bindings)
    if count is None or count <= sig.max_pos:
        return
    ctx.violations.append(
        f"{ctx.caller_rel}:{call.lineno}: call to {target_name}(...) passes {count} positional args "
        f"> max {sig.max_pos} defined at {sig.rel}:{sig.lineno}; {_ADVICE}"
    )


def _check_mod_attr(ctx: ScanCtx, lineno: int, mod_name: str, sym: str) -> bool:
    mod_info = ctx.modules[mod_name]
    if (sym.startswith("__") and sym.endswith("__")) or sym in mod_info.exports or f"{mod_name}.{sym}" in ctx.modules:
        return True
    ctx.violations.append(f"{ctx.caller_rel}:{lineno}: missing export '{sym}' in {mod_name} ({mod_info.rel}); {_ADVICE}")
    return False


def _check_mod_call(ctx: ScanCtx, call: ast.Call, bindings: ScopeBindings, mod_name: str, sym: str) -> None:
    if not _check_mod_attr(ctx, call.lineno, mod_name, sym):
        return
    fn_sig, cls_info, _ = _resolve_sym(ctx.modules, mod_name, sym, set())
    if fn_sig is not None:
        _check_pos_call(ctx, call, bindings, f"{mod_name}.{sym}", fn_sig)
    elif cls_info is not None and (init_sig := cls_info.methods.get("__init__")) is not None:
        _check_pos_call(ctx, call, bindings, f"{mod_name}.{sym}", init_sig)


def _check_getattr_mod_call(ctx: ScanCtx, call: ast.Call, bindings: ScopeBindings) -> bool:
    if len(call.args) < 2 or not (isinstance(call.args[1], ast.Constant) and isinstance(call.args[1].value, str)):
        return False
    mod_name = _resolve_mod(call.args[0], bindings, ctx.modules)
    if mod_name is not None:
        _check_mod_attr(ctx, call.lineno, mod_name, call.args[1].value)
        return True
    return False


def _check_name_call(ctx: ScanCtx, call: ast.Call, bindings: ScopeBindings, name: str) -> None:
    if name == "getattr":
        _check_getattr_mod_call(ctx, call, bindings)
    elif name in bindings.funcs:
        _check_pos_call(ctx, call, bindings, *bindings.funcs[name])
    elif (cls_info := bindings.classes.get(name)) is not None and (init_sig := cls_info.methods.get("__init__")) is not None:
        _check_pos_call(ctx, call, bindings, name, init_sig)
    elif (var_cls := bindings.vars_cls.get(name)) is not None and (call_sig := var_cls.methods.get("__call__")) is not None:
        _check_pos_call(ctx, call, bindings, f"{name}.__call__", call_sig)


def _check_call(ctx: ScanCtx, call: ast.Call, bindings: ScopeBindings) -> None:
    if isinstance(call.func, ast.Name):
        _check_name_call(ctx, call, bindings, call.func.id)
    elif isinstance(call.func, ast.Attribute):
        if (mod_name := _resolve_mod(call.func.value, bindings, ctx.modules)) is not None:
            _check_mod_call(ctx, call, bindings, mod_name, call.func.attr)
        elif (
            isinstance(call.func.value, ast.Name)
            and (cls_info := bindings.vars_cls.get(call.func.value.id)) is not None
            and (sig := cls_info.methods.get(call.func.attr)) is not None
        ):
            _check_pos_call(ctx, call, bindings, call.func.attr, sig)


def _seq_len_of(expr: ast.expr | None, bindings: ScopeBindings) -> int | None:
    if isinstance(expr, (ast.Tuple, ast.List)):
        return len(expr.elts)
    return bindings.seq_lens.get(expr.id) if isinstance(expr, ast.Name) else None


def _bind_assigned_value(name: str, val: ast.expr, bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> None:
    if isinstance(val, ast.Call):
        if (cls_info := _resolve_cls(val.func, bindings, modules)) is not None:
            bindings.vars_cls[name] = cls_info
    elif (fn_alias := _resolve_func(val, bindings, modules)) is not None:
        bindings.funcs[name] = fn_alias
    elif (cls_alias := _resolve_cls(val, bindings, modules)) is not None:
        bindings.classes[name] = cls_alias
    elif (mod_alias := _resolve_mod(val, bindings, modules)) is not None:
        bindings.mods[name] = mod_alias
        bindings.mod_prefixes[name] = mod_alias
    elif (slen := _seq_len_of(val, bindings)) is not None:
        bindings.seq_lens[name] = slen


def _update_var(stmt: ast.Assign | ast.AnnAssign, bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> None:
    target = stmt.target if isinstance(stmt, ast.AnnAssign) else (stmt.targets[0] if len(stmt.targets) == 1 else None)
    if not isinstance(target, ast.Name):
        return
    bindings.clear_name(target.id)
    if isinstance(stmt, ast.AnnAssign) and (ann_cls := _resolve_cls(stmt.annotation, bindings, modules)) is not None:
        bindings.vars_cls[target.id] = ann_cls
    elif stmt.value is not None:
        _bind_assigned_value(target.id, stmt.value, bindings, modules)


def _bind_fn_param_classes(ctx: ScanCtx, node: ast.FunctionDef | ast.AsyncFunctionDef, bindings: ScopeBindings, inner: ScopeBindings) -> None:
    for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
        inner.clear_name(arg.arg)
        if (cls_info := _resolve_cls(arg.annotation, bindings, ctx.modules)) is not None:
            inner.vars_cls[arg.arg] = cls_info


def _scan_def(ctx: ScanCtx, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef, bindings: ScopeBindings, *, in_class: bool) -> None:
    bindings.clear_name(node.name)
    inner = bindings.copy()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if ctx.mod_name is not None and _is_vararg_kwonly_dodge(node, is_method=in_class):
            va = node.args.vararg.arg if node.args.vararg else "args"
            ctx.violations.append(f"{ctx.caller_rel}:{node.lineno}: function '{node.name}' combines named positional params, '*{va}', and keyword-only params; {_ADVICE}")
        _bind_fn_param_classes(ctx, node, bindings, inner)
    is_cls = isinstance(node, ast.ClassDef)
    for stmt in node.body:
        _scan_node(ctx, stmt, inner, in_class=is_cls)


def _scan_node(ctx: ScanCtx, node: ast.AST, bindings: ScopeBindings, *, in_class: bool = False) -> None:
    if isinstance(node, ast.Import):
        _bind_import(node, bindings, ctx.modules)
    elif isinstance(node, ast.ImportFrom):
        _bind_import_from(ctx, node, bindings)
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        _scan_def(ctx, node, bindings, in_class=in_class)
    else:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            _update_var(node, bindings, ctx.modules)
        elif isinstance(node, ast.Call):
            _check_call(ctx, node, bindings)
        for child in ast.iter_child_nodes(node):
            _scan_node(ctx, child, bindings, in_class=in_class)


def _collect_scan_files(resolved: Path) -> list[Path]:
    found: list[Path] = [
        p
        for d in SCAN_DIRS
        if (resolved / d).is_dir()
        for p in sorted((resolved / d).rglob("*.py"))
        if not any(part in SKIP_DIRS for part in p.parts)
    ]
    for rel in SCAN_FILES:
        if (cand := resolved / rel).is_file():
            found.append(cand)
    return sorted(set(found))


def check_call_contracts(root: Path) -> tuple[int, list[str]]:
    resolved, app_dir = root.resolve(), root.resolve() / "backend" / "app"
    modules, violations = _build_repo_index(resolved), list[str]()
    files = _collect_scan_files(resolved)
    for path in files:
        mod_name, is_pkg = _module_identity(path, app_dir) if path.is_relative_to(app_dir) else (None, False)
        ctx = ScanCtx(caller_rel=path.relative_to(resolved).as_posix(), mod_name=mod_name, is_pkg=is_pkg, modules=modules, violations=violations)
        _scan_node(ctx, ast.parse(path.read_text(encoding="utf-8", errors="ignore"), filename=str(path)), ScopeBindings())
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
