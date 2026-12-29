"""Wave 1 regression tests for secret store, HTTP guard, updater, parsers, sessions, Lua jail, MCP chat, and MCP bounds."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import shutil
import subprocess
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from pydantic import TypeAdapter, ValidationError

from app import item_parser, mobalytics_parser, pob_parser, sessions, updater
from app._mobalytics_html import _brace_after_marker, extract_preloaded_state
from app._safe_xml import parse_xml_safe
from app.ai import mcp_chat
from app.security import http_guard, secret_store

REPO = Path(__file__).resolve().parents[2]
LUA_JAIL = REPO / "backend" / "app" / "pob_engine" / "capability_jail.lua"


def _read_bytes_win_retry(target: Path, attempts_left: int = 20) -> bytes:
    try:
        return target.read_bytes()
    except PermissionError as exc:
        winerr: object = getattr(exc, "winerror", None)
        if sys.platform != "win32" or winerr not in (5, 32) or attempts_left <= 1:
            raise
        time.sleep(0.005)
        return _read_bytes_win_retry(target, attempts_left - 1)


def test_secret_store_concurrent_write_no_splice_or_null_holes(tmp_path: Path) -> None:
    target = tmp_path / "server_token"
    payloads = [b"A" * 4096 + b"_1", b"B" * 4096 + b"_2"]
    barrier = threading.Barrier(4)

    def worker(idx: int) -> None:
        barrier.wait()
        for round_idx in range(25):
            data = payloads[(idx + round_idx) % 2]
            secret_store.write_owner_only_bytes(target, data)
            seen = _read_bytes_win_retry(target)
            assert seen in payloads, f"corrupted token bytes len={len(seen)}"
            assert b"\x00" not in seen

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(worker, i) for i in range(4)]
        for future in futures:
            future.result(timeout=15)
    assert not list(tmp_path.glob("*.tmp"))


def test_secret_store_deletes_stale_keyring_on_fallback(tmp_path: Path) -> None:
    settings = tmp_path / "app_settings.json"
    settings.write_text("{}", encoding="utf-8")
    with (
        patch.object(secret_store, "_use_os_keyring", return_value=True),
        patch.object(secret_store, "_write_os_backend", return_value=False),
        patch.object(secret_store, "_delete_os_backend", return_value=True) as mock_del,
    ):
        secret_store.save_gemini_api_key("new-secret-value", settings)
    mock_del.assert_called_once_with(settings)
    assert (tmp_path / "gemini_key").is_file()


def test_http_guard_port80_leading_zero_and_nosniff(tmp_path: Path) -> None:
    assert http_guard._is_allowed_host("127.0.0.1", 80) is True
    assert http_guard._is_allowed_host("127.0.0.1:80", 80) is True
    assert http_guard._is_allowed_host("127.0.0.1:08765", 8765) is False
    assert http_guard._is_allowed_origin("http://127.0.0.1", 80) is True
    assert http_guard._is_allowed_origin("http://127.0.0.1:08765", 8765) is False
    assert http_guard._is_allowed_host("127.0.0.1:8080", 80) is False

    token_file = tmp_path / "server_token"
    with patch.object(http_guard, "_cached_token", None), patch.object(http_guard, "token_file_path", return_value=token_file):
        tok = http_guard.write_server_token()
        assert token_file.is_file()
        assert token_file.read_text(encoding="utf-8").strip() == tok

    src = (REPO / "backend" / "app" / "security" / "http_guard.py").read_text(encoding="utf-8").lower()
    assert "x-content-type-options" in src and "nosniff" in src


def test_updater_is_protected_path_normalization() -> None:
    assert updater.is_protected_path(".github/workflows/ci.yml") is True
    assert updater.is_protected_path(".env") is True
    assert updater.is_protected_path("a/../.env") is True
    assert updater.is_protected_path("../outside.py") is True
    assert updater.is_protected_path(".env.example") is False
    assert updater.is_protected_path("backend/app/config.py") is False


def test_mobalytics_redos_linear_and_url_validation() -> None:
    adversarial = "<html><script>window.__PRELOADED_STATE__ = " + ("{" * 5000) + "</script></html>"
    t0 = time.monotonic()
    with pytest.raises(ValueError):
        extract_preloaded_state(adversarial)
    assert time.monotonic() - t0 < 0.25

    for bad_url in (
        "http://mobalytics.gg/poe-2/builds/test",
        "https://user@mobalytics.gg/poe-2/builds/test",
        "https://mobalytics.gg:8443/poe-2/builds/test",
        "https://mobalytics.gg/poe-2/builds/../secret",
        "https://mobalytics.gg/diablo-4/builds/test",
    ):
        with pytest.raises(ValueError):
            mobalytics_parser._validate_mobalytics_url(bad_url)


def test_extract_preloaded_state_branches() -> None:
    assert extract_preloaded_state('window.__PRELOADED_STATE__ = {"ok": 1};') == {"ok": 1}
    with pytest.raises(ValueError):
        extract_preloaded_state("<html><body>nothing here</body></html>")
    with pytest.raises(ValueError):
        extract_preloaded_state("window.__PRELOADED_STATE__ {}")
    with pytest.raises(ValueError):
        extract_preloaded_state("a = 1; window.__PRELOADED_STATE__ {}")
    with pytest.raises(ValueError):
        extract_preloaded_state('window.__PRELOADED_STATE__ = junk {"ok": 1};')
    two = 'window.__PRELOADED_STATE__ = junk; window.__PRELOADED_STATE__ = {"ok": 2};'
    assert extract_preloaded_state(two) == {"ok": 2}
    bare_then_real = 'window.__PRELOADED_STATE__; const other = {"wrong": 1}; window.__PRELOADED_STATE__ = {"ok": 3};'
    assert extract_preloaded_state(bare_then_real) == {"ok": 3}
    with pytest.raises(ValueError):
        extract_preloaded_state('window.__PRELOADED_STATE__; const other = {"wrong": 1};')
    with pytest.raises(json.JSONDecodeError):
        extract_preloaded_state("window.__PRELOADED_STATE__ = {bad json};")


@pytest.mark.parametrize(
    ("tail", "expected"),
    [(" = {}", 3), ("={}", 1), (" {}", None), (" = junk {}", None), (" =", None), ("", None)],
)
def test_brace_after_marker_direct(tail: str, expected: int | None) -> None:
    assert _brace_after_marker(tail, 0) == expected


def test_safe_xml_rejects_billion_laughs_and_oversized() -> None:
    bomb = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]>'
        "<root>&lol2;</root>"
    )
    with pytest.raises(ValueError):
        parse_xml_safe(bomb)
    with pytest.raises(ValueError):
        parse_xml_safe("<a>" + ("x" * (20 * 1024 * 1024 + 10)) + "</a>")


def test_pob_parser_rejects_bad_base64_and_outside_xml_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        pob_parser.decode_pob_xml("not!valid!base64$$$")
    raw = zlib.compress(b"<!DOCTYPE x><PathOfBuilding2/>")
    code = base64.urlsafe_b64encode(raw).decode("ascii")
    with pytest.raises(ValueError):
        pob_parser.parse_pob_xml(pob_parser.decode_pob_xml(code))

    outside = tmp_path / "secret.xml"
    outside.write_text("<PathOfBuilding2/>", encoding="utf-8")
    assert pob_parser.read_build_xml({"pob_xml_path": str(outside)}) is None


def test_numeric_bounds_and_commas() -> None:
    huge = "1" * 150
    assert item_parser._avg_ranges(f"{huge}-{huge}") == 0.0
    assert item_parser._avg_ranges("1,234-2,500") == pytest.approx(1867.0)
    parsed = item_parser.parse_poe2_items(
        "Item Class: Two Hand Maces\nRarity: Rare\nTest\nMaul\n--------\n"
        f"Physical Damage: {huge}-{huge}\nAttacks per Second: 1.5\n"
    )
    assert len(parsed) == 1
    dps_raw = parsed[0].get("dps")
    assert isinstance(dps_raw, dict)
    assert float(dps_raw.get("physical", 0)) >= 0.0


def test_sessions_sanitizes_non_finite_json(tmp_path: Path) -> None:
    store = sessions.SessionStore(tmp_path / "sessions.db")
    created = store.create_session("wave1", loaded_build={"bad": float("nan"), "inf": float("inf")})
    loaded = created.get("loaded_build")
    assert loaded == {"bad": None, "inf": None}
    assert "allow_nan=False" in (REPO / "backend" / "app" / "sessions.py").read_text(encoding="utf-8")


def test_capability_jail_lua_blocks_reader_bytecode_jit_and_reserved() -> None:
    luajit = shutil.which("luajit")
    if luajit is None:
        pytest.skip("luajit binary not installed on this host")
    script = (
        f'dofile("{LUA_JAIL.as_posix()}")\n'
        'local function denied_ret(fn, ...)\n'
        '  local ok, val, err = pcall(fn, ...)\n'
        '  return (not ok and tostring(val):find("sandbox:", 1, true)) or (ok and val == nil and tostring(err):find("sandbox:", 1, true))\n'
        'end\n'
        'local ok1 = denied_ret(load, function() return "return 1" end)\n'
        'local ok2 = denied_ret(load, "return 1", "x", "b")\n'
        'local ok3 = pcall(require, "jit")\n'
        'local ok4 = pcall(require, "string.buffer")\n'
        'local ok5 = denied_ret(io.open, "CON", "r")\n'
        'local ok6 = denied_ret(io.open, "C:/foo.lua", "r")\n'
        'assert(ok1 and ok2 and not ok3 and not ok4 and ok5 and ok6)\n'
        'print("JAIL_OK")\n'
    )
    proc = subprocess.run([luajit, "-e", script], capture_output=True, text=True, timeout=10, check=False)
    assert proc.returncode == 0 and "JAIL_OK" in proc.stdout, proc.stdout + proc.stderr


def test_mcp_chat_limits_symlink_and_key_redaction(tmp_path: Path) -> None:
    assert mcp_chat.MAX_TOOL_CALLS_PER_ROUND == 12
    assert mcp_chat.MAX_IMAGE_BYTES == 10 * 1024 * 1024
    secret = "synthetic-redaction-fixture-987654"

    real_img = tmp_path / "real.png"
    real_img.write_bytes(b"\x89PNG\r\n\x1a\n")
    link_img = tmp_path / "link.png"
    link_img.symlink_to(real_img)
    assert mcp_chat._encode_one_image_part(str(link_img)) is None

    async def fake_post(*_args: object, **_kwargs: object) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": f"bad key {secret}"}})

    with patch.object(httpx.AsyncClient, "post", side_effect=fake_post):
        with pytest.raises(RuntimeError) as exc_info:
            asyncio.run(mcp_chat._post_gemini(httpx.AsyncClient(), "gemini-3.5-flash", secret, {}))
    assert secret not in str(exc_info.value) and "[REDACTED]" in str(exc_info.value)


def test_mcp_server_field_bounds_reject_oversized_inputs() -> None:
    import sys

    backend_dir = str(REPO / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    import mcp_server

    sig_parse = inspect.signature(mcp_server.poe2_parse_items, eval_str=True)
    with pytest.raises(ValidationError):
        TypeAdapter(sig_parse.parameters["raw_text"].annotation).validate_python("x" * 200_001)

    sig_wiki = inspect.signature(mcp_server.poe2_wiki_search, eval_str=True)
    with pytest.raises(ValidationError):
        TypeAdapter(sig_wiki.parameters["query"].annotation).validate_python("q" * 513)

    with pytest.raises(ValidationError):
        mcp_server.TradeStat(text="+10 life", min=float("nan"))


def test_mobalytics_redirects_validated_and_cross_origin_blocked() -> None:
    from app import mobalytics_parser as mp

    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        if req.url.host == "mobalytics.gg":
            return httpx.Response(301, headers={"location": "https://www.mobalytics.gg/poe-2/builds/ok"})
        if "evil" in str(req.url):
            return httpx.Response(302, headers={"location": "https://evil.example/x"})
        return httpx.Response(200, text="<html>ok</html>")

    orig_client = httpx.AsyncClient
    with patch.object(mp.httpx, "AsyncClient", lambda **kw: orig_client(transport=httpx.MockTransport(handler), **kw)):
        assert asyncio.run(mp._fetch_mobalytics_html("https://mobalytics.gg/poe-2/builds/ok")) == "<html>ok</html>"
        assert seen == ["https://mobalytics.gg/poe-2/builds/ok", "https://www.mobalytics.gg/poe-2/builds/ok"]
        with pytest.raises(ValueError):
            asyncio.run(mp._fetch_mobalytics_html("https://www.mobalytics.gg/poe-2/builds/evil"))


def test_mcp_chat_cap_function_calls_matches_model_and_response_parts() -> None:
    parts = [{"text": "thinking"}] + [{"functionCall": {"name": "poe2_parse_items", "args": {"i": i}}} for i in range(14)]
    kept, calls = mcp_chat._cap_function_calls(parts)
    assert len(calls) == mcp_chat.MAX_TOOL_CALLS_PER_ROUND == 12
    assert sum(1 for p in kept if "functionCall" in p) == 12
    assert kept[0] == {"text": "thinking"}


def test_secret_store_fallback_write_failure_preserves_keyring(tmp_path: Path) -> None:
    from app.security import secret_store as ss

    deleted: list[bool] = []
    with (
        patch.object(ss, "_write_os_backend", return_value=False),
        patch.object(ss, "_write_key_file", side_effect=OSError("disk full")),
        patch.object(ss, "_delete_os_backend", side_effect=lambda _p: deleted.append(True) or True),
    ):
        with pytest.raises(OSError, match="disk full"):
            ss.save_gemini_api_key("test-value", tmp_path / "app_settings.json")
    assert deleted == []


def test_decode_pob_xml_strips_paste_quotes_and_rejects_bad_base64() -> None:
    import base64
    import zlib

    from app import pob_parser as pp

    sample_xml = "<PathOfBuilding2><Build/></PathOfBuilding2>"
    encoded = base64.urlsafe_b64encode(zlib.compress(sample_xml.encode("utf-8"))).decode("ascii").rstrip("=")
    assert pp.decode_pob_xml(f'"{encoded}".') == sample_xml
    with pytest.raises(ValueError, match="Invalid Path of Building 2 code"):
        pp.decode_pob_xml("not!valid@base64")

