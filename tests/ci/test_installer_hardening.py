"""Verification and F08 mutation tests for hardened installer scripts and .env.example."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "fitness_checks.py"


def _copy_repo_light(dst: Path) -> None:
    shutil.copytree(
        REPO,
        dst,
        ignore=shutil.ignore_patterns(
            ".git",
            "node_modules",
            ".next",
            "out",
            ".venv",
            "__pycache__",
            "dist",
            ".pytest_cache",
            ".ruff_cache",
            ".hypothesis",
        ),
    )


def _run_fitness(target: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(target)],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    return proc.returncode, proc.stdout + proc.stderr


@pytest.mark.parametrize("rel", ("installer/setup.sh", "installer/install-linux.sh", "installer/install-macos.sh"))
def test_shell_installers_use_lf_and_pass_bash_syntax(rel: str) -> None:
    path = REPO / rel
    raw = path.read_bytes()
    assert raw.startswith(b"#!/usr/bin/env bash\n")
    assert b"\r\n" not in raw
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not available")
    proc = subprocess.run([bash, "-n", str(path)], check=False, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_env_example_and_installers_use_gemini_defaults_and_fork_slug() -> None:
    env_example = (REPO / "backend" / ".env.example").read_text(encoding="utf-8")
    assert "GEMINI_API_KEY=" in env_example
    assert "CLI_PROVIDER=agy" not in env_example
    for rel in ("installer/setup.sh", "installer/setup.ps1", "installer/install-linux.sh", "installer/install-macos.sh"):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert "ariftahab" not in text
    assert "npm ci --ignore-scripts --no-audit --no-fund" in (REPO / "installer" / "setup.sh").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "rel_path, old, new, expected_substr",
    [
        (
            "installer/install-linux.sh",
            'REPO="aaron-cuddeback/path-of-assistant"',
            'REPO="ariftahab/path-of-assistant"',
            "installer/install-linux.sh references upstream 'ariftahab/path-of-assistant'",
        ),
        (
            "installer/install-macos.sh",
            'REPO="aaron-cuddeback/path-of-assistant"',
            'REPO="ariftahab/path-of-assistant"',
            "installer/install-macos.sh references upstream 'ariftahab/path-of-assistant'",
        ),
        (
            "installer/PathOfAssistant.iss",
            "https://github.com/aaron-cuddeback/path-of-assistant/issues",
            "https://github.com/ariftahab/path-of-assistant/issues",
            "installer/PathOfAssistant.iss references upstream 'ariftahab/path-of-assistant'",
        ),
        (
            "installer/PathOfAssistant.iss",
            "Python and dependencies",
            "Antigravity sign-in",
            "installer/PathOfAssistant.iss still mentions removed 'Antigravity sign-in'",
        ),
        (
            "installer/setup.sh",
            "--require-hashes",
            "",
            "installer/setup.sh must install hash-locked dependencies",
        ),
        (
            "installer/setup.ps1",
            "--require-hashes",
            "",
            "installer/setup.ps1 must install hash-locked dependencies",
        ),
        (
            "installer/setup.sh",
            "Checking PoB2 calc runtime...",
            "https://antigravity.google/cli/install.sh",
            "installer/setup.sh still references removed CLI token 'antigravity.google'",
        ),
        (
            "installer/setup.ps1",
            "Setting up app environment...",
            "Google.AntigravityCLI",
            "installer/setup.ps1 still references removed CLI token 'Google.AntigravityCLI'",
        ),
        (
            "installer/install-linux.sh",
            ".quarantine",
            ".removed_q",
            "installer/install-linux.sh missing required preserve/exclude pattern '.quarantine'",
        ),
        (
            "installer/install-macos.sh",
            "server_token",
            "removed_tok",
            "installer/install-macos.sh missing required preserve/exclude pattern 'server_token'",
        ),
    ],
)
def test_f08_catches_installer_hardening_regressions(
    tmp_path: Path,
    rel_path: str,
    old: str,
    new: str,
    expected_substr: str,
) -> None:
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / rel_path
    src = target.read_text(encoding="utf-8")
    assert old in src, f"expected anchor {old!r} in {rel_path}"
    target.write_text(src.replace(old, new), encoding="utf-8")
    rc, out = _run_fitness(snap)
    assert rc == 1, out
    assert "FAIL F08_release_exclusions" in out, out
    assert expected_substr in out, out


def test_f08_installer_helpers_in_process() -> None:
    if str(REPO / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO / "scripts"))
    import fitness_checks as fc

    assert fc._check_f08_installer_file("installer/setup.sh", "--require-hashes requirements.lock.txt") is None
    assert "CLI token" in (
        fc._check_f08_installer_file("installer/setup.sh", "CLI_PROVIDER=agy --require-hashes requirements.lock.txt")
        or ""
    )
    assert "hash-locked" in (fc._check_f08_installer_file("installer/setup.ps1", "echo ok") or "")
    good_wrap = ".quarantine .agents .claude server_token"
    assert fc._check_f08_installer_file("installer/install-linux.sh", good_wrap) is None
    assert "ariftahab" in (
        fc._check_f08_installer_file("installer/install-linux.sh", "ariftahab/path-of-assistant") or ""
    )
    assert "server_token" in (fc._check_f08_installer_file("installer/install-macos.sh", ".quarantine .agents .claude") or "")
    assert fc._check_f08_installer_file("installer/PathOfAssistant.iss", "Python and dependencies") is None
    assert "ariftahab" in (
        fc._check_f08_installer_file("installer/PathOfAssistant.iss", "ariftahab/path-of-assistant") or ""
    )
    assert "Antigravity sign-in" in (fc._check_f08_installer_file("installer/PathOfAssistant.iss", "Antigravity sign-in") or "")
    snap = fc._get_snapshot(REPO)
    assert fc._check_f08_setup_scripts(snap) is None


def test_f05_rejects_send_beacon(tmp_path: Path) -> None:
    if str(REPO / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO / "scripts"))
    import fitness_checks as fc

    fe_src = tmp_path / "frontend" / "src"
    fe_src.mkdir(parents=True)
    (fe_src / "beacon.ts").write_text("navigator.sendBeacon('/api/update/on-close');\n", encoding="utf-8")
    err = fc._check_f05_frontend_sse_and_fonts(tmp_path)
    assert err is not None and "sendBeacon" in err
