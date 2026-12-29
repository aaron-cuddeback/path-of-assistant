import asyncio
import time
from pathlib import Path

from app import agent
from app.agent import (
    _build_fresh_prompt,
    _extract_attached_pasted_items,
    _format_compact_build,
)
from app.sessions import SessionStore


def _make_huge_build() -> dict:
    return {
        "title": "Lightning Arrow Deadeye Endgame",
        "active_variant_title": "Endgame Crit",
        "url": "https://mobalytics.gg/poe-2/builds/test",
        "tags": ["Ranger", "Deadeye", "Bow", "Lightning"],
        "items": [
            {
                "slot_label": f"Slot {i}",
                "name": f"Mirror Tier Item {i}",
                "rarity": "Rare",
                "stats": ["Physical DPS: 650", "Crit: 9.5%"],
                "modifiers": [f"+{100 + i} to Maximum Life", f"+{40 + i}% Lightning Resistance"] * 4,
            }
            for i in range(18)
        ],
        "skills": [
            {
                "name": f"Skill {i}",
                "supports": [{"name": f"Support {j}"} for j in range(5)],
            }
            for i in range(12)
        ],
        "passives": {
            "keystones": [{"name": "Acrobatics"}, {"name": "Mind Over Matter"}],
            "notables": [{"name": f"Notable {i}"} for i in range(40)],
        },
        "guide_notes": "A" * 5000,
    }


def test_fresh_prompt_never_truncates_latest_user_message():
    huge_build = _make_huge_build()
    huge_history = [
        {"role": "user", "content": f"Old question {i} " + ("X" * 3000)}
        for i in range(10)
    ]
    latest_question = "SON SORUM: Bu yay ile Acrobatics'e kaç puan gider ve DPS artar mı? UNIQUE_MARKER_999"
    huge_history.append({"role": "user", "content": latest_question})

    prompt = _build_fresh_prompt(
        huge_history,
        sources_mode="wiki_only",
        character_memory={
            "class_name": "Ranger",
            "ascendancy": "Deadeye",
            "notes": "N" * 4000,
        },
        loaded_build=huge_build,
    )

    assert latest_question in prompt
    assert "UNIQUE_MARKER_999" in prompt
    assert "## LATEST USER MESSAGE" in prompt
    # Compact build + bounded history should keep total size reasonable instead of bloating indefinitely.
    # The budget has room for the complete passive tree, runes and gem levels.
    assert len(_format_compact_build(huge_build)) <= 30000


def test_over_budget_build_shortens_gear_and_notes_but_never_skills_or_passives():
    build = _make_huge_build()
    full = _format_compact_build(build)
    skills_and_tree = full[full.index("### Skills & Supports") : full.index("### Guide Notes")].rstrip()
    assert "+107 to Maximum Life" in full and "Notable 39" in skills_and_tree

    # Guide notes go first: the gear is still complete
    notes_cut = _format_compact_build(build, max_chars=len(full) - 100)
    assert "[notes trimmed]" in notes_cut and "(+" not in notes_cut.split("### Skills")[0]

    tight = _format_compact_build(build, max_chars=4200)
    assert len(tight) <= 4200
    assert skills_and_tree in tight  # every skill, support and passive, word for word
    assert "### Guide Notes" not in tight
    assert "Mirror Tier Item 17" in tight  # every item is still named
    assert "more mods)" in tight  # and says that mods were left out

    # A budget nothing fits in: gear down to its names, skills and passives still whole
    tiny = _format_compact_build(build, max_chars=500)
    assert skills_and_tree in tiny and "Mirror Tier Item 17" in tiny
    assert "to Maximum Life" not in tiny


def test_prompt_names_the_day_and_the_league_from_the_trade_data(monkeypatch, tmp_path):
    from app.tools import trade

    leagues = [{"id": "Next League", "realm": "poe2"}, {"id": "Standard", "realm": "poe2"}]
    monkeypatch.setattr(trade, "_data_cache", {"leagues": (0.0, leagues)})
    prompt = agent._build_system_prompt("full")
    assert f"Today is {time.strftime('%Y-%m-%d')}. The current trade league is Next League." in prompt
    # Nothing cached yet: the date alone, no guess and no download
    monkeypatch.setattr(trade, "_data_cache", {})
    monkeypatch.setattr(trade, "DATA_CACHE_PATH", tmp_path / "none.json")
    assert "trade league is" not in agent._today_line()


