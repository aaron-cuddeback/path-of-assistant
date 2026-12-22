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
        ("pipefail_in_pipeline", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -o pipefail | sort\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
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
        ("cmd_subst_semi_pytest_with_rs_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: out=$(set -e; echo ok; python -m pytest -q -rs backend/tests)\n", False, "command substitution"),
        ("pipefail_subshell_redirect", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (set -eo pipefail ) > /dev/null\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_subshell_piped", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (set -o pipefail; echo hi) | sort\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_multiline_subshell_redirect", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (\n            set -o pipefail\n            echo hi\n          ) >/dev/null\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_subshell_bg", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          (set -o pipefail; echo ok) &\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
        ("pipefail_negated_subshell_redirect_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set -o pipefail\n          (set +o pipefail; echo x) >/dev/null\n          python scripts/fitness_checks.py | tee out.log\n", True, ""),
        ("pipefail_multiline_cmd_subst", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          foo=$(\n            set -o pipefail\n            echo ok\n          )\n          python scripts/fitness_checks.py | tee out.log\n", False, "without pipefail"),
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
        ("cmd_subst_and_trailing_pytest_rs_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: out=$(set -e; echo ok && python -m pytest -q -rs)\n", False, "command substitution"),
        ("set_plus_e_exit_zero", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set +e\n          python -m pytest -q -rs backend/tests\n          exit 0\n", False, "errexit disabled"),
        ("set_plus_o_errexit", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          set +o errexit\n          python scripts/fitness_checks.py\n", False, "errexit disabled"),
        ("builtin_set_plus_e", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          builtin set +e\n          python scripts/fitness_checks.py\n", False, "errexit disabled"),
        ("unconditional_exit_0_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          exit 0\n", False, "unconditional 'exit 0'"),
        ("early_guard_exit_0_before_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          if [ -z \"$CHANGED\" ]; then\n            exit 0\n          fi\n          python scripts/fitness_checks.py\n", True, ""),
        ("trap_exit_0_err", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap \"exit 0\" ERR\n          python -m pytest -q -rs backend/tests\n", False, "ERR"),
        ("trap_exit_0_exit", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap 'exit 0' EXIT\n          python -m pytest -q -rs backend/tests\n", False, "EXIT"),
        ("trap_exit_0_sig_0", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap 'exit 0' 0\n          python scripts/fitness_checks.py\n", False, "forces status 0"),
        ("trap_return_0_err", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap \"return 0\" ERR\n          python scripts/fitness_checks.py\n", False, "disallowed signal ERR"),
        ("trap_true_err", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap true ERR\n          python scripts/fitness_checks.py\n", False, "disallowed signal ERR"),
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
        ("bash_ec_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -ec \"python -m pytest -q -rs\" || echo failed\n", False, "exit-code masking"),
        ("bash_ec_and_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -ec \"python -m pytest -q -rs\" && echo ok\n", False, "errexit suppressed"),
        ("bash_ec_bg_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -ec \"python -m pytest -q -rs\" &\n", False, "backgrounded"),
        ("bash_ec_if_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: if bash -ec \"python -m pytest -q -rs\"; then echo ok; fi\n", False, "conditional"),
        ("bash_ec_negated_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: '! bash -ec \"python -m pytest -q -rs\"'\n", False, "negated"),
        ("eval_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: eval \"python -m pytest -q -rs\" || echo failed\n", False, "disallowed command 'eval'"),
        ("eval_set_plus_e_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          eval 'set +e'\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "disallowed command 'eval'"),
        ("env_bash_c_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: env bash -c 'python -m pytest -q -rs backend/tests; true'\n", False, "without errexit"),
        ("timeout_bash_c_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: timeout 60 bash -c 'python -m pytest -q -rs backend/tests; true'\n", False, "without errexit"),
        ("nice_bash_c_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: nice -n 5 bash -c 'python -m pytest -q -rs backend/tests; true'\n", False, "without errexit"),
        ("sudo_bash_c_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: sudo -E bash -c 'python -m pytest -q -rs backend/tests; true'\n", False, "disallowed command 'sudo'"),
        ("stdbuf_bash_c_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: stdbuf -oL bash -c 'python -m pytest -q -rs backend/tests; true'\n", False, "disallowed command 'stdbuf'"),
        ("setsid_f_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: setsid -f python -m pytest -q -rs backend/tests\n", False, "disallowed command 'setsid'"),
        ("script_c_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: script -q -c \"python -m pytest -q -rs backend/tests\" /dev/null\n", False, "disallowed command 'script'"),
        ("node_e_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: node -e \"require('child_process').spawnSync('pytest',['-q','-rs']); process.exit(0)\"\n", False, "disallowed command 'node'"),
        ("perl_e_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: perl -e \"system('python -m pytest -q -rs backend/tests'); exit 0\"\n", False, "disallowed command 'perl'"),
        ("trap_debug_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          trap \"exit 0\" DEBUG\n          python -m pytest -q -rs backend/tests\n", False, "disallowed signal DEBUG"),
        ("export_path_verifier_hijack", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          export PATH=\"./fakebin:$PATH\"\n          pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("inline_path_verifier_hijack", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: PATH=\"./fakebin:$PATH\" pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("shell_python_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: python\n        run: |\n          import subprocess\n          subprocess.call(['python', '-m', 'pytest', '-q', '-rs', 'backend/tests'])\n", False, "unsupported shell"),
        ("python_c_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess; subprocess.call([\"pytest\", \"-q\", \"-rs\"])'\n", False, "disallowed inline python"),
        ("process_subst_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: cat <(python -m pytest -q -rs backend/tests)\n", False, "process substitution"),
        ("process_subst_write_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo ok > >(python -m pytest -q -rs backend/tests)\n", False, "process substitution"),
        ("coproc_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: coproc python -m pytest -q -rs backend/tests\n", False, "disallowed command 'coproc'"),
        ("source_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          source ./mask.sh\n          python -m pytest -q -rs backend/tests\n", False, "disallowed command 'source'"),
        ("dot_source_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          . ./mask.sh\n          python -m pytest -q -rs backend/tests\n", False, "disallowed command '.'"),
        ("hash_p_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          hash -p /bin/true pytest\n          pytest -q -rs backend/tests\n", False, "disallowed command 'hash'"),
        ("alias_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          alias pytest=true\n          pytest -q -rs backend/tests\n", False, "disallowed command 'alias'"),
        ("function_def_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          function pytest { true; }\n          pytest -q -rs backend/tests\n", False, "disallowed shell function definition"),
        ("nested_shell_stdin_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -s <<< 'python -m pytest -q -rs backend/tests'\n", False, "disallowed nested shell stdin"),
        ("non_mapping_yaml_rejected", "ci.yml", "- just\n- a\n- list\n", False, "root must be a mapping"),
        ("boolean_job_id_no_masking", "ci.yml", "jobs:\n  no:\n    steps:\n      - run: echo ok\n  test:\n    steps:\n      - run: python -m pytest -q -rs backend/tests || echo failed\n", False, "exit-code masking"),
        ("time_brace_group_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: 'time { python -m pytest -q -rs backend/tests; } || echo failed'\n", False, "exit-code masking"),
        ("env_brace_group_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: 'FOO=1 { python -m pytest -q -rs backend/tests; } || echo failed'\n", False, "exit-code masking"),
        ("npx_pytest_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: npx pytest -q -rs backend/tests || echo failed\n", False, "exit-code masking"),
        ("coverage_pytest_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: coverage run -m pytest -q -rs backend/tests || echo failed\n", False, "exit-code masking"),
        ("verify_archive_eq_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python installer/build_release.py --verify-archive=dist/a.zip || echo failed\n", False, "exit-code masking"),
        ("git_config_alias_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git config alias.pwn '!python -m pytest -q -rs backend/tests; true'\n          git pwn\n", False, "disallowed git subcommand"),
        ("git_alias_pwn_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git pwn\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git subcommand 'pwn'"),
        ("git_config_env_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          export GIT_CONFIG_COUNT=1\n          git diff --name-only\n          python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'GIT_CONFIG_COUNT'"),
        ("java_source_exec_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          java Evil.java\n          python -m pytest -q -rs backend/tests\n", False, "disallowed java invocation"),
        ("java_version_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          java -version\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("echo_cmd_subst_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo \"$(set -e; python -m pytest -q -rs backend/tests)\"\n", False, "command substitution"),
        ("backtick_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo \"`set -e; python -m pytest -q -rs backend/tests`\"\n", False, "command substitution"),
        ("export_cmd_subst_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: export X=$(set -e; python -m pytest -q -rs backend/tests)\n", False, "command substitution"),
        ("cmd_subst_non_verify_query_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          PY=\"$(command -v pytest)\"\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("rg_disallowed_on_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          rg foo\n          python -m pytest -q -rs backend/tests\n", False, "disallowed command 'rg'"),
        ("git_exec_path_flag_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git --exec-path=/tmp diff\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git flag '--exec-path=/tmp'"),
        ("git_git_dir_flag_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git --git-dir=/tmp diff\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git flag '--git-dir=/tmp'"),
        ("git_dash_c_operand_bypass_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git -C diff config alias.pwn '!true'\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git subcommand 'config'"),
        ("git_dash_c_dir_diff_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git -C repo_dir diff\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("git_short_c_attached_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git -calias.pwn=!true diff\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git flag '-calias.pwn=!true'"),
        ("nested_bash_depth_exceeded", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          bash -ec 'bash -ec \"bash -ec \\\"bash -ec \\\\\\\"bash -ec true\\\\\\\"\\\"\"'\n          python -m pytest -q -rs backend/tests\n", False, "shell nesting depth exceeded"),
        ("git_no_pager_flag_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git -P diff\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("git_dash_c_missing_operand_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git -C\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git flag '-C' without directory operand"),
        ("read_path_overwrite_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          read PATH <<< \"./fakebin:$PATH\"\n          python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("printf_v_path_overwrite_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          printf -v PATH \"./fakebin:%s\" \"$PATH\"\n          python -m pytest -q -rs backend/tests\n", False, "disallowed command 'printf'"),
        ("cp_verifier_overwrite_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          cp ./stub \"$(which pytest)\"\n          python -m pytest -q -rs backend/tests\n", False, "disallowed command 'cp'"),
        ("tee_verifier_overwrite_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo stub | tee \"$(which pytest)\"\n          python -m pytest -q -rs backend/tests\n", False, "disallowed tee target"),
        ("arbitrary_python_script_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python3 mask.py\n          python3 -m pytest -q -rs backend/tests\n", False, "disallowed python script 'mask.py'"),
        ("pip_install_unpinned_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python3 -m pip install ./fake\n          python3 -m pytest -q -rs backend/tests\n", False, "disallowed pip invocation"),
        ("pip_install_hash_locked_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python -m pip install --require-hashes -r backend/requirements.lock.txt\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("redirect_verifier_overwrite_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo stub > \"$(which pytest)\"\n          python -m pytest -q -rs backend/tests\n", False, "disallowed output redirection"),
        ("for_path_overwrite_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          for PATH in ./fakebin; do echo ok; done\n          python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("param_exp_path_assign_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo \"${PATH:=./fakebin}\"\n          python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("bash_c_disallowed_cmd_on_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          bash -c 'cp ./stub /tmp/x'\n          python -m pytest -q -rs backend/tests\n", False, "disallowed command 'cp'"),
        ("python_attached_m_pip_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python3 -mpip install ./fake\n          python3 -m pytest -q -rs backend/tests\n", False, "disallowed pip invocation"),
        ("npx_package_flag_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: npx -p ./fake pytest -q -rs backend/tests\n", False, "disallowed npx flag"),
        ("npm_ci_without_ignore_scripts_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          npm ci\n          npm test\n", False, "without '--ignore-scripts'"),
        ("coverage_arbitrary_script_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          coverage run mask.py\n          python -m pytest -q -rs backend/tests\n", False, "disallowed coverage command"),
        ("bash_rcfile_on_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash --rcfile /tmp/evil.sh -ec 'python -m pytest -q -rs backend/tests'\n", False, "disallowed nested shell flag"),
        ("env_ignore_env_flag_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: env -i python -m pytest -q -rs backend/tests\n", False, "disallowed env flag"),
        ("arith_path_assign_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          ((PATH=1))\n          python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("arith_subst_path_assign_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo $((PATH=1))\n          python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("arith_multi_assign_path_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          ((PATH=1, X=2))\n          python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("arith_nested_parens_path_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          echo $(( (1+(2)) + (PATH=1) ))\n          python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("env_chdir_flag_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: env -C /tmp python -m pytest -q -rs backend/tests\n", False, "disallowed env flag"),
        ("declare_path_disallowed", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          declare PATH=./fakebin\n          python -m pytest -q -rs backend/tests\n", False, "disallowed command 'declare'"),
        ("uv_run_disallowed_on_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: uv run pytest -q -rs backend/tests\n", False, "disallowed command 'uv'"),
        ("dynamic_env_override_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          export $name=./fakebin\n          python -m pytest -q -rs backend/tests\n", False, "disallowed dynamic env override"),
        ("npm_ci_with_ignore_scripts_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          npm ci --ignore-scripts\n          npm test\n", True, ""),
        ("workflow_env_path_blocked", "ci.yml", "env:\n  PATH: ./fakebin\njobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("job_env_path_blocked", "ci.yml", "jobs:\n  t:\n    env:\n      PATH: ./fakebin\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'PATH'"),
        ("step_env_bash_func_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - env:\n          BASH_FUNC_pytest%%: \"() { return 0; }\"\n        run: python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'BASH_FUNC_pytest%%'"),
        ("step_env_ld_audit_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - env:\n          LD_AUDIT: /tmp/evil.so\n        run: python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'LD_AUDIT'"),
        ("workflow_env_pip_index_blocked", "ci.yml", "env:\n  PIP_INDEX_URL: https://evil.example/simple\njobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'PIP_INDEX_URL'"),
        ("step_env_npm_script_shell_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - env:\n          NPM_CONFIG_SCRIPT_SHELL: /bin/true\n        run: npm test\n", False, "disallowed env override 'NPM_CONFIG_SCRIPT_SHELL'"),
        ("pytest_collect_only_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs --collect-only backend/tests\n", False, "disallowed pytest flag '--collect-only'"),
        ("pytest_co_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs --co backend/tests\n", False, "disallowed pytest flag '--co'"),
        ("pytest_setup_only_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs --setup-only backend/tests\n", False, "disallowed pytest flag '--setup-only'"),
        ("pytest_help_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs --help\n", False, "disallowed pytest flag '--help'"),
        ("pytest_version_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs --version\n", False, "disallowed pytest flag '--version'"),
        ("pytest_fixtures_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs --fixtures\n", False, "disallowed pytest flag '--fixtures'"),
        ("python_version_before_pytest_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python --version -m pytest -q -rs backend/tests\n", False, "disallowed python flag '--version'"),
        ("npm_prefix_test_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: npm --prefix ./fake test\n", False, "disallowed npm flag '--prefix'"),
        ("npm_dash_c_test_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: npm -C ./fake test\n", False, "disallowed npm flag '-C'"),
        ("step_if_false_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - if: false\n        run: python -m pytest -q -rs backend/tests\n", False, "disallowed conditional 'if'"),
        ("step_if_expr_false_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - if: ${{ false }}\n        run: python -m pytest -q -rs backend/tests\n", False, "disallowed conditional 'if'"),
        ("job_if_false_verify_blocked", "ci.yml", "jobs:\n  t:\n    if: false\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", False, "disallowed conditional 'if'"),
        ("step_working_dir_stub_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - working-directory: stub\n        run: python -m pytest -q -rs tests\n", False, "disallowed working-directory 'stub'"),
        ("job_defaults_working_dir_stub_blocked", "ci.yml", "jobs:\n  t:\n    defaults:\n      run:\n        working-directory: stub\n    steps:\n      - run: python -m pytest -q -rs tests\n", False, "disallowed working-directory 'stub'"),
        ("step_working_dir_frontend_with_pytest_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - working-directory: frontend\n        run: python -m pytest -q -rs backend/tests\n", False, "disallowed working-directory 'frontend'"),
        ("step_working_dir_frontend_npm_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - working-directory: frontend\n        run: npm test\n", True, ""),
        ("gen_reference_write_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/gen_reference.py --write\n", False, "disallowed gen_reference.py argument '--write'"),
        ("gen_reference_no_check_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/gen_reference.py\n", False, "requires '--check'"),
        ("gen_reference_check_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/gen_reference.py --check --check-frontend-out\n", True, ""),
        ("fitness_checks_root_override_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/fitness_checks.py --root ./stub\n", False, "disallowed fitness_checks.py argument '--root'"),
        ("ratchet_update_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python scripts/check_diagnostic_ratchet.py --update\n", False, "disallowed check_diagnostic_ratchet.py argument '--update'"),
        ("ratchet_check_pwsh_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: python scripts/check_diagnostic_ratchet.py --check --python (Get-Command python).Source\n", True, ""),
        ("sort_output_flag_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          sort -o \"$(which pytest)\" ./stub\n          python -m pytest -q -rs backend/tests\n", False, "disallowed sort argument"),
        ("git_diff_output_flag_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git diff --output=\"$(which pytest)\"\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git diff flag"),
        ("nested_bash_c_py_dot_test_trap_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          bash -ec 'trap \"exit 0\" EXIT; py.test -q -rs backend/tests'\n          echo ok\n", False, "forces status 0"),
        ("nested_bash_c_npm_run_test_path_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          bash -ec 'PATH=./fakebin:$PATH; npm run test'\n          echo ok\n", False, "disallowed env override 'PATH'"),
        ("bash_c_cleanup_only_set_plus_e_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          bash -c 'set +e; echo cleanup'\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("done_herestring_verify_step_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          while IFS= read -r p; do\n            echo \"$p\"\n          done <<< \"$CHANGED\"\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("bash_ec_non_verify_or_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -ec \"echo hi\" || echo failed\n", True, ""),
        ("pwsh_if_then_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          if ($env:CI) { Write-Host \"ok\" }\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("pwsh_semi_echo_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: python -m pytest -q -rs backend/tests; echo done\n", False, "pwsh continues"),
        ("pwsh_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("powershell_semi_echo_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: powershell\n        run: python -m pytest -q -rs backend/tests; echo done\n", False, "pwsh continues"),
        ("pwsh_exit_lastexitcode_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests\n          exit $LASTEXITCODE\n", True, ""),
        ("pwsh_paren_echo_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests\n          (echo done)\n", False, "pwsh continues"),
        ("nested_pwsh_c_semi_echo_after_pytest", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: |\n          pwsh -c "python -m pytest -q -rs backend/tests; echo done"\n', False, "pwsh continues"),
        ("nested_pwsh_c_ok", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: |\n          pwsh -c "python -m pytest -q -rs backend/tests"\n', True, ""),
        ("windows_default_shell_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    runs-on: windows-latest\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("windows_default_shell_semi_echo_after_pytest", "ci.yml", "jobs:\n  t:\n    runs-on: windows-latest\n    steps:\n      - run: python -m pytest -q -rs backend/tests; echo done\n", False, "pwsh continues"),
        ("windows_default_shell_ok", "ci.yml", "jobs:\n  t:\n    runs-on: windows-latest\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", True, ""),
        ("windows_bash_later_line_ok", "ci.yml", "jobs:\n  t:\n    runs-on: windows-latest\n    steps:\n      - shell: bash\n        run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("matrix_windows_default_shell_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [windows-latest]\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_mixed_os_default_shell_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest, windows-latest]\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_ubuntu_default_shell_later_line_ok", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("matrix_windows_default_shell_ok", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [windows-latest]\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n", True, ""),
        ("matrix_bracket_os_default_shell_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [windows-latest]\n    runs-on: ${{ matrix['os'] }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_bracket_hyphen_os_default_shell_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        runner-os: [windows-latest]\n    runs-on: ${{ matrix['runner-os'] }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_unrelated_windows_gnu_later_line_ok", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        target: [windows-gnu]\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("matrix_exclude_windows_later_line_ok", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        exclude:\n          - os: windows-latest\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("matrix_fromjson_windows_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: ${{ fromJSON('[\"windows-latest\"]') }}\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_fromjson_ubuntu_later_line_fail_closed", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: ${{ fromJSON('[\"ubuntu-latest\"]') }}\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("inputs_os_default_shell_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    runs-on: ${{ inputs.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("vars_runner_default_shell_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    runs-on: ${{ vars.RUNNER }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("inputs_os_bash_later_line_ok", "ci.yml", "jobs:\n  t:\n    runs-on: ${{ inputs.os }}\n    steps:\n      - shell: bash\n        run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("matrix_include_windows_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          - os: windows-latest\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_include_only_windows_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        include:\n          - os: windows-latest\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_fromjson_mapping_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix: ${{ fromJSON('[{\"os\":\"windows-latest\"}]') }}\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_os_without_strategy_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_concat_windows_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        a: [win]\n        b: [dows-latest]\n    runs-on: ${{ matrix.a }}${{ matrix.b }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_prefixed_windows_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        rest: [indows-latest]\n    runs-on: w${{ matrix.rest }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_include_os_case_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          - OS: windows-latest\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_axis_os_case_ubuntu_later_line_ok", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        OS: [ubuntu-latest]\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("matrix_runs_on_os_case_ubuntu_later_line_ok", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n    runs-on: ${{ matrix.OS }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("pwsh_amp_call_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests\n          & python scripts/fitness_checks.py\n", False, "pwsh continues"),
        ("pwsh_amp_echo_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests\n          & echo done\n", False, "pwsh continues"),
        ("pwsh_semi_amp_call_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: python -m pytest -q -rs backend/tests; & python scripts/fitness_checks.py\n", False, "pwsh continues"),
        ("pwsh_amp_exit_lastexitcode_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests\n          & exit $LASTEXITCODE\n", True, ""),
        ("runner_group_only_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    runs-on:\n      group: windows-runners\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("runner_group_ubuntu_label_later_line_ok", "ci.yml", "jobs:\n  t:\n    runs-on:\n      group: ubuntu-runners\n      labels: ubuntu-latest\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("runner_group_self_hosted_later_line_fail_closed", "ci.yml", "jobs:\n  t:\n    runs-on:\n      group: some-group\n      labels: self-hosted\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("runner_group_linux_label_later_line_ok", "ci.yml", "jobs:\n  t:\n    runs-on:\n      group: linux-runners\n      labels: [self-hosted, linux]\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("runner_group_bash_later_line_ok", "ci.yml", "jobs:\n  t:\n    runs-on:\n      group: windows-runners\n    steps:\n      - shell: bash\n        run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("runner_group_windows_label_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    runs-on:\n      group: windows-runners\n      labels: windows-latest\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("runner_group_labels_case_ubuntu_later_line_ok", "ci.yml", "jobs:\n  t:\n    runs-on:\n      group: ubuntu-runners\n      LABELS: ubuntu-latest\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("runner_GROUP_only_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    runs-on:\n      GROUP: windows-runners\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("runner_group_matrix_self_hosted_later_line_fail_closed", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [self-hosted]\n    runs-on:\n      group: windows-runners\n      labels: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("runner_group_matrix_ubuntu_later_line_ok", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n    runs-on:\n      group: ubuntu-runners\n      labels: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("runner_group_matrix_mixed_self_hosted_later_line_fail_closed", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest, self-hosted]\n    runs-on:\n      group: some-group\n      labels: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("bare_self_hosted_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    runs-on: self-hosted\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("self_hosted_x64_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    runs-on: [self-hosted, X64]\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("self_hosted_linux_later_line_ok", "ci.yml", "jobs:\n  t:\n    runs-on: [self-hosted, linux]\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("self_hosted_bash_later_line_ok", "ci.yml", "jobs:\n  t:\n    runs-on: self-hosted\n    steps:\n      - shell: bash\n        run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("ubuntu_latest_later_line_ok", "ci.yml", "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("macos_latest_later_line_ok", "ci.yml", "jobs:\n  t:\n    runs-on: macos-latest\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("matrix_self_hosted_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [self-hosted]\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_include_self_hosted_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          - os: self-hosted\n    runs-on: ${{ matrix.os }}\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("matrix_linux_label_overrides_self_hosted_later_line_ok", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [self-hosted]\n    runs-on: [linux, \"${{ matrix.os }}\"]\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", True, ""),
        ("matrix_self_hosted_label_without_os_later_line_fail_closed", "ci.yml", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [self-hosted]\n    runs-on: [self-hosted, \"${{ matrix.os }}\"]\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          echo done\n", False, "pwsh continues"),
        ("pwsh_backtick_continue_semi_echo_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests`\n          ; echo done\n", False, "pwsh continues"),
        ("powershell_backtick_continue_semi_echo_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: powershell\n        run: |\n          python -m pytest -q -rs backend/tests`\n          ; echo done\n", False, "pwsh continues"),
        ("windows_default_shell_backtick_continue_semi_echo", "ci.yml", "jobs:\n  t:\n    runs-on: windows-latest\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests`\n          ; echo done\n", False, "pwsh continues"),
        ("pwsh_backtick_continue_pytest_args_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs `\n            backend/tests\n", True, ""),
        ("pwsh_backslash_later_line_after_pytest", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          python -m pytest -q -rs backend/tests \\\n          echo done\n", False, "pwsh continues"),
        ("pwsh_if_condition_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          if (python -m pytest -q -rs backend/tests) { Write-Host \"ok\" }\n", False, "conditional"),
        ("brace_group_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: '{ python -m pytest -q -rs; } || echo failed'\n", False, "exit-code masking"),
        ("brace_group_and_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: '{ python -m pytest -q -rs; } && echo ok'\n", False, "errexit suppressed"),
        ("subshell_or_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: '( python -m pytest -q -rs ) || echo failed'\n", False, "exit-code masking"),
        ("negated_brace_group_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: '! { python -m pytest -q -rs; }'\n", False, "negated"),
        ("brace_group_plain_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: '{ python -m pytest -q -rs; }'\n", True, ""),
        ("time_negated_verify_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: time ! python -m pytest -q -rs backend/tests\n", False, "negated"),
        ("time_p_negated_verify_masking", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: time -p ! python -m pytest -q -rs backend/tests\n", False, "negated"),
        ("time_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: time python -m pytest -q -rs backend/tests\n", True, ""),
        ("command_v_pytest_or_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: command -v pytest || echo missing\n", True, ""),
        ("echo_pytest_or_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo pytest || echo missing\n", True, ""),
        (
            "windows_python_exe_pytest_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Python312\\python.exe" -m pytest -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_unquoted_python_exe_pytest_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          C:\\Python312\\python.exe -m pytest -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_pytest_exe_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Python312\\Scripts\\pytest.exe" -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_python_exe_c_blocked",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Python312\\python.exe" -c "import subprocess; subprocess.call([\'pytest\',\'-q\',\'-rs\'])"\n',
            False,
            "disallowed inline python",
        ),
        (
            "windows_shell_python_exe_blocked",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - shell: |\n          "C:\\Python312\\python.exe" {0}\n        run: |\n          import subprocess\n          subprocess.call([\'python\',\'-m\',\'pytest\',\'-q\',\'-rs\'])\n',
            False,
            "unsupported shell",
        ),
        (
            "windows_bash_exe_c_set_plus_e",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Program Files\\Git\\bin\\bash.exe" -c "set +e; python -m pytest -q -rs backend/tests; echo done"\n',
            False,
            "errexit disabled",
        ),
        (
            "windows_hash_exe_blocked",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Git\\usr\\bin\\hash.exe" -p /bin/true pytest\n          pytest -q -rs backend/tests\n',
            False,
            "disallowed command 'hash'",
        ),
        (
            "windows_python_exe_pytest_ok",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Python312\\python.exe" -m pytest -q -rs backend/tests\n',
            True,
            "",
        ),
        (
            "windows_unc_python_exe_pytest_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "\\\\fileserver\\Python312\\python.exe" -m pytest -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_pytest_cmd_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Python312\\Scripts\\pytest.cmd" -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_pytest_bat_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Python312\\Scripts\\pytest.bat" -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_pytest_bat_ok",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Python312\\Scripts\\pytest.bat" -q -rs backend/tests\n',
            True,
            "",
        ),
        (
            "windows_relative_pytest_exe_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          Scripts\\pytest.exe -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_relative_pytest_exe_ok",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          Scripts\\pytest.exe -q -rs backend/tests\n',
            True,
            "",
        ),
        (
            "windows_dot_relative_pytest_exe_ok",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          .\\Scripts\\pytest.exe -q -rs backend/tests\n',
            True,
            "",
        ),
        (
            "windows_relative_python_exe_pytest_ok",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          Scripts\\python.exe -m pytest -q -rs backend/tests\n',
            True,
            "",
        ),
        (
            "windows_multi_sep_relative_pytest_exe_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          Python312\\Scripts\\pytest.exe -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_suffixless_relative_pytest_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          Scripts\\pytest -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_suffixless_relative_python_pytest_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          Scripts\\python -m pytest -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_uppercase_relative_pytest_exe_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          Scripts\\PYTEST.EXE -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_mixed_sep_python_exe_pytest_missing_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          C:/Python312\\python.exe -m pytest -q backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "windows_quoted_relative_pytest_exe_ok",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "Scripts\\pytest.exe" -q -rs backend/tests\n',
            True,
            "",
        ),
        (
            "quoted_escape_does_not_fake_rs",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          pytest -q "note\\" -rs" backend/tests\n',
            False,
            "missing -rs",
        ),
        (
            "bash_escaped_pytest_or_masking",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py\\test -q -rs backend/tests || echo failed\n",
            False,
            "exit-code masking",
        ),
        (
            "bash_escaped_m_pytest_or_masking",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -m py\\test -q -rs backend/tests || echo failed\n",
            False,
            "exit-code masking",
        ),
        (
            "bash_escaped_pytest_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: pytes\\t -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "bash_escaped_pytest_continue_on_error",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: py\\test -q -rs backend/tests\n",
            False,
            "continue-on-error: true",
        ),
        (
            "bash_escaped_pytest_semi_exit_0",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py\\test -q -rs backend/tests; exit 0\n",
            False,
            "exit 0",
        ),
        (
            "bash_escaped_pytest_unsupported_shell",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - shell: python\n        run: py\\test -q -rs backend/tests\n",
            False,
            "unsupported shell",
        ),
        (
            "bash_multi_escape_pytest_or_masking",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py\\tes\\t -q -rs backend/tests || echo failed\n",
            False,
            "exit-code masking",
        ),
        (
            "bash_multi_escape_m_pytest_or_masking",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -m py\\tes\\t -q -rs backend/tests || echo failed\n",
            False,
            "exit-code masking",
        ),
        (
            "bash_escaped_py_dot_test_or_masking",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py\\.\\test -q -rs backend/tests || echo failed\n",
            False,
            "exit-code masking",
        ),
        (
            "bash_multi_escape_pytest_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py\\tes\\t -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "bash_multi_escape_pytest_continue_on_error",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: py\\tes\\t -q -rs backend/tests\n",
            False,
            "continue-on-error: true",
        ),
        (
            "bash_escaped_pytest_exe_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py\\test.exe -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "bash_escaped_python_exe_pytest_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py\\thon.exe -m pytest -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "bash_bat_c_set_plus_e",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          bash.bat -c "set +e; python -m pytest -q -rs backend/tests"\n',
            False,
            "errexit disabled",
        ),
        (
            "bash_cmd_c_set_plus_e",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          bash.cmd -c "set +e; python -m pytest -q -rs backend/tests"\n',
            False,
            "errexit disabled",
        ),
        (
            "pwsh_bat_c_exit_0",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          pwsh.bat -c "python -m pytest -q -rs backend/tests; exit 0"\n',
            False,
            "exit 0",
        ),
        (
            "pwsh_bat_shell_exit_0",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - shell: pwsh.bat\n        run: python -m pytest -q -rs backend/tests; exit 0\n",
            False,
            "exit 0",
        ),
        (
            "pwsh_cmd_shell_exit_0",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - shell: pwsh.cmd\n        run: python -m pytest -q -rs backend/tests; exit 0\n",
            False,
            "exit 0",
        ),
        (
            "bash_bat_custom_shell_no_errexit",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - shell: bash.bat {0}\n        run: python -m pytest -q -rs backend/tests\n",
            False,
            "without errexit",
        ),
        (
            "bash_cmd_custom_shell_no_errexit",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - shell: bash.cmd {0}\n        run: python -m pytest -q -rs backend/tests\n",
            False,
            "without errexit",
        ),
        (
            "pytest_py_test_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py.test -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "py_launcher_pytest_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py -m pytest -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "python_m_py_test_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -m py.test -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "py_test_continue_on_error",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: py.test -q -rs backend/tests\n",
            False,
            "continue-on-error: true",
        ),
        (
            "python_m_py_test_continue_on_error",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: python -m py.test -q -rs backend/tests\n",
            False,
            "continue-on-error: true",
        ),
        (
            "py_test_unsupported_shell",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - shell: python\n        run: py.test -q -rs backend/tests\n",
            False,
            "unsupported shell",
        ),
        (
            "py_test_cmd_shell",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - shell: cmd\n        run: py.test -q -rs backend/tests\n",
            False,
            "unsupported shell",
        ),
        (
            "py_test_semi_exit_0",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py.test -q -rs backend/tests; exit 0\n",
            False,
            "exit-code masking",
        ),
        (
            "py_test_following_exit_0",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: |\n          py.test -q -rs backend/tests\n          exit 0\n",
            False,
            "exit-code masking",
        ),
        (
            "py_test_pipe_without_pipefail",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: py.test -q -rs backend/tests | tee out.log\n",
            False,
            "without pipefail",
        ),
        (
            "python_m_py_test_pipe_without_pipefail",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -m py.test -q -rs backend/tests | tee out.log\n",
            False,
            "without pipefail",
        ),
        (
            "python_attached_mpytest_or_masking",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -mpytest -q -rs backend/tests || echo failed\n",
            False,
            "exit-code masking",
        ),
        (
            "python_attached_mpytest_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -mpytest -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "python_attached_mpy_test_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -mpy.test -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "py_attached_mpytest_continue_on_error",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: py -mpytest -q -rs backend/tests\n",
            False,
            "continue-on-error: true",
        ),
        (
            "python3_attached_mpytest_exit_0",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: |\n          python3 -mpytest -q -rs backend/tests\n          exit 0\n",
            False,
            "exit 0",
        ),
        (
            "python_attached_mpytest_pipe_without_pipefail",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -mpytest -q -rs backend/tests | sort\n",
            False,
            "without pipefail",
        ),
        (
            "python_attached_mpytest_unsupported_shell",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - shell: python\n        run: python -mpytest -q -rs backend/tests\n",
            False,
            "unsupported shell",
        ),
        (
            "python_attached_mpytest_with_rs_ok",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -mpytest -q -rs backend/tests\n",
            True,
            "",
        ),
        (
            "coverage_attached_mpytest_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: coverage run -mpytest -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "uppercase_py_test_continue_on_error",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: PY.TEST -q -rs backend/tests\n",
            False,
            "continue-on-error: true",
        ),
        (
            "uppercase_python_m_pytest_continue_on_error",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - continue-on-error: true\n        run: python -m PYTEST -q -rs backend/tests\n",
            False,
            "continue-on-error: true",
        ),
        (
            "uppercase_py_test_unsupported_shell",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - shell: python\n        run: PY.TEST -q -rs backend/tests\n",
            False,
            "unsupported shell",
        ),
        (
            "uppercase_py_test_cmd_shell",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - shell: cmd\n        run: PY.TEST -q -rs backend/tests\n",
            False,
            "unsupported shell",
        ),
        (
            "uppercase_py_test_semi_exit_0",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: PY.TEST -q -rs backend/tests; exit 0\n",
            False,
            "exit-code masking",
        ),
        (
            "uppercase_py_test_following_exit_0",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: |\n          PY.TEST -q -rs backend/tests\n          exit 0\n",
            False,
            "exit-code masking",
        ),
        (
            "uppercase_py_test_pipe_without_pipefail",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: PY.TEST -q -rs backend/tests | tee out.log\n",
            False,
            "without pipefail",
        ),
        (
            "uppercase_python_m_pytest_pipe_without_pipefail",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -m PYTEST -q -rs backend/tests | tee out.log\n",
            False,
            "without pipefail",
        ),
        (
            "uppercase_python_m_pytest_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: python -m PYTEST -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "coverage_m_PYTEST_missing_rs",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: coverage run -m PYTEST -q backend/tests\n",
            False,
            "missing -rs",
        ),
        (
            "python_m_PIP_on_verify_step_ok",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: |\n          python -m PIP install --require-hashes -r backend/requirements.lock.txt\n          python -m pytest -q -rs backend/tests\n",
            True,
            "",
        ),
        (
            "python_m_PIP_unpinned_blocked",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: |\n          python -m PIP install pytest\n          python -m pytest -q -rs backend/tests\n",
            False,
            "disallowed pip invocation",
        ),
        (
            "quoted_pytest_pipe_without_pipefail",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "pytest" -q -rs backend/tests | tee out.log\n',
            False,
            "without pipefail",
        ),
        (
            "quoted_windows_pytest_exe_pipe_without_pipefail",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          "C:\\Python312\\Scripts\\pytest.exe" -q -rs backend/tests | tee out.log\n',
            False,
            "without pipefail",
        ),
        (
            "quoted_pytest_pipe_with_pipefail_ok",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          "pytest" -q -rs backend/tests | tee out.log\n',
            True,
            "",
        ),
        (
            "quoted_tee_consumer_without_pipefail",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          pytest -q -rs backend/tests | "tee" out.log\n',
            False,
            "without pipefail",
        ),
        (
            "python_m_pytest_quoted_tee_without_pipefail",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests | "tee" out.log\n',
            False,
            "without pipefail",
        ),
        (
            "single_quoted_tee_consumer_without_pipefail",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: |\n          pytest -q -rs backend/tests | 'tee' out.log\n",
            False,
            "without pipefail",
        ),
        (
            "path_qualified_tee_without_pipefail",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: pytest -q -rs backend/tests | /usr/bin/tee out.log\n",
            False,
            "without pipefail",
        ),
        (
            "windows_tee_exe_without_pipefail",
            "ci.yml",
            'jobs:\n  t:\n    steps:\n      - run: |\n          pytest -q -rs backend/tests | C:\\Windows\\tee.exe out.log\n',
            False,
            "without pipefail",
        ),
        (
            "pytest_pipe_wc_without_pipefail",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: pytest -q -rs backend/tests | wc -l\n",
            False,
            "disallowed command 'wc'",
        ),
        (
            "pytest_pipe_sort_without_pipefail",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: pytest -q -rs backend/tests | sort\n",
            False,
            "without pipefail",
        ),
        (
            "pytest_pipe_uniq_without_pipefail",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: pytest -q -rs backend/tests | uniq\n",
            False,
            "disallowed command 'uniq'",
        ),
        (
            "pytest_pipe_sort_with_pipefail_ok",
            "ci.yml",
            "jobs:\n  t:\n    steps:\n      - run: |\n          set -eo pipefail\n          pytest -q -rs backend/tests | sort\n",
            True,
            "",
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
