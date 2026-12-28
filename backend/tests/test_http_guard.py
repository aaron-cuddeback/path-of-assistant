"""Unit and Hypothesis ASGI fuzz tests for localhost Host/Origin/token guards."""

from __future__ import annotations

import asyncio
import os
import secrets
import stat
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from app.security import http_guard
from app.security.http_guard import (
    LocalhostSecurityMiddleware,
    cleanup_server_token,
    get_server_token,
    install_security_middleware,
    read_server_token,
    require_auth,
    token_file_path,
    verify_token_header,
    write_server_token,
)

TEST_TOKEN = secrets.token_urlsafe(24)
TEST_TOKEN_BYTES = TEST_TOKEN.encode("ascii")


@pytest.fixture(autouse=True)
def _isolate_token_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("POA_SERVER_TOKEN", TEST_TOKEN)
    monkeypatch.setenv("POA_TOKEN_FILE", str(tmp_path / "server_token"))
    monkeypatch.delenv("POA_ALLOW_TESTCLIENT", raising=False)
    monkeypatch.setattr(http_guard, "_cached_token", None)


async def _ok_app(scope: Scope, receive: Receive, send: Send) -> None:
    del scope, receive
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": b'{"ok":true}'})


async def _noop_receive() -> Message:
    return {"type": "http.request", "body": b"", "more_body": False}


def _extract_status(messages: list[Message]) -> int:
    if not messages:
        return -1
    raw_status = messages[0].get("status", -1)
    return raw_status if isinstance(raw_status, int) else -1


def _extract_body(messages: list[Message]) -> str:
    chunks = [
        msg["body"]
        for msg in messages
        if msg.get("type") == "http.response.body" and isinstance(msg.get("body"), bytes)
    ]
    return b"".join(chunks).decode("utf-8", "replace")


def _call_middleware(
    headers: list[tuple[bytes, bytes]],
    *,
    path: str = "/api/overlay/state",
    method: str | None = "GET",
    server: tuple[str, int | None] | None = ("127.0.0.1", 8765),
    scope_type: str = "http",
) -> tuple[int, str]:
    mw = LocalhostSecurityMiddleware(_ok_app)
    messages: list[Message] = []

    async def send(message: Message) -> None:
        messages.append(message)

    scope: Scope = {"type": scope_type, "path": path, "headers": headers, "server": server}
    if method is not None:
        scope["method"] = method
    asyncio.run(mw(scope, _noop_receive, send))
    return _extract_status(messages), _extract_body(messages)


