"""Shared type guards, sibling module loader, symlink check, and AST child pusher for fitness scripts."""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import TypeGuard

__all__ = [
    "as_str_dict",
    "check_py_symlinks",
    "is_obj_dict",
    "is_obj_list",
    "is_obj_seq",
    "is_obj_tuple",
    "load_sib",
    "push_ast_children",
    "read_rel_text",
]


def is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def is_obj_tuple(val: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(val, tuple)


def is_obj_seq(val: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(val, (list, tuple))


def as_str_dict(val: object) -> dict[str, object] | None:
    if not is_obj_dict(val) or not all(isinstance(k, str) for k in val):
        return None
    return {k: v for k, v in val.items() if isinstance(k, str)}


def load_sib(anchor_file: str, name: str, key: str) -> ModuleType:
    path = Path(anchor_file).resolve().with_name(name)
    existing = sys.modules.get(key)
    existing_file: object = getattr(existing, "__file__", None)
    if existing is not None and isinstance(existing_file, str) and Path(existing_file).resolve() == path:
        return existing
    spec = importlib.util.spec_from_file_location(key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def check_py_symlinks(snap: object, prefixes: tuple[str, ...], rule_label: str) -> str | None:
    symlinks: object = getattr(snap, "symlinks", ())
    if not is_obj_seq(symlinks):
        return None
    for sym_rel in sorted(s for s in symlinks if isinstance(s, str)):
        if sym_rel.lower().endswith(".py") and sym_rel.startswith(prefixes):
            return f"symlinked Python file disallowed by {rule_label}: {sym_rel}"
    return None


def push_ast_children(node: ast.AST, stack: list[ast.AST], cache: dict[type[ast.AST], tuple[str, ...]]) -> None:
    cls = type(node)
    if (fields := cache.get(cls)) is None:
        fields = cache[cls] = tuple(f for f in node._fields if f != "ctx")
    for fname in fields:
        val: object = getattr(node, fname, None)
        if isinstance(val, ast.AST):
            stack.append(val)
        elif is_obj_list(val):
            stack.extend(item for item in val if isinstance(item, ast.AST))


def read_rel_text(root: Path, path: Path) -> tuple[str, str]:
    return path.relative_to(root).as_posix(), path.read_text(encoding="utf-8", errors="ignore")
