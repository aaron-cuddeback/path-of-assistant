"""F14 monotonic file-line ratchet check shared by scripts/fitness_checks.py."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

F14_MAX_FILE_LINES = 400
F14_BASELINE_REL = "policy/file-size-baseline.json"
_SKIP_DIRS = frozenset(
    {".git", "node_modules", ".next", "out", ".venv", "__pycache__", ".quarantine", "dist", ".pytest_cache", ".ruff_cache", ".hypothesis"}
)

if TYPE_CHECKING:
    from scripts import _fitness_common as _FC
else:
    _FC_SPEC = importlib.util.spec_from_file_location("_poa_fc", Path(__file__).resolve().with_name("_fitness_common.py"))
    if _FC_SPEC is None or _FC_SPEC.loader is None:
        raise RuntimeError("Missing _fitness_common.py")
    _FC = importlib.util.module_from_spec(_FC_SPEC)
    _FC_SPEC.loader.exec_module(_FC)
_is_obj_tuple = _FC.is_obj_tuple
_is_obj_dict = _FC.is_obj_dict


class _SnapshotLike(Protocol):
    raw_files: Mapping[str, bytes]


def _load_enforced_prefixes() -> tuple[str, ...]:
    path = Path(__file__).resolve().with_name("_fitness_shape.py")
    existing = sys.modules.get("_poa_fitness_shape")
    existing_file = getattr(existing, "__file__", None)
    if existing is not None and isinstance(existing_file, str) and Path(existing_file).resolve() == path:
        mod = existing
    else:
        spec = importlib.util.spec_from_file_location("_poa_fitness_shape", path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Could not load {path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["_poa_fitness_shape"] = mod
    prefixes: object = getattr(mod, "F13_ENFORCED_PREFIXES", None)
    if not _is_obj_tuple(prefixes):
        raise RuntimeError("Missing F13_ENFORCED_PREFIXES in _fitness_shape.py")
    return tuple(x for x in prefixes if isinstance(x, str))


ENFORCED_PREFIXES = (*_load_enforced_prefixes(), "backend/tests/")


def _count_lines(raw: bytes) -> int:
    if not raw:
        return 0
    normalized = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return normalized.count(b"\n") + (0 if normalized.endswith(b"\n") else 1)


def _parse_baseline_map(parsed: object) -> tuple[dict[str, int], str | None]:
    if not _is_obj_dict(parsed):
        return {}, f"invalid {F14_BASELINE_REL}: root must be a JSON object"
    out: dict[str, int] = {}
    for k, v in parsed.items():
        if not isinstance(k, str) or isinstance(v, bool) or not isinstance(v, int):
            return {}, f"invalid {F14_BASELINE_REL}: entries must map str to int"
        out[k] = v
    return out, None


def _load_baseline(root: Path) -> tuple[dict[str, int], str | None]:
    path = root / F14_BASELINE_REL
    if path.is_symlink():
        return {}, f"symlinked {F14_BASELINE_REL} is disallowed"
    if not path.is_file():
        return {}, None
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"invalid {F14_BASELINE_REL}: {exc}"
    return _parse_baseline_map(parsed)


def generate_file_size_baseline(root: Path) -> dict[str, int]:
    """Return sorted {rel: line_count} for enforced Python files exceeding F14_MAX_FILE_LINES."""
    resolved = root.resolve()
    baseline: dict[str, int] = {}
    for dirpath, dirnames, filenames in os.walk(resolved):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for fname in sorted(filenames):
            if not fname.endswith(".py"):
                continue
            path = Path(dirpath) / fname
            if path.is_symlink():
                continue
            rel = path.relative_to(resolved).as_posix()
            if not rel.startswith(ENFORCED_PREFIXES):
                continue
            count = _count_lines(path.read_bytes())
            if count > F14_MAX_FILE_LINES:
                baseline[rel] = count
    return dict(sorted(baseline.items()))


def _check_f14_symlinks(snap: _SnapshotLike) -> str | None:
    return _FC.check_py_symlinks(snap, ENFORCED_PREFIXES, "F14")


def check_f14(snap: _SnapshotLike, root: Path) -> str | None:
    """Enforce monotonic file-line ratchet against F14_BASELINE_REL (default 400 lines)."""
    baseline, err = _load_baseline(root)
    if err is not None:
        return err
    sym_err = _check_f14_symlinks(snap)
    if sym_err is not None:
        return sym_err
    for rel in sorted(snap.raw_files):
        if not rel.endswith(".py") or not rel.startswith(ENFORCED_PREFIXES):
            continue
        count = _count_lines(snap.raw_files[rel])
        limit = baseline.get(rel, F14_MAX_FILE_LINES)
        if count > limit:
            return (
                f"{rel} has {count} > limit {limit} lines "
                "(split new helpers or tests into a focused sibling module instead of growing an oversized file)"
            )
    return None
