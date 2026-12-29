from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import TypedDict, TypeGuard

ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = ROOT / "policy" / "diagnostic-baseline.json"
TCB_S603_CEILINGS: dict[str, int] = {
    "backend/app/pob_engine/__init__.py": 1, "installer/build_release.py": 4, "scripts/check_diagnostic_ratchet.py": 3,
}


def _is_escape_collector(obj: object) -> TypeGuard[Callable[[Path], Counter[str]]]:
    return callable(obj)
def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)
def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)
def _is_obj_tuple(val: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(val, tuple)
def _is_str_tuple(val: object) -> TypeGuard[tuple[str, ...]]:
    return _is_obj_tuple(val) and all(isinstance(x, str) for x in val)


def _load_escape_scan_mod() -> ModuleType:
    path = Path(__file__).resolve().with_name("_escape_scan.py")
    existing = sys.modules.get("_poa_escape_scan")
    existing_file = getattr(existing, "__file__", None)
    if existing is not None and isinstance(existing_file, str) and Path(existing_file).resolve() == path:
        return existing
    spec = importlib.util.spec_from_file_location("_poa_escape_scan", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules["_poa_escape_scan"] = mod
    return mod


def _load_collect_escapes() -> Callable[[Path], Counter[str]]:
    mod = _load_escape_scan_mod()
    fn: object = getattr(mod, "collect_escapes", None)
    if not _is_escape_collector(fn):
        raise RuntimeError("Missing callable collect_escapes in _escape_scan.py")
    return fn


_ESCAPE_MOD = _load_escape_scan_mod()
collect_escapes: Callable[[Path], Counter[str]] = _load_collect_escapes()

_RAW_TCB_PY: object = getattr(_ESCAPE_MOD, "TCB_PYTHON_FILES", None)
_RAW_TCB_ALL: object = getattr(_ESCAPE_MOD, "TCB_ALL_FILES", None)
if not _is_str_tuple(_RAW_TCB_PY) or not _is_str_tuple(_RAW_TCB_ALL):
    raise RuntimeError("Missing TCB_PYTHON_FILES/TCB_ALL_FILES in _escape_scan.py")
TCB_PYTHON_FILES: tuple[str, ...] = _RAW_TCB_PY
TCB_ALL_FILES: tuple[str, ...] = _RAW_TCB_ALL
EXTRA_TCB_TARGETS: tuple[str, ...] = tuple(p for p in TCB_PYTHON_FILES if not p.startswith("backend/app/"))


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
    c, f = entry.get("code"), entry.get("filename")
    return {"code": c if isinstance(c, str) and c else "UNKNOWN", "filename": f if isinstance(f, str) else ""}
def _parse_ruff_items(raw: str) -> list[RuffItem]:
    data: object = json.loads(raw or "[]")
    if not _is_obj_list(data):
        raise ValueError("Expected JSON list from ruff")
    return [item for entry in data if (item := _parse_one_ruff_item(entry)) is not None]
def _parse_one_pyright_diag(entry: object) -> PyrightDiag | None:
    if not _is_obj_dict(entry):
        return None
    s, r, f = entry.get("severity"), entry.get("rule"), entry.get("file")
    return {"severity": s if isinstance(s, str) else "", "rule": r if isinstance(r, str) and r else "unknown", "file": f if isinstance(f, str) else ""}


def _parse_pyright_diags(raw: str) -> list[PyrightDiag]:
    data: object = json.loads(raw or "{}")
    if not _is_obj_dict(data):
        raise ValueError("Expected JSON object from pyright")
    diags = data.get("generalDiagnostics")
    if not _is_obj_list(diags):
        return []
    return [diag for entry in diags if (diag := _parse_one_pyright_diag(entry)) is not None]


def _parse_str_int_map(raw: object, field: str) -> dict[str, int]:
    if not _is_obj_dict(raw):
        raise ValueError("Diagnostic baseline must contain object fields 'totals' and 'counts'")
    out: dict[str, int] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or isinstance(v, bool) or not isinstance(v, int):
            raise ValueError(f"Diagnostic baseline '{field}' must map str to int")
        out[k] = v
    return out


def _compute_totals(counts: dict[str, int]) -> dict[str, int]:
    totals: Counter[str] = Counter()
    for key, val in counts.items():
        totals[key.split("|", 1)[0]] += val
    return dict(sorted(totals.items()))


def parse_diagnostic_baseline(raw: str) -> DiagnosticBaseline:
    data: object = json.loads(raw)
    if not _is_obj_dict(data):
        raise ValueError("Diagnostic baseline must be a JSON object")
    totals = _parse_str_int_map(data.get("totals"), "totals")
    counts = _parse_str_int_map(data.get("counts"), "counts")
    expected_totals = _compute_totals(counts)
    if dict(sorted(totals.items())) != expected_totals:
        raise ValueError(f"Diagnostic baseline totals mismatch: got {totals}, expected {expected_totals}")
    return {"totals": totals, "counts": counts}


def _pattern_matches_tcb(pattern: str, tcb_rel: str) -> bool:
    norm = pattern.replace("\\", "/").lstrip("./")
    backend_rel = tcb_rel.removeprefix("backend/") if tcb_rel.startswith("backend/") else ""
    candidates = [tcb_rel] + ([backend_rel] if backend_rel else [])
    for cand in candidates:
        if fnmatch.fnmatchcase(cand, norm) or fnmatch.fnmatchcase(Path(cand).name, norm):
            return True
    return False


def _validate_ruff_per_file_ignores(tool_tbl: dict[object, object]) -> None:
    ruff_tbl = tool_tbl.get("ruff")
    lint_tbl = ruff_tbl.get("lint") if _is_obj_dict(ruff_tbl) else None
    pfi = lint_tbl.get("per-file-ignores") if _is_obj_dict(lint_tbl) else None
    if not _is_obj_dict(pfi):
        return
    for raw_pat in pfi:
        if not isinstance(raw_pat, str):
            continue
        for tcb_rel in TCB_PYTHON_FILES:
            if _pattern_matches_tcb(raw_pat, tcb_rel):
                raise RuntimeError(f"ruff per-file-ignores pattern {raw_pat!r} matches TCB file {tcb_rel}")


def _validate_pyproject_policy(root: Path) -> None:
    pyproject = root / "backend" / "pyproject.toml"
    if not pyproject.is_file():
        return
    data: object = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    tool_tbl = data.get("tool") if _is_obj_dict(data) else None
    if not _is_obj_dict(tool_tbl):
        return
    _validate_ruff_per_file_ignores(tool_tbl)
    pyright_tbl = tool_tbl.get("pyright")
    if _is_obj_dict(pyright_tbl) and pyright_tbl.get("typeCheckingMode") != "strict":
        raise RuntimeError(f"pyright typeCheckingMode must be 'strict', got {pyright_tbl.get('typeCheckingMode')!r}")


def _validate_tcb_no_symlinks(root: Path) -> None:
    for rel in TCB_ALL_FILES:
        if (root / rel).is_symlink():
            raise RuntimeError(f"symlinked TCB file disallowed: {rel}")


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
        if found := shutil.which(cand_name):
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
        check=False,
        cwd=str(backend_dir),
        capture_output=True,
        text=True,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"ruff failed rc={proc.returncode}: {proc.stderr[:400]}")
    for item in _parse_ruff_items(proc.stdout):
        counts[f"ruff|{_rel(root, item['filename'], base=backend_dir)}|{item['code']}"] += 1
    return counts


def _collect_pyright(root: Path, explicit_python: str | None, pyright_files: list[str] | None = None) -> Counter[str]:
    counts: Counter[str] = Counter()
    pyright = _find_bin("pyright", explicit_python)
    if pyright is None:
        raise RuntimeError("pyright not found on PATH or next to --python")
    backend_dir = root / "backend"
    targets = [str((root / rel).resolve()) for rel in pyright_files] if pyright_files else [str(t) for t in _backend_tool_targets(root)]
    cmd = [str(pyright), "--project", str(backend_dir / "pyproject.toml"), "--outputjson"]
    if explicit_python:
        cmd.extend(["--pythonpath", explicit_python])
    cmd.extend(targets)
    proc = subprocess.run(cmd, check=False, cwd=str(backend_dir), capture_output=True, text=True)
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"pyright failed rc={proc.returncode}: {proc.stderr[:400]}")
    for diag in _parse_pyright_diags(proc.stdout):
        if diag["severity"] == "error":
            counts[f"pyright|{_rel(root, diag['file'], base=backend_dir)}|{diag['rule']}"] += 1
    return counts