def test_session_store_persists_agy_conversation_state(tmp_path: Path):
    store = SessionStore(db_path=tmp_path / "agy_state.db")
    created = store.create_session("Test Env")
    sid = created["id"]
    assert created["agy_conversation_id"] == ""
    assert created["agy_context_hash"] == ""

    store.set_agy_state(sid, "conv-abc-123", "hash-xyz")
    reloaded = store.get_session(sid, include_messages=False)
    assert reloaded is not None
    assert reloaded["agy_conversation_id"] == "conv-abc-123"
    assert reloaded["agy_context_hash"] == "hash-xyz"

    store.clear_agy_state(sid)
    cleared = store.get_session(sid, include_messages=False)
    assert cleared is not None
    assert cleared["agy_conversation_id"] == ""
    assert cleared["agy_context_hash"] == ""


def test_extract_attached_pasted_items_parses_raw_text_and_keeps_dragged():
    raw_bow = """Item Class: Bows
Rarity: Rare
Storm Song
Dualstring Bow
--------
Physical Damage: 80-160 (augmented)
Attacks per Second: 1.50
--------
Item Level: 80
"""
    pasted, remaining = _extract_attached_pasted_items(
        [
            {
                "kind": "item",
                "name": "Storm Song",
                "subtitle": "Rare • Dualstring Bow",
                "data": {"source": "pasted_item", "raw_text": raw_bow},
            },
            {
                "kind": "skill",
                "name": "Lightning Arrow",
                "subtitle": "Active Skill",
                "data": {"supports": ["Martial Tempo"]},
            },
        ]
    )
    assert len(pasted) == 1
    assert pasted[0]["name"] == "Storm Song"
    assert pasted[0]["dps"]["physical_dps"] == 180.0
    assert len(remaining) == 1
    assert remaining[0]["name"] == "Lightning Arrow"


def test_memory_notes_survive_a_full_endgame_character():
    mod = "Adds 120 to 210 Lightning Damage to Attacks with this"
    mem = {
        "class_name": "Monk", "main_skills": ["Ice Strike"] * 6, "passive_nodes": ["Some Notable Name"] * 25,
        "equipped_items": [{"name": "Item Name Here", "rarity": "Rare", "mods": [mod] * 5}] * 15,
        "notes": "START " + "n" * 1980 + " END",
    }
    block = agent._format_character_memory(mem)
    assert "START" in block and " END" in block
    assert block.index("**Notes:**") < block.index("**Equipped Items:**")
    assert "[notes trimmed]" not in block
    assert "[notes trimmed]" in agent._format_character_memory({"notes": "n" * 2001})


def test_guide_reaches_fresh_prompt():
    history = [{"role": "user", "content": "hi"}]
    assert "GUIDE BLOCK" in agent._build_fresh_prompt(history, "wiki_only", guide_block="GUIDE BLOCK")


def test_a_chat_is_told_the_new_instructions_on_its_next_message_only(monkeypatch, tmp_path):
    store = SessionStore(db_path=tmp_path / "s.db")
    monkeypatch.setattr(agent, "session_store", store)
    monkeypatch.setattr(agent, "resolve_gemini_api_key", lambda: ("test-key", "env"))
    sid = store.create_session(title="t")["id"]
    instructions: list[str] = []

    async def turn(**kw):
        instructions.append(kw.get("system_instruction") or "")
        yield {"type": "token", "text": "ok"}
        yield {"type": "_turn_result", "conversation_id": "c1", "response": "ok", "streamed_any_delta": True}

    monkeypatch.setattr(agent, "_run_ai_turn", turn)

    def ask():
        async def run():
            async for _ in agent.stream_poe2_chat([{"role": "user", "content": "hi"}], session_id=sid):
                pass
        asyncio.run(run())

    ask()
    assert "NEW RULE" not in instructions[0]
    monkeypatch.setattr(agent, "BASE_SYSTEM_PROMPT", agent.BASE_SYSTEM_PROMPT + "NEW RULE")
    ask()
    assert "NEW RULE" in instructions[1]
