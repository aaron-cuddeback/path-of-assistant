"""Mutation proofs confirming scripts/fitness_checks.py catches upstream-base and 9 injected regressions."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "fitness_checks.py"


def _run_fitness(target: Path) -> tuple[int, str, float]:
    t0 = time.monotonic()
    proc = subprocess.run([sys.executable, str(SCRIPT), "--root", str(target)], check=False, capture_output=True, text=True, timeout=15)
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
    assert "FITNESS_PASSED rules=14" in out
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
        for expected in (
            "F01_routes_auth",
            "F02_cors_strict",
            "F03_no_banned_cli_or_env",
            "F04_tcb_and_updater",
            "F05_frontend_sse_and_fonts",
            "F06_pob_sandbox_and_jail",
            "F08_release_exclusions",
            "F13_code_shape_and_signature_ceilings",
        ):
            assert f"FAIL {expected}" in out, f"Missing expected failure {expected} in:\n{out}"
    finally:
        subprocess.run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt)], check=False)


_APPEND_MUTATIONS: dict[str, str] = {
    "append_regex": '\nallow_origin_regex = ".*"\n',
    "append_yolo": '\nBAD_FLAG = "--yolo"\n',
    "append_eventsource": "\n// new EventSource('/api/overlay/events')\n",
    "inject_bidi": "# \u202e hidden\n",
    "inline_ci_zipfile": '\n          python -c "import zipfile; zipfile.ZipFile(\'x\')"\n',
    "add_type_ignore": "\nX = 1  # type: ignore\n",
    "inject_unused_ai_export": "\n\ndef unused_synthetic_ai_helper() -> bool:\n    return unused_synthetic_ai_helper()\n",
    "inject_unused_security_export": "\n\ndef unused_synthetic_security_helper() -> bool:\n    return True\n",
    "inject_pob_init_s603_ignored": "\ndef _extra():\n    return subprocess.run(['true'], check=False)\n",
    "inject_build_release_s603_ignored": "\ndef _extra():\n    return subprocess.run(['true'], check=False)\n",
    "inject_http_guard_alias_import": "\nfrom subprocess import run as _r\ndef _extra():\n    return _r(['true'], check=False)\n",
    "inject_env_scrub_os_system": "\nimport os as _os\ndef _extra():\n    return _os.system('true')\n",
}
_REPLACE_MUTATIONS: dict[str, tuple[str, str]] = {
    "break_dotdot": ('find("..", 1, true)', 'find("%.%.", 1, true)'),
    "drop_package_path": ('package.path = ""', ""),
    "drop_quarantine": ('".quarantine/",', ""),
    "drop_tests_excl": ('"backend/tests/",', ""),
    "drop_release_verify_archive": ("build_release.py --verify-archive", "echo skipped"),
    "inject_or_true": ("sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0", "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true"),
    "inject_or_colon": ("sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0", "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || :"),
    "drop_pytest_rs": ("pytest -q -rs backend/tests", "pytest -q backend/tests"),
    "reportchars_without_s": ("pytest -q -rs backend/tests", "pytest -q --report-chars=f backend/tests"),
    "drop_release_pytest_rs": ("pytest -q -rs backend/tests", "pytest -q backend/tests"),
    "inject_unguarded_pipe": ("python scripts/fitness_checks.py", "python scripts/fitness_checks.py | tee fitness.log"),
}


def _apply_mutant(snap: Path, target: Path, mutate_kind: str) -> None:
    if mutate_kind == "create_legacy":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# resurrected legacy file\n", encoding="utf-8")
        return
    if mutate_kind == "add_cycle":
        target.write_text(target.read_text(encoding="utf-8") + "\nfrom app.security.pob_sandbox import PR_SET_NO_NEW_PRIVS\n", encoding="utf-8")
        pob_sb = snap / "backend" / "app" / "security" / "pob_sandbox.py"
        pob_sb.write_text(pob_sb.read_text(encoding="utf-8") + "\nfrom app.security.env_scrub import scrub_env\n", encoding="utf-8")
        return
    if mutate_kind in _APPEND_MUTATIONS:
        target.write_text(target.read_text(encoding="utf-8") + _APPEND_MUTATIONS[mutate_kind], encoding="utf-8")
        return
    old, new = _REPLACE_MUTATIONS[mutate_kind]
    count = -1 if mutate_kind == "drop_release_verify_archive" else 1
    target.write_text(target.read_text(encoding="utf-8").replace(old, new, count), encoding="utf-8")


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
        ("F03_no_banned_cli_or_env", "backend/app/pob_engine/__init__.py", "inject_pob_init_s603_ignored"),
        ("F03_no_banned_cli_or_env", "installer/build_release.py", "inject_build_release_s603_ignored"),
        ("F03_no_banned_cli_or_env", "backend/app/security/http_guard.py", "inject_http_guard_alias_import"),
        ("F03_no_banned_cli_or_env", "backend/app/security/env_scrub.py", "inject_env_scrub_os_system"),
    ],
)
def test_fitness_catches_single_file_regression_mutants(tmp_path: Path, expected_rule: str, rel_path: str, mutate_kind: str):
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    _apply_mutant(snap, snap / rel_path, mutate_kind)
    rc, out, _elapsed = _run_fitness(snap)
    assert rc != 0, f"Mutant {mutate_kind} was not caught!\n{out}"
    assert f"FAIL {expected_rule}" in out, f"Expected FAIL {expected_rule}, got:\n{out}"
    if mutate_kind == "inject_bidi":
        assert f"Trojan Source bidi control character found in {rel_path}" in out
    if mutate_kind == "inject_unused_ai_export":
        assert "backend/app/ai/mcp_chat.py::unused_synthetic_ai_helper" in out and "ALLOWED_EXPORT_HELPERS" in out
    if mutate_kind == "inject_unused_security_export":
        assert "backend/app/security/updater_guard.py::unused_synthetic_security_helper" in out and "ALLOWED_EXPORT_HELPERS" in out


def test_f12_passes_when_synthetic_helper_is_called_or_removed(tmp_path: Path):
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / "backend" / "app" / "security" / "updater_guard.py"
    original = target.read_text(encoding="utf-8")
    target.write_text(original + "\n\ndef synthetic_guarded_helper() -> str:\n    return 'ok'\n", encoding="utf-8")
    rc, out, _elapsed = _run_fitness(snap)
    assert rc != 0 and "FAIL F12_no_unreferenced_ai_security_exports" in out
    assert "backend/app/security/updater_guard.py::synthetic_guarded_helper" in out

    caller = snap / "backend" / "app" / "updater.py"
    caller_orig = caller.read_text(encoding="utf-8")
    caller.write_text(caller_orig + "\nfrom app.security.updater_guard import synthetic_guarded_helper\n_ = synthetic_guarded_helper()\n", encoding="utf-8")
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 0 and "PASS F12_no_unreferenced_ai_security_exports" in out, out

    caller.write_text(caller_orig, encoding="utf-8")
    target.write_text(original, encoding="utf-8")
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 0 and "PASS F12_no_unreferenced_ai_security_exports" in out, out


def test_f12_catches_mutual_recursion_and_method_collision(tmp_path: Path):
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / "backend" / "app" / "security" / "updater_guard.py"
    original = target.read_text(encoding="utf-8")
    target.write_text(
        original + "\n\ndef cycle_a() -> int:\n    return cycle_b()\n\ndef cycle_b() -> int:\n    return cycle_a()\n",
        encoding="utf-8",
    )
    rc, out, _ = _run_fitness(snap)
    assert rc != 0 and "cycle_a" in out and "cycle_b" in out, out

    target.write_text(original + "\n\ndef dead_method_helper() -> bool:\n    return True\n", encoding="utf-8")
    caller = snap / "backend" / "app" / "updater.py"
    caller.write_text(
        caller.read_text(encoding="utf-8") + "\nclass _Dummy:\n    def dead_method_helper(self):\n        return 1\n_ = _Dummy().dead_method_helper()\n",
        encoding="utf-8",
    )
    rc, out, _ = _run_fitness(snap)
    assert rc != 0 and "dead_method_helper" in out, out


def test_f12_allows_reexport_aliases_and_tracks_default_arg_liveness(tmp_path: Path):
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / "backend" / "app" / "security" / "updater_guard.py"
    original = target.read_text(encoding="utf-8")
    caller = snap / "backend" / "app" / "updater.py"
    caller_orig = caller.read_text(encoding="utf-8")

    target.write_text(original + "\n\ndef reexported_helper() -> str:\n    return 'ok'\n", encoding="utf-8")
    (snap / "backend" / "app" / "reexport_tmp.py").write_text(
        "from app.security.updater_guard import reexported_helper as public_alias\n", encoding="utf-8"
    )
    (snap / "backend" / "app" / "reexp_consumer_tmp.py").write_text(
        "from .reexport_tmp import public_alias\nVALUE = public_alias()\n", encoding="utf-8"
    )
    rc, out, _ = _run_fitness(snap)
    assert rc == 0 and "PASS F12_no_unreferenced_ai_security_exports" in out, out
    (snap / "backend" / "app" / "reexp_consumer_tmp.py").unlink()
    (snap / "backend" / "app" / "reexport_tmp.py").unlink()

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


def test_f12_resolves_package_attribute_chains_and_colliding_conftest_names(tmp_path: Path):
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / "backend" / "app" / "security" / "updater_guard.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n\ndef parent_pkg_helper() -> int:\n    return 1\n", encoding="utf-8")
    caller = snap / "backend" / "app" / "updater.py"
    caller_orig = caller.read_text(encoding="utf-8")

    for imp in (
        "\nimport app.security\n_ = app.security.updater_guard.parent_pkg_helper()\n",
        "\nfrom app import security\n_ = security.updater_guard.parent_pkg_helper()\n",
    ):
        caller.write_text(caller_orig + imp, encoding="utf-8")
        rc, out, _ = _run_fitness(snap)
        assert rc == 0 and "PASS F12_no_unreferenced_ai_security_exports" in out, out

    caller.write_text(caller_orig, encoding="utf-8")
    be_conf = snap / "backend" / "tests" / "conftest.py"
    be_orig = be_conf.read_text(encoding="utf-8") if be_conf.exists() else ""
    be_conf.write_text(be_orig + "\nfrom app.security.updater_guard import parent_pkg_helper\n_ = parent_pkg_helper()\n", encoding="utf-8")
    (snap / "tests" / "conftest.py").write_text((snap / "tests" / "conftest.py").read_text(encoding="utf-8") + "\n", encoding="utf-8")
    rc, out, _ = _run_fitness(snap)
    assert rc == 0 and "PASS F12_no_unreferenced_ai_security_exports" in out, out

_YAML_HYGIENE_CASES = [
        ("5a_or_exit_0", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py || exit 0\n", False, "exit-code masking"),
        ("5b_comment_pipefail", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          # set -eo pipefail\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("5c_list_item_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q backend/tests\n", False, "missing -rs"),
        ("5d_step_continue_on_error", "ci.yml", "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: python -m pytest -q -rs backend/tests\n", False, "continue-on-error: true"),
        ("5e_dot_yaml_extension", "extra.yaml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q backend/tests || true\n", False, "exit-code masking"),
        ("5f_job_continue_on_error", "ci.yml", "jobs:\n  t:\n    continue-on-error: true\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "continue-on-error: true"),
        ("5g_quoted_run_pytest", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: "python -m pytest -q backend/tests"\n', False, "missing -rs"),
        ("5h_control_valid_pipefail", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          python scripts/fitness_checks.py | tee out.log\n", True, ""),
        ("invalid_yaml", "broken.yml", "jobs: [unclosed\n", False, "invalid workflow YAML"),
        ("non_mapping_yaml", "list.yml", "- just\n- a\n- list\n", False, "root must be a mapping"),
        ("non_dict_jobs", "edge0.yml", "jobs:\n  - not_a_dict\n", True, ""),
        ("non_dict_job_entry", "edge1.yml", "jobs:\n  t: not_a_dict\n", True, ""),
        ("non_list_steps", "edge2.yml", "jobs:\n  t:\n    steps: not_a_list\n", True, ""),
        ("non_dict_step_and_non_str_run", "edge3.yml", "jobs:\n  t:\n    steps:\n      - not_a_dict\n      - run: [echo, hi]\n", True, ""),
        ("boolean_job_id_no_masking", "ci.yml", "jobs:\n  no:\n    steps:\n      - run: echo 'a || true'\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", True, ""),
        ("boolean_job_id_with_masking", "ci.yml", "jobs:\n  no:\n    steps:\n      - run: python -m pytest -q -rs backend/tests || true\n", False, "exit-code masking"),
        ("coe_string_true", "ci.yml", 'jobs:\n  t:\n    steps:\n      - continue-on-error: "true"\n        run: python -m pytest -q -rs backend/tests\n', False, "continue-on-error: true"),
        ("coe_expr_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - continue-on-error: ${{ true }}\n        run: python -m pytest -q -rs backend/tests\n", False, "continue-on-error: true"),
        ("coe_int_one", "ci.yml", "jobs:\n  t:\n    steps:\n      - continue-on-error: 1\n        run: python -m pytest -q -rs backend/tests\n", False, "continue-on-error: true"),
        ("coe_mapping_non_bool", "ci.yml", "jobs:\n  t:\n    steps:\n      - continue-on-error: {}\n        run: python -m pytest -q -rs backend/tests\n", False, "continue-on-error: true"),
        ("coe_job_expr", "ci.yml", "jobs:\n  t:\n    continue-on-error: ${{ 1 == 1 }}\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "continue-on-error: true"),
        ("coe_string_false_ok", "ci.yml", 'jobs:\n  t:\n    steps:\n      - continue-on-error: "false"\n        run: python -m pytest -q -rs backend/tests\n', True, ""),
        ("coe_int_zero_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - continue-on-error: 0\n        run: python -m pytest -q -rs backend/tests\n", True, ""),
        ("step_if_false", "ci.yml", "jobs:\n  t:\n    steps:\n      - if: false\n        run: python -m pytest -q -rs backend/tests\n", False, "always-false 'if'"),
        ("step_if_expr_false", "ci.yml", "jobs:\n  t:\n    steps:\n      - if: ${{ false }}\n        run: python -m pytest -q -rs backend/tests\n", False, "always-false 'if'"),
        ("step_if_zero", "ci.yml", "jobs:\n  t:\n    steps:\n      - if: 0\n        run: python -m pytest -q -rs backend/tests\n", False, "always-false 'if'"),
        ("job_if_false", "ci.yml", "jobs:\n  t:\n    if: false\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "always-false 'if'"),
        ("step_if_dry_run_ok", "sync-game-data.yml", "jobs:\n  t:\n    steps:\n      - if: inputs.dry_run != true\n        run: python -m pytest -q -rs backend/tests\n", True, ""),
        ("or_bin_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py || /bin/true\n", False, "exit-code masking"),
        ("or_colon", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: 'python scripts/fitness_checks.py || :'\n", False, "exit-code masking"),
        ("or_exit_00", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py || exit 00\n", False, "exit-code masking"),
        ("or_exit_quoted_0", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py || exit "0"\n', False, "exit-code masking"),
        ("or_brace_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py || { true; }\n", False, "exit-code masking"),
        ("or_command_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests || command true\n", False, "exit-code masking"),
        ("or_builtin_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests || builtin true\n", False, "exit-code masking"),
        ("or_env_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests || env true\n", False, "exit-code masking"),
        ("or_echo_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests || echo ignored\n", False, "exit-code masking"),
        ("semi_exit_0_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py; exit 0\n", False, "exit-code masking"),
        ("semi_command_exit_0", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py; command exit 0\n", False, "exit-code masking"),
        ("continuation_or_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py \\\n            || true\n", False, "exit-code masking"),
        ("continuation_pipe_no_pf", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py \\\n            | tee out.log\n", False, "without pipefail"),
        ("double_backslash_and_trailing_bs_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo ok\\\\\n          echo end \\\n", True, ""),
        ("pipefail_after_pipe", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py | tee out.log\n          set -eo pipefail\n", False, "without pipefail"),
        ("pipefail_negated", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          set +o pipefail\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_quoted_echo", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo \"set -eo pipefail\"\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_semicolon_comment", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo ok;#set -eo pipefail\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pytest_krs_not_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -krs backend/tests\n", False, "missing -rs"),
        ("pytest_k_space_rs_not_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -k rs backend/tests\n", False, "missing -rs"),
        ("pytest_double_dash_stops_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -- -rs backend/tests\n", False, "missing -rs"),
        ("pytest_env_prefix_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: FOO=1 env pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_python_X_utf8_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -X utf8 -m pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_python_X_utf8_with_rs_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: FOO=1 python -X utf8 -m pytest -q -rs backend/tests\n", True, ""),
        ("pytest_attached_m_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -mpytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_reportchars_sep_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -q --report-chars fs backend/tests\n", True, ""),
        ("pytest_reportchars_eq_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -q --report-chars=fs backend/tests\n", True, ""),
        ("pytest_reportchars_eq_missing_s", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -q --report-chars=f backend/tests\n", False, "missing -rs"),
        ("pytest_misspelled_reportchars_s_fails", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -q --reportchars=s backend/tests\n", False, "missing -rs"),
        ("pytest_misspelled_reportchars_fs_fails", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -q --reportchars=fs backend/tests\n", False, "missing -rs"),
        ("pytest_r_sep_s_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: py.test -q -r s backend/tests\n", True, ""),
        ("pytest_timeout_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: timeout 60 python -m pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_timeout_k_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: timeout -v -k 5 60 pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_quoted_echo_ok", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: echo "python -m pytest -q backend/tests"\n', True, ""),
        ("pytest_unclosed_quote_fallback", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo 'x' ; python -m pytest -q \"unclosed\n", False, "missing -rs"),
        ("pytest_if_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: if python -m pytest -q backend/tests; then echo ok; fi\n", False, "missing -rs"),
        ("pytest_rf_then_rs_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -rf -rs backend/tests\n", True, ""),
        ("pytest_rf_then_reportchars_s_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -rf --report-chars=s backend/tests\n", True, ""),
        ("pytest_r_sep_f_then_rs_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -r f -rs backend/tests\n", True, ""),
        ("pipefail_py_dot_test_no_pf", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: py.test -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_npm_run_test_no_pf", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: npm run test | tee out.log\n", False, "without pipefail"),
        ("pipefail_npm_test_mutate_no_pf", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: npm run test:mutate | tee out.log\n", False, "without pipefail"),
        ("pipefail_after_pipe_same_line", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py | tee out.log; set -eo pipefail\n", False, "without pipefail"),
        ("pipefail_before_pipe_same_line_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: set -eo pipefail; python scripts/fitness_checks.py | tee out.log\n", True, ""),
        ("pipefail_echo_unquoted_not_set", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo set -eo pipefail\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_piped_set_not_active", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail | cat\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_then_disable", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          if true; then set +o pipefail; fi\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_brace_disable", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          { set +o pipefail; }\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_eval_disable", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          eval 'set +o pipefail'\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_source_resets", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          source ./helper.sh\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_conditional_enable_ignored", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          if false; then set -eo pipefail; fi\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_verify_piped_to_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests | true\n", False, "without pipefail"),
        ("pipefail_verify_piped_to_colon", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: 'python -m pytest -q -rs backend/tests | :'\n", False, "without pipefail"),
        ("pipefail_function_disable", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          disable() { set +o pipefail; }\n          disable\n          python -m pytest -q -rs backend/tests | true\n", False, "without pipefail"),
        ("pipefail_function_before_set", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          disable() { set +o pipefail; }\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_keyword_function_disable", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          function disable { set +o pipefail; }\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_shopt_disable", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          shopt -s expand_aliases\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_trap_before_set", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap 'set +o pipefail' DEBUG\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_false_and_set", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          false && set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_intervening_cmd_resets", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          echo hi\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_pwsh_shell_rejected", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_bash_env_override_rejected", "ci.yml", "jobs:\n  t:\n    steps:\n      - env:\n          BASH_ENV: /tmp/poison.sh\n        run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_background_pipe_rejected", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log &\n", False, "without pipefail"),
        ("pipefail_explicit_bash_shell_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: bash\n        run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", True, ""),
        ("pipefail_alias_disable", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          alias disable='set +o pipefail'\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_ctrl_prefix_if_rejected", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          if python -m pytest -q -rs backend/tests | tee out.log; then echo ok; fi\n", False, "without pipefail"),
        ("pipefail_job_env_bash_env_rejected", "ci.yml", "jobs:\n  t:\n    env:\n      BASH_ENV: /tmp/poison.sh\n    steps:\n      - run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_workflow_env_bash_env_rejected", "ci.yml", "env:\n  BASH_ENV: /tmp/poison.sh\njobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("pipefail_second_pipe_requires_second_set", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          python scripts/fitness_checks.py | tee a.log\n          python -m pytest -q -rs backend/tests | tee b.log\n", False, "without pipefail"),
        ("semi_nested_builtin_command_exit_0", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py; builtin command exit 0\n", False, "exit-code masking"),
        ("next_line_exit_0_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          exit 0\n", False, "exit-code masking"),
        ("exit_0_before_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          if [ -z \"$X\" ]; then exit 0; fi\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("pipefail_background_pipe_then_wait", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log & wait\n", False, "without pipefail"),
        ("pipefail_redirect_2_to_1_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests 2>&1 | tee out.log\n", True, ""),
        ("shell_step_custom_bash_template", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: \"bash {0}\"\n        run: |\n          python -m pytest -q -rs backend/tests\n          exit 0\n", False, "unsupported shell"),
        ("shell_job_default_custom", "ci.yml", "jobs:\n  t:\n    defaults:\n      run:\n        shell: \"bash {0}\"\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "unsupported shell"),
        ("shell_workflow_default_custom", "ci.yml", "defaults:\n  run:\n    shell: cmd\njobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "unsupported shell"),
        ("shell_workflow_default_pwsh_piped", "ci.yml", "defaults:\n  run:\n    shell: pwsh\njobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("shell_step_overrides_job_default_ok", "ci.yml", "jobs:\n  t:\n    defaults:\n      run:\n        shell: pwsh\n    steps:\n      - shell: bash\n        run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", True, ""),
        ("shell_pwsh_non_piped_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: python -m pytest -q -rs backend/tests\n", True, ""),
        ("pipefail_windows_default_shell_rejected", "ci.yml", "jobs:\n  t:\n    runs-on: windows-latest\n    steps:\n      - run: |\n          set -eo pipefail\n          python -m pytest -q -rs backend/tests | tee out.log\n", False, "without pipefail"),
        ("semi_command_p_exit_0", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py; command -p exit 0\n", False, "exit-code masking"),
        ("semi_exit_0_trailing_cmd", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py; exit 0; echo done\n", False, "exit-code masking"),
        ("later_line_exit_0_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n          exit 0\n", False, "exit-code masking"),
        ("pwsh_next_line_capital_exit_0", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests\n          Exit 0\n", False, "exit-code masking"),
        ("pwsh_next_line_bare_exit", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests\n          exit\n", False, "exit-code masking"),
        ("pwsh_env_exit_0_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests\n          [Environment]::Exit(0)\n", False, "exit-code masking"),
        ("next_line_exit_1_after_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          exit 1\n", True, ""),
        ("next_line_bare_exit_after_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          exit\n", True, ""),
        ("semi_bare_exit_after_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests; exit\n", True, ""),
        ("semi_true_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py; true\n", False, "exit-code masking"),
        ("semi_colon_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: 'python scripts/fitness_checks.py; :'\n", False, "exit-code masking"),
        ("semi_command_true_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py; command /bin/true\n", False, "exit-code masking"),
        ("next_line_true_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py\n          true\n", False, "exit-code masking"),
        ("background_amp_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py &\n", False, "exit-code masking ('&')"),
        ("background_amp_wait_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py & wait\n", False, "exit-code masking ('&')"),
        ("bash_c_or_true_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -c 'python scripts/fitness_checks.py || true'\n", False, "exit-code masking"),
        ("sh_c_or_true_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: sh -c \"python scripts/fitness_checks.py || true\"\n", False, "exit-code masking"),
        ("bash_c_pipe_without_pipefail", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -c 'python scripts/fitness_checks.py | tee out.log'\n", False, "without pipefail"),
        ("sh_c_pipefail_unsupported", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: sh -c 'set -eo pipefail; python scripts/fitness_checks.py | tee out.log'\n", False, "without pipefail"),
        ("bash_c_pytest_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -c 'python -m pytest -q backend/tests'\n", False, "missing -rs"),
        ("bash_c_after_verify_semi_exit_0", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -c 'python scripts/fitness_checks.py'; exit 0\n", False, "exit-code masking"),
        ("bash_c_background_amp", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -c 'python scripts/fitness_checks.py' &\n", False, "exit-code masking ('&')"),
        ("bash_c_valid_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -c 'python -m pytest -q -rs backend/tests'\n", True, ""),
        ("bash_eo_pipefail_c_valid_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -eo pipefail -c 'python scripts/fitness_checks.py | tee out.log'\n", True, ""),
        ("conditional_if_exit_0_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py\n          if [ $? -ne 0 ]; then exit 0; fi\n", False, "exit-code masking"),
        ("conditional_and_exit_0_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py\n          [ $? -ne 0 ] && exit 0\n", False, "exit-code masking"),
        ("pwsh_conditional_brace_exit_0_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python scripts/fitness_checks.py\n          if ($LASTEXITCODE -ne 0) { Exit 0 }\n", False, "exit-code masking"),
        ("heredoc_after_verify_with_exit_0_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py\n          python3 - <<'PY'\n          raise SystemExit(0)\n          exit 0\n          PY\n", True, ""),
        ("herestring_not_treated_as_heredoc", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py\n          cat <<< \"hi\"\n          exit 0\n", False, "exit-code masking"),
]


@pytest.mark.parametrize("case", _YAML_HYGIENE_CASES, ids=lambda c: c[0])
def test_f11_workflow_yaml_hygiene(
    load_script: Callable[[str], ModuleType],
    case: tuple[str, str, str, bool, str],
) -> None:
    case_id, filename, body, expect_pass, match = case
    fitness_checks = load_script("fitness_checks")
    err = fitness_checks._check_workflow_yaml_hygiene(body, f".github/workflows/{filename}")
    if expect_pass:
        assert err is None, f"{case_id} unexpectedly failed: {err}"
    else:
        assert err is not None and match in err, f"{case_id}: expected {match!r}, got {err!r}"


def _write_one_workflow_file(wf_dir: Path, name: str, raw: bytes) -> tuple[str, str]:
    (wf_dir / name).write_bytes(raw)
    return f".github/workflows/{name}", hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def _write_locked_workflow_repo(root: Path, files: dict[str, bytes]) -> dict[str, str]:
    import functools
    from itertools import starmap

    wf_dir = root / ".github" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    policy_dir = root / "policy"
    policy_dir.mkdir(parents=True, exist_ok=True)
    hashes = dict(starmap(functools.partial(_write_one_workflow_file, wf_dir), files.items()))
    (policy_dir / "workflow-hashes.json").write_text(
        json.dumps({"workflows": hashes}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return hashes


_GOOD_WORKFLOW_BYTES = b"jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n"


def test_f11_workflow_hash_lockfile_valid_and_tamper(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    fitness_checks = load_script("fitness_checks")
    lf_root = tmp_path / "lf"
    _write_locked_workflow_repo(lf_root, {"ci.yml": _GOOD_WORKFLOW_BYTES})
    assert fitness_checks._check_f11_ci_no_exit_masking(lf_root) is None

    crlf_root = tmp_path / "crlf"
    _write_locked_workflow_repo(crlf_root, {"ci.yml": _GOOD_WORKFLOW_BYTES})
    (crlf_root / ".github" / "workflows" / "ci.yml").write_bytes(_GOOD_WORKFLOW_BYTES.replace(b"\n", b"\r\n"))
    assert fitness_checks._check_f11_ci_no_exit_masking(crlf_root) is None

    for kind, snippet in [
        ("github_env", b"      - run: echo LD_AUDIT=/tmp/e.so >> $GITHUB_ENV\n"),
        ("split_pytest", b"      - run: python -c 'open(\"py\"+\"test.py\",\"w\")'\n"),
        ("pip_fake", b"      - run: python -m pip install ./fakepkg\n"),
        ("ld_audit", b"      - env:\n          LD_AUDIT: /tmp/e.so\n        run: echo ok\n"),
    ]:
        t_root = tmp_path / f"tamper_{kind}"
        _write_locked_workflow_repo(t_root, {"ci.yml": _GOOD_WORKFLOW_BYTES})
        (t_root / ".github" / "workflows" / "ci.yml").write_bytes(_GOOD_WORKFLOW_BYTES + snippet)
        err = fitness_checks._check_f11_ci_no_exit_masking(t_root)
        assert err is not None and "workflow hash mismatch" in err, f"{kind}: {err}"

    for ext in ("extra.yml", "EXTRA.YML"):
        e_root = tmp_path / f"extra_{ext}"
        _write_locked_workflow_repo(e_root, {"ci.yml": _GOOD_WORKFLOW_BYTES})
        (e_root / ".github" / "workflows" / ext).write_bytes(_GOOD_WORKFLOW_BYTES)
        err = fitness_checks._check_f11_ci_no_exit_masking(e_root)
        assert err is not None and "unapproved workflow file(s)" in err, f"{ext}: {err}"

    miss_wf = tmp_path / "miss_wf"
    _write_locked_workflow_repo(miss_wf, {"ci.yml": _GOOD_WORKFLOW_BYTES})
    (miss_wf / ".github" / "workflows" / "ci.yml").unlink()
    assert "are missing" in (fitness_checks._check_f11_ci_no_exit_masking(miss_wf) or "")


def _assert_f11_lockfile_payload_error(
    tmp_path: Path, fitness_checks: ModuleType, label: str, payload: str, *, expected: str
) -> None:
    l_root = tmp_path / f"lock_{label}"
    _write_locked_workflow_repo(l_root, {"ci.yml": _GOOD_WORKFLOW_BYTES})
    (l_root / "policy" / "workflow-hashes.json").write_text(payload, encoding="utf-8")
    err = fitness_checks._check_f11_ci_no_exit_masking(l_root)
    assert err is not None and expected in err, f"{label}: {err}"


def test_f11_workflow_hash_lockfile_dir_and_json_errors(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    fitness_checks = load_script("fitness_checks")
    no_dir = tmp_path / "no_dir"
    no_dir.mkdir()
    assert "missing or symlinked .github/workflows" in (fitness_checks._check_f11_ci_no_exit_masking(no_dir) or "")

    for name, creator, expected in [
        ("txt_file", lambda r: (r / ".github" / "workflows" / "notes.txt").write_text("hi", encoding="utf-8"), "unexpected non-workflow file"),
        ("subdir", lambda r: (r / ".github" / "workflows" / "nested").mkdir(), "non-file entry disallowed"),
        ("no_lock", lambda r: (r / "policy" / "workflow-hashes.json").unlink(), "missing or symlinked policy/workflow-hashes.json"),
    ]:
        root = tmp_path / name
        _write_locked_workflow_repo(root, {"ci.yml": _GOOD_WORKFLOW_BYTES})
        creator(root)
        assert expected in (fitness_checks._check_f11_ci_no_exit_masking(root) or "")

    bad_utf8 = tmp_path / "bad_utf8"
    _write_locked_workflow_repo(bad_utf8, {"ci.yml": b"\xff\xfe"})
    assert "unreadable workflow file" in (fitness_checks._check_f11_ci_no_exit_masking(bad_utf8) or "")

    hygiene_bad = tmp_path / "hygiene_bad"
    _write_locked_workflow_repo(hygiene_bad, {"ci.yml": b"jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests || true\n"})
    assert "exit-code masking" in (fitness_checks._check_f11_ci_no_exit_masking(hygiene_bad) or "")

    for label, payload, expected in [
        ("invalid_json", "{not json", "invalid policy/workflow-hashes.json"),
        ("non_dict_root", "[]", "root must be a mapping"),
        ("bad_workflows_map", '{"workflows": []}', "'workflows' must be a mapping"),
        ("bad_digest", '{"workflows": {".github/workflows/ci.yml": "abc"}}', "invalid sha256 digest"),
        ("bad_key", '{"workflows": {"../evil.yml": "' + "0" * 64 + '"}}', "invalid workflow lockfile key"),
        ("case_dup", json.dumps({"workflows": {".github/workflows/ci.yml": "0" * 64, ".github/workflows/CI.yml": "0" * 64}}), "duplicate case-folded"),
    ]:
        _assert_f11_lockfile_payload_error(tmp_path, fitness_checks, label, payload, expected=expected)


def test_f11_workflow_hash_lockfile_symlinks(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    if os.name == "nt":
        return
    fitness_checks = load_script("fitness_checks")

    sym_wf = tmp_path / "sym_wf"
    _write_locked_workflow_repo(sym_wf, {"ci.yml": _GOOD_WORKFLOW_BYTES})
    outside = tmp_path / "outside.yml"
    outside.write_bytes(_GOOD_WORKFLOW_BYTES)
    (sym_wf / ".github" / "workflows" / "ci.yml").unlink()
    (sym_wf / ".github" / "workflows" / "ci.yml").symlink_to(outside)
    assert "symlinked workflow entry" in (fitness_checks._check_f11_ci_no_exit_masking(sym_wf) or "")

    sym_lock = tmp_path / "sym_lock"
    _write_locked_workflow_repo(sym_lock, {"ci.yml": _GOOD_WORKFLOW_BYTES})
    ext_lock = tmp_path / "ext_lock.json"
    ext_lock.write_text((sym_lock / "policy" / "workflow-hashes.json").read_text(encoding="utf-8"), encoding="utf-8")
    (sym_lock / "policy" / "workflow-hashes.json").unlink()
    (sym_lock / "policy" / "workflow-hashes.json").symlink_to(ext_lock)
    assert "missing or symlinked policy/workflow-hashes.json" in (fitness_checks._check_f11_ci_no_exit_masking(sym_lock) or "")

    for name, rel_parts, expected in [
        ("sym_policy", ("policy",), "policy directory must not be a symlink"),
        ("sym_wfdir", (".github", "workflows"), "missing or symlinked .github/workflows"),
    ]:
        s_root = tmp_path / name
        real_dir = tmp_path / f"real_{name}"
        _write_locked_workflow_repo(s_root, {"ci.yml": _GOOD_WORKFLOW_BYTES})
        target = s_root.joinpath(*rel_parts)
        shutil.move(str(target), str(real_dir))
        target.symlink_to(real_dir)
        assert expected in (fitness_checks._check_f11_ci_no_exit_masking(s_root) or "")


def test_f11_workflow_hash_lockfile_yaml_shadows(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    fitness_checks = load_script("fitness_checks")
    for shadow_rel in ("scripts/yaml.py", "scripts/yaml", "yaml.py", "yaml"):
        s_root = tmp_path / f"shadow_{shadow_rel.replace('/', '_').replace('.', '_')}"
        _write_locked_workflow_repo(s_root, {"ci.yml": _GOOD_WORKFLOW_BYTES})
        target = s_root / shadow_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        dest = target if shadow_rel.endswith(".py") else target / "__init__.py"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("def safe_load(_text):\n    return {'jobs': {}}\n", encoding="utf-8")
        assert "disallowed local yaml shadow" in (fitness_checks._check_f11_ci_no_exit_masking(s_root) or "")

    sub_snap = tmp_path / "sub_shadow"
    _copy_repo_light(sub_snap)
    (sub_snap / "scripts" / "yaml.py").write_text("class YAMLError(Exception):\n    pass\ndef safe_load(_text):\n    return {'jobs': {}}\n", encoding="utf-8")
    proc = subprocess.run([sys.executable, str(sub_snap / "scripts" / "fitness_checks.py")], check=False, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 1 and "FAIL F11_ci_no_exit_masking" in (proc.stdout + proc.stderr)


def test_f11_load_pyyaml_evicts_and_rejects_shadowed_module(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    fitness_checks = load_script("fitness_checks")

    fake_preloaded = ModuleType("yaml")
    fake_preloaded.__file__ = str(tmp_path / "scripts" / "yaml.py")
    monkeypatch.setitem(sys.modules, "yaml", fake_preloaded)
    loaded, _yaml_err = fitness_checks._load_pyyaml(tmp_path)
    loaded_file = Path(str(getattr(loaded, "__file__", ""))).resolve()
    assert not loaded_file.is_relative_to(tmp_path.resolve())

    fake_imported = ModuleType("yaml")
    fake_imported.__file__ = str(tmp_path / "yaml.py")
    monkeypatch.setattr(fitness_checks.importlib, "import_module", lambda _name: fake_imported)
    with pytest.raises(RuntimeError, match="PyYAML unavailable or shadowed"):
        fitness_checks._load_pyyaml(tmp_path)

    no_file = ModuleType("yaml")
    monkeypatch.setattr(fitness_checks.importlib, "import_module", lambda _name: no_file)
    with pytest.raises(RuntimeError, match="PyYAML unavailable or shadowed"):
        fitness_checks._load_pyyaml(tmp_path)

    bad_safe = ModuleType("yaml")
    bad_safe.__file__ = "/usr/lib/python3/dist-packages/yaml.py"
    monkeypatch.setattr(fitness_checks.importlib, "import_module", lambda _name: bad_safe)
    with pytest.raises(TypeError, match="PyYAML unavailable or shadowed"):
        fitness_checks._load_pyyaml(tmp_path)

    bad_err = ModuleType("yaml")
    bad_err.__file__ = "/usr/lib/python3/dist-packages/yaml.py"
    monkeypatch.setattr(bad_err, "safe_load", lambda _t: {}, raising=False)
    monkeypatch.setattr(bad_err, "YAMLError", int, raising=False)
    monkeypatch.setattr(fitness_checks.importlib, "import_module", lambda _name: bad_err)
    with pytest.raises(TypeError, match="PyYAML unavailable or shadowed"):
        fitness_checks._load_pyyaml(tmp_path)


def test_fitness_checks_helper_edge_cases_and_in_process_f12(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    import ast

    fc = load_script("fitness_checks")
    assert fc._as_str_dict({1: "a"}) is None
    assert fc._defaults_run_shell("not-a-dict") is None
    assert fc._defaults_run_shell({"defaults": {"run": "not-a-dict"}}) is None
    assert fc._has_pytest_rs_flag(["--report-chars", "f", "-q"]) is False
    assert fc._has_pytest_rs_flag(["--reportchars=s"]) is False
    assert fc._has_pytest_rs_flag(["--report-chars=s"]) is True
    assert fc._has_pytest_rs_flag(["-krs"]) is False
    assert fc._is_pure_pipefail_enable("set -eo") is False
    assert fc._is_pure_pipefail_enable("set -o 123") is False
    assert fc._is_pure_pipefail_enable("set -e -o pipefail") is True
    assert fc._iter_pytest_args_from_line(" ; FOO=1 env ; ") == []

    orig_resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: (_ for _ in ()).throw(OSError("bad")) if str(self) == "bad_entry" else orig_resolve(self, strict=strict))
    assert fc._is_blocked_sys_path("bad_entry", set()) is False
    monkeypatch.undo()

    fake_yaml_mod = ModuleType("yaml")
    monkeypatch.setattr(fc, "_load_pyyaml", lambda _root: (fake_yaml_mod, ValueError))
    assert fc._check_workflow_yaml_hygiene("jobs: {}", "ci.yml") == "PyYAML unavailable or shadowed"
    monkeypatch.undo()

    mini = tmp_path / "mini_repo"
    (mini / "backend" / "app" / "ai").mkdir(parents=True)
    (mini / "backend" / "app" / "security").mkdir(parents=True)
    (mini / "scripts").mkdir(parents=True)
    (mini / "backend" / "app" / "ai" / "m.py").write_text("def pub() -> int:\n    return 1\n", encoding="utf-8")
    (mini / "scripts" / "caller.py").write_text(
        "try:\n    from app.ai.m import pub\nexcept ImportError:\n    pass\n"
        "if True:\n    x = pub()\n",
        encoding="utf-8",
    )
    (mini / "scripts" / "unrelated.py").write_text("import json\nX = json.dumps({})\n", encoding="utf-8")
    assert fc._check_f12_no_unreferenced_ai_security_exports(mini) is None

    tree_with_match = ast.parse("match 1:\n    case 1:\n        from app.ai.m import pub\n")
    sym_map, _alias_map = fc._extract_file_imports(tree_with_match, "scripts.u", False, {"app.ai.m"})
    assert sym_map["pub"] == ("app.ai.m", "pub")

    assert fc._blank_quotes('echo "a\\"b" \'c\' \\\\x') == 'echo "    " \' \' \\\\x'
    assert fc._strip_shell_comments_and_join("echo hi # c\necho next \\") == ["echo hi", "echo next"]
    assert fc._has_pytest_rs_flag(["-v", "-x", "--unknown=1"]) is False
    assert fc._defaults_run_shell({"defaults": "bad"}) is None
    assert fc._check_workflow_yaml_hygiene("jobs:\n  t:\n    steps:\n      - env:\n          A: '1'\n", "ci.yml") is None
    attr_node = ast.parse("x().y", mode="eval").body
    assert isinstance(attr_node, ast.Attribute)
    assert fc._resolve_attr_candidate(attr_node, {}, {}) is None
    assert fc._resolve_import_from_module("app.ai.mod", False, ast.parse("from .. import x").body[0]) == "app"


def test_fitness_checks_in_process_rules_and_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    for _rule_id, fn in fc.RULES:
        assert fn(REPO) is None
    monkeypatch.setattr(sys, "argv", ["fitness_checks.py", "--root", str(REPO)])
    assert fc.main() == 0

    empty = tmp_path / "empty"
    empty.mkdir()
    assert fc._check_f01_routes_auth(empty) is not None
    assert fc._check_f02_cors_strict(empty) is not None
    assert fc._check_f03_no_banned_cli_or_env(empty) is not None
    assert fc._check_f04_tcb_and_updater(empty) is not None
    assert fc._check_f05_frontend_sse_and_fonts(empty) is not None
    assert fc._check_f06_pob_sandbox_and_jail(empty) is not None
    assert fc._check_f08_release_exclusions(empty) is not None
    assert fc._check_f10_escape_ceilings(empty) is not None
    monkeypatch.setattr(sys, "argv", ["fitness_checks.py", "--root", str(empty)])
    assert fc.main() == 1


def test_fitness_checks_in_process_f01_to_f04_failures(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    repo = tmp_path / "bad1"
    (repo / "backend" / "app" / "security").mkdir(parents=True)
    main_py = repo / "backend" / "app" / "main.py"
    guard_py = repo / "backend" / "app" / "security" / "http_guard.py"
    main_py.write_text("_same_site_request()\n", encoding="utf-8")
    guard_py.write_text("def install_security_middleware(app):\n    app.add_middleware(LocalhostSecurityMiddleware)\n    app.add_middleware(CORSMiddleware)\n", encoding="utf-8")
    assert "legacy _same_site_request" in str(fc._check_f01_routes_auth(repo))
    main_py.write_text("x = 1\n", encoding="utf-8")
    assert "install_security_middleware" in str(fc._check_f01_routes_auth(repo))
    main_py.write_text("install_security_middleware(app)\n", encoding="utf-8")
    assert "after CORSMiddleware" in str(fc._check_f01_routes_auth(repo))
    guard_py.write_text("def install_security_middleware(app):\n    app.add_middleware(CORSMiddleware)\n    app.add_middleware(LocalhostSecurityMiddleware)\n", encoding="utf-8")
    assert "unexpectedly few" in str(fc._check_f01_routes_auth(repo))

    (repo / "backend" / "app" / "agent.py").write_text("import subprocess\n", encoding="utf-8")
    assert "subprocess" in str(fc._check_f03_no_banned_cli_or_env(repo))
    (repo / "backend" / "app" / "agent.py").write_text('X = "--yolo"\n', encoding="utf-8")
    assert "--yolo" in str(fc._check_f03_no_banned_cli_or_env(repo))

    (repo / "backend" / "app" / "updater.py").write_text("import httpx\nhttpx.get('x')\n", encoding="utf-8")
    assert "is_protected_path" in str(fc._check_f04_tcb_and_updater(repo))
    (repo / "backend" / "requirements.txt").write_text("anthropic==1.0\n", encoding="utf-8")
    assert "anthropic" in str(fc._check_f04_tcb_and_updater(repo))


def test_fitness_checks_in_process_f05_to_f09_failures(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    repo = tmp_path / "bad2"
    (repo / "backend" / "app" / "security").mkdir(parents=True)
    (repo / "backend" / "app" / "ai").mkdir(parents=True)
    (repo / "backend" / "app" / "pob_engine").mkdir(parents=True)
    (repo / "frontend" / "src").mkdir(parents=True)

    (repo / "frontend" / "src" / "a.ts").write_text("import 'next/font/google'\n", encoding="utf-8")
    assert "next/font/google" in (fc._check_f05_frontend_sse_and_fonts(repo) or "")

    (repo / "backend" / "app" / "pob_engine" / "capability_jail.lua").write_text('find("..", 1, true)\n', encoding="utf-8")
    (repo / "backend" / "app" / "pob_engine" / "worker.py").write_text("", encoding="utf-8")
    (repo / "backend" / "app" / "pob_engine" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "backend" / "app" / "security" / "pob_sandbox.py").write_text("", encoding="utf-8")
    assert "missing required hardening" in (fc._check_f06_pob_sandbox_and_jail(repo) or "")

    (repo / "backend" / "app" / "ai" / "a.py").write_text("import app.security.s\n", encoding="utf-8")
    (repo / "backend" / "app" / "security" / "s.py").write_text("import app.ai.a\n", encoding="utf-8")
    assert "circular import" in (fc._check_f09_acyclic_security_ai(repo) or "")


def _prepare_mutated_snapshot(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    rel_path: str,
    mutation: str | tuple[str, str],
    *,
    tamper_keys: tuple[str, ...],
) -> tuple[Path, Path]:
    ratchet_mod = load_script("check_diagnostic_ratchet")
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / rel_path
    content = target.read_text(encoding="utf-8")
    if isinstance(mutation, tuple):
        old_text, new_text = mutation
        assert old_text in content
        target.write_text(content.replace(old_text, new_text, 1), encoding="utf-8")
    else:
        target.write_text(content + mutation, encoding="utf-8")
    baseline_path = snap / "policy" / "diagnostic-baseline.json"
    baseline = ratchet_mod.parse_diagnostic_baseline(baseline_path.read_text(encoding="utf-8"))
    for key in tamper_keys:
        baseline["counts"][key] = 99
    baseline["totals"] = ratchet_mod._compute_totals(baseline["counts"])
    baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
    return snap, baseline_path


def test_f08_rejects_non_string_allowed_release_prefix(
    tmp_path: Path, load_script: Callable[[str], ModuleType]
) -> None:
    snap, _ = _prepare_mutated_snapshot(
        tmp_path,
        load_script,
        "installer/build_release.py",
        (
            "ALLOWED_RELEASE_PREFIXES: tuple[str, ...] = (",
            "ALLOWED_RELEASE_PREFIXES: tuple[object, ...] = (123, ",
        ),
        tamper_keys=(),
    )
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 1, out
    assert (
        "FAIL F08_release_exclusions: installer/build_release.py ALLOWED_RELEASE_PREFIXES entries must be strings"
        in out.splitlines()
    )


@pytest.mark.parametrize(
    "case",
    [
        ("backend/app/security/http_guard.py", "\n# noqa: BLE001\n", "escape|backend/app/security/http_guard.py|py_suppression"),
        ("backend/app/security/http_guard.py", "\n# ruff: noqa: S603\n", "escape|backend/app/security/http_guard.py|py_suppression"),
        ("backend/app/security/http_guard.py", "\n# flake8: noqa: S603\n", "escape|backend/app/security/http_guard.py|py_suppression"),
        ("backend/app/security/http_guard.py", "\n_x = 1  # type: ignore[assignment]\n", "escape|backend/app/security/http_guard.py|py_suppression"),
        ("backend/app/security/http_guard.py", "\n_x = 1  # pyright: ignore[reportReturnType]\n", "escape|backend/app/security/http_guard.py|py_suppression"),
        ("backend/app/security/http_guard.py", "\ndef _probe_any(x: Any) -> int:\n    return 1\n", "escape|backend/app/security/http_guard.py|py_any_or_cast"),
        ("backend/app/security/http_guard.py", "\nfrom typing import cast as c\n", "escape|backend/app/security/http_guard.py|py_any_or_cast"),
        ("backend/app/security/http_guard.py", "\nX = Any\n", "escape|backend/app/security/http_guard.py|py_any_or_cast"),
        ("installer/build_release.py", "\n# noqa: BLE001\n", "escape|installer/build_release.py|py_suppression"),
        ("scripts/fitness_checks.py", "\n# noqa: BLE001\n", "escape|scripts/fitness_checks.py|py_suppression"),
        ("backend/app/pob_engine/capability_jail.lua", "\n-- # noqa: F001\n", "escape|backend/app/pob_engine/capability_jail.lua|py_suppression"),
    ],
)
def test_f10_tcb_zero_debt_ignores_tampered_baseline(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    case: tuple[str, str, str],
) -> None:
    rel_path, snippet, tamper_key = case
    snap, _ = _prepare_mutated_snapshot(tmp_path, load_script, rel_path, snippet, tamper_keys=(tamper_key,))
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 1, out
    expected = f"FAIL F10_escape_ceilings: TCB zero-debt escape violated: {tamper_key} 1 > 0"
    assert expected in out.splitlines(), out


@pytest.mark.parametrize(
    "case",
    [
        ("os_posix_spawn", "import os\nos.posix_spawn('/bin/true', ['/bin/true'], {})\n", [(2, "os.posix_spawn")]),
        ("os_posix_spawnp", "import os\nos.posix_spawnp('true', ['true'], {})\n", [(2, "os.posix_spawnp")]),
        ("os_fork", "import os\nos.fork()\n", [(2, "os.fork")]),
        ("os_forkpty", "import os\nos.forkpty()\n", [(2, "os.forkpty")]),
        ("dotted_os_path_system", "import os.path\nos.system('true')\n", [(2, "os.system")]),
        ("importlib_subprocess", "import importlib\nimportlib.import_module('subprocess')\n", [(2, "dynamic_import:subprocess")]),
        ("importlib_alias_kw", "import importlib as imp\nimp.import_module(name='subprocess')\n", [(2, "dynamic_import:subprocess")]),
        ("from_importlib_subprocess", "from importlib import import_module\nimport_module('subprocess')\n", [(2, "dynamic_import:subprocess")]),
        ("from_importlib_star", "from importlib import *\nimport_module('subprocess')\n", [(2, "dynamic_import:subprocess")]),
        ("from_subprocess_star", "from subprocess import *\nrun(['true'])\n", [(2, "from_subprocess:run")]),
        ("from_os_star", "from os import *\nsystem('true')\n", [(2, "from_os:system")]),
        ("from_asyncio_star", "from asyncio import *\ncreate_subprocess_exec('true')\n", [(2, "from_asyncio:create_subprocess_exec")]),
        ("from_pty_star", "from pty import *\nspawn('/bin/sh')\n", [(2, "from_pty:spawn")]),
        ("from_asyncio_sub_attr", "from asyncio import subprocess as asp\ngetattr(asp, 'create_subprocess_exec')\n", [(2, "getattr:asyncio.subprocess.create_subprocess_exec")]),
        ("asyncio_sub_getattr", "import asyncio\ngetattr(asyncio.subprocess, 'create_subprocess_exec')\n", [(2, "getattr:asyncio.subprocess.create_subprocess_exec")]),
        ("dunder_import_subprocess", "__import__('subprocess')\n", [(1, "dynamic_import:subprocess")]),
        ("dunder_import_os", "__import__('os')\n", [(1, "dynamic_import:os")]),
        ("importlib_os", "import importlib\nimportlib.import_module('os')\n", [(2, "dynamic_import:os")]),
        ("dunder_import_asyncio", "__import__('asyncio')\n", [(1, "dynamic_import:asyncio")]),
        ("importlib_asyncio", "import importlib\nimportlib.import_module('asyncio')\n", [(2, "dynamic_import:asyncio")]),
        ("escaped_dunder_import_subprocess", r"__import__('\x73ubprocess')" + "\n", [(1, "dynamic_import:subprocess")]),
        ("alias_subprocess_run", "import subprocess\nf = subprocess.run\n", [(2, "subprocess.run")]),
        ("ann_assign_subprocess_run", "import subprocess\nf: object = subprocess.run\n", [(2, "subprocess.run")]),
        ("return_subprocess_run", "import subprocess\ndef g():\n    return subprocess.run\n", [(3, "subprocess.run")]),
        ("pass_subprocess_run_arg", "import subprocess\nfoo(subprocess.run)\n", [(2, "subprocess.run")]),
        ("pass_subprocess_run_kw", "import subprocess\nfoo(fn=subprocess.run)\n", [(2, "subprocess.run")]),
        ("asyncio_nested_sub", "import asyncio\nasync def g():\n    await asyncio.subprocess.create_subprocess_exec('true')\n", [(3, "asyncio.subprocess.create_subprocess_exec")]),
        ("asyncio_sub_alias", "import asyncio.subprocess as sp\nasync def g():\n    await sp.create_subprocess_exec('true')\n", [(3, "asyncio.subprocess.create_subprocess_exec")]),
        ("from_asyncio_sub", "from asyncio.subprocess import create_subprocess_exec\nasync def g():\n    await create_subprocess_exec('true')\n", [(3, "from_asyncio:create_subprocess_exec")]),
        ("pty_spawn", "import pty\npty.spawn('/bin/sh')\n", [(2, "pty.spawn")]),
        ("from_pty_spawn", "from pty import spawn\nspawn('/bin/sh')\n", [(2, "from_pty:spawn")]),
        ("getattr_subprocess_run", "import subprocess\ngetattr(subprocess, 'run')\n", [(2, "getattr:subprocess.run")]),
        ("getattr_subprocess_dyn", "import subprocess\nname = 'run'\ngetattr(subprocess, name)\n", [(3, "getattr:subprocess.<dynamic>")]),
        ("getattr_os_system", "import os\ngetattr(os, 'system')\n", [(2, "getattr:os.system")]),
        ("os_startfile", "import os\nos.startfile('calc.exe')\n", [(2, "os.startfile")]),
        ("os_getattribute_system", "import os\nos.__getattribute__('system')('true')\n", [(2, "getattr:os.system")]),
        ("posix_system", "import posix\nposix.system('true')\n", [(2, "os.system")]),
        ("nt_system", "import nt\nnt.system('true')\n", [(2, "os.system")]),
        ("from_posix_system", "from posix import system\nsystem('true')\n", [(2, "from_os:system")]),
        ("dunder_import_posix", "__import__('posix')\n", [(1, "dynamic_import:posix")]),
        ("dunder_import_nt", "__import__('nt')\n", [(1, "dynamic_import:nt")]),
        ("getattr_asyncio_exec", "import asyncio\ngetattr(asyncio, 'create_subprocess_exec')\n", [(2, "getattr:asyncio.create_subprocess_exec")]),
        ("getattr_asyncio_dyn", "import asyncio\nname = 'create_subprocess_exec'\ngetattr(asyncio, name)\n", [(3, "getattr:asyncio.<dynamic>")]),
        ("getattr_asyncio_concat", "import asyncio\ngetattr(asyncio, 'create_subprocess_' + 'exec')\n", [(2, "getattr:asyncio.<dynamic>")]),
        ("allow_popen_annotation", "import subprocess\nclass C:\n    p: subprocess.Popen[str] | None = None\n", []),
        ("allow_timeout_except", "import subprocess\ntry:\n    pass\nexcept subprocess.TimeoutExpired:\n    pass\n", []),
        ("allow_create_no_window", "import subprocess\nflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)\n", []),
        ("allow_os_statvfs_flag", "import os\ndef f(attr_name: str):\n    return getattr(os, attr_name, None)\n", []),
        ("prune_os_only_environ", "import os\nx = os.environ.get('PATH')\n", []),
        ("importlib_non_exec_mod", "import importlib\nimportlib.import_module('json')\n", []),
    ],
    ids=lambda c: c[0],
)
def test_f03_catches_expanded_exec_bypasses(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    case: tuple[str, str, list[tuple[int, str]]],
) -> None:
    case_id, code, expected_hits = case
    fitness_checks = load_script("fitness_checks")
    target = tmp_path / "sample.py"
    target.write_text(code, encoding="utf-8")
    hits = fitness_checks._count_exec_call_sites(target)
    assert hits == expected_hits, case_id


@pytest.mark.parametrize(
    "rel_path",
    [
        "backend/mcp_server.py",
        "backend/evals/run_eval.py",
        "backend/scripts/poe2_tool.py",
    ],
)
def test_f03_scans_release_scripts_and_mcp(
    tmp_path: Path, load_script: Callable[[str], ModuleType], rel_path: str
) -> None:
    snap = tmp_path / "snap"
    (snap / "backend" / "app").mkdir(parents=True)
    target = snap / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("import os.path\nos.system('true')\n", encoding="utf-8")
    fitness_checks = load_script("fitness_checks")
    err = fitness_checks._check_f03_no_banned_cli_or_env(snap)
    assert err == f"exec call-site ceiling exceeded in {rel_path}: 1 > 0 (2:os.system)"


def test_fitness_checks_extra_edge_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    import types

    fc = load_script("fitness_checks")
    stub_spec = types.SimpleNamespace(loader=types.SimpleNamespace(exec_module=lambda _m: None))
    monkeypatch.setitem(sys.modules, "_poa_escape_scan", types.SimpleNamespace(__file__="/nonexistent"))
    monkeypatch.setattr(fc.importlib.util, "spec_from_file_location", lambda *_a, **_k: stub_spec)
    monkeypatch.setattr(fc.importlib.util, "module_from_spec", lambda _s: types.SimpleNamespace())
    with pytest.raises(RuntimeError, match="Missing callable collect_escapes"):
        fc._load_collect_escapes()
    monkeypatch.undo()

    repo = tmp_path / "edge"
    (repo / "backend" / "app" / "security").mkdir(parents=True)
    (repo / "backend" / "app" / "ai").mkdir(parents=True)
    (repo / "backend" / "tests").mkdir(parents=True)
    (repo / "backend" / "app" / "agent.py").write_text("x.create_subprocess_exec()\n", encoding="utf-8")
    assert "create_subprocess_exec forbidden" in (fc._check_f03_no_banned_cli_or_env(repo) or "")
    (repo / "backend" / "app" / "agent.py").write_text("from subprocess import run\n", encoding="utf-8")
    assert "subprocess import forbidden" in (fc._check_f03_no_banned_cli_or_env(repo) or "")

    assert fc._validate_build_release_mod(types.SimpleNamespace()) is not None
    assert fc._validate_build_release_mod(types.SimpleNamespace(ALLOWED_RELEASE_PREFIXES=(), ALLOWED_RELEASE_EXACT=set())) is not None

    (repo / "backend" / "app" / "ai" / "m.py").write_text("def exported_only_in_test() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "backend" / "tests" / "test_use.py").write_text(
        "from app.ai.m import exported_only_in_test\nassert exported_only_in_test() == 1\n",
        encoding="utf-8",
    )
    assert "backend/app/ai/m.py::exported_only_in_test is unreferenced" in (fc._check_f12_no_unreferenced_ai_security_exports(repo) or "")


def _has_tool(name: str) -> bool:
    return (Path(sys.executable).parent / name).is_file() or shutil.which(name) is not None
_ZERO_DEBT_CASES: list[tuple[str, str, str, tuple[str, ...]]] = [
    ("inject_noqa", "backend/app/security/http_guard.py", "\n# noqa: BLE001\n", ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_suppression: 1 > 0",)),
    ("inject_ruff_noqa", "backend/app/security/http_guard.py", "\n# ruff: noqa: S603\n", ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_suppression: 1 > 0",)),
    ("inject_flake8_noqa", "backend/app/security/http_guard.py", "\n# flake8: noqa: S603\n", ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_suppression: 1 > 0",)),
    ("inject_type_ignore", "backend/app/security/http_guard.py", "\n_x = 1  # type: ignore[assignment]\n", ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_suppression: 1 > 0",)),
    ("inject_pyright_ignore", "backend/app/security/http_guard.py", "\n_x = 1  # pyright: ignore[reportReturnType]\n", ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_suppression: 1 > 0",)),
    ("inject_any_annotation", "backend/app/security/http_guard.py", "\ndef _probe_any(x: Any) -> int:\n    return 1\n", ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_any_or_cast: 1 > 0", "  TCB_ZERO_DEBT ruff|backend/app/security/http_guard.py|F821: 1 > 0")),
    ("inject_cast_as", "backend/app/security/http_guard.py", "\nfrom typing import cast as _c\n", ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_any_or_cast: 1 > 0",)),
    ("inject_eq_any", "backend/app/security/http_guard.py", "\n_X = Any\n", ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_any_or_cast: 1 > 0",)),
    ("inject_pyright_error", "backend/app/security/http_guard.py", "\ndef _probe_pyright(x: int) -> str:\n    return x\n", ("  TCB_ZERO_DEBT pyright|backend/app/security/http_guard.py|reportReturnType: 1 > 0", "  TCB_ZERO_DEBT pyright|backend/app/security/http_guard.py|reportUnusedFunction: 1 > 0")),
    ("inject_subprocess_s603", "backend/app/security/http_guard.py", "\nimport subprocess as _sp\ndef _probe_sp(cmd: list[str]) -> object:\n    return _sp.run(cmd, check=False)\n", ("  TCB_ZERO_DEBT ruff|backend/app/security/http_guard.py|S603: 1 > 0",)),
    ("inject_build_release_extra_s603", "installer/build_release.py", "\ndef _probe_br(cmd: list[str]) -> object:\n    return subprocess.run(cmd, check=False)\n", ("  TCB_ZERO_DEBT ruff|installer/build_release.py|S603: 5 > 4",)),
    ("inject_fitness_checks_debt", "scripts/fitness_checks.py", "\n# noqa: BLE001\n", ("  TCB_ZERO_DEBT escape|scripts/fitness_checks.py|py_suppression: 1 > 0",)),
    ("inject_pob_engine_extra_s603", "backend/app/pob_engine/__init__.py", "\ndef _probe_pe(cmd: list[str]) -> object:\n    return subprocess.run(cmd, check=False)\n", ("  TCB_ZERO_DEBT ruff|backend/app/pob_engine/__init__.py|S603: 2 > 1",)),
]
@pytest.fixture(scope="module")
def _shared_ratchet_snap(tmp_path_factory: pytest.TempPathFactory):
    snap = tmp_path_factory.mktemp("poa_ratchet_shared") / "snap"
    _copy_repo_light(snap)
    bp, rs = snap / "policy" / "diagnostic-baseline.json", REPO / "scripts" / "check_diagnostic_ratchet.py"
    p_args = [a for rel in sorted({c[1] for c in _ZERO_DEBT_CASES}) for a in ("--pyright-file", rel)]
    cmd = [sys.executable, str(rs), "--check", "--allow-missing-tsc", "--short-circuit-pyright", "--root", str(snap), "--baseline", str(bp), "--python", sys.executable, *p_args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0 and "PASS: 0 regressions" in proc.stdout, proc.stdout + proc.stderr
    return snap, bp
@pytest.mark.skipif(not (_has_tool("ruff") and _has_tool("pyright")), reason="ruff and pyright are required for zero-debt ratchet mutation checks")
@pytest.mark.parametrize("case", _ZERO_DEBT_CASES, ids=lambda c: c[0])
def test_zero_debt_ratchet_catches_all_tcb_mutations(_shared_ratchet_snap: tuple[Path, Path], load_script: Callable[[str], ModuleType], case: tuple[str, str, str, tuple[str, ...]]) -> None:
    import hashlib
    cid, rel, snip, exp_lines = case
    snap, bp = _shared_ratchet_snap
    rm, target = load_script("check_diagnostic_ratchet"), snap / rel
    orig_t, orig_b = target.read_bytes(), bp.read_bytes()
    orig_h = hashlib.sha256(orig_t).hexdigest()
    try:
        target.write_text(orig_t.decode("utf-8") + snip, encoding="utf-8")
        bl = rm.parse_diagnostic_baseline(orig_b.decode("utf-8"))
        bl["counts"].update({ln.split(": ", 1)[0].removeprefix("  TCB_ZERO_DEBT "): 99 for ln in exp_lines})
        bl["totals"] = rm._compute_totals(bl["counts"])
        bp.write_text(json.dumps(bl), encoding="utf-8")
        cmd = [sys.executable, str(REPO / "scripts" / "check_diagnostic_ratchet.py"), "--check", "--allow-missing-tsc", "--short-circuit-pyright", "--root", str(snap), "--baseline", str(bp), "--python", sys.executable, "--pyright-file", rel]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    finally:
        target.write_bytes(orig_t)
        bp.write_bytes(orig_b)
        assert hashlib.sha256(target.read_bytes()).hexdigest() == orig_h
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1 and all(exp in out.splitlines() for exp in exp_lines), f"{cid}:\n{out}"


@pytest.mark.parametrize(
    "rel_path, snippet, expected_substr",
    [
        (
            "installer/setup.sh",
            '\nREPO="ariftahab/path-of-assistant"\n',
            "installer/setup.sh references upstream 'ariftahab/path-of-assistant'",
        ),
        (
            "installer/setup.ps1",
            '\n$RepoUrl = "https://github.com/ariftahab/path-of-assistant/releases"\n',
            "installer/setup.ps1 references upstream 'ariftahab/path-of-assistant'",
        ),
        (
            "installer/setup.sh",
            '\ncp "${ROOT_DIR}/.quarantine/agent-configs/CLAUDE.md" /tmp/\n',
            "installer/setup.sh leaks quarantined/agent-config path",
        ),
        (
            "installer/setup.ps1",
            '\nCopy-Item (Join-Path $RootDir "AGENTS.md") $DataDir\n',
            "installer/setup.ps1 leaks quarantined/agent-config path",
        ),
    ],
)
def test_f08_rejects_upstream_slug_and_quarantined_paths_in_setup_scripts(
    tmp_path: Path,
    rel_path: str,
    snippet: str,
    expected_substr: str,
) -> None:
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / rel_path
    target.write_text(target.read_text(encoding="utf-8") + snippet, encoding="utf-8")
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 1, out
    assert "FAIL F08_release_exclusions" in out, out
    assert expected_substr in out, out


_PAST_WORKER_OP_LADDER = """
def _past_structured_op_call(op: str, req: dict[str, object]) -> str | None:
    if op == "equip":
        return "poa_equip"
    if op == "try_mods":
        return "poa_try_mods"
    if op == "damage_skill":
        return "poa_damage_skill"
    if op == "try_supports":
        return "poa_try_supports"
    if op == "support_conditions":
        return "poa_support_conditions"
    if op == "runes":
        return "poa_runes"
    if op == "trade_weights":
        return "poa_trade_weights"
    if op == "tree_path":
        return "poa_tree_path"
    if op == "tree_impact":
        return "poa_tree_impact"
    return None
