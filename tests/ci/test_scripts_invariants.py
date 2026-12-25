"""Behavioral invariant tests for scripts/gen_reference.py and scripts/sync_game_data.py."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]


def test_gen_reference_ignores_untracked_files(tmp_path: Path, load_script: Callable[[str], ModuleType]) -> None:
    gr = load_script("gen_reference")
    repo = tmp_path / "repo"
    (repo / "backend" / "app").mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    tracked_py = repo / "backend" / "app" / "tracked.py"
    tracked_py.write_text('URL = "https://www.poe2wiki.net/wiki/Main_Page"\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "backend/app/tracked.py"], check=True)

    before = gr.generate_markdown(repo)
    (repo / "backend" / "app" / "untracked.py").write_text(
        'import ctypes\nctypes.CDLL("x")\nURL = "https://untracked.example.test"\n',
        encoding="utf-8",
    )
    after = gr.generate_markdown(repo)
    assert after == before
    assert "untracked.example.test" not in after
    assert "untracked.py" not in after


def test_gen_reference_excludes_template_domains(load_script: Callable[[str], ModuleType]) -> None:
    gr = load_script("gen_reference")
    md = gr.generate_markdown(REPO)
    assert "`{val`" not in md
    assert "`{" not in md


@pytest.mark.parametrize(
    "rel_path",
    [
        "backend/data/app_settings.json",
        "backend/data/item_translations.json",
        "backend/data/server_token",
    ],
)
def test_sync_game_data_rejects_protected_paths(load_script: Callable[[str], ModuleType], rel_path: str) -> None:
    sd = load_script("sync_game_data")
    assert sd._is_valid_data_path(rel_path) is False


def test_sync_game_data_allows_regular_game_data_json(load_script: Callable[[str], ModuleType]) -> None:
    sd = load_script("sync_game_data")
    assert sd._is_valid_data_path("backend/data/weapon_bases.json") is True


def test_sync_game_data_rejects_symlink_destination(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
    install_updater_policy: Callable[[Path], None],
) -> None:
    sd = load_script("sync_game_data")
    upstream = tmp_path / "upstream"
    (upstream / "backend" / "data").mkdir(parents=True)
    subprocess.run(["git", "-C", str(upstream), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(upstream), "config", "user.email", "test@example.test"], check=True)
    subprocess.run(["git", "-C", str(upstream), "config", "user.name", "Test"], check=True)
    (upstream / "backend" / "data" / "weapon_bases.json").write_text('{"ok": true}\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(upstream), "add", "."], check=True)
    subprocess.run(["git", "-C", str(upstream), "commit", "-q", "-m", "init"], check=True)

    dest_repo = tmp_path / "dest"
    install_updater_policy(dest_repo)
    (dest_repo / "backend" / "data").mkdir(parents=True)
    subprocess.run(["git", "-C", str(dest_repo), "init", "-q"], check=True)
    outside = tmp_path / "outside.json"
    outside.write_text('{"secret": true}\n', encoding="utf-8")
    (dest_repo / "backend" / "data" / "weapon_bases.json").symlink_to(outside)

    with pytest.raises(RuntimeError, match="symlink"):
        sd.sync_data(
            dest_repo,
            upstream_url=str(upstream),
            source_ref="HEAD",
            options=sd.SyncOptions(dry_run=False, allow_dirty=True, update_reference=False),
        )


def test_escape_scanner_ignores_sys_path_shadowing(tmp_path: Path) -> None:
    shadow = tmp_path / "shadow"
    shadow.mkdir()
    (shadow / "_escape_scan.py").write_text(
        "from collections import Counter\n\ndef collect_escapes(root):\n    return Counter()\n",
        encoding="utf-8",
    )

    repo = tmp_path / "repo"
    (repo / "backend").mkdir(parents=True)
    (repo / "backend" / "bad.py").write_text("x = 1  # type: ignore\n", encoding="utf-8")
    (repo / "policy").mkdir()
    (repo / "policy" / "diagnostic-baseline.json").write_text('{"counts": {}}\n', encoding="utf-8")

    saved_path = list(sys.path)
    saved_escape_mod = sys.modules.pop("_escape_scan", None)
    saved_poa_mod = sys.modules.pop("_poa_escape_scan", None)
    try:
        sys.path.insert(0, str(shadow))
        for mod_name, script_name in (
            ("_test_fitness_shadow", "fitness_checks.py"),
            ("_test_ratchet_shadow", "check_diagnostic_ratchet.py"),
        ):
            sys.modules.pop("_poa_escape_scan", None)
            spec = importlib.util.spec_from_file_location(mod_name, REPO / "scripts" / script_name)
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            assert mod._load_collect_escapes() is mod.collect_escapes
            counts = mod.collect_escapes(repo)
            assert counts["escape|backend/bad.py|py_suppression"] == 1
            if script_name == "fitness_checks.py":
                err = mod._check_f10_escape_ceilings(repo)
                assert err is not None and "backend/bad.py" in err
                (repo / "policy" / "diagnostic-baseline.json").write_text(
                    '{"counts": {"escape|backend/bad.py|py_suppression": 1}}\n',
                    encoding="utf-8",
                )
                assert mod._check_f10_escape_ceilings(repo) is None
        assert sys.path[0] == str(shadow)
        assert "_escape_scan" not in sys.modules
    finally:
        sys.path[:] = saved_path
        sys.modules.pop("_poa_escape_scan", None)
        if saved_escape_mod is not None:
            sys.modules["_escape_scan"] = saved_escape_mod
        if saved_poa_mod is not None:
            sys.modules["_poa_escape_scan"] = saved_poa_mod


def test_collect_escapes_python_typescript_and_venv_exclusion(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("_test_escape_scan_direct", REPO / "scripts" / "_escape_scan.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    repo = tmp_path / "repo"
    (repo / "backend" / ".venv").mkdir(parents=True)
    (repo / "backend" / ".venv" / "ignored.py").write_text("x: Any = 1  # type: ignore\n", encoding="utf-8")
    (repo / "backend" / "app").mkdir(parents=True)
    (repo / "backend" / "app" / "sample.py").write_text(
        "from typing import Any, cast\nx: Any = cast(int, 1)  # noqa: F401\n",
        encoding="utf-8",
    )
    (repo / "frontend" / "src").mkdir(parents=True)
    ts_body = "// @ts-ignore\nconst a = x as any;\nconst b = obj!.prop;\nconst ok = (a !== b && a != null);\n"
    (repo / "frontend" / "src" / "sample.ts").write_text(ts_body, encoding="utf-8")
    (repo / "frontend" / "src" / "view.tsx").write_text(ts_body, encoding="utf-8")

    counts = mod.collect_escapes(repo)
    assert not any(key.startswith("escape|backend/.venv/") for key in counts)
    assert dict(counts) == {
        "escape|backend/app/sample.py|py_any_or_cast": 2,
        "escape|backend/app/sample.py|py_suppression": 1,
        "escape|frontend/src/sample.ts|ts_non_null": 1,
        "escape|frontend/src/sample.ts|ts_suppression": 1,
        "escape|frontend/src/sample.ts|ts_unsafe_cast": 1,
        "escape|frontend/src/view.tsx|ts_non_null": 1,
        "escape|frontend/src/view.tsx|ts_suppression": 1,
        "escape|frontend/src/view.tsx|ts_unsafe_cast": 1,
    }


def test_check_diagnostic_ratchet_collect_all_synthetic_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = importlib.util.spec_from_file_location(
        "_test_ratchet_collect", REPO / "scripts" / "check_diagnostic_ratchet.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved_poa_mod = sys.modules.pop("_poa_escape_scan", None)
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("_poa_escape_scan", None)
        if saved_poa_mod is not None:
            sys.modules["_poa_escape_scan"] = saved_poa_mod

    repo = tmp_path / "repo"
    sample = repo / "backend" / "app" / "sample.py"
    sample.parent.mkdir(parents=True)
    sample.write_text("x = 1  # type: ignore\n", encoding="utf-8")

    import json

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        exe = Path(cmd[0]).stem.lower()
        if exe == "ruff":
            out = json.dumps([{"code": "F401", "filename": str(sample)}])
            return subprocess.CompletedProcess(cmd, 1, stdout=out, stderr="")
        if exe == "pyright":
            out = json.dumps(
                {
                    "generalDiagnostics": [
                        {"file": str(sample), "severity": "error", "rule": "reportGeneralTypeIssues"},
                        {"file": str(sample), "severity": "warning", "rule": "reportUnusedVariable"},
                    ]
                }
            )
            return subprocess.CompletedProcess(cmd, 1, stdout=out, stderr="")
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(mod.shutil, "which", lambda name: f"/stub-tools/{name}")
    monkeypatch.setattr(mod.subprocess, "run", fake_run)

    counts = mod.collect_all(repo, None, None)
    assert counts == {
        "escape|backend/app/sample.py|py_suppression": 1,
        "pyright|backend/app/sample.py|reportGeneralTypeIssues": 1,
        "ruff|backend/app/sample.py|F401": 1,
    }


def test_find_bin_searches_win32_scripts_dir_and_falls_back_to_which(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    ratchet = load_script("check_diagnostic_ratchet")
    scripts_dir = tmp_path / "venv" / "Scripts"
    scripts_dir.mkdir(parents=True)
    fake_py = scripts_dir / "python.exe"
    fake_py.write_bytes(b"")
    fake_ruff = scripts_dir / "ruff.exe"
    fake_ruff.write_bytes(b"")
    monkeypatch.setattr(ratchet.sys, "platform", "win32")
    monkeypatch.setattr(ratchet.shutil, "which", lambda _name: None)
    assert ratchet._find_bin("ruff", str(fake_py)) == fake_ruff
    assert ratchet._find_bin("missing_tool", str(fake_py)) is None


def test_collect_tsc_uses_tsc_cmd_on_win32(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    ratchet = load_script("check_diagnostic_ratchet")
    fe_dir = tmp_path / "frontend"
    bin_dir = fe_dir / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    tsc_cmd = bin_dir / "tsc.cmd"
    tsc_cmd.write_text("", encoding="utf-8")
    seen_cmds: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(ratchet.sys, "platform", "win32")
    monkeypatch.setattr(ratchet.subprocess, "run", _fake_run)
    assert ratchet._collect_tsc(tmp_path, fe_dir) == {}
    assert seen_cmds == [[str(tsc_cmd), "--noEmit"]]


@pytest.mark.parametrize(
    "payload, expected_msg",
    [
        ("[]", "Diagnostic baseline must be a JSON object"),
        ('{"totals": {}}', "Diagnostic baseline must contain object fields 'totals' and 'counts'"),
        ('{"counts": {}}', "Diagnostic baseline must contain object fields 'totals' and 'counts'"),
        ('{"totals": {"ruff": "bad"}, "counts": {}}', "Diagnostic baseline 'totals' must map str to int"),
        ('{"totals": {"ruff": true}, "counts": {}}', "Diagnostic baseline 'totals' must map str to int"),
        ('{"totals": {}, "counts": {"k": "bad"}}', "Diagnostic baseline 'counts' must map str to int"),
        ('{"totals": {}, "counts": {"k": false}}', "Diagnostic baseline 'counts' must map str to int"),
    ],
)
def test_parse_diagnostic_baseline_rejects_invalid_shapes(
    load_script: Callable[[str], ModuleType],
    payload: str,
    expected_msg: str,
) -> None:
    ratchet = load_script("check_diagnostic_ratchet")
    with pytest.raises(ValueError) as exc_info:
        ratchet.parse_diagnostic_baseline(payload)
    assert str(exc_info.value) == expected_msg


def test_write_baseline_omits_tcb_governed_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    ratchet = load_script("check_diagnostic_ratchet")
    out_path = tmp_path / "diagnostic-baseline.json"
    fake_current = {
        "ruff|installer/build_release.py|S603": 4,
        "ruff|backend/app/pob_engine/__init__.py|S603": 1,
        "ruff|backend/app/main.py|S603": 1,
        "pyright|backend/app/main.py|reportUnknownMemberType": 2,
    }
    monkeypatch.setattr(ratchet, "collect_all", lambda _root, _py, _fe: fake_current)
    monkeypatch.setattr(
        "sys.argv",
        ["check_diagnostic_ratchet.py", "--write-baseline", "--baseline", str(out_path)],
    )
    assert ratchet.main() == 0
    written = ratchet.parse_diagnostic_baseline(out_path.read_text(encoding="utf-8"))
    assert written == {
        "totals": {"pyright": 2, "ruff": 1},
        "counts": {
            "pyright|backend/app/main.py|reportUnknownMemberType": 2,
            "ruff|backend/app/main.py|S603": 1,
        },
    }


def test_check_diagnostic_ratchet_edge_parsers_and_main_check_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    import json
    import types

    ratchet = load_script("check_diagnostic_ratchet")

    with pytest.raises(ValueError, match="Expected JSON list"):
        ratchet._parse_ruff_items("{}")
    assert ratchet._parse_ruff_items('["bad", {"code": "F401", "filename": "a.py"}]') == [{"code": "F401", "filename": "a.py"}]

    with pytest.raises(ValueError, match="Expected JSON object"):
        ratchet._parse_pyright_diags("[]")
    assert ratchet._parse_pyright_diags('{"generalDiagnostics": "bad"}') == []
    assert ratchet._parse_pyright_diags('{"generalDiagnostics": ["skip", {"severity": "error", "file": "a.py"}]}') == [
        {"severity": "error", "rule": "unknown", "file": "a.py"}
    ]

    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "fitness_checks.py").write_text("x = 1\n", encoding="utf-8")
    targets = ratchet._backend_tool_targets(repo)
    assert len(targets) == 2
    assert ratchet._rel(repo, "app/x.py", base=repo / "backend") == "backend/app/x.py"
    assert ratchet._rel(repo, "/outside/x.py") == "/outside/x.py"

    stub_spec = types.SimpleNamespace(loader=types.SimpleNamespace(exec_module=lambda _m: None))
    monkeypatch.setitem(sys.modules, "_poa_escape_scan", types.SimpleNamespace(__file__="/nonexistent"))
    monkeypatch.setattr(ratchet.importlib.util, "spec_from_file_location", lambda *_a, **_k: stub_spec)
    monkeypatch.setattr(ratchet.importlib.util, "module_from_spec", lambda _s: types.SimpleNamespace())
    with pytest.raises(RuntimeError, match="Missing callable collect_escapes"):
        ratchet._load_collect_escapes()
    monkeypatch.undo()

    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps({"totals": {"ruff": 2}, "counts": {"ruff|backend/app/main.py|F401": 2}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(ratchet, "collect_all", lambda _r, _p, _f: {"ruff|backend/app/main.py|F401": 1})
    monkeypatch.setattr(sys, "argv", ["check_diagnostic_ratchet.py", "--check", "--baseline", str(baseline_path)])
    assert ratchet.main() == 0

    monkeypatch.setattr(ratchet, "collect_all", lambda _r, _p, _f: {"ruff|backend/app/main.py|F401": 3})
    assert ratchet.main() == 1


def test_escape_scan_handles_missing_backend_and_extra_tcb_targets(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("_test_escape_extra", REPO / "scripts" / "_escape_scan.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    repo = tmp_path / "repo"
    (repo / "frontend" / "src").mkdir(parents=True)
    (repo / "frontend" / "src" / "clean.ts").write_text("export const x = 1;\n", encoding="utf-8")
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "fitness_checks.py").write_text("from typing import cast as c\nX = Any\n", encoding="utf-8")
    (repo / "backend" / "app").mkdir(parents=True)
    (repo / "backend" / "app" / "clean.py").write_text("def f() -> int:\n    return 1\n", encoding="utf-8")

    counts = mod.collect_escapes(repo)
    assert dict(counts) == {"escape|scripts/fitness_checks.py|py_any_or_cast": 2}


def test_fitness_checks_in_process_main_and_guard_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_script: Callable[[str], ModuleType],
) -> None:
    import types

    fc = load_script("fitness_checks")
    monkeypatch.setattr(sys, "argv", ["fitness_checks.py", "--root", str(REPO)])
    assert fc.main() == 0

    stub_spec = types.SimpleNamespace(loader=types.SimpleNamespace(exec_module=lambda _m: None))
    monkeypatch.setitem(sys.modules, "_poa_escape_scan", types.SimpleNamespace(__file__="/nonexistent"))
    monkeypatch.setattr(fc.importlib.util, "spec_from_file_location", lambda *_a, **_k: stub_spec)
    monkeypatch.setattr(fc.importlib.util, "module_from_spec", lambda _s: types.SimpleNamespace())
    with pytest.raises(RuntimeError, match="Missing callable collect_escapes"):
        fc._load_collect_escapes()
    monkeypatch.undo()

    bad_mod = types.SimpleNamespace(ALLOWED_RELEASE_PREFIXES=(123,), ALLOWED_RELEASE_EXACT=set(), verify_archive=lambda: None)
    assert "must be strings" in (fc._validate_build_release_mod(bad_mod) or "")
    tcb_file = fc.TCB_PYTHON_FILES[0]
    assert "TCB zero-debt" in (fc._check_one_escape_ceiling(f"escape|{tcb_file}|py_any_or_cast", 1, {}, frozenset(fc.TCB_ALL_FILES)) or "")


def test_fitness_checks_in_process_exec_ast_edge_cases(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    snippets = [
        ("pty_call.py", "import pty\npty.spawn(['sh'])\n", 1),
        ("asub_alias.py", "import asyncio.subprocess as asub\nasub.create_subprocess_exec('x')\n", 1),
        ("asub_ga.py", "import asyncio.subprocess as asub\ngetattr(asub, dyn)\n", 1),
        ("imp_star.py", "from importlib import *\nimport_module(name='os')\n", 1),
        ("os_star.py", "from os import *\nfrom pty import *\nsystem('x')\n", 1),
        ("os_from.py", "from os import system\nsystem('x')\n", 1),
        ("os_benign.py", "import os\nx = os.path.join('a', 'b')\ny = getattr(obj, 'system')\n", 0),
        ("sub_attrs.py", "import subprocess\nfn = subprocess.run\nsubprocess.__getattribute__('run')\n", 2),
        ("async_dyn.py", "import asyncio\ngetattr(asyncio, dyn_name)\n", 1),
        ("imp_only.py", "import importlib\nimportlib.import_module('os')\n", 1),
    ]
    for name, code, min_hits in snippets:
        p = tmp_path / name
        p.write_text(code, encoding="utf-8")
        hits = fc._count_exec_call_sites(p, code)
        assert len(hits) >= min_hits, f"{name}: {hits}"

    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "bad.py").write_text("import os\nos.system('x')\n", encoding="utf-8")
    err = fc._check_f03_exec_ceilings(tmp_path, {"backend/app/missing.py": "", "backend/app/bad.py": "import os\nos.system('x')\n"})
    assert err is not None and "exec call-site ceiling exceeded" in err


def test_fitness_checks_in_process_f12_test_fallback(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    (tmp_path / "backend" / "app" / "security").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "backend" / "app" / "security" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "backend" / "app" / "security" / "helper.py").write_text(
        "def helper_only_in_test() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    (tmp_path / "backend" / "app" / "reexp.py").write_text(
        "from app.security.helper import helper_only_in_test as aliased_helper\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    test_file = tmp_path / "tests" / "test_helper.py"
    test_file.write_text("from app.reexp import aliased_helper\ndef test_h() -> None:\n    assert aliased_helper() == 1\n", encoding="utf-8")
    assert fc._check_f12_no_unreferenced_ai_security_exports(tmp_path) is None

    test_file.write_text("def test_noop() -> None:\n    pass\n", encoding="utf-8")
    err = fc._check_f12_no_unreferenced_ai_security_exports(tmp_path)
    assert err is not None and "helper_only_in_test is unreferenced" in err

