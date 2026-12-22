from __future__ import annotations

import importlib.util
import shutil
import sys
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
