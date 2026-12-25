from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol, TypeGuard, runtime_checkable
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_MODULE = "PobEngineLifecycle"
CFG_INVARIANTS = (
    "TypeOK",
    "NeverRunsUnsandboxed",
    "NoLeakedTempDirOrJobHandle",
    "NoSpawnWhileBackedOff",
    "LoadedBuildAlwaysConsistent",
    "NoDead",
)
_SECTION_STOP_RE = re.compile(
    r"^(?:CONSTANT|CONSTANTS|ASSUME|EXTENDS|INSTANCE|LOCAL|THEOREM|====)\b"
    r"|^[A-Za-z_][A-Za-z0-9_]*(?:\([^)]*\))?\s*=="
)
_OP_DEF_RE = re.compile(r"(?m)^([A-Za-z_][A-Za-z0-9_]*)(?:\([^)]*\))?\s*==\s*")
_IDENT_RE = re.compile(r"(?<!\.)\b([A-Za-z_][A-Za-z0-9_]*)\b")
_PRIMED_IDENT_RE = re.compile(r"(?<!\.)\b([A-Za-z_][A-Za-z0-9_]*)\s*'")
_CFG_INV_RE = re.compile(r"^\s*INVARIANT\s+(.+)$")
_VAR_DECL_RE = re.compile(r"(?m)^\s*VARIABLES?\b")


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


@dataclass(frozen=True)
class TraceState:
    worker: str
    proc_alive: bool
    user_dir_exists: bool
    job_handle_open: bool
    sandbox_ok: bool
    sandbox_wrapped: bool
    backed_off: bool
    caller_step: str
    spawn_count: int
    loaded_build_ok: bool


@dataclass(frozen=True)
class TlcResult:
    rc: int
    passed: bool
    states_generated: int | None
    distinct_states: int | None
    summary: list[str]
    output: str


@dataclass(frozen=True)
class TraceOutcome:
    name: str
    kind: str
    expected_conform: bool
    conforms: bool
    passed: bool
    exception: str
    leaked_after: bool
    backed_off_after: bool
    state_count: int
    tlc_rc: int
    tlc_summary: list[str]


@dataclass(frozen=True)
class ModelCheckSummary:
    rc: int
    passed: bool
    states_generated: int | None
    distinct_states: int | None
    summary: list[str]


@dataclass(frozen=True)
class VerificationReport:
    invariants_writable_ok: bool
    invariants: list[str]
    tlc_model: ModelCheckSummary
    traces: list[TraceOutcome]
    negative_trace_rejected: bool
    lingering_temp_dirs: list[str]
    all_passed: bool
    elapsed_s: float


@runtime_checkable
class _EnginePublic(Protocol):
    last_error: str
    last_error_kind: str

    def available(self) -> bool: ...
    def paused_for_s(self) -> float: ...
    def compare_item(self, build_xml: str, item_text: str) -> dict[str, object] | None: ...
    def equip_item(self, build_xml: str, item_text: str, slot: str) -> dict[str, object] | None: ...
    def shutdown(self) -> None: ...


@dataclass(frozen=True)
class _DummySpec:
    cmd: list[str]
    env: dict[str, str]
    creationflags: int = 0
    preexec_fn: Callable[[], None] | None = None


@dataclass
class _ScenarioState:
    caller_step: str = "idle"
    spawn_count: int = 0
    boot_reads: int = 0
    load_reqs: int = 0
    seen_boot: bool = False
    seen_running: bool = False
    cleaned_stale: bool = False


def _empty_bool_list() -> list[bool]:
    return []


@dataclass
class _SandboxSpy:
    sandbox_ok_default: bool = True
    last_spec: _DummySpec | None = None
    spec_failed: bool = False
    spec_called_before_popen: bool = False
    popen_matched_spec: bool = False
    popen_matches: list[bool] = field(default_factory=_empty_bool_list)

    @property
    def sandbox_ok(self) -> bool:
        if self.spec_failed:
            return False
        if self.last_spec is not None:
            return True
        return self.sandbox_ok_default

    def record_spec(self, spec: _DummySpec) -> _DummySpec:
        self.last_spec = spec
        self.spec_failed = False
        self.spec_called_before_popen = True
        return spec

    def record_spec_failure(self) -> None:
        self.last_spec = None
        self.spec_failed = True
        self.spec_called_before_popen = False
        self.popen_matched_spec = False

    def record_popen(self, actual_cmd: object, actual_env: object) -> None:
        spec = self.last_spec
        matched = (
            self.spec_called_before_popen
            and spec is not None
            and actual_cmd == spec.cmd
            and actual_env is spec.env
        )
        self.popen_matched_spec = matched
        self.popen_matches.append(matched)
        self.spec_called_before_popen = False


class _QueueReader:
    def __init__(self, lines: queue.Queue[str | None]) -> None:
        self._lines = lines

    def __iter__(self) -> Iterator[str]:
        while True:
            item = self._lines.get()
            if item is None:
                return
            yield item

    def close(self) -> None:
        self._lines.put(None)


class _CallbackStdin:
    def __init__(self, on_line: Callable[[str], None]) -> None:
        self._on_line = on_line
        self._buf = ""

    def write(self, data: str) -> int:
        self._buf += data
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._on_line(line)
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        return None


class _FakeProc:
    def __init__(
        self,
        *,
        boot_line: str = '{"ready": true}\n',
        on_request: Callable[[dict[str, object], _FakeProc], None] | None = None,
    ) -> None:
        self._alive = True
        self._stdout_q: queue.Queue[str | None] = queue.Queue()
        self._stderr_q: queue.Queue[str | None] = queue.Queue()
        if boot_line:
            self._stdout_q.put(boot_line)
        self.stdout = _QueueReader(self._stdout_q)
        self.stderr = _QueueReader(self._stderr_q)
        self._on_request = on_request
        self.stdin = _CallbackStdin(self._handle_line)
        self.killed = False
        self.waited = False

    def _handle_line(self, line: str) -> None:
        if not self._alive or self._on_request is None:
            return
        parsed: object = json.loads(line)
        if _is_obj_dict(parsed):
            self._on_request({str(k): v for k, v in parsed.items()}, self)

    def emit(self, payload: dict[str, object]) -> None:
        if self._alive:
            self._stdout_q.put(json.dumps(payload) + "\n")

    def die(self) -> None:
        if self._alive:
            self._alive = False
            self._stdout_q.put(None)
            self._stderr_q.put(None)

    def poll(self) -> int | None:
        return None if self._alive else -9

    def kill(self) -> None:
        self.killed = True
        self.die()

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        self.waited = True
        return -9


