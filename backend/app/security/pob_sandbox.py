"""OS-level network, filesystem, and resource isolation for the Path of Building 2 worker."""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.security.env_scrub import minimal_worker_env

logger = logging.getLogger(__name__)

PR_SET_NO_NEW_PRIVS = 38
WORKER_CPU_LIMIT_S = 300
WORKER_FSIZE_LIMIT_BYTES = 10 * 1024 * 1024
WORKER_NOFILE_LIMIT = 256
WORKER_MEMORY_LIMIT_BYTES = 1024 * 1024 * 1024

CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
TH32CS_SNAPTHREAD = 0x00000004
THREAD_SUSPEND_RESUME = 0x0002

MS_RDONLY = 1
MS_NOSUID = 2
MS_NODEV = 4
MS_NOEXEC = 8
MS_REMOUNT = 32
MS_NOATIME = 1024
MS_NODIRATIME = 2048
MS_BIND = 4096
MS_REC = 16384
MS_PRIVATE = 262144
MS_RELATIME = 2097152
MNT_DETACH = 2


class PobSandboxUnavailableError(RuntimeError):
    """Raised when the required OS sandbox cannot be configured (fail closed)."""


@dataclass(frozen=True)
class SandboxSpawnSpec:
    """Parameters passed to subprocess.Popen to spawn a sandboxed PoB2 worker."""
    cmd: list[str]
    env: dict[str, str]
    creationflags: int
    preexec_fn: Callable[[], None] | None


class _ThreadEntry32(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ThreadID", ctypes.c_uint32),
        ("th32OwnerProcessID", ctypes.c_uint32),
        ("tpBasePri", ctypes.c_int32),
        ("tpDeltaPri", ctypes.c_int32),
        ("dwFlags", ctypes.c_uint32),
    ]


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


def _is_under(path: Path, parent: Path) -> bool:
    if path == parent:
        return False
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _dedupe_paths(paths: Sequence[Path], *, collapse_nested: bool) -> list[Path]:
    resolved = sorted({p.resolve() for p in paths if p.exists()}, key=lambda p: (len(p.parts), str(p)))
    out: list[Path] = []
    for p in resolved:
        if collapse_nested and any(p == prev or _is_under(p, prev) for prev in out):
            continue
        out.append(p)
    return out


def _pick_stage_parent(mask_dirs: Sequence[Path]) -> str | None:
    for candidate in ("/tmp", "/var/tmp", "/dev/shm"):
        cp = Path(candidate)
        if not cp.is_dir():
            continue
        cr = cp.resolve()
        if not any(cr == md or _is_under(cr, md) for md in mask_dirs):
            return str(cr)
    return None


def _preserved_mount_flags(path: Path) -> int:
    if sys.platform == "win32":
        return 0
    flags = 0
    st = os.statvfs(str(path))
    pairs = (
        (getattr(os, "ST_NOSUID", 0), MS_NOSUID),
        (getattr(os, "ST_NODEV", 0), MS_NODEV),
        (getattr(os, "ST_NOEXEC", 0), MS_NOEXEC),
        (getattr(os, "ST_NOATIME", 0), MS_NOATIME),
        (getattr(os, "ST_NODIRATIME", 0), MS_NODIRATIME),
        (getattr(os, "ST_RELATIME", 0), MS_RELATIME),
    )
    for bit, ms_flag in pairs:
        if bit and (st.f_flag & bit):
            flags |= ms_flag
    return flags

if sys.platform != "win32":
    import resource as _posix_resource
else:
    _posix_resource = None
_LINUX_LIBC = ctypes.CDLL(None) if sys.platform.startswith("linux") else None


def _apply_posix_hardening() -> None:
    """Drop privilege-escalation capability (Linux) and enforce CPU/file/FD limits on POSIX."""
    if _LINUX_LIBC is not None and _LINUX_LIBC.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError("prctl(PR_SET_NO_NEW_PRIVS) failed")
    if _posix_resource is not None:
        _posix_resource.setrlimit(_posix_resource.RLIMIT_CPU, (WORKER_CPU_LIMIT_S, WORKER_CPU_LIMIT_S))
        _posix_resource.setrlimit(_posix_resource.RLIMIT_FSIZE, (WORKER_FSIZE_LIMIT_BYTES, WORKER_FSIZE_LIMIT_BYTES))
        _posix_resource.setrlimit(_posix_resource.RLIMIT_NOFILE, (WORKER_NOFILE_LIMIT, WORKER_NOFILE_LIMIT))


