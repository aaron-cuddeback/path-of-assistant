from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO / "scripts" / "verify_pob_tla_traces.py"
EXPECTED_SHA = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
EXPECTED_JAR_PATH = "~/.cache/tlaplus/tla2tools-v1.7.4.jar"
EXPECTED_CACHE_KEY = f"tla2tools-v1.7.4-{EXPECTED_SHA}"
EXPECTED_DOWNLOAD_URL = "https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar"

DEAD_FLAG_TLA = """---- MODULE DeadFlag ----
VARIABLES
    worker,
    sandbox_ok,
    leaked_resource,
    spawned_while_backed_off,
    ran_unsandboxed

Init ==
    /\\ worker = "stopped"
    /\\ sandbox_ok \\in BOOLEAN
    /\\ leaked_resource = FALSE
    /\\ spawned_while_backed_off = FALSE
    /\\ ran_unsandboxed = FALSE

Start ==
    /\\ worker = "stopped"
    /\\ worker' = "running"
    /\\ UNCHANGED <<sandbox_ok, leaked_resource, spawned_while_backed_off, ran_unsandboxed>>

Next == Start
Spec == Init /\\ [][Next]_<<worker, sandbox_ok, leaked_resource, spawned_while_backed_off, ran_unsandboxed>>

NeverRunsUnsandboxed == ~ran_unsandboxed /\\ (worker = "running" => sandbox_ok)
NoLeakedTempDirOrJobHandle == ~leaked_resource
NoSpawnWhileBackedOff == ~spawned_while_backed_off
====
"""

DEAD_FLAG_CFG = """SPECIFICATION Spec
INVARIANT NeverRunsUnsandboxed
INVARIANT NoLeakedTempDirOrJobHandle
INVARIANT NoSpawnWhileBackedOff
"""

COMMENTED_PRIME_TLA = """---- MODULE CommentedPrime ----
VARIABLES state, flag
Init ==
    /\\ state = "a"
    /\\ flag = FALSE
Step ==
    \\* flag' = TRUE
    (* outer (* inner flag' = TRUE *) "flag'" *)
    /\\ state' = "b"
    /\\ UNCHANGED flag
Next == Step
Spec == Init /\\ [][Next]_<<state, flag>>
Helper == ~flag
Inv == Helper
====
"""

COMMENTED_PRIME_CFG = """SPECIFICATION Spec
INVARIANT Inv
"""


def _linux_steps() -> list[dict[object, object]]:
    raw: object = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    jobs: object = raw.get("jobs")
    assert isinstance(jobs, dict)
    linux: object = jobs.get("linux")
    assert isinstance(linux, dict)
    steps: object = linux.get("steps")
    assert isinstance(steps, list)
    out: list[dict[object, object]] = []
    for item in steps:
        assert isinstance(item, dict)
        out.append(item)
    return out


def _step_by_name(name: str) -> dict[object, object]:
    matches = [s for s in _linux_steps() if s.get("name") == name]
    assert len(matches) == 1
    return matches[0]


def test_formal_pob_engine_lifecycle_has_no_write_dead_invariants(
    load_script: Callable[[str], ModuleType],
) -> None:
    tla_mod = load_script("verify_pob_tla_traces")
    tla_text = (REPO / "formal" / "PobEngineLifecycle.tla").read_text(encoding="utf-8")
    cfg_text = (REPO / "formal" / "PobEngineLifecycle.cfg").read_text(encoding="utf-8")
    assert tla_mod.find_write_dead_invariant_vars(tla_text, cfg_text) == []


def test_write_dead_detector_catches_unprimed_dead_flags(
    load_script: Callable[[str], ModuleType],
) -> None:
    tla_mod = load_script("verify_pob_tla_traces")
    dead = tla_mod.find_write_dead_invariant_vars(DEAD_FLAG_TLA, DEAD_FLAG_CFG)
    assert dead == [
        ("NeverRunsUnsandboxed", "ran_unsandboxed"),
        ("NeverRunsUnsandboxed", "sandbox_ok"),
        ("NoLeakedTempDirOrJobHandle", "leaked_resource"),
        ("NoSpawnWhileBackedOff", "spawned_while_backed_off"),
    ]


