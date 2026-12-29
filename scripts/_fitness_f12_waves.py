"""F12 non-test wave selection, regex compilation, and tree parsing helpers."""

from __future__ import annotations

import ast
import importlib.util
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

__all__ = [
    "_activate_reexp_mods",
    "_add_mod_parts",
    "_build_f12_non_test_re",
    "_decoded_f12_source",
    "_mod_reaches",
    "_parse_f12_trees",
    "_select_f12_non_test_batch",
]

if TYPE_CHECKING:
    from scripts import _fitness_common as _FC
else:
    _FC_SPEC = importlib.util.spec_from_file_location("_poa_fc", Path(__file__).resolve().with_name("_fitness_common.py"))
    if _FC_SPEC is None or _FC_SPEC.loader is None:
        raise RuntimeError("Missing _fitness_common.py")
    _FC = importlib.util.module_from_spec(_FC_SPEC)
    _FC_SPEC.loader.exec_module(_FC)

_is_obj_dict = _FC.is_obj_dict
_IMP = _FC.load_sib(__file__, "_fitness_f12_imports.py", "_poa_fitness_f12_imports")
_module_from_rel = _IMP._module_from_rel
_extract_file_imports = _IMP._extract_file_imports
_ParseFn = Callable[[str, str], ast.Module]

_REL_FROM_RE = re.compile(rb"(?m)^[ \t]*from\s+(?:\.+|(?:backend\.)?app)\s+import\b")


def _mod_reaches(mod: str, target_mods: set[str]) -> bool:
    return any(tm == mod or tm.startswith(mod + ".") for tm in target_mods)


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
    py_files: list[tuple[str, Path, bytes]],
    known_mods: set[str],
    parse_fn: _ParseFn,
    snap: object = None,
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


def _batch_wants_file(
    mod: str,
    raw: bytes,
    sets: tuple[set[str], set[str]],
    patterns: tuple[re.Pattern[bytes], re.Pattern[bytes]],
) -> bool:
    cand_mods, active_pkgs = sets
    wave_re, token_re = patterns
    if mod in cand_mods or (wave_re.search(raw) is not None and token_re.search(raw) is not None):
        return True
    return any(mod == p or mod.startswith(p + ".") for p in active_pkgs) and _REL_FROM_RE.search(raw) is not None


def _select_f12_non_test_batch(
    non_test_files: list[tuple[str, Path, bytes]],
    parsed_rels: set[str],
    sets: tuple[set[str], set[str]],
    patterns: tuple[re.Pattern[bytes], re.Pattern[bytes]],
) -> list[tuple[str, Path, bytes]]:
    return [it for it in non_test_files if it[0] not in parsed_rels and _batch_wants_file(_module_from_rel(it[0]), it[2], sets, patterns)]


def _add_mod_parts(mod: str, active_mods: set[str], active_pkgs: set[str]) -> None:
    if not mod:
        return
    active_mods.update(p for p in mod.split(".") if p and p not in ("app", "backend"))
    active_pkgs.add(mod)
    if "." in mod:
        active_pkgs.add(mod.rsplit(".", 1)[0])


def _activate_reexp_mods(
    resolved_mods: dict[tuple[str, str], str],
    target_mods: set[str],
    active_mods: set[str],
    active_pkgs: set[str],
) -> None:
    changed = True
    while changed:
        changed = False
        for (owner, name), tgt in resolved_mods.items():
            if owner not in active_pkgs and _mod_reaches(tgt, target_mods):
                _add_mod_parts(owner, active_mods, active_pkgs)
                active_mods.add(name)
                target_mods.add(owner)
                changed = True
