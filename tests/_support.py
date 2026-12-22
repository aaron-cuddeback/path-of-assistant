from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parent.parent


def load_repo_module(subdir: str, module_name: str) -> ModuleType:
    key = f"_poa_{subdir}_{module_name}"
    existing = sys.modules.get(key)
    if existing is not None:
        return existing
    target = REPO / subdir / f"{module_name}.py"
    spec = importlib.util.spec_from_file_location(key, target)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load module {target}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(key, None)
        raise
    return mod


def install_updater_policy(root: Path) -> None:
    for rel in (
        "backend/app/__init__.py",
        "backend/app/updater.py",
        "backend/app/security/__init__.py",
        "backend/app/security/updater_guard.py",
    ):
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, dst)


def make_release_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    extra_files: dict[str, bytes] | None = None,
    launch_sh: bytes = b"#!/usr/bin/env bash\r\necho hi\r\n",
) -> tuple[Path, ModuleType]:
    br = load_repo_module("installer", "build_release")
    stage = tmp_path / "stage" / "PathOfAssistant"
    (stage / "frontend" / "out").mkdir(parents=True)
    (stage / "frontend" / "out" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    (stage / "installer").mkdir(parents=True)
    (stage / "installer" / "setup.sh").write_bytes(b"#!/usr/bin/env bash\nexit 0\n")
    (stage / "stop_app.sh").write_bytes(b"#!/usr/bin/env bash\nexit 0\n")
    (stage / "launch_app.sh").write_bytes(launch_sh)
    if extra_files:
        for rel, data in extra_files.items():
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
    monkeypatch.setattr(br, "DIST_DIR", tmp_path / "dist")
    return stage, br


LOCK_HOLDER = (
    "import importlib.util, sys\n"
    "from pathlib import Path\n"
    "script, lock_s = sys.argv[1:]\n"
    "spec = importlib.util.spec_from_file_location('lock_hold', script)\n"
    "assert spec is not None and spec.loader is not None\n"
    "mod = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(mod)\n"
    "with mod._exclusive_file_lock(Path(lock_s), timeout_s=5.0):\n"
    "    sys.stdout.write('LOCKED\\n')\n"
    "    sys.stdout.flush()\n"
    "    sys.stdin.readline()\n"
)
LOCK_PROBE = (
    "import importlib.util, sys\n"
    "from pathlib import Path\n"
    "script, lock_s, timeout_s = sys.argv[1:]\n"
    "spec = importlib.util.spec_from_file_location('lock_probe', script)\n"
    "assert spec is not None and spec.loader is not None\n"
    "mod = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(mod)\n"
    "try:\n"
    "    with mod._exclusive_file_lock(Path(lock_s), timeout_s=float(timeout_s)):\n"
    "        raise SystemExit('acquired')\n"
    "except TimeoutError as exc:\n"
    "    sys.stderr.write(str(exc))\n"
    "    raise SystemExit(2)\n"
)
SYNC_RUNNER = (
    "import importlib.util, sys\n"
    "from collections.abc import Iterator\n"
    "from contextlib import contextmanager\n"
    "from pathlib import Path\n"
    "script, fork_s, up_s = sys.argv[1:]\n"
    "spec = importlib.util.spec_from_file_location('sd_run', script)\n"
    "assert spec is not None and spec.loader is not None\n"
    "mod = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(mod)\n"
    "orig_lock = mod._exclusive_file_lock\n"
    "@contextmanager\n"
    "def _signaled_lock(lock_path: Path, timeout_s: float = 30.0) -> Iterator[None]:\n"
    "    sys.stdout.write('LOCKING\\n')\n"
    "    sys.stdout.flush()\n"
    "    with orig_lock(lock_path, timeout_s=timeout_s):\n"
    "        yield\n"
    "mod._exclusive_file_lock = _signaled_lock\n"
    "try:\n"
    "    mod.sync_data(\n"
    "        Path(fork_s),\n"
    "        upstream_url=up_s,\n"
    "        source_ref='main',\n"
    "        dry_run=False,\n"
    "        allow_dirty=False,\n"
    "        update_reference=False,\n"
    "    )\n"
    "except RuntimeError as exc:\n"
    "    sys.stderr.write(str(exc))\n"
    "    raise SystemExit(1)\n"
)


def start_lock_holder(script: Path, lock_path: Path) -> subprocess.Popen[str]:
    holder = subprocess.Popen(
        [sys.executable, "-c", LOCK_HOLDER, str(script), str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    assert holder.stdout.readline().strip() == "LOCKED"
    return holder


def release_lock_holder(holder: subprocess.Popen[str]) -> None:
    if holder.stdin is not None:
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.stdin.close()
    assert holder.wait(timeout=5) == 0


@contextmanager
def held_exclusive_lock(script: Path, lock_path: Path) -> Iterator[subprocess.Popen[str]]:
    holder = start_lock_holder(script, lock_path)
    try:
        yield holder
    finally:
        release_lock_holder(holder)


def probe_exclusive_lock(
    script: Path,
    lock_path: Path,
    timeout_s: float,
    watchdog_s: float,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", LOCK_PROBE, str(script), str(lock_path), str(timeout_s)],
        capture_output=True,
        text=True,
        timeout=watchdog_s,
        check=False,
    )
