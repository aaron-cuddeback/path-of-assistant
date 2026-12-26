"""Chat defects found in a live test: wrong auto-memory, build shape, trade links, request validation.

The AI CLI is always mocked here: nothing in this file may start a real CLI.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

import app.agent as agent
import app.main as main_mod
from app.item_compare import character_impact_from_pob
from app.config import Settings
from app.sessions import SessionStore, _title_from_text

BOW = """Item Class: Bows
Rarity: Rare
Sulphur Breeze
Dualstring Bow
--------
Physical Damage: 80-160 (augmented)
Attacks per Second: 1.50 (augmented)
--------
Item Level: 75
--------
112% increased Physical Damage
25% increased Attack Speed
"""

OK_TURN = [
    {"type": "token", "text": "Answer."},
    {"type": "_turn_result", "conversation_id": "c-1", "response": "Answer.", "streamed_any_delta": True},
]


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> SessionStore:
    s = SessionStore(db_path=tmp_path / "sessions.db")
    monkeypatch.setattr(agent, "session_store", s)
    monkeypatch.setattr(main_mod, "session_store", s)
    monkeypatch.setattr(main_mod.overlay_hub, "latest_comparison", None)
    return s


def _chat(text: str, *, session_id: str | None = None, script: list[dict] | None = None, calls: list | None = None, **kwargs) -> list[dict]:
    """Drive stream_poe2_chat with a fake CLI and return every event it yields."""

    async def fake_cli_turn(**kw):
        if calls is not None:
            calls.append(kw)
        for ev in script or OK_TURN:
            yield ev

    async def _go() -> list[dict]:
        out = []
        with (
            patch("app.agent.get_settings", return_value=Settings(_env_file=None, cli_provider="gemini")),
            patch("app.agent.resolve_gemini_api_key", return_value="test-key"),
            patch("app.agent._run_ai_turn", side_effect=fake_cli_turn),
        ):
            async for ev in agent.stream_poe2_chat(
                history=[{"role": "user", "content": text}], session_id=session_id, **kwargs
            ):
                out.append(ev)
        return out

    return asyncio.run(_go())


def _memory_after(store: SessionStore, text: str, **kwargs) -> dict:
    sid = store.create_session()["id"]
    _chat(text, session_id=sid, **kwargs)
    return store.get_session(sid)["character_memory"]


# --- 1. Auto-memory records only what the user says they have -----------------
def test_pasted_item_asked_about_is_not_recorded_as_equipped(store):
    mem = _memory_after(store, "what is its DPS?\n\n" + BOW)
    assert mem["equipped_items"] == []
    assert mem["class_name"] == "" and mem["passive_nodes"] == []


def test_item_attached_from_the_paste_card_is_not_recorded_either(store):
    attached = [{"name": "Sulphur Breeze", "data": {"source": "pasted_item", "raw_text": BOW}}]
    mem = _memory_after(
        store,
        "Analyze this Path of Exile 2 item, save it to build memory, and compare it against my build.",
        attached_elements=attached,
    )
    assert mem["equipped_items"] == []


@pytest.mark.parametrize(
    "text",
    [
        "how do I path to Eldritch Battery from Ranger?",
        "As a Ranger, how many points is it to Eldritch Battery",
        "Ranger ile Eldritch Battery'ye nasıl giderim?",
        "should I take Eldritch Battery?",
        "Eldritch Battery almalı mıyım",
        "I have not taken Eldritch Battery",
    ],
)
def test_passive_or_class_only_asked_about_is_not_recorded(store, text):
    calls: list = []
    mem = _memory_after(store, text, calls=calls)
    assert mem["passive_nodes"] == [] and mem["class_name"] == "" and mem["equipped_items"] == []
    assert len(calls) == 1  # the question itself is still answered


def test_path_plan_is_still_computed_for_the_class_named_in_the_question(store):
    calls: list = []
    _memory_after(store, "how do I path to Eldritch Battery from Ranger?", calls=calls)
    assert "Exact Passive Path Plan" in calls[0]["prompt"]


@pytest.mark.parametrize(
    "text",
    [
        "I'm wearing this bow, what is its DPS?\n\n" + BOW,
        "I am using this one.\n\n" + BOW,
        "This is my bow\n\n" + BOW,
        "bunu takıyorum, dps kaç?\n\n" + BOW,
        "Sulphur Breeze takıyorum\n\n" + BOW,
        "elimdeki yay bu\n\n" + BOW,
        BOW + "\n\nI equipped this.",
    ],
)
def test_item_the_user_says_they_wear_is_recorded(store, text):
    mem = _memory_after(store, text)
    assert [it["name"] for it in mem["equipped_items"]] == ["Sulphur Breeze"]


@pytest.mark.parametrize(
    "text",
    [
        "should I use this instead of my current bow?\n\n" + BOW,
        "I'm wearing a worse bow, is this an upgrade?\n\n" + BOW,
        "bunu takmalı mıyım?\n\n" + BOW,
        "bunu takmıyorum\n\n" + BOW,
        "I'm not wearing this\n\n" + BOW,
        "şu an başka yay takıyorum, bununla değiştireyim mi?\n\n" + BOW,
    ],
)
def test_candidate_item_is_not_recorded_even_next_to_an_ownership_word(store, text):
    assert _memory_after(store, text)["equipped_items"] == []


def test_stated_class_and_taken_passive_are_recorded(store):
    mem = _memory_after(store, "I'm a Ranger. I took Eldritch Battery. How do I path to Mind Over Matter?")
    assert mem["class_name"] == "Ranger"
    assert mem["passive_nodes"] == ["Eldritch Battery"]

    mem = _memory_after(store, "Ranger oynuyorum, Eldritch Battery aldım")
    assert mem["class_name"] == "Ranger" and mem["passive_nodes"] == ["Eldritch Battery"]


def test_importing_a_build_still_records_its_gear_and_passives(store, monkeypatch):
    build = {
        "url": "pob2://my-ranger",
        "title": "My Ranger",
        "class_name": "Ranger",
        "ascendancy": "Deadeye",
        "level": 70,
        "guide_notes": "",
        "variants": [
            {
                "id": "pob-main",
                "title": "PoB2 Character",
                "items": [{"name": "Sulphur Breeze", "item_class": "Bow", "rarity": "Rare", "modifiers": ["a"]}],
                "skills": [{"name": "Lightning Arrow", "supports": []}],
                "passives": {"keystones": [{"name": "Eldritch Battery"}], "notables": [{"name": "Quick Fingers"}]},
            }
        ],
    }

    async def fake_import(code_or_url):
        return build

    monkeypatch.setattr(main_mod, "import_pob2_build", fake_import)
    r = TestClient(main_mod.app).post("/api/pob/import", json={"code_or_url": "x" * 20})
    assert r.status_code == 200
    mem = r.json()["session"]["character_memory"]
    assert mem["class_name"] == "Ranger"
    assert [it["name"] for it in mem["equipped_items"]] == ["Sulphur Breeze"]
    assert mem["passive_nodes"] == ["Eldritch Battery", "Quick Fingers"]
    # ...and a later question in that session does not add to it
    sid = r.json()["session"]["id"]
    _chat("how do I path to Mind Over Matter?", session_id=sid)
    assert store.get_session(sid)["character_memory"]["passive_nodes"] == ["Eldritch Battery", "Quick Fingers"]


# --- 2. loaded_build in either shape -----------------------------------------
def _stored_build() -> dict:
    return {
        "title": "My Ranger",
        "url": "pob2://my-ranger",
        "tags": ["Ranger"],
        "variants": [
            {
                "id": "v-a",
                "title": "Leveling",
                "items": [{"slot_label": "Weapon", "name": "Crude Bow", "rarity": "Normal"}],
                "skills": [{"name": "Poisonburst Arrow", "supports": []}],
                "passives": {"keystones": [], "notables": [{"name": "Quick Fingers"}]},
            },
            {
                "id": "v-b",
                "title": "Endgame",
                "items": [{"slot_label": "Weapon", "name": "Sulphur Breeze", "rarity": "Rare"}],
                "skills": [{"name": "Lightning Arrow", "supports": [{"name": "Martial Tempo"}]}],
                "passives": {"keystones": [{"name": "Eldritch Battery"}], "notables": []},
            },
        ],
    }


def test_compact_build_reads_the_stored_shape_with_variants():
    block = agent._format_compact_build(_stored_build())
    assert "**Weapon**: Crude Bow" in block and "Poisonburst Arrow" in block and "Quick Fingers" in block
    assert "Sulphur Breeze" not in block


def test_compact_build_uses_the_variant_the_client_marks_active():
    for marker in ({"active_variant_idx": 1}, {"active_variant_id": "v-b"}, {"active_variant_title": "Endgame"}):
        block = agent._format_compact_build({**_stored_build(), **marker})
        assert "**Weapon**: Sulphur Breeze" in block, marker
        assert "**Lightning Arrow**: Martial Tempo" in block and "Eldritch Battery" in block
        assert "Crude Bow" not in block


def test_compact_build_is_the_same_for_the_flattened_and_the_stored_shape():
    stored = _stored_build()
    v0 = stored["variants"][0]
    flat = {
        "title": stored["title"],
        "url": stored["url"],
        "tags": stored["tags"],
        "active_variant_title": v0["title"],
        "items": v0["items"],
        "skills": v0["skills"],
        "passives": v0["passives"],
    }
    assert agent._format_compact_build(flat) == agent._format_compact_build(stored)
    assert "Crude Bow" in agent._format_compact_build(flat)


# --- 3. Trade links are the tool's, never retyped ----------------------------
def _trade_url(payload: dict, league: str = "Conquerors of Wraeclast") -> str:
    return (
        "https://www.pathofexile.com/trade2/search/poe2/"
        + quote(league, safe="")
        + "?q="
        + quote(json.dumps(payload, separators=(",", ":")))
    )


GOOD_URL = _trade_url({"query": {"status": {"option": "online"}}, "sort": {"price": "asc"}})
BAD_URL = _trade_url({"query": {"status": {"option": "online"}}, "sort": {"price": {"max": 3}}})


def test_prompt_says_the_trade_url_is_copied_verbatim_once():
    prompt = agent._build_system_prompt("wiki_only", "claude")
    assert "character for character" in prompt
    assert "ONE link per search" in prompt
    assert "run the tool again" in prompt


def test_malformed_trade_urls_are_detected_and_tool_urls_are_not():
    assert agent._malformed_trade_urls(f"[search]({GOOD_URL})") == []
    assert agent._malformed_trade_urls(f"[a]({BAD_URL}) then [b]({GOOD_URL})") == [BAD_URL]
    hand_typed = 'https://www.pathofexile.com/trade2/search/poe2/Standard?q={"query":{}}'
    assert len(agent._malformed_trade_urls(hand_typed)) == 1
    # A link without a query (league page, saved-search id) cannot be judged: left alone
    assert agent._malformed_trade_urls("https://www.pathofexile.com/trade2/search/poe2/Standard/AbCd12") == []


def test_answer_with_a_retyped_trade_link_gets_a_note_and_no_citation_for_it(store, monkeypatch):
    monkeypatch.setattr(agent, "ui_language", lambda: "en")
    sid = store.create_session()["id"]
    answer = f"Buy this: [bad]({BAD_URL}) or [good]({GOOD_URL})"
    script = [
        {"type": "token", "text": answer},
        {"type": "_turn_result", "conversation_id": "c", "response": answer, "streamed_any_delta": True},
    ]
    events = _chat("find me a cheap bow", session_id=sid, script=script)
    text = "".join(e["text"] for e in events if e["type"] == "token")
    assert "trade link" in text and text.startswith(answer)
    urls = [s["url"] for e in events if e["type"] == "citations" for s in e["sources"]]
    assert GOOD_URL in urls and BAD_URL not in urls
    # the saved message is what the user saw
    assert store.get_messages(sid)[-1]["content"] == text.strip()

    monkeypatch.setattr(agent, "ui_language", lambda: "tr")
    events = _chat("ucuz bir yay bul bana lütfen", session_id=sid, script=script)
    assert "ticaret bağlantı" in "".join(e["text"] for e in events if e["type"] == "token")


def test_answer_with_only_tool_links_is_left_alone(store):
    answer = f"Here: [search]({GOOD_URL})"
    script = [
        {"type": "token", "text": answer},
        {"type": "_turn_result", "conversation_id": "c", "response": answer, "streamed_any_delta": True},
    ]
    events = _chat("find me a cheap bow", script=script)
    assert "".join(e["text"] for e in events if e["type"] == "token") == answer


# --- 4. Empty message / unknown session never reach the CLI -------------------
@pytest.fixture
def client(store, monkeypatch) -> TestClient:
    async def no_cli(**kwargs):
        raise AssertionError("the CLI must not be reached")
        yield  # pragma: no cover

    monkeypatch.setattr(main_mod, "stream_poe2_chat", no_cli)
    return TestClient(main_mod.app)


@pytest.mark.parametrize("content", ["", "   ", "\n\t "])
def test_chat_rejects_an_empty_last_message(client, content):
    r = client.post("/api/chat", json={"messages": [{"role": "user", "content": content}]})
    assert r.status_code == 422


def test_chat_rejects_an_unknown_session(client):
    r = client.post(
        "/api/chat", json={"messages": [{"role": "user", "content": "hello"}], "session_id": "does-not-exist"}
    )
    assert r.status_code == 404
    r = client.post(
        "/api/chat", json={"messages": [{"role": "user", "content": ""}], "session_id": "does-not-exist"}
    )
    assert r.status_code in (404, 422)


def test_chat_accepts_image_only_and_empty_assistant_history(store, monkeypatch):
    seen: list[dict] = []

    async def fake_stream(**kwargs):
        seen.append(kwargs)
        yield {"type": "done", "usage": {}}

    monkeypatch.setattr(main_mod, "stream_poe2_chat", fake_stream)
    client = TestClient(main_mod.app)
    sid = store.create_session()["id"]
    image = "data:image/png;base64,iVBORw0KGgo="
    assert client.post("/api/chat", json={"messages": [{"role": "user", "content": ""}], "images": [image]}).status_code == 200
    attached = [{"name": "x", "data": {"source": "pasted_item", "raw_text": BOW}}]
    assert (
        client.post(
            "/api/chat", json={"messages": [{"role": "user", "content": " "}], "attached_elements": attached}
        ).status_code
        == 200
    )
    history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": ""},
        {"role": "user", "content": "again"},
    ]
    assert client.post("/api/chat", json={"messages": history, "session_id": sid}).status_code == 200
    assert len(seen) == 3


def test_agent_itself_refuses_empty_text_and_unknown_session(store):
    calls: list = []
    events = _chat("   ", calls=calls)
    assert events[-1]["type"] == "error" and calls == []
    events = _chat("hello", session_id="does-not-exist", calls=calls)
    assert events[-1]["type"] == "error" and "ession" in events[-1]["message"] and calls == []


# --- 5. Citation titles -------------------------------------------------------
def test_trade_citation_has_a_readable_title():
    (src,) = agent._extract_urls_from_text(f"see [search]({GOOD_URL}).")
    assert src["title"] == "Trade search: Conquerors of Wraeclast"
    assert src["url"] == GOOD_URL


def test_generic_citation_title_is_decoded_and_drops_the_query():
    titles = [
        s["title"]
        for s in agent._extract_urls_from_text(
            "https://www.poe2wiki.net/wiki/Eldritch_Battery?action=raw&x=%7B1%7D "
            "https://poe2db.tw/us/Lightning%20Arrow#stats "
            "https://www.poe2wiki.net/"
        )
    ]
    assert titles == ["Eldritch Battery", "Lightning Arrow", "poe2wiki.net"]


# --- 6. "I equipped it" is a statement, not any mention of the word -------------
@pytest.mark.parametrize(
    "text",
    [
        "I equipped it",
        "equipped",
        "Equipped it.",
        "ok, equipped",
        "done, I've equipped it",
        "I have equipped the bow",
        "I put it on",
        "it's equipped now",
        "I swapped it in, how much dps did I gain?",
        "taktım",
        "Tamam taktim",
        "taktım onu",
        "giydim",
        "kuşandım",
        "taktım dps ne kadar arttı?",
        "TAKTIM",
    ],
)
def test_equip_statements_offer_the_tool(monkeypatch, text):
    monkeypatch.setattr(main_mod.overlay_hub, "latest_comparison", None)
    assert agent._equip_tool_wanted("s1", text), text


@pytest.mark.parametrize(
    "text",
    [
        "what do I have equipped?",
        "what do I have equipped",
        "which bow is equipped",
        "should I equip it?",
        "should I have equipped it",
        "have I equipped it?",
        "I haven't equipped it",
        "I have not equipped it yet",
        "I never equipped it",
        "equipped?",
        "what if I equipped this instead",
        "is the equipped one better",
        "takmalı mıyım",
        "takmadım",
        "taktım mı?",
        "bunu takayım mı?",
        "giymedim",
        "ne taktım ben",
        "hangisini taktım",
    ],
)
def test_questions_and_negations_do_not_offer_the_tool(monkeypatch, text):
    monkeypatch.setattr(main_mod.overlay_hub, "latest_comparison", None)
    assert not agent._equip_tool_wanted("s1", text), text


def test_equip_block_says_to_stay_silent_unless_the_user_states_it():
    block = agent._format_equip_tool_block("abc")
    assert "ONLY" in block and "do not mention this tool" in block
    assert "NEVER run it because you recommended the item" in block


# --- 7. Price check off: point at Settings, do not offer to edit files -----------
def test_price_check_off_instruction_points_at_settings_only():
    prompt = agent._build_system_prompt("wiki_only", "claude")
    assert "Live price check" in prompt and "Settings" in prompt
    assert "TRADE_PRICE_CHECK_ENABLED" not in prompt and "backend/.env" not in prompt
    assert "do NOT offer to turn it on" in prompt


@pytest.mark.parametrize("provider", ["agy", "claude", "qwen", "codex", "opencode"])
def test_trade_instructions_cover_ambiguous_and_left_out_filters(provider):
    prompt = agent._build_system_prompt("wiki_only", provider)
    assert "When a result has `stat_candidates`, run the tool once more" in prompt
    assert "exact `text` of the candidate the user meant" in prompt
    assert "ask the user only if two candidates are equally plausible" in prompt
    assert "Never present a link as complete while its `unresolved` is non-empty" in prompt
    assert "say which filter was left out" in prompt
    assert "Copy that `url` value character for character" in prompt  # the existing rule stays


# --- 8. Health reports the app version ----------------------------------------
def test_health_reports_the_fastapi_app_version():
    body = TestClient(main_mod.app).get("/api/health").json()
    assert body["version"] == main_mod.app.version
    assert body["version"].count(".") == 2


# --- 9. Session titles ---------------------------------------------------------
def test_title_is_cut_at_a_word_boundary_with_an_ellipsis():
    assert _title_from_text("Is Lightning Arrow good?") == "Is Lightning Arrow good?"
    long = "How many passive points does it take to reach Eldritch Battery from the Ranger start"
    title = _title_from_text(long)
    assert title == "How many passive points does it take to reach…"
    assert len(title) <= 47
    assert _title_from_text("x" * 80) == "x" * 46 + "…"  # one unbroken word: nothing better to cut at
    assert _title_from_text("what is its DPS\n\nItem Class: Bows") == "what is its DPS"


def test_auto_title_uses_the_word_boundary_cut(store):
    sid = store.create_session()["id"]
    _chat("How many passive points does it take to reach Eldritch Battery from the Ranger start", session_id=sid)
    assert store.get_session(sid)["title"] == "How many passive points does it take to reach…"


# --- Turkish items pasted in the chat -----------------------------------------
TURKISH_GLOVES = """Eşya Sınıfı: Eldiven
Nadirlik: Nadir
Zihin Pençe
Perçinli Tekparmak Eldiven
--------
Zırh: 49 (augmented)
--------
Eşya Seviyesi: 21
--------
İsabet oranına +18
Saldırılarla vurulan düşman başına 2 can kazan
Yıldırım Direncine %+7
"""


def _item_block(calls: list[dict]) -> str:
    prompt = calls[0]["prompt"]
    assert "Deterministic PoE 2 Item Parser Output" in prompt
    return prompt


@pytest.mark.parametrize("how", ["attached", "typed"])
def test_turkish_item_reaches_the_model_with_the_games_english_text(how):
    calls: list[dict] = []
    if how == "attached":
        _chat("analyze", calls=calls, attached_elements=[
            {"name": "Zihin Pençe", "data": {"source": "pasted_item", "raw_text": TURKISH_GLOVES}}
        ])
    else:
        _chat("bu nasıl?\n\n" + TURKISH_GLOVES, calls=calls)
    prompt = _item_block(calls)
    for text in ("english_text", "Riveted Mitts", "+18 to Accuracy Rating", "Gain 2 Life per Enemy Hit with Attacks"):
        assert text in prompt, text
    assert '"untranslated_lines":' not in prompt


def test_turkish_item_line_missing_from_the_game_table_is_named():
    item = agent._parse_items_for_chat(TURKISH_GLOVES + "Uydurma bir satır 5\n")[0]
    assert "Riveted Mitts" in item["english_text"]
    assert item["untranslated_lines"] == ["Uydurma bir satır 5"]


def test_each_of_several_turkish_items_gets_its_own_english_text():
    other = TURKISH_GLOVES.replace("+18", "+33")
    items = agent._parse_items_for_chat(TURKISH_GLOVES + "\n" + other)
    assert ["+18 to" in i["english_text"] for i in items] == [True, False]
    assert "+33 to" in items[1]["english_text"]


def test_english_item_gets_no_translation_fields():
    assert "english_text" not in agent._parse_items_for_chat(BOW)[0]

# --- Pasted items are equipped in PoB2 before the model answers ----------------
RING = """Item Class: Rings
Rarity: Rare
Test Loop
Ruby Ring
--------
Item Level: 20
--------
+30 to maximum Life
"""
RINGS = [
    {"slot": "leftRing", "name": "Demon Knot", "base_type": "Sapphire Ring"},
    {"slot": "rightRing", "name": "Blackheart", "base_type": "Iron Ring"},
]
TWO_RING_RESULT = {
    "ok": True, "dps_stat": "CombinedDPS", "base": {"CombinedDPS": 200.0},
    "slots": [{"slot": "Ring 1", "stats": {"CombinedDPS": 190.0}}, {"slot": "Ring 2", "stats": {"CombinedDPS": 220.0}}],
}


def _post_with_item(store, monkeypatch, engine_result, content="worth it?\n\n" + RING, attached=None, build=True):
    """POST /api/chat the way the web UI does: the request carries the flat build, the session the full one."""
    stored = {"title": "Deadeye", "url": "pob2-local://x", "variants": [{"items": RINGS}]}
    sid = store.create_session(loaded_build=stored if build else None)["id"]
    monkeypatch.setattr(main_mod, "read_build_xml", lambda b: "<PathOfBuilding2/>")
    monkeypatch.setattr(main_mod.pob_engine, "compare_item", lambda xml, text: engine_result)
    monkeypatch.setattr(main_mod.overlay_hub, "poll_client_log", lambda: {"zone": "Clearfell", "area_level": 2})
    calls: list[dict] = []

    async def fake_cli_turn(**kw):
        calls.append(kw)
        for ev in OK_TURN:
            yield ev

    with (
        patch("app.agent.get_settings", return_value=Settings(_env_file=None, cli_provider="gemini")),
        patch("app.agent.resolve_gemini_api_key", return_value="test-key"),
        patch("app.agent._run_ai_turn", side_effect=fake_cli_turn),
    ):
        res = TestClient(main_mod.app).post("/api/chat", json={
            "session_id": sid, "messages": [{"role": "user", "content": content}], "attached_elements": attached,
            "loaded_build": {"title": "Deadeye", "url": "pob2-local://x", "items": RINGS} if build else None,
        })
    events = [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]
    cards = [c for e in events if e["type"] == "comparisons" for c in e["comparisons"]]
    return sid, calls[0]["prompt"], cards


@pytest.mark.parametrize("how", ["typed", "attached"])
def test_pasted_item_gets_a_card_and_pob2_numbers_for_each_slot(store, monkeypatch, how):
    kwargs = {} if how == "typed" else {
        "content": "compare",
        "attached": [{"name": "Test Loop", "data": {"source": "pasted_item", "raw_text": RING}}],
    }
    sid, prompt, cards = _post_with_item(store, monkeypatch, TWO_RING_RESULT, **kwargs)
    for text in ("PASTED ITEM SWAPPED INTO THE BUILD", "Demon Knot", "Blackheart", '"dps_after": 190.0', '"dps_after": 220.0', "Clearfell"):
        assert text in prompt, text
    assert [c["comparison"]["deltas"]["character"]["dps_after"] for c in cards] == [190.0]
    assert cards[0]["comparison"]["session_id"] == sid
    # The card is still there after a reload, and "I equipped it" means this item
    assert store.get_session(sid)["messages"][-1]["comparisons"] == cards
    assert main_mod.overlay_hub.latest_comparison_raw.strip() == RING.strip()


def test_several_pasted_items_each_get_a_card_but_none_is_the_last_compared(store, monkeypatch):
    other = RING.replace("Test Loop", "Second Loop")
    _, _, cards = _post_with_item(store, monkeypatch, TWO_RING_RESULT, content=RING + "\n" + other)
    assert [c["comparison"]["candidate"]["name"] for c in cards] == ["Test Loop", "Second Loop"]
    assert main_mod.overlay_hub.latest_comparison is None


def test_every_pasted_item_is_compared_and_the_rest_is_named(store, monkeypatch):
    rings = [RING.replace("Test Loop", f"Loop {n}") for n in range(6)]
    _, prompt, cards = _post_with_item(store, monkeypatch, TWO_RING_RESULT, content="\n".join(rings))
    assert [c["comparison"]["candidate"]["name"] for c in cards] == [f"Loop {n}" for n in range(6)]
    assert "NOT CALCULATED" not in prompt

    monkeypatch.setattr(main_mod, "MAX_CHAT_COMPARISONS", 4)
    _, prompt, cards = _post_with_item(store, monkeypatch, TWO_RING_RESULT, content="\n".join(rings))
    assert len(cards) == 4
    assert "PASTED BUT NOT CALCULATED" in prompt and "Loop 4, Loop 5" in prompt


def test_a_pasted_gem_is_not_called_uncalculated():
    gem = "Item Class: Skill Gems\nRarity: Gem\nSpark\n--------\nLevel: 12\n"
    assert agent._format_not_calculated_block([gem]) == ""
    assert "Test Loop" in agent._format_not_calculated_block([gem, RING])


def test_requirement_lines_are_not_reported_as_unread_mods():
    result = {**TWO_RING_RESULT, "unsupported": ["Dex: 80", "Grants a new thing"]}
    assert character_impact_from_pob(result, "leftRing")["unsupported"] == ["Grants a new thing"]


def test_missing_pob2_result_comes_with_its_reason(store, monkeypatch):
    _, prompt, cards = _post_with_item(store, monkeypatch, None)
    assert '"character_unavailable":' in prompt and len(cards) == 1


def test_chat_waits_for_the_translation_before_comparing(store, monkeypatch):
    """A line outside the game's text table is translated first: the answer must not say "still pending"."""
    english = agent.translate_item_offline(TURKISH_GLOVES)["text"] + "Made up line 5\n"
    sent: list[str] = []

    async def translate(text, *a, **k):
        return {"ok": True, "text": english, "source": "ai cli"}

    monkeypatch.setattr(main_mod, "_translate_item_shared", translate)
    monkeypatch.setattr(main_mod, "read_build_xml", lambda b: "<PathOfBuilding2/>")
    monkeypatch.setattr(main_mod.pob_engine, "compare_item", lambda xml, text: sent.append(text) or {
        "ok": True, "dps_stat": "CombinedDPS", "base": {"CombinedDPS": 200.0},
        "slots": [{"slot": "Gloves", "stats": {"CombinedDPS": 180.0}}],
    })
    build = {"title": "D", "url": "pob2-local://x", "variants": [{"items": [{"slot": "gloves", "name": "Ghoul Hand"}]}]}
    sid = store.create_session(loaded_build=build)["id"]
    cards = asyncio.run(main_mod._compare_items_for_chat(sid, [TURKISH_GLOVES + "Uydurma bir satır 5\n"]))
    comparison = cards[0]["comparison"]
    assert sent == [english]
    assert comparison["deltas"]["character"]["dps_after"] == 180.0
    assert "character_pending" not in comparison and "character_unavailable" not in comparison


