"""F12 candidate discovery, file walking, import maps, and re-export propagation."""

from __future__ import annotations

import ast
import functools
import os
from collections.abc import Callable
from pathlib import Path
from typing import TypeGuard

__all__ = [
    "_collect_f12_candidates", "_collect_py_files_and_mods", "_extract_file_imports",
    "_format_unused_exports", "_is_test_py_file", "_module_from_rel", "_propagate_mod_reexports",
    "_propagate_reexports", "_push_child_stmts", "_resolve_import_from_module", "_resolve_mod_chain",
]

_SKIP_DIRS = frozenset({".git", "node_modules", ".next", "out", ".venv", "__pycache__", ".quarantine", "dist"})


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


ALLOWED_EXPORT_HELPERS: dict[tuple[str, str], str] = {
    (
        "backend/app/security/http_guard.py",
        "read_server_token",
    ): "Exported in http_guard.__all__ token API; overlay_app.py keeps a standalone _read_server_token copy",
}
_ROUTE_DECORATOR_ATTRS = frozenset(
    {"get", "post", "put", "patch", "delete", "options", "head", "api_route", "websocket", "middleware", "exception_handler"}
)


def _is_route_decorated(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id in ("app", "router") and target.attr in _ROUTE_DECORATOR_ATTRS:
            return True
    return False


def _module_from_rel(rel: str) -> str:
    rel = rel.removeprefix("backend/")
    if rel.endswith("/__init__.py"):
        rel = rel[: -len("/__init__.py")]
    elif rel.endswith(".py"):
        rel = rel[:-3]
    return rel.replace("/", ".")


def _parent_package_parts(cur_mod: str, is_pkg: bool, level: int) -> list[str]:
    parts = cur_mod.split(".") if cur_mod else []
    trim = level if not is_pkg else (level - 1)
    return parts[: max(0, len(parts) - trim)] if trim > 0 else parts


def _resolve_import_from_module(cur_mod: str, is_pkg: bool, node: ast.ImportFrom) -> str:
    base = node.module or ""
    if node.level == 0:
        return base.removeprefix("backend.")
    parts = _parent_package_parts(cur_mod, is_pkg, node.level)
    if base:
        parts.extend(base.split("."))
    return ".".join(p for p in parts if p)


def _register_mod_prefixes(mod: str, known_mods: set[str]) -> None:
    parts = mod.split(".")
    for i in range(1, len(parts) + 1):
        known_mods.add(".".join(parts[:i]))


def _raw_export_name(node: ast.stmt) -> str | None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None if _is_route_decorated(node) else node.name
    if isinstance(node, ast.ClassDef):
        return node.name
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Lambda):
        return node.targets[0].id
    return None


def _candidate_export_name(node: ast.stmt, rel: str) -> str | None:
    name = _raw_export_name(node)
    if name is None or name.startswith("_") or (rel, name) in ALLOWED_EXPORT_HELPERS:
        return None
    return name


def _read_f12_cand(root: Path, path: Path) -> tuple[str, str, str]:
    rel = path.relative_to(root).as_posix()
    return rel, str(path), path.read_text(encoding="utf-8", errors="ignore")


def _collect_pkg_f12_candidates(
    root: Path, pkg: str, candidates: dict[tuple[str, str], tuple[str, int]], cand_mods: set[str], parse_fn: Callable[[str, str], ast.Module],
) -> None:
    pkg_dir = root / "backend" / "app" / pkg
    if not pkg_dir.is_dir():
        return
    entries = list(map(functools.partial(_read_f12_cand, root), sorted(pkg_dir.rglob("*.py"))))
    for rel, full_str, src in entries:
        mod = _module_from_rel(rel)
        for node in parse_fn(src, full_str).body:
            if (name := _candidate_export_name(node, rel)) is not None:
                candidates[(mod, name)] = (rel, node.lineno)
                cand_mods.add(mod)


def _collect_f12_candidates(root: Path, parse_fn: Callable[[str, str], ast.Module]) -> tuple[dict[tuple[str, str], tuple[str, int]], set[str]]:
    candidates: dict[tuple[str, str], tuple[str, int]] = {}
    cand_mods: set[str] = set()
    for pkg in ("ai", "security"):
        _collect_pkg_f12_candidates(root, pkg, candidates, cand_mods, parse_fn)
    return candidates, cand_mods


