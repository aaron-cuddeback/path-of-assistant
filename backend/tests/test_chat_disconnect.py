"""Switching chats mid-answer must not lose the assistant reply or its thinking steps.

The frontend aborts the /api/chat stream when the user opens another chat. The CLI turn has to
keep running and its answer has to be saved with its statuses, so reopening the chat shows both.
The real ASGI app is driven directly: the client disconnects after the first token.
The AI CLI is mocked: nothing here starts a real CLI.
"""

from __future__ import annotations

import asyncio
import json
import sys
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


async def _post_chat_and_leave_after_first_token(body: bytes) -> None:
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": "/api/chat", "raw_path": b"/api/chat",
        "query_string": b"", "root_path": "",
        "headers": [(b"content-type", b"application/json"), (b"host", b"127.0.0.1:8765"), (b"x-poa-token", get_server_token().encode("ascii"))],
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

    async def slow_cli_turn(**kw):
        yield {"type": "status", "tool": "claude", "label": "Thinking..."}
        yield {"type": "status", "tool": "claude", "label": "Thinking..."}
        yield {"type": "token", "text": "Part one. "}
        await asyncio.sleep(0.2)
        yield {"type": "status", "tool": "claude", "label": "Searching the wiki..."}
        yield {"type": "token", "text": "Part two."}
        yield {
            "type": "_turn_result",
            "conversation_id": "c-1",
            "response": "Part one. Part two.",
            "streamed_any_delta": True,
        }

    async def _go() -> None:
        body = json.dumps({"messages": [{"role": "user", "content": "Is my build ok?"}], "session_id": sid}).encode()
        with (
            patch("app.agent.get_settings", return_value=Settings(_env_file=None, cli_provider="claude")),
            patch("app.agent.shutil.which", side_effect=lambda b: f"/bin/{b}"),
            patch("app.agent._run_cli_turn", side_effect=slow_cli_turn),
        ):
            await _post_chat_and_leave_after_first_token(body)
            # The CLI turn finishes in the background after the client left.
            for _ in range(60):
                if len(store.get_messages(sid)) == 2:
                    break
                await asyncio.sleep(0.05)

    asyncio.run(_go())

    msgs = store.get_messages(sid)
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["content"] == "Part one. Part two."
    # Every thinking step in order, a label repeated back to back shown once
    assert msgs[1]["statuses"] == [
        "Analyzing build data and live PoE 2 sources...",
        "Thinking...",
        "Searching the wiki...",
    ]


class _Stdin:
    def write(self, data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass


class _Silent:
    async def readline(self) -> bytes:
        await asyncio.sleep(3600)
        return b""

    async def read(self, n: int = -1) -> bytes:
        await asyncio.sleep(3600)
        return b""


class _HangingProcess:
    def __init__(self) -> None:
        self.stdin, self.stdout, self.stderr = _Stdin(), _Silent(), _Silent()
        self.returncode: int | None = None
        self.pid = -1

    async def wait(self) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9


@pytest.mark.parametrize(
    "provider", ["agy", "codex", "claude", "opencode", "cursor", "copilot", "qwen", "amp", "goose"]
)
def test_cancelled_cli_turn_kills_its_process(provider: str):
    proc = _HangingProcess()

    async def _go() -> None:
        async def spawn(*args, **kwargs):
            return proc

        async def consume() -> None:
            async for _ in agent._run_cli_turn(
                provider=provider, bin_path="cli", model="", prompt="hi", timeout_seconds=60
            ):
                pass

        with patch("asyncio.create_subprocess_exec", side_effect=spawn), patch("app.agent.subprocess.run"):
            task = asyncio.create_task(consume())
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(_go())
    assert proc.returncode == -9


async def _post_chat(body: bytes) -> list[dict]:
    """POST /api/chat to the ASGI app and return every event of the answer."""
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": "/api/chat", "raw_path": b"/api/chat",
        "query_string": b"", "root_path": "",
        "headers": [(b"content-type", b"application/json"), (b"host", b"127.0.0.1:8765"), (b"x-poa-token", get_server_token().encode("ascii"))],
        "server": ("127.0.0.1", 8765), "client": ("127.0.0.1", 5000),
    }
    chunks: list[bytes] = []
    done = asyncio.Event()
    request_sent = False

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))
            if not message.get("more_body"):
                done.set()

    await main_mod.app(scope, receive, send)
    text = b"".join(chunks).decode()
    return [json.loads(line[6:]) for line in text.split("\n") if line.startswith("data: ")]