def _collect_ro_candidates(
    install_resolved: Path,
    luajit_lib: str | None,
    extra_ro: Sequence[Path],
) -> list[Path]:
    candidates: list[Path] = [
        install_resolved,
        Path(__file__).resolve().parents[1] / "pob_engine",
        Path(sys.prefix).resolve(),
        Path(sys.base_prefix).resolve(),
        install_resolved.parent / "runtime",
        *(p.resolve() for p in extra_ro),
    ]
    if luajit_lib:
        candidates.append(Path(luajit_lib).resolve().parent)
    return candidates


def _home_allow_flags(
    flag: str,
    candidates: Sequence[Path],
    home: Path,
    *,
    collapse_nested: bool,
) -> list[str]:
    args: list[str] = []
    for path in _dedupe_paths(candidates, collapse_nested=collapse_nested):
        if _is_under(path, home):
            args.extend([flag, str(path)])
    return args


def build_linux_fs_args(
    install_dir: Path,
    *,
    luajit_lib: str | None,
    user_dir: Path,
    extra_ro: Sequence[Path] = (),
) -> list[str]:
    """Build worker CLI arguments that mask $HOME and bind only PoB2 runtime paths."""
    home = Path.home().resolve()
    ro_candidates = _collect_ro_candidates(install_dir.resolve(), luajit_lib, extra_ro)
    return [
        "--linux-fs-sandbox",
        "--mask-dir",
        str(home),
        *_home_allow_flags("--allow-ro", ro_candidates, home, collapse_nested=True),
        *_home_allow_flags("--allow-rw", [user_dir.resolve()], home, collapse_nested=False),
    ]


def _load_linux_mount_libc() -> ctypes.CDLL:
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p]
    libc.mount.restype = ctypes.c_int
    libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libc.umount2.restype = ctypes.c_int
    return libc


def _libc_mount(
    libc: ctypes.CDLL,
    dst: str,
    flags: int,
    *,
    src: str | None = None,
    fstype: str | None = None,
    data: str | None = None,
) -> None:
    rc = int(
        libc.mount(
            src.encode("utf-8") if src is not None else None,
            dst.encode("utf-8"),
            fstype.encode("utf-8") if fstype is not None else None,
            flags,
            data.encode("utf-8") if data is not None else None,
        )
    )
    if rc != 0:
        err = ctypes.get_errno()
        raise PobSandboxUnavailableError(
            f"Linux FS sandbox mount failed ({src!r} -> {dst!r}): {os.strerror(err)}"
        )


def _stage_masked_binds(
    libc: ctypes.CDLL,
    stage: Path,
    paths: Sequence[Path],
    resolved_masks: Sequence[Path],
    *,
    prefix: str,
) -> list[tuple[Path, Path]]:
    staged: list[tuple[Path, Path]] = []
    for idx, orig in enumerate(paths):
        if not any(_is_under(orig, md) for md in resolved_masks):
            continue
        slot = stage / f"{prefix}{idx}"
        slot.mkdir()
        _libc_mount(libc, str(slot), MS_BIND | MS_REC, src=str(orig))
        staged.append((slot, orig))
    return staged


def _restore_staged_binds(
    libc: ctypes.CDLL,
    staged: Sequence[tuple[Path, Path]],
    *,
    read_only: bool,
) -> None:
    for slot, orig in staged:
        orig.mkdir(parents=True, exist_ok=True)
        _libc_mount(libc, str(orig), MS_BIND | MS_REC, src=str(slot))
        if read_only:
            remount_flags = MS_BIND | MS_REMOUNT | MS_RDONLY | _preserved_mount_flags(orig)
            _libc_mount(libc, str(orig), remount_flags)


def _cleanup_stage_dir(libc: ctypes.CDLL, stage: Path, *, stage_mounted: bool) -> None:
    if stage_mounted:
        libc.umount2(str(stage).encode("utf-8"), MNT_DETACH)
    try:
        stage.rmdir()
    except OSError as exc:
        logger.debug("Could not remove temporary sandbox stage dir %s: %s", stage, exc)


