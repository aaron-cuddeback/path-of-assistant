"""Strict environment allowlists for child processes."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

SAFE_BASE_ENV_KEYS: tuple[str, ...] = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HOME",
    "USERPROFILE",
    "XDG_DATA_HOME",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "POB2_INSTALL_DIR",
    "POB2_LUAJIT_LIB",
    "TRADE_PRICE_CHECK_ENABLED",
    "POA_TOKEN_FILE",
)


def scrub_env(
    extra_allowed: Mapping[str, str] | None = None,
    *,
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a scrubbed child environment containing only allowlisted non-secret keys."""
    source = os.environ if base is None else base
    clean: dict[str, str] = {}
    for key in SAFE_BASE_ENV_KEYS:
        val = source.get(key)
        if val is not None:
            clean[key] = val
    clean["PYTHONIOENCODING"] = "utf-8"
    if extra_allowed:
        for key, val in extra_allowed.items():
            clean[key] = str(val)
    return clean


def minimal_worker_env(*, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Ultra-minimal environment for the isolated PoB2 LuaJIT worker."""
    source = os.environ if base is None else base
    env: dict[str, str] = {
        "PATH": source.get("PATH") or ("/usr/bin:/bin" if sys.platform != "win32" else ""),
        "LANG": "C.UTF-8",
    }
    if sys.platform == "win32" and source.get("SYSTEMROOT"):
        env["SYSTEMROOT"] = source["SYSTEMROOT"]
    return env
