"""Chat tool: tell the running Path of Assistant server that the player equipped the compared item.

The chat agent runs as an external CLI and the MCP server as its own process, so both reach the
session build through the local server
(``POST /api/overlay/equip-last-compared``). All safety rules live in that endpoint; this client
only talks to a loopback address and turns every failure into a message the agent can relay.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import TypeGuard
from urllib.parse import urlsplit

DEFAULT_PORT = 8765
REQUEST_TIMEOUT_S = 120.0
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
def _data_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data"


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _read_saved_port() -> str:
    try:
        return (_data_dir() / "server_port.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def default_api_base() -> str:
    explicit = os.environ.get("POA_API_URL", "").strip()
    if explicit:
        return explicit
    port = os.environ.get("PORT", "").strip()
    if port.isdigit():
        return f"http://127.0.0.1:{port}"
    saved = _read_saved_port()
    if saved.isdigit():
        return f"http://127.0.0.1:{saved}"
    return f"http://127.0.0.1:{DEFAULT_PORT}"


def _refusal(code: str, message: str) -> dict[str, object]:
    return {"ok": False, "error": code, "message": message}


def _local_server_token() -> str:
    token = os.environ.get("POA_SERVER_TOKEN", "").strip()
    if token:
        return token
    try:
        tok_file = os.environ.get("POA_TOKEN_FILE", "").strip()
        path = Path(tok_file) if tok_file else (_data_dir() / "server_token")
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ""


def _build_loopback_request(base: str, path: str, body: Mapping[str, object]) -> urllib.request.Request | None:
    parts = urlsplit(base)
    if parts.scheme != "http" or (parts.hostname or "") not in _LOOPBACK_HOSTS:
        return None
    headers = {"Content-Type": "application/json"}
    token = _local_server_token()
    if token:
        headers["X-POA-Token"] = token
    return urllib.request.Request(
        f"{base}{path}",
        data=json.dumps(dict(body)).encode("utf-8"),
        headers=headers,
        method="POST",
    )


def _extract_http_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        parsed: object = json.loads(exc.read().decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return ""
    if not _is_obj_dict(parsed):
        return ""
    raw_detail = parsed.get("detail")
    return str(raw_detail) if raw_detail else ""


def _parse_app_response(raw_bytes: bytes, nothing: str) -> dict[str, object]:
    parsed: object = json.loads(raw_bytes.decode("utf-8"))
    if not _is_obj_dict(parsed) or "ok" not in parsed:
        return _refusal("unexpected_response", f"{nothing}: the server sent an unexpected answer.")
    return {str(k): v for k, v in parsed.items()}


def post_to_app(
    path: str,
    body: Mapping[str, object],
    api_base: str | None,
    nothing: str,
    *,
    hint: str = "",
) -> dict[str, object]:
    """POST ``body`` to the running app. ``nothing`` starts every failure message ("Nothing was equipped")."""
    base = (api_base or default_api_base()).rstrip("/")
    request = _build_loopback_request(base, path, body)
    if request is None:
        return _refusal(
            "bad_api_address",
            f"{nothing}: the tool only talks to the Path of Assistant server on this PC (127.0.0.1).",
        )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
            raw_bytes: bytes = response.read()
        return _parse_app_response(raw_bytes, nothing)
    except urllib.error.HTTPError as exc:
        detail = _extract_http_error_detail(exc)
        suffix = f" ({detail})" if detail else ""
        return _refusal("server_error", f"{nothing}: the Path of Assistant server answered HTTP {exc.code}{suffix}.")
    except (urllib.error.URLError, OSError, ValueError, UnicodeDecodeError):
        suffix = f" {hint}" if hint else ""
        return _refusal(
            "backend_unreachable",
            f"{nothing}: the Path of Assistant server could not be reached at {base}.{suffix}",
        )


def equip_last_compared(
    session_id: str | None, slot: str | None = None, api_base: str | None = None
) -> dict[str, object]:
    """Equip the item of the last overlay comparison into ``session_id``'s build.

    With ``None`` the server takes the session the comparison was made for.

    Returns the server's answer: ``{"ok": true, "item", "slot_label", "replaced", ...}`` or
    ``{"ok": false, "error", "message"}`` (nothing changed).
    """
    payload_in: dict[str, object] = {"slot": slot or None}
    if session_id is not None:
        payload_in = {"session_id": session_id.strip(), **payload_in}
    if payload_in.get("session_id") == "":
        return _refusal("no_session", "Nothing was equipped: no session id was given to the tool.")
    return post_to_app(
        "/api/overlay/equip-last-compared",
        payload_in,
        api_base,
        "Nothing was equipped",
        hint="The user can press Equipped on the overlay card instead.",
    )
