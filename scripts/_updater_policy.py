"""Shared isolated loader for backend/app/updater.py used by maintenance scripts."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def _is_app_module(name: str) -> bool:
    return name == "app" or name.startswith("app.")


def _pop_app_modules() -> dict[str, ModuleType]:
    return {k: sys.modules.pop(k) for k in list(sys.modules) if _is_app_module(k)}


def _restore_app_modules(saved: dict[str, ModuleType]) -> None:
    for k in list(sys.modules):
        if _is_app_module(k):
            del sys.modules[k]
    sys.modules.update(saved)


def load_updater_module(root: Path, mod_name: str) -> ModuleType:
    backend_dir = root / "backend"
    updater_py = backend_dir / "app" / "updater.py"
    if not updater_py.is_file():
        raise RuntimeError(f"Missing updater policy module: {updater_py}")
    spec = importlib.util.spec_from_file_location(mod_name, updater_py)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load updater module from {updater_py}")

    saved_path = list(sys.path)
    saved_bytecode = sys.dont_write_bytecode
    saved_mods = _pop_app_modules()
    try:
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(backend_dir))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = saved_bytecode
        sys.path[:] = saved_path
        _restore_app_modules(saved_mods)
