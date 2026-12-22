"""Switching chats mid-answer must not lose the assistant reply or its thinking steps."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import app.agent as agent
import app.main as main_mod
from app.config import Settings
from app.security.http_guard import get_server_token
from app.sessions import SessionStore


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> SessionStore:
    s = SessionStore(db_path=tmp_path / "sessions.db")
    monkeypatch.setattr(agent, "session_store", s)
    monkeypatch.setattr(main_mod, "session_store", s)
    return s


def _auth_headers() -> list[tuple[bytes, bytes]]:
    return [
        (b"content-type", b"application/json"),
        (b"host", b"127.0.0.1:8765"),
        (b"x-poa-token", get_server_token().encode("ascii")),
    ]


async def _post_chat_and_leave_after_first_token(body: bytes) -> None:
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": "/api/chat", "raw_path": b"/api/chat",
        "query_string": b"", "root_path": "",
        "headers": _auth_headers(),
        "server": ("127.0.0.1", 8765), "client": ("127.0.0.1", 5000),
    }
    got_token = asyncio.Event()
    request_sent = False

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await got_token.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and b'"token"' in message.get("body", b""):
            got_token.set()

    await main_mod.app(scope, receive, send)


def test_reply_and_statuses_are_saved_when_the_client_leaves_mid_answer(store: SessionStore):
    sid = store.create_session()["id"]

    async def slow_ai_turn(**_kw):
        yield {"type": "status", "tool": "gemini", "label": "Thinking..."}
        yield {"type": "status", "tool": "gemini", "label": "Thinking..."}
        yield {"type": "token", "text": "Part one. "}
        await asyncio.sleep(0.2)
        yield {"type": "status", "tool": "poe2_wiki_search", "label": "Searching the wiki..."}
        yield {"type": "token", "text": "Part two."}
        yield {
            "type": "_turn_result",
            "conversation_id": "",
            "response": "Part one. Part two.",
            "streamed_any_delta": True,
        }

    async def _go() -> None:
        body = json.dumps({"messages": [{"role": "user", "content": "Is my build ok?"}], "session_id": sid}).encode()
        with (
            patch("app.agent.get_settings", return_value=Settings(_env_file=None, cli_provider="gemini")),
            patch("app.agent.resolve_gemini_api_key", return_value="test-key"),
            patch("app.agent._run_ai_turn", side_effect=slow_ai_turn),
        ):
            await _post_chat_and_leave_after_first_token(body)
            for _ in range(60):
                if len(store.get_messages(sid)) == 2:
                    break
                await asyncio.sleep(0.05)

    asyncio.run(_go())

    msgs = store.get_messages(sid)
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["content"] == "Part one. Part two."
    assert msgs[1]["statuses"] == [
        "Analyzing build data and live PoE 2 sources...",
        "Thinking...",
        "Searching the wiki...",
    ]


def test_cancelled_ai_turn_propagates_cancellation():
    closed = False

    async def hanging_turn(**_kw):
        nonlocal closed
        try:
            await asyncio.sleep(3600)
            yield {"type": "token", "text": "never"}
        finally:
            closed = True

    async def _go() -> None:
        async def consume() -> None:
            with (
                patch("app.agent.resolve_gemini_api_key", return_value="test-key"),
                patch("app.agent._run_ai_turn", side_effect=hanging_turn),
            ):
                async for _ in agent.stream_poe2_chat(history=[{"role": "user", "content": "hi"}]):
                    pass

        task = asyncio.create_task(consume())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_go())
    assert closed is True
