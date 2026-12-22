"""OS-level isolation for the Path of Building 2 LuaJIT worker process."""

from __future__ import annotations

import ctypes
import resource
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.security.env_scrub import minimal_worker_env

PR_SET_NO_NEW_PRIVS = 38
WORKER_CPU_LIMIT_S = 60
WORKER_FSIZE_LIMIT_BYTES = 10 * 1024 * 1024
WORKER_NOFILE_LIMIT = 256

JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100


class PobSandboxUnavailableError(RuntimeError):
    """Raised when the required OS sandbox cannot be configured (fail closed)."""


@dataclass(frozen=True)
class SandboxSpawnSpec:
    """Parameters passed to subprocess.Popen to spawn a sandboxed PoB2 worker."""

    cmd: list[str]
    env: dict[str, str]
    creationflags: int
    preexec_fn: Callable[[], None] | None


def _apply_posix_hardening() -> None:
    """Drop privilege-escalation capability and enforce CPU/file/FD limits in the child."""
    libc = ctypes.CDLL(None)
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError("prctl(PR_SET_NO_NEW_PRIVS) failed")
    resource.setrlimit(resource.RLIMIT_CPU, (WORKER_CPU_LIMIT_S, WORKER_CPU_LIMIT_S))
    resource.setrlimit(resource.RLIMIT_FSIZE, (WORKER_FSIZE_LIMIT_BYTES, WORKER_FSIZE_LIMIT_BYTES))
    resource.setrlimit(resource.RLIMIT_NOFILE, (WORKER_NOFILE_LIMIT, WORKER_NOFILE_LIMIT))


def sandbox_spawn_spec(python_exe: str, worker_args: Sequence[str]) -> SandboxSpawnSpec:
    """Build a fail-closed OS sandbox spawn specification for the current platform."""
    env = minimal_worker_env()
    if sys.platform == "win32":
        create_no_window = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return SandboxSpawnSpec(
            cmd=[python_exe, *worker_args],
            env=env,
            creationflags=create_no_window,
            preexec_fn=None,
        )

    if sys.platform.startswith("linux"):
        unshare_bin = shutil.which("unshare")
        if not unshare_bin:
            raise PobSandboxUnavailableError(
                "PoB2 sandbox requires util-linux 'unshare' on Linux (refusing unsandboxed execution)."
            )
        return SandboxSpawnSpec(
            cmd=[unshare_bin, "--user", "--net", "--map-current-user", "--", python_exe, *worker_args],
            env=env,
            creationflags=0,
            preexec_fn=_apply_posix_hardening,
        )

    return SandboxSpawnSpec(
        cmd=[python_exe, *worker_args],
        env=env,
        creationflags=0,
        preexec_fn=_apply_posix_hardening,
    )


def attach_windows_job_object(proc: subprocess.Popen[str]) -> int | None:
    """Bind a Windows child process to a kill-on-close, single-process Job Object."""
    if sys.platform != "win32":
        return None
    kernel32 = getattr(ctypes, "windll", None)
    if kernel32 is None:
        raise PobSandboxUnavailableError("Windows kernel32 API unavailable for Job Object sandbox.")
    k32 = kernel32.kernel32
    job_handle = int(k32.CreateJobObjectW(None, None) or 0)
    if not job_handle:
        raise PobSandboxUnavailableError("CreateJobObjectW failed for PoB2 sandbox.")

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    info = _ExtendedLimits()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
    info.BasicLimitInformation.ActiveProcessLimit = 1
    ok = int(k32.SetInformationJobObject(job_handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)))
    if not ok:
        k32.CloseHandle(job_handle)
        raise PobSandboxUnavailableError("SetInformationJobObject failed for PoB2 sandbox.")

    proc_handle = int(k32.OpenProcess(PROCESS_TERMINATE | PROCESS_SET_QUOTA, False, proc.pid) or 0)
    if not proc_handle:
        k32.CloseHandle(job_handle)
        raise PobSandboxUnavailableError("OpenProcess failed when assigning PoB2 worker to Job Object.")
    try:
        assigned = int(k32.AssignProcessToJobObject(job_handle, proc_handle))
    finally:
        k32.CloseHandle(proc_handle)
    if not assigned:
        k32.CloseHandle(job_handle)
        raise PobSandboxUnavailableError("AssignProcessToJobObject failed for PoB2 worker.")
    return job_handle


def close_windows_job_object(job_handle: int | None) -> None:
    """Close a Job Object handle (kills the assigned process on Windows)."""
    if sys.platform != "win32" or not job_handle:
        return
    kernel32 = getattr(ctypes, "windll", None)
    if kernel32 is not None:
        kernel32.kernel32.CloseHandle(job_handle)


def spawn_sandboxed_worker(
    python_exe: str,
    worker_args: Sequence[str],
    *,
    cwd: str,
) -> tuple[subprocess.Popen[str], int | None]:
    """Spawn worker.py under OS isolation and fail closed if sandbox setup fails."""
    spec = sandbox_spawn_spec(python_exe, worker_args)
    proc = subprocess.Popen(
        spec.cmd,
        cwd=cwd,
        env=spec.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=spec.creationflags,
        preexec_fn=spec.preexec_fn,
    )
    try:
        job_handle = attach_windows_job_object(proc)
    except PobSandboxUnavailableError:
        proc.kill()
        raise
    return proc, job_handle