def apply_linux_fs_isolation(
    mask_dirs: Sequence[Path],
    allow_ro: Sequence[Path],
    allow_rw: Sequence[Path],
) -> None:
    """Mask target directories with empty tmpfs and bind back only allowlisted paths."""
    if not sys.platform.startswith("linux"):
        return
    resolved_masks = _dedupe_paths(list(mask_dirs), collapse_nested=True)
    if not resolved_masks:
        raise PobSandboxUnavailableError("Linux FS sandbox requires at least one existing --mask-dir.")

    libc = _load_linux_mount_libc()
    _libc_mount(libc, "/", MS_REC | MS_PRIVATE)

    ro_list = _dedupe_paths(list(allow_ro), collapse_nested=True)
    rw_list = _dedupe_paths(list(allow_rw), collapse_nested=False)
    stage = Path(tempfile.mkdtemp(prefix="poa_stage_", dir=_pick_stage_parent(resolved_masks)))
    stage_mounted = False
    try:
        tmpfs_flags = MS_NOSUID | MS_NODEV | MS_NOEXEC
        _libc_mount(libc, str(stage), tmpfs_flags, src="tmpfs", fstype="tmpfs", data="size=1m,mode=0700")
        stage_mounted = True
        staged_ro = _stage_masked_binds(libc, stage, ro_list, resolved_masks, prefix="r")
        staged_rw = _stage_masked_binds(libc, stage, rw_list, resolved_masks, prefix="w")
        for mask_dir in resolved_masks:
            _libc_mount(libc, str(mask_dir), tmpfs_flags, src="tmpfs", fstype="tmpfs", data="size=2m,mode=0700")
        _restore_staged_binds(libc, staged_ro, read_only=True)
        _restore_staged_binds(libc, staged_rw, read_only=False)
    finally:
        _cleanup_stage_dir(libc, stage, stage_mounted=stage_mounted)


def _is_current_windows_process_in_job() -> bool:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False
    k32 = windll.kernel32
    k32.GetCurrentProcess.argtypes = []
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.IsProcessInJob.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    k32.IsProcessInJob.restype = ctypes.c_int
    in_job = ctypes.c_int(0)
    ok = int(k32.IsProcessInJob(k32.GetCurrentProcess(), None, ctypes.byref(in_job)))
    return ok != 0 and in_job.value != 0


def _read_no_new_privs(status_path: Path = Path("/proc/self/status")) -> str:
    try:
        lines = status_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise PobSandboxUnavailableError(f"Could not verify Linux NoNewPrivs: {exc}") from exc
    for line in lines:
        if line.startswith("NoNewPrivs:"):
            return line.split(":", 1)[1].strip()
    return ""


def _verify_linux_sandbox(linux_fs_isolated: bool) -> None:
    if not linux_fs_isolated:
        raise PobSandboxUnavailableError("Direct unsandboxed execution of worker.py is forbidden on Linux.")
    if _read_no_new_privs() != "1":
        raise PobSandboxUnavailableError("Direct unsandboxed execution of worker.py requires NoNewPrivs=1.")


def _verify_macos_sandbox() -> None:
    if sys.platform == "win32" or _posix_resource is None:
        return
    soft_cpu, _hard_cpu = _posix_resource.getrlimit(_posix_resource.RLIMIT_CPU)
    if soft_cpu < 0 or soft_cpu > WORKER_CPU_LIMIT_S:
        raise PobSandboxUnavailableError(
            "Direct unsandboxed execution of worker.py is forbidden on macOS (requires RLIMIT_CPU)."
        )


def verify_worker_sandbox_enforced(*, linux_fs_isolated: bool = False, windows_job_flag: bool = False) -> None:
    """Refuse to boot PoB2 worker outside its required OS sandbox."""
    if sys.platform.startswith("linux"):
        _verify_linux_sandbox(linux_fs_isolated)
        return
    if sys.platform == "win32":
        if not windows_job_flag or not _is_current_windows_process_in_job():
            raise PobSandboxUnavailableError(
                "Direct unsandboxed execution of worker.py is forbidden on Windows (requires Job Object)."
            )
        return
    _verify_macos_sandbox()


