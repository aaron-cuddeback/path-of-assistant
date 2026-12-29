"""Adversarial evasion red-team suite for F01-F14 and check_diagnostic_ratchet.py."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load(name: str) -> ModuleType:
    key = f"_redteam_{name}"
    spec = importlib.util.spec_from_file_location(key, REPO / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def _write(base: Path, rel: str, text: str) -> Path:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _routes_block() -> str:
    return "\n".join(f"@app.get('/api/r{i}')\ndef r{i}(): return {i}\n" for i in range(11))


def test_f01_f02_f04_evasions(tmp_path: Path) -> None:
    sec = _load("_fitness_security_rules")

    # F01: dead if False + order swap
    f1 = tmp_path / "f01"
    main_dead = _write(f1, "main.py", "if False:\n    install_security_middleware(app)\n" + _routes_block())
    guard_ok = _write(
        f1,
        "guard.py",
        "def install_security_middleware(app):\n    app.add_middleware(CORSMiddleware)\n    app.add_middleware(LocalhostSecurityMiddleware)\n",
    )
    assert sec.check_f01_ast(main_dead, guard_ok) is not None
    main_ok = _write(f1, "main_ok.py", "install_security_middleware(app)\n" + _routes_block())
    guard_swap = _write(
        f1,
        "guard_swap.py",
        "def install_security_middleware(app):\n    app.add_middleware(LocalhostSecurityMiddleware)\n    app.add_middleware(CORSMiddleware)\n",
    )
    assert sec.check_f01_ast(main_ok, guard_swap) is not None

    # F02: **kwargs unpack, allow_credentials, regex
    for idx, body in enumerate(
        (
            "app.add_middleware(CORSMiddleware, **cfg)\n",
            "CORSMiddleware(app, allow_credentials=True)\n",
            "x = {'allow_origin_regex': '.*'}\n",
        )
    ):
        r2 = tmp_path / f"f02_{idx}"
        _write(r2, "backend/app/m.py", body)
        assert sec.check_f02_ast(r2) is not None

    # F04: banned updater import & anthropic req
    r4a = tmp_path / "f04a"
    _write(r4a, "backend/app/updater.py", "import httpx\ndef is_protected_path(p): return False\n")
    assert sec.check_f04_ast(r4a, ()) is not None
    r4b = tmp_path / "f04b"
    _write(r4b, "backend/app/updater.py", "from zipfile import ZipFile\ndef is_protected_path(p): return False\n")
    assert sec.check_f04_ast(r4b, ()) is not None
    r4c = tmp_path / "f04c"
    _write(r4c, "backend/app/updater.py", "def is_protected_path(p): return False\n")
    _write(r4c, "backend/requirements.txt", "anthropic==0.40.0\n")
    assert sec.check_f04_ast(r4c, ()) is not None


def test_f05_f06_evasions(tmp_path: Path) -> None:
    sec = _load("_fitness_security_rules")

    # F05: bracket EventSource, concat, CSS remote font, sendBeacon, symlink
    for idx, (rel, body) in enumerate(
        (
            ("frontend/src/a.ts", "const x = window['EventSource'];\n"),
            ("frontend/src/b.ts", "const x = 'Event' + 'Source';\n"),
            ("frontend/src/c.css", "@import url(https://fonts.googleapis.com/css);\n"),
            ("frontend/src/d.ts", "navigator['sendBeacon']('/x');\n"),
        )
    ):
        r5 = tmp_path / f"f05_{idx}"
        _write(r5, rel, body)
        assert sec.check_f05_hardened(r5, ()) is not None
    r5s = tmp_path / "f05_sym"
    _write(r5s, "frontend/src/ok.ts", "export const ok = 1;\n")
    assert sec.check_f05_hardened(r5s, ("frontend/src/link.ts",)) is not None

    # F06: Lua comment hiding required clause + dead verify_worker_sandbox_enforced
    r6 = tmp_path / "f06"
    _write(
        r6,
        "backend/app/pob_engine/capability_jail.lua",
        '-- find("..", 1, true)\npackage.path = ""\npackage.loaders[2] = _jailed_lua_loader\nio.stdout = nil\nio.write = nil\nbyte(1) == 27\n',
    )
    _write(r6, "backend/app/pob_engine/worker.py", "CAPABILITY_JAIL_LUA = 1\nif False:\n    verify_worker_sandbox_enforced()\n")
    _write(r6, "backend/app/security/pob_sandbox.py", "--mount --map-root-user CREATE_SUSPENDED IsProcessInJob apply_linux_fs_isolation\n")
    _write(r6, "backend/app/pob_engine/__init__.py", "import pob_sandbox\n")
    assert sec.check_f06_ast(r6) is not None


def test_f03_evasions(tmp_path: Path) -> None:
    ex = _load("_fitness_exec_evasions")
    samples = (
        'x = "--yo" + "lo"\n',
        "import os\nenv = dict(os.environ)\n",
        "import os\nenv = os.environ.copy()\n",
        "import os\nenv = {**os.environ}\n",
        'eval("1")\n',
        'exec("1")\n',
        'import os\ngetattr(os, "sys" + "tem")("id")\n',
        'import os\nos.__dict__["system"]("id")\n',
        'import sys\nsys.modules["subprocess"]\n',
        'import importlib\nimportlib.import_module("sub" + "process")\n',
    )
    for idx, src in enumerate(samples):
        err = ex.check_f03_evasions_in_file(src, f"s{idx}.py", allow_environ=False, allow_exec=False)
        assert err is not None, f"F03 missed evasion #{idx}: {src!r}"


def test_f07_f08_f09_evasions(tmp_path: Path) -> None:
    fc = _load("fitness_checks")

    # F07: bidi in .md/.css/.mts and symlinked .py
    for ext in (".md", ".css", ".mts"):
        r7 = tmp_path / f"f07_{ext[1:]}"
        _write(r7, f"doc{ext}", "ok \u202e evil\n")
        assert fc._check_f07_trojan_source_bidi(r7) is not None
    r7s = tmp_path / "f07_sym"
    target = _write(r7s, "real.py", "x = 1\n")
    link = r7s / "link.py"
    link.symlink_to(target)
    assert fc._check_f07_trojan_source_bidi(r7s) is not None

    # F08: commented-out --require-hashes + create_zip bypass
    assert fc._check_one_setup_script("installer/setup.sh", "# pip install --require-hashes -r requirements.lock.txt\n") is not None
    assert fc._check_archive_builders_verify("def create_zip(s):\n    return s\ndef create_tar_gz(s):\n    return s\n") is not None
    assert ".env" in fc._F08_MUST_EXCLUDE
    assert "backend/app/.pytest_cache/x.py" in fc._F08_MUST_EXCLUDE

    # F09: backend.app.main, import_module, transitive cycle
    r9a = tmp_path / "f09a"
    _write(r9a, "backend/app/security/a.py", "import backend.app.main\n")
    assert fc._check_f09_acyclic_security_ai(r9a) is not None
    r9b = tmp_path / "f09b"
    _write(r9b, "backend/app/security/a.py", 'import importlib\nimportlib.import_module("app.main")\n')
    assert fc._check_f09_acyclic_security_ai(r9b) is not None
    r9c = tmp_path / "f09c"
    _write(r9c, "backend/app/security/a.py", "from app.helper import h\n")
    _write(r9c, "backend/app/helper.py", "from app.security.a import x\n")
    assert fc._check_f09_acyclic_security_ai(r9c) is not None


def test_f10_and_ratchet_policy_evasions(tmp_path: Path) -> None:
    es = _load("_escape_scan")
    dr = _load("check_diagnostic_ratchet")

    for src in (
        "x = 1  # NOQA: E501\n",
        "# pyright: basic\n",
        "# mypy: ignore-errors\n",
    ):
        c: Counter[str] = Counter()
        es._scan_python_text("backend/app/x.py", src, frozenset(), c)
        assert c["escape|backend/app/x.py|py_suppression"] >= 1, src

    for src in (
        "from typing import Any as _A\nx: _A = 1\n",
        "from typing import Any\nx: list[Any] = []\n",
        "import typing\n_c = typing.cast\n",
    ):
        c = Counter()
        es._scan_python_text("backend/app/x.py", src, frozenset(), c)
        assert c["escape|backend/app/x.py|py_any_or_cast"] >= 1, src

    # Tampered totals rejected
    with pytest.raises(ValueError, match="totals mismatch"):
        dr.parse_diagnostic_baseline(json.dumps({"totals": {"ruff": 9}, "counts": {"ruff|a.py|S603": 1}}))

    # pyproject TCB per-file-ignores rejected
    r_pfi = tmp_path / "pfi"
    _write(r_pfi, "backend/pyproject.toml", '[tool.ruff.lint.per-file-ignores]\n"app/security/*.py" = ["S603"]\n')
    with pytest.raises(RuntimeError, match="per-file-ignores"):
        dr._validate_pyproject_policy(r_pfi)

    # pyright non-strict rejected
    r_pr = tmp_path / "pr"
    _write(r_pr, "backend/pyproject.toml", '[tool.pyright]\ntypeCheckingMode = "basic"\n')
    with pytest.raises(RuntimeError, match="strict"):
        dr._validate_pyproject_policy(r_pr)

    # missing tsc fails closed unless --allow-missing-tsc
    r_tsc = tmp_path / "tsc"
    _write(r_tsc, "frontend/package.json", "{}\n")
    with pytest.raises(RuntimeError, match="tsc binary missing"):
        dr._collect_tsc(r_tsc, r_tsc / "frontend", allow_missing_tsc=False)
    assert dr._collect_tsc(r_tsc, r_tsc / "frontend", allow_missing_tsc=True) == Counter()

    # symlinked TCB file rejected
    r_sym = tmp_path / "sym"
    real = _write(r_sym, "other.py", "x = 1\n")
    tcb = r_sym / "scripts" / "fitness_checks.py"
    tcb.parent.mkdir(parents=True)
    tcb.symlink_to(real)
    with pytest.raises(RuntimeError, match="symlinked TCB"):
        dr._validate_tcb_no_symlinks(r_sym)


def test_f11_evasions(tmp_path: Path) -> None:
    fc = _load("fitness_checks")
    ci = _load("_fitness_ci_evasions")

    assert fc._has_pytest_rs_flag(["--reportchars=s"]) is False
    for bad_run in (
        "set +e\npytest -q -rs backend/tests\n",
        "if pytest -q -rs backend/tests; then echo ok; fi\n",
        "! pytest -q -rs backend/tests\n",
        "pytest -q -rs backend/tests; exit $((0))\n",
        "CMD=pytest\n$CMD -q -rs backend/tests\n",
        'python3 -c "import pytest; pytest.main([])"\n',
        "bash <<'EOF'\npytest -q -rs backend/tests || true\nEOF\n",
    ):
        assert ci.check_f11_script_evasions(bad_run, "bash", "ci.yml") is not None, bad_run
    assert ci.check_f11_script_evasions("try { pytest -q -rs backend/tests } catch {}\n", "pwsh", "ci.yml") is not None
    assert ci.check_f11_step_if_expr("false && true", "pytest -q -rs backend/tests", "ci.yml") is not None

    # Nested bash -c depth >= 5 fails closed
    import shlex

    deep = "pytest -q -rs backend/tests"
    for _ in range(5):
        deep = f"bash -c {shlex.quote(deep)}"
    err = fc._check_nested_shell_c([deep], set(), "ci.yml", 0)
    assert err is not None and "depth limit" in err

    # Composite action exit masking caught
    r11 = tmp_path / "f11_act"
    _write(
        r11,
        ".github/actions/myact/action.yml",
        "name: x\nruns:\n  using: composite\n  steps:\n    - shell: bash\n      run: pytest -q -rs backend/tests || true\n",
    )
    assert fc._check_composite_actions(r11) is not None


def test_f12_f13_f14_evasions(tmp_path: Path) -> None:
    fc = _load("fitness_checks")

    # F12: test-only ref, if False, private alias, fake decorator, unused class & lambda
    r12 = tmp_path / "f12"
    _write(
        r12,
        "backend/app/security/mod.py",
        (
            "def test_only(): return 1\n"
            "def dead_branch(): return 2\n"
            "def priv_alias(): return 3\n"
            "if False:\n    dead_branch()\n"
            "_KEEP = priv_alias\n"
            "@fake.get('/x')\n"
            "def fake_route(): return 4\n"
            "class DeadClass:\n    pass\n"
            "dead_lam = lambda: 1\n"
        ),
    )
    _write(r12, "backend/tests/test_mod.py", "from app.security.mod import test_only\ntest_only()\n")
    err12 = fc._check_f12_no_unreferenced_ai_security_exports(r12)
    assert err12 is not None
    for name in ("test_only", "dead_branch", "priv_alias", "fake_route", "DeadClass", "dead_lam"):
        assert name in err12, f"F12 missed {name}: {err12}"

    # F13 & F14: symlinks rejected, bare \r normalized
    fs = _load("_fitness_shape")
    ff = _load("_fitness_file_size")

    class _FakeSnap:
        def __init__(self, raw: dict[str, bytes], symlinks: tuple[str, ...]) -> None:
            self.raw_files = raw
            self.symlinks = symlinks

    assert fs.check_f13(_FakeSnap({}, ("scripts/link.py",)), tmp_path, {}) is not None
    assert ff.check_f14(_FakeSnap({}, ("scripts/link.py",)), tmp_path) is not None
    assert ff._count_lines(b"a\rb\rc\r") == 3


def test_f12_if_test_and_nested_const_if_siblings(tmp_path: Path) -> None:
    fc = _load("fitness_checks")
    repo = tmp_path / "f12_if"
    _write(
        repo,
        "backend/app/security/mod.py",
        (
            "def used_in_if(): return 1\n"
            "def used_in_elif(): return 2\n"
            "def used_after_const_if(): return 3\n"
            "def used_in_for_iter(): return [1]\n"
            "def used_in_ctx(): return None\n"
            "def dead_in_false(): return 4\n"
            "def dead_in_true_else(): return 5\n"
            "def top_if(): return 6\n"
            "def top_elif(): return 7\n"
            "def run(flag):\n"
            "    if used_in_if():\n"
            "        pass\n"
            "    elif used_in_elif():\n"
            "        pass\n"
            "    if True:\n"
            "        pass\n"
            "    else:\n"
            "        dead_in_true_else()\n"
            "    for _ in used_in_for_iter():\n"
            "        if False:\n"
            "            dead_in_false()\n"
            "        used_after_const_if()\n"
            "    with used_in_ctx():\n"
            "        if False:\n"
            "            dead_in_false()\n"
            "if top_if():\n"
            "    run(True)\n"
            "elif top_elif():\n"
            "    run(False)\n"
        ),
    )
    err = fc._check_f12_no_unreferenced_ai_security_exports(repo) or ""
    assert "dead_in_false" in err and "dead_in_true_else" in err
    for live in ("used_in_if", "used_in_elif", "used_after_const_if", "used_in_for_iter", "used_in_ctx", "top_if", "top_elif"):
        assert live not in err, f"F12 falsely flagged live export {live}: {err}"


def test_f12_reexport_priv_alias_and_class_keywords(tmp_path: Path) -> None:
    fc = _load("fitness_checks")
    repo = tmp_path / "f12_adv"
    _write(
        repo,
        "backend/app/security/mod.py",
        (
            "def via_priv(): return 1\n"
            "def dead_via_priv(): return 2\n"
            "def meta_helper(): return type\n"
            "def reexp_fn(): return 4\n"
            "_LIVE_ALIAS = via_priv\n"
            "_DEAD_ALIAS = dead_via_priv\n"
            "class LiveCls(metaclass=meta_helper()):\n"
            "    pass\n"
            "def run(): return _LIVE_ALIAS(), LiveCls\n"
            "run()\n"
        ),
    )
    _write(repo, "backend/app/other/__init__.py", "from app.security.mod import reexp_fn as exported\n")
    _write(repo, "backend/app/other/caller.py", "from . import exported\nexported()\n")
    err = fc._check_f12_no_unreferenced_ai_security_exports(repo) or ""
    assert "::dead_via_priv " in err
    for live in ("via_priv", "meta_helper", "reexp_fn", "LiveCls", "run"):
        assert f"::{live} " not in err, f"F12 falsely flagged live export {live}: {err}"


def test_f12_cross_module_priv_alias_attr_and_wave(tmp_path: Path) -> None:
    fc = _load("fitness_checks")
    repo = tmp_path / "f12_priv_wave"
    _write(
        repo,
        "backend/app/security/mod.py",
        "def attr_target(): return 1\ndef from_target(): return 2\ndef still_dead(): return 3\n",
    )
    _write(
        repo,
        "backend/app/helper_a.py",
        "from app.security.mod import attr_target\n_ATTR_ALIAS = attr_target\n",
    )
    _write(
        repo,
        "backend/app/helper_b.py",
        "from app.security.mod import from_target\n_FROM_ALIAS = from_target\n",
    )
    _write(repo, "backend/app/caller_attr.py", "from app import helper_a\nhelper_a._ATTR_ALIAS()\n")
    _write(repo, "backend/app/caller_from.py", "from app.helper_b import _FROM_ALIAS\n_FROM_ALIAS()\n")
    err = fc._check_f12_no_unreferenced_ai_security_exports(repo) or ""
    assert "::still_dead " in err and "::attr_target " not in err and "::from_target " not in err
