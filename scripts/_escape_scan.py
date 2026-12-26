from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path

PY_SUP_RE = re.compile(r"#\s*(?:(?:ruff|flake8):\s*)?noqa\b|#\s*(?:type|pyright):\s*ignore\b")
PY_ANY_RE = re.compile(r"(?::\s*Any\b|->\s*Any\b|\bcast\s*\()")
TCB_EXTRA_ANY_RE = re.compile(r"(?:\bcast\s+as\b|=\s*Any\b)")
TS_SUP_RE = re.compile(r"@ts-ignore|@ts-expect-error|eslint-disable")
TS_CAST_RE = re.compile(r"\bas any\b|\bas unknown as\b")
TS_NN_RE = re.compile(r"[A-Za-z0-9_\)\]][!][.\[]")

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


def _walk_suffixes(base: Path, suffixes: tuple[str, ...]) -> list[Path]:
    if not base.is_dir():
        return []
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_WALK_DIRS)
        dp = Path(dirpath)
        for fname in sorted(filenames):
            if fname.endswith(suffixes):
                out.append(dp / fname)
    return out


def _collect_python_targets(root: Path) -> list[Path]:
    py_set: set[Path] = set(_walk_suffixes(root / "backend", (".py",)))
    for rel in TCB_ALL_FILES:
        cand = root / rel
        if cand.is_file():
            py_set.add(cand)
    return sorted(py_set)


def _scan_python_file(root: Path, p: Path, tcb_py_set: frozenset[str], counts: Counter[str]) -> None:
    text = p.read_text(encoding="utf-8", errors="ignore")
    if not any(tok in text for tok in ("noqa", "ignore", "Any", "cast")):
        return
    rel = p.relative_to(root).as_posix()
    in_tcb_py = rel in tcb_py_set
    for line in text.splitlines():
        sup_hits = len(PY_SUP_RE.findall(line))
        if sup_hits:
            counts[f"escape|{rel}|py_suppression"] += sup_hits
        any_hits = len(PY_ANY_RE.findall(line)) + (len(TCB_EXTRA_ANY_RE.findall(line)) if in_tcb_py else 0)
        if any_hits:
            counts[f"escape|{rel}|py_any_or_cast"] += any_hits


def _scan_ts_file(root: Path, p: Path, counts: Counter[str]) -> None:
    text = p.read_text(encoding="utf-8", errors="ignore")
    if not any(tok in text for tok in ("@ts-", "eslint-disable", "as ", "!")):
        return
    rel = p.relative_to(root).as_posix()
    for line in text.splitlines():
        if TS_SUP_RE.search(line):
            counts[f"escape|{rel}|ts_suppression"] += 1
        if TS_CAST_RE.search(line):
            counts[f"escape|{rel}|ts_unsafe_cast"] += 1
        cleaned = line.replace("!==", "").replace("!=", "")
        if TS_NN_RE.search(cleaned):
            counts[f"escape|{rel}|ts_non_null"] += 1


def collect_escapes(root: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    tcb_py_set = frozenset(TCB_PYTHON_FILES)
    for p in _collect_python_targets(root):
        _scan_python_file(root, p, tcb_py_set, counts)
    for p in sorted(_walk_suffixes(root / "frontend" / "src", (".ts", ".tsx"))):
        _scan_ts_file(root, p, counts)
    return counts
