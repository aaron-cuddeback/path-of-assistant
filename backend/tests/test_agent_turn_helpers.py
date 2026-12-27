"""Unit tests for extracted _agent_prompt and _agent_turn helpers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from app._agent_prompt import (
    PassiveTreePort,
    PromptContextSections,
    build_fresh_prompt,
    build_resumed_prompt,
    detect_class_and_nodes,
    is_equip_statement,
    passive_plan_block,
    resolve_fallback_class_asc,
    stated_class_and_nodes,
)
from app._agent_turn import (
    TurnPorts,
    TurnRequest,
    apply_turn_usage,
    build_build_updated_event,
    build_session_updated_event,
    comparison_prompt_block,
    empty_usage,
    format_dragged_elements_block,
    format_game_state_block,
    format_parsed_items_block,
    loaded_build_source,
    resolve_turn_model,
    run_chat_turn,
    split_overlay_compares,
    validate_turn_preflight,
)
from app._agent_types import DictList, ObjDict, ObjMap, StrDict, StrList


class _StubTree:
    def __init__(self, *, allocated_error: bool = False) -> None:
        self.version = "0.2.0"
        self.ascendancy_to_class: Mapping[str, str] = {"deadeye": "ranger"}
        self.class_start_ids: Mapping[str, str] = {"ranger": "1", "witch": "2"}
        self.nodes: Mapping[str, ObjMap] = {
            "1": {"name": "Iron Reflexes", "isKeystone": True},
            "2": {"name": "Fury Bolts", "isNotable": True},
            "3": {"name": "Hidden Img", "isOnlyImage": True, "isNotable": True},
            "4": {"name": "Mini", "isNotable": True},
            "5": {"name": "Alpha Node", "isNotable": True},
            "6": {"name": "Beta Node", "isNotable": True},
            "7": {"name": "Gamma Node", "isNotable": True},
            "8": {"name": "Delta Node", "isNotable": True},
            "9": {"name": "Epsilon Node", "isNotable": True},
            "10": {"name": "Small Travel", "isNotable": False},
        }
        self._allocated_error = allocated_error

    def for_character(self, class_name: str = "", ascendancy: str = "") -> PassiveTreePort:
        return self

    def plan_from_allocated(self, allocated_ids: list[str], targets: list[str]) -> ObjDict:
        if self._allocated_error:
            return {"error": "disconnected"}
        if allocated_ids == ["already"]:
            return {"new_points": 0, "path": []}
        if allocated_ids == ["one"]:
            return {"new_points": 1, "path": [{"name": targets[0], "type": "notable"}]}
        return {
            "new_points": 2,
            "path": [{"name": "Travel", "type": "small"}, {"name": "", "type": "notable"}],
        }

    def plan_path(self, start: str, targets: list[str]) -> ObjDict:
        return {"start": start, "targets": targets, "total_points": 3}


@dataclass
class _FakeSettings:
    selected_models: dict[str, str] = field(default_factory=dict)
    timeout: int = 45

    def cli_timeout_for(self, _provider: str = "gemini", /) -> int:
        return self.timeout


@dataclass
class _FakeStore:
    session: ObjDict | None = None
    updated_session: ObjDict | None = None
    appended: list[tuple[str, str, str, ObjDict]] = field(default_factory=list)
    memory_calls: list[ObjDict] = field(default_factory=list)

    def get_session(
        self,
        session_id: str,
        include_messages: bool = True,
        include_build: bool = True,
    ) -> ObjDict | None:
        return self.session

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        sources: list[StrDict] | None = None,
        comparisons: DictList | None = None,
        statuses: StrList | None = None,
        passive_plan: ObjDict | None = None,
    ) -> ObjDict:
        meta: ObjDict = {
            "sources": list(sources or []),
            "comparisons": list(comparisons or []),
            "statuses": list(statuses or []),
            "passive_plan": passive_plan,
        }
        self.appended.append((session_id, role, content, meta))
        return {"id": "m1", "role": role, "content": content}

    def merge_auto_memory(
        self,
        session_id: str,
        *,
        class_name: str | None = None,
        ascendancy: str | None = None,
        passive_nodes: StrList | None = None,
        parsed_items: DictList | None = None,
        user_text_for_title: str | None = None,
    ) -> ObjDict | None:
        self.memory_calls.append(
            {
                "session_id": session_id,
                "class_name": class_name,
                "ascendancy": ascendancy,
                "passive_nodes": list(passive_nodes or []),
                "parsed_items": list(parsed_items or []),
                "title": user_text_for_title,
            }
        )
        return self.updated_session


def _collect_events(request: TurnRequest, ports: TurnPorts) -> list[ObjDict]:
    async def _run() -> list[ObjDict]:
        out: list[ObjDict] = []
        async for ev in run_chat_turn(request, ports):
            out.append(ev)
        return out

    return asyncio.run(_run())


def _fake_stream(events: list[ObjDict]) -> _StreamStub:
    return _StreamStub(events)


class _StreamStub:
    def __init__(self, events: list[ObjDict]) -> None:
        self._events = events
        self.prompts: StrList = []

    async def __call__(
        self,
        *,
        model: str,
        prompt: str,
        timeout_seconds: int,
        image_paths: StrList | None = None,
        system_instruction: str | None = None,
    ) -> AsyncGenerator[ObjDict, None]:
        self.prompts.append(prompt)
        for ev in self._events:
            yield ev


def _build_fresh_stub(
    history: list[StrDict],
    sources_mode: str,
    character_memory: ObjDict | None = None,
    loaded_build: ObjDict | None = None,
    precomputed_blocks: StrList | None = None,
    provider: str = "agy",
    squire_gear: dict[str, ObjDict] | None = None,
    squire_skills: DictList | None = None,
    guide_block: str = "",
) -> str:
    return build_fresh_prompt(
        history,
        system_prompt=f"SYS:{sources_mode}:{provider}",
        sections=PromptContextSections(guide=guide_block),
        precomputed_blocks=precomputed_blocks,
        language_directive="LANG",
    )


def _stated_stub(
    text: str,
    fallback_class: str = "",
    fallback_ascendancy: str = "",
) -> tuple[str | None, str | None, StrList]:
    return stated_class_and_nodes(text, fallback_class, fallback_ascendancy, tree_loader=_StubTree)


@dataclass
class _PortState:
    cleaned: list[Path | None] = field(default_factory=list)
    recorded: list[tuple[str, str]] = field(default_factory=list)
    respec_queue: list[ObjDict | None] = field(default_factory=list)
    marker_seq: list[tuple[object, int] | None] = field(default_factory=list)
    allocated_ids: StrList = field(default_factory=list)
    tmp_dir: Path | None = None

    def save_images(self, _images: StrList) -> tuple[Path | None, StrList]:
        if self.tmp_dir is None:
            return None, []
        out_file = self.tmp_dir / "shot.png"
        out_file.write_bytes(b"png")
        return self.tmp_dir, [str(out_file)]

    def marker(self, _sid: str | None) -> tuple[object, int] | None:
        return self.marker_seq.pop(0) if self.marker_seq else None

    def take_respec(self, _sid: str) -> ObjDict | None:
        return self.respec_queue.pop(0) if self.respec_queue else None

    def plan(self, text: str, mem: ObjDict | None, build: ObjDict | None) -> str | None:
        return passive_plan_block(
            text,
            mem,
            build,
            tree_loader=_StubTree,
            allocated_ids_fn=lambda _b: list(self.allocated_ids),
        )


def _make_ports(
    store: _FakeStore,
    stream: _StreamStub,
    *,
    settings: _FakeSettings | None = None,
    api_key: str = "secret",
    state: _PortState | None = None,
) -> TurnPorts:
    ps = state or _PortState()
    return TurnPorts(
        settings=settings or _FakeSettings(),
        session_store=store,
        resolve_api_key=lambda: api_key,
        select_model=lambda msg, mode, sources_mode="wiki_only", provider=None: ("gemini-auto", "Auto (Balanced)"),
        run_ai_turn=stream,
        get_passive_tree=_StubTree,
        record_usage=lambda p, m: ps.recorded.append((p, m)),
        ui_language=lambda: "en",
        save_images=ps.save_images,
        cleanup_images=ps.cleaned.append,
        cards_to_store=lambda cards: list(cards),
        equip_tool_wanted=lambda sid, text: bool(sid) and is_equip_statement(text),
        session_build_marker=ps.marker,
        take_chat_result=ps.take_respec,
        build_system_prompt=lambda sm, prov: f"SYS:{sm}:{prov}",
        build_fresh_prompt=_build_fresh_stub,
        format_equip_tool_block=lambda sid: f"EQUIP:{sid}",
        format_respec_tool_block=lambda sid: f"RESPEC:{sid}",
        malformed_trade_link_note=lambda cnt, lang: f"\nNOTE:{cnt}:{lang}",
        passive_plan_block=ps.plan,
        stated_class_and_nodes=_stated_stub,
        english_item_text_note="EN_NOTE\n",
    )


def test_detect_class_and_nodes_variants() -> None:
    cls, asc, nodes = detect_class_and_nodes(
        "Deadeye with Iron Reflexes, Fury Bolts, Hidden Img, Mini, Alpha Node, Beta Node, Gamma Node, Delta Node, Epsilon Node",
        tree_loader=_StubTree,
    )
    assert (cls, asc) == ("Ranger", "Deadeye")
    assert len(nodes) == 6
    assert "Iron Reflexes" in nodes
    assert "Hidden Img" not in nodes
    assert "Mini" not in nodes

    tr_cls, tr_asc, _ = detect_class_and_nodes("Ben cadı oynuyorum", tree_loader=_StubTree)
    assert (tr_cls, tr_asc) == ("Witch", None)


def test_stated_class_and_nodes_and_equip_statement() -> None:
    cls, asc, nodes = stated_class_and_nodes(
        "I am playing Deadeye. I took Iron Reflexes. Should I take Fury Bolts?",
        tree_loader=_StubTree,
    )
    assert (cls, asc, nodes) == ("Ranger", "Deadeye", ["Iron Reflexes"])
    assert resolve_fallback_class_asc({"class_name": "Witch"}, {"ascendancy": "Deadeye"}) == ("Deadeye", "Deadeye")
    assert is_equip_statement("I equipped it")
    assert is_equip_statement("taktım dps ne kadar arttı?")
    assert not is_equip_statement("Should I equip it?")
    assert not is_equip_statement("taktım mı?")


def test_passive_plan_block_paths() -> None:
    block_one = passive_plan_block(
        "route to Iron Reflexes",
        {"class_name": "Ranger"},
        {"class_name": "Ranger"},
        tree_loader=_StubTree,
        allocated_ids_fn=lambda _b: ["one"],
    )
    assert block_one is not None and "1 new point: Iron Reflexes" in block_one

    block_zero = passive_plan_block(
        "route to Iron Reflexes",
        None,
        {"class_name": "Ranger"},
        tree_loader=_StubTree,
        allocated_ids_fn=lambda _b: ["already"],
    )
    assert block_zero is not None and "every node named is already allocated" in block_zero

    block_multi = passive_plan_block(
        "route to Iron Reflexes",
        None,
        {"class_name": "Ranger"},
        tree_loader=_StubTree,
        allocated_ids_fn=lambda _b: ["two"],
    )
    assert block_multi is not None and "2 new points: Travel -> notable" in block_multi

    block_fallback = passive_plan_block(
        "route to Iron Reflexes",
        {"class_name": "Ranger"},
        None,
        tree_loader=lambda: _StubTree(allocated_error=True),
        allocated_ids_fn=lambda _b: ["two"],
    )
    assert block_fallback is not None and '"start": "Ranger"' in block_fallback
    assert passive_plan_block("hello", {"class_name": "Ranger"}, None, tree_loader=_StubTree, allocated_ids_fn=lambda _b: []) is None
    assert passive_plan_block("Iron Reflexes", None, None, tree_loader=_StubTree, allocated_ids_fn=lambda _b: []) is None


def test_prompt_builders_fresh_and_resumed() -> None:
    fresh = build_fresh_prompt(
        [{"role": "user", "content": "Help me"}],
        system_prompt="SYS",
        sections=PromptContextSections(memory="MEM", build="BUILD", squire="SQUIRE", guide="GUIDE"),
        prior_history="HIST",
        precomputed_blocks=["PRE1", "PRE2"],
        language_directive="LANG",
    )
    for token in ("SYS", "MEM", "BUILD", "SQUIRE", "GUIDE", "HIST", "PRE1\n\nPRE2", "Help me", "LANG"):
        assert token in fresh

    changed = build_resumed_prompt(
        "next",
        context_changed=True,
        sources_rule="RULE",
        new_instructions="NEW",
        sections=PromptContextSections(memory="MEM"),
        closing_line="CLOSE",
    )
    assert "NEW" in changed
    assert "RULE" in changed
    assert "No build guide is attached now" in changed
    assert "CLOSE" in changed

    unchanged = build_resumed_prompt(
        "next",
        context_changed=False,
        sources_rule="RULE",
        sections=PromptContextSections(guide="IGNORED"),
        stats_lines=["DPS: 100", "EHP: 500"],
        precomputed_blocks=["CALC"],
        closing_line="END",
    )
    assert "DPS: 100\nEHP: 500" in unchanged
    assert "IGNORED" not in unchanged
    assert "CALC" in unchanged


def test_turn_pure_helpers() -> None:
    assert "Clearfell" in (format_game_state_block({"zone": "Clearfell", "area_level": 2}) or "")
    assert format_game_state_block({"area_level": 2}) is None

    parsed_block = format_parsed_items_block([{"name": "Bow", "english_text": "Raw"}], "NOTE\n")
    assert "NOTE\n```json" in parsed_block
    assert "NOTE" not in format_parsed_items_block([{"name": "Bow"}], "NOTE\n")

    dragged = format_dragged_elements_block([{"name": "x" * 6000}])
    assert len(dragged) < 5200

    compares, others = split_overlay_compares(
        [{"data": {"source": "overlay_compare"}}, {"data": {"source": "tree"}}, {"name": "plain"}]
    )
    assert len(compares) == 1 and len(others) == 2

    src = loaded_build_source({"url": "https://www.poe2db.tw/build/1"})
    assert src == {"title": "Loaded Build", "url": "https://www.poe2db.tw/build/1", "domain": "poe2db.tw"}
    assert loaded_build_source({}) is None

    usage = empty_usage()
    apply_turn_usage(usage, {"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 3})
    assert usage == {
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_read_input_tokens": 3,
        "cache_creation_input_tokens": 0,
    }
    apply_turn_usage(usage, "invalid")
    assert usage["input_tokens"] == 10

    swap_txt = comparison_prompt_block(
        [
            {
                "comparison": {"matched_slot_label": "Left Ring", "candidate": {"name": "Ruby Ring"}, "deltas": {}},
                "other_slots": [{"matched_slot_label": "Right Ring"}],
            }
        ],
        has_build=True,
    )
    assert "Left Ring" in swap_txt and "Ruby Ring" in swap_txt
    val_txt = comparison_prompt_block(
        [{"comparison": {"candidate": {"name": "Ruby Ring"}, "item_value": {"tier": "A"}}}],
        has_build=False,
    )
    assert "Ruby Ring" in val_txt

    sess_ev = build_session_updated_event({"id": "s1", "title": "T", "has_build": True})
    assert sess_ev["type"] == "session_updated"
    build_ev = build_build_updated_event("s1", {"loaded_build": {"x": 1}, "character_memory": {}})
    assert build_ev["type"] == "build_updated" and build_ev["session_id"] == "s1"


def test_preflight_and_model_resolution() -> None:
    store = _FakeStore(session=None)
    stream = _fake_stream([])
    ports = _make_ports(store, stream)

    err, sess = validate_turn_preflight(TurnRequest(history=[]), ports)
    assert err == "Message history cannot be empty." and sess is None

    err, _ = validate_turn_preflight(TurnRequest(history=[{"role": "user", "content": "   "}]), ports)
    assert err == "The message is empty."

    err, _ = validate_turn_preflight(
        TurnRequest(history=[{"role": "user", "content": "hi"}], session_id="missing"),
        ports,
    )
    assert err == "Session not found. Start a new chat and try again."

    no_key_ports = _make_ports(store, stream, api_key="")
    err, _ = validate_turn_preflight(TurnRequest(history=[{"role": "user", "content": "hi"}]), no_key_ports)
    assert err is not None and "GEMINI_API_KEY" in err

    manual_ports = _make_ports(store, stream, settings=_FakeSettings(selected_models={"gemini": "custom-m"}))
    assert resolve_turn_model("hi", TurnRequest(history=[]), manual_ports) == ("custom-m", "Manual")
    assert resolve_turn_model("hi", TurnRequest(history=[]), ports) == ("gemini-auto", "Auto (Balanced)")


def test_run_chat_turn_happy_path(tmp_path: Path) -> None:
    session: ObjDict = {
        "id": "s1",
        "title": "Chat",
        "loaded_build": {"pob_xml_path": "b.xml"},
        "character_memory": {"class_name": "Ranger"},
    }
    store = _FakeStore(session=session, updated_session=session)
    bad_url = "https://www.pathofexile.com/trade2/search/poe2/Dawn?q=notjson"
    good_url = "https://www.poe2wiki.net/wiki/Iron_Reflexes"
    stream = _fake_stream(
        [
            {"type": "status", "tool": "wiki", "label": "Searching..."},
            {
                "type": "_turn_result",
                "response": f"See {good_url} and {bad_url}",
                "usage": {"input_tokens": 11, "output_tokens": 7, "cache_read_tokens": 2},
                "streamed_any_delta": False,
            },
        ]
    )
    ps = _PortState(
        respec_queue=[None, {"remove": ["1"], "add": ["2"]}],
        marker_seq=[("b.xml", 0), ("b.xml", 1)],
        allocated_ids=["one"],
        tmp_dir=tmp_path,
    )

    async def _compare(texts: list[str]) -> list[ObjDict]:
        return [{"raw_text": texts[0], "comparison": {"slot": "Ring", "deltas": {}}}]

    request = TurnRequest(
        history=[{"role": "user", "content": "I equipped it for Iron Reflexes"}],
        session_id="s1",
        loaded_build={"url": "https://poe2db.tw/b/1", "title": "My Build", "pob_xml_path": "b.xml"},
        images=["data:image/png;base64,AA=="],
        attached_elements=[{"data": {"source": "overlay_compare", "slot": "Ring"}}],
        game_state={"zone": "Clearfell", "area_level": 2},
        compare_items=_compare,
    )
    events = _collect_events(request, _make_ports(store, stream, state=ps))
    event_types = [ev.get("type") for ev in events]
    for expected in ("meta", "session_updated", "passive_plan", "build_updated", "citations"):
        assert expected in event_types
    assert event_types[-1] == "done"
    assert ps.recorded == [("gemini", "gemini-auto")]
    assert ps.cleaned == [tmp_path]
    assert any("NOTE:1:en" in str(ev.get("text") or "") for ev in events if ev.get("type") == "token")
    assert len(store.appended) == 2


def test_run_chat_turn_error_cleans_images(tmp_path: Path) -> None:
    store = _FakeStore()
    err_stream = _fake_stream([{"type": "_turn_error", "message": "boom"}])
    ps = _PortState(tmp_dir=tmp_path)
    err_events = _collect_events(
        TurnRequest(history=[{"role": "user", "content": "hi"}], images=["img"]),
        _make_ports(store, err_stream, state=ps),
    )
    assert err_events[-1] == {"type": "error", "message": "boom"}
    assert ps.cleaned == [tmp_path]
    assert store.appended == []
