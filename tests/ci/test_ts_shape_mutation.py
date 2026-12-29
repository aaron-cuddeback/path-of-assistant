"""Mutation proofs for frontend/scripts/check-ts-shape.mjs and .github/CODEOWNERS."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CHECKER = REPO / "frontend" / "scripts" / "check-ts-shape.mjs"


def _run_shape(target: Path) -> tuple[int, str, float]:
    node = shutil.which("node")
    assert node is not None, "node executable is required"
    t0 = time.monotonic()
    proc = subprocess.run(
        [node, str(CHECKER), "--root", str(target)],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    return proc.returncode, proc.stdout + proc.stderr, time.monotonic() - t0


def test_ts_shape_passes_offline_under_two_seconds():
    src_text = CHECKER.read_text(encoding="utf-8")
    for forbidden in (
        "node:http",
        "node:https",
        "node:http2",
        "node:tls",
        "node:net",
        "node:dns",
        "node:dgram",
        "node:child_process",
        "child_process",
        "fetch(",
        '["fetch"]',
    ):
        assert forbidden not in src_text, f"Unexpected network reference: {forbidden}"
    rc, out, elapsed = _run_shape(REPO)
    assert rc == 0, out
    assert "TS_SHAPE_PASSED" in out, out
    budget = 2.0 if sys.platform != "win32" else 5.0
    assert elapsed < budget, f"check-ts-shape.mjs exceeded {budget:.1f}s budget: {elapsed:.3f}s"


def test_ts_shape_catches_ccn_and_ts_ignore_mutants(tmp_path: Path):
    snap = tmp_path / "snap"
    dst_src = snap / "frontend" / "src"
    shutil.copytree(REPO / "frontend" / "src", dst_src)
    target = dst_src / "lib" / "chatScroll.ts"
    original = target.read_text(encoding="utf-8")

    target.write_text(
        original
        + "\nexport function badCcn(a: number, b: number, c: number, d: number, e: number) {\n"
        + "  if (a && b && c && d && e) return 1;\n"
        + "  if (a || b || c || d) return 2;\n"
        + "  return 0;\n"
        + "}\n",
        encoding="utf-8",
    )
    rc, out, _ = _run_shape(snap)
    assert rc != 0, f"Expected CCN mutant failure:\n{out}"
    assert "badCcn" in out and "TS_SHAPE_FAILED" in out, out

    target.write_text(original + "\n// @ts-ignore synthetic\nexport const badIgn = 1;\n", encoding="utf-8")
    rc, out, _ = _run_shape(snap)
    assert rc != 0, f"Expected @ts-ignore mutant failure:\n{out}"
    assert "@ts-ignore" in out and "TS_SHAPE_FAILED" in out, out


def test_codeowners_protects_critical_paths():
    codeowners = REPO / ".github" / "CODEOWNERS"
    assert codeowners.is_file(), "Missing .github/CODEOWNERS"
    entries = {
        line.split()[0]
        for line in codeowners.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for required in (
        "/.github/",
        "/.agents/",
        "/.githooks/",
        "/scripts/",
        "/policy/",
        "/frontend/src/components/",
        "/frontend/src/lib/",
        "/frontend/scripts/",
        "/frontend/package.json",
        "/frontend/package-lock.json",
        "/backend/data/",
    ):
        assert required in entries, f"Missing CODEOWNERS entry: {required}"
