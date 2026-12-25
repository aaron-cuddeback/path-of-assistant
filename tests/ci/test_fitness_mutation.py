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
        ("F03_no_banned_cli_or_env", "backend/app/pob_engine/__init__.py", "inject_pob_init_s603_ignored"),
        ("F03_no_banned_cli_or_env", "installer/build_release.py", "inject_build_release_s603_ignored"),
        ("F03_no_banned_cli_or_env", "backend/app/security/http_guard.py", "inject_http_guard_alias_import"),
        ("F03_no_banned_cli_or_env", "backend/app/security/env_scrub.py", "inject_env_scrub_os_system"),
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
        )
    elif mutate_kind in ("inject_pob_init_s603_ignored", "inject_build_release_s603_ignored"):
        target.write_text(
            target.read_text(encoding="utf-8") + "\ndef _extra():\n    return subprocess.run(['true'], check=False)\n",
            encoding="utf-8",
        )
    elif mutate_kind == "inject_http_guard_alias_import":
        target.write_text(
            target.read_text(encoding="utf-8") + "\nfrom subprocess import run as _r\ndef _extra():\n    return _r(['true'], check=False)\n",
            encoding="utf-8",
        )
    elif mutate_kind == "inject_env_scrub_os_system":
        target.write_text(
            target.read_text(encoding="utf-8") + "\nimport os as _os\ndef _extra():\n    return _os.system('true')\n",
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





def _prepare_mutated_snapshot(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    rel_path: str,
    snippet: str,
    tamper_keys: tuple[str, ...],
    *,
    replace_pair: tuple[str, str] | None = None,
) -> tuple[Path, Path]:
    import json

    ratchet_mod = load_script("check_diagnostic_ratchet")
    snap = tmp_path / "snap"
    _copy_repo_light(snap)
    target = snap / rel_path
    content = target.read_text(encoding="utf-8")
    if replace_pair is not None:
        old_text, new_text = replace_pair
        assert old_text in content
        target.write_text(content.replace(old_text, new_text, 1), encoding="utf-8")
    else:
        target.write_text(content + snippet, encoding="utf-8")
    baseline_path = snap / "policy" / "diagnostic-baseline.json"
    baseline = ratchet_mod.parse_diagnostic_baseline(baseline_path.read_text(encoding="utf-8"))
    for key in tamper_keys:
        baseline["counts"][key] = 99
    baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
    return snap, baseline_path


def test_f08_rejects_non_string_allowed_release_prefix(
    tmp_path: Path, load_script: Callable[[str], ModuleType]
) -> None:
    snap, _ = _prepare_mutated_snapshot(
        tmp_path,
        load_script,
        "installer/build_release.py",
        "",
        (),
        replace_pair=(
            "ALLOWED_RELEASE_PREFIXES: tuple[str, ...] = (",
            "ALLOWED_RELEASE_PREFIXES: tuple[object, ...] = (123, ",
        ),
    )
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 1, out
    assert "FAIL F08_release_exclusions: installer/build_release.py ALLOWED_RELEASE_PREFIXES entries must be strings" in out.splitlines()


@pytest.mark.parametrize(
    "rel_path, snippet, tamper_key",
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
    rel_path: str,
    snippet: str,
    tamper_key: str,
) -> None:
    snap, _ = _prepare_mutated_snapshot(tmp_path, load_script, rel_path, snippet, (tamper_key,))
    rc, out, _elapsed = _run_fitness(snap)
    assert rc == 1, out
    expected = f"FAIL F10_escape_ceilings: TCB zero-debt escape violated: {tamper_key} 1 > 0"
    assert expected in out.splitlines(), out


@pytest.mark.parametrize(
    "case_id, code, expected_hits",
    [
        ("os_posix_spawn", "import os\nos.posix_spawn('/bin/true', ['/bin/true'], {})\n", [(2, "os.posix_spawn")]),
        ("os_posix_spawnp", "import os\nos.posix_spawnp('true', ['true'], {})\n", [(2, "os.posix_spawnp")]),
        ("os_fork", "import os\nos.fork()\n", [(2, "os.fork")]),
        ("os_forkpty", "import os\nos.forkpty()\n", [(2, "os.forkpty")]),
        ("dotted_os_path_system", "import os.path\nos.system('true')\n", [(2, "os.system")]),
        ("importlib_subprocess", "import importlib\nimportlib.import_module('subprocess')\n", [(2, "dynamic_import:subprocess")]),
        ("from_importlib_subprocess", "from importlib import import_module\nimport_module('subprocess')\n", [(2, "dynamic_import:subprocess")]),
        ("dunder_import_subprocess", "__import__('subprocess')\n", [(1, "dynamic_import:subprocess")]),
        ("dunder_import_os", "__import__('os')\n", [(1, "dynamic_import:os")]),
        ("importlib_os", "import importlib\nimportlib.import_module('os')\n", [(2, "dynamic_import:os")]),
        ("dunder_import_asyncio", "__import__('asyncio')\n", [(1, "dynamic_import:asyncio")]),
        ("importlib_asyncio", "import importlib\nimportlib.import_module('asyncio')\n", [(2, "dynamic_import:asyncio")]),
        ("escaped_dunder_import_subprocess", r"__import__('\x73ubprocess')" + "\n", [(1, "dynamic_import:subprocess")]),
        ("alias_subprocess_run", "import subprocess\nf = subprocess.run\n", [(2, "subprocess.run")]),
        ("return_subprocess_run", "import subprocess\ndef g():\n    return subprocess.run\n", [(3, "subprocess.run")]),
        ("pass_subprocess_run_arg", "import subprocess\nfoo(subprocess.run)\n", [(2, "subprocess.run")]),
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
    ],
)
def test_f03_catches_expanded_exec_bypasses(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    case_id: str,
    code: str,
    expected_hits: list[tuple[int, str]],
) -> None:
    fitness_checks = load_script("fitness_checks")
    target = tmp_path / "sample.py"
    target.write_text(code, encoding="utf-8")
    hits = fitness_checks._count_exec_call_sites(target, code)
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


def _has_tool(name: str) -> bool:
    return (Path(sys.executable).parent / name).is_file() or shutil.which(name) is not None


@pytest.mark.skipif(
    not (_has_tool("ruff") and _has_tool("pyright")),
    reason="ruff and pyright are required for zero-debt ratchet mutation checks",
)
@pytest.mark.parametrize(
    "case_id, rel_path, snippet, expected_lines",
    [
        (
            "inject_noqa",
            "backend/app/security/http_guard.py",
            "\n# noqa: BLE001\n",
            ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_suppression: 1 > 0",),
        ),
        (
            "inject_ruff_noqa",
            "backend/app/security/http_guard.py",
            "\n# ruff: noqa: S603\n",
            ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_suppression: 1 > 0",),
        ),
        (
            "inject_flake8_noqa",
            "backend/app/security/http_guard.py",
            "\n# flake8: noqa: S603\n",
            ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_suppression: 1 > 0",),
        ),
        (
            "inject_type_ignore",
            "backend/app/security/http_guard.py",
            "\n_x = 1  # type: ignore[assignment]\n",
            ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_suppression: 1 > 0",),
        ),
        (
            "inject_pyright_ignore",
            "backend/app/security/http_guard.py",
            "\n_x = 1  # pyright: ignore[reportReturnType]\n",
            ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_suppression: 1 > 0",),
        ),
        (
            "inject_any_annotation",
            "backend/app/security/http_guard.py",
            "\ndef _probe_any(x: Any) -> int:\n    return 1\n",
            (
                "  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_any_or_cast: 1 > 0",
                "  TCB_ZERO_DEBT ruff|backend/app/security/http_guard.py|F821: 1 > 0",
            ),
        ),
        (
            "inject_cast_as",
            "backend/app/security/http_guard.py",
            "\nfrom typing import cast as _c\n",
            ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_any_or_cast: 1 > 0",),
        ),
        (
            "inject_eq_any",
            "backend/app/security/http_guard.py",
            "\n_X = Any\n",
            ("  TCB_ZERO_DEBT escape|backend/app/security/http_guard.py|py_any_or_cast: 1 > 0",),
        ),
        (
            "inject_pyright_error",
            "backend/app/security/http_guard.py",
            "\ndef _probe_pyright(x: int) -> str:\n    return x\n",
            (
                "  TCB_ZERO_DEBT pyright|backend/app/security/http_guard.py|reportReturnType: 1 > 0",
                "  TCB_ZERO_DEBT pyright|backend/app/security/http_guard.py|reportUnusedFunction: 1 > 0",
            ),
        ),
        (
            "inject_subprocess_s603",
            "backend/app/security/http_guard.py",
            "\nimport subprocess as _sp\ndef _probe_sp(cmd: list[str]) -> object:\n    return _sp.run(cmd, check=False)\n",
            ("  TCB_ZERO_DEBT ruff|backend/app/security/http_guard.py|S603: 1 > 0",),
        ),
        (
            "inject_build_release_extra_s603",
            "installer/build_release.py",
            "\ndef _probe_br(cmd: list[str]) -> object:\n    return subprocess.run(cmd, check=False)\n",
            ("  TCB_ZERO_DEBT ruff|installer/build_release.py|S603: 5 > 4",),
        ),
        (
            "inject_fitness_checks_debt",
            "scripts/fitness_checks.py",
            "\n# noqa: BLE001\n",
            ("  TCB_ZERO_DEBT escape|scripts/fitness_checks.py|py_suppression: 1 > 0",),
        ),
        (
            "inject_pob_engine_extra_s603",
            "backend/app/pob_engine/__init__.py",
            "\ndef _probe_pe(cmd: list[str]) -> object:\n    return subprocess.run(cmd, check=False)\n",
            ("  TCB_ZERO_DEBT ruff|backend/app/pob_engine/__init__.py|S603: 2 > 1",),
        ),
    ],
)
def test_zero_debt_ratchet_catches_all_tcb_mutations(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    case_id: str,
    rel_path: str,
    snippet: str,
    expected_lines: tuple[str, ...],
) -> None:
    tamper_keys = tuple(line.split(": ", 1)[0].removeprefix("  TCB_ZERO_DEBT ") for line in expected_lines)
    snap, baseline_path = _prepare_mutated_snapshot(tmp_path, load_script, rel_path, snippet, tamper_keys)
    ratchet_script = REPO / "scripts" / "check_diagnostic_ratchet.py"
    proc = subprocess.run(
        [sys.executable, str(ratchet_script), "--check", "--root", str(snap), "--baseline", str(baseline_path), "--python", sys.executable],
        capture_output=True,
        text=True,
        timeout=60,
    )
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1, f"{case_id}:\n{out}"
    out_lines = out.splitlines()
    for expected in expected_lines:
        assert expected in out_lines, f"{case_id}: missing {expected!r} in:\n{out}"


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
        ("pytest_reportchars_sep_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -q --reportchars fs backend/tests\n", True, ""),
        ("pytest_reportchars_eq_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -q --reportchars=fs backend/tests\n", True, ""),
        ("pytest_reportchars_eq_missing_s", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -q --reportchars=f backend/tests\n", False, "missing -rs"),
        ("pytest_r_sep_s_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: py.test -q -r s backend/tests\n", True, ""),
        ("pytest_timeout_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: timeout 60 python -m pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_timeout_k_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: timeout -v -k 5 60 pytest -q backend/tests\n", False, "missing -rs"),
        ("pytest_quoted_echo_ok", "ci.yml", 'jobs:\n  t:\n    steps:\n      - run: echo "python -m pytest -q backend/tests"\n', True, ""),
        ("pytest_unclosed_quote_fallback", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: echo 'x' ; python -m pytest -q \"unclosed\n", False, "missing -rs"),
        ("pytest_if_missing_rs", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: if python -m pytest -q backend/tests; then echo ok; fi\n", False, "missing -rs"),
        ("pytest_rf_then_rs_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -rf -rs backend/tests\n", True, ""),
        ("pytest_rf_then_reportchars_s_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -rf --reportchars=s backend/tests\n", True, ""),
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
        ("next_line_exit_1_after_verify_ok", "ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          python -m pytest -q -rs backend/tests\n          exit 1\n", True, ""),
    ],
)
def test_f11_workflow_yaml_hygiene(
    load_script: Callable[[str], ModuleType],
    case_id: str,
    filename: str,
    body: str,
    expect_pass: bool,
    match: str,
) -> None:
    fitness_checks = load_script("fitness_checks")
    err = fitness_checks._check_workflow_yaml_hygiene(body, f".github/workflows/{filename}")
    if expect_pass:
        assert err is None, f"{case_id} unexpectedly failed: {err}"
    else:
        assert err is not None and match in err, f"{case_id}: expected {match!r}, got {err!r}"


def _write_locked_workflow_repo(root: Path, files: dict[str, bytes]) -> dict[str, str]:
    wf_dir = root / ".github" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    policy_dir = root / "policy"
    policy_dir.mkdir(parents=True, exist_ok=True)
    hashes: dict[str, str] = {}
    for name, raw in files.items():
        (wf_dir / name).write_bytes(raw)
        hashes[f".github/workflows/{name}"] = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
    (policy_dir / "workflow-hashes.json").write_text(
        json.dumps({"workflows": hashes}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return hashes


def test_f11_workflow_hash_lockfile(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    fitness_checks = load_script("fitness_checks")
    good_wf = b"jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests\n"

    lf_root = tmp_path / "lf"
    _write_locked_workflow_repo(lf_root, {"ci.yml": good_wf})
    assert fitness_checks._check_f11_ci_no_exit_masking(lf_root) is None

    crlf_root = tmp_path / "crlf"
    _write_locked_workflow_repo(crlf_root, {"ci.yml": good_wf})
    (crlf_root / ".github" / "workflows" / "ci.yml").write_bytes(good_wf.replace(b"\n", b"\r\n"))
    assert fitness_checks._check_f11_ci_no_exit_masking(crlf_root) is None

    for kind, snippet in [
        ("github_env", b"      - run: echo LD_AUDIT=/tmp/e.so >> $GITHUB_ENV\n"),
        ("split_pytest", b"      - run: python -c 'open(\"py\"+\"test.py\",\"w\")'\n"),
        ("pip_fake", b"      - run: python -m pip install ./fakepkg\n"),
        ("ld_audit", b"      - env:\n          LD_AUDIT: /tmp/e.so\n        run: echo ok\n"),
    ]:
        t_root = tmp_path / f"tamper_{kind}"
        _write_locked_workflow_repo(t_root, {"ci.yml": good_wf})
        (t_root / ".github" / "workflows" / "ci.yml").write_bytes(good_wf + snippet)
        err = fitness_checks._check_f11_ci_no_exit_masking(t_root)
        assert err is not None and "workflow hash mismatch" in err, f"{kind}: {err}"

    for ext in ("extra.yml", "EXTRA.YML"):
        e_root = tmp_path / f"extra_{ext}"
        _write_locked_workflow_repo(e_root, {"ci.yml": good_wf})
        (e_root / ".github" / "workflows" / ext).write_bytes(good_wf)
        err = fitness_checks._check_f11_ci_no_exit_masking(e_root)
        assert err is not None and "unapproved workflow file(s)" in err, f"{ext}: {err}"

    miss_wf = tmp_path / "miss_wf"
    _write_locked_workflow_repo(miss_wf, {"ci.yml": good_wf})
    (miss_wf / ".github" / "workflows" / "ci.yml").unlink()
    err = fitness_checks._check_f11_ci_no_exit_masking(miss_wf)
    assert err is not None and "are missing" in err

    no_dir = tmp_path / "no_dir"
    no_dir.mkdir()
    err = fitness_checks._check_f11_ci_no_exit_masking(no_dir)
    assert err is not None and "missing or symlinked .github/workflows" in err

    txt_root = tmp_path / "txt_file"
    _write_locked_workflow_repo(txt_root, {"ci.yml": good_wf})
    (txt_root / ".github" / "workflows" / "notes.txt").write_text("hi", encoding="utf-8")
    err = fitness_checks._check_f11_ci_no_exit_masking(txt_root)
    assert err is not None and "unexpected non-workflow file" in err

    sub_root = tmp_path / "subdir"
    _write_locked_workflow_repo(sub_root, {"ci.yml": good_wf})
    (sub_root / ".github" / "workflows" / "nested").mkdir()
    err = fitness_checks._check_f11_ci_no_exit_masking(sub_root)
    assert err is not None and "non-file entry disallowed" in err

    bad_utf8 = tmp_path / "bad_utf8"
    _write_locked_workflow_repo(bad_utf8, {"ci.yml": b"\xff\xfe"})
    err = fitness_checks._check_f11_ci_no_exit_masking(bad_utf8)
    assert err is not None and "unreadable workflow file" in err

    no_lock = tmp_path / "no_lock"
    _write_locked_workflow_repo(no_lock, {"ci.yml": good_wf})
    (no_lock / "policy" / "workflow-hashes.json").unlink()
    err = fitness_checks._check_f11_ci_no_exit_masking(no_lock)
    assert err is not None and "missing or symlinked policy/workflow-hashes.json" in err

    for label, payload, expected in [
        ("invalid_json", "{not json", "invalid policy/workflow-hashes.json"),
        ("non_dict_root", "[]", "root must be a mapping"),
        ("bad_workflows_map", '{"workflows": []}', "'workflows' must be a mapping"),
        ("bad_digest", '{"workflows": {".github/workflows/ci.yml": "abc"}}', "invalid sha256 digest"),
        ("bad_key", '{"workflows": {"../evil.yml": "' + "0" * 64 + '"}}', "invalid workflow lockfile key"),
        (
            "case_dup",
            json.dumps({"workflows": {".github/workflows/ci.yml": "0" * 64, ".github/workflows/CI.yml": "0" * 64}}),
            "duplicate case-folded",
        ),
    ]:
        l_root = tmp_path / f"lock_{label}"
        _write_locked_workflow_repo(l_root, {"ci.yml": good_wf})
        (l_root / "policy" / "workflow-hashes.json").write_text(payload, encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(l_root)
        assert err is not None and expected in err, f"{label}: {err}"

    if os.name != "nt":
        sym_wf = tmp_path / "sym_wf"
        _write_locked_workflow_repo(sym_wf, {"ci.yml": good_wf})
        outside = tmp_path / "outside.yml"
        outside.write_bytes(good_wf)
        (sym_wf / ".github" / "workflows" / "ci.yml").unlink()
        (sym_wf / ".github" / "workflows" / "ci.yml").symlink_to(outside)
        err = fitness_checks._check_f11_ci_no_exit_masking(sym_wf)
        assert err is not None and "symlinked workflow entry" in err

        sym_lock = tmp_path / "sym_lock"
        _write_locked_workflow_repo(sym_lock, {"ci.yml": good_wf})
        ext_lock = tmp_path / "ext_lock.json"
        ext_lock.write_text((sym_lock / "policy" / "workflow-hashes.json").read_text(encoding="utf-8"), encoding="utf-8")
        (sym_lock / "policy" / "workflow-hashes.json").unlink()
        (sym_lock / "policy" / "workflow-hashes.json").symlink_to(ext_lock)
        err = fitness_checks._check_f11_ci_no_exit_masking(sym_lock)
        assert err is not None and "missing or symlinked policy/workflow-hashes.json" in err

        sym_policy = tmp_path / "sym_policy"
        real_policy = tmp_path / "real_policy"
        _write_locked_workflow_repo(sym_policy, {"ci.yml": good_wf})
        shutil.move(str(sym_policy / "policy"), str(real_policy))
        (sym_policy / "policy").symlink_to(real_policy)
        err = fitness_checks._check_f11_ci_no_exit_masking(sym_policy)
        assert err is not None and "policy directory must not be a symlink" in err

        sym_wfdir = tmp_path / "sym_wfdir"
        real_wfdir = tmp_path / "real_wfdir"
        _write_locked_workflow_repo(sym_wfdir, {"ci.yml": good_wf})
        shutil.move(str(sym_wfdir / ".github" / "workflows"), str(real_wfdir))
        (sym_wfdir / ".github" / "workflows").symlink_to(real_wfdir)
        err = fitness_checks._check_f11_ci_no_exit_masking(sym_wfdir)
        assert err is not None and "missing or symlinked .github/workflows" in err

    hygiene_bad = tmp_path / "hygiene_bad"
    _write_locked_workflow_repo(
        hygiene_bad,
        {"ci.yml": b"jobs:\n  t:\n    steps:\n      - run: python -m pytest -q -rs backend/tests || true\n"},
    )
    err = fitness_checks._check_f11_ci_no_exit_masking(hygiene_bad)
    assert err is not None and "exit-code masking" in err

    for shadow_rel in ("scripts/yaml.py", "scripts/yaml", "yaml.py", "yaml"):
        s_root = tmp_path / f"shadow_{shadow_rel.replace('/', '_').replace('.', '_')}"
        _write_locked_workflow_repo(s_root, {"ci.yml": good_wf})
        target = s_root / shadow_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if shadow_rel.endswith(".py"):
            target.write_text("def safe_load(_text):\n    return {'jobs': {}}\n", encoding="utf-8")
        else:
            target.mkdir()
            (target / "__init__.py").write_text("def safe_load(_text):\n    return {'jobs': {}}\n", encoding="utf-8")
        err = fitness_checks._check_f11_ci_no_exit_masking(s_root)
        assert err is not None and "disallowed local yaml shadow" in err

    sub_snap = tmp_path / "sub_shadow"
    _copy_repo_light(sub_snap)
    (sub_snap / "scripts" / "yaml.py").write_text(
        "class YAMLError(Exception):\n    pass\n\ndef safe_load(_text):\n    return {'jobs': {}}\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(sub_snap / "scripts" / "fitness_checks.py")],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 1
    assert "FAIL F11_ci_no_exit_masking" in (proc.stdout + proc.stderr)
    assert "disallowed local yaml shadow" in (proc.stdout + proc.stderr)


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
