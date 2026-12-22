"""Tests for the shell-free Gemini-only MCP chat backend and env scrubbing."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import httpx
import pytest
from mcp import types as mcp_types

from app.ai import mcp_chat
from app.config import Settings
from app.security.env_scrub import minimal_worker_env, scrub_env


def test_settings_coerces_legacy_cli_providers_to_gemini():
    for legacy in ("agy", "claude", "codex", "opencode", "cursor", "copilot", "qwen", "amp", "goose"):
        s = Settings(_env_file=None, cli_provider=legacy)
        assert s.cli_provider == "gemini"
        assert s.active_cli_models()["auto"] == "gemini-3.5-flash"


def test_gemini_model_allowlist_validation():
    assert mcp_chat.validate_gemini_model("") == "gemini-3.5-flash"
    assert mcp_chat.validate_gemini_model("gemini-3.5-flash-lite") == "gemini-3.5-flash-lite"
    with pytest.raises(ValueError, match="Unsupported Gemini model"):
        mcp_chat.validate_gemini_model("claude-opus-4")
    with pytest.raises(ValueError, match="Unsupported Gemini model"):
        mcp_chat.validate_gemini_model("--dangerously-skip-permissions")


def test_scrub_env_drops_secrets_and_minimal_worker_env_has_two_vars():
    base = {
        "PATH": "/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "HOME": "/home/tester",
        "GEMINI_API_KEY": "secret-gemini",
        "ANTHROPIC_API_KEY": "secret-anthropic",
        "POA_SERVER_TOKEN": "secret-token",
        "POA_CANARY_SECRET": "secret-canary",
        "AWS_SECRET_ACCESS_KEY": "secret-aws",
    }
    clean = scrub_env(base=base)
    assert clean["PATH"] == "/usr/bin:/bin"
    assert clean["PYTHONIOENCODING"] == "utf-8"
    for secret in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "POA_SERVER_TOKEN", "POA_CANARY_SECRET", "AWS_SECRET_ACCESS_KEY"):
        assert secret not in clean

    minimal = minimal_worker_env(base=base)
    assert set(minimal.keys()) == {"PATH", "LANG"}


def test_mcp_tools_to_gemini_declarations_converts_schema():
    tool = mcp_types.Tool(
        name="poe2_tree_search",
        description="Search passive tree",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"anyOf": [{"type": "string"}, {"type": "null"}], "description": "Search text"},
                "limit": {"type": "integer"},
            },
            "required": ["query"],
        },
    )
    decls = mcp_chat.mcp_tools_to_gemini_declarations([tool])
    assert len(decls) == 1
    assert decls[0]["name"] == "poe2_tree_search"
    params = decls[0]["parameters"]
    assert isinstance(params, dict)
    assert params["type"] == "OBJECT"
    assert params["required"] == ["query"]
    props = params["properties"]
    assert isinstance(props, dict)
    assert props["query"]["type"] == "STRING"
    assert props["limit"]["type"] == "INTEGER"


def test_gemini_mcp_turn_executes_allowlisted_tool_and_blocks_unknown():
    responses = [
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"functionCall": {"name": "evil_shell", "args": {"cmd": "id"}}},
                            {"functionCall": {"name": "poe2_tree_search", "args": {"query": "CI"}}},
                        ]
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
        },
        {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": "Chaos Inoculation sets Maximum Life to 1."}]
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 8},
        },
    ]
    sent_payloads: list[dict[str, object]] = []
    called_tools: list[tuple[str, dict[str, object]]] = []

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
            return mcp_types.ListToolsResult(
                tools=[
                    mcp_types.Tool(
                        name="poe2_tree_search",
                        description="Search tree",
                        input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
                    )
                ]
            )

        async def call_tool(self, name: str, args: dict[str, object]) -> mcp_types.CallToolResult:
            called_tools.append((name, args))
            return mcp_types.CallToolResult(
                content=[mcp_types.TextContent(type="text", text='{"node": "Chaos Inoculation"}')]
            )

    class _FakeStdio:
        def __init__(self, _params: object) -> None:
            pass

        async def __aenter__(self) -> tuple[object, object]:
            return (object(), object())

        async def __aexit__(self, *_exc: object) -> None:
            return None

    async def fake_post(_client: httpx.AsyncClient, _model: str, _key: str, payload: dict[str, object]) -> dict[str, object]:
        import copy

        sent_payloads.append(copy.deepcopy(payload))
        return responses.pop(0)

    async def run() -> list[dict[str, object]]:
        with (
            patch.object(mcp_chat, "resolve_gemini_api_key", return_value="test-key"),
            patch.object(mcp_chat, "stdio_client", _FakeStdio),
            patch.object(mcp_chat, "ClientSession", _FakeSession),
            patch.object(mcp_chat, "_post_gemini", side_effect=fake_post),
        ):
            return [ev async for ev in mcp_chat.stream_gemini_mcp_turn("gemini-3.5-flash", "Find CI")]

    events = asyncio.run(run())
    assert called_tools == [("poe2_tree_search", {"query": "CI"})]
    second_contents = sent_payloads[1]["contents"]
    assert isinstance(second_contents, list)
    tool_reply = second_contents[-1]["parts"]
    assert "not in the MCP allowlist" in str(tool_reply[0]["functionResponse"]["response"])
    assert events[-1]["type"] == "_turn_result"
    assert events[-1]["usage"] == {"input_tokens": 30, "output_tokens": 13, "cache_read_tokens": 0}
