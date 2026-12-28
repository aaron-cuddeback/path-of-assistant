"""In-process ratchet and regression tests for F14 file-size enforcement."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import TypeGuard

import pytest

REPO = Path(__file__).resolve().parents[2]
_CheckF14Fn = Callable[[object, Path], str | None]
_GenBaselineFn = Callable[[Path], dict[str, int]]


class _FakeSnap:
    def __init__(self, raw_files: dict[str, bytes]) -> None:
        self.raw_files = raw_files


def _is_check_f14(obj: object) -> TypeGuard[_CheckF14Fn]:
    return callable(obj)


def _is_gen_baseline(obj: object) -> TypeGuard[_GenBaselineFn]:
    return callable(obj)


def _load_f14(load_script: Callable[[str], ModuleType]) -> tuple[_CheckF14Fn, _GenBaselineFn]:
    mod = load_script("_fitness_file_size")
    chk: object = getattr(mod, "check_f14", None)
    gen: object = getattr(mod, "generate_file_size_baseline", None)
    if not _is_check_f14(chk) or not _is_gen_baseline(gen):
        raise AssertionError("Missing check_f14 or generate_file_size_baseline")
    return chk, gen


def _lines(n: int) -> bytes:
    return b"x = 1\n" * n


def _write_baseline(root: Path, mapping: dict[str, int]) -> None:
    path = root / "policy" / "file-size-baseline.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(mapping, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def test_f14_passes_on_head_and_fitness_runs_under_two_seconds(
    load_script: Callable[[str], ModuleType],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    check_f14, gen_baseline = _load_f14(load_script)
    fc = load_script("fitness_checks")
    baseline = json.loads((REPO / "policy" / "file-size-baseline.json").read_text(encoding="utf-8"))
    assert gen_baseline(REPO) == baseline

    snap = fc.RepoSnapshot.load(REPO)
    assert check_f14(snap, REPO) is None

    monkeypatch.setattr(sys, "argv", ["fitness_checks.py", "--root", str(REPO)])
    t0 = time.monotonic()
    rc = fc.main()
    elapsed = time.monotonic() - t0
    out = capsys.readouterr().out
    assert rc == 0
    assert "PASS F14_file_line_ratchet" in out
    assert "FITNESS_PASSED rules=14" in out
    assert elapsed < 2.0, f"fitness_checks.py exceeded 2.0s budget: {elapsed:.3f}s"


def test_f14_catches_pr73_gen_reference_and_legacy_hotspot_growth(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    check_f14, _ = _load_f14(load_script)
    _write_baseline(tmp_path, {"tests/ci/test_sync_and_reference.py": 605})

    # Growing scripts/gen_reference.py from 399 to 435 lines (PR #73 / c181cc5) must fail at ceiling 400.
    err_ref = check_f14(_FakeSnap({"scripts/gen_reference.py": _lines(435)}), tmp_path)
    assert err_ref is not None
    assert "scripts/gen_reference.py" in err_ref
    assert "435 > limit 400" in err_ref
    assert "split new helpers or tests into a focused sibling module" in err_ref

    # Growing legacy hotspot tests/ci/test_sync_and_reference.py from 605 to 736 lines must fail at 605.
    err_sync = check_f14(_FakeSnap({"tests/ci/test_sync_and_reference.py": _lines(736)}), tmp_path)
    assert err_sync is not None
    assert "tests/ci/test_sync_and_reference.py" in err_sync
    assert "736 > limit 605" in err_sync
    assert "split new helpers or tests into a focused sibling module" in err_sync

    # Keeping gen_reference.py at 388 lines and adding a < 400-line sibling passes.
    ok_snap = _FakeSnap(
        {
            "scripts/gen_reference.py": _lines(388),
            "tests/ci/test_sync_and_reference.py": _lines(605),
            "tests/ci/test_reference_artifact.py": _lines(180),
        }
    )
    assert check_f14(ok_snap, tmp_path) is None


def test_f14_boundary_and_baseline_validation(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    check_f14, gen_baseline = _load_f14(load_script)
    assert check_f14(_FakeSnap({"scripts/exact_400.py": _lines(400), "frontend/ignored.py": _lines(900)}), tmp_path) is None
    err_401 = check_f14(_FakeSnap({"scripts/over_400.py": _lines(401)}), tmp_path)
    assert err_401 is not None and "401 > limit 400" in err_401

    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "big.py").write_bytes(_lines(410))
    (tmp_path / "scripts" / "small.py").write_bytes(_lines(10))
    assert gen_baseline(tmp_path) == {"scripts/big.py": 410}

    policy_dir = tmp_path / "policy"
    policy_dir.mkdir(exist_ok=True)
    bl = policy_dir / "file-size-baseline.json"
    bl.write_text("{bad json", encoding="utf-8")
    assert "invalid policy/file-size-baseline.json" in (check_f14(_FakeSnap({}), tmp_path) or "")

    bl.write_text('{"scripts/x.py": true}', encoding="utf-8")
    assert "entries must map str to int" in (check_f14(_FakeSnap({}), tmp_path) or "")

    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    bl.unlink()
    bl.symlink_to(outside)
    assert "symlinked policy/file-size-baseline.json" in (check_f14(_FakeSnap({}), tmp_path) or "")
