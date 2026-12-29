"""Unit tests for PR #75 drive.py token mode, passive tree, SSE, and auth checks."""

from __future__ import annotations

import importlib.util
import io
import os
import types
import urllib.error
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from types import ModuleType, TracebackType
from typing import Self
from unittest import mock

import pytest

REPO = Path(__file__).resolve().parents[2]
DRIVE_PY = REPO / ".agents" / "skills" / "verify-path-of-assistant" / "scripts" / "drive.py"


class _FakeSseResp:
    def __init__(self, lines: list[bytes], status: int = 200) -> None:
        self._lines = lines
        self.status = status

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    def __iter__(self) -> Iterator[bytes]:
        return iter(self._lines)


def _load_drive() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_poa_verify_drive_unit", DRIVE_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_doctor_token_status_checks_presence_and_posix_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive = _load_drive()
    assert drive._doctor_token_status({}) == (False, False)
    assert drive._doctor_token_status({"token_file": ""}) == (False, False)
    assert drive._doctor_token_status({"token_file": "   "}) == (False, False)
    assert drive._doctor_token_status({"token_file": str(tmp_path / "missing")}) == (False, False)

    token_path = tmp_path / "server_token"
    token_path.write_text("secret-token\n", encoding="utf-8")
    state = {"token_file": str(token_path)}
    if os.name != "nt":
        token_path.chmod(0o644)
        assert drive._doctor_token_status(state) == (True, False)
        token_path.chmod(0o600)
        assert drive._doctor_token_status(state) == (True, True)
        token_path.chmod(0o644)
    monkeypatch.setattr(drive, "os", types.SimpleNamespace(name="nt"))
    assert drive._doctor_token_status(state) == (True, True)


def test_drive_passive_tree_validates_version_node_count_and_edges() -> None:
    drive = _load_drive()
    state: dict[str, object] = {"url": "http://127.0.0.1:8765"}
    valid_nodes: list[dict[str, int]] = [{}] * 4500
    valid_edges: list[dict[str, int]] = [{"a": 1}]

    with mock.patch.object(
        drive,
        "_http_json",
        return_value=(200, {"version": "1_0", "nodes": valid_nodes, "edges": valid_edges}),
    ):
        ok, payload = drive._drive_passive_tree(state, "tok")
    assert ok is True
    assert payload["version"] == "1_0"
    assert payload["edge_count"] == 1

    with mock.patch.object(
        drive,
        "_http_json",
        return_value=(200, {"version": "0_9", "nodes": valid_nodes, "edges": valid_edges}),
    ):
        bad_ver_ok, _ = drive._drive_passive_tree(state, "tok")
    assert bad_ver_ok is False

    with mock.patch.object(
        drive,
        "_http_json",
        return_value=(200, {"version": "1_0", "nodes": valid_nodes, "edges": []}),
    ):
        no_edges_ok, _ = drive._drive_passive_tree(state, "tok")
    assert no_edges_ok is False


def test_drive_overlay_sse_handles_connected_event_and_http_error() -> None:
    drive = _load_drive()
    state: dict[str, object] = {"url": "http://127.0.0.1:8765"}
    connected = _FakeSseResp([b": keepalive\n", b'data: {"type": "connected"}\n'])
    with mock.patch.object(drive.urllib.request, "urlopen", return_value=connected):
        ok, payload = drive._drive_overlay_sse(state, "tok")
    assert ok is True
    assert payload["first_event"] == {"type": "connected"}

    with mock.patch.object(drive.urllib.request, "urlopen", return_value=_FakeSseResp([])):
        empty_ok, empty_payload = drive._drive_overlay_sse(state, "tok")
    assert empty_ok is False
    assert empty_payload["first_event"] == {}

    sse_401 = urllib.error.HTTPError(
        "http://127.0.0.1:8765/api/overlay/events",
        401,
        "Unauthorized",
        Message(),
        io.BytesIO(b""),
    )
    with mock.patch.object(drive.urllib.request, "urlopen", side_effect=sse_401):
        err_ok, err_payload = drive._drive_overlay_sse(state, "bad")
    assert err_ok is False
    assert err_payload == {"feature": "overlay-sse", "ok": False, "status": 401, "first_event": {}}


def test_drive_auth_boundaries_checks_all_nine_probes() -> None:
    drive = _load_drive()
    state: dict[str, object] = {"port": 8765}
    calls: list[tuple[str, str, dict[str, str]]] = []
    expected_codes = [401, 401, 401, 403, 403, 403, 410, 410, 410]

    def fake_probe(port: int, method: str, path: str, headers: dict[str, str]) -> tuple[int, str]:
        assert port == 8765
        calls.append((method, path, headers))
        return expected_codes[len(calls) - 1], "{}"

    with mock.patch.object(drive, "_raw_http_probe", side_effect=fake_probe):
        ok, payload = drive._drive_auth_boundaries(state, "tok")
    assert ok is True
    assert list(payload["checks"]) == [
        "missing_token_api",
        "bad_token_api",
        "missing_token_sse",
        "evil_host_header",
        "cross_origin_header",
        "wrong_port_origin",
        "disabled_updater",
        "disabled_updater_restart",
        "disabled_updater_on_close",
    ]
    assert ("GET", "/api/health", {"Origin": "http://127.0.0.1:1"}) in calls
    for updater_path in ("/api/update", "/api/update/restart", "/api/update/on-close"):
        assert ("POST", updater_path, {"X-POA-Token": "tok"}) in calls
