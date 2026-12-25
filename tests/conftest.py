import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from types import ModuleType

import pytest


def _load_support() -> ModuleType:
    key = "_poa_tests_support"
    existing = sys.modules.get(key)
    if existing is not None:
        return existing
    support_path = Path(__file__).resolve().parent / "_support.py"
    spec = importlib.util.spec_from_file_location(key, support_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {support_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


_SUPPORT = _load_support()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-exploits",
        action="store_true",
        default=False,
        help="Run exploit reproduction tests without xfail so unpatched bugs fail loudly.",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "exploit: reproduces an unpatched high-severity security bug.")
    config.addinivalue_line("markers", "real_pob2: requires POA_POB2_DIR and POA_LUAJIT_LIB.")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    del config, items


@pytest.fixture(autouse=True, scope="session")
def _isolate_root_tmpdir(tmp_path_factory: pytest.TempPathFactory):
    isolated = str(tmp_path_factory.mktemp("poa_root_tmp"))
    old_env = {k: os.environ.get(k) for k in ("TMPDIR", "TEMP", "TMP")}
    old_tempdir = tempfile.tempdir
    for k in ("TMPDIR", "TEMP", "TMP"):
        os.environ[k] = isolated
    tempfile.tempdir = isolated
    try:
        yield isolated
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        tempfile.tempdir = old_tempdir


@pytest.fixture
def load_script() -> Callable[[str], ModuleType]:
    def _load(name: str) -> ModuleType:
        return _SUPPORT.load_repo_module("scripts", name)

    return _load


@pytest.fixture
def load_installer() -> Callable[[str], ModuleType]:
    def _load(name: str) -> ModuleType:
        return _SUPPORT.load_repo_module("installer", name)

    return _load


@pytest.fixture
def install_updater_policy() -> Callable[[Path], None]:
    return _SUPPORT.install_updater_policy


@pytest.fixture
def release_stage_factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[Path, ModuleType]]:
    def _make(
        *,
        extra_files: dict[str, bytes] | None = None,
        launch_sh: bytes = b"#!/usr/bin/env bash\r\necho hi\r\n",
    ) -> tuple[Path, ModuleType]:
        return _SUPPORT.make_release_stage(
            tmp_path,
            monkeypatch,
            extra_files=extra_files,
            launch_sh=launch_sh,
        )

    return _make


@pytest.fixture
def spawn_module_subprocess() -> Callable[..., subprocess.Popen[str]]:
    return _SUPPORT.spawn_module_subprocess


@pytest.fixture
def hold_exclusive_lock() -> Callable[..., AbstractContextManager[subprocess.Popen[str]]]:
    return _SUPPORT.hold_exclusive_lock


@pytest.fixture
def tla_runtime() -> tuple[Path, Path]:
    if sys.platform == "win32":
        pytest.skip("POSIX SIGINT trace scenario is skipped on Windows")
    tla_jar_raw = os.environ.get("TLA2TOOLS")
    tla_jar = Path(tla_jar_raw) if tla_jar_raw else None
    java_raw = os.environ.get("JAVA") or shutil.which("java")
    java_bin = Path(java_raw) if java_raw else None
    if tla_jar is None or not tla_jar.is_file():
        pytest.skip("TLA2TOOLS jar is not configured on this platform")
    if java_bin is None:
        pytest.skip("java executable is not available on this platform")
    return tla_jar, java_bin

