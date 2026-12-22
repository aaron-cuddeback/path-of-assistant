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

from pydantic import TypeAdapter

DEFAULT_PORT = 8765
REQUEST_TIMEOUT_S = 120.0
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_OBJ_DICT_ADAPTER: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])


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
    base = (api_base or default_api_base()).rstrip("/")
    parts = urlsplit(base)
    if parts.scheme != "http" or (parts.hostname or "") not in _LOOPBACK_HOSTS:
        return _refusal(
            "bad_api_address",
            "Nothing was equipped: the tool only talks to the Path of Assistant server on this PC (127.0.0.1).",
        )
    body = json.dumps(payload_in).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("POA_SERVER_TOKEN", "").strip()
    if not token:
        try:
            from pathlib import Path

            tok_file = os.environ.get("POA_TOKEN_FILE", "").strip()
            path = Path(tok_file) if tok_file else (Path(__file__).resolve().parents[2] / "data" / "server_token")
            if path.is_file():
                token = path.read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
    if token:
        headers["X-POA-Token"] = token
    request = urllib.request.Request(
        f"{base}/api/overlay/equip-last-compared",
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:  # noqa: S310 - loopback only
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            decoded_err: object = json.loads(exc.read().decode("utf-8"))
            if isinstance(decoded_err, dict):
                parsed_err = _OBJ_DICT_ADAPTER.validate_python(decoded_err)
                err_detail = parsed_err.get("detail")
                detail = str(err_detail or "")
        except Exception:  # noqa: BLE001
            pass
        return _refusal(
            "server_error",
            f"Nothing was equipped: the Path of Assistant server answered HTTP {exc.code}"
            + (f" ({detail})" if detail else "")
            + ".",
        )
    except (urllib.error.URLError, OSError, ValueError):
        return _refusal(
            "backend_unreachable",
            f"Nothing was equipped: the Path of Assistant server could not be reached at {base}. "
            "The user can press Equipped on the overlay card instead.",
        )
    if not isinstance(payload, dict) or "ok" not in payload:
        return _refusal("unexpected_response", "Nothing was equipped: the server sent an unexpected answer.")
    return payload
