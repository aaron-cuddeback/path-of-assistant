import os
import tempfile

import pytest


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
    monkeypatch.setattr(pob_engine, "audit_items", lambda build_xml: None)
    monkeypatch.setattr(pob_engine, "try_mods", lambda build_xml, slot, variants: None)
    monkeypatch.setattr(pob_engine, "equip_item", lambda build_xml, item_text, slot: None)
