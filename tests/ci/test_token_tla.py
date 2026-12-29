"""Tests for scripts/verify_token_tla.py and TokenSecretStore.tla CI gating."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "verify_token_tla.py"


def _linux_steps() -> list[dict[object, object]]:
    raw: object = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    jobs = raw.get("jobs")
    assert isinstance(jobs, dict)
    linux = jobs.get("linux")
    assert isinstance(linux, dict)
    steps = linux.get("steps")
    assert isinstance(steps, list)
    return [s for s in steps if isinstance(s, dict)]


def test_ci_workflow_runs_token_secret_store_tla() -> None:
    matches = [s for s in _linux_steps() if s.get("name") == "Verify TokenSecretStore TLA+ model and negative mutants with TLC"]
    assert len(matches) == 1
    script = matches[0].get("run")
    assert isinstance(script, str)
    lines = [ln.strip() for ln in script.splitlines() if ln.strip()]
    assert lines[0] == "set -euo pipefail"
    assert "python scripts/verify_token_tla.py" in lines[1]


def test_token_secret_store_has_no_write_dead_invariants(load_script: Callable[[str], ModuleType]) -> None:
    v_mod = load_script("verify_token_tla")
    tla_text = (REPO / "formal" / "TokenSecretStore.tla").read_text(encoding="utf-8")
    cfg_text = (REPO / "formal" / "TokenSecretStore.cfg").read_text(encoding="utf-8")
    assert v_mod._load_write_dead_fn()(tla_text, cfg_text) == []


def test_verify_token_tla_cli_error_paths(tmp_path: Path) -> None:
    env_clean = {k: v for k, v in os.environ.items() if k.upper() not in ("TLA2TOOLS", "JAVA")}
    missing_jar = subprocess.run([sys.executable, str(SCRIPT)], env=env_clean, capture_output=True, text=True, check=False)
    assert missing_jar.returncode == 2
    assert "ERROR: missing TLC jar" in missing_jar.stderr

    dummy_jar = tmp_path / "tla2tools.jar"
    dummy_jar.write_bytes(b"jar")
    env_no_java = {k: v for k, v in env_clean.items() if k.upper() != "PATH"}
    env_no_java["PATH"] = str(tmp_path / "empty_bin")
    missing_java = subprocess.run([sys.executable, str(SCRIPT), "--tla-jar", str(dummy_jar)], env=env_no_java, capture_output=True, text=True, check=False)
    assert missing_java.returncode == 2
    assert "ERROR: missing java executable" in missing_java.stderr


def test_verify_token_tla_builds_single_bug_mutant_cfg(load_script: Callable[[str], ModuleType]) -> None:
    v_mod = load_script("verify_token_tla")
    clean_cfg = (REPO / "formal" / "TokenSecretStore.cfg").read_text(encoding="utf-8")
    mut = v_mod._build_mutant_cfg(clean_cfg, "BugPidTmpRace")
    assert "BugPidTmpRace = TRUE" in mut
    assert "BugStaleShadow = FALSE" in mut
    assert "BugSilentDelete = FALSE" in mut
    with pytest.raises(RuntimeError, match="Failed to toggle"):
        v_mod._build_mutant_cfg(clean_cfg, "BugUnknown")


def test_verify_token_tla_cli_passes(tla_runtime: tuple[Path, Path]) -> None:
    tla_jar, java_bin = tla_runtime
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--tla-jar", str(tla_jar), "--java", str(java_bin)],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    assert "TOKEN_INVARIANTS_WRITABLE_OK" in lines
    assert any(ln.startswith("TOKEN_TLA_CLEAN_OK ") for ln in lines)
    assert "TOKEN_TLA_MUTANT_KILLED name=BugStaleShadow inv=NoStaleKeyringShadowing" in lines
    assert "TOKEN_TLA_MUTANT_KILLED name=BugSilentDelete inv=NoStaleKeyringShadowing" in lines
    assert "TOKEN_TLA_MUTANT_KILLED name=BugPidTmpRace inv=AtomicWriteNoPartial" in lines


def test_verify_token_tla_in_process_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    v_mod = load_script("verify_token_tla")
    jar = tmp_path / "tlc.jar"
    jar.write_bytes(b"j")
    java = tmp_path / "java"
    java.write_bytes(b"x")
    assert v_mod._resolve_tla_jar(str(jar)) == jar.resolve()
    assert v_mod._resolve_java_bin(str(java)) == java.resolve()
    with pytest.raises(ValueError, match="java executable not found"):
        v_mod._resolve_java_bin(str(tmp_path / "missing_java"))
    parsed = v_mod._parse_tlc_run(12, "10 states generated, 4 distinct states found\nError: Invariant InvX is violated.")
    assert parsed.states_generated == 10 and parsed.distinct_states == 4 and parsed.violated_invariant == "InvX"
    with pytest.raises(RuntimeError, match="Expected at least"):
        v_mod._build_mutant_cfg("BugA = FALSE\n", "BugA")
    with pytest.raises(FileNotFoundError):
        v_mod._verify_clean_and_mutants(tmp_path, jar, java)
    assert v_mod.main(["--root", str(tmp_path), "--tla-jar", str(tmp_path / "no.jar")]) == 2
    assert v_mod.main(["--root", str(tmp_path), "--tla-jar", str(jar), "--java", str(java)]) == 1
    monkeypatch.setattr(v_mod, "_load_write_dead_fn", lambda: (lambda _t, _c: [("v", "inv")]))
    (tmp_path / "formal").mkdir()
    (tmp_path / "formal" / "TokenSecretStore.tla").write_text("---- MODULE TokenSecretStore ----\n====", encoding="utf-8")
    (tmp_path / "formal" / "TokenSecretStore.cfg").write_text("BugStaleShadow = FALSE\nBugSilentDelete = FALSE\nBugPidTmpRace = FALSE\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="WRITE_DEAD_INVARIANT"):
        v_mod._verify_clean_and_mutants(tmp_path, jar, java)


def test_verify_token_tla_in_process_clean_and_mutant_outcomes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    v_mod = load_script("verify_token_tla")
    jar = tmp_path / "tlc.jar"
    java = tmp_path / "java"
    jar.write_bytes(b"j")
    java.write_bytes(b"x")
    formal_dir = tmp_path / "formal"
    formal_dir.mkdir()
    (formal_dir / "TokenSecretStore.tla").write_text("---- MODULE TokenSecretStore ----\n====", encoding="utf-8")
    (formal_dir / "TokenSecretStore.cfg").write_text(
        "BugStaleShadow = FALSE\nBugSilentDelete = FALSE\nBugPidTmpRace = FALSE\n", encoding="utf-8"
    )
    monkeypatch.setattr(v_mod, "_load_write_dead_fn", lambda: (lambda _t, _c: []))
    monkeypatch.setattr(v_mod, "_run_tlc", lambda _j, _t, _s, _c: v_mod.TlcRun(1, 0, 0, None, "boom"))
    with pytest.raises(RuntimeError, match="clean TLC failed"):
        v_mod._verify_clean_and_mutants(tmp_path, jar, java)

    calls = iter([
        v_mod.TlcRun(0, 5, 3, None, "ok"),
        v_mod.TlcRun(0, 5, 3, None, "survived"),
    ])
    monkeypatch.setattr(v_mod, "_run_tlc", lambda _j, _t, _s, _c: next(calls))
    with pytest.raises(RuntimeError, match="Mutant BugStaleShadow"):
        v_mod._verify_clean_and_mutants(tmp_path, jar, java)

    ok_calls = iter([
        v_mod.TlcRun(0, 5, 3, None, "ok"),
        v_mod.TlcRun(12, 4, 2, "NoStaleKeyringShadowing", "viol"),
        v_mod.TlcRun(12, 4, 2, "NoStaleKeyringShadowing", "viol"),
        v_mod.TlcRun(12, 4, 2, "AtomicWriteNoPartial", "viol"),
    ])
    monkeypatch.setattr(v_mod, "_run_tlc", lambda _j, _t, _s, _c: next(ok_calls))
    assert v_mod.main(["--root", str(tmp_path), "--tla-jar", str(jar), "--java", str(java)]) == 0
