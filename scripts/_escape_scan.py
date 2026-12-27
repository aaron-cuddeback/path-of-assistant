from __future__ import annotations

import functools
import os
import re
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

PY_SUP_RE = re.compile(r"#[ \t]*(?:(?:ruff|flake8):[ \t]*)?noqa\b|#[ \t]*(?:type|pyright):[ \t]*ignore\b")
PY_ANY_RE = re.compile(r"(?::[ \t]*Any\b|->[ \t]*Any\b|\bcast[ \t]*\()")
TCB_EXTRA_ANY_RE = re.compile(r"(?:\bcast[ \t]+as\b|=[ \t]*Any\b)")
TS_SUP_RE = re.compile(r"(?m)^[^\n]*(?:@ts-ignore|@ts-expect-error|eslint-disable)")
TS_CAST_RE = re.compile(r"(?m)^[^\n]*(?:\bas any\b|\bas unknown as\b)")
TS_NN_RE = re.compile(r"(?m)^[^\n]*[A-Za-z0-9_\)\]][!][.\[]")

TCB_PYTHON_FILES: tuple[str, ...] = (
    "backend/app/ai/__init__.py",
    "backend/app/ai/mcp_chat.py",
    "backend/app/pob_engine/__init__.py",
    "backend/app/pob_engine/worker.py",
    "backend/app/security/__init__.py",
    "backend/app/security/env_scrub.py",
    "backend/app/security/http_guard.py",
    "backend/app/security/pob_sandbox.py",
    "backend/app/security/updater_guard.py",
    "installer/build_release.py",
    "scripts/fitness_checks.py",
)
TCB_ALL_FILES: tuple[str, ...] = (
    *TCB_PYTHON_FILES,
    "backend/app/pob_engine/capability_jail.lua",
)
_SKIP_WALK_DIRS = frozenset({".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".hypothesis", "node_modules", ".git"})


def _prune_skip_dirs(dirnames: list[str]) -> None:
    dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_WALK_DIRS)


def _matching_files(dirpath: str, filenames: list[str], suffixes: tuple[str, ...]) -> list[Path]:
    dp = Path(dirpath)
    return [dp / fname for fname in sorted(filenames) if fname.endswith(suffixes)]


def _walk_suffixes(base: Path, suffixes: tuple[str, ...]) -> list[Path]:
    if not base.is_dir():
        return []
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(base):
        _prune_skip_dirs(dirnames)
        out.extend(_matching_files(dirpath, filenames, suffixes))
    return out


def _collect_python_targets(root: Path) -> list[Path]:
    py_set: set[Path] = set(_walk_suffixes(root / "backend", (".py",)))
    for rel in TCB_ALL_FILES:
        cand = root / rel
        if cand.is_file():
            py_set.add(cand)
    return sorted(py_set)


def _read_rel_text(root: Path, p: Path) -> tuple[str, str]:
    return p.relative_to(root).as_posix(), p.read_text(encoding="utf-8", errors="ignore")


def _has_py_escape_hint(text: str) -> bool:
    for tok in ("noqa", "ignore", "Any", "cast"):
        if tok in text:
            return True
    return False


def _py_any_hit_count(rel: str, text: str, tcb_py_set: frozenset[str]) -> int:
    extra = len(TCB_EXTRA_ANY_RE.findall(text)) if rel in tcb_py_set else 0
    return len(PY_ANY_RE.findall(text)) + extra


def _scan_python_text(rel: str, text: str, tcb_py_set: frozenset[str], counts: Counter[str]) -> None:
    if not _has_py_escape_hint(text):
        return
    sup_hits = len(PY_SUP_RE.findall(text))
    if sup_hits:
        counts[f"escape|{rel}|py_suppression"] += sup_hits
    any_hits = _py_any_hit_count(rel, text, tcb_py_set)
    if any_hits:
        counts[f"escape|{rel}|py_any_or_cast"] += any_hits


def _record_ts_hits(key: str, rx: re.Pattern[str], text: str, counts: Counter[str]) -> None:
    hits = len(rx.findall(text))
    if hits:
        counts[key] += hits


_TS_SCAN_RULES: tuple[tuple[str, re.Pattern[str], tuple[str, ...], bool], ...] = (
    ("ts_suppression", TS_SUP_RE, ("@ts-", "eslint-disable"), False),
    ("ts_unsafe_cast", TS_CAST_RE, (" as ",), False),
    ("ts_non_null", TS_NN_RE, ("!.", "!["), True),
)


def _has_any_token(text: str, tokens: tuple[str, ...]) -> bool:
    return any(tok in text for tok in tokens)


def _ts_rule_text(text: str, *, strip_neq: bool) -> str:
    return text.replace("!==", "").replace("!=", "") if strip_neq else text


def _scan_ts_text(rel: str, text: str, counts: Counter[str]) -> None:
    for kind, rx, tokens, strip_neq in _TS_SCAN_RULES:
        if _has_any_token(text, tokens):
            _record_ts_hits(f"escape|{rel}|{kind}", rx, _ts_rule_text(text, strip_neq=strip_neq), counts)


def _is_preloaded_py_target(rel: str, tcb_all_set: frozenset[str]) -> bool:
    return (rel.startswith("backend/") and rel.endswith(".py")) or rel in tcb_all_set


def _is_preloaded_ts_target(rel: str) -> bool:
    return rel.startswith("frontend/src/") and rel.endswith((".ts", ".tsx"))


def _entries_from_preloaded(
    preloaded: Mapping[str, str],
    tcb_all_set: frozenset[str],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    py_entries: list[tuple[str, str]] = []
    ts_entries: list[tuple[str, str]] = []
    for rel in sorted(preloaded):
        if _is_preloaded_py_target(rel, tcb_all_set):
            py_entries.append((rel, preloaded[rel]))
        elif _is_preloaded_ts_target(rel):
            ts_entries.append((rel, preloaded[rel]))
    return py_entries, ts_entries


def collect_escapes(root: Path, preloaded: Mapping[str, str] | None = None) -> Counter[str]:
    counts: Counter[str] = Counter()
    tcb_py_set = frozenset(TCB_PYTHON_FILES)
    if preloaded is not None:
        py_entries, ts_entries = _entries_from_preloaded(preloaded, frozenset(TCB_ALL_FILES))
    else:
        reader = functools.partial(_read_rel_text, root)
        py_entries = list(map(reader, _collect_python_targets(root)))
        ts_entries = list(map(reader, sorted(_walk_suffixes(root / "frontend" / "src", (".ts", ".tsx")))))
    for rel, text in py_entries:
        _scan_python_text(rel, text, tcb_py_set, counts)
    for rel, text in ts_entries:
        _scan_ts_text(rel, text, counts)
    return counts
