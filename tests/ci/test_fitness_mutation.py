"""Mutation proofs confirming scripts/fitness_checks.py catches upstream-base and 9 injected regressions."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "fitness_checks.py"


def _run_fitness(target: Path) -> tuple[int, str, float]:
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(target)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return proc.returncode, proc.stdout + proc.stderr, time.monotonic() - t0


def _copy_repo_light(dst: Path) -> None:
    shutil.copytree(
        REPO,
        dst,
        ignore=shutil.ignore_patterns(".git", "node_modules", ".next", "out", ".venv", "__pycache__", "dist", ".pytest_cache", ".ruff_cache", ".hypothesis"),
    )


def test_fitness_checks_pass_under_two_seconds_on_head():
    rc, out, elapsed = _run_fitness(REPO)
    assert rc == 0, out
    assert "FITNESS_PASSED rules=12" in out
    assert elapsed < 2.0, f"fitness_checks.py exceeded 2.0s budget: {elapsed:.3f}s"


def test_live_fastapi_routes_and_outermost_middleware():
    backend = str(REPO / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from app.main import app as fastapi_app

    assert fastapi_app.user_middleware, "FastAPI app has no middleware"
    outermost = getattr(fastapi_app.user_middleware[0].cls, "__name__", "")
    assert outermost == "LocalhostSecurityMiddleware"
    api_paths = [getattr(r, "path", "") for r in fastapi_app.routes if getattr(r, "path", "").startswith("/api/")]
    assert len(api_paths) >= 10
    assert "/api/health" in api_paths
    assert "/api/overlay/events" in api_paths


def test_fitness_checks_fail_on_detached_upstream_base(tmp_path: Path):
    wt = tmp_path / "upstream_base_wt"
    subprocess.run(["git", "-C", str(REPO), "worktree", "add", "--detach", str(wt), "upstream-base"], check=True)
    try:
        rc, out, _elapsed = _run_fitness(wt)
        assert rc != 0, "Expected fitness_checks.py to fail on upstream-base (551689a)"
        for expected in ("F01_routes_auth", "F02_cors_strict", "F03_no_banned_cli_or_env", "F04_tcb_and_updater", "F05_frontend_sse_and_fonts", "F06_pob_sandbox_and_jail", "F08_release_exclusions"):
            assert f"FAIL {expected}" in out, f"Missing expected failure {expected} in:\n{out}"
    finally:
        subprocess.run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt)], check=False)


@pytest.mark.parametrize(
    "expected_rule, rel_path, mutate_kind",
    [
        ("F02_cors_strict", "backend/app/security/http_guard.py", "append_regex"),
        ("F03_no_banned_cli_or_env", "backend/app/agent.py", "append_yolo"),
        ("F04_tcb_and_updater", "backend/app/tools/registry.py", "create_legacy"),
        ("F05_frontend_sse_and_fonts", "frontend/src/lib/sse.ts", "append_eventsource"),
        ("F06_pob_sandbox_and_jail", "backend/app/pob_engine/capability_jail.lua", "break_dotdot"),
        ("F06_pob_sandbox_and_jail", "backend/app/pob_engine/capability_jail.lua", "drop_package_path"),
        ("F07_trojan_source_bidi", "backend/app/config.py", "inject_bidi"),
        ("F07_trojan_source_bidi", "scripts/fitness_checks.py", "inject_bidi"),
        ("F08_release_exclusions", "installer/build_release.py", "drop_quarantine"),
        ("F08_release_exclusions", "installer/build_release.py", "drop_tests_excl"),
        ("F08_release_exclusions", ".github/workflows/release.yml", "drop_release_verify_archive"),
        ("F08_release_exclusions", ".github/workflows/ci.yml", "inline_ci_zipfile"),
        ("F09_acyclic_security_ai", "backend/app/security/env_scrub.py", "add_cycle"),
        ("F10_escape_ceilings", "backend/app/security/http_guard.py", "add_type_ignore"),
        ("F11_ci_no_exit_masking", ".github/workflows/ci.yml", "inject_or_true"),
        ("F11_ci_no_exit_masking", ".github/workflows/ci.yml", "inject_or_colon"),
        ("F11_ci_no_exit_masking", ".github/workflows/ci.yml", "drop_pytest_rs"),
        ("F11_ci_no_exit_masking", ".github/workflows/ci.yml", "reportchars_without_s"),
        ("F11_ci_no_exit_masking", ".github/workflows/release.yml", "drop_release_pytest_rs"),
        ("F11_ci_no_exit_masking", ".github/workflows/ci.yml", "inject_unguarded_pipe"),
        ("F12_no_unreferenced_ai_security_exports", "backend/app/ai/mcp_chat.py", "inject_unused_ai_export"),
        ("F12_no_unreferenced_ai_security_exports", "backend/app/security/updater_guard.py", "inject_unused_security_export"),
    ],
)
def test_fitness_catches_single_file_regression_mutants(tmp_path: Path, expected_rule: str, rel_path: str, mutate_kind: str):
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / rel_path
    if mutate_kind == "append_regex":
        target.write_text(target.read_text(encoding="utf-8") + '\nallow_origin_regex = ".*"\n', encoding="utf-8")
    elif mutate_kind == "append_yolo":
        target.write_text(target.read_text(encoding="utf-8") + '\nBAD_FLAG = "--yolo"\n', encoding="utf-8")
    elif mutate_kind == "create_legacy":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# resurrected legacy file\n", encoding="utf-8")
    elif mutate_kind == "append_eventsource":
        target.write_text(target.read_text(encoding="utf-8") + "\n// new EventSource('/api/overlay/events')\n", encoding="utf-8")
    elif mutate_kind == "break_dotdot":
        target.write_text(target.read_text(encoding="utf-8").replace('find("..", 1, true)', 'find("%.%.", 1, true)'), encoding="utf-8")
    elif mutate_kind == "drop_package_path":
        target.write_text(target.read_text(encoding="utf-8").replace('package.path = ""', ""), encoding="utf-8")
    elif mutate_kind == "inject_bidi":
        target.write_text(target.read_text(encoding="utf-8") + "# \u202e hidden\n", encoding="utf-8")
    elif mutate_kind == "drop_quarantine":
        target.write_text(target.read_text(encoding="utf-8").replace('".quarantine/",', ""), encoding="utf-8")
    elif mutate_kind == "drop_tests_excl":
        target.write_text(target.read_text(encoding="utf-8").replace('"backend/tests/",', ""), encoding="utf-8")
    elif mutate_kind == "drop_release_verify_archive":
        target.write_text(
            target.read_text(encoding="utf-8").replace("build_release.py --verify-archive", "echo skipped"),
            encoding="utf-8",
        )
    elif mutate_kind == "inline_ci_zipfile":
        target.write_text(
            target.read_text(encoding="utf-8") + '\n          python -c "import zipfile; zipfile.ZipFile(\'x\')"\n',
            encoding="utf-8",
        )
    elif mutate_kind == "add_cycle":
        target.write_text(target.read_text(encoding="utf-8") + "\nfrom app.security.pob_sandbox import PR_SET_NO_NEW_PRIVS\n", encoding="utf-8")
        pob_sb = snap / "backend" / "app" / "security" / "pob_sandbox.py"
        pob_sb.write_text(pob_sb.read_text(encoding="utf-8") + "\nfrom app.security.env_scrub import scrub_env\n", encoding="utf-8")
    elif mutate_kind == "add_type_ignore":
        target.write_text(target.read_text(encoding="utf-8") + "\nX = 1  # type: ignore\n", encoding="utf-8")
    elif mutate_kind == "inject_or_true":
        target.write_text(
            target.read_text(encoding="utf-8").replace(
                "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0",
                "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true",
            ),
            encoding="utf-8",
        )
    elif mutate_kind == "inject_or_colon":
        target.write_text(
            target.read_text(encoding="utf-8").replace(
                "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0",
                "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || :",
            ),
            encoding="utf-8",
        )
    elif mutate_kind == "drop_pytest_rs":
        target.write_text(
            target.read_text(encoding="utf-8").replace("pytest -q -rs backend/tests", "pytest -q backend/tests", 1),
            encoding="utf-8",
        )
    elif mutate_kind == "reportchars_without_s":
        target.write_text(
            target.read_text(encoding="utf-8").replace(
                "pytest -q -rs backend/tests", "pytest -q --reportchars=f backend/tests", 1
            ),
            encoding="utf-8",
        )
    elif mutate_kind == "drop_release_pytest_rs":
        target.write_text(
            target.read_text(encoding="utf-8").replace("pytest -q -rs backend/tests", "pytest -q backend/tests", 1),
            encoding="utf-8",
        )
    elif mutate_kind == "inject_unguarded_pipe":
        target.write_text(
            target.read_text(encoding="utf-8").replace(
                "python scripts/fitness_checks.py",
                "python scripts/fitness_checks.py | tee fitness.log",
                1,
            ),
            encoding="utf-8",
        )
    elif mutate_kind == "inject_unused_ai_export":
        target.write_text(
            target.read_text(encoding="utf-8") + "\n\ndef unused_synthetic_ai_helper() -> bool:\n    return unused_synthetic_ai_helper()\n",
            encoding="utf-8",
        )
    elif mutate_kind == "inject_unused_security_export":
        target.write_text(
            target.read_text(encoding="utf-8") + "\n\ndef unused_synthetic_security_helper() -> bool:\n    return True\n",
            encoding="utf-8",
        )

    rc, out, _elapsed = _run_fitness(snap)
    assert rc != 0, f"Mutant {mutate_kind} was not caught!\n{out}"
    assert f"FAIL {expected_rule}" in out, f"Expected FAIL {expected_rule}, got:\n{out}"
    if mutate_kind == "inject_bidi":
        assert f"Trojan Source bidi control character found in {rel_path}" in out
    if mutate_kind == "inject_unused_ai_export":
        assert "backend/app/ai/mcp_chat.py::unused_synthetic_ai_helper" in out
        assert "ALLOWED_EXPORT_HELPERS" in out
    if mutate_kind == "inject_unused_security_export":
        assert "backend/app/security/updater_guard.py::unused_synthetic_security_helper" in out
        assert "ALLOWED_EXPORT_HELPERS" in out


def test_f12_passes_when_synthetic_helper_is_called_or_removed(tmp_path: Path):
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / "backend" / "app" / "security" / "updater_guard.py"
    original = target.read_text(encoding="utf-8")
    helper_def = "\n\ndef synthetic_guarded_helper() -> str:\n    return 'ok'\n"

    target.write_text(original + helper_def, encoding="utf-8")
    rc, out, _elapsed = _run_fitness(snap)
    assert rc != 0, out
    assert "FAIL F12_no_unreferenced_ai_security_exports" in out
    assert "backend/app/security/updater_guard.py::synthetic_guarded_helper" in out

    caller = snap / "backend" / "app" / "updater.py"
    caller_orig = caller.read_text(encoding="utf-8")
    caller.write_text(caller_orig + "\nfrom app.security.updater_guard import synthetic_guarded_helper\n_ = synthetic_guarded_helper()\n", encoding="utf-8")
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 0, out
    assert "PASS F12_no_unreferenced_ai_security_exports" in out

    caller.write_text(caller_orig, encoding="utf-8")
    target.write_text(original, encoding="utf-8")
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 0, out
    assert "PASS F12_no_unreferenced_ai_security_exports" in out


def test_f12_catches_mutual_recursion_method_collision_and_allows_reexport(tmp_path: Path):
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / "backend" / "app" / "security" / "updater_guard.py"
    original = target.read_text(encoding="utf-8")

    # 1. Dead mutual recursion must fail
    target.write_text(
        original + "\n\ndef cycle_a() -> int:\n    return cycle_b()\n\ndef cycle_b() -> int:\n    return cycle_a()\n",
        encoding="utf-8",
    )
    rc, out, _ = _run_fitness(snap)
    assert rc != 0 and "cycle_a" in out and "cycle_b" in out, out

    # 2. Same-named method on unrelated object must NOT mask dead export
    target.write_text(
        original + "\n\ndef dead_method_helper() -> bool:\n    return True\n",
        encoding="utf-8",
    )
    caller = snap / "backend" / "app" / "updater.py"
    caller_orig = caller.read_text(encoding="utf-8")
    caller.write_text(caller_orig + "\nclass _Dummy:\n    def dead_method_helper(self):\n        return 1\n_ = _Dummy().dead_method_helper()\n", encoding="utf-8")
    rc, out, _ = _run_fitness(snap)
    assert rc != 0 and "dead_method_helper" in out, out

    # 3. Cross-file re-export alias used by a third module must PASS
    target.write_text(
        original + "\n\ndef reexported_helper() -> str:\n    return 'ok'\n",
        encoding="utf-8",
    )
    reexp = snap / "backend" / "app" / "reexport_tmp.py"
    reexp.write_text("from app.security.updater_guard import reexported_helper as public_alias\n", encoding="utf-8")
    caller.write_text(caller_orig + "\nfrom app.reexport_tmp import public_alias\n_ = public_alias()\n", encoding="utf-8")
    rc, out, _ = _run_fitness(snap)
    assert rc == 0 and "PASS F12_no_unreferenced_ai_security_exports" in out, out

    # 3b. Caller importing only the re-exported alias (no app.ai/app.security/reexported_helper text) must PASS
    reexp_caller = snap / "backend" / "app" / "reexp_consumer_tmp.py"
    reexp_caller.write_text("from .reexport_tmp import public_alias\nVALUE = public_alias()\n", encoding="utf-8")
    caller.write_text(caller_orig, encoding="utf-8")
    rc, out, _ = _run_fitness(snap)
    assert rc == 0 and "PASS F12_no_unreferenced_ai_security_exports" in out, out
    reexp_caller.unlink()
    reexp.unlink()

    # 4. Helper referenced only in another live candidate function's default arg must PASS,
    #    while helper referenced only in a dead candidate's default arg must FAIL
    target.write_text(
        original
        + "\n\ndef default_live_helper() -> int:\n    return 7\n"
        + "\ndef live_default_owner(x: int = default_live_helper()) -> int:\n    return x\n"
        + "\ndef default_dead_helper() -> int:\n    return 9\n"
        + "\ndef dead_default_owner(x: int = default_dead_helper()) -> int:\n    return x\n",
        encoding="utf-8",
    )
    caller.write_text(caller_orig + "\nfrom app.security.updater_guard import live_default_owner\n_ = live_default_owner()\n", encoding="utf-8")
    rc, out, _ = _run_fitness(snap)
    assert rc != 0 and "default_dead_helper" in out and "default_live_helper" not in out, out

    # 5. import app.security + app.security.updater_guard.helper() must PASS
    target.write_text(original + "\n\ndef parent_pkg_helper() -> int:\n    return 1\n", encoding="utf-8")
    caller.write_text(caller_orig + "\nimport app.security\n_ = app.security.updater_guard.parent_pkg_helper()\n", encoding="utf-8")
    rc, out, _ = _run_fitness(snap)
    assert rc == 0 and "PASS F12_no_unreferenced_ai_security_exports" in out, out

    # 6. from app import security + security.updater_guard.helper() must PASS
    caller.write_text(caller_orig + "\nfrom app import security\n_ = security.updater_guard.parent_pkg_helper()\n", encoding="utf-8")
    rc, out, _ = _run_fitness(snap)
    assert rc == 0 and "PASS F12_no_unreferenced_ai_security_exports" in out, out

    # 7. Colliding module names (backend/tests/conftest.py vs tests/conftest.py) keep separate bindings
    be_conf = snap / "backend" / "tests" / "conftest.py"
    top_conf = snap / "tests" / "conftest.py"
    be_orig = be_conf.read_text(encoding="utf-8") if be_conf.exists() else ""
    top_orig = top_conf.read_text(encoding="utf-8") if top_conf.exists() else ""
    be_conf.write_text(be_orig + "\nfrom app.security.updater_guard import parent_pkg_helper\n_ = parent_pkg_helper()\n", encoding="utf-8")
    top_conf.write_text(top_orig + "\n", encoding="utf-8")
    caller.write_text(caller_orig, encoding="utf-8")
    rc, out, _ = _run_fitness(snap)
    assert rc == 0 and "PASS F12_no_unreferenced_ai_security_exports" in out, out



