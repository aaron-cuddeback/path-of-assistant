import functools
import importlib.util
import os
import secrets
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

TEST_SERVER_TOKEN = secrets.token_urlsafe(24)


def _backend_test_support() -> ModuleType:
    cached = sys.modules.get("_poa_tests_support")
    if isinstance(cached, ModuleType):
        return cached
    target = Path(__file__).resolve().parents[2] / "tests" / "_support.py"
    spec = importlib.util.spec_from_file_location("_poa_tests_support", target)
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = loaded
    spec.loader.exec_module(loaded)
    return loaded


@pytest.fixture
def release_stage_factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[Path, ModuleType]]:
    return functools.partial(_backend_test_support().make_release_stage, tmp_path, monkeypatch)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--run-exploits", action="store_true", default=False)


def _swap_env(updates: dict[str, str | None]) -> dict[str, str | None]:
    previous: dict[str, str | None] = {}
    for key, value in updates.items():
        previous[key] = os.environ.get(key)
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    return previous


@pytest.fixture(autouse=True, scope="session")
def _isolate_tmpdir(tmp_path_factory: pytest.TempPathFactory):
    """Force TMPDIR/TEMP/TMP and tempfile.tempdir into pytest's isolated temp root."""
    root_dir = tmp_path_factory.mktemp("poa_tmp")
    isolated = str(root_dir)
    prior_tempdir = tempfile.tempdir
    prior_env = _swap_env(
        {
            "TMPDIR": isolated,
            "TEMP": isolated,
            "TMP": isolated,
            "POA_ALLOW_TESTCLIENT": "1",
            "POA_SERVER_TOKEN": TEST_SERVER_TOKEN,
            "POA_TOKEN_FILE": str(root_dir / "server_token"),
        }
    )
    tempfile.tempdir = isolated
    try:
        yield isolated
    finally:
        tempfile.tempdir = prior_tempdir
        _swap_env(prior_env)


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
