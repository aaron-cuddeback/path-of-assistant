"""Targeted branch coverage tests for _fitness_common, _fitness_ci_evasions, _fitness_security_rules, _fitness_exec_evasions, and _fitness_f11_ci."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


def test_fitness_ci_evasions_pytest_rs_and_heredoc_branches(load_script: Callable[[str], ModuleType]) -> None:
    ci = load_script("_fitness_ci_evasions")
    assert ci._check_pytest_args_rs("--reportchars=s") is False
    assert ci._check_pytest_args_rs("--report-chars s") is True
    assert ci._check_pytest_args_rs("--report-chars=s") is True
    assert ci._check_pytest_args_rs("-r s") is True
    assert ci._check_pytest_args_rs("-rs") is True
    assert ci._check_pytest_args_rs("-q") is False
    assert ci._check_var_indirect_pytest("RUN_T=pytest\n$RUN_T -q", "ctx") is not None
    assert ci._check_var_indirect_pytest("RUN_T=pytest\necho ok", "ctx") is None
    assert ci._check_wrapped_and_inline_pytest("timeout 10 pytest -q", "ctx") is not None
    assert ci._check_wrapped_and_inline_pytest("timeout 10 pytest -rs", "ctx") is None
    assert ci._check_wrapped_and_inline_pytest('python3 -c "pytest.main([])"', "ctx") is not None
    heredoc = "bash <<EOF\nset +e\npytest -q\nEOF\n"
    assert ci.check_f11_script_evasions(heredoc, "bash", "job") is not None
    heredoc_var = "bash <<EOF\nT=pytest\n$T\nEOF\n"
    assert ci.check_f11_script_evasions(heredoc_var, "bash", "job") is not None
    assert ci.check_f11_script_evasions("echo ok\n", "bash", "job") is None


def test_fitness_security_rules_disk_and_error_branches(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    sec = load_script("_fitness_security_rules")
    assert sec.check_f02_ast(tmp_path) == "missing backend/"
    assert sec.check_f05_hardened(tmp_path, ()) == "missing frontend/src"
    fe = tmp_path / "frontend" / "src"
    fe.mkdir(parents=True)
    real_ts = fe / "real.ts"
    real_ts.write_text("export const x = 1;\n", encoding="utf-8")
    assert sec.check_f05_hardened(tmp_path, ("frontend/src/link.ts",)) is not None
    link_ts = fe / "link.ts"
    try:
        link_ts.symlink_to(real_ts)
    except OSError:
        pytest.skip("symlinks unavailable on this host")
    assert sec.check_f05_hardened(tmp_path, ()) is not None

    backend_dir = tmp_path / "backend" / "app"
    backend_dir.mkdir(parents=True)
    (backend_dir / "bad_cors.py").write_text("CORSMiddleware(allow_credentials=True)\n", encoding="utf-8")
    assert sec.check_f02_ast(tmp_path) is not None
    (backend_dir / "bad_cors.py").write_text("from fastapi import APIRouter\n", encoding="utf-8")
    assert sec.check_f02_ast(tmp_path) is None


def test_fitness_common_and_exec_evasions_branches(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("_fitness_common")
    assert fc.is_obj_dict({}) and not fc.is_obj_dict([])
    assert fc.is_obj_list([]) and not fc.is_obj_list(())
    assert fc.is_obj_tuple(()) and not fc.is_obj_tuple([])
    assert fc.is_obj_seq(()) and fc.is_obj_seq([]) and not fc.is_obj_seq({})
    assert fc.as_str_dict({"a": 1}) == {"a": 1}
    assert fc.as_str_dict({1: "a"}) is None
    assert fc.check_py_symlinks(SimpleNamespace(symlinks="bad"), ("scripts/",), "F13") is None
    assert fc.check_py_symlinks(SimpleNamespace(symlinks=("scripts/x.py",)), ("scripts/",), "F13") is not None

    ex = load_script("_fitness_exec_evasions")
    assert ex.check_f03_extra_trees(tmp_path, frozenset()) is None
    scripts_dir = tmp_path / "backend" / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "clean.py").write_text("x = 1\n", encoding="utf-8")
    assert ex.check_f03_extra_trees(tmp_path, frozenset()) is None
    (scripts_dir / "bad.py").write_text('eval("1")\n', encoding="utf-8")
    assert ex.check_f03_extra_trees(tmp_path, frozenset()) is not None


def test_fitness_f11_ci_composite_and_missing_lockfile_branches(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    f11 = load_script("_fitness_f11_ci")
    assert f11.check_composite_actions(tmp_path, lambda _r: "not-a-list", lambda _r: (SimpleNamespace(), RuntimeError), (lambda *_a: None, lambda *_a: None)) is None
    bad_action = tmp_path / "action.yml"
    bad_action.write_text("runs:\n  steps:\n    - run: pytest -q\n", encoding="utf-8")

    def fake_yaml(_r: Path) -> tuple[object, type[Exception]]:
        import yaml

        return yaml, yaml.YAMLError

    err = f11.check_composite_actions(tmp_path, lambda _r: [bad_action], fake_yaml, (lambda *_a: None, lambda *_a: None))
    assert err is not None

    real_dir = tmp_path / "real_action"
    real_dir.mkdir()
    real_action = real_dir / "action.yml"
    real_action.write_text("runs:\n  using: composite\n  steps:\n    - shell: bash\n      run: echo ok\n", encoding="utf-8")
    link_action = tmp_path / "link_action.yml"
    link_dir = tmp_path / "link_dir"
    try:
        link_action.symlink_to(real_action)
        link_dir.symlink_to(real_dir)
    except OSError:
        pytest.skip("symlinks unavailable on this host")
    link_err = f11.check_composite_actions(tmp_path, lambda _r: [link_action], fake_yaml, (lambda *_a: None, lambda *_a: None))
    assert link_err is not None and "symlink" in link_err
    dir_err = f11.check_composite_actions(tmp_path, lambda _r: [link_dir / "action.yml"], fake_yaml, (lambda *_a: None, lambda *_a: None))
    assert dir_err is not None and "symlink" in dir_err

    gh_repo = tmp_path / "gh_symlink_dir"
    (gh_repo / ".github" / "actions").mkdir(parents=True)
    (gh_repo / ".github" / "actions" / "linked").symlink_to(real_dir)
    ci = load_script("_fitness_ci_evasions")
    found_err = f11.check_composite_actions(gh_repo, ci.collect_composite_actions, fake_yaml, (lambda *_a: None, lambda *_a: None))
    assert found_err is not None and "symlink" in found_err


@pytest.mark.parametrize(
    ("snippet", "expect_ok"),
    [
        ("python3 -c 'import pytest; pytest.main([\"-rs\"])'", True),
        ('python3 -c "import pytest; pytest.main([\\"-rs\\"])"', True),
        ('python3 -c "import pytest; pytest.main([\\"-q\\"]) # -rs"', False),
        ('python3 -c "import pytest; pytest.main([\\"--report-chars\\", \\"f\\"])"', False),
        ("python3 -c 'import pytest; pytest.main(args=[\"--report-chars=s\"])'", True),
        ("python3 -c 'import pytest; pytest.main([\"-rf\", \"-rs\"])'", True),
        ("python3 -c 'import pytest; pytest.main([\"-rs\", \"-rf\"])'", False),
        ("python3 -c 'import pytest; pytest.main([\"--report-chars\", \"f\"])'", False),
        ("python3 -c 'import pytest; pytest.main([\"--reportchars=s\"])'", False),
        ("python3 -c 'import pytest; pytest.main([\"-q\"]) # -rs'", False),
        ("python3 -c 'import pytest; pytest.main([\"-q\", \"# -rs\"])'", False),
        ("python3 -c 'import pytest; pytest.main(args)'", False),
        ("python3 -c 'import pytest; pytest.main([\"-rs\"], **kw)'", False),
        ("python3 -c 'import pytest; pytest.main([\"-rs\"], args=[\"-q\"])'", False),
        ("python3 -c 'import pytest; pytest.main([f\"-r{s}\"])'", False),
        ("python3 -c 'import pytest; fn = pytest.main; fn([\"-q\"])'", False),
        ("python3 -c 'pytest.main([\"-rs\"]'", False),
        ("python3 -c 'print(123)'", True),
    ],
)
def test_fitness_ci_evasions_inline_pytest_ast_branches(
    load_script: Callable[[str], ModuleType],
    snippet: str,
    expect_ok: bool,
) -> None:
    ci = load_script("_fitness_ci_evasions")
    assert (ci._check_wrapped_and_inline_pytest(snippet, "ctx") is None) is expect_ok


@pytest.mark.parametrize(
    ("args", "expect_ok"),
    [
        (["-rN", "--ignore", "-rs"], False),
        (["-rN", "--deselect", "-rs"], False),
        (["-rN", "-k", "-rs"], False),
        (["-rN", "-qk", "-rs"], False),
        (["-rs", "-rN"], False),
        (["-rN", "-rs"], True),
        (["-rs", "--", "tests/"], True),
        (["--", "-rs"], False),
    ],
)
def test_pytest_rs_option_values_and_last_flag_wins(
    load_script: Callable[[str], ModuleType],
    args: list[str],
    expect_ok: bool,
) -> None:
    shell = load_script("_fitness_f11_shell")
    ci = load_script("_fitness_ci_evasions")
    joined = " ".join(args)
    inline = f"python3 -c 'import pytest; pytest.main({json.dumps(args)})'"
    assert (
        shell._has_pytest_rs_flag(args) is expect_ok
        and (ci._check_wrapped_and_inline_pytest(f"timeout 30 pytest {joined}", "ctx") is None) is expect_ok
        and (ci._check_wrapped_and_inline_pytest(f"nice pytest {joined}", "ctx") is None) is expect_ok
        and (ci._check_wrapped_and_inline_pytest(f"env X=1 pytest {joined}", "ctx") is None) is expect_ok
        and (ci._check_wrapped_and_inline_pytest(inline, "ctx") is None) is expect_ok
    )


@pytest.mark.parametrize(
    ("snippet", "expect_ok"),
    [
        ("python3 -c 'import pytest; pytest. main([])'", False),
        ('python3 -c \'import pytest; pytest. main(["-rs"])\'', True),
        ("python3 -c 'import pytest; (pytest).main([])'", False),
        ('python3 -c \'import pytest; (pytest).main(["-rs"])\'', True),
        ("python3 -c 'import pytest; pytest.\\\nmain([])'", False),
        ('python3 -c \'import pytest; pytest.\\\nmain(["-rs"])\'', True),
        ("python3 -c 'import pytest as p; p.main([])'", False),
        ('python3 -c \'import pytest as p; p.main(["-rs"])\'', True),
        ("python3 -c 'from pytest import main; main([])'", False),
        ('python3 -c \'from pytest import main; main(["-rs"])\'', True),
        ("python3 -c 'import pytest; print(pytest.__version__)'", True),
    ],
)
def test_inline_pytest_syntax_variants_and_aliases(
    load_script: Callable[[str], ModuleType],
    snippet: str,
    expect_ok: bool,
) -> None:
    ci = load_script("_fitness_ci_evasions")
    assert (ci._check_wrapped_and_inline_pytest(snippet, "ctx") is None) is expect_ok


def test_f12_intermediate_pkg_reexported_priv_and_colliding_mod(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    fc = load_script("fitness_checks")
    repo = tmp_path / "f12_r4"

    def write(rel: str, text: str) -> None:
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    # 1. Intermediate package attribute chain: from app import pkg; pkg.bridge.pkg_helper()
    write("backend/app/security/mod.py", "def pkg_helper(): return 1\ndef reexp_priv(): return 2\ndef dead_fn(): return 3\n")
    write("backend/app/pkg/__init__.py", "")
    write("backend/app/pkg/bridge.py", "from app.security.mod import pkg_helper\n")
    write("backend/app/caller_pkg.py", "from app import pkg\npkg.bridge.pkg_helper()\n")
    # 2. Re-exported private alias: mod_a._ALIAS -> mod_b.public_alias -> caller_reexp
    write("backend/app/mod_a.py", "from app.security.mod import reexp_priv\n_ALIAS = reexp_priv\n")
    write("backend/app/mod_b.py", "from app.mod_a import _ALIAS as public_alias\n")
    write("backend/app/caller_reexp.py", "from app.mod_b import public_alias\npublic_alias()\n")
    err = fc._check_f12_no_unreferenced_ai_security_exports(repo) or ""
    assert "::dead_fn " in err and "::pkg_helper " not in err and "::reexp_priv " not in err


def test_f12_colliding_module_name_does_not_shadow_import(
    tmp_path: Path,
    load_script: Callable[[str], ModuleType],
) -> None:
    f12 = load_script("_fitness_f12_exports")
    import ast

    # Simulate two files with colliding module name "app.dup": file_a defines _ALIAS locally, file_b imports _ALIAS.
    tree_a = ast.parse("_ALIAS = lambda: 1\n")
    tree_b = ast.parse("from app.security.mod import real_fn as _ALIAS\n_ALIAS()\n")
    cand = {("app.security.mod", "real_fn"): ("backend/app/security/mod.py", 1)}
    trees = [("a/dup.py", "app.dup", tree_a), ("b/dup.py", "app.dup", tree_b)]
    fsi = {"a/dup.py": {}, "b/dup.py": {"_ALIAS": ("app.security.mod", "real_fn")}}
    fa = {"a/dup.py": {}, "b/dup.py": {}}
    rsym = {("app.security.mod", "real_fn"): ("app.security.mod", "real_fn")}
    roots: set[tuple[str, str]] = set()
    edges: dict[tuple[str, str], set[tuple[str, str]]] = {("app.security.mod", "real_fn"): set()}
    f12._scan_f12_trees(trees, {"app.security.mod"}, (cand, fsi, fa, rsym), (roots, edges))
    assert ("app.security.mod", "real_fn") in f12._reachable_candidates(roots, edges)
