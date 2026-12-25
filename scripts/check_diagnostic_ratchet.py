from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict, TypeGuard


def _is_escape_collector(obj: object) -> TypeGuard[Callable[[Path], Counter[str]]]:
    return callable(obj)


def _load_collect_escapes() -> Callable[[Path], Counter[str]]:
    path = Path(__file__).resolve().with_name("_escape_scan.py")
    existing = sys.modules.get("_poa_escape_scan")
    existing_file = getattr(existing, "__file__", None)
    if existing is not None and isinstance(existing_file, str) and Path(existing_file).resolve() == path:
        fn: object = getattr(existing, "collect_escapes", None)
        if _is_escape_collector(fn):
            return fn
    spec = importlib.util.spec_from_file_location("_poa_escape_scan", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules["_poa_escape_scan"] = mod
    fn = getattr(mod, "collect_escapes", None)
    if not _is_escape_collector(fn):
        raise RuntimeError(f"Missing callable collect_escapes in {path}")
    return fn


collect_escapes = _load_collect_escapes()

ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = ROOT / "policy" / "diagnostic-baseline.json"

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
EXTRA_TCB_TARGETS: tuple[str, ...] = (
    "installer/build_release.py",
    "scripts/fitness_checks.py",
)
TCB_S603_CEILINGS: dict[str, int] = {
    "backend/app/pob_engine/__init__.py": 1,
    "installer/build_release.py": 4,
}


class RuffItem(TypedDict):
    code: str
    filename: str


class PyrightDiag(TypedDict):
    severity: str
    rule: str
    file: str


class DiagnosticBaseline(TypedDict):
    totals: dict[str, int]
    counts: dict[str, int]


def _parse_ruff_items(raw: str) -> list[RuffItem]:
    data: object = json.loads(raw or "[]")
    if not isinstance(data, list):
        raise ValueError("Expected JSON list from ruff")
    out: list[RuffItem] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        code_raw = entry.get("code")
        file_raw = entry.get("filename")
        code = code_raw if isinstance(code_raw, str) and code_raw else "UNKNOWN"
        filename = file_raw if isinstance(file_raw, str) else ""
        out.append({"code": code, "filename": filename})
    return out


def _parse_pyright_diags(raw: str) -> list[PyrightDiag]:
    data: object = json.loads(raw or "{}")
    if not isinstance(data, dict):
        raise ValueError("Expected JSON object from pyright")
    diags = data.get("generalDiagnostics")
    if not isinstance(diags, list):
        return []
    out: list[PyrightDiag] = []
    for entry in diags:
        if not isinstance(entry, dict):
            continue
        sev_raw = entry.get("severity")
        rule_raw = entry.get("rule")
        file_raw = entry.get("file")
        severity = sev_raw if isinstance(sev_raw, str) else ""
        rule = rule_raw if isinstance(rule_raw, str) and rule_raw else "unknown"
        file_path = file_raw if isinstance(file_raw, str) else ""
        out.append({"severity": severity, "rule": rule, "file": file_path})
    return out


def parse_diagnostic_baseline(raw: str) -> DiagnosticBaseline:
    data: object = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Diagnostic baseline must be a JSON object")
    totals_raw = data.get("totals")
    counts_raw = data.get("counts")
    if not isinstance(totals_raw, dict) or not isinstance(counts_raw, dict):
        raise ValueError("Diagnostic baseline must contain object fields 'totals' and 'counts'")
    totals: dict[str, int] = {}
    for k, v in totals_raw.items():
        if not isinstance(k, str) or isinstance(v, bool) or not isinstance(v, int):
            raise ValueError("Diagnostic baseline 'totals' must map str to int")
        totals[k] = v
    counts: dict[str, int] = {}
    for k, v in counts_raw.items():
        if not isinstance(k, str) or isinstance(v, bool) or not isinstance(v, int):
            raise ValueError("Diagnostic baseline 'counts' must map str to int")
        counts[k] = v
    return {"totals": totals, "counts": counts}


def _rel(root: Path, raw_path: str, base: Path | None = None) -> str:
    p = Path(raw_path)
    if not p.is_absolute():
        p = ((base or root) / p).resolve()
    try:
        return p.relative_to(root.resolve()).as_posix()
    except ValueError:
        return raw_path


def _backend_tool_targets(root: Path) -> list[Path]:
    targets = [Path("app")]
    for rel in EXTRA_TCB_TARGETS:
        cand = root / rel
        if cand.is_file():
            targets.append(cand.resolve())
    return targets


def _find_bin(name: str, explicit_python: str | None) -> Path | None:
    names = (name, f"{name}.exe", f"{name}.cmd") if sys.platform == "win32" else (name,)
    if explicit_python:
        py_dir = Path(explicit_python).parent
        for search_dir in (py_dir, py_dir / "Scripts"):
            for cand_name in names:
                cand = search_dir / cand_name
                if cand.is_file():
                    return cand
    for cand_name in names:
        found = shutil.which(cand_name)
        if found:
            return Path(found)
    return None


def _collect_ruff(root: Path, explicit_python: str | None) -> Counter[str]:
    counts: Counter[str] = Counter()
    ruff = _find_bin("ruff", explicit_python)
    if ruff is None:
        raise RuntimeError("ruff not found on PATH or next to --python")
    backend_dir = root / "backend"
    targets = [str(t) for t in _backend_tool_targets(root)]
    proc = subprocess.run(
        [str(ruff), "check", "--output-format", "json", "--config", str(backend_dir / "pyproject.toml"), *targets],
        cwd=str(backend_dir),
        capture_output=True,
        text=True,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"ruff failed rc={proc.returncode}: {proc.stderr[:400]}")
    for item in _parse_ruff_items(proc.stdout):
        rel = _rel(root, item["filename"], base=backend_dir)
        counts[f"ruff|{rel}|{item['code']}"] += 1
    return counts


def _collect_pyright(root: Path, explicit_python: str | None) -> Counter[str]:
    counts: Counter[str] = Counter()
    pyright = _find_bin("pyright", explicit_python)
    if pyright is None:
        raise RuntimeError("pyright not found on PATH or next to --python")
    backend_dir = root / "backend"
    targets = [str(t) for t in _backend_tool_targets(root)]
    cmd = [str(pyright), "--project", str(backend_dir / "pyproject.toml"), "--outputjson"]
    if explicit_python:
        cmd.extend(["--pythonpath", explicit_python])
    cmd.extend(targets)
    proc = subprocess.run(cmd, cwd=str(backend_dir), capture_output=True, text=True)
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"pyright failed rc={proc.returncode}: {proc.stderr[:400]}")
    for diag in _parse_pyright_diags(proc.stdout):
        if diag["severity"] != "error":
            continue
        rel = _rel(root, diag["file"], base=backend_dir)
        counts[f"pyright|{rel}|{diag['rule']}"] += 1
    return counts