def _strip_tla_comments_and_strings(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    block_depth = 0
    in_line_comment = False
    in_string = False

    while i < n:
        ch = text[i]
        nxt = text[i : i + 2]
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue
        if block_depth > 0:
            if nxt == "(*":
                block_depth += 1
                out.append("  ")
                i += 2
                continue
            if nxt == "*)":
                block_depth -= 1
                out.append("  ")
                i += 2
                continue
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue
        if in_string:
            if ch == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            if ch == '"':
                in_string = False
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue
        if nxt == "(*":
            block_depth = 1
            out.append("  ")
            i += 2
            continue
        if nxt == "\\*":
            in_line_comment = True
            out.append("  ")
            i += 2
            continue
        if ch == '"':
            in_string = True
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_declared_vars(cleaned_tla: str) -> set[str]:
    declared: set[str] = set()
    lines = cleaned_tla.splitlines()
    i = 0
    while i < len(lines):
        m = _VAR_DECL_RE.match(lines[i])
        if not m:
            i += 1
            continue
        chunks = [lines[i][m.end() :]]
        i += 1
        while i < len(lines):
            stripped = lines[i].strip()
            if stripped and _SECTION_STOP_RE.match(stripped):
                break
            chunks.append(lines[i])
            i += 1
        declared.update(_IDENT_RE.findall(" ".join(chunks)))
    return declared


def _parse_cfg_invariants(cfg_text: str) -> list[str]:
    cleaned = _strip_tla_comments_and_strings(cfg_text)
    invs: list[str] = []
    for line in cleaned.splitlines():
        m = _CFG_INV_RE.match(line)
        if m:
            invs.extend(m.group(1).split())
    return invs


def _parse_operator_bodies(cleaned_tla: str) -> dict[str, str]:
    matches = list(_OP_DEF_RE.finditer(cleaned_tla))
    bodies: dict[str, str] = {}
    for idx, match in enumerate(matches):
        name = match.group(1)
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(cleaned_tla)
        chunk = cleaned_tla[start:end]
        end_marker = chunk.find("====")
        bodies[name] = chunk[:end_marker] if end_marker != -1 else chunk
    return bodies


def find_write_dead_invariant_vars(tla_text: str, cfg_text: str) -> list[tuple[str, str]]:
    cleaned = _strip_tla_comments_and_strings(tla_text)
    declared_vars = _parse_declared_vars(cleaned)
    invariants = _parse_cfg_invariants(cfg_text)
    bodies = _parse_operator_bodies(cleaned)

    inv_set = set(invariants)
    primed_vars = {
        tok
        for op_name, body in bodies.items()
        if op_name not in inv_set
        for tok in _PRIMED_IDENT_RE.findall(body)
        if tok in declared_vars
    }

    dead: set[tuple[str, str]] = set()
    for inv in invariants:
        if inv not in bodies:
            raise ValueError(f"INVARIANT {inv} from cfg is not defined in TLA+ module")
        seen_ops: set[str] = set()
        stack = [inv]
        read_vars: set[str] = set()
        while stack:
            cur = stack.pop()
            if cur in seen_ops:
                continue
            seen_ops.add(cur)
            for tok in _IDENT_RE.findall(bodies.get(cur, "")):
                if tok in declared_vars:
                    read_vars.add(tok)
                elif tok in bodies and tok not in seen_ops:
                    stack.append(tok)
        for var in read_vars - primed_vars:
            dead.add((inv, var))
    return sorted(dead)


def _tla_bool(val: bool) -> str:
    return "TRUE" if val else "FALSE"


def _make_trace_spec(states: list[TraceState], *, check_transitions: bool = True) -> tuple[str, str]:
    items = [
        "["
        f'worker |-> "{st.worker}", '
        f"proc_alive |-> {_tla_bool(st.proc_alive)}, "
        f"user_dir_exists |-> {_tla_bool(st.user_dir_exists)}, "
        f"job_handle_open |-> {_tla_bool(st.job_handle_open)}, "
        f"sandbox_ok |-> {_tla_bool(st.sandbox_ok)}, "
        f"sandbox_wrapped |-> {_tla_bool(st.sandbox_wrapped)}, "
        f"backed_off |-> {_tla_bool(st.backed_off)}, "
        f'caller_step |-> "{st.caller_step}", '
        f"spawn_count |-> {st.spawn_count}, "
        f"loaded_build_ok |-> {_tla_bool(st.loaded_build_ok)}"
        "]"
        for st in states
    ]
    seq = "<<\n  " + ",\n  ".join(items) + "\n>>"
    trans_line = "    /\\ (M!Next \\/ UNCHANGED vars)\n" if check_transitions else ""
    tla = f"""---- MODULE TraceCheck ----
EXTENDS Integers, Sequences

Trace == {seq}

VARIABLES
    idx,
    worker,
    proc_alive,
    user_dir_exists,
    job_handle_open,
    sandbox_ok,
    sandbox_wrapped,
    backed_off,
    caller_step,
    spawn_count,
    loaded_build_ok

vars == <<worker, proc_alive, user_dir_exists, job_handle_open, sandbox_ok, sandbox_wrapped, backed_off, caller_step, spawn_count, loaded_build_ok>>

M == INSTANCE {EXPECTED_MODULE}

Assign(r) ==
    /\\ worker' = r.worker
    /\\ proc_alive' = r.proc_alive
    /\\ user_dir_exists' = r.user_dir_exists
    /\\ job_handle_open' = r.job_handle_open
    /\\ sandbox_ok' = r.sandbox_ok
    /\\ sandbox_wrapped' = r.sandbox_wrapped
    /\\ backed_off' = r.backed_off
    /\\ caller_step' = r.caller_step
    /\\ spawn_count' = r.spawn_count
    /\\ loaded_build_ok' = r.loaded_build_ok

Init ==
    /\\ idx = 1
    /\\ worker = Trace[1].worker
    /\\ proc_alive = Trace[1].proc_alive
    /\\ user_dir_exists = Trace[1].user_dir_exists
    /\\ job_handle_open = Trace[1].job_handle_open
    /\\ sandbox_ok = Trace[1].sandbox_ok
    /\\ sandbox_wrapped = Trace[1].sandbox_wrapped
    /\\ backed_off = Trace[1].backed_off
    /\\ caller_step = Trace[1].caller_step
    /\\ spawn_count = Trace[1].spawn_count
    /\\ loaded_build_ok = Trace[1].loaded_build_ok
    /\\ M!Init

Step ==
    /\\ idx < Len(Trace)
    /\\ idx' = idx + 1
    /\\ Assign(Trace[idx + 1])
{trans_line}
Done ==
    /\\ idx = Len(Trace)
    /\\ UNCHANGED <<idx, vars>>

Spec == Init /\\ [][Step \\/ Done]_<<idx, vars>>

InvTypeOK == M!TypeOK
InvNeverRunsUnsandboxed == M!NeverRunsUnsandboxed
InvNoLeakedTempDirOrJobHandle == M!NoLeakedTempDirOrJobHandle
InvNoSpawnWhileBackedOff == M!NoSpawnWhileBackedOff
InvLoadedBuildAlwaysConsistent == M!LoadedBuildAlwaysConsistent
InvNoDead == M!NoDead
====
"""
    cfg = "\n".join(
        [
            "SPECIFICATION Spec",
            "INVARIANT InvTypeOK",
            "INVARIANT InvNeverRunsUnsandboxed",
            "INVARIANT InvNoLeakedTempDirOrJobHandle",
            "INVARIANT InvNoSpawnWhileBackedOff",
            "INVARIANT InvLoadedBuildAlwaysConsistent",
            "INVARIANT InvNoDead",
            "",
        ]
    )
    return tla, cfg


def _run_tlc(java_bin: Path, tla_jar: Path, tla_dir: Path, module: str, cfg_path: Path) -> TlcResult:
    meta_dir = tla_dir / f"meta_{module}"
    meta_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            str(java_bin),
            "-XX:+UseParallelGC",
            "-cp",
            str(tla_jar),
            "tlc2.TLC",
            "-workers",
            "1",
            "-metadir",
            str(meta_dir),
            "-config",
            str(cfg_path),
            module,
        ],
        cwd=str(tla_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    combined = proc.stdout + "\n" + proc.stderr
    states_generated: int | None = None
    distinct_states: int | None = None
    counts_match = re.search(r"(\d+)\s+states generated,\s+(\d+)\s+distinct states found", combined)
    if counts_match:
        states_generated = int(counts_match.group(1))
        distinct_states = int(counts_match.group(2))
    summary = [
        ln.strip()
        for ln in combined.splitlines()
        if any(
            k in ln
            for k in (
                "Model checking completed",
                "states generated",
                "Error:",
                "violated",
                "Deadlock",
                "Invariant",
            )
        )
    ]
    return TlcResult(
        rc=proc.returncode,
        passed=proc.returncode == 0,
        states_generated=states_generated,
        distinct_states=distinct_states,
        summary=summary[:10],
        output=combined,
    )


def _snapshot(
    eng: _EnginePublic,
    worker_label: str,
    caller_step: str,
    spawn_count: int,
    spy: _SandboxSpy,
    *,
    in_equip: bool = False,
) -> TraceState:
    eng_vars = vars(eng)
    proc_obj: object = eng_vars.get("_proc")
    poll_fn: object = getattr(proc_obj, "poll", None)
    proc_alive = callable(poll_fn) and poll_fn() is None
    udir_obj: object = eng_vars.get("_user_dir")
    user_dir_exists = isinstance(udir_obj, Path) and udir_obj.exists()
    job_handle_open = eng_vars.get("_job_handle") is not None
    disabled_until: object = eng_vars.get("_disabled_until")
    backed_off = isinstance(disabled_until, (int, float)) and time.monotonic() < float(disabled_until)
    check_loaded = caller_step == "idle" or in_equip
    loaded_build_ok = (eng_vars.get("_loaded_key") is not None) if (worker_label == "running" and check_loaded) else True
    return TraceState(
        worker=worker_label,
        proc_alive=proc_alive,
        user_dir_exists=user_dir_exists,
        job_handle_open=job_handle_open,
        sandbox_ok=spy.sandbox_ok,
        sandbox_wrapped=spy.popen_matched_spec and proc_alive,
        backed_off=backed_off,
        caller_step=caller_step,
        spawn_count=spawn_count,
        loaded_build_ok=loaded_build_ok,
    )


def _import_pob_modules(repo_root: Path) -> tuple[types.ModuleType, types.ModuleType]:
    backend_dir = str((repo_root / "backend").resolve())
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    import app.pob_engine as engine_mod
    import app.security.pob_sandbox as sandbox_mod

    return engine_mod, sandbox_mod


def _new_engine(engine_mod: types.ModuleType) -> _EnginePublic:
    factory: object = vars(engine_mod).get("PobEngine")
    if not callable(factory):
        raise RuntimeError("app.pob_engine.PobEngine is not callable")
    inst: object = factory()
    if not isinstance(inst, _EnginePublic):
        raise RuntimeError("app.pob_engine.PobEngine() does not match _EnginePublic")
    return inst


def _get_exc_class(mod: types.ModuleType, name: str) -> type[BaseException]:
    val: object = getattr(mod, name)
    if isinstance(val, type) and issubclass(val, BaseException):
        return val
    raise RuntimeError(f"{mod.__name__}.{name} is not an exception class")


def _call_method(eng: _EnginePublic, name: str) -> Callable[..., object]:
    fn: object = getattr(eng, name)
    if not callable(fn):
        raise RuntimeError(f"PobEngine.{name} is not callable")
    return fn


def _create_fake_install(tmp_dir: Path) -> Path:
    install_dir = tmp_dir / "pob2"
    install_dir.mkdir(parents=True, exist_ok=True)
    (install_dir / "Launch.lua").write_text("-- dummy\n", encoding="utf-8")
    (install_dir / "Modules").mkdir(exist_ok=True)
    return install_dir


def _assert_clean_temp_dirs(created_dirs: list[Path], scenario: str) -> None:
    lingering = [str(d) for d in created_dirs if d.exists()]
    if lingering:
        raise AssertionError(f"{scenario}: lingering poa_pob2 temp dirs: {lingering}")


def _enter_common_patches(
    stack: contextlib.ExitStack,
    engine_mod: types.ModuleType,
    fake_install: Path,
    *,
    mkdtemp_tracker: list[Path],
    closed_jobs: list[int | None],
    spy: _SandboxSpy,
    spawn_spec_fn: Callable[[str, list[str]], _DummySpec],
    popen_fn: Callable[..., object],
    attach_fn: Callable[[object], int | None],
) -> None:
    real_mkdtemp = tempfile.mkdtemp

    def _track_mkdtemp(*args: object, **kwargs: object) -> str:
        prefix = kwargs.get("prefix")
        suffix = kwargs.get("suffix")
        dir_arg = kwargs.get("dir")
        if args:
            d = Path(real_mkdtemp(str(args[0])))
        else:
            d = Path(
                real_mkdtemp(
                    suffix=str(suffix) if suffix is not None else None,
                    prefix=str(prefix) if prefix is not None else None,
                    dir=str(dir_arg) if dir_arg is not None else None,
                )
            )
        mkdtemp_tracker.append(d)
        return str(d)

    def _spy_spawn_spec(exe: str, worker_args: list[str]) -> _DummySpec:
        try:
            spec = spawn_spec_fn(exe, worker_args)
        except (OSError, RuntimeError, ValueError):
            spy.record_spec_failure()
            raise
        return spy.record_spec(spec)

    def _spy_popen(*args: object, **kwargs: object) -> object:
        actual_cmd = args[0] if args else kwargs.get("args")
        actual_env = kwargs.get("env")
        spy.record_popen(actual_cmd, actual_env)
        return popen_fn(*args, **kwargs)

    mod_vars = vars(engine_mod)
    subproc_mod: object = mod_vars["subprocess"]
    tf_mod: object = mod_vars["tempfile"]
    stack.enter_context(mock.patch.object(tf_mod, "mkdtemp", side_effect=_track_mkdtemp))
    stack.enter_context(mock.patch.object(engine_mod, "find_pob2_install", return_value=fake_install))
    stack.enter_context(mock.patch.object(engine_mod, "find_luajit_library", return_value=None))
    stack.enter_context(mock.patch.object(engine_mod, "has_luajit_runtime", return_value=True))
    stack.enter_context(mock.patch.object(engine_mod, "build_linux_fs_args", return_value=[]))
    stack.enter_context(mock.patch.object(engine_mod, "sandbox_spawn_spec", side_effect=_spy_spawn_spec))
    stack.enter_context(mock.patch.object(subproc_mod, "Popen", side_effect=_spy_popen))
    stack.enter_context(mock.patch.object(engine_mod, "attach_windows_job_object", side_effect=attach_fn))
    stack.enter_context(mock.patch.object(engine_mod, "close_windows_job_object", side_effect=closed_jobs.append))


def _record_real_child_case(
    repo_root: Path,
    *,
    name: str,
    cmd: list[str],
    job_id: int,
    fire_sigint: bool,
    expect_exc_type: type[BaseException],
    expect_backed_off: bool,
) -> tuple[list[TraceState], str, bool, bool]:
    engine_mod, _ = _import_pob_modules(repo_root)
    pob_err_cls = _get_exc_class(engine_mod, "PobEngineError")
    real_popen = subprocess.Popen
    created_dirs: list[Path] = []
    closed_jobs: list[int | None] = []
    spawned_procs: list[subprocess.Popen[str]] = []
    spy = _SandboxSpy()

    with tempfile.TemporaryDirectory(prefix="poa_tla_real_") as tmp_s:
        fake_install = _create_fake_install(Path(tmp_s))
        eng = _new_engine(engine_mod)
        orig_read_json = _call_method(eng, "_read_json")
        ensure_started = _call_method(eng, "_ensure_started")
        kill_fn = _call_method(eng, "_kill")
        states: list[TraceState] = [_snapshot(eng, "stopped", "idle", 0, spy)]
        entered_read = threading.Event()
        cancel_sigint = threading.Event()
        st = _ScenarioState()

        def _wrapped_popen(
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
            proc = real_popen(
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
            spawned_procs.append(proc)
            return proc

        def _wrapped_read_json(timeout: float) -> object:
            if not st.seen_boot:
                st.seen_boot = True
                states.append(_snapshot(eng, "booting", "checked_avail", 1, spy))
                entered_read.set()
            return orig_read_json(timeout)

        def _send_sigint() -> None:
            entered_read.wait(timeout=5.0)
            if cancel_sigint.is_set():
                return
            time.sleep(0.05)
            if not cancel_sigint.is_set():
                os.kill(os.getpid(), signal.SIGINT)

        sig_thread = threading.Thread(target=_send_sigint, daemon=True) if fire_sigint else None
        exc_str = ""
        caught_exc: BaseException | None = None
        try:
            with contextlib.ExitStack() as stack:
                _enter_common_patches(
                    stack,
                    engine_mod,
                    fake_install,
                    mkdtemp_tracker=created_dirs,
                    closed_jobs=closed_jobs,
                    spy=spy,
                    spawn_spec_fn=lambda _exe, _args: _DummySpec(
                        cmd=cmd,
                        env={
                            "PATH": os.environ.get("PATH", os.defpath),
                            "POA_TRACE_SANDBOX_MARKER": "1",
                        },
                    ),
                    popen_fn=_wrapped_popen,
                    attach_fn=lambda _proc: job_id,
                )
                stack.enter_context(mock.patch.object(eng, "_read_json", side_effect=_wrapped_read_json))
                if not eng.available():
                    raise AssertionError(f"{name}: engine reported unavailable before boot")
                states.append(_snapshot(eng, "stopped", "checked_avail", 0, spy))
                if sig_thread is not None:
                    sig_thread.start()
                ensure_started()
        except (KeyboardInterrupt, pob_err_cls, ValueError) as exc:
            caught_exc = exc
            exc_str = f"{type(exc).__name__}: {exc}"
        finally:
            cancel_sigint.set()
            entered_read.set()
            if sig_thread is not None:
                sig_thread.join(timeout=2.0)
            end_state = _snapshot(eng, "boot_failed", "idle", 1, spy)
            states.append(end_state)
            kill_fn()
            for sp in spawned_procs:
                if sp.poll() is None:
                    sp.kill()
                    sp.wait(timeout=2.0)
                for pipe in (sp.stdin, sp.stdout, sp.stderr):
                    if isinstance(pipe, io.TextIOBase) and not pipe.closed:
                        pipe.close()

    if spy.popen_matches != [True]:
        raise AssertionError(f"{name}: unexpected sandbox Popen matches: {spy.popen_matches}")
    if caught_exc is None or not isinstance(caught_exc, expect_exc_type):
        raise AssertionError(f"{name}: expected {expect_exc_type.__name__}, got {exc_str!r}")
    leaked = end_state.proc_alive or end_state.user_dir_exists or end_state.job_handle_open
    if leaked:
        raise AssertionError(f"{name}: leaked resource after exception: {end_state}")
    if end_state.backed_off != expect_backed_off:
        raise AssertionError(f"{name}: expected backed_off={expect_backed_off}, got {end_state.backed_off}")
    _assert_clean_temp_dirs(created_dirs, name)
    for sp in spawned_procs:
        if sp.poll() is None:
            raise AssertionError(f"{name}: lingering child pid={sp.pid}")
    return states, exc_str, leaked, end_state.backed_off


def _record_clean_boot_compare_shutdown(repo_root: Path) -> tuple[list[TraceState], str, bool, bool]:
    engine_mod, _ = _import_pob_modules(repo_root)
    created_dirs: list[Path] = []
    closed_jobs: list[int | None] = []
    procs: list[_FakeProc] = []
    spy = _SandboxSpy()
    updated_xml = "<PathOfBuilding2><Updated/></PathOfBuilding2>"
    build_xml = "<PathOfBuilding2/>"
    item_text = "Item Class: Rings\nRarity: Rare\nTest Ring\n"

    def _on_req(payload: dict[str, object], proc: _FakeProc) -> None:
        op = payload.get("op")
        if op == "load":
            proc.emit({"ok": True})
        elif op == "compare":
            proc.emit({"ok": True, "slots": []})
        elif op == "equip":
            proc.emit({"ok": True, "xml": updated_xml, "stats": {}})

    def _popen(*_a: object, **_k: object) -> _FakeProc:
        p = _FakeProc(on_request=_on_req)
        procs.append(p)
        return p

    with tempfile.TemporaryDirectory(prefix="poa_tla_fake_") as tmp_s:
        fake_install = _create_fake_install(Path(tmp_s))
        eng = _new_engine(engine_mod)
        orig_read_json = _call_method(eng, "_read_json")
        orig_request = _call_method(eng, "_request")
        states: list[TraceState] = [_snapshot(eng, "stopped", "idle", 0, spy)]
        st = _ScenarioState()

        def _wrapped_read_json(timeout: float) -> object:
            if not st.seen_boot:
                st.seen_boot = True
                states.append(_snapshot(eng, "booting", st.caller_step, st.spawn_count, spy))
            return orig_read_json(timeout)

        def _wrapped_request(payload: dict[str, object], timeout: float) -> object:
            if not st.seen_running:
                st.seen_running = True
                states.append(_snapshot(eng, "running", st.caller_step, st.spawn_count, spy))
            if payload.get("op") == "equip":
                states.append(_snapshot(eng, "running", st.caller_step, st.spawn_count, spy, in_equip=True))
            return orig_request(payload, timeout)

        def _attach(_proc: object) -> int:
            st.spawn_count += 1
            return 41 + st.spawn_count

        with contextlib.ExitStack() as stack:
            _enter_common_patches(
                stack,
                engine_mod,
                fake_install,
                mkdtemp_tracker=created_dirs,
                closed_jobs=closed_jobs,
                spy=spy,
                spawn_spec_fn=lambda _exe, _args: _DummySpec(
                    cmd=["python", "worker.py"],
                    env={"POA_TRACE_SANDBOX_MARKER": "1"},
                ),
                popen_fn=_popen,
                attach_fn=_attach,
            )
            stack.enter_context(mock.patch.object(eng, "_read_json", side_effect=_wrapped_read_json))
            stack.enter_context(mock.patch.object(eng, "_request", side_effect=_wrapped_request))
            if not eng.available():
                raise AssertionError("clean_boot_compare_shutdown: engine unavailable")
            st.caller_step = "checked_avail"
            st.spawn_count = 0
            states.append(_snapshot(eng, "stopped", st.caller_step, st.spawn_count, spy))
            cmp_res = eng.compare_item(build_xml, item_text)
            if cmp_res is None or not cmp_res.get("ok"):
                raise AssertionError(f"clean_boot_compare_shutdown: compare failed: {cmp_res}")
            st.caller_step = "idle"
            states.append(_snapshot(eng, "running", st.caller_step, st.spawn_count, spy))

            if not eng.available():
                raise AssertionError("clean_boot_compare_shutdown: engine unavailable before equip")
            st.caller_step = "checked_avail"
            st.spawn_count = 0
            states.append(_snapshot(eng, "running", st.caller_step, st.spawn_count, spy))
            eq_res = eng.equip_item(build_xml, item_text, "Ring 1")
            if eq_res is None or eq_res.get("xml") != updated_xml:
                raise AssertionError(f"clean_boot_compare_shutdown: equip failed: {eq_res}")
            st.caller_step = "idle"
            states.append(_snapshot(eng, "running", st.caller_step, st.spawn_count, spy))

            eng.shutdown()
            end_state = _snapshot(eng, "stopped", st.caller_step, st.spawn_count, spy)
            states.append(end_state)

    if spy.popen_matches != [True]:
        raise AssertionError(f"clean_boot_compare_shutdown: unexpected sandbox Popen matches: {spy.popen_matches}")
    if closed_jobs != [42]:
        raise AssertionError(f"clean_boot_compare_shutdown: unexpected closed_jobs={closed_jobs}")
    if any(p.poll() is None for p in procs):
        raise AssertionError("clean_boot_compare_shutdown: fake proc still alive")
    _assert_clean_temp_dirs(created_dirs, "clean_boot_compare_shutdown")
    leaked = end_state.proc_alive or end_state.user_dir_exists or end_state.job_handle_open
    return states, "", leaked, end_state.backed_off


def _record_sandbox_unavailable_backoff(repo_root: Path) -> tuple[list[TraceState], str, bool, bool]:
    engine_mod, sandbox_mod = _import_pob_modules(repo_root)
    sandbox_err_cls = _get_exc_class(sandbox_mod, "PobSandboxUnavailableError")
    created_dirs: list[Path] = []
    closed_jobs: list[int | None] = []
    spy = _SandboxSpy(sandbox_ok_default=False)

    def _boom_spec(_exe: str, _args: list[str]) -> _DummySpec:
        raise sandbox_err_cls("sandbox unavailable")

    def _unused_popen(*_a: object, **_k: object) -> _FakeProc:
        raise AssertionError("Popen must not run when sandbox_spawn_spec fails")

    with tempfile.TemporaryDirectory(prefix="poa_tla_fake_") as tmp_s:
        fake_install = _create_fake_install(Path(tmp_s))
        eng = _new_engine(engine_mod)
        states: list[TraceState] = [_snapshot(eng, "stopped", "idle", 0, spy)]
        with contextlib.ExitStack() as stack:
            _enter_common_patches(
                stack,
                engine_mod,
                fake_install,
                mkdtemp_tracker=created_dirs,
                closed_jobs=closed_jobs,
                spy=spy,
                spawn_spec_fn=_boom_spec,
                popen_fn=_unused_popen,
                attach_fn=lambda _proc: 99,
            )
            if not eng.available():
                raise AssertionError("sandbox_unavailable_backoff: engine unexpectedly paused")
            states.append(_snapshot(eng, "stopped", "checked_avail", 0, spy))
            res = eng.compare_item("<PathOfBuilding2/>", "Item Class: Rings\nRarity: Rare\nTest\n")
            if res is not None:
                raise AssertionError(f"sandbox_unavailable_backoff: expected None, got {res}")
            end_state = _snapshot(eng, "boot_failed", "idle", 0, spy)
            states.append(end_state)

    if not spy.spec_failed or spy.popen_matches:
        raise AssertionError(
            f"sandbox_unavailable_backoff: expected spec failure and no Popen, got {spy.spec_failed}, {spy.popen_matches}"
        )
    if not end_state.backed_off or eng.paused_for_s() <= 0:
        raise AssertionError("sandbox_unavailable_backoff: expected backed_off=True")
    _assert_clean_temp_dirs(created_dirs, "sandbox_unavailable_backoff")
    leaked = end_state.proc_alive or end_state.user_dir_exists or end_state.job_handle_open
    return states, eng.last_error, leaked, end_state.backed_off


def _record_idle_crash_clean_restart(repo_root: Path) -> tuple[list[TraceState], str, bool, bool]:
    engine_mod, _ = _import_pob_modules(repo_root)
    created_dirs: list[Path] = []
    closed_jobs: list[int | None] = []
    procs: list[_FakeProc] = []
    spy = _SandboxSpy()

    def _on_req(payload: dict[str, object], proc: _FakeProc) -> None:
        if payload.get("op") == "load":
            proc.emit({"ok": True})
        elif payload.get("op") == "compare":
            proc.emit({"ok": True, "slots": []})

    def _popen(*_a: object, **_k: object) -> _FakeProc:
        p = _FakeProc(on_request=_on_req)
        procs.append(p)
        return p

    with tempfile.TemporaryDirectory(prefix="poa_tla_fake_") as tmp_s:
        fake_install = _create_fake_install(Path(tmp_s))
        eng = _new_engine(engine_mod)
        orig_read_json = _call_method(eng, "_read_json")
        orig_request = _call_method(eng, "_request")
        orig_kill = _call_method(eng, "_kill")
        states: list[TraceState] = [_snapshot(eng, "stopped", "idle", 0, spy)]
        st = _ScenarioState()

        def _wrapped_read_json(timeout: float) -> object:
            if st.boot_reads < len(procs):
                st.boot_reads += 1
                states.append(_snapshot(eng, "booting", st.caller_step, st.spawn_count, spy))
            return orig_read_json(timeout)

        def _wrapped_request(payload: dict[str, object], timeout: float) -> object:
            if payload.get("op") == "load" and st.load_reqs < len(procs):
                st.load_reqs += 1
                states.append(_snapshot(eng, "running", st.caller_step, st.spawn_count, spy))
            return orig_request(payload, timeout)

        def _wrapped_kill() -> None:
            orig_kill()
            if not st.cleaned_stale and st.caller_step == "checked_avail":
                st.cleaned_stale = True
                states.append(_snapshot(eng, "stopped", st.caller_step, st.spawn_count, spy))

        def _attach(_proc: object) -> int:
            st.spawn_count += 1
            return 41 + len(procs)

        with contextlib.ExitStack() as stack:
            _enter_common_patches(
                stack,
                engine_mod,
                fake_install,
                mkdtemp_tracker=created_dirs,
                closed_jobs=closed_jobs,
                spy=spy,
                spawn_spec_fn=lambda _exe, _args: _DummySpec(
                    cmd=["python", "worker.py"],
                    env={"POA_TRACE_SANDBOX_MARKER": "1"},
                ),
                popen_fn=_popen,
                attach_fn=_attach,
            )
            stack.enter_context(mock.patch.object(eng, "_read_json", side_effect=_wrapped_read_json))
            stack.enter_context(mock.patch.object(eng, "_request", side_effect=_wrapped_request))
            stack.enter_context(mock.patch.object(eng, "_kill", side_effect=_wrapped_kill))
            st.caller_step = "checked_avail"
            states.append(_snapshot(eng, "stopped", st.caller_step, st.spawn_count, spy))
            first = eng.compare_item("<PathOfBuilding2/>", "Item Class: Rings\nRarity: Rare\nTest\n")
            if first is None or not first.get("ok"):
                raise AssertionError(f"idle_crash_clean_restart: first compare failed: {first}")
            st.caller_step = "idle"
            states.append(_snapshot(eng, "running", st.caller_step, st.spawn_count, spy))

            procs[0].die()
            states.append(_snapshot(eng, "crashed_idle", st.caller_step, st.spawn_count, spy))

            if not eng.available():
                raise AssertionError("idle_crash_clean_restart: engine unavailable after idle crash")
            st.caller_step = "checked_avail"
            st.spawn_count = 0
            states.append(_snapshot(eng, "crashed_idle", st.caller_step, st.spawn_count, spy))

            second = eng.compare_item("<PathOfBuilding2/>", "Item Class: Rings\nRarity: Rare\nTest\n")
            if second is None or not second.get("ok"):
                raise AssertionError(f"idle_crash_clean_restart: restart compare failed: {second}")
            st.caller_step = "idle"
            states.append(_snapshot(eng, "running", st.caller_step, st.spawn_count, spy))

            eng.shutdown()
            end_state = _snapshot(eng, "stopped", st.caller_step, st.spawn_count, spy)
            states.append(end_state)

    if spy.popen_matches != [True, True]:
        raise AssertionError(f"idle_crash_clean_restart: unexpected sandbox Popen matches: {spy.popen_matches}")
    if not st.cleaned_stale:
        raise AssertionError("idle_crash_clean_restart: stale resources were not cleaned before restart")
    if closed_jobs != [42, 43]:
        raise AssertionError(f"idle_crash_clean_restart: expected closed_jobs=[42, 43], got {closed_jobs}")
    _assert_clean_temp_dirs(created_dirs, "idle_crash_clean_restart")
    leaked = end_state.proc_alive or end_state.user_dir_exists or end_state.job_handle_open
    return states, "", leaked, end_state.backed_off


def _record_attach_job_runtime_error_backoff(repo_root: Path) -> tuple[list[TraceState], str, bool, bool]:
    engine_mod, _ = _import_pob_modules(repo_root)
    created_dirs: list[Path] = []
    closed_jobs: list[int | None] = []
    procs: list[_FakeProc] = []
    spy = _SandboxSpy()

    def _popen(*_a: object, **_k: object) -> _FakeProc:
        p = _FakeProc(boot_line="")
        procs.append(p)
        return p

    def _boom_attach(_proc: object) -> int:
        raise RuntimeError("unexpected job object bug")

    with tempfile.TemporaryDirectory(prefix="poa_tla_fake_") as tmp_s:
        fake_install = _create_fake_install(Path(tmp_s))
        eng = _new_engine(engine_mod)
        states: list[TraceState] = [_snapshot(eng, "stopped", "idle", 0, spy)]
        with contextlib.ExitStack() as stack:
            _enter_common_patches(
                stack,
                engine_mod,
                fake_install,
                mkdtemp_tracker=created_dirs,
                closed_jobs=closed_jobs,
                spy=spy,
                spawn_spec_fn=lambda _exe, _args: _DummySpec(
                    cmd=["python", "worker.py"],
                    env={"POA_TRACE_SANDBOX_MARKER": "1"},
                ),
                popen_fn=_popen,
                attach_fn=_boom_attach,
            )
            if not eng.available():
                raise AssertionError("attach_job_runtime_error_backoff: engine unavailable")
            states.append(_snapshot(eng, "stopped", "checked_avail", 0, spy))
            res = eng.compare_item("<PathOfBuilding2/>", "Item Class: Rings\nRarity: Rare\nTest\n")
            if res is not None:
                raise AssertionError(f"attach_job_runtime_error_backoff: expected None, got {res}")
            end_state = _snapshot(eng, "stopped", "idle", 0, spy)
            states.append(end_state)

    if spy.popen_matches != [True]:
        raise AssertionError(
            f"attach_job_runtime_error_backoff: unexpected sandbox Popen matches: {spy.popen_matches}"
        )
    if len(procs) != 1 or not procs[0].killed or not procs[0].waited:
        raise AssertionError("attach_job_runtime_error_backoff: spawned process was not killed and waited")
    if not closed_jobs or any(handle is not None for handle in closed_jobs):
        raise AssertionError(f"attach_job_runtime_error_backoff: unexpected closed_jobs={closed_jobs}")
    if not end_state.backed_off or eng.paused_for_s() <= 0:
        raise AssertionError("attach_job_runtime_error_backoff: expected backed_off=True")
    _assert_clean_temp_dirs(created_dirs, "attach_job_runtime_error_backoff")
    leaked = end_state.proc_alive or end_state.user_dir_exists or end_state.job_handle_open
    return states, eng.last_error, leaked, end_state.backed_off


def _record_mid_request_crash_retry(repo_root: Path) -> tuple[list[TraceState], str, bool, bool]:
    engine_mod, _ = _import_pob_modules(repo_root)
    created_dirs: list[Path] = []
    closed_jobs: list[int | None] = []
    procs: list[_FakeProc] = []
    spy = _SandboxSpy()

    def _on_req(payload: dict[str, object], proc: _FakeProc) -> None:
        if payload.get("op") == "load":
            proc.die()

    def _popen(*_a: object, **_k: object) -> _FakeProc:
        p = _FakeProc(on_request=_on_req)
        procs.append(p)
        return p

    with tempfile.TemporaryDirectory(prefix="poa_tla_fake_") as tmp_s:
        fake_install = _create_fake_install(Path(tmp_s))
        eng = _new_engine(engine_mod)
        orig_read_json = _call_method(eng, "_read_json")
        orig_request = _call_method(eng, "_request")
        orig_kill = _call_method(eng, "_kill")
        states: list[TraceState] = [_snapshot(eng, "stopped", "idle", 0, spy)]
        st = _ScenarioState()

        def _wrapped_read_json(timeout: float) -> object:
            if st.boot_reads < len(procs):
                st.boot_reads += 1
                states.append(_snapshot(eng, "booting", st.caller_step, st.spawn_count, spy))
            return orig_read_json(timeout)

        def _wrapped_request(payload: dict[str, object], timeout: float) -> object:
            if payload.get("op") == "load" and st.load_reqs < len(procs):
                st.load_reqs += 1
                states.append(_snapshot(eng, "running", st.caller_step, st.spawn_count, spy))
            return orig_request(payload, timeout)

        def _wrapped_kill() -> None:
            orig_kill()
            if st.spawn_count == 1:
                st.caller_step = "retrying"
                states.append(_snapshot(eng, "stopped", st.caller_step, st.spawn_count, spy))

        def _attach(_proc: object) -> int:
            st.spawn_count += 1
            return 41 + st.spawn_count

        with contextlib.ExitStack() as stack:
            _enter_common_patches(
                stack,
                engine_mod,
                fake_install,
                mkdtemp_tracker=created_dirs,
                closed_jobs=closed_jobs,
                spy=spy,
                spawn_spec_fn=lambda _exe, _args: _DummySpec(
                    cmd=["python", "worker.py"],
                    env={"POA_TRACE_SANDBOX_MARKER": "1"},
                ),
                popen_fn=_popen,
                attach_fn=_attach,
            )
            stack.enter_context(mock.patch.object(eng, "_read_json", side_effect=_wrapped_read_json))
            stack.enter_context(mock.patch.object(eng, "_request", side_effect=_wrapped_request))
            stack.enter_context(mock.patch.object(eng, "_kill", side_effect=_wrapped_kill))
            st.caller_step = "checked_avail"
            states.append(_snapshot(eng, "stopped", st.caller_step, st.spawn_count, spy))
            res = eng.compare_item("<PathOfBuilding2/>", "Item Class: Rings\nRarity: Rare\nTest\n")
            if res is not None:
                raise AssertionError(f"mid_request_crash_retry: expected None, got {res}")
            st.caller_step = "idle"
            end_state = _snapshot(eng, "stopped", st.caller_step, st.spawn_count, spy)
            states.append(end_state)

    if spy.popen_matches != [True, True]:
        raise AssertionError(f"mid_request_crash_retry: unexpected sandbox Popen matches: {spy.popen_matches}")
    if st.spawn_count != 2 or len(procs) != 2:
        raise AssertionError(f"mid_request_crash_retry: expected 2 spawn attempts, got {st.spawn_count}")
    if closed_jobs != [42, 43]:
        raise AssertionError(f"mid_request_crash_retry: expected closed_jobs=[42, 43], got {closed_jobs}")
    if not end_state.backed_off or eng.paused_for_s() <= 0:
        raise AssertionError("mid_request_crash_retry: expected backed_off=True after two failures")
    _assert_clean_temp_dirs(created_dirs, "mid_request_crash_retry")
    leaked = end_state.proc_alive or end_state.user_dir_exists or end_state.job_handle_open
    return states, eng.last_error, leaked, end_state.backed_off


def _negative_leaked_resource_trace() -> list[TraceState]:
    return [
        TraceState("stopped", False, False, False, True, False, False, "idle", 0, True),
        TraceState("stopped", False, False, False, True, False, False, "checked_avail", 0, True),
        TraceState("boot_failed", True, True, True, True, True, False, "idle", 1, True),
    ]


def _check_trace(
    java_bin: Path,
    tla_jar: Path,
    tla_dir: Path,
    *,
    name: str,
    kind: str,
    states: list[TraceState],
    expected_conform: bool,
    exception: str,
    leaked_after: bool,
    backed_off_after: bool,
    check_transitions: bool = True,
    expected_violation: str | None = None,
) -> TraceOutcome:
    tla_txt, cfg_txt = _make_trace_spec(states, check_transitions=check_transitions)
    (tla_dir / "TraceCheck.tla").write_text(tla_txt, encoding="utf-8")
    cfg_path = tla_dir / "TraceCheck.cfg"
    cfg_path.write_text(cfg_txt, encoding="utf-8")
    res = _run_tlc(java_bin, tla_jar, tla_dir, "TraceCheck", cfg_path)
    meta_dir = tla_dir / "meta_TraceCheck"
    if meta_dir.exists():
        shutil.rmtree(meta_dir)
    if expected_conform:
        passed = res.passed
    elif expected_violation is not None:
        passed = (
            (not res.passed)
            and (f"Invariant {expected_violation} is violated" in res.output)
            and ("Deadlock" not in res.output)
        )
    else:
        passed = (not res.passed) and (
            "NoLeakedTempDirOrJobHandle" in res.output or "Deadlock" in res.output
        )
    return TraceOutcome(
        name=name,
        kind=kind,
        expected_conform=expected_conform,
        conforms=res.passed,
        passed=passed,
        exception=exception,
        leaked_after=leaked_after,
        backed_off_after=backed_off_after,
        state_count=len(states),
        tlc_rc=res.rc,
        tlc_summary=res.summary,
    )


def _existing_poa_temp_dirs(tmp_root: Path) -> set[str]:
    if not tmp_root.is_dir():
        return set()
    return {p.name for p in tmp_root.glob("poa_pob2_*")}


def run_verification(repo_root: Path, tla_jar: Path, java_bin: Path) -> VerificationReport:
    t0 = time.monotonic()
    engine_mod, _ = _import_pob_modules(repo_root)
    pob_err_cls = _get_exc_class(engine_mod, "PobEngineError")
    spec_src = repo_root / "formal" / f"{EXPECTED_MODULE}.tla"
    cfg_src = repo_root / "formal" / f"{EXPECTED_MODULE}.cfg"
    if not spec_src.is_file() or not cfg_src.is_file():
        raise FileNotFoundError(f"Missing {spec_src} or {cfg_src}")

    tla_text = spec_src.read_text(encoding="utf-8")
    cfg_text = cfg_src.read_text(encoding="utf-8")
    dead_vars = find_write_dead_invariant_vars(tla_text, cfg_text)
    if dead_vars:
        details = "; ".join(f"{inv}->{var}" for inv, var in dead_vars)
        raise RuntimeError(f"WRITE_DEAD_INVARIANT: {details}")

    with tempfile.TemporaryDirectory(prefix="poa_tla_") as tmp_s:
        tla_dir = Path(tmp_s)
        spec_copy = tla_dir / f"{EXPECTED_MODULE}.tla"
        cfg_copy = tla_dir / f"{EXPECTED_MODULE}.cfg"
        spec_copy.write_text(tla_text, encoding="utf-8")
        cfg_copy.write_text(cfg_text, encoding="utf-8")

        model_res = _run_tlc(java_bin, tla_jar, tla_dir, EXPECTED_MODULE, cfg_copy)
        if not model_res.passed:
            raise RuntimeError(f"TLC model check failed rc={model_res.rc}: {model_res.summary}")

        bad_json_cmd = [
            sys.executable,
            "-c",
            "import sys, time; sys.stdout.write('{not json\\n'); sys.stdout.flush(); time.sleep(10)",
        ]
        sleep_cmd = [sys.executable, "-c", "import time; time.sleep(15)"]

        pob_tmp = tla_dir / "pob_tmp"
        pob_tmp.mkdir()
        before_tmp = _existing_poa_temp_dirs(pob_tmp)
        old_env = {k: os.environ.get(k) for k in ("TMPDIR", "TEMP", "TMP")}
        old_tempdir = tempfile.tempdir
        for k in ("TMPDIR", "TEMP", "TMP"):
            os.environ[k] = str(pob_tmp)
        tempfile.tempdir = str(pob_tmp)

        cases: list[tuple[str, str, list[TraceState], bool, str, bool, bool]] = []
        try:
            s, exc, leaked, backed_off = _record_real_child_case(
                repo_root,
                name="real_corrupt_json_boot",
                cmd=bad_json_cmd,
                job_id=42,
                fire_sigint=False,
                expect_exc_type=pob_err_cls,
                expect_backed_off=True,
            )
            cases.append(("real_corrupt_json_boot", "real_subprocess", s, True, exc, leaked, backed_off))

            if sys.platform != "win32":
                s, exc, leaked, backed_off = _record_real_child_case(
                    repo_root,
                    name="real_sigint_boot",
                    cmd=sleep_cmd,
                    job_id=77,
                    fire_sigint=True,
                    expect_exc_type=KeyboardInterrupt,
                    expect_backed_off=False,
                )
                cases.append(("real_sigint_boot", "real_subprocess", s, True, exc, leaked, backed_off))

            for name, recorder in (
                ("clean_boot_compare_shutdown", _record_clean_boot_compare_shutdown),
                ("sandbox_unavailable_backoff", _record_sandbox_unavailable_backoff),
                ("idle_crash_clean_restart", _record_idle_crash_clean_restart),
                ("attach_job_runtime_error_backoff", _record_attach_job_runtime_error_backoff),
                ("mid_request_crash_retry", _record_mid_request_crash_retry),
            ):
                s, exc, leaked, backed_off = recorder(repo_root)
                cases.append((name, "fake_proc", s, True, exc, leaked, backed_off))
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            tempfile.tempdir = old_tempdir

        new_leaked_dirs = sorted(_existing_poa_temp_dirs(pob_tmp) - before_tmp)
        if new_leaked_dirs:
            raise RuntimeError(f"Lingering poa_pob2 temp dirs after run: {new_leaked_dirs}")

        cases.append(
            ("negative_leaked_resource", "negative", _negative_leaked_resource_trace(), False, "", True, False)
        )

        outcomes: list[TraceOutcome] = []
        neg_rejected = False
        for name, kind, states, expected_conform, exc, leaked, backed_off in cases:
            is_neg = name == "negative_leaked_resource"
            outcome = _check_trace(
                java_bin,
                tla_jar,
                tla_dir,
                name=name,
                kind=kind,
                states=states,
                expected_conform=expected_conform,
                exception=exc,
                leaked_after=leaked,
                backed_off_after=backed_off,
                check_transitions=not is_neg,
                expected_violation="InvNoLeakedTempDirOrJobHandle" if is_neg else None,
            )
            outcomes.append(outcome)
            if name == "negative_leaked_resource":
                neg_rejected = outcome.passed

    return VerificationReport(
        invariants_writable_ok=True,
        invariants=list(CFG_INVARIANTS),
        tlc_model=ModelCheckSummary(
            rc=model_res.rc,
            passed=model_res.passed,
            states_generated=model_res.states_generated,
            distinct_states=model_res.distinct_states,
            summary=model_res.summary,
        ),
        traces=outcomes,
        negative_trace_rejected=neg_rejected,
        lingering_temp_dirs=new_leaked_dirs,
        all_passed=all(o.passed for o in outcomes) and neg_rejected,
        elapsed_s=round(time.monotonic() - t0, 2),
    )


def main() -> int:
    env_jar = os.environ.get("TLA2TOOLS", "")
    env_java_raw = os.environ.get("JAVA") or shutil.which("java")
    env_java = Path(env_java_raw) if env_java_raw else None
    parser = argparse.ArgumentParser(description="Verify PobEngineLifecycle.tla with TLC and live PobEngine traces.")
    parser.add_argument("--tla-jar", type=Path, default=Path(env_jar) if env_jar else None)
    parser.add_argument("--java", type=Path, default=env_java)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    tla_jar: object = args.tla_jar
    java_arg: object = args.java
    root_arg: object = args.root
    json_out_arg: object = args.json_out

    if not isinstance(tla_jar, Path) or not tla_jar.is_file():
        print("ERROR: missing TLC jar (pass --tla-jar or set TLA2TOOLS to an existing file)", file=sys.stderr)
        return 2
    if not isinstance(java_arg, Path):
        print("ERROR: missing java executable (pass --java or set JAVA or add java to PATH)", file=sys.stderr)
        return 2
    found = shutil.which(str(java_arg))
    java_path = Path(found) if found else (java_arg if java_arg.is_file() else None)
    if java_path is None:
        print(f"ERROR: java executable not found: {java_arg}", file=sys.stderr)
        return 2
    repo_root = root_arg.resolve() if isinstance(root_arg, Path) else REPO_ROOT

    try:
        report = run_verification(repo_root, tla_jar.resolve(), java_path)
    except (AssertionError, FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"VERIFY_FAIL: {exc}", file=sys.stderr)
        return 1

    if isinstance(json_out_arg, Path):
        json_out_arg.parent.mkdir(parents=True, exist_ok=True)
        json_out_arg.write_text(json.dumps(asdict(report), indent=2) + "\n", encoding="utf-8")

    print("INVARIANTS_WRITABLE_OK")
    print(f"TLC_MODEL_OK states={report.tlc_model.states_generated} distinct={report.tlc_model.distinct_states}")
    for item in report.traces:
        print(
            f"TRACE name={item.name} conforms={item.conforms} passed={item.passed} "
            f"rc={item.tlc_rc} leaked={item.leaked_after} backed_off={item.backed_off_after}"
        )
    print(f"NEGATIVE_TRACE_REJECTED={report.negative_trace_rejected}")
    print(f"ELAPSED_S={report.elapsed_s}")
    return 0 if report.all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
