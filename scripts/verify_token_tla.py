"""Verify formal/TokenSecretStore.tla with TLC across clean and negative mutant configs."""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_MODULE = "TokenSecretStore"
NEGATIVE_MUTANTS: tuple[tuple[str, str], ...] = (
    ("BugStaleShadow", "NoStaleKeyringShadowing"),
    ("BugSilentDelete", "NoStaleKeyringShadowing"),
    ("BugPidTmpRace", "AtomicWriteNoPartial"),
)
_STATES_RE = re.compile(r"(\d+) states generated, (\d+) distinct states found")
_INV_RE = re.compile(r"Error: Invariant (\w+) is violated\.")
_CFG_CONST_RE = re.compile(r"(?m)^(\s*)(Bug\w+)(\s*=\s*)(?:TRUE|FALSE)\s*$")
_WriteDeadFn = Callable[[str, str], list[tuple[str, str]]]


def _is_write_dead_fn(fn: object) -> TypeGuard[_WriteDeadFn]:
    return callable(fn)


@dataclass(frozen=True)
class TlcRun:
    rc: int
    states_generated: int | None
    distinct_states: int | None
    violated_invariant: str | None
    output: str


def _load_write_dead_fn() -> _WriteDeadFn:
    path = Path(__file__).resolve().with_name("verify_pob_tla_traces.py")
    spec = importlib.util.spec_from_file_location("_poa_verify_pob_tla_traces", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_poa_verify_pob_tla_traces"] = mod
    spec.loader.exec_module(mod)
    fn: object = getattr(mod, "find_write_dead_invariant_vars", None)
    if not _is_write_dead_fn(fn):
        raise TypeError("Missing find_write_dead_invariant_vars in verify_pob_tla_traces.py")
    return fn


def _resolve_tla_jar(raw_arg: str | None) -> Path:
    raw = raw_arg or os.environ.get("TLA2TOOLS", "")
    path = Path(raw) if raw else Path()
    if not raw or not path.is_file():
        raise ValueError("ERROR: missing TLC jar (pass --tla-jar or set TLA2TOOLS to an existing file)")
    return path.resolve()


def _resolve_java_bin(raw_arg: str | None) -> Path:
    raw = raw_arg or os.environ.get("JAVA", "")
    if raw:
        path = Path(raw)
        if not path.is_file():
            raise ValueError(f"ERROR: java executable not found: {raw}")
        return path.resolve()
    found = shutil.which("java")
    if not found:
        raise ValueError("ERROR: missing java executable (pass --java or set JAVA or add java to PATH)")
    return Path(found).resolve()


def _parse_tlc_run(rc: int, output: str) -> TlcRun:
    m_states = _STATES_RE.search(output)
    m_inv = _INV_RE.search(output)
    return TlcRun(
        rc=rc,
        states_generated=int(m_states.group(1)) if m_states else None,
        distinct_states=int(m_states.group(2)) if m_states else None,
        violated_invariant=m_inv.group(1) if m_inv else None,
        output=output,
    )


def _run_tlc(java_bin: Path, tla_jar: Path, spec_path: Path, cfg_path: Path) -> TlcRun:
    metadir = Path(tempfile.mkdtemp(prefix="poa_token_tlc_"))
    try:
        cmd = [
            str(java_bin), "-XX:+UseParallelGC", "-cp", str(tla_jar), "tlc2.TLC",
            "-workers", "1", "-cleanup", "-metadir", str(metadir), "-config", cfg_path.name, spec_path.name,
        ]
        proc = subprocess.run(cmd, cwd=str(spec_path.parent), capture_output=True, text=True, check=False, timeout=60)
        return _parse_tlc_run(proc.returncode, proc.stdout + "\n" + proc.stderr)
    finally:
        shutil.rmtree(metadir, ignore_errors=True)


def _build_mutant_cfg(clean_cfg: str, bug_const: str) -> str:
    def _sub(match: re.Match[str]) -> str:
        val = "TRUE" if match.group(2) == bug_const else "FALSE"
        return f"{match.group(1)}{match.group(2)}{match.group(3)}{val}"

    updated, count = _CFG_CONST_RE.subn(_sub, clean_cfg)
    if count < len(NEGATIVE_MUTANTS):
        raise RuntimeError(f"Expected at least {len(NEGATIVE_MUTANTS)} Bug* constants in cfg, found {count}")
    if f"{bug_const} = TRUE" not in updated:
        raise RuntimeError(f"Failed to toggle {bug_const} = TRUE in mutant cfg")
    return updated


def _verify_clean_and_mutants(root: Path, tla_jar: Path, java_bin: Path) -> list[str]:
    spec_path = root / "formal" / f"{EXPECTED_MODULE}.tla"
    cfg_path = root / "formal" / f"{EXPECTED_MODULE}.cfg"
    if not spec_path.is_file() or not cfg_path.is_file():
        raise FileNotFoundError(f"Missing {spec_path} or {cfg_path}")
    tla_text = spec_path.read_text(encoding="utf-8")
    cfg_text = cfg_path.read_text(encoding="utf-8")
    dead = _load_write_dead_fn()(tla_text, cfg_text)
    if dead:
        raise RuntimeError(f"WRITE_DEAD_INVARIANT: {dead}")
    lines = ["TOKEN_INVARIANTS_WRITABLE_OK"]
    clean = _run_tlc(java_bin, tla_jar, spec_path, cfg_path)
    if clean.rc != 0:
        raise RuntimeError(f"TokenSecretStore clean TLC failed rc={clean.rc}:\n{clean.output}")
    lines.append(f"TOKEN_TLA_CLEAN_OK states={clean.states_generated} distinct={clean.distinct_states}")
    with tempfile.TemporaryDirectory(prefix="poa_token_mut_") as td:
        tmp_dir = Path(td)
        tmp_spec = tmp_dir / f"{EXPECTED_MODULE}.tla"
        tmp_spec.write_text(tla_text, encoding="utf-8")
        for bug_const, expected_inv in NEGATIVE_MUTANTS:
            mut_cfg = tmp_dir / f"{bug_const}.cfg"
            mut_cfg.write_text(_build_mutant_cfg(cfg_text, bug_const), encoding="utf-8")
            res = _run_tlc(java_bin, tla_jar, tmp_spec, mut_cfg)
            if res.rc != 12 or res.violated_invariant != expected_inv:
                raise RuntimeError(
                    f"Mutant {bug_const} expected rc=12 inv={expected_inv}, got rc={res.rc} inv={res.violated_invariant}\n{res.output}"
                )
            lines.append(f"TOKEN_TLA_MUTANT_KILLED name={bug_const} inv={res.violated_invariant}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--tla-jar", default=None)
    parser.add_argument("--java", default=None)
    args = parser.parse_args(argv)
    try:
        tla_jar = _resolve_tla_jar(args.tla_jar)
        java_bin = _resolve_java_bin(args.java)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        for line in _verify_clean_and_mutants(args.root.resolve(), tla_jar, java_bin):
            print(line)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"TOKEN_TLA_FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
