"""Outermost localhost Host/Origin guard and per-launch X-POA-Token authentication."""

from __future__ import annotations

import hmac
import json
import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_TOKEN_FILE = REPO_ROOT / "backend" / "data" / "server_token"
TOKEN_HEADER = "x-poa-token"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_EXEMPT_API_PATHS = frozenset({"/api/health"})

_cached_token: str | None = None


def token_file_path() -> Path:
    override = os.environ.get("POA_TOKEN_FILE", "").strip()
    return Path(override) if override else DEFAULT_TOKEN_FILE


def get_server_token() -> str:
    global _cached_token
    env_tok = os.environ.get("POA_SERVER_TOKEN", "").strip()
    if env_tok:
        _cached_token = env_tok
        return env_tok
    if _cached_token:
        return _cached_token
    tf = token_file_path()
    if tf.is_file():
        existing = tf.read_text(encoding="utf-8").strip()
        if existing:
            _cached_token = existing
            return existing
    tok = secrets.token_hex(32)
    _cached_token = tok
    return tok


def write_server_token() -> str:
    """Persist the server bearer token atomically with 0600 permissions."""
    tok = get_server_token()
    tf = token_file_path()
    tf.parent.mkdir(parents=True, exist_ok=True)
    tmp = tf.with_name(f".{tf.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, tok.encode("ascii"))
    finally:
        os.close(fd)
    try:
        os.chmod(str(tmp), 0o600)
    except OSError:
        pass
    os.replace(str(tmp), str(tf))
    return tok


def cleanup_server_token(expected_token: str | None = None) -> None:
    global _cached_token
    tf = token_file_path()
    if tf.is_file():
        try:
            current = tf.read_text(encoding="utf-8").strip()
            if expected_token is None or current == expected_token:
                tf.unlink(missing_ok=True)
        except OSError:
            pass
    if expected_token is None or _cached_token == expected_token:
        _cached_token = None


def read_server_token() -> str | None:
    env_tok = os.environ.get("POA_SERVER_TOKEN", "").strip()
    if env_tok:
        return env_tok
    tf = token_file_path()
    if tf.is_file():
        try:
            val = tf.read_text(encoding="utf-8").strip()
            return val or None
        except OSError:
            return None
    return None


_FORBIDDEN_HEADER_CHARS = frozenset("\t\r\n?#@")


def _has_forbidden_header_chars(val: str) -> bool:
    return any(ch in _FORBIDDEN_HEADER_CHARS or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in val)


def _parse_host_header(raw_host: str) -> tuple[str, int | None] | None:
    if not raw_host or _has_forbidden_header_chars(raw_host):
        return None
    val = raw_host.strip().lower()
    if not val:
        return None
    try:
        parts = urlsplit(f"http://{val}")
        if parts.path or parts.query or parts.fragment or parts.username or parts.password:
            return None
        hostname = (parts.hostname or "").lower()
        return hostname, parts.port
    except ValueError:
        return None


def _is_allowed_host(raw_host: str, server_port: int | None) -> bool:
    parsed = _parse_host_header(raw_host)
    if parsed is None:
        return False
    hostname, port = parsed
    if hostname == "testserver" and os.environ.get("POA_ALLOW_TESTCLIENT") == "1":
        return True
    if hostname not in _LOOPBACK_HOSTS:
        return False
    if server_port is not None and server_port != 80 and port != server_port:
        return False
    return True


def _is_allowed_origin(raw_origin: str, server_port: int | None) -> bool:
    if not raw_origin or _has_forbidden_header_chars(raw_origin):
        return False
    val = raw_origin.strip()
    if not val:
        return False
    try:
        parts = urlsplit(val)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "http" or parts.path != "" or parts.query or parts.fragment:
        return False
    if parts.username or parts.password:
        return False
    hostname = (parts.hostname or "").lower()
    if hostname == "testserver" and os.environ.get("POA_ALLOW_TESTCLIENT") == "1":
        return True
    if hostname not in _LOOPBACK_HOSTS:
        return False
    if server_port is not None and port != server_port:
        return False
    return True


def _get_header_values(headers: list[tuple[bytes, bytes]], target: bytes) -> list[str]:
    return [v.decode("latin-1") for k, v in headers if k.lower() == target]


async def _send_json_error(send: Send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def verify_token_header(provided: str | None) -> bool:
    if not provided:
        return False
    expected = get_server_token()
    return hmac.compare_digest(provided.strip().encode("utf-8"), expected.encode("utf-8"))


def require_auth(request: Request) -> None:
    """FastAPI dependency enforcing X-POA-Token on protected routes."""
    raw_headers: list[tuple[bytes, bytes]] = list(request.scope.get("headers") or [])
    values = _get_header_values(raw_headers, TOKEN_HEADER.encode("ascii"))
    if len(values) != 1 or not verify_token_header(values[0]):
        raise HTTPException(status_code=401, detail="Missing or invalid X-POA-Token.")


class LocalhostSecurityMiddleware:
    """Pure ASGI outermost guard enforcing loopback Host, exact-port Origin, and X-POA-Token."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers: list[tuple[bytes, bytes]] = list(scope.get("headers") or [])
        server: tuple[str, int | None] | None = scope.get("server")
        server_port = server[1] if server and isinstance(server[1], int) and server[1] > 0 else None

        hosts = _get_header_values(headers, b"host")
        if len(hosts) != 1 or not _is_allowed_host(hosts[0], server_port):
            await _send_json_error(send, 403, "Rejected non-loopback or wrong-port Host header.")
            return

        origins = _get_header_values(headers, b"origin")
        if len(origins) > 1 or (origins and not _is_allowed_origin(origins[0], server_port)):
            await _send_json_error(send, 403, "Rejected cross-origin or cross-port Origin header.")
            return

        path: str = scope.get("path") or ""
        method: str = (scope.get("method") or "GET").upper()
        if path.startswith("/api/") and path not in _EXEMPT_API_PATHS and method != "OPTIONS":
            tokens = _get_header_values(headers, TOKEN_HEADER.encode("ascii"))
            if len(tokens) != 1 or not verify_token_header(tokens[0]):
                await _send_json_error(send, 401, "Missing or invalid X-POA-Token.")
                return

        await self.app(scope, receive, send)


def install_security_middleware(app: FastAPI, exact_origins: list[str] | None = None) -> None:
    """Register strict CORS inside LocalhostSecurityMiddleware so Origin/Host rejections run first."""
    origins = exact_origins or []
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-POA-Token", "Accept"],
    )
    app.add_middleware(LocalhostSecurityMiddleware)


__all__ = [
    "TOKEN_HEADER",
    "LocalhostSecurityMiddleware",
    "cleanup_server_token",
    "get_server_token",
    "install_security_middleware",
    "read_server_token",
    "require_auth",
    "token_file_path",
    "verify_token_header",
    "write_server_token",
]
