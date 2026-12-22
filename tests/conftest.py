import os
import tempfile

import pytest

XFAIL_EXPLOIT_TESTS = frozenset({
    "test_exploit_1_dns_rebinding",
    "test_exploit_2_cross_port_cors_and_unauth_overlay",
    "test_exploit_3_cli_auto_approve_and_env_leak",
    "test_exploit_4_pob2_luajit_escape_and_unsigned_updater",
})


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-exploits",
        action="store_true",
        default=False,
        help="Run exploit reproduction tests without xfail so unpatched bugs fail loudly.",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "exploit: reproduces an unpatched high-severity security bug.")
    config.addinivalue_line("markers", "real_pob2: requires POA_POB2_DIR and POA_LUAJIT_LIB.")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-exploits"):
        return
    marker = pytest.mark.xfail(strict=True, reason="Known unpatched exploit on upstream-base (551689a).")
    for item in items:
        if item.name in XFAIL_EXPLOIT_TESTS:
            item.add_marker(marker)


@pytest.fixture(autouse=True, scope="session")
def _isolate_root_tmpdir(tmp_path_factory: pytest.TempPathFactory):
    isolated = str(tmp_path_factory.mktemp("poa_root_tmp"))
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
