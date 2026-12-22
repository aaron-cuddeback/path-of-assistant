"""Fail-closed error handling for the Gemini-only MCP chat backend."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

from app import agent
from app.ai import mcp_chat


def _collect_chat(text: str) -> list[dict[str, object]]:
    async def go() -> list[dict[str, object]]:
        return [ev async for ev in agent.stream_poe2_chat(history=[{"role": "user", "content": text}])]

    return asyncio.run(go())


def test_missing_gemini_key_fails_closed():
    with patch.object(agent, "resolve_gemini_api_key", return_value=""):
        events = _collect_chat("What is Chaos Inoculation?")
    assert len(events) == 1
    assert events[0]["type"] == "error"
    assert "GEMINI_API_KEY" in str(events[0]["message"])


def test_disallowed_model_fails_closed():
    async def go() -> list[dict[str, object]]:
        with patch.object(mcp_chat, "resolve_gemini_api_key", return_value="test-key"):
            return [ev async for ev in mcp_chat.stream_gemini_mcp_turn("untrusted-model", "hi")]

    events = asyncio.run(go())
    assert events == [
        {
            "type": "_turn_error",
            "message": "Unsupported Gemini model: untrusted-model",
            "streamed_any_delta": False,
        }
    ]


def test_gemini_error_surfaces_cleanly_in_stream():
    async def fail_turn(**_kw: object):
        yield {"type": "_turn_error", "message": "Gemini API HTTP 429: quota exceeded", "streamed_any_delta": False}

    with (
        patch.object(agent, "resolve_gemini_api_key", return_value="test-key"),
        patch.object(agent, "_run_ai_turn", side_effect=fail_turn),
    ):
        events = _collect_chat("hello")
    assert events[-1]["type"] == "error"
    assert "429" in str(events[-1]["message"])