def test_a_second_question_waits_for_the_answer_still_running(store: SessionStore):
    sid = store.create_session()["id"]
    running = 0
    overlapped = False

    async def cli_turn(**kw):
        nonlocal running, overlapped
        running += 1
        overlapped = overlapped or running > 1
        await asyncio.sleep(0.1)
        answer = "Answer to " + kw["prompt"].rsplit("Q", 1)[-1][:1]
        running -= 1
        yield {"type": "token", "text": answer}
        yield {"type": "_turn_result", "conversation_id": "c-1", "response": answer, "streamed_any_delta": True}

    def body(q: str) -> bytes:
        return json.dumps({"messages": [{"role": "user", "content": q}], "session_id": sid}).encode()

    async def _go() -> list[dict]:
        with (
            patch("app.agent.get_settings", return_value=Settings(_env_file=None, cli_provider="claude")),
            patch("app.agent.shutil.which", side_effect=lambda b: f"/bin/{b}"),
            patch("app.agent._run_cli_turn", side_effect=cli_turn),
        ):
            first = asyncio.create_task(_post_chat(body("Q1")))
            await asyncio.sleep(0.02)
            second = await _post_chat(body("Q2"))
            await first
            return second

    second_events = asyncio.run(_go())

    assert not overlapped
    assert {"type": "status", "tool": "chat", "label": "Finishing the previous answer first..."} in second_events
    msgs = store.get_messages(sid)
    assert [(m["role"], m["content"]) for m in msgs] == [
        ("user", "Q1"), ("assistant", "Answer to 1"), ("user", "Q2"), ("assistant", "Answer to 2"),
    ]


def test_stop_ends_only_the_stopped_turn_and_frees_the_chat(store: SessionStore):
    sid = store.create_session()["id"]
    cancelled: list[str] = []

    async def cli_turn(**kw):
        question = "Q" + kw["prompt"].rsplit("Q", 1)[-1][:1]
        yield {"type": "token", "text": f"Answer to {question}"}
        if question == "Q1":
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                cancelled.append(question)
                raise
        yield {"type": "_turn_result", "conversation_id": "c-1", "response": "", "streamed_any_delta": True}

    def body(q: str) -> bytes:
        return json.dumps(
            {"messages": [{"role": "user", "content": q}], "session_id": sid, "turn_id": f"turn-{q}"}
        ).encode()

    async def _go() -> None:
        with (
            patch("app.agent.get_settings", return_value=Settings(_env_file=None, cli_provider="claude")),
            patch("app.agent.shutil.which", side_effect=lambda b: f"/bin/{b}"),
            patch("app.agent._run_cli_turn", side_effect=cli_turn),
        ):
            await _post_chat_and_leave_after_first_token(body("Q1"))
            second = asyncio.create_task(_post_chat(body("Q2")))
            await asyncio.sleep(0.05)
            assert await main_mod.stop_chat_turn_endpoint("turn-Q1") == {"stopped": True}
            await asyncio.wait_for(second, timeout=5)
            # A stop that arrives after the turn ended does nothing
            assert await main_mod.stop_chat_turn_endpoint("turn-Q1") == {"stopped": False}

    asyncio.run(_go())

    assert cancelled == ["Q1"]
    assert [(m["role"], m["content"]) for m in store.get_messages(sid)] == [
        ("user", "Q1"), ("user", "Q2"), ("assistant", "Answer to Q2"),
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows starts the CLIs through .cmd shims")
def test_killing_a_cmd_shim_ends_the_cli_behind_it(tmp_path: Path):
    child = tmp_path / "child.py"
    child.write_text("import time\nprint('ready', flush=True)\ntime.sleep(30)\n", encoding="utf-8")
    shim = tmp_path / "cli.cmd"
    shim.write_text(f'@echo off\n"{sys.executable}" "{child}"\n', encoding="utf-8")

    async def _go() -> None:
        proc = await asyncio.create_subprocess_exec(str(shim), stdout=asyncio.subprocess.PIPE)
        assert (await proc.stdout.readline()).strip() == b"ready"
        agent._kill_cli(proc)
        # The child holds the pipe open for as long as it lives
        assert await asyncio.wait_for(proc.stdout.read(), timeout=10) == b""
        await proc.wait()

    asyncio.run(_go())
