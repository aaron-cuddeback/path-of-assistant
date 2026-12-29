"""Data models and repo indexer for hardened cross-module call-contract checking."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = frozenset({".venv", "__pycache__"})
_ADVICE = "do NOT insert bare '*' or '*vararg' shim without updating callers or using a typed config"


@dataclass(frozen=True)
class FuncSig:
    rel: str
    lineno: int
    max_pos: int
    has_vararg: bool = False


@dataclass(frozen=True)
class ClassInfo:
    rel: str
    lineno: int
    methods: dict[str, FuncSig]


def _str_set() -> set[str]:
    return set()


def _func_map() -> dict[str, FuncSig]:
    return {}


def _cls_map() -> dict[str, ClassInfo]:
    return {}


def _reexp_map() -> dict[str, tuple[str, str]]:
    return {}


def _str_map() -> dict[str, str]:
    return {}


def _bound_fn_map() -> dict[str, tuple[str, FuncSig]]:
    return {}


def _int_map() -> dict[str, int]:
    return {}


@dataclass
class ModuleInfo:
    rel: str
    exports: set[str] = field(default_factory=_str_set)
    funcs: dict[str, FuncSig] = field(default_factory=_func_map)
    classes: dict[str, ClassInfo] = field(default_factory=_cls_map)
    reexports: dict[str, tuple[str, str]] = field(default_factory=_reexp_map)
    mod_aliases: dict[str, str] = field(default_factory=_str_map)


@dataclass
class ScopeBindings:
    mods: dict[str, str] = field(default_factory=_str_map)
    mod_prefixes: dict[str, str] = field(default_factory=_str_map)
    funcs: dict[str, tuple[str, FuncSig]] = field(default_factory=_bound_fn_map)
    classes: dict[str, ClassInfo] = field(default_factory=_cls_map)
    vars_cls: dict[str, ClassInfo] = field(default_factory=_cls_map)
    seq_lens: dict[str, int] = field(default_factory=_int_map)

    def copy(self) -> ScopeBindings:
        return ScopeBindings(
            mods=dict(self.mods),
            mod_prefixes=dict(self.mod_prefixes),
            funcs=dict(self.funcs),
            classes=dict(self.classes),
            vars_cls=dict(self.vars_cls),
            seq_lens=dict(self.seq_lens),
        )

    def clear_name(self, name: str) -> None:
        self.mods.pop(name, None)
        self.mod_prefixes.pop(name, None)
        self.funcs.pop(name, None)
        self.classes.pop(name, None)
        self.vars_cls.pop(name, None)
        self.seq_lens.pop(name, None)


@dataclass
class ScanCtx:
    caller_rel: str
    mod_name: str | None
    is_pkg: bool
    modules: dict[str, ModuleInfo]
    violations: list[str]


def norm_mod(mod: str) -> str:
    if mod == "backend.app":
        return "app"
    return mod[8:] if mod.startswith("backend.app.") else mod


def module_identity(path: Path, app_dir: Path) -> tuple[str, bool]:
    parts = list(path.relative_to(app_dir).with_suffix("").parts)
    is_pkg = bool(parts and parts[-1] == "__init__")
    mod_parts = parts[:-1] if is_pkg else parts
    mod_name = "app" if not mod_parts else "app." + ".".join(mod_parts)
    return mod_name, is_pkg


def from_src(node: ast.ImportFrom, mod_name: str | None, is_pkg: bool) -> str:
    raw = norm_mod(node.module or "")
    if node.level == 0:
        return raw
    if mod_name is None:
        return ""
    base = mod_name.split(".") if is_pkg else mod_name.split(".")[:-1]
    trim = node.level - 1
    if trim > len(base):
        return ""
    prefix = base[: len(base) - trim]
    return ".".join([*prefix, raw]) if raw else ".".join(prefix)


def _is_protocol(base: ast.expr) -> bool:
    while isinstance(base, ast.Subscript):
        base = base.value
    return (isinstance(base, ast.Name) and base.id == "Protocol") or (
        isinstance(base, ast.Attribute) and base.attr == "Protocol"
    )


def _pos_sig(fn: ast.FunctionDef | ast.AsyncFunctionDef, rel: str, *, strip_self: bool) -> FuncSig:
    total = len(fn.args.posonlyargs) + len(fn.args.args)
    max_pos = max(0, total - 1) if strip_self else total
    return FuncSig(rel=rel, lineno=fn.lineno, max_pos=max_pos, has_vararg=fn.args.vararg is not None)


def _is_indexed_method(name: str) -> bool:
    return name in ("__init__", "__call__") or not (name.startswith("__") and name.endswith("__"))


def _join_sigs(a: FuncSig, b: FuncSig) -> FuncSig:
    if a.has_vararg or b.has_vararg:
        return a if a.has_vararg else b
    return a if a.max_pos >= b.max_pos else b


def _merge_method_maps(envs: list[dict[str, FuncSig]]) -> dict[str, FuncSig]:
    merged: dict[str, FuncSig] = {}
    for env in envs:
        for name, sig in env.items():
            prev = merged.get(name)
            merged[name] = sig if prev is None else _join_sigs(prev, sig)
    return merged


def _index_class_method(item: ast.FunctionDef | ast.AsyncFunctionDef, info: ModuleInfo, env: dict[str, FuncSig]) -> None:
    if not _is_indexed_method(item.name):
        return
    is_static = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in item.decorator_list)
    env[item.name] = _pos_sig(item, info.rel, strip_self=not is_static)


def _merge_into(target: dict[str, FuncSig] | None, src: dict[str, FuncSig]) -> None:
    if target is None:
        return
    for name, sig in src.items():
        prev = target.get(name)
        target[name] = sig if prev is None else _join_sigs(prev, sig)


def _index_try_with_handlers(
    item: ast.Try | ast.TryStar,
    info: ModuleInfo,
    try_state: tuple[dict[str, FuncSig], dict[str, FuncSig]],
    exc_out: dict[str, FuncSig] | None,
) -> dict[str, FuncSig]:
    try_env, try_exc = try_state
    branch_exc = dict(try_exc) if item.finalbody else exc_out
    ok_env = _index_class_stmts(item.orelse, info, dict(try_env), exc_out=branch_exc)
    handler_envs = [_index_class_stmts(h.body, info, dict(try_exc), exc_out=branch_exc) for h in item.handlers]
    after = _merge_method_maps([ok_env, *handler_envs])
    if not item.finalbody:
        _merge_into(exc_out, try_exc)
        return after
    if exc_out is not None and branch_exc is not None:
        fin_exc = _index_class_stmts(item.finalbody, info, branch_exc, exc_out=exc_out)
        _merge_into(exc_out, fin_exc)
    return _index_class_stmts(item.finalbody, info, after, exc_out=exc_out)


def _index_class_try(
    item: ast.Try | ast.TryStar,
    info: ModuleInfo,
    before: dict[str, FuncSig],
    exc_out: dict[str, FuncSig] | None = None,
) -> dict[str, FuncSig]:
    try_exc = dict(before)
    try_env = _index_class_stmts(item.body, info, dict(before), exc_out=try_exc)
    if item.handlers:
        return _index_try_with_handlers(item, info, (try_env, try_exc), exc_out)
    if not item.finalbody:
        _merge_into(exc_out, try_exc)
        return try_env
    res = _index_class_stmts(item.finalbody, info, try_env, exc_out=exc_out)
    if exc_out is not None:
        fin_exc = _index_class_stmts(item.finalbody, info, try_exc, exc_out=exc_out)
        _merge_into(exc_out, fin_exc)
    return res


def _index_class_stmts(
    stmts: list[ast.stmt],
    info: ModuleInfo,
    before: dict[str, FuncSig],
    exc_out: dict[str, FuncSig] | None = None,
) -> dict[str, FuncSig]:
    env = dict(before)
    for item in stmts:
        _merge_into(exc_out, env)
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _index_class_method(item, info, env)
        elif isinstance(item, ast.If):
            yes_env = _index_class_stmts(item.body, info, dict(env), exc_out=exc_out)
            no_env = _index_class_stmts(item.orelse, info, dict(env), exc_out=exc_out)
            env = _merge_method_maps([yes_env, no_env])
        elif isinstance(item, (ast.Try, ast.TryStar)):
            env = _index_class_try(item, info, env, exc_out=exc_out)
    _merge_into(exc_out, env)
    return env


def _index_class(stmt: ast.ClassDef, info: ModuleInfo) -> None:
    info.exports.add(stmt.name)
    if any(_is_protocol(b) for b in stmt.bases):
        return
    raw_methods = _index_class_stmts(stmt.body, info, {})
    methods = {name: sig for name, sig in raw_methods.items() if not sig.has_vararg}
    info.classes[stmt.name] = ClassInfo(rel=info.rel, lineno=stmt.lineno, methods=methods)


def _index_import_from(node: ast.ImportFrom, mod_name: str, is_pkg: bool, info: ModuleInfo) -> None:
    src = from_src(node, mod_name, is_pkg)
    is_app = src == "app" or src.startswith("app.")
    for alias in node.names:
        if alias.name == "*":
            continue
        bound = alias.asname or alias.name
        info.exports.add(bound)
        if is_app:
            info.reexports[bound] = (src, alias.name)
            info.mod_aliases[bound] = f"{src}.{alias.name}" if src else alias.name


def _index_value_export(stmt: ast.stmt, info: ModuleInfo) -> None:
    if isinstance(stmt, ast.TypeAlias):
        info.exports.add(stmt.name.id)
    elif isinstance(stmt, ast.Import):
        info.exports.update(a.asname or a.name.split(".", 1)[0] for a in stmt.names)
    elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        targets = stmt.targets if isinstance(stmt, ast.Assign) else (stmt.target,)
        for tgt in targets:
            info.exports.update(n.id for n in ast.walk(tgt) if isinstance(n, ast.Name))


def _index_block(stmts: list[ast.stmt], mod_name: str, is_pkg: bool, info: ModuleInfo) -> None:
    for stmt in stmts:
        _index_stmt(stmt, mod_name, is_pkg, info)


def _index_conditional_stmt(stmt: ast.stmt, mod_name: str, is_pkg: bool, info: ModuleInfo) -> None:
    if isinstance(stmt, ast.If):
        _index_block(stmt.body, mod_name, is_pkg, info)
        _index_block(stmt.orelse, mod_name, is_pkg, info)
    elif isinstance(stmt, (ast.Try, ast.TryStar)):
        _index_block(stmt.body, mod_name, is_pkg, info)
        for handler in stmt.handlers:
            _index_block(handler.body, mod_name, is_pkg, info)
        _index_block(stmt.orelse, mod_name, is_pkg, info)
        _index_block(stmt.finalbody, mod_name, is_pkg, info)


def _index_stmt(stmt: ast.stmt, mod_name: str, is_pkg: bool, info: ModuleInfo) -> None:
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        info.exports.add(stmt.name)
        info.funcs[stmt.name] = _pos_sig(stmt, info.rel, strip_self=False)
    elif isinstance(stmt, ast.ClassDef):
        _index_class(stmt, info)
    elif isinstance(stmt, ast.ImportFrom):
        _index_import_from(stmt, mod_name, is_pkg, info)
    elif isinstance(stmt, (ast.If, ast.Try, ast.TryStar)):
        _index_conditional_stmt(stmt, mod_name, is_pkg, info)
    else:
        _index_value_export(stmt, info)


def _read_py_source(path: Path) -> tuple[Path, str]:
    return path, path.read_text(encoding="utf-8", errors="ignore")


def build_repo_index(root: Path) -> dict[str, ModuleInfo]:
    app_dir = root / "backend" / "app"
    modules: dict[str, ModuleInfo] = {}
    if not app_dir.is_dir():
        return modules
    paths = [path for path in sorted(app_dir.rglob("*.py")) if not any(part in SKIP_DIRS for part in path.parts)]
    sources = dict(map(_read_py_source, paths))
    for path, src in sources.items():
        mod_name, is_pkg = module_identity(path, app_dir)
        info = ModuleInfo(rel=path.relative_to(root).as_posix())
        tree = ast.parse(src, filename=str(path))
        _index_block(tree.body, mod_name, is_pkg, info)
        modules[mod_name] = info
    return modules


def _resolve_sym_reexport(
    modules: dict[str, ModuleInfo],
    info: ModuleInfo,
    sym: str,
    seen: set[tuple[str, str]],
) -> tuple[FuncSig | None, ClassInfo | None, str | None] | None:
    if sym not in info.reexports:
        return None
    target_mod, target_sym = info.reexports[sym]
    res = resolve_sym(modules, target_mod, target_sym, seen)
    return res if any(part is not None for part in res) else None


def resolve_sym(
    modules: dict[str, ModuleInfo],
    mod_name: str,
    sym: str,
    seen: set[tuple[str, str]],
) -> tuple[FuncSig | None, ClassInfo | None, str | None]:
    if (mod_name, sym) in seen or mod_name not in modules:
        return None, None, None
    seen.add((mod_name, sym))
    info = modules[mod_name]
    if sym in info.funcs:
        return info.funcs[sym], None, None
    if sym in info.classes:
        return None, info.classes[sym], None
    reexp = _resolve_sym_reexport(modules, info, sym, seen)
    if reexp is not None:
        return reexp
    cand = f"{mod_name}.{sym}"
    return (None, None, cand) if cand in modules else (None, None, None)


def dotted_name(expr: ast.expr) -> str | None:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute) and (parent := dotted_name(expr.value)) is not None:
        return f"{parent}.{expr.attr}"
    return None


def resolve_mod(expr: ast.expr, bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> str | None:
    dotted = dotted_name(expr)
    if dotted is not None and dotted in bindings.mods:
        return bindings.mods[dotted]
    if isinstance(expr, ast.Name):
        return bindings.mods.get(expr.id)
    if not isinstance(expr, ast.Attribute):
        return None
    parent = resolve_mod(expr.value, bindings, modules)
    if parent is not None and (cand := f"{parent}.{expr.attr}") in modules:
        return cand
    return bindings.mod_prefixes.get(dotted) if dotted is not None else None


def resolve_func(
    expr: ast.expr, bindings: ScopeBindings, modules: dict[str, ModuleInfo]
) -> tuple[str, FuncSig] | None:
    if isinstance(expr, ast.Name):
        return bindings.funcs.get(expr.id)
    if isinstance(expr, ast.Attribute) and (mod_name := resolve_mod(expr.value, bindings, modules)) is not None:
        fn_sig = resolve_sym(modules, mod_name, expr.attr, set())[0]
        return (f"{mod_name}.{expr.attr}", fn_sig) if fn_sig is not None else None
    return None


def resolve_cls(expr: ast.expr | None, bindings: ScopeBindings, modules: dict[str, ModuleInfo]) -> ClassInfo | None:
    if expr is None:
        return None
    if isinstance(expr, ast.Name):
        return bindings.classes.get(expr.id)
    if isinstance(expr, ast.Attribute) and (mod_name := resolve_mod(expr.value, bindings, modules)) is not None:
        return resolve_sym(modules, mod_name, expr.attr, set())[1]
    return None