def test_pasted_item_without_a_build_gets_no_card(store, monkeypatch):
    _, prompt, cards = _post_with_item(store, monkeypatch, TWO_RING_RESULT, build=False)
    assert cards == [] and "PASTED ITEM SWAPPED" not in prompt


def test_pasted_item_without_a_build_is_judged_for_other_builds(store, monkeypatch):
    """Keep or sell needs no character. Another session's build must not slip in as "your build"."""
    store.create_session(loaded_build={"title": "Other", "url": "pob2-local://y", "variants": [{"items": RINGS}]})
    monkeypatch.setattr(main_mod.pob_engine, "item_mods", lambda text: {
        "ok": True, "rarity": "RARE", "type": "Ring", "weapon": False, "tags": ["ring"],
        "explicits": ["+110 to maximum Life"],
        "mods": [{"id": "L", "type": "Prefix", "group": "Life", "level": 60, "lines": ["+(100-119) to maximum Life"]}],
    })
    published = []
    monkeypatch.setattr(main_mod.overlay_hub, "record_comparison", lambda *a, **k: published.append(a))
    _, prompt, cards = _post_with_item(store, monkeypatch, TWO_RING_RESULT, build=False)
    assert cards[0]["comparison"]["item_value"]["mods"][0]["tier"] == 1
    assert cards[0]["comparison"]["equipped"] is None
    assert "PASTED ITEM FOR OTHER BUILDS" in prompt and '"tier": 1' in prompt
    assert "PASTED ITEM SWAPPED" not in prompt and "NOT CALCULATED" not in prompt
    assert published == []


