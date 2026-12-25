"""OS-level network, filesystem, and resource isolation for the Path of Building 2 worker."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.security.env_scrub import minimal_worker_env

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
        ("ST_NOSUID", MS_NOSUID),
        ("ST_NODEV", MS_NODEV),
        ("ST_NOEXEC", MS_NOEXEC),
        ("ST_NOATIME", MS_NOATIME),
        ("ST_NODIRATIME", MS_NODIRATIME),
        ("ST_RELATIME", MS_RELATIME),
    )
    for attr_name, ms_flag in pairs:
        bit = getattr(os, attr_name, None)
        if isinstance(bit, int) and (st.f_flag & bit):
            flags |= ms_flag
    return flags


def _apply_posix_hardening() -> None:
    """Drop privilege-escalation capability (Linux) and enforce CPU/file/FD limits on POSIX."""
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None)
        if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise OSError("prctl(PR_SET_NO_NEW_PRIVS) failed")
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (WORKER_CPU_LIMIT_S, WORKER_CPU_LIMIT_S))
        resource.setrlimit(resource.RLIMIT_FSIZE, (WORKER_FSIZE_LIMIT_BYTES, WORKER_FSIZE_LIMIT_BYTES))
        resource.setrlimit(resource.RLIMIT_NOFILE, (WORKER_NOFILE_LIMIT, WORKER_NOFILE_LIMIT))


def build_linux_fs_args(
    install_dir: Path,
    *,
    luajit_lib: str | None,
    user_dir: Path,
    extra_ro: Sequence[Path] = (),
) -> list[str]:
    """Build worker CLI arguments that mask $HOME and bind only PoB2 runtime paths."""
    home = Path.home().resolve()
    install_resolved = install_dir.resolve()
    ro_candidates: list[Path] = [
        install_resolved,
        Path(__file__).resolve().parents[1] / "pob_engine",
        Path(sys.prefix).resolve(),
        Path(sys.base_prefix).resolve(),
    ]
    parent_runtime = install_resolved.parent / "runtime"
    if parent_runtime.exists():
        ro_candidates.append(parent_runtime.resolve())
    if luajit_lib:
        luajit_parent = Path(luajit_lib).resolve().parent
        if luajit_parent.exists():
            ro_candidates.append(luajit_parent)
    ro_candidates.extend(p.resolve() for p in extra_ro)

    args = ["--linux-fs-sandbox", "--mask-dir", str(home)]
    for ro_path in _dedupe_paths(ro_candidates, collapse_nested=True):
        if _is_under(ro_path, home):
            args.extend(["--allow-ro", str(ro_path)])
    for rw_path in _dedupe_paths([user_dir.resolve()], collapse_nested=False):
        if _is_under(rw_path, home):
            args.extend(["--allow-rw", str(rw_path)])
    return args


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

    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p]
    libc.mount.restype = ctypes.c_int
    libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libc.umount2.restype = ctypes.c_int

    def _mount(src: str | None, dst: str, fstype: str | None, flags: int, data: str | None = None) -> None:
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

    _mount(None, "/", None, MS_REC | MS_PRIVATE)

    ro_list = _dedupe_paths(list(allow_ro), collapse_nested=True)
    rw_list = _dedupe_paths(list(allow_rw), collapse_nested=False)
    stage_parent = _pick_stage_parent(resolved_masks)
    stage = Path(tempfile.mkdtemp(prefix="poa_stage_", dir=stage_parent))
    stage_mounted = False
    try:
        _mount("tmpfs", str(stage), "tmpfs", 0, "size=1m,mode=0700")
        stage_mounted = True

        staged_ro: list[tuple[Path, Path]] = []
        staged_rw: list[tuple[Path, Path]] = []
        idx = 0
        for orig in ro_list:
            if not any(_is_under(orig, md) for md in resolved_masks):
                continue
            slot = stage / f"r{idx}"
            idx += 1
            slot.mkdir()
            _mount(str(orig), str(slot), None, MS_BIND | MS_REC)
            staged_ro.append((slot, orig))
        for orig in rw_list:
            if not any(_is_under(orig, md) for md in resolved_masks):
                continue
            slot = stage / f"w{idx}"
            idx += 1
            slot.mkdir()
            _mount(str(orig), str(slot), None, MS_BIND | MS_REC)
            staged_rw.append((slot, orig))

        for mask_dir in resolved_masks:
            _mount("tmpfs", str(mask_dir), "tmpfs", 0, "size=2m,mode=0700")

        for slot, orig in staged_ro:
            orig.mkdir(parents=True, exist_ok=True)
            _mount(str(slot), str(orig), None, MS_BIND | MS_REC)
            remount_flags = MS_BIND | MS_REMOUNT | MS_RDONLY | _preserved_mount_flags(orig)
            _mount(None, str(orig), None, remount_flags)

        for slot, orig in staged_rw:
            orig.mkdir(parents=True, exist_ok=True)
            _mount(str(slot), str(orig), None, MS_BIND | MS_REC)
    finally:
        if stage_mounted:
            libc.umount2(str(stage).encode("utf-8"), MNT_DETACH)
        try:
            stage.rmdir()
        except OSError:
            pass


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


def verify_worker_sandbox_enforced(*, linux_fs_isolated: bool = False, windows_job_flag: bool = False) -> None:
    """Refuse to boot PoB2 worker outside its required OS sandbox."""
    if sys.platform.startswith("linux"):
        if not linux_fs_isolated:
            raise PobSandboxUnavailableError("Direct unsandboxed execution of worker.py is forbidden on Linux.")
        nnp = ""
        try:
            for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
                if line.startswith("NoNewPrivs:"):
                    nnp = line.split(":", 1)[1].strip()
                    break
        except OSError as exc:
            raise PobSandboxUnavailableError(f"Could not verify Linux NoNewPrivs: {exc}") from exc
        if nnp != "1":
            raise PobSandboxUnavailableError("Direct unsandboxed execution of worker.py requires NoNewPrivs=1.")
        return

    if sys.platform == "win32":
        if not windows_job_flag or not _is_current_windows_process_in_job():
            raise PobSandboxUnavailableError(
                "Direct unsandboxed execution of worker.py is forbidden on Windows (requires Job Object)."
            )
        return

    import resource

    soft_cpu, _hard_cpu = resource.getrlimit(resource.RLIMIT_CPU)
    if soft_cpu < 0 or soft_cpu > WORKER_CPU_LIMIT_S:
        raise PobSandboxUnavailableError(
            "Direct unsandboxed execution of worker.py is forbidden on macOS (requires RLIMIT_CPU)."
        )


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


def attach_windows_job_object(proc: subprocess.Popen[str]) -> int | None:
    """Assign a suspended Windows child to a capped Job Object, then resume its threads."""
    if sys.platform != "win32":
        return None
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        raise PobSandboxUnavailableError("Windows kernel32 API unavailable for Job Object sandbox.")
    k32 = windll.kernel32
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

    k32.Thread32First.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ThreadEntry32)]
    k32.Thread32First.restype = ctypes.c_int
    k32.Thread32Next.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ThreadEntry32)]
    k32.Thread32Next.restype = ctypes.c_int

    job_handle = k32.CreateJobObjectW(None, None)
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

    proc_handle = k32.OpenProcess(PROCESS_TERMINATE | PROCESS_SET_QUOTA, 0, proc.pid)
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
            if int(entry.th32OwnerProcessID) == proc.pid:
                th = k32.OpenThread(THREAD_SUSPEND_RESUME, 0, int(entry.th32ThreadID))
                if th:
                    try:
                        prev_count = int(k32.ResumeThread(th))
                        if prev_count != 0xFFFFFFFF:
                            resumed += 1
                    finally:
                        k32.CloseHandle(th)
            t_ok = int(k32.Thread32Next(snap, ctypes.byref(entry)))
    finally:
        k32.CloseHandle(snap)
    if resumed < 1:
        k32.CloseHandle(job_handle)
        raise PobSandboxUnavailableError("Failed to resume suspended PoB2 worker thread.")
    return int(job_handle)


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
