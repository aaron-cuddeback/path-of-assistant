"""Contract tests for backend/app/ai/mcp_chat.py."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from mcp import types as mcp_types

from app.ai import mcp_chat
from app.config import Settings
from app.tools import trade_price


def test_gemini_key_source_and_resolution_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(trade_price, "SETTINGS_FILE", settings_file)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    monkeypatch.setattr(mcp_chat, "get_settings", lambda: Settings(_env_file=None, gemini_api_key=""))
    assert mcp_chat.gemini_key_source() == "none"
    assert mcp_chat.resolve_gemini_api_key() == ""

    # Whitespace-only config key counts as absent.
    monkeypatch.setattr(mcp_chat, "get_settings", lambda: Settings(_env_file=None, gemini_api_key="   "))
    assert mcp_chat.gemini_key_source() == "none"
    assert mcp_chat.resolve_gemini_api_key() == ""

    monkeypatch.setattr(mcp_chat, "get_settings", lambda: Settings(_env_file=None, gemini_api_key="  cfg-key  "))
    assert mcp_chat.gemini_key_source() == "env_file"
    assert mcp_chat.resolve_gemini_api_key() == "cfg-key"

    settings_file.write_text(json.dumps({"gemini_api_key": "  saved-key  "}), encoding="utf-8")
    assert mcp_chat.gemini_key_source() == "settings"
    assert mcp_chat.resolve_gemini_api_key() == "saved-key"

    monkeypatch.setenv("GEMINI_API_KEY", "  env-key  ")
    assert mcp_chat.gemini_key_source() == "environment"
    assert mcp_chat.resolve_gemini_api_key() == "env-key"


def test_is_allowed_gemini_model() -> None:
    assert mcp_chat.is_allowed_gemini_model("gemini-3.5-flash") is True
    assert mcp_chat.is_allowed_gemini_model("gemini-3.5-flash-lite") is True
    assert mcp_chat.is_allowed_gemini_model("claude-opus-4") is False
    assert mcp_chat.is_allowed_gemini_model("") is False


def test_convert_schema_contracts() -> None:
    # Empty/non-dict falls back to STRING.
    assert mcp_chat._convert_schema({}) == {"type": "STRING"}
    assert mcp_chat._convert_schema("invalid") == {"type": "STRING"}

    # anyOf skips empty entries and null, keeps branch description when present, inherits parent description otherwise.
    assert mcp_chat._convert_schema(
        {
            "anyOf": [{}, {"type": "null"}, {"type": "integer"}],
            "description": "parent desc",
        }
    ) == {"type": "INTEGER", "description": "parent desc"}
    assert mcp_chat._convert_schema(
        {
            "anyOf": [{"type": "null"}, {"type": "integer", "description": "branch desc"}],
            "description": "parent desc",
        }
    ) == {"type": "INTEGER", "description": "branch desc"}
    assert mcp_chat._convert_schema({"anyOf": [{"type": "null"}]}) == {"type": "STRING"}

    # type array filters out "null".
    assert mcp_chat._convert_schema({"type": ["null", "boolean"]}) == {"type": "BOOLEAN"}
    assert mcp_chat._convert_schema({"type": ["null"]}) == {"type": "STRING"}

    # Empty or non-string descriptions are omitted; non-empty string descriptions are preserved.
    assert "description" not in mcp_chat._convert_schema({"type": "string", "description": ""})
    assert "description" not in mcp_chat._convert_schema({"type": "string", "description": 123})
    assert mcp_chat._convert_schema({"type": "string", "description": "ok"}) == {"type": "STRING", "description": "ok"}

    # Arrays default missing items to STRING and preserve explicit items.
    assert mcp_chat._convert_schema({"type": "array"}) == {"type": "ARRAY", "items": {"type": "STRING"}}
    assert mcp_chat._convert_schema({"type": "array", "items": {"type": "number"}}) == {
        "type": "ARRAY",
        "items": {"type": "NUMBER"},
    }


def test_extract_tool_text_truncation_and_empty_fallback() -> None:
    exact = "x" * mcp_chat.MAX_TOOL_RESULT_CHARS
    exact_res = mcp_types.CallToolResult(content=[mcp_types.TextContent(type="text", text=exact)])
    assert mcp_chat._extract_tool_text(exact_res) == exact

    over = "x" * (mcp_chat.MAX_TOOL_RESULT_CHARS + 1)
    over_res = mcp_types.CallToolResult(content=[mcp_types.TextContent(type="text", text=over)])
    assert mcp_chat._extract_tool_text(over_res) == exact + "\n...[truncated]"

    blank_res = mcp_types.CallToolResult(content=[mcp_types.TextContent(type="text", text="   \n  ")])
    assert mcp_chat._extract_tool_text(blank_res) == "{}"


def test_post_gemini_status_and_error_detail() -> None:
    async def _run(handler: httpx.MockTransport) -> dict[str, object]:
        async with httpx.AsyncClient(transport=handler) as client:
            return await mcp_chat._post_gemini(client, "gemini-3.5-flash", "k", {"contents": []})

    ok_399 = httpx.MockTransport(lambda _req: httpx.Response(399, json={"candidates": []}))
    assert asyncio.run(_run(ok_399)) == {"candidates": []}

    err_with_msg = httpx.MockTransport(
        lambda _req: httpx.Response(400, json={"error": {"message": "bad prompt"}})
    )
    with pytest.raises(RuntimeError, match="Gemini API HTTP 400: bad prompt"):
        asyncio.run(_run(err_with_msg))

    err_empty_msg = httpx.MockTransport(lambda _req: httpx.Response(429, json={"error": {"message": ""}}))
    with pytest.raises(RuntimeError, match="Gemini API HTTP 429: request failed"):
        asyncio.run(_run(err_empty_msg))

    err_non_json = httpx.MockTransport(lambda _req: httpx.Response(502, text="gateway boom"))
    with pytest.raises(RuntimeError, match="Gemini API HTTP 502: gateway boom"):
        asyncio.run(_run(err_non_json))


def test_stream_gemini_mcp_turn_custom_server_path_and_part_text_filtering(tmp_path: Path) -> None:
    captured_args: list[list[str]] = []

    class _FakeSession:
        def __init__(self, _r: object, _w: object) -> None:
            pass

        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def initialize(self) -> None:
            return None

        async def list_tools(self) -> mcp_types.ListToolsResult:
            return mcp_types.ListToolsResult(tools=[])

    class _FakeStdio:
        def __init__(self, params: mcp_chat.StdioServerParameters) -> None:
            captured_args.append(list(params.args))

        async def __aenter__(self) -> tuple[object, object]:
            return (object(), object())

        async def __aexit__(self, *_exc: object) -> None:
            return None

    async def fake_post(
        _client: httpx.AsyncClient, _model: str, _key: str, _payload: dict[str, object]
    ) -> dict[str, object]:
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": ""},
                            {"text": 123},
                            {"text": "clean"},
                            {"text": " answer"},
                        ]
                    }
                }
            ]
        }

    custom_path = tmp_path / "custom_mcp.py"

    async def run(server_path: Path | None) -> list[dict[str, object]]:
        with (
            patch.object(mcp_chat, "resolve_gemini_api_key", return_value="test-key"),
            patch.object(mcp_chat, "stdio_client", _FakeStdio),
            patch.object(mcp_chat, "ClientSession", _FakeSession),
            patch.object(mcp_chat, "_post_gemini", side_effect=fake_post),
        ):
            return [
                ev
                async for ev in mcp_chat.stream_gemini_mcp_turn(
                    "gemini-3.5-flash", "hi", mcp_server_path=server_path
                )
            ]

    events_custom = asyncio.run(run(custom_path))
    assert captured_args[-1] == [str(custom_path)]
    assert [ev for ev in events_custom if ev["type"] == "token"] == [{"type": "token", "text": "clean answer"}]
    assert events_custom[-1]["response"] == "clean answer"

    asyncio.run(run(None))
    assert captured_args[-1] == [str(mcp_chat.MCP_SERVER_PATH)]


def test_oneshot_gemini_text_model_chain_and_part_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_models: list[str] = []
    replies: list[dict[str, object]] = [
        {"candidates": [{"content": {"parts": [{"text": None}, {"text": "  hello "}, {"text": "world  "}]}}]},
        {"candidates": [{"content": {"parts": [{"text": None}, {"text": "   "}]}}]},
        {"candidates": [{"content": {"parts": [{"text": "fallback"}]}}]},
    ]

    async def fake_post(
        _client: httpx.AsyncClient, model: str, _key: str, _payload: dict[str, object]
    ) -> dict[str, object]:
        seen_models.append(model)
        return replies.pop(0)

    monkeypatch.setattr(mcp_chat, "resolve_gemini_api_key", lambda: "test-key")
    monkeypatch.setattr(mcp_chat, "_post_gemini", fake_post)
    monkeypatch.setattr(
        mcp_chat,
        "get_settings",
        lambda: Settings(_env_file=None, selected_models={"gemini": "gemini-3.1-flash-lite"}, gemini_fast_model="gemini-3.5-flash-lite"),
    )

    assert asyncio.run(mcp_chat.oneshot_gemini_text("q", model="gemini-3.5-flash")) == "hello world"
    assert asyncio.run(mcp_chat.oneshot_gemini_text("q")) is None

    monkeypatch.setattr(
        mcp_chat,
        "get_settings",
        lambda: Settings(_env_file=None, selected_models={}, gemini_fast_model="gemini-3.5-flash-lite"),
    )
    assert asyncio.run(mcp_chat.oneshot_gemini_text("q")) == "fallback"
    assert seen_models == ["gemini-3.5-flash", "gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]
