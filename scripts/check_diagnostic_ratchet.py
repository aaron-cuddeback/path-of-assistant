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


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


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
    "backend/app/security/_os_keyrings.py",
    "backend/app/security/env_scrub.py",
    "backend/app/security/http_guard.py",
    "backend/app/security/pob_sandbox.py",
    "backend/app/security/secret_store.py",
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


def _parse_one_ruff_item(entry: object) -> RuffItem | None:
    if not _is_obj_dict(entry):
        return None
    code_raw = entry.get("code")
    file_raw = entry.get("filename")
    code = code_raw if isinstance(code_raw, str) and code_raw else "UNKNOWN"
    filename = file_raw if isinstance(file_raw, str) else ""
    return {"code": code, "filename": filename}


def _parse_ruff_items(raw: str) -> list[RuffItem]:
    data: object = json.loads(raw or "[]")
    if not _is_obj_list(data):
        raise ValueError("Expected JSON list from ruff")
    out: list[RuffItem] = []
    for entry in data:
        item = _parse_one_ruff_item(entry)
        if item is not None:
            out.append(item)
    return out


def _parse_one_pyright_diag(entry: object) -> PyrightDiag | None:
    if not _is_obj_dict(entry):
        return None
    sev_raw = entry.get("severity")
    rule_raw = entry.get("rule")
    file_raw = entry.get("file")
    severity = sev_raw if isinstance(sev_raw, str) else ""
    rule = rule_raw if isinstance(rule_raw, str) and rule_raw else "unknown"
    file_path = file_raw if isinstance(file_raw, str) else ""
    return {"severity": severity, "rule": rule, "file": file_path}


def _parse_pyright_diags(raw: str) -> list[PyrightDiag]:
    data: object = json.loads(raw or "{}")
    if not _is_obj_dict(data):
        raise ValueError("Expected JSON object from pyright")
    diags = data.get("generalDiagnostics")
    if not _is_obj_list(diags):
        return []
    out: list[PyrightDiag] = []
    for entry in diags:
        diag = _parse_one_pyright_diag(entry)
        if diag is not None:
            out.append(diag)
    return out


def _parse_str_int_map(raw: object, field: str) -> dict[str, int]:
    if not _is_obj_dict(raw):
        raise ValueError("Diagnostic baseline must contain object fields 'totals' and 'counts'")
    out: dict[str, int] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or isinstance(v, bool) or not isinstance(v, int):
            raise ValueError(f"Diagnostic baseline '{field}' must map str to int")
        out[k] = v
    return out


def parse_diagnostic_baseline(raw: str) -> DiagnosticBaseline:
    data: object = json.loads(raw)
    if not _is_obj_dict(data):
        raise ValueError("Diagnostic baseline must be a JSON object")
    return {
        "totals": _parse_str_int_map(data.get("totals"), "totals"),
        "counts": _parse_str_int_map(data.get("counts"), "counts"),
    }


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


def _find_in_dirs(dirs: tuple[Path, ...], names: tuple[str, ...]) -> Path | None:
    for search_dir in dirs:
        for cand_name in names:
            cand = search_dir / cand_name
            if cand.is_file():
                return cand
    return None


def _find_bin(name: str, explicit_python: str | None) -> Path | None:
    names = (name, f"{name}.exe", f"{name}.cmd") if sys.platform == "win32" else (name,)
    if explicit_python:
        py_dir = Path(explicit_python).parent
        found_local = _find_in_dirs((py_dir, py_dir / "Scripts"), names)
        if found_local is not None:
            return found_local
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


def _is_tcb_key(key: str, tcb_set: frozenset[str]) -> bool:
    parts = key.split("|", 2)
    return len(parts) == 3 and parts[1] in tcb_set


def _compute_totals(counts: dict[str, int]) -> dict[str, int]:
    totals: Counter[str] = Counter()
    for key, val in counts.items():
        totals[key.split("|", 1)[0]] += val
    return dict(sorted(totals.items()))


def _write_baseline(baseline_path: Path, current: dict[str, int], tcb_set: frozenset[str]) -> int:
    legacy_counts = {k: v for k, v in current.items() if not _is_tcb_key(k, tcb_set)}
    legacy_totals = _compute_totals(legacy_counts)
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"totals": legacy_totals, "counts": legacy_counts}
    baseline_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote baseline {baseline_path} totals={legacy_totals}")
    return 0


def _tcb_ceiling(parts: list[str]) -> int:
    if parts[0] == "ruff" and parts[2] == "S603":
        return TCB_S603_CEILINGS.get(parts[1], 0)
    return 0


def _evaluate_entry(key: str, val: int, baseline: dict[str, int], tcb_set: frozenset[str]) -> str | None:
    parts = key.split("|", 2)
    if len(parts) == 3 and parts[1] in tcb_set:
        ceiling = _tcb_ceiling(parts)
        return f"  TCB_ZERO_DEBT {key}: {val} > {ceiling}" if val > ceiling else None
    prev = baseline.get(key, 0)
    return f"  REGRESSION {key}: {prev} -> {val}" if val > prev else None


def _check_baseline(baseline_path: Path, current: dict[str, int], tcb_set: frozenset[str]) -> int:
    baseline = parse_diagnostic_baseline(baseline_path.read_text(encoding="utf-8"))["counts"]
    regressions = [
        err for key, val in current.items() if (err := _evaluate_entry(key, val, baseline, tcb_set)) is not None
    ]
    improvements = sum(prev - current.get(key, 0) for key, prev in baseline.items() if current.get(key, 0) < prev)
    if regressions:
        print(f"FAIL: {len(regressions)} diagnostic ratchet regressions:")
        print("\n".join(regressions[:50]))
        return 1
    print(f"PASS: 0 regressions (debt reduced by {improvements}); totals={_compute_totals(current)}")
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    parser.add_argument("--python", default=None)
    parser.add_argument("--frontend-dir", type=Path, default=None)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write-baseline", action="store_true")
    mode.add_argument("--check", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    current = collect_all(args.root.resolve(), args.python, args.frontend_dir)
    tcb_set = frozenset(TCB_ALL_FILES)
    if args.write_baseline:
        return _write_baseline(args.baseline, current, tcb_set)
    return _check_baseline(args.baseline, current, tcb_set)


if __name__ == "__main__":
    raise SystemExit(main())