def test_write_dead_detector_ignores_primes_in_comments_and_strings_and_follows_helpers(
    load_script: Callable[[str], ModuleType],
) -> None:
    tla_mod = load_script("verify_pob_tla_traces")
    dead = tla_mod.find_write_dead_invariant_vars(COMMENTED_PRIME_TLA, COMMENTED_PRIME_CFG)
    assert dead == [("Inv", "flag")]


def test_write_dead_detector_rejects_undefined_cfg_invariant(
    load_script: Callable[[str], ModuleType],
) -> None:
    tla_mod = load_script("verify_pob_tla_traces")
    with pytest.raises(ValueError, match="^INVARIANT MissingInv from cfg is not defined in TLA\\+ module$"):
        tla_mod.find_write_dead_invariant_vars(COMMENTED_PRIME_TLA, "INVARIANT MissingInv\n")


def test_ci_workflow_caches_tla2tools_jar_with_pinned_key() -> None:
    step = _step_by_name("Cache TLC (tla2tools v1.7.4)")
    with_cfg: object = step.get("with")
    assert isinstance(with_cfg, dict)
    assert with_cfg.get("path") == EXPECTED_JAR_PATH
    assert with_cfg.get("key") == EXPECTED_CACHE_KEY


def test_ci_workflow_downloads_verifies_and_exports_tla2tools_jar() -> None:
    step = _step_by_name("Download and verify TLC jar")
    script: object = step.get("run")
    assert isinstance(script, str)
    lines = [ln.strip() for ln in script.splitlines() if ln.strip()]
    assert lines[0] == "set -euo pipefail"
    assert f'JAR="$HOME/{EXPECTED_JAR_PATH.removeprefix("~/")}"' in lines
    assert 'if [ ! -f "$JAR" ]; then' in lines
    assert f'curl -fsSL --retry 3 -o "$JAR" "{EXPECTED_DOWNLOAD_URL}"' in lines
    assert f'echo "{EXPECTED_SHA}  $JAR" | sha256sum -c -' in lines
    assert 'echo "TLA2TOOLS=$JAR" >> "$GITHUB_ENV"' in lines


def test_ci_workflow_runs_tla_verifier_strictly_with_env() -> None:
    step = _step_by_name("Verify PoBEngine TLA+ model and live traces with TLC")
    script: object = step.get("run")
    assert isinstance(script, str)
    lines = [ln.strip() for ln in script.splitlines() if ln.strip()]
    assert lines[0] == "set -euo pipefail"
    assert lines[1] == "java -version"
    assert (
        lines[2]
        == f'TLA2TOOLS="$HOME/{EXPECTED_JAR_PATH.removeprefix("~/")}" JAVA="$(command -v java)" python scripts/verify_pob_tla_traces.py'
    )


def test_sandbox_spy_record_popen_requires_prior_spec_and_matching_cmd_env(
    load_script: Callable[[str], ModuleType],
) -> None:
    tla_mod = load_script("verify_pob_tla_traces")
    spy = tla_mod._SandboxSpy()
    env_a: dict[str, str] = {"PATH": "/bin"}
    env_b: dict[str, str] = {"PATH": "/bin"}
    spec = tla_mod._DummySpec(cmd=["python", "worker.py"], env=env_a)

    spy.record_popen(["python", "worker.py"], env_a)
    assert spy.popen_matched_spec is False

    spy.record_spec(spec)
    spy.record_popen(["python", "other.py"], env_a)
    assert spy.popen_matched_spec is False

    spy.record_spec(spec)
    spy.record_popen(["python", "worker.py"], env_b)
    assert spy.popen_matched_spec is False

    spy.record_spec(spec)
    spy.record_popen(["python", "worker.py"], env_a)
    assert spy.popen_matched_spec is True
    assert spy.popen_matches == [False, False, False, True]


