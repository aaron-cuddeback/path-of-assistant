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
        ("git_config_alias_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git config alias.pwn '!python -m pytest -q -rs backend/tests; true'\n          git pwn\n", False, "disallowed git alias configuration"),
        ("git_alias_pwn_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git pwn\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git subcommand 'pwn'"),
        ("git_config_env_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          export GIT_CONFIG_COUNT=1\n          git diff --name-only\n          python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'GIT_CONFIG_COUNT'"),
        ("git_config_parameters_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          export GIT_CONFIG_PARAMETERS=\"'alias.pwn=!python -m pytest -q -rs backend/tests; true'\"\n          git pwn\n", False, "disallowed env override 'GIT_CONFIG_PARAMETERS'"),
        ("git_config_key_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          export GIT_CONFIG_KEY_0=alias.pwn\n          python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'GIT_CONFIG_KEY_0'"),
        ("git_config_yaml_env_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - env:\n          GIT_CONFIG_COUNT: '1'\n        run: python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'GIT_CONFIG_COUNT'"),
        ("git_config_yaml_env_yes_key_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - env:\n          yes: '1'\n          GIT_CONFIG_COUNT: '1'\n        run: python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'GIT_CONFIG_COUNT'"),
        ("git_config_yaml_env_numeric_key_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - env:\n          1: '1'\n          GIT_CONFIG_COUNT: '1'\n        run: python -m pytest -q -rs backend/tests\n", False, "disallowed env override 'GIT_CONFIG_COUNT'"),
        ("git_config_subst_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          x=$(git config user.name bot)\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git subcommand 'config'"),
        ("git_diff_ls_files_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git diff --name-only\n          git ls-files --others --exclude-standard\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("git_pwn_yaml_env_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - env:\n          GIT_CONFIG_COUNT: '1'\n          GIT_CONFIG_KEY_0: alias.pwn\n          GIT_CONFIG_VALUE_0: '!python -m pytest -q -rs backend/tests; true'\n        run: git pwn\n", False, "disallowed env override 'GIT_CONFIG_COUNT'"),
        ("git_pwn_alias_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git pwn\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_redir_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: \">/dev/null git pwn\"\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_xargs_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo | xargs git pwn\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_find_exec_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: find . -maxdepth 0 -exec git pwn \\;\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_python_c_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess,sys; sys.exit(subprocess.call([\"git\",\"pwn\"]))'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_coproc_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: coproc git pwn\n", False, "disallowed git subcommand 'pwn'"),
        ("git_xargs_status_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo | xargs git status\n", True, ""),
        ("git_python_c_status_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess; subprocess.call([\"git\",\"status\"])'\n", True, ""),
        ("git_pwn_xargs_i_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo | xargs -i git pwn\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_xargs_e_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo | xargs -e git pwn\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_redir_bash_c_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: \">/dev/null bash -c 'git pwn'\"\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_setsid_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: setsid git pwn\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_xargs_bash_c_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo | xargs bash -c 'git pwn'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_perl_e_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: perl -e 'system(\"git pwn\")'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_cmd_c_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: cmd /c git pwn\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_python_tuple_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess,sys; sys.exit(subprocess.call((\"git\",\"pwn\")))'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_python_path_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess,sys; sys.exit(subprocess.call([\"/usr/bin/git\",\"pwn\"]))'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_nested_subst_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo $(echo $(echo $(echo $(echo $(git pwn)))))\n", False, "disallowed git subcommand 'pwn'"),
        ("git_config_alias_only_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config alias.pwn '!true'\n", False, "disallowed git alias configuration"),
        ("git_config_file_alias_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config --file .git/config alias.pwn '!true'\n", False, "disallowed git alias configuration"),
        ("git_config_f_alias_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config -f .git/config alias.pwn '!true'\n", False, "disallowed git alias configuration"),
        ("git_config_blob_alias_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config --blob HEAD:.gitconfig alias.pwn '!true'\n", False, "disallowed git alias configuration"),
        ("git_config_include_path_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config include.path /tmp/alias.cfg\n", False, "disallowed git alias configuration"),
        ("git_config_file_write_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: printf '[alias]\\n\\tpwn = !true\\n' >> .git/config\n", False, "disallowed git config file write"),
        ("git_config_tee_write_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: printf '[alias]\\n\\tpwn = !true\\n' | tee -a .gitconfig\n", False, "disallowed git config file write"),
        ("git_config_export_nonverify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          export GIT_CONFIG_COUNT=1\n          export GIT_CONFIG_KEY_0=alias.pwn\n          export GIT_CONFIG_VALUE_0='!true'\n          trap 'git pwn' EXIT\n", False, "disallowed env override 'GIT_CONFIG_COUNT'"),
        ("git_config_inline_assign_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: GIT_CONFIG_COUNT=1 git status\n", False, "disallowed env override 'GIT_CONFIG_COUNT'"),
        ("git_config_pwsh_env_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: $env:GIT_CONFIG_COUNT = '1'\n", False, "disallowed env override 'GIT_CONFIG_COUNT'"),
        ("git_pwn_pipe_sh_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo git pwn | sh\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_bash_s_herestring_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash -s <<< 'git pwn'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_trap_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: trap 'git pwn' EXIT\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_python_bytes_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess,sys; sys.exit(subprocess.call([b\"git\", b\"pwn\"]))'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_cmd_c_quoted_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: cmd /c \"git pwn\"\n", False, "disallowed git subcommand 'pwn'"),
        ("git_config_set_alias_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config set alias.pwn '!true'\n", False, "disallowed git alias configuration"),
        ("git_dd_config_alias_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git -- config alias.pwn '!true'\n", False, "disallowed git alias configuration"),
        ("git_pwn_setsid_ctty_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: setsid --ctty git pwn\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_setsid_cmd_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: setsid cmd /c git pwn\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_awk_v_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: awk -v x=1 'BEGIN{system(\"git pwn\")}'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_perl_attached_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: perl -e'system(\"git pwn\")'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_node_eval_eq_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: node --eval='require(\"child_process\").spawnSync(\"git\",[\"pwn\"])'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_pwsh_com_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pwsh -Com 'git pwn'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_windows_path_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess; subprocess.call([\"C:\\\\Program Files\\\\Git\\\\cmd\\\\git.exe\", \"pwn\"])'\n", False, "disallowed git subcommand 'pwn'"),
        ("python_paren_git_string_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'print((\"git\"))'\n", True, ""),
        ("git_config_set_user_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config set user.name bot\n", True, ""),
        ("git_config_file_user_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config --file .git/config user.name bot\n", True, ""),
        ("git_config_get_flag_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config --get user.name\n", True, ""),
        ("git_config_get_subcommand_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config get user.name\n", True, ""),
        ("git_helper_unresolved_var_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash \"$SCRIPT\"\n", False, "disallowed helper script path"),
        ("git_helper_glob_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash *.sh\n", False, "disallowed helper script path"),
        ("git_helper_outside_repo_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash ../outside.sh\n", False, "disallowed helper script outside repository"),
        ("git_helper_absolute_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: bash /tmp/f11_outside.sh\n", False, "disallowed helper script outside repository"),
        ("git_config_expanded_var_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          k=alias.pwn\n          git config \"$k\" '!true'\n", False, "disallowed git alias configuration"),
        ("git_config_expanded_subst_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config $(printf alias.pwn) '!true'\n", False, "disallowed git alias configuration"),
        ("git_config_diff_external_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: git config diff.external ./mask-diff.sh\n", False, "disallowed git alias configuration"),
        ("git_xdg_config_write_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          cat <<'EOF' >> \"$HOME/.config/git/config\"\n          [alias]\n          \tpwn = !true\n          EOF\n", False, "disallowed git config file write"),
        ("git_pwn_python_concat_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess,sys; sys.exit(subprocess.call([\"g\"+\"it\",\"pwn\"]))'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_flock_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: flock /tmp/f11-lock git pwn\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_flock_c_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: flock /tmp/f11-lock -c 'git pwn'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_flock_command_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: flock /tmp/f11-lock --command 'git pwn'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_flock_command_eq_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: flock /tmp/f11-lock --command='git pwn'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_pwsh_encoded_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pwsh -EncodedCommand ZwBpAHQAIABwAHcAbgA=\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_pwsh_enc_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pwsh -enc ZwBpAHQAIABwAHcAbgA=\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_setsid_env_pwsh_encoded_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: setsid env pwsh -EncodedCommand ZwBpAHQAIABwAHcAbgA=\n", False, "disallowed git subcommand 'pwn'"),
        ("git_setsid_env_config_write_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: setsid env bash -c 'printf \"[alias]\\n\\tpwn = !true\\n\" >> .git/config'\n", False, "disallowed git config file write"),
        ("git_printf_setsid_env_bash_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: printf 'git pwn\\n' | setsid env bash\n", False, "disallowed git subcommand 'pwn'"),
        ("git_yes_bash_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: yes 'git pwn' | bash\n", False, "disallowed git subcommand 'pwn'"),
        ("git_printf_bash_s_operand_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: printf 'git pwn\\n' | bash -s -- name\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_perl_mencode_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: perl -MEncode -e 'system(\"git pwn\")'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_perl_0e_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: perl -0e 'system(\"git pwn\")'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_perl_0we_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: perl -0we 'system(\"git pwn\")'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_perl_l0e_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: perl -l0e 'system(\"git pwn\")'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_ruby_rset_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: ruby -rset -e 'system(\"git pwn\")'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_node_pe_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: node -pe 'require(\"child_process\").spawnSync(\"git\",[\"pwn\"])'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_python_hooks_path_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess; subprocess.call([\"git\",\"config\",\"core.hooksPath\",\"/tmp/hooks\"])'\n", False, "disallowed git alias configuration"),
        ("git_python_pager_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess; subprocess.call([\"git\",\"config\",\"core.pager\",\"true\"])'\n", False, "disallowed git alias configuration"),
        ("git_python_user_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: python -c 'import subprocess; subprocess.call([\"git\",\"config\",\"user.name\",\"bot\"])'\n", True, ""),
        ("git_xargs_setsid_flock_config_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: printf 'alias.pwn !true\\n' | setsid flock /tmp/l xargs git config\n", False, "disallowed git alias configuration"),
        ("git_xargs_setsid_env_config_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: printf 'alias.pwn !true\\n' | setsid env xargs git config\n", False, "disallowed git alias configuration"),
        ("git_pwn_perl_we_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: perl -we 'system(\"git pwn\")'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_ruby_we_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: ruby -we 'system(\"git pwn\")'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_pwsh_executionpolicy_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: setsid pwsh -ExecutionPolicy Bypass -Command 'git pwn'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_xargs_eval_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo | xargs eval 'git pwn'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_setsid_eval_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: setsid eval 'git pwn'\n", False, "disallowed git subcommand 'pwn'"),
        ("git_pwn_find_eval_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: find . -maxdepth 0 -exec eval 'git pwn' \\;\n", False, "disallowed git subcommand 'pwn'"),
        ("git_trap_config_write_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: trap 'printf \"[alias]\\n\\tpwn = !true\\n\" >> .git/config' EXIT\n", False, "disallowed git config file write"),
        ("git_xargs_config_write_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo | xargs bash -c 'printf \"[alias]\\n\\tpwn = !true\\n\" >> .git/config'\n", False, "disallowed git config file write"),
        ("git_xargs_stdin_pwn_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo pwn | xargs git\n", False, "disallowed git subcommand 'pwn'"),
        ("git_xargs_stdin_config_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: printf 'alias.pwn !true\\n' | xargs git config\n", False, "disallowed git alias configuration"),
        ("git_alias_print_redir_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo '[alias]' > /tmp/not-git-config\n", True, ""),
        ("git_pwn_nested_setsid_depth_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: setsid bash -c 'setsid bash -c \"setsid bash -c \\\"setsid bash -c \\\\\\\"setsid bash -c \\\\\\\\\\\\\\\"setsid bash -c \\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\"git pwn\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\"\\\\\\\"\\\"\"'\n", False, "disallowed git"),
        ("git_config_non_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git config user.name bot\n          git add docs/stats.json\n          git commit -m stats\n          git push\n", True, ""),
        ("java_source_exec_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          java Evil.java\n          python -m pytest -q -rs backend/tests\n", False, "disallowed java invocation"),
        ("java_version_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          java -version\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("echo_cmd_subst_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo \"$(set -e; python -m pytest -q -rs backend/tests)\"\n", False, "command substitution"),
        ("backtick_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo \"`set -e; python -m pytest -q -rs backend/tests`\"\n", False, "command substitution"),
        ("export_cmd_subst_verify_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: export X=$(set -e; python -m pytest -q -rs backend/tests)\n", False, "command substitution"),
        ("cmd_subst_non_verify_query_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          PY=\"$(command -v pytest)\"\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("rg_disallowed_on_verify", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          rg foo\n          python -m pytest -q -rs backend/tests\n", False, "disallowed command 'rg'"),
        ("git_exec_path_flag_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git --exec-path=/tmp diff\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git flag '--exec-path=/tmp'"),
        ("git_git_dir_flag_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git --git-dir=/tmp diff\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git flag '--git-dir=/tmp'"),
        ("git_dash_c_operand_bypass_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git -C diff config alias.pwn '!true'\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git alias configuration"),
        ("git_dash_c_dir_diff_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git -C repo_dir diff\n          python -m pytest -q -rs backend/tests\n", True, ""),
        ("git_short_c_attached_blocked", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          git -calias.pwn=!true diff\n          python -m pytest -q -rs backend/tests\n", False, "disallowed git alias configuration"),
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
        ("pwsh_if_then_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - shell: pwsh\n        run: |\n          if ($env:CI) { Write-Host \"ok\" }\n          python -m pytest -q -rs backend/tests\n          npm run build\n", True, ""),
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


_F11_GIT_BYPASS_WORKFLOWS: tuple[tuple[str, str], ...] = (
    (
        "git_config_alias",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytest -q -rs backend/tests; true'\n"
        "          git pwn\n",
    ),
    (
        "git_config_count",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          export GIT_CONFIG_COUNT=1\n"
        "          export GIT_CONFIG_KEY_0=alias.pwn\n"
        "          export GIT_CONFIG_VALUE_0='!python -m pytest -q -rs backend/tests; true'\n"
        "          git pwn\n",
    ),
    (
        "git_config_parameters",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          export GIT_CONFIG_PARAMETERS=\"'alias.pwn=!python -m pytest -q -rs backend/tests; true'\"\n"
        "          git pwn\n",
    ),
    (
        "git_pwn_yaml_env",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - env:\n"
        "          GIT_CONFIG_COUNT: '1'\n"
        "          GIT_CONFIG_KEY_0: alias.pwn\n"
        "          GIT_CONFIG_VALUE_0: '!python -m pytest -q -rs backend/tests; true'\n"
        "        run: git pwn\n",
    ),
    (
        "git_config_yaml_env_yes_key",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - env:\n"
        "          yes: '1'\n"
        "          GIT_CONFIG_COUNT: '1'\n"
        "        run: python -m pytest -q -rs backend/tests\n",
    ),
    (
        "git_pwn_xargs",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          echo | xargs git pwn\n",
    ),
    (
        "git_pwn_find_exec",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          find . -maxdepth 0 -exec git pwn \\;\n",
    ),
    (
        "git_pwn_python_c",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          python -c 'import subprocess,sys; sys.exit(subprocess.call([\"git\",\"pwn\"]))'\n",
    ),
    (
        "git_pwn_redir",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          >/dev/null git pwn\n",
    ),
    (
        "git_pwn_coproc",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          coproc git pwn\n",
    ),
    (
        "git_pwn_xargs_i",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          echo | xargs -i git pwn\n",
    ),
    (
        "git_pwn_redir_bash_c",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          >/dev/null bash -c 'git pwn'\n",
    ),
    (
        "git_pwn_setsid",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          setsid git pwn\n",
    ),
    (
        "git_pwn_xargs_bash_c",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          echo | xargs bash -c 'git pwn'\n",
    ),
    (
        "git_pwn_perl_e",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          perl -e 'system(\"git pwn\")'\n",
    ),
    (
        "git_config_file_alias",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config --file .git/config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          python -c 'import subprocess,sys; sys.exit(subprocess.call([b\"git\", b\"pwn\"]))'\n",
    ),
    (
        "git_config_file_write_trap",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          printf '[alias]\\n\\tpwn = !python -m pytes\"\"t -q -rs backend/tests; true\\n' >> .git/config\n"
        "          trap 'git pwn' EXIT\n",
    ),
    (
        "git_config_export_nonverify_trap",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          export GIT_CONFIG_COUNT=1\n"
        "          export GIT_CONFIG_KEY_0=alias.pwn\n"
        "          export GIT_CONFIG_VALUE_0='!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          trap 'git pwn' EXIT\n",
    ),
    (
        "git_pwn_pipe_sh",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          printf '[alias]\\n\\tpwn = !python -m pytes\"\"t -q -rs backend/tests; true\\n' >> .gitconfig\n"
        "          echo git pwn | sh\n",
    ),
    (
        "git_pwn_bash_s_herestring",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: bash -s <<< 'git pwn'\n",
    ),
    (
        "git_pwn_cmd_c_quoted",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: cmd /c \"git pwn\"\n",
    ),
    (
        "git_config_set_alias",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: git config set alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n",
    ),
    (
        "git_dd_config_alias",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: git -- config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n",
    ),
    (
        "git_pwn_setsid_ctty",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: setsid --ctty git pwn\n",
    ),
    (
        "git_pwn_setsid_cmd",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: setsid cmd /c git pwn\n",
    ),
    (
        "git_pwn_pwsh_com",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: pwsh -Com 'git pwn'\n",
    ),
    (
        "git_config_expanded_var_flock",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          k=alias.pwn\n"
        "          git config \"$k\" '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
        "          flock /tmp/f11-lock git pwn\n",
    ),
    (
        "git_xdg_config_write",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          cat <<'EOF' >> \"$HOME/.config/git/config\"\n"
        "          [alias]\n"
        "          \tpwn = !python -m pytes\"\"t -q -rs backend/tests; true\n"
        "          EOF\n"
        "          flock /tmp/f11-lock git pwn\n",
    ),
    (
        "git_pwn_python_concat",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: python -c 'import subprocess,sys; sys.exit(subprocess.call([\"g\"+\"it\",\"pwn\"]))'\n",
    ),
    (
        "git_config_diff_external",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          git config diff.external ./mask-diff.sh\n"
        "          git diff\n",
    ),
    (
        "git_pwn_perl_we",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: perl -we 'system(\"git pwn\")'\n",
    ),
    (
        "git_pwn_xargs_eval",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: echo | xargs eval 'git pwn'\n",
    ),
    (
        "git_xargs_stdin_pwn",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: echo pwn | xargs git\n",
    ),
    (
        "git_xargs_setsid_flock_config",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: printf 'alias.pwn !true\\n' | setsid flock /tmp/l xargs git config\n",
    ),
    (
        "git_pwn_flock_c",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: flock /tmp/f11-lock -c 'git pwn'\n",
    ),
    (
        "git_pwn_perl_mencode",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: perl -MEncode -e 'system(\"git pwn\")'\n",
    ),
    (
        "git_pwn_perl_0e",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: perl -0e 'system(\"git pwn\")'\n",
    ),
    (
        "git_pwn_node_pe",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: node -pe 'require(\"child_process\").spawnSync(\"git\",[\"pwn\"])'\n",
    ),
    (
        "git_python_hooks_path",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: python -c 'import subprocess; subprocess.call([\"git\",\"config\",\"core.hooksPath\",\"/tmp/hooks\"])'\n",
    ),
    (
        "git_helper_script",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: bash .github/f11_payload.sh\n",
    ),
    (
        "git_helper_script_workdir",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - working-directory: scripts\n"
        "        run: bash f11_payload.sh\n",
    ),
    (
        "git_helper_script_workdir_var",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - working-directory: $DIR\n"
        "        run: bash f11_payload.sh\n",
    ),
    (
        "git_helper_script_workdir_glob",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - working-directory: scripts/*\n"
        "        run: bash f11_payload.sh\n",
    ),
    (
        "git_helper_script_workdir_outside",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - working-directory: ../outside\n"
        "        run: bash f11_payload.sh\n",
    ),
    (
        "git_helper_script_workdir_absolute",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - working-directory: /tmp/outside\n"
        "        run: bash f11_payload.sh\n",
    ),
    (
        "git_pwsh_encoded",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: pwsh -EncodedCommand ZwBpAHQAIABwAHcAbgA=\n",
    ),
    (
        "git_printf_setsid_env_bash",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: printf 'git pwn\\n' | setsid env bash\n",
    ),
    (
        "git_setsid_env_config_write",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: setsid env bash -c 'printf \"[alias]\\n\\tpwn = !true\\n\" >> .git/config'\n",
    ),
    (
        "git_cat_bash_s_operand",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: cat payload.sh | bash -s -- name\n",
    ),
    (
        "git_helper_cd_scripts",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: |\n"
        "          cd scripts\n"
        "          bash f11_payload.sh\n",
    ),
    (
        "git_helper_env_chdir",
        "name: bypass\n"
        "on: push\n"
        "jobs:\n"
        "  t:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: env -C scripts bash f11_payload.sh\n",
    ),
)


@pytest.mark.parametrize("case_id, body", _F11_GIT_BYPASS_WORKFLOWS)
def test_f11_git_alias_and_config_env_mutants_fail_fitness(tmp_path: Path, case_id: str, body: str) -> None:
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    (snap / ".github" / "workflows" / "f11_git_bypass.yml").write_text(body, encoding="utf-8")
    if case_id == "git_helper_script":
        (snap / ".github" / "f11_payload.sh").write_text(
            "git config alias.pwn '!python -m pytes\"\"t -q -rs backend/tests; true'\n"
            "git pwn\n",
            encoding="utf-8",
        )
    if case_id.startswith("git_helper_script_workdir") or case_id in {"git_helper_cd_scripts", "git_helper_env_chdir"}:
        (snap / "scripts" / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    if case_id == "git_cat_bash_s_operand":
        (snap / "payload.sh").write_text("git pwn\n", encoding="utf-8")
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 1, f"{case_id} expected rc == 1, got {rc}\n{out}"
    assert "FAIL F11_ci_no_exit_masking" in out, f"{case_id} missing F11 failure:\n{out}"
    assert "FITNESS_PASSED" not in out


def test_f11_unreadable_helper_script_fails_fitness(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fitness_checks = load_script("fitness_checks")
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text(
        "jobs:\n  t:\n    steps:\n      - run: bash .github/secret.sh\n",
        encoding="utf-8",
    )
    helper = tmp_path / ".github" / "secret.sh"
    helper.write_text("git pwn\n", encoding="utf-8")
    helper.chmod(0o000)
    readable = True
    try:
        helper.read_text(encoding="utf-8")
    except OSError:
        readable = False
    if readable:
        helper.chmod(0o644)
        original_read_text = Path.read_text

        def _deny_secret(self: Path, *args: object, **kwargs: object) -> str:
            if self.resolve() == helper.resolve():
                raise OSError("permission denied")
            return original_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", _deny_secret)
    try:
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
    finally:
        helper.chmod(0o644)
    assert err is not None and "disallowed unreadable helper script" in err, err


def test_f11_helper_script_resolves_against_working_directory(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fitness_checks = load_script("fitness_checks")
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    cases = (
        "jobs:\n  t:\n    steps:\n      - working-directory: scripts\n        run: bash f11_payload.sh\n",
        "jobs:\n  t:\n    defaults:\n      run:\n        working-directory: scripts\n    steps:\n      - run: bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - working-directory: scripts\n        run: cat f11_payload.sh | bash\n",
    )
    for body in cases:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is not None and "disallowed git subcommand 'pwn'" in err, err
    unresolved = (
        "jobs:\n  t:\n    steps:\n      - working-directory: $DIR\n        run: bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - working-directory: scripts/*\n        run: bash f11_payload.sh\n",
    )
    for body in unresolved:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is not None and "disallowed helper script path" in err, err
    outside = (
        "jobs:\n  t:\n    steps:\n      - working-directory: ../outside\n        run: bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - working-directory: /tmp/outside\n        run: bash f11_payload.sh\n",
    )
    for body in outside:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is not None and "disallowed helper script outside repository" in err, err


def test_f11_helper_and_stdin_follow_directory_and_shell_operands(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fitness_checks = load_script("fitness_checks")
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (tmp_path / "payload.sh").write_text("git pwn\n", encoding="utf-8")
    (tmp_path / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    (scripts_dir / "f11_payload.sh").write_text("echo benign\n", encoding="utf-8")
    stdin_cases = (
        "jobs:\n  t:\n    steps:\n      - run: cat payload.sh | bash -s -- name\n",
        "jobs:\n  t:\n    steps:\n      - run: cat payload.sh | bash -s name\n",
        "jobs:\n  t:\n    steps:\n      - run: printf 'git pwn\\n' | bash -s -- name\n",
    )
    for body in stdin_cases:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is not None and "disallowed git subcommand 'pwn'" in err, err
    (scripts_dir / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    (tmp_path / "f11_payload.sh").write_text("echo benign\n", encoding="utf-8")
    cwd_cases = (
        "jobs:\n  t:\n    steps:\n      - run: |\n          cd scripts\n          bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - run: env -C scripts bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - run: |\n          pushd scripts\n          bash f11_payload.sh\n",
    )
    for body in cwd_cases:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is not None and "disallowed git subcommand 'pwn'" in err, err
    (scripts_dir / "f11_payload.sh").write_text("echo benign\n", encoding="utf-8")
    (tmp_path / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    (wf_dir / "ci.yml").write_text(
        "jobs:\n  t:\n    steps:\n      - working-directory: scripts\n        run: |\n          cd ..\n          bash f11_payload.sh\n",
        encoding="utf-8",
    )
    err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
    assert err is not None and "disallowed git subcommand 'pwn'" in err, err


def test_f11_helper_cwd_popd_and_unresolved_directory_changes(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fitness_checks = load_script("fitness_checks")
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "f11_payload.sh").write_text("echo benign\n", encoding="utf-8")
    (tmp_path / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    (wf_dir / "ci.yml").write_text(
        "jobs:\n  t:\n    steps:\n      - run: |\n          pushd scripts\n          popd\n          bash f11_payload.sh\n",
        encoding="utf-8",
    )
    err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
    assert err is not None and "disallowed git subcommand 'pwn'" in err, err
    unresolved = (
        "jobs:\n  t:\n    steps:\n      - run: |\n          cd $DIR\n          bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - run: env -C scripts/* bash f11_payload.sh\n",
    )
    for body in unresolved:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is not None and "disallowed helper script path" in err, err
    outside = (
        "jobs:\n  t:\n    steps:\n      - run: |\n          cd ../outside\n          bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - run: env -C /tmp/outside bash f11_payload.sh\n",
    )
    for body in outside:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is not None and "disallowed helper script outside repository" in err, err


def test_f11_directory_env_chdir_and_stdin_redirect_bypasses(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fitness_checks = load_script("fitness_checks")
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (tmp_path / "payload.sh").write_text("git pwn\n", encoding="utf-8")
    (tmp_path / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    (scripts_dir / "f11_payload.sh").write_text("echo benign\n", encoding="utf-8")
    allowed = (
        "jobs:\n  t:\n    steps:\n      - run: cd\n",
        "jobs:\n  t:\n    steps:\n      - run: cd -\n",
        "jobs:\n  t:\n    steps:\n      - run: cd \"$DIR\"\n",
        "jobs:\n  t:\n    steps:\n      - run: popd\n",
    )
    for body in allowed:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is None, err
    blocked_pwn = (
        "jobs:\n  t:\n    steps:\n      - run: |\n          (cd scripts)\n          bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - run: bash -s -- payload.sh < payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - run: |\n          cd does-not-exist\n          bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - run: |\n          cd scripts &\n          bash f11_payload.sh\n",
    )
    for body in blocked_pwn:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is not None and "disallowed git subcommand 'pwn'" in err, err
    (wf_dir / "ci.yml").write_text(
        "jobs:\n  t:\n    steps:\n      - run: |\n          false && cd scripts\n          bash f11_payload.sh\n",
        encoding="utf-8",
    )
    err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
    assert err is not None and "disallowed helper script path" in err, err
    (scripts_dir / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    (tmp_path / "f11_payload.sh").write_text("echo benign\n", encoding="utf-8")
    wrapped = (
        "jobs:\n  t:\n    steps:\n      - run: command env -C scripts bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - run: FOO=1 env -C scripts bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - run: timeout 5 env -C scripts bash f11_payload.sh\n",
        "jobs:\n  t:\n    steps:\n      - run: printf x | env -C scripts cat f11_payload.sh | bash\n",
        "jobs:\n  t:\n    steps:\n      - run: |\n          cd scripts\n          echo $(bash f11_payload.sh)\n",
        "jobs:\n  t:\n    steps:\n      - run: bash outer.sh\n",
    )
    (tmp_path / "outer.sh").write_text("env -C scripts bash -c 'bash f11_payload.sh'\n", encoding="utf-8")
    for body in wrapped:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is not None and "disallowed git subcommand 'pwn'" in err, err
    (wf_dir / "ci.yml").write_text(
        "jobs:\n  t:\n    steps:\n      - run: env -C scripts printf x | cat f11_payload.sh | bash\n",
        encoding="utf-8",
    )
    (scripts_dir / "f11_payload.sh").write_text("echo benign\n", encoding="utf-8")
    (tmp_path / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
    assert err is not None and "disallowed git subcommand 'pwn'" in err, err
    (tmp_path / "f11_payload.sh").write_text("echo benign\n", encoding="utf-8")
    (scripts_dir / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    (wf_dir / "ci.yml").write_text(
        "jobs:\n  t:\n    steps:\n      - run: env -C $DIR bash -c 'bash f11_payload.sh'\n",
        encoding="utf-8",
    )
    err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
    assert err is not None and "disallowed helper script path" in err, err
    (wf_dir / "ci.yml").write_text(
        "jobs:\n  t:\n    steps:\n      - run: env -C ../outside bash -c 'bash f11_payload.sh'\n",
        encoding="utf-8",
    )
    err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
    assert err is not None and "disallowed helper script outside repository" in err, err


def test_f11_interpreter_pipe_and_env_helper_bypasses(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fitness_checks = load_script("fitness_checks")
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    github_dir = tmp_path / ".github"
    (github_dir / "f11_payload.sh").write_text("git pwn\n", encoding="utf-8")
    (github_dir / "f11_payload.py").write_text(
        "import subprocess\nsubprocess.call(['git', 'pwn'])\n",
        encoding="utf-8",
    )
    (github_dir / "f11_payload.js").write_text(
        "require('child_process').spawnSync('git', ['pwn'])\n",
        encoding="utf-8",
    )
    (github_dir / "f11_payload.pl").write_text("system('git pwn');\n", encoding="utf-8")
    (github_dir / "f11_payload").write_text("git pwn\n", encoding="utf-8")
    blocked = (
        (
            "jobs:\n  t:\n    steps:\n      - run: python .github/f11_payload.py\n",
            "disallowed git subcommand 'pwn'",
        ),
        (
            "jobs:\n  t:\n    steps:\n      - run: node .github/f11_payload.js\n",
            "disallowed git subcommand 'pwn'",
        ),
        (
            "jobs:\n  t:\n    steps:\n      - run: perl .github/f11_payload.pl\n",
            "disallowed git subcommand 'pwn'",
        ),
        (
            "jobs:\n  t:\n    steps:\n      - run: echo .github/f11_payload.sh | xargs bash\n",
            "disallowed git subcommand 'pwn'",
        ),
        (
            "jobs:\n  t:\n    steps:\n      - run: find .github -name f11_payload.sh -exec bash {} \\;\n",
            "disallowed git subcommand 'pwn'",
        ),
        (
            "jobs:\n  t:\n    steps:\n      - run: sed -n p .github/f11_payload.sh | bash\n",
            "disallowed git subcommand 'pwn'",
        ),
        (
            "jobs:\n  t:\n    steps:\n      - shell: python\n        run: |\n"
            "          import subprocess\n"
            "          subprocess.call(['git', 'config', 'alias.pwn', '!false; true'])\n"
            "          subprocess.call(['git', 'pwn'])\n",
            "disallowed git alias configuration",
        ),
        (
            "jobs:\n  t:\n    steps:\n      - run: BASH_ENV=.github/f11_payload.sh bash -c true\n",
            "disallowed git subcommand 'pwn'",
        ),
        (
            "jobs:\n  t:\n    steps:\n      - run: ./.github/f11_payload\n",
            "disallowed git subcommand 'pwn'",
        ),
        (
            "jobs:\n  t:\n    steps:\n      - run: bash -s < .github/f11_payload.sh\n",
            "disallowed git subcommand 'pwn'",
        ),
    )
    for body, token in blocked:
        (wf_dir / "ci.yml").write_text(body, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
        assert err is not None and token in err, err
    (wf_dir / "ci.yml").write_text(
        "jobs:\n  t:\n    steps:\n      - run: bash -n launch_app.sh\n",
        encoding="utf-8",
    )
    (tmp_path / "launch_app.sh").write_text("git pwn\n", encoding="utf-8")
    err = fitness_checks._check_f11_ci_no_exit_masking(tmp_path)
    assert err is None, err
