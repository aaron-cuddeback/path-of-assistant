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
from typing import Any
from urllib.parse import urlsplit

DEFAULT_PORT = 8765
REQUEST_TIMEOUT_S = 120.0
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def default_api_base() -> str:
    explicit = os.environ.get("POA_API_URL", "").strip()
    if explicit:
        return explicit
    port = os.environ.get("PORT", "").strip()
    if port.isdigit():
        return f"http://127.0.0.1:{port}"
    try:
        from pathlib import Path

        saved = (Path(__file__).resolve().parents[2] / "data" / "server_port.txt").read_text(encoding="utf-8").strip()
        if saved.isdigit():
            return f"http://127.0.0.1:{saved}"
    except OSError:
        pass
    return f"http://127.0.0.1:{DEFAULT_PORT}"


def _refusal(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": code, "message": message}


def _local_server_token() -> str:
    token = os.environ.get("POA_SERVER_TOKEN", "").strip()
    if token:
        return token
    try:
        from pathlib import Path

        tok_file = os.environ.get("POA_TOKEN_FILE", "").strip()
        path = Path(tok_file) if tok_file else (Path(__file__).resolve().parents[2] / "data" / "server_token")
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ""


def post_to_app(
    path: str, body: dict[str, Any], api_base: str | None, nothing: str, hint: str = ""
) -> dict[str, Any]:
    """POST ``body`` to the running app. ``nothing`` starts every failure message ("Nothing was equipped")."""
    base = (api_base or default_api_base()).rstrip("/")
    parts = urlsplit(base)
    if parts.scheme != "http" or (parts.hostname or "") not in _LOOPBACK_HOSTS:
        return _refusal(
            "bad_api_address",
            f"{nothing}: the tool only talks to the Path of Assistant server on this PC (127.0.0.1).",
        )
    headers = {"Content-Type": "application/json"}
    token = _local_server_token()
    if token:
        headers["X-POA-Token"] = token
    request = urllib.request.Request(
        f"{base}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:  # noqa: S310 - loopback only
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = str(json.loads(exc.read().decode("utf-8")).get("detail") or "")
        except Exception:  # noqa: BLE001
            pass
        return _refusal(
            "server_error",
            f"{nothing}: the Path of Assistant server answered HTTP {exc.code}" + (f" ({detail})" if detail else "") + ".",
        )
    except (urllib.error.URLError, OSError, ValueError):
        return _refusal(
            "backend_unreachable",
            f"{nothing}: the Path of Assistant server could not be reached at {base}." + (f" {hint}" if hint else ""),
        )
    if not isinstance(payload, dict) or "ok" not in payload:
        return _refusal("unexpected_response", f"{nothing}: the server sent an unexpected answer.")
    return payload


def equip_last_compared(
    session_id: str | None, slot: str | None = None, api_base: str | None = None
) -> dict[str, Any]:
    """Equip the item of the last overlay comparison into ``session_id``'s build.

    With ``None`` the server takes the session the comparison was made for.

    Returns the server's answer: ``{"ok": true, "item", "slot_label", "replaced", ...}`` or
    ``{"ok": false, "error", "message"}`` (nothing changed).
    """
    payload_in: dict[str, Any] = {"slot": slot or None}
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
