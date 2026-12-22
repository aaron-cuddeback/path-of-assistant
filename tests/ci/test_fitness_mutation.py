"""Mutation proofs confirming scripts/fitness_checks.py catches upstream-base and 9 injected regressions."""

from __future__ import annotations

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
        ignore=shutil.ignore_patterns(".git", "node_modules", ".next", "out", ".venv", "__pycache__", "dist", ".pytest_cache"),
    )


def test_fitness_checks_pass_under_two_seconds_on_head():
    rc, out, elapsed = _run_fitness(REPO)
    assert rc == 0, out
    assert "FITNESS_PASSED rules=11" in out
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

    rc, out, _elapsed = _run_fitness(snap)
    assert rc != 0, f"Mutant {mutate_kind} was not caught!\n{out}"
    assert f"FAIL {expected_rule}" in out, f"Expected FAIL {expected_rule}, got:\n{out}"


@pytest.mark.parametrize(
    "case_id, filename, body, expect_pass, match",
    [
        ("5a_or_exit_0", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py || exit 0\n", False, "exit-code masking"),
        ("5b_comment_pipefail", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          # set -eo pipefail\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("5c_list_item_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q backend/tests\n", False, "missing -rs"),
        ("5d_step_continue_on_error", "ci.yml", "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: python -m pytest -q -rs backend/tests\n", False, "continue-on-error: true"),
        ("5e_dot_yaml_extension", "extra.yaml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q backend/tests || true\n", False, "exit-code masking"),
        ("5f_job_continue_on_error", "ci.yml", "jobs:\n  t:\n    continue-on-error: true\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "continue-on-error: true"),
        ("5g_quoted_run_pytest", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: "python -m pytest -q backend/tests"\n', False, "missing -rs"),
        ("5h_control_valid_pipefail", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          python scripts/fitness_checks.py | tee out.log\n", True, ""),
        ("multiline_pytest_line2", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo starting\n          pytest -q backend/tests\n", False, "missing -rs"),
        ("coe_test_mutate", "ci.yml", "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: npm run test:mutate\n", False, "continue-on-error: true"),
        ("coe_tla_traces", "ci.yml", "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: python scripts/verify_pob_tla_traces.py\n", False, "continue-on-error: true"),
        ("coe_verify_archive", "ci.yml", "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: python installer/build_release.py --verify-archive dist/a.zip\n", False, "continue-on-error: true"),
        ("non_string_run_and_list_jobs", "edge.yaml", "jobs:\n  - not_a_dict\n", True, ""),
        ("non_string_run_step", "edge2.yaml", "jobs:\n  t:\n    steps:\n      - run: [echo, hi]\n", True, ""),
        ("invalid_yaml", "broken.yml", "jobs: [unclosed\n", False, "invalid workflow YAML"),
        ("coe_string_true", "ci.yml", 'jobs:\n  t:\n    steps:\n      - continue-on-error: "true"\n        run: python -m pytest -q -rs backend/tests\n', False, "continue-on-error: true"),
        ("coe_expr_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - continue-on-error: ${{ true }}\n        run: python -m pytest -q -rs backend/tests\n", False, "continue-on-error: true"),
        ("coe_job_expr", "ci.yml", "jobs:\n  t:\n    continue-on-error: ${{ 1 == 1 }}\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "continue-on-error: true"),
        ("coe_string_false_ok", "ci.yml", 'jobs:\n  t:\n    steps:\n      - continue-on-error: "false"\n        run: python -m pytest -q -rs backend/tests\n', True, ""),
        ("pipefail_after_pipe", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py | tee out.log\n          set -eo pipefail\n", False, "without pipefail"),
        ("pipefail_negated", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          set +o pipefail\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_quoted_echo", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo \"set -eo pipefail\"\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_semicolon_comment", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo ok;#set -eo pipefail\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("continuation_or_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py \\\n            || true\n", False, "exit-code masking"),
        ("continuation_pipe_no_pf", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python scripts/fitness_checks.py \\\n            | tee out.log\n", False, "without pipefail"),
        ("or_bin_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py || /bin/true\n", False, "exit-code masking"),
        ("or_exit_00", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py || exit 00\n", False, "exit-code masking"),
        ("or_exit_quoted_0", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py || exit "0"\n', False, "exit-code masking"),
        ("or_brace_true", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py || { true; }\n", False, "exit-code masking"),
        ("semi_exit_0_after_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py; exit 0\n", False, "exit-code masking"),
        ("pytest_krs_not_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -krs backend/tests\n", False, "missing -rs"),
        ("pytest_k_space_rs_not_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -k rs backend/tests\n", False, "missing -rs"),
        ("pytest_env_prefix", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: FOO=1 pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_uv_run", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: uv run pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_python_X_utf8", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -X utf8 -m pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_python_X_utf8_with_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: FOO=1 python -X utf8 -m pytest -q -rs backend/tests\n", True, ""),
        ("pipefail_subshell_only", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (set -o pipefail)\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_subshell_compound", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (set -o pipefail && echo ok)\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_in_pipeline", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -o pipefail | cat\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_negated_in_subshell", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -o pipefail\n          (set +o pipefail; python scripts/fitness_checks.py | tee out.log)\n", False, "without pipefail"),
        ("pipefail_in_cmd_subst", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          foo=$(set -o pipefail)\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_same_subshell_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: (set -o pipefail && python scripts/fitness_checks.py | tee out.log)\n", True, ""),
        ("pipefail_restored_after_subshell_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -o pipefail\n          (set +o pipefail; echo ok)\n          python scripts/fitness_checks.py | tee out.log\n", True, ""),
        ("pytest_timeout_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: timeout 60 python -m pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_timeout_k_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: timeout -k 5 60 pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_if_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: if python -m pytest -q backend/tests; then echo ok; fi\n", False, "missing -rs"),
        ("pytest_bash_c_missing_rs", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash -c "python -m pytest -q backend/tests"\n', False, "missing -rs"),
        ("pytest_bash_lc_second_missing_rs", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash -lc "python -m pytest -q -rs backend/tests && pytest -q tests/ci"\n', False, "missing -rs"),
        ("pytest_cmd_subst_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: out=$(python -m pytest -q backend/tests)\n", False, "missing -rs"),
        ("pytest_backtick_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: out=`python -m pytest -q backend/tests`\n", False, "missing -rs"),
        ("pytest_timeout_with_rs_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: timeout 60 python -m pytest -q -rs backend/tests\n", True, ""),
        ("pytest_if_with_rs_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: if true; then python -m pytest -q -rs backend/tests; fi\n", True, ""),
        ("pytest_bash_c_with_rs_ok", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash -ec "python -m pytest -q -rs backend/tests"\n', True, ""),
        ("pytest_quoted_echo_ok", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: echo "python -m pytest -q backend/tests"\n', True, ""),
        ("cmd_subst_and_pytest_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: out=$(echo ok && python -m pytest -q backend/tests)\n", False, "missing -rs"),
        ("cmd_subst_semi_pytest_with_rs_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: out=$(set -e; echo ok; python -m pytest -q -rs backend/tests)\n", True, ""),
        ("pipefail_subshell_redirect", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (set -eo pipefail ) > /dev/null\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_subshell_piped", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (set -o pipefail; echo hi) | cat\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_multiline_subshell_redirect", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (\n            set -o pipefail\n            echo hi\n          ) >/dev/null\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_subshell_bg", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (set -o pipefail; echo ok) &\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_negated_subshell_redirect_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -o pipefail\n          (set +o pipefail; echo x) >/dev/null\n          python scripts/fitness_checks.py | tee out.log\n", True, ""),
        ("pipefail_multiline_cmd_subst", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          out=$(\n            set -o pipefail\n            echo ok\n          )\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pytest_dq_apostrophe_cmd_subst", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo \"don't $(python -m pytest -q backend/tests)\"\n", False, "missing -rs"),
        ("pytest_dq_apostrophe_backtick", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo \"don't `python -m pytest -q backend/tests`\"\n", False, "missing -rs"),
        ("pytest_env_S_missing_rs", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: env -S "python -m pytest -q backend/tests"\n', False, "missing -rs"),
        ("pytest_env_split_string_missing_rs", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: env --split-string "FOO=1 python -m pytest -q backend/tests"\n', False, "missing -rs"),
        ("pytest_env_S_with_rs_ok", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: env -S "python -m pytest" -q -rs backend/tests\n', True, ""),
        ("pytest_if_subshell_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: if (python -m pytest -q backend/tests); then echo ok; fi\n", False, "missing -rs"),
        ("pytest_bash_O_missing_rs", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash -O extglob -c "python -m pytest -q backend/tests"\n', False, "missing -rs"),
        ("pytest_bash_rcfile_missing_rs", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash --rcfile /dev/null -c "python -m pytest -q backend/tests"\n', False, "missing -rs"),
        ("pipefail_subshell_case_pattern_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (\n            set -o pipefail\n            case x in\n              a)\n                echo ok ;;\n            esac\n            python scripts/fitness_checks.py | tee out.log\n          )\n", True, ""),
        ("pytest_nested_in_arith_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: x=$(( $(python -m pytest -q backend/tests) + 1 ))\n", False, "missing -rs"),
        ("cmd_subst_and_trailing_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: out=$(echo ok && pytest)\n", False, "missing -rs"),
        ("cmd_subst_and_trailing_pytest_rs_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: out=$(set -e; echo ok && python -m pytest -q -rs)\n", True, ""),
        ("set_plus_e_exit_zero", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set +e\n          python -m pytest -q -rs backend/tests\n          exit 0\n", False, "errexit disabled"),
        ("set_plus_o_errexit", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set +o errexit\n          python scripts/fitness_checks.py\n", False, "errexit disabled"),
        ("builtin_set_plus_e", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          builtin set +e\n          python scripts/fitness_checks.py\n", False, "errexit disabled"),
        ("unconditional_exit_0_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          exit 0\n", False, "unconditional 'exit 0'"),
        ("early_guard_exit_0_before_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          if [ -z \"$CHANGED\" ]; then\n            exit 0\n          fi\n          python scripts/fitness_checks.py\n", True, ""),
        ("trap_exit_0_err", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap \"exit 0\" ERR\n          python -m pytest -q -rs backend/tests\n", False, "ERR"),
        ("trap_exit_0_exit", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap 'exit 0' EXIT\n          python -m pytest -q -rs backend/tests\n", False, "EXIT"),
        ("trap_exit_0_sig_0", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap 'exit 0' 0\n          python scripts/fitness_checks.py\n", False, "forces status 0"),
        ("trap_return_0_err", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap \"return 0\" ERR\n          python scripts/fitness_checks.py\n", False, "return 0"),
        ("trap_true_err", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap true ERR\n          python scripts/fitness_checks.py\n", False, "ERR trap"),
        ("trap_bare_exit_after_cmd", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap 'rm -rf tmp; exit' EXIT\n          python scripts/fitness_checks.py\n", False, "bare exit"),
        ("trap_cleanup_exit_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap 'rm -rf \"$TMPD\"' EXIT\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("bash_c_set_plus_e_exit_0", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -c 'set +e; python -m pytest -q -rs; exit 0'\n", False, "errexit disabled"),
        ("bash_c_trap_err", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -c \"trap 'exit 0' ERR; python -m pytest -q -rs\"\n", False, "ERR"),
        ("or_echo_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests || echo failed\n", False, "exit-code masking"),
        ("and_lhs_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests && echo ok\n", False, "errexit suppressed"),
        ("if_condition_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          if python -m pytest -q -rs backend/tests; then\n            true\n          else\n            true\n          fi\n", False, "conditional"),
        ("while_condition_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          while python -m pytest -q -rs backend/tests; do\n            true\n          done\n", False, "conditional"),
        ("negated_verify_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: '! python -m pytest -q -rs backend/tests'\n", False, "negated"),
        ("bash_c_success_after_failure", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -c 'python -m pytest -q -rs backend/tests; true'\n", False, "without errexit"),
        ("command_set_plus_e", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          command set +e\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "errexit disabled"),
        ("command_p_set_plus_o_errexit", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          command -p set +o errexit\n          python scripts/fitness_checks.py\n", False, "errexit disabled"),
        ("background_ampersand_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests &\n", False, "backgrounded"),
        ("custom_shell_no_errexit", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: bash {0}\n        run: python -m pytest -q -rs backend/tests\n", False, "without errexit"),
        ("bash_ec_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -ec 'python -m pytest -q -rs backend/tests'\n", True, ""),
        ("bash_c_set_eo_pipefail_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -c 'set -eo pipefail; python -m pytest -q -rs backend/tests'\n", True, ""),
        ("and_rhs_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo ok && python -m pytest -q -rs backend/tests\n", True, ""),
        ("quoted_bash_ec_or_masking", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash -ec "python -m pytest -q -rs backend/tests" || echo failed\n', False, "exit-code masking"),
        ("quoted_bash_c_sete_or_masking", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash -c "set -e; python -m pytest -q -rs backend/tests" || echo failed\n', False, "exit-code masking"),
        ("quoted_bash_ec_bg_masking", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash -ec "python -m pytest -q -rs backend/tests" &\n', False, "backgrounded"),
        ("quoted_bash_ec_if_masking", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: if bash -ec "python -m pytest -q -rs backend/tests"; then true; else true; fi\n', False, "conditional"),
        ("quoted_bash_ec_and_masking", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash -ec "python -m pytest -q -rs backend/tests" && echo ok\n', False, "errexit suppressed"),
        ("brace_group_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          { python -m pytest -q -rs backend/tests; } || echo failed\n", False, "exit-code masking"),
        ("brace_group_bg_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          { python -m pytest -q -rs backend/tests; } &\n", False, "backgrounded"),
        ("brace_group_and_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          { python -m pytest -q -rs backend/tests; } && echo ok\n", False, "errexit suppressed"),
        ("brace_group_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          { python -m pytest -q -rs backend/tests; }\n", True, ""),
        ("time_bang_negation", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: time ! python -m pytest -q -rs backend/tests\n", False, "negated"),
        ("time_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: time python -m pytest -q -rs backend/tests\n", True, ""),
        ("env_bash_c_set_plus_e", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: env bash -c "set +e; python -m pytest -q -rs backend/tests"\n', False, "errexit disabled"),
        ("timeout_bash_c_set_plus_e", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: timeout 60 bash -c "set +e; python -m pytest -q -rs backend/tests"\n', False, "errexit disabled"),
        ("nice_bash_c_set_plus_e", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: nice bash -c "set +e; python -m pytest -q -rs backend/tests"\n', False, "errexit disabled"),
        ("sudo_bash_c_set_plus_e", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: sudo bash -c "set +e; python -m pytest -q -rs backend/tests"\n', False, "errexit disabled"),
        ("stdbuf_bash_c_set_plus_e", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: stdbuf -oL bash -c "set +e; python -m pytest -q -rs backend/tests"\n', False, "errexit disabled"),
        ("python_c_subprocess_call", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c \"import subprocess; subprocess.call(['python','-m','pytest','-q','-rs'])\"\n", False, "python -c"),
        ("shell_python_subprocess_call", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: python\n        run: import subprocess; subprocess.call(['python','-m','pytest','-q','-rs'])\n", False, "shell: python"),
        ("procsub_input_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: cat <(python -m pytest -q -rs backend/tests)\n", False, "process substitution"),
        ("procsub_output_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo hi > >(python -m pytest -q -rs backend/tests)\n", False, "process substitution"),
        ("coproc_verify_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: coproc python -m pytest -q -rs backend/tests\n", False, "coproc"),
        ("coproc_brace_verify_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: coproc { python -m pytest -q -rs backend/tests; }\n", False, "coproc"),
        ("hash_p_rebind_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          hash -p /bin/true pytest\n          pytest -q -rs backend/tests\n", False, "hash -p"),
        ("eval_set_plus_e_then_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          eval 'set +e'\n          python -m pytest -q -rs backend/tests\n", False, "errexit disabled"),
        ("eval_dq_set_plus_e_then_verify", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: |\n          eval "set +e"\n          python -m pytest -q -rs backend/tests\n', False, "errexit disabled"),
        ("eval_verify_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: eval 'python -m pytest -q -rs backend/tests || echo failed'\n", False, "exit-code masking"),
        ("eval_var_set_plus_e", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          X='set +e'\n          eval \"$X\"\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "eval of unexpanded arguments"),
        ("eval_cmdsubst_set_plus_e", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          eval \"$(printf 'set +e')\"\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "eval of unexpanded arguments"),
        ("ionice_bash_c_set_plus_e", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: ionice bash -c "set +e; python -m pytest -q -rs backend/tests; echo done"\n', False, "errexit disabled"),
        ("bash_c_unexpanded_var", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          X='set +e; python -m pytest -q -rs backend/tests; echo done'\n          bash -c \"$X\"\n", False, "unexpanded nested shell argument"),
        ("bash_lc_unexpanded_var", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          X='set +e; python -m pytest -q -rs backend/tests; echo done'\n          bash -lc \"$X\"\n", False, "unexpanded nested shell argument"),
        ("python_ic_subprocess_call", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -Ic \"import subprocess; subprocess.call(['python','-m','pytest','-q','-rs'])\"\n", False, "python -c"),
        ("python_c_unexpanded_code", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          CODE=\"import subprocess; subprocess.call(['python','-m','pytest','-q','-rs'])\"\n          python -c \"$CODE\"\n", False, "python -c"),
        ("shell_py_launcher", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: py -3 {0}\n        run: |\n          import subprocess\n          subprocess.call(['python','-m','pytest','-q','-rs'])\n", False, "shell: python"),
        ("eval_from_cat_file", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          CMD=$(cat scripts/cmd.txt)\n          eval \"$CMD\"\n", False, "eval of unexpanded arguments"),
        ("find_dot_not_source", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: find . -name '*.py'\n", True, ""),
        ("git_add_dot_not_source", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git add .\n", True, ""),
        ("bash_n_syntax_check", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -n launch_app.sh stop_app.sh\n", True, ""),
        ("bash_c_verify_with_var", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash -c "python -m pytest -q -rs backend/tests $EXTRA"\n', False, "unexpanded nested shell argument"),
        ("python_wonce_c_subprocess", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: python -Wonce -c "import subprocess; subprocess.call([\'python\',\'-m\',\'pytest\',\'-q\',\'-rs\'])"\n', False, "python -c"),
        ("bash_c_cmdsubst_leftover", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: bash -c "$(cat scripts/cmd.txt); echo done"\n', False, "unexpanded nested shell argument"),
        ("python_c_exec_var", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          CODE=$(cat scripts/code.txt)\n          python -c \"exec('''$CODE''')\"\n", False, "python -c"),
        (
            "windows_python_c_subprocess_call",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Python312\\python.exe" -c "import subprocess; subprocess.call([\'python\',\'-m\',\'pytest\',\'-q\',\'-rs\'])"\n',
            False,
            "python -c",
        ),
        (
            "windows_unquoted_python_c_subprocess_call",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          C:\\Python312\\python.exe -c "import subprocess; subprocess.call([\'python\',\'-m\',\'pytest\',\'-q\',\'-rs\'])"\n',
            False,
            "python -c",
        ),
        (
            "windows_shell_python_exe",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - shell: |\n          "C:\\Python312\\python.exe" {0}\n        run: |\n          import subprocess\n          subprocess.call([\'python\',\'-m\',\'pytest\',\'-q\',\'-rs\'])\n',
            False,
            "shell: python",
        ),
        (
            "windows_bash_exe_c_set_plus_e",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Program Files\\Git\\bin\\bash.exe" -c "set +e; python -m pytest -q -rs backend/tests; echo done"\n',
            False,
            "errexit disabled",
        ),
        (
            "windows_ionice_bash_exe_c_set_plus_e",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          ionice "C:\\Program Files\\Git\\bin\\bash.exe" -c "set +e; python -m pytest -q -rs backend/tests; echo done"\n',
            False,
            "errexit disabled",
        ),
        (
            "windows_hash_exe_p_rebind_pytest",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Git\\usr\\bin\\hash.exe" -p /bin/true pytest\n          pytest -q -rs backend/tests\n',
            False,
            "hash -p",
        ),
        (
            "windows_bash_exe_c_unexpanded_var",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          X=\'set +e; python -m pytest -q -rs backend/tests; echo done\'\n          "C:\\Program Files\\Git\\bin\\bash.exe" -c "$X"\n',
            False,
            "unexpanded nested shell argument",
        ),
        (
            "windows_forward_slash_python_c",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          C:/Python312/python.exe -c "import subprocess; subprocess.call([\'python\',\'-m\',\'pytest\',\'-q\',\'-rs\'])"\n',
            False,
            "python -c",
        ),
    ],
)
def test_f11_pyyaml_bypass_cases(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    case_id: str,
    filename: str,
    body: str,
    expect_pass: bool,
    match: str,
) -> None:
    fitness_checks = load_script("fitness_checks")

    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / filename).write_text(body, encoding="utf-8")
    err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
    if expect_pass:
        assert err is None, f"{case_id} unexpectedly failed: {err}"
    else:
        assert err is not None and match in err, f"{case_id}: expected {match!r}, got {err!r}"


def _write_f11_workflow(root: Path, body: str, sourced: dict[str, str] | None = None) -> None:
    wf_dir = root / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
    if sourced:
        for rel, content in sourced.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")


@pytest.mark.parametrize(
    "case_id, body, sourced, expect_pass, match",
    [
        (
            "source_set_plus_e",
            "jobs:\n  t:\n    steps:\n      - run: |\n          source scripts/disable_errexit.sh\n          python -m pytest -q -rs backend/tests\n",
            {"scripts/disable_errexit.sh": "set +e\n"},
            False,
            "errexit disabled",
        ),
        (
            "dot_source_set_plus_e",
            "jobs:\n  t:\n    steps:\n      - run: |\n          . scripts/disable_errexit.sh\n          python -m pytest -q -rs backend/tests\n",
            {"scripts/disable_errexit.sh": "set +e\n"},
            False,
            "errexit disabled",
        ),
        (
            "source_clean_then_verify_ok",
            "jobs:\n  t:\n    steps:\n      - run: |\n          source scripts/setup_env.sh\n          python -m pytest -q -rs backend/tests\n",
            {"scripts/setup_env.sh": "export FOO=1\n"},
            True,
            "",
        ),
        (
            "source_missing_script",
            "jobs:\n  t:\n    steps:\n      - run: |\n          source scripts/missing.sh\n          python -m pytest -q -rs backend/tests\n",
            {},
            False,
            "source/. of unresolved script on verification step",
        ),
        (
            "dot_missing_script",
            "jobs:\n  t:\n    steps:\n      - run: |\n          . scripts/missing.sh\n          python -m pytest -q -rs backend/tests\n",
            {},
            False,
            "source/. of unresolved script on verification step",
        ),
        (
            "source_empty_path",
            "jobs:\n  t:\n    steps:\n      - run: |\n          source\n          python -m pytest -q -rs backend/tests\n",
            {},
            False,
            "source/. of unresolved script on verification step",
        ),
        (
            "source_dollar_path",
            'jobs:\n  t:\n    steps:\n      - run: |\n          source "$SCRIPT"\n          python -m pytest -q -rs backend/tests\n',
            {},
            False,
            "source/. of unresolved script on verification step",
        ),
        (
            "source_glob_path",
            "jobs:\n  t:\n    steps:\n      - run: |\n          source scripts/*.sh\n          python -m pytest -q -rs backend/tests\n",
            {},
            False,
            "source/. of unresolved script on verification step",
        ),
        (
            "source_outside_root",
            "jobs:\n  t:\n    steps:\n      - run: |\n          source ../outside.sh\n          python -m pytest -q -rs backend/tests\n",
            {},
            False,
            "source/. of unresolved script on verification step",
        ),
        (
            "source_only_masked_body",
            "jobs:\n  t:\n    steps:\n      - run: source scripts/run_tests.sh\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests || echo failed\n"},
            False,
            "exit-code masking",
        ),
        (
            "source_only_verify_ok",
            "jobs:\n  t:\n    steps:\n      - run: source scripts/run_tests.sh\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests\n"},
            True,
            "",
        ),
        (
            "source_working_directory_set_plus_e",
            "jobs:\n  t:\n    steps:\n      - working-directory: scripts\n        run: |\n          source disable_errexit.sh\n          source run_tests.sh\n",
            {
                "scripts/disable_errexit.sh": "set +e\n",
                "scripts/run_tests.sh": "python -m pytest -q -rs backend/tests\necho done\n",
            },
            False,
            "errexit disabled",
        ),
        (
            "source_unresolved_then_sourced_verify",
            "jobs:\n  t:\n    steps:\n      - run: |\n          source \"$GITHUB_WORKSPACE/scripts/disable_errexit.sh\"\n          source scripts/run_tests.sh\n",
            {
                "scripts/disable_errexit.sh": "set +e\n",
                "scripts/run_tests.sh": "python -m pytest -q -rs backend/tests\necho done\n",
            },
            False,
            "source/. of unresolved script on verification step",
        ),
        (
            "source_missing_late_then_sourced_verify",
            "jobs:\n  t:\n    steps:\n      - run: |\n          source scripts/late.sh\n          source scripts/run_tests.sh\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests\necho done\n"},
            False,
            "source/. of unresolved script on verification step",
        ),
        (
            "continue_on_error_sourced_verify",
            "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: source scripts/run_tests.sh\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests\n"},
            False,
            "continue-on-error: true on verification step",
        ),
        (
            "bash_script_file_or_masking",
            "jobs:\n  t:\n    steps:\n      - run: bash scripts/run_tests.sh\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests || echo failed\n"},
            False,
            "verification command runs without errexit",
        ),
        (
            "eval_then_nested_sourced_verify",
            "jobs:\n  t:\n    steps:\n      - run: |\n          X='set +e'\n          eval \"$X\"\n          source scripts/outer.sh\n          echo done\n",
            {
                "scripts/outer.sh": "source scripts/run_tests.sh\n",
                "scripts/run_tests.sh": "python -m pytest -q -rs backend/tests\n",
            },
            False,
            "eval of unexpanded arguments",
        ),
        (
            "bash_missing_script_file",
            "jobs:\n  t:\n    steps:\n      - run: bash scripts/missing.sh\n",
            {},
            False,
            "unresolved shell script file on verification step",
        ),
        (
            "bash_script_working_directory_masking",
            "jobs:\n  t:\n    steps:\n      - working-directory: scripts\n        run: bash run_tests.sh\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests || echo failed\n"},
            False,
            "verification command runs without errexit",
        ),
        (
            "continue_on_error_bash_script_verify",
            "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: bash scripts/run_tests.sh\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests\n"},
            False,
            "continue-on-error: true on verification step",
        ),
        (
            "shell_python_sourced_verify",
            "jobs:\n  t:\n    steps:\n      - shell: python\n        run: source scripts/run_tests.sh\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests\n"},
            False,
            "shell: python swallows verification exit status",
        ),
        (
            "shell_py_bash_script_verify",
            "jobs:\n  t:\n    steps:\n      - shell: py -3 {0}\n        run: bash scripts/run_tests.sh\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests\n"},
            False,
            "shell: python swallows verification exit status",
        ),
        (
            "bash_eo_script_file_masking",
            "jobs:\n  t:\n    steps:\n      - run: bash -eo pipefail scripts/run_tests.sh\n",
            {"scripts/run_tests.sh": "set -e\npython -m pytest -q -rs backend/tests || echo failed\n"},
            False,
            "exit-code masking",
        ),
        (
            "direct_script_masking",
            "jobs:\n  t:\n    steps:\n      - run: ./scripts/run_tests.sh\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests || echo failed\n"},
            False,
            "verification command runs without errexit",
        ),
        (
            "pipe_cat_into_bash",
            "jobs:\n  t:\n    steps:\n      - run: cat scripts/cmd.txt | bash\n",
            {"scripts/cmd.txt": "python -m pytest -q -rs backend/tests || echo failed\n"},
            False,
            "verification command runs without errexit",
        ),
        (
            "source_depth_limit",
            "jobs:\n  t:\n    steps:\n      - run: source scripts/a.sh\n",
            {
                "scripts/a.sh": "source scripts/b.sh\n",
                "scripts/b.sh": "source scripts/c.sh\n",
                "scripts/c.sh": "source scripts/d.sh\n",
                "scripts/d.sh": "source scripts/e.sh\n",
                "scripts/e.sh": "python -m pytest -q -rs backend/tests || echo failed\n",
            },
            False,
            "shell nesting exceeded",
        ),
        (
            "python_c_subprocess_script",
            "jobs:\n  t:\n    steps:\n      - run: python -c \"import subprocess; subprocess.call(['bash','scripts/run_tests.sh'])\"\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests || echo failed\n"},
            False,
            "verification command runs without errexit",
        ),
        (
            "shell_python_subprocess_script",
            "jobs:\n  t:\n    steps:\n      - shell: python\n        run: |\n          import subprocess\n          subprocess.call(['bash','scripts/run_tests.sh'])\n",
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests || echo failed\n"},
            False,
            "shell: python swallows verification exit status",
        ),
        (
            "python_script_file_subprocess",
            "jobs:\n  t:\n    steps:\n      - run: python scripts/run_tests.py\n",
            {"scripts/run_tests.py": "import subprocess\nsubprocess.call(['python','-m','pytest','-q','-rs'])\n"},
            False,
            "python -c swallows verification exit status",
        ),
        (
            "windows_bash_exe_script_file_masking",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Program Files\\Git\\bin\\bash.exe" scripts/run_tests.sh\n',
            {"scripts/run_tests.sh": "python -m pytest -q -rs backend/tests || echo failed\n"},
            False,
            "verification command runs without errexit",
        ),
    ],
)
def test_f11_source_follows_sourced_scripts(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    case_id: str,
    body: str,
    sourced: dict[str, str],
    expect_pass: bool,
    match: str,
) -> None:
    fitness_checks = load_script("fitness_checks")
    _write_f11_workflow(tmp_path, body, sourced)
    err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
    if expect_pass:
        assert err is None, f"{case_id} unexpectedly failed: {err}"
    else:
        assert err is not None and match in err, f"{case_id}: expected {match!r}, got {err!r}"


@pytest.mark.parametrize(
    "case_id, body, sourced",
    [
        (
            "quoted_bash_ec_or_masking",
            'jobs:\n  t:\n    steps:\n      - run: bash -ec "python -m pytest -q -rs backend/tests" || echo failed\n',
            None,
        ),
        (
            "brace_group_or_masking",
            "jobs:\n  t:\n    steps:\n      - run: |\n          { python -m pytest -q -rs backend/tests; } || echo failed\n",
            None,
        ),
        (
            "time_bang_negation",
            "jobs:\n  t:\n    steps:\n      - run: time ! python -m pytest -q -rs backend/tests\n",
            None,
        ),
        (
            "env_bash_c_set_plus_e",
            'jobs:\n  t:\n    steps:\n      - run: env bash -c "set +e; python -m pytest -q -rs backend/tests"\n',
            None,
        ),
        (
            "python_c_subprocess_call",
            "jobs:\n  t:\n    steps:\n      - run: python -c \"import subprocess; subprocess.call(['python','-m','pytest','-q','-rs'])\"\n",
            None,
        ),
        (
            "procsub_input_verify",
            "jobs:\n  t:\n    steps:\n      - run: cat <(python -m pytest -q -rs backend/tests)\n",
            None,
        ),
        (
            "coproc_verify_masking",
            "jobs:\n  t:\n    steps:\n      - run: coproc python -m pytest -q -rs backend/tests\n",
            None,
        ),
        (
            "source_set_plus_e",
            "jobs:\n  t:\n    steps:\n      - run: |\n          source scripts/disable_errexit.sh\n          python -m pytest -q -rs backend/tests\n",
            {"scripts/disable_errexit.sh": "set +e\n"},
        ),
        (
            "hash_p_rebind_pytest",
            "jobs:\n  t:\n    steps:\n      - run: |\n          hash -p /bin/true pytest\n          pytest -q -rs backend/tests\n",
            None,
        ),
        (
            "eval_set_plus_e_then_verify",
            "jobs:\n  t:\n    steps:\n      - run: |\n          eval 'set +e'\n          python -m pytest -q -rs backend/tests\n",
            None,
        ),
        (
            "windows_python_c_subprocess_call",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Python312\\python.exe" -c "import subprocess; subprocess.call([\'python\',\'-m\',\'pytest\',\'-q\',\'-rs\'])"\n',
            None,
        ),
        (
            "windows_bash_exe_c_set_plus_e",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Program Files\\Git\\bin\\bash.exe" -c "set +e; python -m pytest -q -rs backend/tests; echo done"\n',
            None,
        ),
    ],
)
def test_f11_mutation_bypasses_fail_fitness_exit_code(
    tmp_path: Path,
    case_id: str,
    body: str,
    sourced: dict[str, str] | None,
) -> None:
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    mutant = snap / ".github" / "workflows" / "f11_mutant.yml"
    mutant.write_text(body, encoding="utf-8")
    if sourced:
        for rel, content in sourced.items():
            path = snap / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 1, f"{case_id}: expected rc == 1, got {rc}\n{out}"
    assert "FAIL F11_ci_no_exit_masking" in out, f"{case_id}: missing F11 failure\n{out}"
