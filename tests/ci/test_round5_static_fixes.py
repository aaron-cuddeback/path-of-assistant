"""Regression tests for deferred Round-5 static analyzer fixes and PR #76 verifier note."""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[2]


def _load(name: str) -> ModuleType:
    path = REPO / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_r5_test_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _write(root: Path, rel: str, body: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


def test_ci_evasion_rejects_indirect_pytest_even_after_compliant_call() -> None:
    ci = _load("_fitness_ci_evasions")
    evasions = (
        'python3 -c "import pytest; pytest.main([\'-rs\']); getattr(pytest, \'main\')([])"\n',
        'python3 -c "import pytest; pytest.main([\'-rs\']); exec(\'pytest.main([])\')"\n',
        'python3 -c "import pytest; pytest.main([\'-rs\']); m = pytest.main; m([])"\n',
        'python3 -c "import pytest; pytest.main([\'-rs\']); p = pytest; p.main([])"\n',
        'python3 -c "import pytest, sys; pytest.main([\'-rs\']); sys.modules[\'pytest\'].main([])"\n',
        'python3 -c "import pytest; pytest.main([\'-rs\']); (lambda: pytest)().main([])"\n',
        'python3 -c "from pytest import *; pytest.main([\'-rs\'])"\n',
        'python3 -c "from pytest import main as m; m([\'-rs\']); fn = m; fn([])"\n',
        'python3 -c "import pytest; pytest.main([\'-rs\']); pytest.__dict__[\'main\']([])"\n',
        'python3 -c "import pytest; pytest.main([\'-rs\']); pytest.cmdline.main([])"\n',
    )
    for snippet in evasions:
        assert ci.check_f11_script_evasions(snippet, "bash", "ci.yml") is not None, snippet

    compliant = (
        'python3 -c "import pytest; pytest.main([\'-q\', \'-rs\'])"\n',
        'python3 -c "from pytest import main as m; m([\'-rs\'])"\n',
        'python3 -c "import pytest; print(pytest.__version__)"\n',
        'python3 -c "import pytest; print(pytest.__version__); pytest.main([\'-rs\'])"\n',
    )
    for snippet in compliant:
        assert ci.check_f11_script_evasions(snippet, "bash", "ci.yml") is None, snippet


def test_f12_propagates_module_reexports_through_attr_chains_and_waves(tmp_path: Path) -> None:
    fc = _load("fitness_checks")
    repo = tmp_path / "f12_mod_reexp"
    _write(
        repo,
        "backend/app/security/mod.py",
        (
            "def via_renamed_from(): return 1\n"
            "def via_pkg_attr(): return 2\n"
            "def via_chained_mod(): return 3\n"
            "def truly_dead(): return 4\n"
        ),
    )
    _write(repo, "backend/app/reexp/__init__.py", "from app.security import mod as renamed_sub\n")
    _write(repo, "backend/app/reexp2/__init__.py", "from app.reexp import renamed_sub as sub2\n")
    _write(repo, "backend/app/caller_from.py", "from app.reexp import renamed_sub\nrenamed_sub.via_renamed_from()\n")
    _write(repo, "backend/app/caller_attr.py", "import app.reexp as rx\nrx.renamed_sub.via_pkg_attr()\n")
    _write(repo, "backend/app/caller_chain.py", "from app.reexp2 import sub2\nsub2.via_chained_mod()\n")
    err = fc._check_f12_no_unreferenced_ai_security_exports(repo) or ""
    assert "::truly_dead " in err
    for live in ("via_renamed_from", "via_pkg_attr", "via_chained_mod"):
        assert f"::{live} " not in err, f"F12 falsely flagged live export {live}: {err}"


def test_f12_unused_private_aliases_annassign_chained_and_nested(tmp_path: Path) -> None:
    fc = _load("fitness_checks")
    repo = tmp_path / "f12_priv_forms"
    _write(
        repo,
        "backend/app/security/mod.py",
        (
            "import sys\n"
            "def dead_ann(): return 1\n"
            "def dead_chained(): return 2\n"
            "def dead_if(): return 3\n"
            "def dead_else(): return 4\n"
            "def dead_try(): return 5\n"
            "def dead_except(): return 6\n"
            "def live_ann(): return 7\n"
            "def live_chained(): return 8\n"
            "def live_if(): return 9\n"
            "def live_pub_chain(): return 10\n"
            "def dead_if_false(): return 11\n"
            "def exc_type_helper(): return RuntimeError\n"
            "_DEAD_ANN: object = dead_ann\n"
            "_CHAIN_A = _CHAIN_B = dead_chained\n"
            "_LIVE_ANN: object = live_ann\n"
            "_LIVE_C1 = _LIVE_C2 = live_chained\n"
            "_PUB_MIX = PUB_REF = live_pub_chain\n"
            "if sys.platform == 'win32':\n"
            "    _IF_DEAD: object = dead_if\n"
            "    _IF_LIVE = live_if\n"
            "else:\n"
            "    _ELSE_DEAD = dead_else\n"
            "if False:\n"
            "    _SKIP_DEAD = dead_if_false\n"
            "try:\n"
            "    _TRY_DEAD = dead_try\n"
            "except exc_type_helper():\n"
            "    _EXC_DEAD: object = dead_except\n"
            "def run(): return _LIVE_ANN(), _LIVE_C2(), _IF_LIVE()\n"
            "run()\n"
        ),
    )
    err = fc._check_f12_no_unreferenced_ai_security_exports(repo) or ""
    for dead in ("dead_ann", "dead_chained", "dead_if", "dead_else", "dead_try", "dead_except", "dead_if_false"):
        assert f"::{dead} " in err, f"F12 missed dead export {dead}: {err}"
    for live in ("live_ann", "live_chained", "live_if", "live_pub_chain", "exc_type_helper", "run"):
        assert f"::{live} " not in err, f"F12 falsely flagged live export {live}: {err}"


def test_call_contracts_try_orelse_exception_runs_finalbody(tmp_path: Path) -> None:
    cc = _load("check_call_contracts")
    _write(
        tmp_path,
        "backend/app/mod.py",
        (
            "class Svc:\n"
            "    def f(self, a: int) -> None:\n"
            "        pass\n"
            "    try:\n"
            "        pass\n"
            "    except ValueError:\n"
            "        pass\n"
            "    else:\n"
            "        def f(self, a: int, b: int, c: int) -> None:\n"
            "            pass\n"
            "    finally:\n"
            "        def g(self, a: int, b: int) -> None:\n"
            "            pass\n"
            "        def f(self, a: int) -> None:\n"
            "            pass\n"
            "    try:\n"
            "        def h(self, a: int) -> None:\n"
            "            pass\n"
            "    finally:\n"
            "        def h(self, a: int, b: int) -> None:\n"
            "            pass\n"
        ),
    )
    _write(
        tmp_path,
        "backend/app/caller.py",
        "from app.mod import Svc\ndef run() -> None:\n    svc = Svc()\n    svc.f(1, 2)\n",
    )
    idx_mod = _load("_call_contracts_index")
    src = (tmp_path / "backend/app/mod.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    info = idx_mod.ModuleInfo(rel="backend/app/mod.py")
    exc_out: dict[str, object] = {}
    env = idx_mod._index_class_stmts(cls.body, info, {}, exc_out=exc_out)
    assert env["f"].max_pos == 1
    assert env["g"].max_pos == 2
    assert env["h"].max_pos == 2
    assert exc_out["f"].max_pos == 3
    assert exc_out["g"].max_pos == 2
    assert exc_out["h"].max_pos == 2
    _count, violations = cc.check_call_contracts(tmp_path)
    assert any("positional args" in v for v in violations)