def test_snapshot_derives_sandbox_fields_from_spy_and_proc_liveness(
    load_script: Callable[[str], ModuleType],
) -> None:
    tla_mod = load_script("verify_pob_tla_traces")
    spy = tla_mod._SandboxSpy()
    env: dict[str, str] = {"PATH": "/bin"}
    spec = tla_mod._DummySpec(cmd=["x"], env=env)
    spy.record_spec(spec)
    spy.record_popen(["x"], env)

    alive_eng = SimpleNamespace(_proc=SimpleNamespace(poll=lambda: None), _user_dir=None, _job_handle=None, _disabled_until=0.0, _loaded_key="k")
    snap_alive = tla_mod._snapshot(alive_eng, "running", "idle", 1, spy)
    assert snap_alive.sandbox_ok is True
    assert snap_alive.sandbox_wrapped is True

    dead_eng = SimpleNamespace(_proc=SimpleNamespace(poll=lambda: 0), _user_dir=None, _job_handle=None, _disabled_until=0.0, _loaded_key="k")
    snap_dead = tla_mod._snapshot(dead_eng, "stopped", "idle", 1, spy)
    assert snap_dead.sandbox_ok is True
    assert snap_dead.sandbox_wrapped is False

    spy.record_spec_failure()
    snap_fail = tla_mod._snapshot(alive_eng, "boot_failed", "idle", 1, spy)
    assert snap_fail.sandbox_ok is False
    assert snap_fail.sandbox_wrapped is False


def test_record_real_child_case_captures_value_error(
    load_script: Callable[[str], ModuleType],
) -> None:
    tla_mod = load_script("verify_pob_tla_traces")
    engine_mod, _ = tla_mod._import_pob_modules(REPO)
    orig_ensure_started = engine_mod.PobEngine._ensure_started

    def _unwrap_value_error(self: object) -> None:
        try:
            orig_ensure_started(self)
        except engine_mod.PobEngineError as exc:
            if isinstance(exc.__cause__, ValueError):
                raise exc.__cause__ from None
            raise

    block_cmd = [sys.executable, "-c", "import sys; sys.stdin.read(1)"]
    with (
        mock.patch.object(engine_mod.PobEngine, "_read_json", side_effect=ValueError("bad frame")),
        mock.patch.object(engine_mod.PobEngine, "_ensure_started", _unwrap_value_error),
    ):
        _states, exc_str, leaked, backed_off = tla_mod._record_real_child_case(
            REPO,
            name="real_value_error_boot",
            cmd=block_cmd,
            job_id=99,
            fire_sigint=False,
            expect_exc_type=ValueError,
            expect_backed_off=True,
        )
    assert exc_str == "ValueError: bad frame"
    assert leaked is False
    assert backed_off is True


