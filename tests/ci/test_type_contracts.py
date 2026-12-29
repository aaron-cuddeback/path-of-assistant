"""Strict Pyright type-contract and hardened call-contract regression tests."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load_contracts() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_test_cc_mod", REPO / "scripts" / "check_call_contracts.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_test_cc_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def _write(repo: Path, rel: str, content: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _find_pyright() -> Path | None:
    exe_name = "pyright.exe" if os.name == "nt" else "pyright"
    candidates = [
        Path(sys.executable).parent / exe_name,
        Path(sys.executable).parent / "Scripts" / exe_name,
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    found = shutil.which("pyright")
    return Path(found) if found else None


def _run_pyright_snippet(tmp_path: Path, code: str) -> list[dict[str, object]]:
    pyright = _find_pyright()
    if pyright is None:
        if os.environ.get("CI"):
            pytest.fail("pyright binary missing in CI environment")
        pytest.skip("pyright binary not installed")
    snippet = tmp_path / "probe.py"
    snippet.write_text(code, encoding="utf-8")
    proc = subprocess.run(
        [
            str(pyright),
            "--project",
            str(REPO / "backend" / "pyproject.toml"),
            "--pythonpath",
            sys.executable,
            "--outputjson",
            str(snippet),
        ],
        check=False,
        cwd=str(REPO / "backend"),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode in (0, 1), proc.stderr
    payload = json.loads(proc.stdout or "{}")
    return [d for d in payload.get("generalDiagnostics", []) if d.get("severity") == "error"]


def test_pyright_strict_valid_and_invalid_public_contracts(tmp_path: Path) -> None:
    valid_code = (
        "from app.pob_gems import GemDict, parse_gem_dict\n"
        "from app.pob_parser import parse_pob_xml\n"
        "gem: GemDict = {'name': 'Arc', 'support': False}\n"
        "_parsed: GemDict = parse_gem_dict({'name': 'Arc'})\n"
        "_res = parse_pob_xml('<PathOfBuilding2/>')\n"
    )
    assert _run_pyright_snippet(tmp_path, valid_code) == []

    bad_cases = (
        ("bad_arity", "from app.pob_parser import parse_pob_xml\nparse_pob_xml('<x/>', 'extra', 'pos')\n"),
        ("bad_arg_type", "from app.pob_parser import parse_pob_xml\nparse_pob_xml(123)\n"),
        ("bad_gem_key", "from app.pob_gems import GemDict\ngem: GemDict = {'bogus_key': 1}\n"),
        ("bad_gem_val", "from app.pob_gems import GemDict\ngem: GemDict = {'name': 123}\n"),
    )
    for case_id, bad_code in bad_cases:
        diags = _run_pyright_snippet(tmp_path, bad_code)
        assert len(diags) >= 1, f"{case_id}: expected pyright strict error"


_EVASION_CASES: tuple[tuple[str, dict[str, str], str], ...] = (
    (
        "relative_import_arity",
        {
            "backend/app/__init__.py": "",
            "backend/app/callee.py": "def fn(a: int, b: int) -> int:\n    return a + b\n",
            "backend/app/caller.py": "from .callee import fn\nfn(1, 2, 3)\n",
        },
        "positional args",
    ),
    (
        "backend_app_dotted_call",
        {
            "backend/app/__init__.py": "",
            "backend/app/callee.py": "def fn(a: int) -> int:\n    return a\n",
            "tests/caller.py": "import backend.app.callee\nbackend.app.callee.fn(1, 2)\n",
        },
        "positional args",
    ),
    (
        "alias_chain",
        {
            "backend/app/__init__.py": "",
            "backend/app/callee.py": "def fn(a: int) -> int:\n    return a\n",
            "backend/app/caller.py": "from app.callee import fn\ng = fn\nh = g\nh(1, 2)\n",
        },
        "positional args",
    ),
    (
        "starred_tuple_unpack",
        {
            "backend/app/__init__.py": "",
            "backend/app/callee.py": "def fn(a: int, b: int) -> int:\n    return a + b\n",
            "backend/app/caller.py": "from app.callee import fn\nargs = (1, 2, 3)\nfn(*args)\n",
        },
        "positional args",
    ),
    (
        "vararg_kwonly_shim",
        {
            "backend/app/__init__.py": "",
            "backend/app/shim.py": "def fn(a: int, *extra: int, limit: int = 1) -> int:\n    return a\n",
        },
        "combines named positional params",
    ),
    (
        "init_arity_break",
        {
            "backend/app/__init__.py": "",
            "backend/app/clsmod.py": "class Box:\n    def __init__(self, a: int) -> None:\n        self.a = a\n",
            "backend/app/caller.py": "from app.clsmod import Box\nBox(1, 2)\n",
        },
        "positional args",
    ),
    (
        "call_dunder_arity_break",
        {
            "backend/app/__init__.py": "",
            "backend/app/clsmod.py": "class Fn:\n    def __call__(self, a: int) -> int:\n        return a\n",
            "backend/app/caller.py": "from app.clsmod import Fn\nx = Fn()\nx(1, 2)\n",
        },
        "positional args",
    ),
    (
        "getattr_missing_export",
        {
            "backend/app/__init__.py": "",
            "backend/app/callee.py": "def ok() -> int:\n    return 1\n",
            "backend/app/caller.py": 'import app.callee as c\ngetattr(c, "missing")\n',
        },
        "missing export",
    ),
    (
        "mcp_server_caller",
        {
            "backend/app/__init__.py": "",
            "backend/app/callee.py": "def fn(a: int) -> int:\n    return a\n",
            "backend/mcp_server.py": "from app.callee import fn\nfn(1, 2)\n",
        },
        "positional args",
    ),
    (
        "overlay_app_caller",
        {
            "backend/app/__init__.py": "",
            "backend/app/callee.py": "def fn(a: int) -> int:\n    return a\n",
            "backend/overlay_app.py": "from app.callee import fn\nfn(1, 2)\n",
        },
        "positional args",
    ),
)


def test_call_contracts_kills_all_evasions(tmp_path: Path) -> None:
    mod = _load_contracts()
    for case_id, files, needle in _EVASION_CASES:
        repo = tmp_path / case_id
        for rel, content in files.items():
            _write(repo, rel, content)
        _n, violations = mod.check_call_contracts(repo)
        assert any(needle in v for v in violations), f"{case_id}: expected {needle!r}, got {violations}"


def test_call_contracts_clean_head() -> None:
    mod = _load_contracts()
    count, violations = mod.check_call_contracts(REPO)
    assert count >= 150
    assert violations == []