def sandbox_spawn_spec(python_exe: str, worker_args: Sequence[str]) -> SandboxSpawnSpec:
    """Build a fail-closed OS sandbox spawn specification for the current platform."""
    env = minimal_worker_env()
    if sys.platform == "win32":
        create_no_window = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return SandboxSpawnSpec(
            cmd=[python_exe, *worker_args],
            env=env,
            creationflags=create_no_window | CREATE_SUSPENDED,
            preexec_fn=None,
        )

    if sys.platform.startswith("linux"):
        unshare_bin = shutil.which("unshare")
        if not unshare_bin:
            raise PobSandboxUnavailableError(
                "PoB2 sandbox requires util-linux 'unshare' on Linux (refusing unsandboxed execution)."
            )
        return SandboxSpawnSpec(
            cmd=[unshare_bin, "--user", "--mount", "--net", "--map-root-user", "--", python_exe, *worker_args],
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


def _bind_kernel32_job_signatures() -> ctypes.CDLL:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        raise PobSandboxUnavailableError("Windows kernel32 API unavailable for Job Object sandbox.")
    k32: ctypes.CDLL = windll.kernel32
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k32.CreateJobObjectW.restype = ctypes.c_void_p
    k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k32.SetInformationJobObject.restype = ctypes.c_int
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.AssignProcessToJobObject.restype = ctypes.c_int
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = ctypes.c_int
    k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.OpenThread.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.OpenThread.restype = ctypes.c_void_p
    k32.ResumeThread.argtypes = [ctypes.c_void_p]
    k32.ResumeThread.restype = ctypes.c_uint32
    k32.Thread32First.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ThreadEntry32)]
    k32.Thread32First.restype = ctypes.c_int
    k32.Thread32Next.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ThreadEntry32)]
    k32.Thread32Next.restype = ctypes.c_int
    return k32


def _create_capped_job_object(k32: ctypes.CDLL) -> int:
    raw_handle: int | None = k32.CreateJobObjectW(None, None)
    if not raw_handle:
        raise PobSandboxUnavailableError("CreateJobObjectW failed for PoB2 sandbox.")
    job_handle = int(raw_handle)

    info = _ExtendedLimits()
    info.BasicLimitInformation.LimitFlags = (
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        | JOB_OBJECT_LIMIT_PROCESS_MEMORY
        | JOB_OBJECT_LIMIT_PROCESS_TIME
    )
    info.BasicLimitInformation.ActiveProcessLimit = 1
    info.BasicLimitInformation.PerProcessUserTimeLimit = WORKER_CPU_LIMIT_S * 10_000_000
    info.ProcessMemoryLimit = WORKER_MEMORY_LIMIT_BYTES
    ok = int(
        k32.SetInformationJobObject(
            job_handle,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
    )
    if not ok:
        k32.CloseHandle(job_handle)
        raise PobSandboxUnavailableError("SetInformationJobObject failed for PoB2 sandbox.")
    return job_handle


def _assign_process_to_job(k32: ctypes.CDLL, job_handle: int, pid: int) -> None:
    proc_handle = k32.OpenProcess(PROCESS_TERMINATE | PROCESS_SET_QUOTA, 0, pid)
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


def _resume_single_thread(k32: ctypes.CDLL, thread_id: int) -> bool:
    th = k32.OpenThread(THREAD_SUSPEND_RESUME, 0, thread_id)
    if not th:
        return False
    try:
        prev_count = int(k32.ResumeThread(th))
        return prev_count != 0xFFFFFFFF
    finally:
        k32.CloseHandle(th)


def _resume_process_threads(k32: ctypes.CDLL, job_handle: int, pid: int) -> None:
    invalid = ctypes.c_void_p(-1).value
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if not snap or snap == invalid:
        k32.CloseHandle(job_handle)
        raise PobSandboxUnavailableError("CreateToolhelp32Snapshot failed when resuming PoB2 worker.")
    resumed = 0
    try:
        entry = _ThreadEntry32()
        entry.dwSize = ctypes.sizeof(_ThreadEntry32)
        t_ok = int(k32.Thread32First(snap, ctypes.byref(entry)))
        while t_ok:
            if int(entry.th32OwnerProcessID) == pid and _resume_single_thread(k32, int(entry.th32ThreadID)):
                resumed += 1
            t_ok = int(k32.Thread32Next(snap, ctypes.byref(entry)))
    finally:
        k32.CloseHandle(snap)
    if resumed < 1:
        k32.CloseHandle(job_handle)
        raise PobSandboxUnavailableError("Failed to resume suspended PoB2 worker thread.")


def attach_windows_job_object(proc: subprocess.Popen[str]) -> int | None:
    """Assign a suspended Windows child to a capped Job Object, then resume its threads."""
    if sys.platform != "win32":
        return None
    k32 = _bind_kernel32_job_signatures()
    job_handle = _create_capped_job_object(k32)
    _assign_process_to_job(k32, job_handle, proc.pid)
    _resume_process_threads(k32, job_handle, proc.pid)
    return job_handle


def close_windows_job_object(job_handle: int | None) -> None:
    """Close a Job Object handle (kills the assigned process on Windows)."""
    if sys.platform != "win32" or not job_handle:
        return
    windll = getattr(ctypes, "windll", None)
    if windll is not None:
        k32 = windll.kernel32
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        k32.CloseHandle(ctypes.c_void_p(job_handle))