def test_compare_without_a_build_ignores_other_sessions(store):
    store.create_session(loaded_build={"title": "Other", "url": "pob2-local://y", "variants": [{"items": RINGS}]})
    res = TestClient(main_mod.app).post("/api/overlay/compare-item", json={"raw_text": RING, "without_build": True})
    comparison = res.json()["comparison"]
    assert comparison["session_id"] is None and comparison["equipped"] is None


def test_a_card_still_in_translation_is_not_saved_as_waiting(store):
    card = {"raw_text": RING, "comparison": {"deltas": {}, "character_pending": True}}
    saved = agent._cards_to_store([card])[0]["comparison"]
    assert "character_pending" not in saved and saved["character_unavailable"]["message"]


def test_compared_item_with_a_pob2_result_is_not_called_unconfirmed():
    data = {"source": "overlay_compare", "deltas": {"character": {"dps_before": 194, "dps_after": 183}}}
    assert "needs PoB2 to confirm" not in agent._format_overlay_compare_block([{"data": data}])
    data = {"source": "overlay_compare", "deltas": {"dps": {"pct": 9.3}}}
    assert "needs PoB2 to confirm" in agent._format_overlay_compare_block([{"data": data}])


# --- the equip/respec MCP tool blocks and working notes in the answer --------


def test_tool_blocks_use_mcp_tools_without_shell_commands():
    prompt = agent._build_system_prompt("wiki_only", "gemini")
    assert "NO shell" in prompt
    equip_block = agent._format_equip_tool_block("abc")
    respec_block = agent._format_respec_tool_block("abc")
    assert 'poe2_equip_compared(session_id="abc")' in equip_block
    assert "scripts/poe2_tool.py" not in equip_block and "python" not in equip_block.lower()
    assert 'poe2_passive_respec(session_id="abc"' in respec_block
    assert "scripts/poe2_tool.py" not in respec_block and "python" not in respec_block.lower()


def test_equip_block_uses_a_slot_the_user_already_named():
    block = agent._format_equip_tool_block("abc")
    assert "already names the slot" in block and 'slot="left"' in block


def test_prompt_keeps_working_notes_out_of_the_answer():
    assert "failed attempts" in agent._build_system_prompt("wiki_only", "gemini")
    assert "failed attempts" in agent._format_equip_tool_block("abc")
    assert "failed attempts" in agent._format_respec_tool_block("abc")


def test_every_gemini_turn_includes_loaded_build_context(store):
    build = {"title": "Deadeye", "url": "pob2-local://x", "variants": [{"items": RINGS}]}
    sid = store.create_session(env_key="pob2-local://x", loaded_build=build)["id"]
    calls: list = []

    def ask() -> bool:
        _chat("what next?", session_id=sid, calls=calls, loaded_build=build)
        return "LOADED BUILD CONTEXT" in calls[-1]["prompt"]

    assert ask()
    assert ask()