def _collect_tsc(root: Path, frontend_dir: Path, *, allow_missing_tsc: bool = False) -> Counter[str]:
    counts: Counter[str] = Counter()
    tsc_name = "tsc.cmd" if sys.platform == "win32" else "tsc"
    tsc = frontend_dir / "node_modules" / ".bin" / tsc_name
    if not tsc.is_file():
        if (frontend_dir / "package.json").is_file() and not allow_missing_tsc:
            raise RuntimeError(f"tsc binary missing at {tsc} (pass --allow-missing-tsc for synthetic snapshots)")
        return counts
    proc = subprocess.run([str(tsc), "--noEmit"], check=False, cwd=str(frontend_dir), capture_output=True, text=True)
    if proc.returncode not in (0, 1, 2):
        raise RuntimeError(f"tsc failed rc={proc.returncode}: {proc.stderr[:400]}")
    pat = re.compile(r"^(.+?)\(\d+,\d+\):\s+error\s+(TS\d+):")
    for line in (proc.stdout + "\n" + proc.stderr).splitlines():
        if m := pat.match(line.strip()):
            counts[f"tsc|{_rel(root, str((frontend_dir / m.group(1)).resolve()))}|{m.group(2)}"] += 1
    return counts


def collect_all(
    root: Path,
    explicit_python: str | None,
    frontend_dir: Path | None,
    *,
    allow_missing_tsc: bool = False,
) -> dict[str, int]:
    _validate_tcb_no_symlinks(root)
    _validate_pyproject_policy(root)
    merged: Counter[str] = Counter()
    merged.update(_collect_ruff(root, explicit_python))
    merged.update(_collect_pyright(root, explicit_python))
    merged.update(_collect_tsc(root, frontend_dir or (root / "frontend"), allow_missing_tsc=allow_missing_tsc))
    merged.update(collect_escapes(root))
    return dict(sorted(merged.items()))