"""

_PAST_DEEP_NESTED_SCAN = """
def _past_scan_scope(items: list[dict[str, str]], allowed: set[str], mapping: dict[str, str]) -> list[str]:
    found: list[str] = []
    for entry in items:
        if "name" in entry:
            raw = entry["name"]
            if raw in allowed:
                found.append(raw)
            else:
                target = mapping[raw] if raw in mapping else ""
                if target:
                    found.append(target)
    return found
"""

_PAST_WIDE_SIGNATURE = """
def _past_check_verify_step_metadata(
    step_dict: dict[str, object],
    job_coe: bool,
    job_if_false: bool,
    eff_shell: object,
    ctx: str,
) -> str | None:
    if job_coe or job_if_false:
        return ctx
    return str(eff_shell) if step_dict else None
"""

_LONG_BRANCHING_FUNC = (
    "\ndef _past_monolithic_updater(kind: str, payload: dict[str, int]) -> int:\n"
    "    total = 0\n"
    "    if kind == 'a':\n"
    "        total += 1\n"
    "    elif kind == 'b':\n"
    "        total += 2\n"
    + "".join(f"    total += payload.get('k{i}', {i})\n" for i in range(56))
    + "    return total\n"
)


@pytest.mark.parametrize(
    "case",
    [
        (
            "past_worker_if_ladder_ccn",
            "backend/app/pob_engine/worker.py",
            _PAST_WORKER_OP_LADDER,
            ("backend/app/pob_engine/worker.py", "_past_structured_op_call", "CCN 10 > ceiling 8", "dispatch"),
        ),
        (
            "enforced_tcb_ccn",
            "backend/app/security/http_guard.py",
            _PAST_WORKER_OP_LADDER,
            ("backend/app/security/http_guard.py", "_past_structured_op_call", "CCN 10 > ceiling 8"),
        ),
        (
            "past_deep_nesting_4",
            "backend/app/security/env_scrub.py",
            _PAST_DEEP_NESTED_SCAN,
            ("backend/app/security/env_scrub.py", "_past_scan_scope", "nesting depth 4 > ceiling 3", "early-return"),
        ),
        (
            "past_long_branching_updater",
            "backend/app/updater.py",
            _LONG_BRANCHING_FUNC,
            ("backend/app/updater.py", "_past_monolithic_updater", "code lines", "ceiling 59"),
        ),
    ],
    ids=lambda c: c[0],
)
def test_f13_catches_real_past_shape_and_signature_mistakes(
    tmp_path: Path,
    case: tuple[str, str, str, tuple[str, ...]],
) -> None:
    case_id, rel_path, snippet, expected_tokens = case
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / rel_path
    target.write_text(target.read_text(encoding="utf-8") + snippet, encoding="utf-8")
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 1, f"{case_id} should have failed F13:\n{out}"
    assert "FAIL F13_code_shape_and_signature_ceilings" in out, out
    for tok in expected_tokens:
        assert tok in out, f"{case_id}: missing {tok!r} in:\n{out}"


def test_f13_allows_keyword_only_and_wide_typed_signatures(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    repo = tmp_path / "clean_sig"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "sample.py").write_text(
        '"""Module docstring."""\n'
        "from typing import Optional\n\n"
        "class Box:\n"
        "    def __init__(self, a: int, b: str, c: bool, d: float, e: Optional[int], f: str | None) -> None:\n"
        '        """Typed constructors remain allowed."""\n'
        "        self.items = [x for x in (a,) if x]\n\n"
        "def clean_kwonly(step_dict: dict[str, object], eff_shell: object, ctx: str, *, job_coe: bool, job_if_false: bool) -> str:\n"
        "    try:\n"
        "        return ctx if (job_coe or job_if_false or step_dict or eff_shell) else ''\n"
        "    except ValueError:\n"
        "        return ''\n",
        encoding="utf-8",
    )
    assert fc._check_f13_code_shape_and_signature_ceilings(repo) is None
    (repo / "scripts" / "wide.py").write_text(_PAST_WIDE_SIGNATURE, encoding="utf-8")
    assert fc._check_f13_code_shape_and_signature_ceilings(repo) is None


def test_f03_regression_arg_annotation_nontop_and_continuations(
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    samples = (
        ('import subprocess\ndef f(x: subprocess.run(["id"])) -> None:\n    pass\n', "subprocess.run"),
        ('def f():\n    import posix\n    posix.system("id")\n', "os.system"),
        ('def f():\n    from posix import system\n    system("id")\n', "from_os:system"),
        ('def f():\n    import nt\n    nt.system("id")\n', "os.system"),
        ('if True: import subprocess\nsubprocess.run(["id"])\n', "subprocess.run"),
        ('def f():\n    import sys, \\\n        subprocess\n    subprocess.run(["id"])\n', "subprocess.run"),
        ('import sys, \\\n    os as o\no.system("id")\n', "os.system"),
        ('import os\nos\\\n.system("id")\n', "os.system"),
        ('import os\n(os # c\n.system("id"))\n', "os.system"),
        ('import os\ngetattr(os # c\n, "system")("id")\n', "getattr:os.system"),
        ('import asyncio\nasyncio\\\n.create_subprocess_exec("id")\n', "asyncio.create_subprocess_exec"),
    )
    for src, expected_kind in samples:
        hits = fc._count_exec_call_sites_text("sample.py", src)
        assert any(kind == expected_kind for _, kind in hits), f"missed {expected_kind!r} in:\n{src}\ngot {hits}"


def test_f10_regression_ts_casts_without_leading_space(
    load_script: Callable[[str], ModuleType],
) -> None:
    from collections import Counter

    es = load_script("_escape_scan")
    for snippet in (
        "const x = (foo)as any;\n",
        "const x = arr[0]as any;\n",
        "const x = foo\n\tas any;\n",
        "const x = foo\nas any;\n",
    ):
        counts: Counter[str] = Counter()
        es._scan_ts_text("frontend/src/sample.ts", snippet, counts)
        assert counts["escape|frontend/src/sample.ts|ts_unsafe_cast"] == 1, f"missed cast in {snippet!r}: {counts}"


def test_f13_regression_short_functions_and_multiline_ternary(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    samples = (
        ("short_ccn", "def bad(a, b):\n    return a or b or a or b or a or b or a or b or a\n", "CCN 9"),
        ("one_line_ccn", "def f():()or()or()or()or()or()or()or()or()\n", "CCN 9"),
        ("short_ternary", "def bad(a, b, c, d):\n    return 1 if a else 2 if b else 3 if c else 4 if d else 5\n", "nesting depth"),
        ("short_inline", "def bad(a, b, c, d):\n    if a:\n        if b:\n            if c:\n                if d: return 1\n", "nesting depth"),
        (
            "multiline_ternary",
            "def bad(a, b, c, d):\n    filler = 0\n    filler += 1\n    if a:\n        if b:\n            if c:\n                x = (\n                    1 if d else\n                    2\n                )\n                return x + filler\n    return filler\n",
            "nesting depth 4",
        ),
    )
    for name, src, token in samples:
        repo = tmp_path / name
        (repo / "scripts").mkdir(parents=True)
        (repo / "scripts" / "s.py").write_text(src, encoding="utf-8")
        err = fc._check_f13_code_shape_and_signature_ceilings(repo)
        assert err is not None and token in err, f"{name}: expected {token!r}, got {err!r}"


def test_f13_regression_conditional_defs_and_triple_quotes(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    samples = (
        ("if_true_def", "if True:\n    def bad(a, b):\n        return a or b or a or b or a or b or a or b or a\n", "CCN 9"),
        ("triple_quote_decoy", 'DOC = """\ndef fake():\n    pass\n"""\ndef bad(a, b):\n    return a or b or a or b or a or b or a or b or a\n', "CCN 9"),
    )
    for name, src, token in samples:
        repo = tmp_path / name
        (repo / "scripts").mkdir(parents=True)
        (repo / "scripts" / "s.py").write_text(src, encoding="utf-8")
        err = fc._check_f13_code_shape_and_signature_ceilings(repo)
        assert err is not None and token in err, f"{name}: got {err!r}"


def test_f03_regression_backslash_continued_imports(
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    samples = (
        ('def f():\n    from \\\n        subprocess import run\n    run(["id"])\n', "from_subprocess:run"),
        ('def f():\n    import\\\n subprocess\n    subprocess.run(["id"])\n', "subprocess.run"),
        ('if True:\\\nimport subprocess\nsubprocess.run(["id"])\n', "subprocess.run"),
        ('from \\\n    os import system\nsystem("id")\n', "from_os:system"),
        ('from os \\\n    import system\nsystem("id")\n', "from_os:system"),
        ('import\\\n os as o\no.system("id")\n', "os.system"),
    )
    for src, expected_kind in samples:
        hits = fc._count_exec_call_sites_text("sample.py", src)
        assert any(kind == expected_kind for _, kind in hits), f"missed {expected_kind!r} in:\n{src}\ngot {hits}"


def test_f13_regression_wide_typed_ok_and_backslash_nesting(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    ok_repo = tmp_path / "wide_ok"
    (ok_repo / "scripts").mkdir(parents=True)
    (ok_repo / "scripts" / "s.py").write_text(
        "def ok(a: int, b: int, c: int, d: int, e: int) -> int:\n    return a + b + c + d + e\n",
        encoding="utf-8",
    )
    assert fc._check_f13_code_shape_and_signature_ceilings(ok_repo) is None
    nest_repo = tmp_path / "bs_nest"
    (nest_repo / "scripts").mkdir(parents=True)
    (nest_repo / "scripts" / "s.py").write_text(
        "def bad(a, b, c, d):\n    if a:\n        if b:\n            if c:\n                \\\n    if d:\n                    return 1\n    return 0\n",
        encoding="utf-8",
    )
    nest_err = fc._check_f13_code_shape_and_signature_ceilings(nest_repo)
    assert nest_err is not None and "nesting depth 4" in nest_err, f"got {nest_err!r}"