def test_record_real_child_case_uses_defpath_when_path_unset(
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    tla_mod = load_script("verify_pob_tla_traces")
    engine_mod, _ = tla_mod._import_pob_modules(REPO)
    monkeypatch.delenv("PATH", raising=False)
    seen_envs: list[dict[str, str]] = []
    orig_popen = subprocess.Popen

    def _capture_popen(
        popen_cmd: list[str],
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        stdin: int | None = None,
        stdout: int | None = None,
        stderr: int | None = None,
        text: bool = False,
        encoding: str | None = None,
        errors: str | None = None,
        creationflags: int = 0,
        preexec_fn: Callable[[], None] | None = None,
    ) -> subprocess.Popen[str]:
        if env is not None:
            seen_envs.append(dict(env))
        return orig_popen(
            popen_cmd,
            cwd=cwd,
            env=env,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            text=text,
            encoding=encoding,
            errors=errors,
            creationflags=creationflags,
            preexec_fn=preexec_fn,
        )

    block_cmd = [sys.executable, "-c", "import sys; sys.stdin.read(1)"]
    with (
        mock.patch.object(engine_mod.PobEngine, "_read_json", side_effect=ValueError("bad frame")),
        mock.patch.object(subprocess, "Popen", side_effect=_capture_popen),
    ):
        _states, _exc_str, leaked, backed_off = tla_mod._record_real_child_case(
            REPO,
            name="real_defpath_boot",
            cmd=block_cmd,
            job_id=101,
            fire_sigint=False,
            expect_exc_type=engine_mod.PobEngineError,
            expect_backed_off=True,
        )
    assert seen_envs and seen_envs[0].get("PATH") == os.defpath
    assert leaked is False
    assert backed_off is True


def test_verify_pob_tla_traces_cli_error_paths(tmp_path: Path) -> None:
    env_no_jar = {k: v for k, v in os.environ.items() if k not in ("TLA2TOOLS", "JAVA")}
    missing_jar = subprocess.run(
        [sys.executable, str(SCRIPT_PATH)],
        env=env_no_jar,
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_jar.returncode == 2
    assert (
        missing_jar.stderr.strip()
        == "ERROR: missing TLC jar (pass --tla-jar or set TLA2TOOLS to an existing file)"
    )

    dummy_jar = tmp_path / "tla2tools.jar"
    dummy_jar.write_bytes(b"jar")
    env_no_java = {k: v for k, v in env_no_jar.items() if k.upper() != "PATH"}
    env_no_java["PATH"] = str(tmp_path / "empty_bin")
    missing_java = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--tla-jar", str(dummy_jar)],
        env=env_no_java,
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_java.returncode == 2
    assert (
        missing_java.stderr.strip()
        == "ERROR: missing java executable (pass --java or set JAVA or add java to PATH)"
    )

    bogus_java = tmp_path / "does_not_exist_java"
    unknown_java = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--tla-jar", str(dummy_jar), "--java", str(bogus_java)],
        env=env_no_jar,
        capture_output=True,
        text=True,
        check=False,
    )
    assert unknown_java.returncode == 2
    assert unknown_java.stderr.strip() == f"ERROR: java executable not found: {bogus_java}"


def test_run_verification_omits_real_sigint_boot_on_win32(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    tla_mod = load_script("verify_pob_tla_traces")
    recorded: list[str] = []
    checked: list[str] = []
    dummy_jar = tmp_path / "tla2tools.jar"
    dummy_jar.write_bytes(b"jar")
    dummy_java = tmp_path / "java"
    dummy_java.write_bytes(b"")

    def _fake_tlc(*_args: object, **_kwargs: object) -> object:
        return tla_mod.TlcResult(rc=0, passed=True, states_generated=128, distinct_states=43, summary="ok", output="")

    def _fake_real(_root: Path, **kwargs: object) -> tuple[list[object], str, bool, bool]:
        recorded.append(str(kwargs["name"]))
        return [], "", False, True

    def _make_fake_rec(name: str) -> Callable[[Path], tuple[list[object], str, bool, bool]]:
        def _rec(_root: Path) -> tuple[list[object], str, bool, bool]:
            recorded.append(name)
            return [], "", False, False

        return _rec

    def _fake_check(*_args: object, **kwargs: object) -> object:
        name = str(kwargs["name"])
        checked.append(name)
        return tla_mod.TraceOutcome(
            name=name,
            kind=str(kwargs["kind"]),
            expected_conform=bool(kwargs["expected_conform"]),
            conforms=bool(kwargs["expected_conform"]),
            passed=True,
            exception="",
            leaked_after=bool(kwargs["leaked_after"]),
            backed_off_after=bool(kwargs["backed_off_after"]),
            state_count=0,
            tlc_rc=0,
            tlc_summary="ok",
        )

    monkeypatch.setattr(tla_mod.sys, "platform", "win32")
    monkeypatch.setattr(tla_mod, "_run_tlc", _fake_tlc)
    monkeypatch.setattr(tla_mod, "_record_real_child_case", _fake_real)
    for rec_name in (
        "clean_boot_compare_shutdown",
        "sandbox_unavailable_backoff",
        "idle_crash_clean_restart",
        "attach_job_runtime_error_backoff",
        "mid_request_crash_retry",
    ):
        monkeypatch.setattr(tla_mod, f"_record_{rec_name}", _make_fake_rec(rec_name))
    monkeypatch.setattr(tla_mod, "_check_trace", _fake_check)

    report = tla_mod.run_verification(REPO, dummy_jar, dummy_java)
    assert "real_sigint_boot" not in recorded
    assert "real_sigint_boot" not in checked
    assert recorded == [
        "real_corrupt_json_boot",
        "clean_boot_compare_shutdown",
        "sandbox_unavailable_backoff",
        "idle_crash_clean_restart",
        "attach_job_runtime_error_backoff",
        "mid_request_crash_retry",
    ]
    assert checked == [*recorded, "negative_leaked_resource"]
    assert report.all_passed is True


def test_check_trace_requires_exact_invariant_violation_not_deadlock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    tla_mod = load_script("verify_pob_tla_traces")
    states = tla_mod._negative_leaked_resource_trace()
    spec_text, _cfg_text = tla_mod._make_trace_spec(states, check_transitions=False)
    assert "M!Next" not in spec_text

    dummy_jar = tmp_path / "tla2tools.jar"
    dummy_java = tmp_path / "java"
    monkeypatch.setattr(
        tla_mod,
        "_run_tlc",
        lambda *_a, **_k: tla_mod.TlcResult(rc=11, passed=False, states_generated=2, distinct_states=2, summary="deadlock", output="Error: Deadlock reached."),
    )
    deadlock_outcome = tla_mod._check_trace(
        dummy_java,
        dummy_jar,
        tmp_path,
        name="negative_leaked_resource",
        kind="negative",
        states=states,
        expected_conform=False,
        exception="",
        leaked_after=True,
        backed_off_after=False,
        check_transitions=False,
        expected_violation="InvNoLeakedTempDirOrJobHandle",
    )
    assert deadlock_outcome.passed is False

    monkeypatch.setattr(
        tla_mod,
        "_run_tlc",
        lambda *_a, **_k: tla_mod.TlcResult(
            rc=12,
            passed=False,
            states_generated=3,
            distinct_states=3,
            summary="invariant",
            output="Error: Invariant InvNoLeakedTempDirOrJobHandle is violated.",
        ),
    )
    inv_outcome = tla_mod._check_trace(
        dummy_java,
        dummy_jar,
        tmp_path,
        name="negative_leaked_resource",
        kind="negative",
        states=states,
        expected_conform=False,
        exception="",
        leaked_after=True,
        backed_off_after=False,
        check_transitions=False,
        expected_violation="InvNoLeakedTempDirOrJobHandle",
    )
    assert inv_outcome.passed is True


def test_run_verification_isolates_poa_temp_dirs_from_system_tmp(
    load_script: Callable[[str], ModuleType],
    tla_runtime: tuple[Path, Path],
) -> None:
    tla_jar, java_bin = tla_runtime
    tla_mod = load_script("verify_pob_tla_traces")
    peer_dir = Path(tempfile.mkdtemp(prefix="poa_pob2_peer_"))
    try:
        report = tla_mod.run_verification(REPO, tla_jar, java_bin)
        assert report.lingering_temp_dirs == []
        assert report.all_passed is True
    finally:
        shutil.rmtree(peer_dir)

    orig_clean = tla_mod._record_clean_boot_compare_shutdown

    def _leak_inside_pob_tmp(repo_root: Path) -> tuple[list[object], str, bool, bool]:
        (Path(tempfile.gettempdir()) / "poa_pob2_leak_fixed").mkdir()
        return orig_clean(repo_root)

    with mock.patch.object(tla_mod, "_record_clean_boot_compare_shutdown", side_effect=_leak_inside_pob_tmp):
        with pytest.raises(RuntimeError) as leak_exc:
            tla_mod.run_verification(REPO, tla_jar, java_bin)
    assert str(leak_exc.value) == "Lingering poa_pob2 temp dirs after run: ['poa_pob2_leak_fixed']"


def test_verify_pob_tla_traces_cli_passes(tla_runtime: tuple[Path, Path]) -> None:
    tla_jar, java_bin = tla_runtime
    proc = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--tla-jar", str(tla_jar), "--java", str(java_bin)],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    lines = proc.stdout.splitlines()
    assert "INVARIANTS_WRITABLE_OK" in lines
    assert "TLC_MODEL_OK states=128 distinct=43" in lines
    assert "NEGATIVE_TRACE_REJECTED=True" in lines
    for expected in (
        "TRACE name=real_corrupt_json_boot conforms=True passed=True rc=0 leaked=False backed_off=True",
        "TRACE name=real_sigint_boot conforms=True passed=True rc=0 leaked=False backed_off=False",
        "TRACE name=clean_boot_compare_shutdown conforms=True passed=True rc=0 leaked=False backed_off=False",
        "TRACE name=sandbox_unavailable_backoff conforms=True passed=True rc=0 leaked=False backed_off=True",
        "TRACE name=idle_crash_clean_restart conforms=True passed=True rc=0 leaked=False backed_off=False",
        "TRACE name=attach_job_runtime_error_backoff conforms=True passed=True rc=0 leaked=False backed_off=True",
        "TRACE name=mid_request_crash_retry conforms=True passed=True rc=0 leaked=False backed_off=True",
        "TRACE name=negative_leaked_resource conforms=False passed=True rc=12 leaked=True backed_off=False",
    ):
        assert expected in lines, f"missing exact trace line {expected!r} in {lines!r}"