def _is_tcb_key(key: str, tcb_set: frozenset[str]) -> bool:
    parts = key.split("|", 2)
    return len(parts) == 3 and parts[1] in tcb_set


def _write_baseline(baseline_path: Path, current: dict[str, int], tcb_set: frozenset[str]) -> int:
    legacy_counts = {k: v for k, v in current.items() if not _is_tcb_key(k, tcb_set)}
    legacy_totals = _compute_totals(legacy_counts)
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(json.dumps({"totals": legacy_totals, "counts": legacy_counts}, indent=2) + "\n", encoding="utf-8")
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


def _check_baseline(baseline_path: Path, current: dict[str, int], tcb_set: frozenset[str], *, short_circuited: bool = False) -> int:
    baseline = parse_diagnostic_baseline(baseline_path.read_text(encoding="utf-8"))["counts"]
    regressions = [err for k, v in current.items() if (err := _evaluate_entry(k, v, baseline, tcb_set)) is not None]
    improvements = sum(prev - current.get(k, 0) for k, prev in baseline.items() if current.get(k, 0) < prev)
    if regressions:
        suffix = " (short-circuited pyright)" if short_circuited else ""
        print(f"FAIL: {len(regressions)} diagnostic ratchet regressions{suffix}:")
        print("\n".join(regressions[:50]))
        return 1
    print(f"PASS: 0 regressions (debt reduced by {improvements}); totals={_compute_totals(current)}")
    return 0


def _collect_fast(root: Path, explicit_python: str | None, frontend_dir: Path | None, *, allow_missing_tsc: bool) -> Counter[str]:
    _validate_tcb_no_symlinks(root)
    _validate_pyproject_policy(root)
    merged: Counter[str] = Counter()
    merged.update(_collect_ruff(root, explicit_python))
    merged.update(_collect_tsc(root, frontend_dir or (root / "frontend"), allow_missing_tsc=allow_missing_tsc))
    merged.update(collect_escapes(root))
    return merged


def _run_short_circuit(args: argparse.Namespace, tcb_set: frozenset[str]) -> int:
    root = args.root.resolve()
    merged = _collect_fast(root, args.python, args.frontend_dir, allow_missing_tsc=args.allow_missing_tsc)
    baseline = parse_diagnostic_baseline(args.baseline.read_text(encoding="utf-8"))["counts"]
    if any(_evaluate_entry(k, v, baseline, tcb_set) is not None for k, v in merged.items()):
        return _check_baseline(args.baseline, dict(sorted(merged.items())), tcb_set, short_circuited=True)
    merged.update(_collect_pyright(root, args.python, args.pyright_file))
    return _check_baseline(args.baseline, dict(sorted(merged.items())), tcb_set)


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    p.add_argument("--python", default=None)
    p.add_argument("--frontend-dir", type=Path, default=None)
    p.add_argument("--allow-missing-tsc", action="store_true")
    p.add_argument("--short-circuit-pyright", action="store_true")
    p.add_argument("--pyright-file", action="append", default=None)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write-baseline", action="store_true")
    mode.add_argument("--check", action="store_true")
    return p.parse_args()


def main() -> int:
    args, tcb_set = _parse_args(), frozenset(TCB_ALL_FILES)
    if args.check and args.short_circuit_pyright:
        return _run_short_circuit(args, tcb_set)
    current = collect_all(args.root.resolve(), args.python, args.frontend_dir, allow_missing_tsc=args.allow_missing_tsc)
    return _write_baseline(args.baseline, current, tcb_set) if args.write_baseline else _check_baseline(args.baseline, current, tcb_set)


if __name__ == "__main__":
    raise SystemExit(main())
