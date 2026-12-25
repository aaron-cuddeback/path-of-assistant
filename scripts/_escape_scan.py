from __future__ import annotations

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


def collect_escapes(root: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    py_set: set[Path] = set()
    backend_dir = root / "backend"
    if backend_dir.is_dir():
        py_set.update(p for p in backend_dir.rglob("*.py") if ".venv" not in p.parts)
    for rel in TCB_ALL_FILES:
        cand = root / rel
        if cand.is_file():
            py_set.add(cand)
    tcb_py_set = frozenset(TCB_PYTHON_FILES)
    for p in sorted(py_set):
        rel = p.relative_to(root).as_posix()
        in_tcb_py = rel in tcb_py_set
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            for _ in PY_SUP_RE.finditer(line):
                counts[f"escape|{rel}|py_suppression"] += 1
            for _ in PY_ANY_RE.finditer(line):
                counts[f"escape|{rel}|py_any_or_cast"] += 1
            if in_tcb_py:
                for _ in TCB_EXTRA_ANY_RE.finditer(line):
                    counts[f"escape|{rel}|py_any_or_cast"] += 1

    fe_src = root / "frontend" / "src"
    if fe_src.is_dir():
        ts_files = sorted(list(fe_src.rglob("*.ts")) + list(fe_src.rglob("*.tsx")))
        for p in ts_files:
            rel = p.relative_to(root).as_posix()
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                if TS_SUP_RE.search(line):
                    counts[f"escape|{rel}|ts_suppression"] += 1
                if TS_CAST_RE.search(line):
                    counts[f"escape|{rel}|ts_unsafe_cast"] += 1
                cleaned = line.replace("!==", "").replace("!=", "")
                if TS_NN_RE.search(cleaned):
                    counts[f"escape|{rel}|ts_non_null"] += 1
    return counts
