"""Strictly typed chat-turn orchestration helpers for app.agent."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

from app._agent_prompt import PassiveTreePort, resolve_fallback_class_asc
from app._agent_text import (
    dedupe_sources,
    extract_attached_pasted_items,
    extract_urls_from_text,
    format_item_value_block,
    format_not_calculated_block,
    format_overlay_compare_block,
    format_swap_block,
    malformed_trade_urls,
    parse_items_for_chat,
    pasted_item_texts,
    swap_for_prompt,
    user_states_item_ownership,
)
from app._agent_types import (
    CompareItemsFn,
    DictList,
    ObjDict,
    ObjMap,
    SquireGear,
    StrDict,
    StrList,
    as_dict_list,
    as_int,
    as_obj_dict,
    is_obj_mapping,
)
from app.item_parser import is_poe_item_text

_EMPTY_HISTORY_ERROR = "Message history cannot be empty."
_EMPTY_MESSAGE_ERROR = "The message is empty."
_MISSING_SESSION_ERROR = "Session not found. Start a new chat and try again."
_MISSING_API_KEY_ERROR = (
    "GEMINI_API_KEY is not configured. Add your Google Gemini API key in Settings or backend/.env."
)
_DEFAULT_TURN_ERROR = "Gemini API error."
_PASSIVE_TREE_WIKI_URL = "https://www.poe2wiki.net/wiki/Passive_skill"
_GAME_STATE_KEYS = ("zone", "area_level", "character_level")
_DRAGGED_JSON_LIMIT = 4500


class SettingsPort(Protocol):
    """Minimal settings surface needed during a chat turn."""

    selected_models: dict[str, str]

    def cli_timeout_for(self, _provider: str = "gemini", /) -> int: ...


class SessionStorePort(Protocol):
    """Minimal session-store interface passed from app.agent so monkeypatches keep working."""

    def get_session(
        self,
        session_id: str,
        include_messages: bool = True,
        include_build: bool = True,
    ) -> ObjDict | None: ...

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        sources: list[StrDict] | None = None,
        comparisons: DictList | None = None,
        statuses: StrList | None = None,
        passive_plan: ObjDict | None = None,
    ) -> ObjDict: ...

    def merge_auto_memory(
        self,
        session_id: str,
        *,
        class_name: str | None = None,
        ascendancy: str | None = None,
        passive_nodes: StrList | None = None,
        parsed_items: DictList | None = None,
        user_text_for_title: str | None = None,
    ) -> ObjDict | None: ...


class ModelSelector(Protocol):
    def __call__(
        self,
        user_message: str,
        mode: str,
        sources_mode: str = "wiki_only",
        provider: str | None = None,
    ) -> tuple[str, str]: ...


class AiTurnRunner(Protocol):
    def __call__(
        self,
        *,
        model: str,
        prompt: str,
        timeout_seconds: int,
        image_paths: StrList | None = None,
        system_instruction: str | None = None,
    ) -> AsyncGenerator[ObjDict, None]: ...


class FreshPromptFn(Protocol):
    def __call__(
        self,
        history: list[StrDict],
        sources_mode: str,
        character_memory: ObjDict | None = None,
        loaded_build: ObjDict | None = None,
        precomputed_blocks: StrList | None = None,
        provider: str = "agy",
        squire_gear: SquireGear | None = None,
        squire_skills: DictList | None = None,
        guide_block: str = "",
    ) -> str: ...


class StatedNodesFn(Protocol):
    def __call__(
        self,
        text: str,
        fallback_class: str = "",
        fallback_ascendancy: str = "",
    ) -> tuple[str | None, str | None, StrList]: ...


def _empty_str_list() -> StrList:
    return []


def _empty_str_dict_list() -> list[StrDict]:
    return []


def _empty_dict_list() -> DictList:
    return []


@dataclass(frozen=True)
class TurnRequest:
    """Inputs supplied to one chat turn."""

    history: list[StrDict]
    mode: str = "auto"
    sources_mode: str = "wiki_only"
    session_id: str | None = None
    attached_elements: DictList | None = None
    loaded_build: ObjDict | None = None
    images: StrList | None = None
    api_base_url: str | None = None
    compare_items: CompareItemsFn | None = None
    game_state: ObjDict | None = None
    squire_gear: SquireGear | None = None
    squire_skills: DictList | None = None
    guide_block: str = ""
    statuses: StrList = field(default_factory=_empty_str_list)


@dataclass(frozen=True)
class TurnPorts:
    """Injectable runtime ports populated from app.agent globals on each turn."""

    settings: SettingsPort
    session_store: SessionStorePort
    resolve_api_key: Callable[[], object]
    select_model: ModelSelector
    run_ai_turn: AiTurnRunner
    get_passive_tree: Callable[[], PassiveTreePort]
    record_usage: Callable[[str, str], None]
    ui_language: Callable[[], str]
    save_images: Callable[[StrList], tuple[Path | None, StrList]]
    cleanup_images: Callable[[Path | None], None]
    cards_to_store: Callable[[DictList], DictList]
    equip_tool_wanted: Callable[[str | None, str], bool]
    session_build_marker: Callable[[str | None], tuple[object, int] | None]
    take_chat_result: Callable[[str], ObjDict | None]
    build_system_prompt: Callable[[str, str], str]
    build_fresh_prompt: FreshPromptFn
    format_equip_tool_block: Callable[[str], str]
    format_respec_tool_block: Callable[[str], str]
    malformed_trade_link_note: Callable[[int, str], str]
    passive_plan_block: Callable[[str, ObjDict | None, ObjDict | None], str | None]
    stated_class_and_nodes: StatedNodesFn
    english_item_text_note: str


def empty_usage() -> dict[str, int]:
    """Return zero-initialized token usage counters for a turn."""
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }


@dataclass
class TurnState:
    """Mutable working state carried through the stages of a single chat turn."""

    latest_user_text: str
    active_session: ObjDict | None
    char_mem: ObjDict | None
    model: str
    precomputed_blocks: StrList = field(default_factory=_empty_str_list)
    sources: list[StrDict] = field(default_factory=_empty_str_dict_list)
    comparison_cards: DictList = field(default_factory=_empty_dict_list)
    parsed_items: DictList = field(default_factory=_empty_dict_list)
    overlay_compares: DictList = field(default_factory=_empty_dict_list)
    other_attached: DictList = field(default_factory=_empty_dict_list)
    equip_tool_offered: bool = False
    respec_tool_offered: bool = False
    build_marker_before: tuple[object, int] | None = None
    upload_dir: Path | None = None
    saved_image_paths: StrList = field(default_factory=_empty_str_list)
    collected_tokens: StrList = field(default_factory=_empty_str_list)
    full_resp_text: str = ""
    usage_out: dict[str, int] = field(default_factory=empty_usage)
    turn_ok: bool = False
    turn_error: str = ""


def _optional_dict(value: object) -> ObjDict | None:
    return as_obj_dict(value) if is_obj_mapping(value) else None


def _has_turn_content(request: TurnRequest) -> bool:
    latest_text = str(request.history[-1].get("content") or "")
    return bool(latest_text.strip() or request.images or request.attached_elements)


def validate_turn_preflight(
    request: TurnRequest,
    ports: TurnPorts,
) -> tuple[str | None, ObjDict | None]:
    """Validate history, content, session existence, and API key before running a turn."""
    if not request.history:
        return _EMPTY_HISTORY_ERROR, None
    if not _has_turn_content(request):
        return _EMPTY_MESSAGE_ERROR, None
    active_session = (
        ports.session_store.get_session(request.session_id, include_messages=False)
        if request.session_id
        else None
    )
    if request.session_id and not active_session:
        return _MISSING_SESSION_ERROR, None
    if not ports.resolve_api_key():
        return _MISSING_API_KEY_ERROR, None
    return None, active_session


def resolve_turn_model(
    latest_user_text: str,
    request: TurnRequest,
    ports: TurnPorts,
) -> tuple[str, str]:
    """Choose manual Gemini model override or delegate to the router."""
    selected = ports.settings.selected_models.get("gemini")
    if selected:
        return selected, "Manual"
    return ports.select_model(
        latest_user_text,
        request.mode,
        sources_mode=request.sources_mode,
        provider="gemini",
    )


def format_game_state_block(game_state: ObjMap | None) -> str | None:
    """Format current zone context read from Client.txt when a zone is present."""
    if not game_state or not game_state.get("zone"):
        return None
    where = {key: game_state[key] for key in _GAME_STATE_KEYS if game_state.get(key)}
    return (
        "### WHERE THE PLAYER IS NOW (read from the game's Client.txt)\n"
        + json.dumps(where, ensure_ascii=False)
        + "\nUse it only when it matters to the question (levelling, zone, resistances for the area)."
    )


def format_parsed_items_block(parsed_items: Sequence[ObjMap], english_note: str) -> str:
    """Render deterministic parser output JSON with the optional English-text note."""
    note = english_note if any(item.get("english_text") for item in parsed_items) else ""
    return (
        "### Deterministic PoE 2 Item Parser Output\n"
        + note
        + "```json\n"
        + json.dumps(list(parsed_items), indent=2, ensure_ascii=False)
        + "\n```"
    )


def format_dragged_elements_block(elements: Sequence[ObjMap]) -> str:
    """Render dragged/selected build elements truncated to the prompt budget."""
    return (
        "### DRAGGED / SELECTED BUILD ELEMENTS THE USER IS ASKING ABOUT\n"
        "Answer what the user asks about them. Only if they ask nothing specific, explain why each selected "
        "item/skill/node is in this build, its synergies with the build's skills/passives, and the budget or "
        "endgame alternatives.\n"
        "```json\n"
        + json.dumps(list(elements), indent=2, ensure_ascii=False)[:_DRAGGED_JSON_LIMIT]
        + "\n```"
    )


def _is_overlay_compare(element: ObjMap) -> bool:
    data = element.get("data")
    return is_obj_mapping(data) and data.get("source") == "overlay_compare"


def split_overlay_compares(elements: Sequence[ObjMap]) -> tuple[DictList, DictList]:
    """Partition attached non-pasted elements into overlay comparisons and other selections."""
    compares: DictList = []
    others: DictList = []
    for element in elements:
        target = compares if _is_overlay_compare(element) else others
        target.append(dict(element))
    return compares, others


def loaded_build_source(loaded_build: ObjMap | None) -> StrDict | None:
    """Build citation metadata for a loaded build that carries a URL."""
    if not loaded_build or not loaded_build.get("url"):
        return None
    url = str(loaded_build["url"])
    return {
        "title": str(loaded_build.get("title") or "Loaded Build"),
        "url": url,
        "domain": (urlparse(url).hostname or "mobalytics.gg").replace("www.", ""),
    }


def build_session_updated_event(updated_session: ObjMap) -> ObjDict:
    """Project a session record onto the SSE session_updated event payload."""
    return {
        "type": "session_updated",
        "session": {
            "id": updated_session.get("id"),
            "title": updated_session.get("title"),
            "env_key": updated_session.get("env_key"),
            "env_title": updated_session.get("env_title"),
            "has_build": updated_session.get("has_build"),
            "character_memory": updated_session.get("character_memory"),
            "updated_at": updated_session.get("updated_at"),
        },
    }


def build_build_updated_event(session_id: str, updated_session: ObjMap) -> ObjDict:
    """Project a session record onto the SSE build_updated event payload."""
    return {
        "type": "build_updated",
        "session_id": session_id,
        "loaded_build": updated_session.get("loaded_build"),
        "character_memory": updated_session.get("character_memory"),
    }


def apply_turn_usage(usage_out: dict[str, int], raw_usage: object) -> None:
    """Copy token counters from a _turn_result payload into usage_out."""
    if not is_obj_mapping(raw_usage):
        return
    usage_out["input_tokens"] = as_int(raw_usage.get("input_tokens"), 0)
    usage_out["output_tokens"] = as_int(raw_usage.get("output_tokens"), 0)
    usage_out["cache_read_input_tokens"] = as_int(raw_usage.get("cache_read_tokens"), 0)


def _card_comparisons(card: ObjMap) -> DictList:
    items = [as_obj_dict(card.get("comparison"))]
    items.extend(as_dict_list(card.get("other_slots")))
    return items


def comparison_prompt_block(comparison_cards: Sequence[ObjMap], *, has_build: bool) -> str:
    """Format comparison cards either as build swaps or buildless item value summaries."""
    if not has_build:
        return format_item_value_block([as_obj_dict(card.get("comparison")) for card in comparison_cards])
    swaps = [swap_for_prompt(comp) for card in comparison_cards for comp in _card_comparisons(card)]
    return format_swap_block(swaps)


def _public_comparison_card(card: ObjMap) -> ObjDict:
    return {"raw_text": card.get("raw_text"), "comparison": card.get("comparison")}


def _append_uncalculated_block(state: TurnState, item_texts: StrList, *, has_build: bool) -> None:
    if not has_build:
        return
    compared = {str(card.get("raw_text") or "") for card in state.comparison_cards}
    not_calculated = format_not_calculated_block([text for text in item_texts if text not in compared])
    if not_calculated:
        state.precomputed_blocks.append(not_calculated)


async def _run_item_comparisons(request: TurnRequest, state: TurnState) -> AsyncGenerator[ObjDict, None]:
    if not request.compare_items:
        return
    item_texts = pasted_item_texts(state.latest_user_text, request.attached_elements)
    if not item_texts:
        return
    has_build = bool(request.loaded_build)
    label = "Equipping the item in your PoB2 build..." if has_build else "Reading the item's mod tiers..."
    yield {"type": "status", "tool": "pob2", "label": label}
    state.comparison_cards = await request.compare_items(item_texts)
    if state.comparison_cards:
        yield {
            "type": "comparisons",
            "comparisons": [_public_comparison_card(card) for card in state.comparison_cards],
        }
        state.precomputed_blocks.append(comparison_prompt_block(state.comparison_cards, has_build=has_build))
    _append_uncalculated_block(state, item_texts, has_build=has_build)


def _parse_turn_items(request: TurnRequest, state: TurnState) -> None:
    if is_poe_item_text(state.latest_user_text):
        state.parsed_items.extend(parse_items_for_chat(state.latest_user_text))
    attached_pasted, remaining = extract_attached_pasted_items(request.attached_elements)
    if attached_pasted:
        state.parsed_items.extend(attached_pasted)
    state.overlay_compares, state.other_attached = split_overlay_compares(remaining)


async def _collect_parsed_items(
    request: TurnRequest,
    state: TurnState,
    ports: TurnPorts,
) -> AsyncGenerator[ObjDict, None]:
    _parse_turn_items(request, state)
    if not state.parsed_items:
        return
    yield {
        "type": "status",
        "tool": "item_parser",
        "label": f"Computed exact DPS & stats for {len(state.parsed_items)} item(s)...",
    }
    state.precomputed_blocks.append(format_parsed_items_block(state.parsed_items, ports.english_item_text_note))


def _append_if_present(target: StrList, block: str | None) -> None:
    if block:
        target.append(block)


def _prepare_context_blocks(request: TurnRequest, state: TurnState, ports: TurnPorts) -> None:
    _append_if_present(state.precomputed_blocks, format_game_state_block(request.game_state))
    plan_block = ports.passive_plan_block(state.latest_user_text, state.char_mem, request.loaded_build)
    if plan_block:
        tree = ports.get_passive_tree()
        state.precomputed_blocks.append(plan_block)
        state.sources.append(
            {
                "title": f"PoE 2 Passive Skill Tree (v{tree.version})",
                "url": _PASSIVE_TREE_WIKI_URL,
                "domain": "poe2wiki.net",
            }
        )
    if state.overlay_compares:
        state.precomputed_blocks.append(format_overlay_compare_block(state.overlay_compares))
    if state.other_attached:
        state.precomputed_blocks.append(format_dragged_elements_block(state.other_attached))


def _offer_equip_tool(request: TurnRequest, state: TurnState, ports: TurnPorts) -> None:
    session_id = request.session_id
    if not (state.active_session and session_id):
        return
    if not ports.equip_tool_wanted(session_id, state.latest_user_text):
        return
    state.equip_tool_offered = True
    state.precomputed_blocks.append(ports.format_equip_tool_block(session_id))
    state.build_marker_before = ports.session_build_marker(session_id)


def _offer_respec_tool(request: TurnRequest, state: TurnState, ports: TurnPorts) -> None:
    session_id = request.session_id
    if not (state.active_session and session_id):
        return
    if not (request.loaded_build or {}).get("pob_xml_path"):
        return
    state.respec_tool_offered = True
    state.precomputed_blocks.append(ports.format_respec_tool_block(session_id))
    ports.take_chat_result(session_id)


def _prepare_optional_tools(request: TurnRequest, state: TurnState, ports: TurnPorts) -> None:
    _offer_equip_tool(request, state, ports)
    _offer_respec_tool(request, state, ports)


def _persist_user_turn_and_memory(
    request: TurnRequest,
    state: TurnState,
    ports: TurnPorts,
) -> ObjDict | None:
    session_id = request.session_id
    if not session_id or not state.active_session:
        return None
    ports.session_store.append_message(session_id, "user", state.latest_user_text)
    fallback_cls, fallback_asc = resolve_fallback_class_asc(state.char_mem, request.loaded_build)
    stated_cls, stated_asc, stated_nodes = ports.stated_class_and_nodes(
        state.latest_user_text,
        fallback_class=fallback_cls,
        fallback_ascendancy=fallback_asc,
    )
    owns_pasted = bool(
        state.parsed_items and not state.overlay_compares and user_states_item_ownership(state.latest_user_text)
    )
    owned_items = state.parsed_items if owns_pasted else []
    updated_session = ports.session_store.merge_auto_memory(
        session_id,
        class_name=stated_cls,
        ascendancy=stated_asc,
        passive_nodes=stated_nodes,
        parsed_items=owned_items,
        user_text_for_title=state.latest_user_text,
    )
    if not updated_session:
        return None
    state.char_mem = _optional_dict(updated_session.get("character_memory"))
    return build_session_updated_event(updated_session)


def _handle_turn_result(ev: ObjMap, state: TurnState, ports: TurnPorts) -> ObjDict | None:
    state.turn_ok = True
    state.full_resp_text = str(ev.get("response") or "")
    apply_turn_usage(state.usage_out, ev.get("usage"))
    ports.record_usage("gemini", state.model)
    if not ev.get("streamed_any_delta") and state.full_resp_text:
        state.collected_tokens.append(state.full_resp_text)
        return {"type": "token", "text": state.full_resp_text}
    return None


def _handle_ai_event(ev: ObjMap, state: TurnState, ports: TurnPorts) -> ObjDict | None:
    etype = ev.get("type")
    if etype == "token":
        token = str(ev.get("text") or "")
        if token:
            state.collected_tokens.append(token)
            return {"type": "token", "text": token}
        return None
    if etype == "status":
        return dict(ev)
    if etype == "_turn_result":
        return _handle_turn_result(ev, state, ports)
    if etype == "_turn_error":
        state.turn_error = str(ev.get("message") or _DEFAULT_TURN_ERROR)
    return None


def _gemini_status_event(saved_image_paths: Sequence[str]) -> ObjDict:
    label = (
        f"Inspecting {len(saved_image_paths)} screenshot(s) and PoE 2 build data..."
        if saved_image_paths
        else "Analyzing build data and live PoE 2 sources..."
    )
    return {"type": "status", "tool": "gemini", "label": label}


async def _stream_model_response(
    request: TurnRequest,
    state: TurnState,
    ports: TurnPorts,
) -> AsyncGenerator[ObjDict, None]:
    yield _gemini_status_event(state.saved_image_paths)
    system_prompt = ports.build_system_prompt(request.sources_mode, "gemini")
    prompt = ports.build_fresh_prompt(
        request.history,
        sources_mode=request.sources_mode,
        character_memory=state.char_mem,
        loaded_build=request.loaded_build,
        precomputed_blocks=state.precomputed_blocks,
        provider="gemini",
        squire_gear=request.squire_gear,
        squire_skills=request.squire_skills,
        guide_block=request.guide_block,
    )
    async for ev in ports.run_ai_turn(
        model=state.model,
        prompt=prompt,
        timeout_seconds=ports.settings.cli_timeout_for("gemini"),
        image_paths=state.saved_image_paths or None,
        system_instruction=system_prompt,
    ):
        forwarded = _handle_ai_event(ev, state, ports)
        if forwarded is not None:
            yield forwarded


def _finalize_trade_and_sources(state: TurnState, ports: TurnPorts) -> ObjDict | None:
    joined = "".join(state.collected_tokens)
    bad_trade_urls = malformed_trade_urls(joined)
    note_event: ObjDict | None = None
    if bad_trade_urls:
        note = ports.malformed_trade_link_note(len(bad_trade_urls), ports.ui_language())
        state.collected_tokens.append(note)
        note_event = {"type": "token", "text": note}
    state.sources.extend(extract_urls_from_text(state.full_resp_text or joined))
    return note_event


def _pop_passive_plan(
    request: TurnRequest,
    state: TurnState,
    ports: TurnPorts,
) -> ObjDict | None:
    if not state.respec_tool_offered or not request.session_id:
        return None
    plan = ports.take_chat_result(request.session_id)
    if plan and (plan.get("remove") or plan.get("add")):
        return plan
    return None


def _persist_assistant_turn(
    request: TurnRequest,
    state: TurnState,
    ports: TurnPorts,
    *,
    passive_plan: ObjDict | None,
) -> None:
    final_answer = "".join(state.collected_tokens).strip()
    if not (request.session_id and state.active_session and final_answer):
        return
    ports.session_store.append_message(
        request.session_id,
        "assistant",
        final_answer,
        sources=state.sources,
        comparisons=ports.cards_to_store(state.comparison_cards),
        statuses=request.statuses,
        passive_plan=passive_plan,
    )


def _maybe_build_updated_event(
    request: TurnRequest,
    state: TurnState,
    ports: TurnPorts,
) -> ObjDict | None:
    session_id = request.session_id
    if not (state.equip_tool_offered and session_id):
        return None
    if ports.session_build_marker(session_id) == state.build_marker_before:
        return None
    updated = ports.session_store.get_session(session_id, include_messages=False, include_build=True)
    if updated and updated.get("loaded_build"):
        return build_build_updated_event(session_id, updated)
    return None


def _post_turn_events(request: TurnRequest, state: TurnState, ports: TurnPorts) -> list[ObjDict]:
    state.sources = dedupe_sources(state.sources)
    passive_plan = _pop_passive_plan(request, state, ports)
    _persist_assistant_turn(request, state, ports, passive_plan=passive_plan)
    events: list[ObjDict] = []
    if passive_plan:
        events.append({"type": "passive_plan", "plan": passive_plan})
    build_ev = _maybe_build_updated_event(request, state, ports)
    if build_ev is not None:
        events.append(build_ev)
    if state.sources:
        events.append({"type": "citations", "sources": state.sources})
    events.append({"type": "done", "usage": state.usage_out})
    return events


async def _prepare_turn_inputs(
    request: TurnRequest,
    state: TurnState,
    ports: TurnPorts,
) -> AsyncGenerator[ObjDict, None]:
    async for ev in _run_item_comparisons(request, state):
        yield ev
    async for ev in _collect_parsed_items(request, state, ports):
        yield ev
    _prepare_context_blocks(request, state, ports)
    _prepare_optional_tools(request, state, ports)
    if request.images:
        state.upload_dir, state.saved_image_paths = ports.save_images(request.images)


async def _execute_turn_body(
    request: TurnRequest,
    state: TurnState,
    ports: TurnPorts,
) -> AsyncGenerator[ObjDict, None]:
    build_source = loaded_build_source(request.loaded_build)
    if build_source is not None:
        state.sources.append(build_source)
    session_ev = _persist_user_turn_and_memory(request, state, ports)
    if session_ev is not None:
        yield session_ev
    async for ev in _stream_model_response(request, state, ports):
        yield ev
    if not state.turn_ok:
        yield {"type": "error", "message": state.turn_error or _DEFAULT_TURN_ERROR}
        return
    note_ev = _finalize_trade_and_sources(state, ports)
    if note_ev is not None:
        yield note_ev


def _init_turn_state(
    latest_user_text: str,
    active_session: Mapping[str, object] | None,
    model: str,
) -> TurnState:
    char_mem = _optional_dict(active_session.get("character_memory")) if active_session else None
    return TurnState(
        latest_user_text=latest_user_text,
        active_session=dict(active_session) if active_session else None,
        char_mem=char_mem,
        model=model,
    )


async def run_chat_turn(request: TurnRequest, ports: TurnPorts) -> AsyncGenerator[ObjDict, None]:
    """Execute one chat turn end-to-end with guaranteed temp-image cleanup."""
    error_msg, active_session = validate_turn_preflight(request, ports)
    if error_msg is not None:
        yield {"type": "error", "message": error_msg}
        return
    latest_user_text = str(request.history[-1].get("content") or "")
    model, route_reason = resolve_turn_model(latest_user_text, request, ports)
    yield {"type": "meta", "model": model, "route_reason": route_reason}
    state = _init_turn_state(latest_user_text, active_session, model)
    async with contextlib.aclosing(_prepare_turn_inputs(request, state, ports)) as prep_events:
        async for ev in prep_events:
            yield ev
    try:
        async with contextlib.aclosing(_execute_turn_body(request, state, ports)) as body_events:
            async for ev in body_events:
                yield ev
    finally:
        ports.cleanup_images(state.upload_dir)
    if not state.turn_ok:
        return
    for ev in _post_turn_events(request, state, ports):
        yield ev


__all__ = [
    "AiTurnRunner",
    "FreshPromptFn",
    "ModelSelector",
    "SessionStorePort",
    "SettingsPort",
    "StatedNodesFn",
    "TurnPorts",
    "TurnRequest",
    "TurnState",
    "apply_turn_usage",
    "build_build_updated_event",
    "build_session_updated_event",
    "comparison_prompt_block",
    "empty_usage",
    "format_dragged_elements_block",
    "format_game_state_block",
    "format_parsed_items_block",
    "loaded_build_source",
    "resolve_turn_model",
    "run_chat_turn",
    "split_overlay_compares",
    "validate_turn_preflight",
]
