"""Diagnostic baseline ratchet for ruff, pyright, tsc, suppressions, and unsafe casts.

Fails non-zero if any (tool, file, code) count exceeds policy/diagnostic-baseline.json
or if a new diagnostic key appears. Supports --write-baseline and --check.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = ROOT / "policy" / "diagnostic-baseline.json"

PY_SUP_RE = re.compile(r"#\s*(?:type:\s*ignore|noqa)\b")
PY_ANY_RE = re.compile(r"(?::\s*Any\b|->\s*Any\b|\bcast\s*\()")
TS_SUP_RE = re.compile(r"@ts-ignore|@ts-expect-error|eslint-disable")
TS_CAST_RE = re.compile(r"\bas any\b|\bas unknown as\b")
TS_NN_RE = re.compile(r"[A-Za-z0-9_\)\]][!][.\[]")


def _rel(root: Path, raw_path: str) -> str:
    p = Path(raw_path)
    if not p.is_absolute():
        p = (root / p).resolve()
    try:
        return p.relative_to(root.resolve()).as_posix()
    except ValueError:
        return raw_path


def _find_bin(name: str, explicit_python: str | None) -> str | None:
    if explicit_python:
        cand = Path(explicit_python).parent / name
        if cand.is_file():
            return str(cand)
    return shutil.which(name)


def _collect_ruff(root: Path, explicit_python: str | None) -> Counter[str]:
    counts: Counter[str] = Counter()
    ruff = _find_bin("ruff", explicit_python)
    if not ruff:
        raise RuntimeError("ruff not found on PATH or next to --python")
    proc = subprocess.run(
        [ruff, "check", "--output-format", "json", "--config", str(root / "backend" / "pyproject.toml"), "app"],
        cwd=str(root / "backend"),
        capture_output=True,
        text=True,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"ruff failed rc={proc.returncode}: {proc.stderr[:400]}")
    items = json.loads(proc.stdout or "[]")
    for item in items:
        code = item.get("code") or "UNKNOWN"
        rel = _rel(root, item.get("filename", ""))
        counts[f"ruff|{rel}|{code}"] += 1
    return counts


def _collect_pyright(root: Path, explicit_python: str | None) -> Counter[str]:
    counts: Counter[str] = Counter()
    pyright = _find_bin("pyright", explicit_python)
    if not pyright:
        raise RuntimeError("pyright not found on PATH or next to --python")
    cmd = [pyright, "--project", str(root / "backend" / "pyproject.toml"), "--outputjson"]
    if explicit_python:
        cmd.extend(["--pythonpath", explicit_python])
    proc = subprocess.run(cmd, cwd=str(root / "backend"), capture_output=True, text=True)
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"pyright failed rc={proc.returncode}: {proc.stderr[:400]}")
    data = json.loads(proc.stdout or "{}")
    for diag in data.get("generalDiagnostics", []):
        if diag.get("severity") != "error":
            continue
        rule = diag.get("rule") or "unknown"
        rel = _rel(root, diag.get("file", ""))
        counts[f"pyright|{rel}|{rule}"] += 1
    return counts


def _collect_tsc(root: Path, frontend_dir: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    tsc = frontend_dir / "node_modules" / ".bin" / "tsc"
    if not tsc.is_file():
        return counts
    proc = subprocess.run([str(tsc), "--noEmit"], cwd=str(frontend_dir), capture_output=True, text=True)
    if proc.returncode not in (0, 1, 2):
        raise RuntimeError(f"tsc failed rc={proc.returncode}: {proc.stderr[:400]}")
    pat = re.compile(r"^(.+?)\(\d+,\d+\):\s+error\s+(TS\d+):")
    for line in (proc.stdout + "\n" + proc.stderr).splitlines():
        m = pat.match(line.strip())
        if m:
            rel = _rel(root, str((frontend_dir / m.group(1)).resolve()))
            counts[f"tsc|{rel}|{m.group(2)}"] += 1
    return counts


def _collect_escapes(root: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    py_files = sorted(p for p in (root / "backend").rglob("*.py") if ".venv" not in p.parts)
    for p in py_files:
        rel = p.relative_to(root).as_posix()
        txt = p.read_text(encoding="utf-8", errors="ignore")
        for line in txt.splitlines():
            for _ in PY_SUP_RE.findall(line):
                counts[f"escape|{rel}|py_suppression"] += 1
            for _ in PY_ANY_RE.findall(line):
                counts[f"escape|{rel}|py_any_or_cast"] += 1

    ts_files = sorted(list((root / "frontend" / "src").rglob("*.ts")) + list((root / "frontend" / "src").rglob("*.tsx")))
    for p in ts_files:
        rel = p.relative_to(root).as_posix()
        txt = p.read_text(encoding="utf-8", errors="ignore")
        for line in txt.splitlines():
            if TS_SUP_RE.search(line):
                counts[f"escape|{rel}|ts_suppression"] += 1
            if TS_CAST_RE.search(line):
                counts[f"escape|{rel}|ts_unsafe_cast"] += 1
            cleaned = line.replace("!==", "").replace("!=", "")
            if TS_NN_RE.search(cleaned):
                counts[f"escape|{rel}|ts_non_null"] += 1
    return counts


def collect_all(root: Path, explicit_python: str | None, frontend_dir: Path | None) -> dict[str, int]:
    merged: Counter[str] = Counter()
    merged.update(_collect_ruff(root, explicit_python))
    merged.update(_collect_pyright(root, explicit_python))
    merged.update(_collect_tsc(root, frontend_dir or (root / "frontend")))
    merged.update(_collect_escapes(root))
    return dict(sorted(merged.items()))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    parser.add_argument("--python", default=None)
    parser.add_argument("--frontend-dir", type=Path, default=None)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write-baseline", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args()

    current = collect_all(args.root.resolve(), args.python, args.frontend_dir)
    totals: Counter[str] = Counter()
    for key, val in current.items():
        totals[key.split("|", 1)[0]] += val

    if args.write_baseline:
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        payload = {"totals": dict(sorted(totals.items())), "counts": current}
        args.baseline.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote baseline {args.baseline} totals={dict(sorted(totals.items()))}")
        return 0

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))["counts"]
    regressions = []
    improvements = 0
    for key, val in current.items():
        prev = baseline.get(key, 0)
        if val > prev:
            regressions.append(f"  REGRESSION {key}: {prev} -> {val}")
    for key, prev in baseline.items():
        if current.get(key, 0) < prev:
            improvements += prev - current.get(key, 0)

    if regressions:
        print(f"FAIL: {len(regressions)} diagnostic ratchet regressions:")
        print("\n".join(regressions[:50]))
        return 1
    print(f"PASS: 0 regressions (debt reduced by {improvements}); totals={dict(sorted(totals.items()))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