@pytest.mark.parametrize(
    ("name", "headers", "path", "server", "expected"),
    [
        (
            "dup_host_good_then_evil",
            [(b"host", b"127.0.0.1:8765"), (b"host", b"evil.test"), (b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "dup_host_evil_then_good",
            [(b"host", b"evil.test"), (b"host", b"127.0.0.1:8765"), (b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "missing_host",
            [(b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "dup_origin_good_then_evil",
            [
                (b"host", b"127.0.0.1:8765"),
                (b"origin", b"http://127.0.0.1:8765"),
                (b"origin", b"http://evil.test"),
                (b"x-poa-token", TEST_TOKEN_BYTES),
            ],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "dup_origin_evil_then_good",
            [
                (b"host", b"127.0.0.1:8765"),
                (b"origin", b"http://evil.test"),
                (b"origin", b"http://127.0.0.1:8765"),
                (b"x-poa-token", TEST_TOKEN_BYTES),
            ],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "dup_token_valid_then_bad",
            [(b"host", b"127.0.0.1:8765"), (b"x-poa-token", TEST_TOKEN_BYTES), (b"x-poa-token", b"bad")],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            401,
        ),
        (
            "dup_token_bad_then_valid",
            [(b"host", b"127.0.0.1:8765"), (b"x-poa-token", b"bad"), (b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            401,
        ),
        (
            "missing_token_protected",
            [(b"host", b"127.0.0.1:8765")],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            401,
        ),
        (
            "health_exempt_without_token_or_origin",
            [(b"host", b"127.0.0.1:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            200,
        ),
        (
            "origin_port_prefix_spoof",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:8765.evil.test")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_port_99999",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:99999")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_port_neg1",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:-1")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_port_0",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:0")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_trailing_slash",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:8765/"), (b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_empty_string",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"   ")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_bad_ipv6",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://[::1")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_query",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:8765?a=1")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_fragment",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:8765#x")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_userinfo_user",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://user@127.0.0.1:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_userinfo_pass",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://:pw@127.0.0.1:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_https_rejected",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"https://127.0.0.1:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_non_loopback",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://evil.test:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_uppercase_scheme",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"HTTP://127.0.0.1:8765"), (b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            200,
        ),
        (
            "origin_ipv6_match",
            [(b"host", b"[::1]:8765"), (b"origin", b"http://[::1]:8765"), (b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            200,
        ),
        (
            "origin_ipv6_mismatch",
            [(b"host", b"[::1]:8765"), (b"origin", b"http://[::1]:9999")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_allowed_when_server_port_none",
            [(b"host", b"127.0.0.1:1234"), (b"origin", b"http://127.0.0.1:5678")],
            "/api/health",
            None,
            200,
        ),
        (
            "origin_allowed_when_server_port_zero",
            [(b"host", b"127.0.0.1:1234"), (b"origin", b"http://127.0.0.1:5678")],
            "/api/health",
            ("127.0.0.1", 0),
            200,
        ),
        (
            "host_missing_port_on_80",
            [(b"host", b"127.0.0.1"), (b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("127.0.0.1", 80),
            200,
        ),
        (
            "host_missing_port_on_8765",
            [(b"host", b"127.0.0.1"), (b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_ipv6_no_port_on_80",
            [(b"host", b"[::1]"), (b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("::1", 80),
            200,
        ),
        (
            "host_ipv6_no_port_on_8765",
            [(b"host", b"[::1]"), (b"x-poa-token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("::1", 8765),
            403,
        ),
        (
            "host_with_path",
            [(b"host", b"127.0.0.1:8765/evil")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_with_query",
            [(b"host", b"127.0.0.1:8765?evil")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_with_fragment",
            [(b"host", b"127.0.0.1:8765#evil")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_with_userinfo",
            [(b"host", b"127.0.0.1@evil.test")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_with_password",
            [(b"host", b":pw@127.0.0.1:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_non_loopback",
            [(b"host", b"evil.test:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_port_invalid_alpha",
            [(b"host", b"127.0.0.1:abc")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_port_99999",
            [(b"host", b"127.0.0.1:99999")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_empty",
            [(b"host", b"   ")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_mixed_case_header_name",
            [(b"Host", b"127.0.0.1:8765"), (b"X-POA-Token", TEST_TOKEN_BYTES)],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            200,
        ),
        (
            "host_empty_bytes",
            [(b"host", b"")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_trailing_qmark",
            [(b"host", b"127.0.0.1:8765?")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_trailing_hash",
            [(b"host", b"127.0.0.1:8765#")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_leading_at",
            [(b"host", b"@127.0.0.1:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_tab_char",
            [(b"host", b"127.0.0.1\t:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_crlf_char",
            [(b"host", b"127.0.0.1\r\n:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_nul_char",
            [(b"host", b"127.0.0.1:8765\x00")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "host_del_char",
            [(b"host", b"127.0.0.1:8765\x7f")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_empty_bytes",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_trailing_qmark",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:8765?")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_trailing_hash",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:8765#")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_leading_at",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://@127.0.0.1:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_tab_char",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1\t:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_crlf_char",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1\r\n:8765")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_nul_char",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:8765\x00")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "origin_del_char",
            [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:8765\x7f")],
            "/api/health",
            ("127.0.0.1", 8765),
            403,
        ),
        (
            "token_non_ascii_byte",
            [(b"host", b"127.0.0.1:8765"), (b"x-poa-token", b"\xff")],
            "/api/overlay/state",
            ("127.0.0.1", 8765),
            401,
        ),
    ],
)
def test_middleware_header_matrix(
    name: str,
    headers: list[tuple[bytes, bytes]],
    path: str,
    server: tuple[str, int | None] | None,
    expected: int,
) -> None:
    status, _ = _call_middleware(headers, path=path, server=server)
    assert status == expected, f"{name}: expected {expected}, got {status}"


def test_middleware_options_and_missing_method_and_non_http(monkeypatch: pytest.MonkeyPatch) -> None:
    opt_status, _ = _call_middleware([(b"host", b"127.0.0.1:8765")], method="OPTIONS")
    assert opt_status == 200

    no_method_status, _ = _call_middleware([(b"host", b"127.0.0.1:8765")], method=None)
    assert no_method_status == 401

    ws_status, _ = _call_middleware([], scope_type="websocket")
    assert ws_status == 200

    blocked_host, _ = _call_middleware([(b"host", b"testserver")], path="/api/health", server=("testserver", 80))
    assert blocked_host == 403
    blocked_origin, _ = _call_middleware(
        [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://testserver")],
        path="/api/health",
        server=("127.0.0.1", 8765),
    )
    assert blocked_origin == 403

    monkeypatch.setenv("POA_ALLOW_TESTCLIENT", "1")
    allowed_host, _ = _call_middleware([(b"host", b"testserver")], path="/api/health", server=("testserver", 80))
    assert allowed_host == 200
    allowed_origin, _ = _call_middleware(
        [(b"host", b"testserver"), (b"origin", b"http://testserver")],
        path="/api/health",
        server=("testserver", 80),
    )
    assert allowed_origin == 200


def test_server_port_non_int_ignored() -> None:
    bad_server: tuple[str, int | None] = ("127.0.0.1", None)
    status, _ = _call_middleware(
        [(b"host", b"127.0.0.1:1234"), (b"origin", b"http://127.0.0.1:5678")],
        path="/api/health",
        server=bad_server,
    )
    assert status == 200


def test_token_lifecycle_and_verify(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tf = tmp_path / "tok"
    monkeypatch.setenv("POA_TOKEN_FILE", str(tf))
    monkeypatch.delenv("POA_SERVER_TOKEN", raising=False)
    monkeypatch.setattr(http_guard, "_cached_token", None)

    assert token_file_path() == tf
    assert read_server_token() is None

    generated = write_server_token()
    assert len(generated) == 64
    assert tf.read_text(encoding="utf-8") == generated
    if os.name == "posix":
        assert stat.S_IMODE(tf.stat().st_mode) == 0o600
    assert read_server_token() == generated
    assert get_server_token() == generated

    tf.write_text("   \n", encoding="utf-8")
    assert read_server_token() is None

    tf.write_text(generated, encoding="utf-8")
    http_guard._cached_token = generated
    cleanup_server_token(expected_token="other-token")
    assert tf.is_file()
    assert http_guard._cached_token == generated

    cleanup_server_token(expected_token=generated)
    assert not tf.exists()
    assert http_guard._cached_token is None

    tf.write_text("another", encoding="utf-8")
    http_guard._cached_token = "another"
    cleanup_server_token()
    assert not tf.exists()
    assert http_guard._cached_token is None

    monkeypatch.setenv("POA_SERVER_TOKEN", TEST_TOKEN)
    assert read_server_token() == TEST_TOKEN
    assert verify_token_header(None) is False
    assert verify_token_header("") is False
    assert verify_token_header("   ") is False
    assert verify_token_header("wrong") is False
    assert verify_token_header("\xff") is False
    assert verify_token_header(TEST_TOKEN) is True
    assert verify_token_header(f"  {TEST_TOKEN}  ") is True


def test_write_server_token_rotates_stale_file_after_crash(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tf = tmp_path / "server_token"
    stale = "a" * 64
    tf.write_text(stale, encoding="utf-8")
    monkeypatch.setenv("POA_TOKEN_FILE", str(tf))
    monkeypatch.delenv("POA_SERVER_TOKEN", raising=False)
    monkeypatch.setattr(http_guard, "_cached_token", None)

    rotated = write_server_token()
    assert len(rotated) == 64
    assert rotated != stale
    assert tf.read_text(encoding="utf-8") == rotated
    assert http_guard._cached_token == rotated

    monkeypatch.setenv("POA_SERVER_TOKEN", TEST_TOKEN)
    assert write_server_token() == TEST_TOKEN
    assert tf.read_text(encoding="utf-8") == TEST_TOKEN


def test_require_auth_and_install_middleware_exact_origins_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POA_ALLOW_TESTCLIENT", "1")
    app = FastAPI()
    install_security_middleware(app, exact_origins=None)

    @app.get("/direct", dependencies=[Depends(require_auth)])
    def _direct() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(app)
    client.headers.pop("x-poa-token", None)
    assert client.get("/direct").status_code == 401
    assert client.get("/direct", headers={"X-POA-Token": "wrong"}).status_code == 401
    assert client.get("/direct", headers={"X-POA-Token": TEST_TOKEN}).status_code == 200

    from fastapi import HTTPException
    from starlette.requests import Request

    def _req_with_headers(headers: list[tuple[bytes, bytes]]) -> Request:
        scope: Scope = {
            "type": "http",
            "method": "GET",
            "path": "/direct",
            "headers": headers,
        }
        return Request(scope)

    for bad_headers in (
        [(b"x-poa-token", TEST_TOKEN_BYTES), (b"x-poa-token", b"bad")],
        [(b"x-poa-token", b"bad"), (b"x-poa-token", TEST_TOKEN_BYTES)],
        [(b"X-POA-Token", b"evil"), (b"x-poa-token", TEST_TOKEN_BYTES)],
        [(b"x-poa-token", TEST_TOKEN_BYTES), (b"X-POA-Token", b"evil")],
        [(b"x-poa-token", b"\xff")],
        [],
    ):
        with pytest.raises(HTTPException) as exc_info:
            require_auth(_req_with_headers(bad_headers))
        assert exc_info.value.status_code == 401
    require_auth(_req_with_headers([(b"X-POA-Token", TEST_TOKEN_BYTES)]))

    preflight = client.options(
        "/direct",
        headers={
            "Origin": "http://testserver",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert preflight.headers.get("access-control-allow-origin") is None


def _count_header(headers: list[tuple[bytes, bytes]], name: bytes) -> int:
    return sum(1 for k, _ in headers if k.lower() == name)


def _assert_allowed_header_counts(headers: list[tuple[bytes, bytes]]) -> None:
    assert _count_header(headers, b"host") == 1
    assert _count_header(headers, b"origin") <= 1
    assert _count_header(headers, b"x-poa-token") == 1


def _header_fuzz_strategy():
    from hypothesis import strategies as st

    host_vals = st.one_of(
        st.just(b"127.0.0.1:8765"),
        st.just(b"localhost:8765"),
        st.just(b"[::1]:8765"),
        st.just(b"127.0.0.1:99999"),
        st.just(b"127.0.0.1:8765.evil.test"),
        st.just(b"127.0.0.1:abc"),
        st.just(b"127.0.0.1:0"),
        st.just(b"127.0.0.1:-1"),
        st.just(b"127.0.0.1@evil.test"),
        st.just(b"127.0.0.1\t:8765"),
        st.text(alphabet="0123456789.:[]@/?#evilabc\t\r\n", max_size=28).map(lambda s: s.encode("latin-1", "ignore")),
    )
    origin_vals = st.one_of(
        st.just(b"http://127.0.0.1:8765"),
        st.just(b"http://127.0.0.1:8765/"),
        st.just(b"HTTP://127.0.0.1:8765"),
        st.just(b"http://127.0.0.1:8765.evil.test"),
        st.just(b"http://127.0.0.1:99999"),
        st.just(b"http://127.0.0.1:0"),
        st.just(b"http://127.0.0.1:-1"),
        st.just(b"http://[::1]:8765"),
        st.just(b"http://127.0.0.1:8765?"),
        st.just(b"http://127.0.0.1:8765#"),
        st.just(b"http://@127.0.0.1:8765"),
        st.just(b"http://127.0.0.1\t:8765"),
        st.just(b"null"),
        st.text(alphabet="httpHTTP:/[].0123456789evil@?# -\t\r\n", max_size=36).map(
            lambda s: s.encode("latin-1", "ignore")
        ),
    )
    token_vals = st.one_of(
        st.just(TEST_TOKEN_BYTES),
        st.just(b"wrong"),
        st.just(b"\xff"),
        st.binary(max_size=16),
    )
    return st.lists(
        st.one_of(
            host_vals.map(lambda v: (b"host", v)),
            origin_vals.map(lambda v: (b"origin", v)),
            token_vals.map(lambda v: (b"x-poa-token", v)),
        ),
        min_size=1,
        max_size=5,
    )


def test_raw_asgi_header_fuzz() -> None:
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    @hypothesis.settings(
        max_examples=200,
        deadline=None,
        derandomize=True,
        suppress_health_check=[hypothesis.HealthCheck.too_slow],
    )
    @hypothesis.given(
        hdrs=_header_fuzz_strategy(),
        port=st.sampled_from([8765, 80, None]),
        method=st.sampled_from(["GET", "POST"]),
    )
    def _check(hdrs: list[tuple[bytes, bytes]], port: int | None, method: str) -> None:
        server: tuple[str, int | None] | None = ("127.0.0.1", port) if port is not None else None
        status, _ = _call_middleware(hdrs, path="/api/overlay/state", method=method, server=server)
        assert status in (200, 401, 403)
        if status == 200:
            _assert_allowed_header_counts(hdrs)

    _check()