def _walk_dir_py_files(
    root: Path,
    base: Path,
    py_files: list[tuple[str, Path, bytes]],
    known_mods: set[str],
) -> None:
    if not base.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and d != ".pytest_cache")
        dp = Path(dirpath)
        for fname in sorted(filenames):
            if not fname.endswith(".py"):
                continue
            p = dp / fname
            rel = p.relative_to(root).as_posix()
            py_files.append((rel, p, p.read_bytes()))
            _register_mod_prefixes(_module_from_rel(rel), known_mods)


def _is_f12_py_rel(key: object) -> bool:
    return (
        isinstance(key, str)
        and key.endswith(".py")
        and key.startswith(("backend/", "scripts/", "installer/", "tests/"))
        and ".pytest_cache" not in key.split("/")
    )


def _collect_snap_py_files(
    root: Path, raw_files: dict[object, object], py_files: list[tuple[str, Path, bytes]], known_mods: set[str],
) -> None:
    for rel in sorted(k for k in raw_files if isinstance(k, str) and _is_f12_py_rel(k)):
        raw = raw_files[rel]
        if isinstance(raw, bytes):
            py_files.append((rel, root / rel, raw))
            _register_mod_prefixes(_module_from_rel(rel), known_mods)


def _collect_py_files_and_mods(root: Path, cand_mods: set[str], snap: object = None) -> tuple[list[tuple[str, Path, bytes]], set[str]]:
    py_files: list[tuple[str, Path, bytes]] = []
    known_mods: set[str] = set()
    for mod in cand_mods:
        _register_mod_prefixes(mod, known_mods)
    raw_files: object = getattr(snap, "raw_files", None)
    if _is_obj_dict(raw_files):
        _collect_snap_py_files(root, raw_files, py_files, known_mods)
    else:
        for sdir in ("backend", "scripts", "installer", "tests"):
            _walk_dir_py_files(root, root / sdir, py_files, known_mods)
    return py_files, known_mods


_IMPORT_CONTAINER_TYPES = (
    ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try,
    ast.TryStar, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Match,
    ast.ExceptHandler, ast.match_case,
)


def _push_child_stmts(stack: list[ast.AST], node: ast.AST) -> None:
    if not isinstance(node, _IMPORT_CONTAINER_TYPES):
        return
    if isinstance(node, (ast.ExceptHandler, ast.match_case)):
        stack.extend(node.body)
        return
    for field_name in ("body", "orelse", "handlers", "finalbody", "cases"):
        sub: object = getattr(node, field_name, None)
        if _is_obj_list(sub):
            stack.extend(item for item in sub if isinstance(item, ast.AST))


def _record_import_stmt(node: ast.Import, alias_map: dict[str, str]) -> None:
    for al in node.names:
        mname = al.name.removeprefix("backend.")
        if al.asname is not None:
            alias_map[al.asname] = mname
            continue
        parts = mname.split(".")
        for i in range(1, len(parts) + 1):
            prefix = ".".join(parts[:i])
            alias_map[prefix] = prefix


def _record_import_from_stmt(
    node: ast.ImportFrom,
    mod_info: tuple[str, bool],
    known_mods: set[str],
    maps: tuple[dict[str, tuple[str, str]], dict[str, str]],
) -> None:
    mod, is_pkg = mod_info
    sym_map, alias_map = maps
    src_mod = _resolve_import_from_module(mod, is_pkg, node)
    for al in node.names:
        if al.name == "*":
            continue
        local = al.asname or al.name
        sub_mod = f"{src_mod}.{al.name}" if src_mod else al.name
        if sub_mod in known_mods:
            alias_map[local] = sub_mod
        sym_map[local] = (src_mod, al.name)


def _extract_file_imports(
    tree: ast.Module,
    mod: str,
    is_pkg: bool,
    known_mods: set[str],
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    sym_map: dict[str, tuple[str, str]] = {}
    alias_map: dict[str, str] = {}
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Import):
            _record_import_stmt(node, alias_map)
        elif isinstance(node, ast.ImportFrom):
            _record_import_from_stmt(node, (mod, is_pkg), known_mods, (sym_map, alias_map))
        else:
            _push_child_stmts(stack, node)
    return sym_map, alias_map


