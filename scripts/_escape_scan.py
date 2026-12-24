from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

PY_SUP_RE = re.compile(r"#\s*(?:type:\s*ignore|noqa)\b")
PY_ANY_RE = re.compile(r"(?::\s*Any\b|->\s*Any\b|\bcast\s*\()")
TS_SUP_RE = re.compile(r"@ts-ignore|@ts-expect-error|eslint-disable")
TS_CAST_RE = re.compile(r"\bas any\b|\bas unknown as\b")
TS_NN_RE = re.compile(r"[A-Za-z0-9_\)\]][!][.\[]")


def collect_escapes(root: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    backend_dir = root / "backend"
    if backend_dir.is_dir():
        for p in sorted(backend_dir.rglob("*.py")):
            if ".venv" in p.parts:
                continue
            rel = p.relative_to(root).as_posix()
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                for _ in PY_SUP_RE.finditer(line):
                    counts[f"escape|{rel}|py_suppression"] += 1
                for _ in PY_ANY_RE.finditer(line):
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
