from __future__ import annotations

import functools
import importlib.util
import shutil
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from itertools import starmap
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parent.parent

_SUBPROCESS_LOADER = (
    "import importlib.util, sys\n"
    "from pathlib import Path\n"
    "_spec = importlib.util.spec_from_file_location('_poa_sub', sys.argv[1])\n"
    "assert _spec is not None and _spec.loader is not None\n"
    "mod = importlib.util.module_from_spec(_spec)\n"
    "sys.modules[_spec.name] = mod\n"
    "_spec.loader.exec_module(mod)\n"
)


def register_run_exploits_option(parser: pytest.Parser) -> None:
    try:
        parser.addoption(
            "--run-exploits",
            action="store_true",
            default=False,
            help="Run exploit reproduction tests without xfail so unpatched bugs fail loudly.",
        )
    except ValueError as exc:
        if "already added" not in str(exc):
            raise


def _exec_repo_module(key: str, target: Path) -> ModuleType:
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


def load_repo_module(subdir: str, module_name: str) -> ModuleType:
    key = f"_poa_{subdir}_{module_name}"
    existing = sys.modules.get(key)
    if existing is not None:
        return existing
    return _exec_repo_module(key, REPO / subdir / f"{module_name}.py")


def spawn_module_subprocess(
    script_path: Path,
    body: str,
    *extra_args: str,
    stdin_pipe: bool = False,
) -> subprocess.Popen[str]:
    code = _SUBPROCESS_LOADER + body
    return subprocess.Popen(
        [sys.executable, "-c", code, str(script_path), *extra_args],
        stdin=subprocess.PIPE if stdin_pipe else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


@contextmanager
def hold_exclusive_lock(
    script_path: Path,
    lock_path: Path,
    *,
    timeout_s: float = 5.0,
) -> Generator[subprocess.Popen[str]]:
    lock_body = (
        "with mod._exclusive_file_lock(Path(sys.argv[2]), timeout_s=float(sys.argv[3])):\n"
        "    sys.stdout.write('LOCKED\\n')\n"
        "    sys.stdout.flush()\n"
        "    sys.stdin.readline()\n"
    )
    proc = spawn_module_subprocess(
        script_path,
        lock_body,
        str(lock_path),
        str(timeout_s),
        stdin_pipe=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "LOCKED"
        yield proc
    finally:
        if proc.stdin is not None:
            proc.stdin.write("\n")
            proc.stdin.flush()
            proc.stdin.close()
        assert proc.wait(timeout=5) == 0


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


def _write_extra_stage_file(stage: Path, rel: str, data: bytes) -> None:
    dst = stage / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)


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
        list(starmap(functools.partial(_write_extra_stage_file, stage), extra_files.items()))
    monkeypatch.setattr(br, "DIST_DIR", tmp_path / "dist")
    return stage, br