def _propagate_reexports_pass(
    parsed_trees: list[tuple[str, str, ast.Module]],
    file_sym_imports: dict[str, dict[str, tuple[str, str]]],
    resolved_sym: dict[tuple[str, str], tuple[str, str]],
) -> bool:
    changed = False
    for rel, mod, _tree in parsed_trees:
        for local_sym, target in file_sym_imports[rel].items():
            if (mod, local_sym) not in resolved_sym and target in resolved_sym:
                resolved_sym[(mod, local_sym)] = resolved_sym[target]
                changed = True
    return changed


def _propagate_reexports(
    candidates: dict[tuple[str, str], tuple[str, int]],
    parsed_trees: list[tuple[str, str, ast.Module]],
    file_sym_imports: dict[str, dict[str, tuple[str, str]]],
    extra_roots: set[tuple[str, str]] | None = None,
) -> dict[tuple[str, str], tuple[str, str]]:
    resolved_sym: dict[tuple[str, str], tuple[str, str]] = {k: k for k in candidates}
    if extra_roots:
        for key in extra_roots:
            resolved_sym.setdefault(key, key)
    for _ in range(len(parsed_trees) + 1):
        if not _propagate_reexports_pass(parsed_trees, file_sym_imports, resolved_sym):
            break
    return resolved_sym


def _is_test_py_file(rel: str, p: Path) -> bool:
    return p.name.startswith("test_") and "/tests/" in f"/{rel}"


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


def _seed_mod_reexports(
    parsed_trees: list[tuple[str, str, ast.Module]],
    file_aliases: dict[str, dict[str, str]],
    resolved_mods: dict[tuple[str, str], str],
) -> None:
    for rel, mod, _tree in parsed_trees:
        for local_name, target_mod in file_aliases.get(rel, {}).items():
            if "." not in local_name and target_mod:
                resolved_mods.setdefault((mod, local_name), target_mod)


def _propagate_mod_reexports_pass(
    parsed_trees: list[tuple[str, str, ast.Module]],
    file_sym_imports: dict[str, dict[str, tuple[str, str]]],
    resolved_mods: dict[tuple[str, str], str],
) -> bool:
    changed = False
    for rel, mod, _tree in parsed_trees:
        for local_name, target in file_sym_imports.get(rel, {}).items():
            key = (mod, local_name)
            if key not in resolved_mods and target in resolved_mods:
                resolved_mods[key] = resolved_mods[target]
                changed = True
    return changed


def _propagate_mod_reexports(
    parsed_trees: list[tuple[str, str, ast.Module]],
    file_sym_imports: dict[str, dict[str, tuple[str, str]]],
    file_aliases: dict[str, dict[str, str]],
) -> dict[tuple[str, str], str]:
    resolved_mods: dict[tuple[str, str], str] = {}
    _seed_mod_reexports(parsed_trees, file_aliases, resolved_mods)
    for _ in range(len(parsed_trees) + 1):
        if not _propagate_mod_reexports_pass(parsed_trees, file_sym_imports, resolved_mods):
            break
    return resolved_mods


def _resolve_mod_head(
    chain: str,
    sym_map: dict[str, tuple[str, str]],
    alias_map: dict[str, str],
    resolved_mods: dict[tuple[str, str], str],
) -> tuple[str | None, list[str]]:
    if chain in alias_map:
        return alias_map[chain], []
    head, *rest = chain.split(".")
    if head in alias_map:
        return alias_map[head], rest
    sym_target = sym_map.get(head)
    if sym_target is not None and sym_target in resolved_mods:
        return resolved_mods[sym_target], rest
    return None, []


def _resolve_mod_chain(
    chain: str,
    sym_map: dict[str, tuple[str, str]],
    alias_map: dict[str, str],
    resolved_mods: dict[tuple[str, str], str],
) -> str | None:
    cur_mod, rest = _resolve_mod_head(chain, sym_map, alias_map, resolved_mods)
    if cur_mod is None:
        return None
    for seg in rest:
        cur_mod = resolved_mods.get((cur_mod, seg), f"{cur_mod}.{seg}")
    return cur_mod