def _collect_tsc(root: Path, frontend_dir: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    tsc_name = "tsc.cmd" if sys.platform == "win32" else "tsc"
    tsc = frontend_dir / "node_modules" / ".bin" / tsc_name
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


def collect_all(root: Path, explicit_python: str | None, frontend_dir: Path | None) -> dict[str, int]:
    merged: Counter[str] = Counter()
    merged.update(_collect_ruff(root, explicit_python))
    merged.update(_collect_pyright(root, explicit_python))
    merged.update(_collect_tsc(root, frontend_dir or (root / "frontend")))
    merged.update(collect_escapes(root))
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
        tcb_set = frozenset(TCB_ALL_FILES)
        legacy_counts = {
            k: v for k, v in current.items() if len(k.split("|", 2)) != 3 or k.split("|", 2)[1] not in tcb_set
        }
        legacy_totals: Counter[str] = Counter()
        for key, val in legacy_counts.items():
            legacy_totals[key.split("|", 1)[0]] += val
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        payload = {"totals": dict(sorted(legacy_totals.items())), "counts": legacy_counts}
        args.baseline.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote baseline {args.baseline} totals={dict(sorted(legacy_totals.items()))}")
        return 0

    baseline = parse_diagnostic_baseline(args.baseline.read_text(encoding="utf-8"))["counts"]
    tcb_set = frozenset(TCB_ALL_FILES)
    regressions: list[str] = []
    improvements = 0
    for key, val in current.items():
        parts = key.split("|", 2)
        if len(parts) == 3 and parts[1] in tcb_set:
            ceiling = TCB_S603_CEILINGS.get(parts[1], 0) if (parts[0] == "ruff" and parts[2] == "S603") else 0
            if val > ceiling:
                regressions.append(f"  TCB_ZERO_DEBT {key}: {val} > {ceiling}")
            continue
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
