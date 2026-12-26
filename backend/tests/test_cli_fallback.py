"""Fail-closed error handling for the Gemini-only MCP chat backend."""

from __future__ import annotations

import asyncio
from typing import get_args
from unittest.mock import patch

from app import agent
from app.ai import mcp_chat
from app.app_settings import UiLanguage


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


def test_the_model_judges_the_answer_language_and_the_message_does_not_change_the_directive(monkeypatch):
    """German 'für' was once taken for Turkish: no guess about the language may reach the prompt."""
    monkeypatch.setattr(agent, "ui_language", lambda: "en")
    directive = agent._language_directive("any words")
    for text in ("Kannst du mir gute neue Dagger für ca. 30 ex rausuchen?", "bu yay iyi mi", "このヘルメットは強いですか？"):
        fresh = agent._build_fresh_prompt([{"role": "user", "content": text}], "wiki_only", provider="gemini")
        resumed = agent._build_resumed_prompt(text, context_changed=False, sources_mode="full")
        assert fresh.endswith(directive) and resumed.endswith(directive)
        assert "Turkish" not in fresh.split("## LATEST USER MESSAGE")[-1]


def test_ui_language_answers_a_message_without_words_and_words_the_apps_own_note(monkeypatch):
    assert set(agent._UI_LANGUAGE_NAMES) == set(agent._MALFORMED_TRADE_LINK_NOTES) == set(get_args(UiLanguage))
    monkeypatch.setattr(agent, "ui_language", lambda: "de")
    item = "Item Class: Boots\nRarity: Rare\nWoe Stride\nCovered Sabatons\n--------\nItem Level: 40\n--------\n30% increased Movement Speed"
    german = item.replace("Item Class: Boots", "Gegenstandsklasse: Stiefel").replace("Rarity: Rare", "Seltenheit: Selten")
    for text in ("", "  ?", item, f"{item}\n{item}", german, "https://pobb.in/abc"):
        directive = agent._language_directive(text)
        assert "headings included, in German." in directive and "latest message" not in directive, text
    for text in ("is this good?", f"is this good?\n{item}", f"{item}\n\nshould I wear it", "https://pobb.in/abc what now"):
        directive = agent._language_directive(text)
        assert "the user wrote their latest message in" in directive and "German" not in directive, text
    for lang in agent._MALFORMED_TRADE_LINK_NOTES:
        assert "2" in agent._malformed_trade_link_note(2, lang)
