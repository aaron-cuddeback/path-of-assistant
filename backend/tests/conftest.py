import importlib.util
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

TEST_SERVER_TOKEN = "poa-pytest-token-00000000000000000000"


def _load_support() -> ModuleType:
    key = "_poa_tests_support"
    existing = sys.modules.get(key)
    if existing is not None:
        return existing
    support_path = Path(__file__).resolve().parents[2] / "tests" / "_support.py"
    spec = importlib.util.spec_from_file_location(key, support_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {support_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def release_stage_factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[Path, ModuleType]]:
    support = _load_support()

    def _make(
        *,
        extra_files: dict[str, bytes] | None = None,
        launch_sh: bytes = b"#!/usr/bin/env bash\r\necho hi\r\n",
    ) -> tuple[Path, ModuleType]:
        return support.make_release_stage(
            tmp_path,
            monkeypatch,
            extra_files=extra_files,
            launch_sh=launch_sh,
        )

    return _make


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-exploits",
        action="store_true",
        default=False,
        help="Run exploit reproduction tests without xfail so unpatched bugs fail loudly.",
    )


@pytest.fixture(autouse=True, scope="session")
def _isolate_tmpdir(tmp_path_factory: pytest.TempPathFactory):
    """Force TMPDIR/TEMP/TMP and tempfile.tempdir into pytest's isolated temp root."""
    isolated = str(tmp_path_factory.mktemp("poa_tmp"))
    old_env = {k: os.environ.get(k) for k in ("TMPDIR", "TEMP", "TMP", "POA_ALLOW_TESTCLIENT", "POA_SERVER_TOKEN", "POA_TOKEN_FILE")}
    old_tempdir = tempfile.tempdir
    for k in ("TMPDIR", "TEMP", "TMP"):
        os.environ[k] = isolated
    os.environ["POA_ALLOW_TESTCLIENT"] = "1"
    os.environ["POA_SERVER_TOKEN"] = TEST_SERVER_TOKEN
    os.environ["POA_TOKEN_FILE"] = os.path.join(isolated, "server_token")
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


@pytest.fixture(autouse=True)
def _testclient_default_auth(monkeypatch: pytest.MonkeyPatch):
    """Inject X-POA-Token for existing unit tests using FastAPI TestClient."""
    from starlette.testclient import TestClient

    orig_init = TestClient.__init__

    def patched_init(self, app, *args, **kwargs):
        headers = dict(kwargs.get("headers") or {})
        headers.setdefault("X-POA-Token", os.environ.get("POA_SERVER_TOKEN", TEST_SERVER_TOKEN))
        kwargs["headers"] = headers
        return orig_init(self, app, *args, **kwargs)

    monkeypatch.setattr(TestClient, "__init__", patched_init)


@pytest.fixture(autouse=True)
def _no_usage_in_real_db(monkeypatch: pytest.MonkeyPatch):
    """Fake CLI turns must not count as requests in the user's own sessions.db."""
    from app.sessions import session_store

    monkeypatch.setattr(session_store, "record_cli_request", lambda provider, model: None)


@pytest.fixture(autouse=True)
def _no_real_pob2_engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """Keep unit tests from booting the user's real Path of Building 2 install.

    Tests marked with ``@pytest.mark.real_pob2`` (or in ``test_pob_engine.py``
    creating their own ``PobEngine``) bypass this stub.
    """
    if request.node.get_closest_marker("real_pob2") is not None:
        return

    from app.pob_engine import pob_engine

    monkeypatch.setattr(pob_engine, "warm_up", lambda: None)
    monkeypatch.setattr(pob_engine, "available", lambda: True)
    monkeypatch.setattr(pob_engine, "compare_item", lambda build_xml, item_text: None)
    monkeypatch.setattr(pob_engine, "skill_details", lambda build_xml: None)
    monkeypatch.setattr(pob_engine, "all_gems", lambda: None)
    monkeypatch.setattr(pob_engine, "rune_slots", lambda build_xml: None)
    monkeypatch.setattr(pob_engine, "try_runes", lambda build_xml, variants, budget_s: None)
    monkeypatch.setattr(pob_engine, "try_supports", lambda build_xml, group, variants, budget_s: None)
    monkeypatch.setattr(pob_engine, "item_mods", lambda item_text: None)
    monkeypatch.setattr(pob_engine, "audit_items", lambda build_xml: None)
    monkeypatch.setattr(pob_engine, "try_mods", lambda build_xml, slot, variants: None)
    monkeypatch.setattr(pob_engine, "trade_weights", lambda build_xml, slot, stat_weights, max_level=None: None)
    monkeypatch.setattr(pob_engine, "tree_state", lambda build_xml, depth: None)
    monkeypatch.setattr(pob_engine, "try_tree", lambda build_xml, variants, budget_s, weapon_set=None: None)
    monkeypatch.setattr(pob_engine, "apply_tree", lambda build_xml, add, remove, other_sets: None)
    monkeypatch.setattr(pob_engine, "equip_item", lambda build_xml, item_text, slot: None)
    monkeypatch.setattr(pob_engine, "pick_damage_skill", lambda build_xml, prefer="": None)
    monkeypatch.setattr(pob_engine, "dps_without_barrage", lambda build_xml: None)
