from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import itertools
import json
import logging
import subprocess
import sys
import time
import webbrowser
from collections.abc import AsyncGenerator, AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from app import _main_overlay as _ov
from app._main_builds import (
    character_memory_from_build,
    chat_build_with_snapshot,
    engine_last_error,
    engine_unavailable_reason,
    is_pob2_build,
    keep_known_icons,
    link_url_or_none,
    missing_build_xml_code,
    overlay_build_summary,
    overlay_session_summary,
    read_session_build_xml,
    resolve_active_overlay_session,
    save_mobalytics_session,
    session_for_synced_build,
    synced_title,
    unavailable_message,
    update_synced_session,
)
from app._main_catalog import (
    apply_squire_delete,
    apply_squire_weapon_rules,
    build_passive_tree_layout,
    build_squire_payload,
    fetch_gem_details,
    localize_game_text,
)
from app._main_overlay import EQUIP_LAST_COMPARED_MAX_AGE_S as EQUIP_LAST_COMPARED_MAX_AGE_S
from app._main_types import (
    BROWSER_ERRORS,
    CARD_REFRESH_ERRORS,
    CHAT_TURN_ERRORS,
    ITEM_VALUE_ERRORS,
    MOBALYTICS_ERRORS,
    OVERLAY_LAUNCH_ERRORS,
    POB_IMPORT_ERRORS,
    POLL_ERRORS,
    SKILL_DETAIL_ERRORS,
    TRANSLATION_ERRORS,
    JsonDict,
    LocalChangeRefused,
    as_dict,
    as_dict_list,
    as_list,
    as_opt_dict,
    get_opt_dict,
    get_str,
)
from app.agent import active_quota_cooldowns, stream_poe2_chat
from app.app_settings import apply_saved_cli_choices
from app.app_settings import router as app_settings_router
from app.build_guide import (
    MAX_UPLOAD_BYTES,
    build_level,
    guide_view,
    parse_guide,
    suggest_stage,
)
from app.cache import cache
from app.cli_models import list_cli_models
from app.cli_quota import cli_quota
from app.config import CliProvider, get_settings
from app.item_parser import NOT_AN_ITEM_MESSAGE, looks_like_item_copy, parse_poe2_items, parse_single_item
from app.item_ratings import rate_equipped_items
from app.item_translate import (
    TRANSLATE_TIMEOUT_S,
    is_english_item,
    translate_item_offline,
    translate_item_to_english,
)
from app.item_upgrades import find_upgrades
from app.item_value import assess_item, price_spec
from app.mobalytics_parser import MobalyticsBlockedError, fetch_and_parse_mobalytics_build
from app.overlay_state import overlay_hub
from app.passive_respec import MAX_POINTS, passive_respec, remember_for_chat
from app.passive_tree import get_passive_tree
from app.pob_engine import installed_pob2_stamp, pob_engine
from app.pob_parser import (
    cache_build_xml,
    find_local_pob2_builds,
    import_local_pob2_xml,
    import_pob2_build,
    main_skill_of,
    read_build_xml,
    rebuild_build_from_xml,
)
from app.security.http_guard import (
    cleanup_server_token,
    install_security_middleware,
    require_auth,
    write_server_token,
)
from app.sessions import session_store
from app.squire import (
    merge_squire_skills,
    parse_squire_item,
    squire_skills_from_build,
    validate_squire_skills,
)
from app.tools.trade import build_trade_search_link
from app.tools.trade_price import price_check, price_check_enabled
from app.updater import (
    apply_update,
    cancel_update_on_close,
    check_update_status,
    clear_restart_flag,
    trigger_restart,
)
from app.weighted_trade import slot_trade_link

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
settings = get_settings()

_character_memory_from_build = character_memory_from_build
_chat_build_with_snapshot = chat_build_with_snapshot
_synced_title = synced_title


async def _client_log_poll_loop() -> None:
    """Background 1.5s read-only tailer for PoE 2 Client.txt (100% ToS-safe)."""
    while True:
        try:
            overlay_hub.poll_client_log()
        except POLL_ERRORS:
            logger.debug("Client.txt poll iteration failed", exc_info=True)
        await asyncio.sleep(1.5)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    apply_saved_cli_choices()
    clear_restart_flag()
    active_token = write_server_token()
    overlay_hub.poll_client_log()
    poll_task = asyncio.create_task(_client_log_poll_loop())
    try:
        yield
    finally:
        poll_task.cancel()
        try:
            await poll_task
        except asyncio.CancelledError:
            pass
        cancel_update_on_close()
        pob_engine.shutdown()
        await cache.close()
        cleanup_server_token(active_token)


app = FastAPI(
    title="PoE 2 Live Build & Wiki Assistant API",
    version="1.10.3",
    lifespan=lifespan,
)

install_security_middleware(app, exact_origins=settings.cors_origin_list)
app.include_router(app_settings_router)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=0, max_length=200000)


MAX_ATTACHED_IMAGES = 4
MAX_IMAGE_DATA_URL_CHARS = 12_000_000  # ~9MB decoded per screenshot


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(..., min_length=1, max_length=2000)
    mode: Literal["auto", "fast", "deep"] = "auto"
    sources_mode: Literal["full", "wiki_only"] = "wiki_only"
    session_id: str | None = None
    attached_elements: list[dict[str, object]] | None = None
    loaded_build: dict[str, object] | None = None
    images: list[str] | None = Field(default=None, max_length=MAX_ATTACHED_IMAGES)
    # Chosen by the client, so its Stop button can end exactly this turn
    turn_id: str | None = Field(default=None, max_length=100)

    @field_validator("images")
    @classmethod
    def _validate_images(cls, value: list[str] | None) -> list[str] | None:
        if not value:
            return value
        for data_url in value:
            if len(data_url) > MAX_IMAGE_DATA_URL_CHARS:
                raise ValueError("Attached image is too large (max ~9MB).")
            if not data_url.startswith("data:image/") or ";base64," not in data_url[:64]:
                raise ValueError("Attached image must be a base64 data:image/ URL.")
        return value

    @model_validator(mode="after")
    def _latest_message_has_something_to_answer(self) -> ChatRequest:
        # Earlier turns may be empty (an assistant reply that was stopped), the one being asked may
        # not: text, a screenshot or an attached item/build element is needed to start the CLI.
        if not self.messages[-1].content.strip() and not self.images and not self.attached_elements:
            raise ValueError("The last message is empty.")
        return self


class ParseMobalyticsRequest(BaseModel):
    url: str = Field(..., min_length=10, max_length=500)
    session_id: str | None = None


class ImportPoBRequest(BaseModel):
    code_or_url: str = Field(..., min_length=10, max_length=150000)
    session_id: str | None = None


class SyncLocalPoBRequest(BaseModel):
    file_path: str | None = None
    session_id: str | None = None


class CreateSessionRequest(BaseModel):
    title: str = "New Build Session"
    character_memory: dict[str, object] | None = None
    env_key: str = "general"
    env_title: str = "General"
    loaded_build: dict[str, object] | None = None


class UpdateSessionRequest(BaseModel):
    title: str | None = None
    character_memory: dict[str, object] | None = None
    env_key: str | None = None
    env_title: str | None = None
    loaded_build: dict[str, object] | None = None


class ParseItemRequest(BaseModel):
    raw_text: str = Field(..., min_length=1, max_length=20000)


class ItemRatingsRequest(BaseModel):
    session_id: str = Field(..., min_length=1)


class SquireItemRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=100)
    raw_text: str = Field(..., min_length=1, max_length=20000)
    slot: str | None = Field(None, max_length=32)


class SquireSkillEntry(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    kind: Literal["skill", "support"] = "skill"
    level: int = Field(20, ge=1, le=40)
    quality: int = Field(0, ge=0, le=30)


class SquireSkillsRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=100)
    skills: list[SquireSkillEntry] = Field(default_factory=lambda: [], max_length=5)


class SquireResetRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=100)


class TradeLinkRequest(BaseModel):
    url: str = Field(..., max_length=8000)


class ItemUpgradeRequest(ItemRatingsRequest):
    # A paperdoll slot such as "leftRing"
    slot: str = Field(..., min_length=1, max_length=40)


class PassiveRespecRequest(ItemRatingsRequest):
    goal: Literal["no_loss", "dps", "ehp"] = "no_loss"
    points: int = Field(default=5, ge=1, le=MAX_POINTS)
    # "next" spends new points, "respec" refunds passives and spends their points again
    mode: Literal["next", "respec"] = "respec"
    # 0: shared passives only, 1-3: that weapon set only, None: whatever the mode allows
    weapon_set: int | None = Field(default=None, ge=0, le=3)
    # Set by the chat tool: the result is then shown with the answer being written
    from_chat: bool = False


class GuideUploadRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=100)
    filename: str = Field(..., min_length=1, max_length=255)
    content_base64: str = Field(..., min_length=1, max_length=MAX_UPLOAD_BYTES * 4 // 3 + 8)


class GuideStageRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=100)
    stage: int = Field(..., ge=0)


class OverlayCompareRequest(BaseModel):
    raw_text: str = Field(..., min_length=1, max_length=20000)
    session_id: str | None = None
    slot_override: str | None = None
    source: Literal["manual", "clipboard", "hotkey"] = "manual"
    # A chat without a build: judge the item alone, never against some other session's build
    without_build: bool = False


class ItemPriceRequest(BaseModel):
    raw_text: str = Field(..., min_length=1, max_length=20000)


class OverlayEquipRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=100)
    raw_text: str = Field(..., min_length=1, max_length=20000)
    # A paperdoll slot ("leftRing") or a PoB2 slot name ("Ring 1")
    slot: str = Field(..., min_length=1, max_length=40)


class OverlayEquipLastComparedRequest(BaseModel):
    # None (the MCP server, which knows no session ids): the session the comparison was made for
    session_id: str | None = Field(default=None, min_length=1, max_length=100)
    slot: str | None = Field(default=None, max_length=40)


class OverlayUndoLocalChangesRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=100)


class OverlayConfigRequest(BaseModel):
    client_txt_path: str | None = None
    auto_compare_clipboard: bool | None = None
    auto_hide_outside_poe2: bool | None = None
    opacity: float | None = None
    click_through: bool | None = None


class OverlayCommandRequest(BaseModel):
    command: Literal[
        "toggle_drawer", "open_compare", "open_chat", "open_build", "collapse", "toggle_click_through",
        # Sent by the main app's settings to the overlay window
        "set_drawer_key", "reset_drawer_key", "quit",
    ]
    payload: dict[str, object] | None = None


@app.get("/api/health")
async def health() -> JsonDict:
    from app.ai.mcp_chat import resolve_gemini_api_key

    tree = get_passive_tree()
    return {
        "status": "ok",
        "version": app.version,
        "backend_engine": "gemini-mcp",
        "cli_provider": settings.cli_provider,
        "gemini_configured": bool(resolve_gemini_api_key()),
        "redis_configured": bool(settings.redis_url),
        "passive_tree": {"version": tree.version, "nodes": len(tree.nodes)},
        "models": settings.active_cli_models(),
    }


@app.get("/api/models")
async def list_models_endpoint(cli: CliProvider) -> JsonDict:
    """Models to choose from for one CLI; empty when it cannot list them."""
    return {"models": await asyncio.to_thread(list_cli_models, cli)}


@app.get("/api/usage")
async def cli_usage_endpoint() -> JsonDict:
    """AI requests made through this app, and the models waiting for their quota to reset."""
    return {"requests": session_store.cli_request_counts(), "cooldowns": active_quota_cooldowns()}


@app.delete("/api/usage")
async def clear_cli_usage_endpoint() -> JsonDict:
    session_store.clear_cli_requests()
    return {"cleared": True}


def _quota_response(raw: object) -> JsonDict:
    return {"groups": as_dict_list(raw), "unavailable": raw is None}


@app.get("/api/usage/quota")
async def cli_quota_endpoint(cli: CliProvider) -> JsonDict:
    """What the CLI says is left of the account's quota (takes seconds)."""
    return _quota_response(await asyncio.to_thread(cli_quota, cli))


class LocalizeGameTextRequest(BaseModel):
    lang: str = "en"
    names: list[str] = Field(default_factory=list)
    stats: list[str] = Field(default_factory=list)


class GemDetailsRequest(BaseModel):
    names: list[str] = Field(default_factory=list)
    lang: str = "en"


@app.post("/api/i18n/localize")
async def localize_game_text_endpoint(req: LocalizeGameTextRequest) -> JsonDict:
    """Translate English PoE 2 names and stat lines with the game's own text."""
    return localize_game_text(lang=req.lang, names=req.names, stats=req.stats)


@app.post("/api/gems/details")
async def gem_details_endpoint(req: GemDetailsRequest) -> JsonDict:
    """Return PoB2 gem descriptions & effects with optional localization."""
    return fetch_gem_details(names=req.names, lang=req.lang)


@app.get("/api/passive-tree/layout")
async def passive_tree_layout_endpoint(
    class_name: str = "",
    ascendancy: str = "",
    lang: str = "en",
) -> JsonDict:
    """Return compact x/y coordinates, types, and edges for the Passive Skill Tree canvas."""
    return build_passive_tree_layout(class_name=class_name, ascendancy=ascendancy, lang=lang)


@app.post("/api/parse-item")
async def parse_item_endpoint(req: ParseItemRequest) -> JsonDict:
    items = parse_poe2_items(req.raw_text)
    return {"count": len(items), "items": items}


def _session_build_xml(session_id: str) -> str:
    """The PoB2 XML of a session's build; an HTTP error says why there is none."""
    session = as_opt_dict(session_store.get_session(session_id, include_messages=False, include_build=True))
    if session is None:
        raise HTTPException(status_code=404, detail="That session does not exist.")
    loaded_build = get_opt_dict(session, "loaded_build")
    if loaded_build is None:
        raise HTTPException(status_code=400, detail=unavailable_message("no_build"))
    build_xml = read_session_build_xml(loaded_build, read_xml=read_build_xml)
    if not build_xml:
        code = "no_pob2_snapshot" if is_pob2_build(loaded_build) else "not_pob2_build"
        raise HTTPException(status_code=400, detail=unavailable_message(code))
    return build_xml


async def _audit_items(build_xml: str) -> JsonDict:
    if not pob_engine.available():
        reason = engine_unavailable_reason(pob_engine)
        raise HTTPException(status_code=503, detail=get_str(reason, "message"))
    audit = as_opt_dict(await asyncio.to_thread(pob_engine.audit_items, build_xml))
    if not audit:
        detail = engine_last_error(pob_engine)
        raise HTTPException(status_code=502, detail=detail or "PoB2 could not check the items of this build.")
    return audit


def _ratings_key(build_xml: str) -> str:
    parts = (app.version, installed_pob2_stamp(), build_xml)
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


@app.post("/api/item-ratings")
async def item_ratings_endpoint(req: ItemRatingsRequest) -> JsonDict:
    """Rate every equipped item of a session's PoB2 build with the user's installed PoB2."""
    build_xml = _session_build_xml(req.session_id)
    key = _ratings_key(build_xml)
    audit = await _audit_items(build_xml)
    rated = as_dict(await asyncio.to_thread(rate_equipped_items, audit, functools.partial(pob_engine.try_mods, build_xml)))
    session_store.save_item_ratings(key, rated)
    return rated


@app.get("/api/item-ratings")
async def saved_item_ratings_endpoint(session_id: str = Query(..., max_length=100)) -> JsonDict:
    """The ratings already made for this exact build, without starting PoB2."""
    try:
        build_xml = _session_build_xml(session_id)
    except HTTPException as exc:
        if exc.status_code == 400:
            return {"items": None}
        raise
    saved = as_opt_dict(session_store.get_item_ratings(_ratings_key(build_xml)))
    return saved if saved is not None else {"items": None}


@app.post("/api/item-upgrade")
async def item_upgrade_endpoint(req: ItemUpgradeRequest) -> JsonDict:
    """The most helpful mods for one paperdoll slot with a trade search link."""
    build_xml = _session_build_xml(req.session_id)
    audit = await _audit_items(build_xml)
    found = as_dict_list(
        await asyncio.to_thread(find_upgrades, audit, functools.partial(pob_engine.try_mods, build_xml), req.slot)
    )
    if not found:
        return {"upgrade": None}
    upgrade = dict(found[0])
    spec = as_dict(upgrade.pop("trade_spec", None))
    by_mods = as_dict(await build_trade_search_link(spec))
    weighted = as_dict(
        await slot_trade_link(
            build_xml, get_str(upgrade, "pob_slot"), {"max_level": spec.get("max_level")}, None, build_trade_search_link
        )
    )
    upgrade["trade_url"] = link_url_or_none(by_mods)
    upgrade["weighted_trade_url"] = link_url_or_none(weighted)
    upgrade["weighted_unavailable"] = weighted.get("weighted_unavailable")
    return {"upgrade": upgrade}


@app.post("/api/passive-respec")
async def passive_respec_endpoint(req: PassiveRespecRequest) -> JsonDict:
    """The best passives found to take next or to swap, measured with the user's installed PoB2."""
    session = as_opt_dict(session_store.get_session(req.session_id, include_messages=False, include_build=True))
    if session is None:
        raise HTTPException(status_code=404, detail="That session does not exist.")
    loaded_build = get_opt_dict(session, "loaded_build")
    build_xml = read_session_build_xml(loaded_build, read_xml=read_build_xml)
    if not build_xml:
        code = missing_build_xml_code(loaded_build)
        return {"ok": False, "error": code, "message": unavailable_message(code)}
    result = as_dict(
        await asyncio.to_thread(
            passive_respec,
            build_xml,
            pob_engine,
            goal=req.goal,
            points=req.points,
            mode=req.mode,
            weapon_set=req.weapon_set,
        )
    )
    _finalize_respec_result(result, loaded_build=loaded_build, req=req)
    return result


def _finalize_respec_result(result: JsonDict, *, loaded_build: JsonDict | None, req: PassiveRespecRequest) -> None:
    if not result.get("ok"):
        return
    result["build_id"] = Path(get_str(loaded_build, "pob_xml_path")).stem
    if req.from_chat:
        remember_for_chat(req.session_id, result)


def _guide_session(session_id: str) -> JsonDict:
    session = as_opt_dict(session_store.get_session(session_id, include_messages=False, include_build=True))
    if session is None:
        raise HTTPException(status_code=404, detail="That session does not exist.")
    return session


@app.get("/api/build-guide")
async def get_build_guide_endpoint(
    session_id: str = Query(..., max_length=100),
    variant: int = Query(0, ge=0),
) -> JsonDict:
    """The guide added to this build, with each wanted stat checked against equipped items."""
    session = _guide_session(session_id)
    guide = as_opt_dict(session_store.get_guide(session))
    view = guide_view(guide, get_opt_dict(session, "loaded_build"), variant) if guide else None
    return {"guide": view}


@app.post("/api/build-guide")
async def upload_build_guide_endpoint(req: GuideUploadRequest) -> JsonDict:
    """Add a .build file or a Mobalytics .zip as this build's guide."""
    session = _guide_session(req.session_id)
    try:
        content = base64.b64decode(req.content_base64, validate=True)
        guide = as_dict(await asyncio.to_thread(parse_guide, req.filename, content))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    loaded_build = get_opt_dict(session, "loaded_build")
    guide["stage"] = suggest_stage(guide, build_level(loaded_build))
    session_store.set_guide(session, guide)
    return {"guide": guide_view(guide, loaded_build)}


@app.post("/api/build-guide/stage")
async def set_build_guide_stage_endpoint(req: GuideStageRequest) -> JsonDict:
    session = _guide_session(req.session_id)
    guide = as_opt_dict(session_store.get_guide(session))
    if guide is None or req.stage >= len(as_list(guide.get("stages"))):
        raise HTTPException(status_code=404, detail="That guide stage does not exist.")
    guide["stage"] = req.stage
    session_store.set_guide(session, guide)
    return {"guide": guide_view(guide, get_opt_dict(session, "loaded_build"))}


@app.delete("/api/build-guide")
async def delete_build_guide_endpoint(session_id: str = Query(..., max_length=100)) -> JsonDict:
    session_store.set_guide(_guide_session(session_id), None)
    return {"guide": None}


def _save_squire_gear(session: JsonDict, gear: JsonDict | None) -> None:
    saver: object = getattr(session_store, "set_squire_gear", None)
    if callable(saver):
        saver(session, gear)


def _squire_payload(session: JsonDict, stored: JsonDict | None = None) -> JsonDict:
    raw_stored = stored if stored is not None else as_dict(session_store.get_squire_gear(session))
    return build_squire_payload(get_opt_dict(session, "loaded_build"), raw_stored)


@app.get("/api/squire")
async def get_squire_endpoint(session_id: str = Query(..., max_length=100)) -> JsonDict:
    return _squire_payload(_guide_session(session_id))


@app.post("/api/squire/item")
async def set_squire_item_endpoint(req: SquireItemRequest) -> JsonDict:
    session = _guide_session(req.session_id)
    try:
        resolved_slot, item = parse_squire_item(req.raw_text, req.slot)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    gear = as_dict(session_store.get_squire_gear(session))
    gear[resolved_slot] = item
    apply_squire_weapon_rules(
        gear,
        loaded_build=get_opt_dict(session, "loaded_build"),
        resolved_slot=resolved_slot,
        item=item,
    )
    _save_squire_gear(session, gear)
    return {**_squire_payload(session, gear), "slot": resolved_slot, "item": item}


@app.post("/api/squire/skills")
async def set_squire_skills_endpoint(req: SquireSkillsRequest) -> JsonDict:
    session = _guide_session(req.session_id)
    gear = as_dict(session_store.get_squire_gear(session))
    loaded_build = get_opt_dict(session, "loaded_build")
    accepted = [
        *as_dict_list(squire_skills_from_build(loaded_build)),
        *as_dict_list(merge_squire_skills(loaded_build, gear)),
    ]
    try:
        validated = validate_squire_skills([s.model_dump() for s in req.skills], accepted)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    gear["_skills"] = validated
    _save_squire_gear(session, gear)
    return _squire_payload(session, gear)


@app.post("/api/squire/reset")
async def reset_squire_endpoint(req: SquireResetRequest) -> JsonDict:
    session = _guide_session(req.session_id)
    _save_squire_gear(session, None)
    return _squire_payload(session, {})


@app.delete("/api/squire/item")
async def delete_squire_item_endpoint(
    session_id: str = Query(..., max_length=100),
    slot: str | None = Query(None, max_length=32),
) -> JsonDict:
    session = _guide_session(session_id)
    gear = apply_squire_delete(
        as_dict(session_store.get_squire_gear(session)),
        loaded_build=get_opt_dict(session, "loaded_build"),
        slot=slot,
    )
    _save_squire_gear(session, gear)
    return _squire_payload(session, gear)


@app.get("/api/sessions")
async def list_sessions_endpoint() -> JsonDict:
    cancel_update_on_close()
    return {"sessions": session_store.list_sessions()}


@app.post("/api/sessions")
async def create_session_endpoint(req: CreateSessionRequest) -> JsonDict:
    return as_dict(
        session_store.create_session(
            title=req.title,
            character_memory=req.character_memory,
            env_key=req.env_key,
            env_title=req.env_title,
            loaded_build=req.loaded_build,
        )
    )


@app.get("/api/sessions/{session_id}")
async def get_session_endpoint(session_id: str) -> JsonDict:
    session = as_opt_dict(session_store.get_session(session_id, include_messages=True, include_build=True))
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


@app.patch("/api/sessions/{session_id}")
async def update_session_endpoint(session_id: str, req: UpdateSessionRequest) -> JsonDict:
    session = as_opt_dict(
        session_store.update_session(
            session_id,
            title=req.title,
            character_memory=req.character_memory,
            env_key=req.env_key,
            env_title=req.env_title,
            loaded_build=req.loaded_build,
        )
    )
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


@app.delete("/api/sessions/{session_id}")
async def delete_session_endpoint(session_id: str) -> JsonDict:
    if not session_store.delete_session(session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    return {"deleted": True}


@app.get("/api/pob/local-builds")
async def list_local_pob_builds_endpoint() -> JsonDict:
    return {"builds": find_local_pob2_builds()}


def _session_for_synced_build(session_id: str | None, build: JsonDict) -> JsonDict | None:
    return session_for_synced_build(session_id, build, store=session_store)


async def _read_local_pob_build(req: SyncLocalPoBRequest) -> JsonDict:
    open_session = (
        as_opt_dict(session_store.get_session(req.session_id, include_messages=False, include_build=True))
        if req.session_id
        else None
    )
    loaded = get_opt_dict(open_session, "loaded_build")
    build = await import_local_pob2_xml(file_path=req.file_path, prefer_skill=main_skill_of(loaded))
    return as_dict(build)


@app.post("/api/pob/sync-local")
async def sync_local_pob_endpoint(req: SyncLocalPoBRequest) -> JsonDict:
    try:
        build = await _read_local_pob_build(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except POB_IMPORT_ERRORS as exc:
        raise HTTPException(status_code=500, detail=f"Failed to read PoB2 file: {exc}") from exc

    keep_known_icons(build, req.session_id, store=session_store)
    mem = character_memory_from_build(build)
    existing = _session_for_synced_build(req.session_id, build)
    updated_session: JsonDict | None = None
    replaced = 0
    if existing is not None:
        updated_session, replaced = update_synced_session(existing, build=build, mem=mem, store=session_store)
        if updated_session is not None and replaced:
            await _local_changes_replaced(get_str(existing, "id"), build)
    if updated_session is None:
        replaced = 0
        updated_session = _create_build_session(build, mem)
    return {**build, "session": updated_session, "replaced_local_changes": replaced}


def _create_build_session(build: JsonDict, mem: JsonDict) -> JsonDict:
    env_title = get_str(build, "title")
    return as_dict(
        session_store.create_session(
            title=f"{env_title} — Character",
            character_memory=mem,
            env_key=get_str(build, "url"),
            env_title=env_title,
            loaded_build=build,
        )
    )


@app.post("/api/pob/import")
async def import_pob_endpoint(req: ImportPoBRequest) -> JsonDict:
    try:
        build = as_dict(await import_pob2_build(req.code_or_url))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except POB_IMPORT_ERRORS as exc:
        logger.exception("PoB2 import failed")
        raise HTTPException(status_code=502, detail="Could not read the PoB2 code or link.") from exc

    keep_known_icons(build, req.session_id, store=session_store)
    created_session = _create_build_session(build, character_memory_from_build(build))
    return {**build, "session": created_session}


@app.post("/api/mobalytics/parse")
async def parse_mobalytics_endpoint(req: ParseMobalyticsRequest) -> JsonDict:
    try:
        build = as_dict(await fetch_and_parse_mobalytics_build(req.url))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MobalyticsBlockedError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except MOBALYTICS_ERRORS as exc:
        raise HTTPException(status_code=502, detail=f"Could not read the Mobalytics page: {exc}") from exc

    created_session = save_mobalytics_session(req.session_id, build, store=session_store)
    return {**build, "session": created_session}


@functools.lru_cache(maxsize=16)
def _skill_details(xml_path: str) -> list[JsonDict]:
    """PoB2's numbers and gem texts for every skill of a snapshot."""
    details = as_dict_list(pob_engine.skill_details(Path(xml_path).read_text(encoding="utf-8", errors="replace")))
    if not details:
        raise LookupError("PoB2 gave no skill details")
    return details


async def _with_skill_details(build: JsonDict | None) -> JsonDict | None:
    """Return ``build`` enriched with PoB2 skill details when available."""
    xml_path = get_str(build, "pob_xml_path") if build else ""
    if not build or not xml_path:
        return build
    try:
        details = await asyncio.to_thread(_skill_details, xml_path)
    except SKILL_DETAIL_ERRORS as exc:
        logger.info("No PoB2 skill details for the chat: %s", exc)
        return build
    return {**build, "pob_skill_details": details}


async def _chat_setup(req: ChatRequest, request: Request):
    return await _ov.prepare_chat_turn(
        req.session_id,
        req.loaded_build,
        request.scope.get("server"),
        store=session_store,
        enrich_fn=_with_skill_details,
        chat_build_fn=_chat_build_with_snapshot,
        compare_fn=_compare_items_for_chat,
        judge_fn=_judge_items_for_chat,
    )


@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest, request: Request):
    history = [m.model_dump() for m in req.messages]
    chat_build, api_base_url, compare_items, squire_gear, squire_skills, guide_block = await _chat_setup(req, request)

    async def events() -> AsyncGenerator[dict[str, object], None]:
        async for event in stream_poe2_chat(
            history=history,
            mode=req.mode,
            sources_mode=req.sources_mode,
            session_id=req.session_id,
            attached_elements=req.attached_elements,
            loaded_build=chat_build,
            images=req.images,
            api_base_url=api_base_url,
            compare_items=compare_items,
            game_state=overlay_hub.poll_client_log(),
            squire_gear=squire_gear,
            squire_skills=squire_skills,
            guide_block=guide_block,
        ):
            yield event

    # Switching chats drops this request. A session's turn runs as its own task, so the CLI keeps
    # answering and the reply is saved for when the chat is opened again.
    # Stop ends it through /api/chat/stop.
    # ponytail: the reopened chat shows the reply once it is saved; no live re-attach yet.
    source = _run_in_background(events(), req.session_id, req.turn_id) if req.session_id else events()

    async def event_generator():
        async for event in source:
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# One turn per session at a time: a question asked while the last answer still runs in the
# background waits for it, so the CLI conversation and the saved message order stay intact.
# ponytail: one lock per session ever chatted in, kept until restart (a few bytes each).
_session_turn_locks: dict[str, asyncio.Lock] = {}
# Running and waiting turns by the id the client gave them
_turn_tasks: dict[str, asyncio.Task[None]] = {}


@app.post("/api/chat/stop/{turn_id}")
async def stop_chat_turn_endpoint(turn_id: str):
    """End one turn and its CLI. By turn, not session: the overlay and the web UI can share a chat."""
    task = _turn_tasks.get(turn_id)
    return {"stopped": task is not None and task.cancel()}


async def _run_in_background(
    events: AsyncIterator[dict[str, object]],
    session_id: str,
    turn_id: str | None = None,
) -> AsyncGenerator[dict[str, object], None]:
    """Relay ``events`` from a task that finishes even when the reader stops early."""
    queue: asyncio.Queue[dict[str, object] | None] = asyncio.Queue()
    lock = _session_turn_locks.setdefault(session_id, asyncio.Lock())

    async def run() -> None:
        try:
            if lock.locked():
                queue.put_nowait({"type": "status", "tool": "chat", "label": "Finishing the previous answer first..."})
            async with lock:
                async for event in events:
                    queue.put_nowait(event)
        except CHAT_TURN_ERRORS:
            logger.exception("Chat turn failed")
            queue.put_nowait({"type": "error", "message": "The chat turn failed on the server."})
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(run())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    if turn_id:
        _turn_tasks[turn_id] = task
        task.add_done_callback(lambda _: _turn_tasks.pop(turn_id, None))
    while (event := await queue.get()) is not None:
        yield event


def _resolve_active_overlay_session(session_id: str | None = None) -> JsonDict | None:
    return resolve_active_overlay_session(session_id, store=session_store)


@app.get("/api/overlay/state")
async def overlay_state_endpoint(session_id: str | None = Query(default=None)):
    """Return a lightweight HUD snapshot (active build stats, equipped gear, Client.txt status, last compare)."""
    client_log_state = overlay_hub.poll_client_log()
    active_session = _resolve_active_overlay_session(session_id)
    return {
        "sessions": session_store.list_sessions(),
        "active_session": overlay_session_summary(active_session),
        "build": overlay_build_summary(active_session),
        "client_log": client_log_state,
        "preferences": dict(overlay_hub.preferences),
        "latest_comparison": overlay_hub.latest_comparison,
        "latest_comparison_raw": overlay_hub.latest_comparison_raw,
        "latest_comparison_at": overlay_hub.latest_comparison_at,
        "overlay_running": bool(_find_running_overlay_hwnd()),
        "drawer_key": _overlay_drawer_key_label(),
    }


_background_tasks: set[asyncio.Task[None]] = set()

# One AI CLI translation per item text at a time: copying the same item again or toggling the
# ring slot joins the running translation instead of starting another CLI process.
_translations_in_flight: dict[str, asyncio.Future[JsonDict]] = {}
# A failed translation is remembered briefly so the same item does not start the CLI over and over.
TRANSLATION_FAILURE_TTL_S = 120.0
_translation_failures: dict[str, tuple[float, str]] = {}
# Longest the card waits for a background translation: the CLI limit for the configured CLI
# and once more for the fallback CLI, plus a little slack.
TRANSLATION_PENDING_TIMEOUT_S = TRANSLATE_TIMEOUT_S * 2 + 15


def _translation_key(raw_text: str) -> str:
    return hashlib.sha256(raw_text.strip().encode("utf-8")).hexdigest()


def _recent_translation_failure(raw_text: str) -> str | None:
    """The error of a translation of this exact item that failed in the last couple of minutes."""
    hit = _translation_failures.get(_translation_key(raw_text))
    if not hit:
        return None
    if hit[0] <= time.monotonic():
        _translation_failures.pop(_translation_key(raw_text), None)
        return None
    return hit[1]


async def _translate_item_dict(raw_text: str) -> JsonDict:
    return dict(await translate_item_to_english(raw_text))


def _create_bg_task(coro: Coroutine[object, object, None]) -> asyncio.Task[None]:
    return asyncio.create_task(coro)


def _ov_ctx() -> _ov.OverlayCtx:
    return _ov.OverlayCtx(
        hub=overlay_hub, engine=pob_engine, store=session_store, read_xml=read_build_xml,
        resolve_session=_resolve_active_overlay_session, translate_fn=_translate_item_dict,
        create_task=_create_bg_task, cache_xml=cache_build_xml, rebuild_xml=rebuild_build_from_xml,
        add_item_value=_add_item_value, memory_fn=character_memory_from_build, bg_tasks=_background_tasks,
        in_flight=_translations_in_flight, failures=_translation_failures, key_fn=_translation_key,
        failure_ttl_s=TRANSLATION_FAILURE_TTL_S, timeout_s=TRANSLATION_PENDING_TIMEOUT_S,
        lock=_local_change_lock, english_text_fn=_english_item_text, recent_failure_fn=_recent_translation_failure,
        translate_shared_fn=_translate_item_shared, dps_fn=_overlay_translated_character_dps,
        refresh_card_fn=_refresh_comparison_card, offline_fn=translate_item_offline,
    )


async def _translate_item_shared(raw_text: str) -> JsonDict:
    return await _ov.run_translate_item_shared(raw_text, _ov_ctx())


async def _add_item_value(comparison: JsonDict, english_text: str | None) -> None:
    if not english_text:
        return
    try:
        value = assess_item(await asyncio.to_thread(pob_engine.item_mods, english_text))
    except ITEM_VALUE_ERRORS:
        logger.warning("Could not judge the item for other builds", exc_info=True)
        return
    if value:
        comparison["item_value"] = {**value, "price_check": price_check_enabled()}


def _english_item_text(raw_text: str) -> str | None:
    """The English text of an item when that needs no AI CLI."""
    if is_english_item(raw_text):
        return raw_text
    offline = translate_item_offline(raw_text)
    return str(offline["text"]) if offline.get("ok") else None


async def _overlay_translated_character_dps(
    req: OverlayCompareRequest,
    loaded_build: JsonDict | None,
    build_xml: str,
    raw_text: str,
    stamp: float | None = None,
) -> None:
    await _ov.run_translated_dps(req, loaded_build, build_xml, raw_text, stamp=stamp, ctx=_ov_ctx())


@app.post("/api/overlay/compare-item")
async def overlay_compare_item_endpoint(req: OverlayCompareRequest):
    """Parse a PoE 2 Ctrl+C item, compare against equipped PoB2 gear, and broadcast to the Overlay HUD.

    Without a PoB2 character result the comparison carries ``character_unavailable``
    (``{"code", "message", ...}``, see ``item_compare.CHARACTER_UNAVAILABLE_MESSAGES``).
    """
    return await _compare_item(req, publish=not req.without_build)


def _resolve_price_item_text(raw_text: str) -> str | None:
    text = _english_item_text(raw_text)
    if not text and overlay_hub.latest_comparison_raw == raw_text:
        raw_pob = overlay_hub.latest_comparison_meta.get("pob_text")
        text = raw_pob if isinstance(raw_pob, str) else None
    return text or None


@app.post("/api/overlay/item-price")
async def overlay_item_price_endpoint(req: ItemPriceRequest):
    """Live asking prices of items like the copied one. Runs on a click only, never on Ctrl+C.

    ``price_check`` keeps the rate limits; its result or ``{"error", "message"}`` is passed on.
    """
    if not price_check_enabled():
        return {"error": "price_check_disabled", "message": "The live price check is off. Turn it on in Settings."}
    if not looks_like_item_copy(req.raw_text):
        raise HTTPException(status_code=400, detail=NOT_AN_ITEM_MESSAGE)
    text = _resolve_price_item_text(req.raw_text)
    if not text:
        return {"error": "nothing_to_search", "message": "No mods of this item are worth a price search."}
    item = await asyncio.to_thread(pob_engine.item_mods, text)
    spec = price_spec(item, parse_single_item(text)) if item else None
    if not spec:
        return {"error": "nothing_to_search", "message": "No mods of this item are worth a price search."}
    return await price_check(spec)


# How long a chat answer waits for the AI translation of an item the game text table does not cover
CHAT_TRANSLATION_WAIT_S = 90.0


async def _translate_for_chat(item_text: str) -> JsonDict | None:
    """The AI translation of an item the game text table does not cover, so the answer has PoB2's result.

    After CHAT_TRANSLATION_WAIT_S the translation goes on in the background and the card shows it later.
    """
    if is_english_item(item_text) or _recent_translation_failure(item_text):
        return None
    offline = translate_item_offline(item_text)
    if offline.get("ok") or offline.get("cli_can_help") is False:
        return None
    try:
        return as_dict(await asyncio.wait_for(asyncio.shield(_translate_item_shared(item_text)), CHAT_TRANSLATION_WAIT_S))
    except (TimeoutError, *TRANSLATION_ERRORS) as exc:
        logger.info("Pasted item is not translated yet: %s", exc or type(exc).__name__)
        return None


async def _judge_items_for_chat(item_texts: list[str]) -> list[dict[str, object]]:
    """Cards for items pasted into a chat without a build: only what the item is worth to other builds."""
    texts = item_texts[:MAX_CHAT_COMPARISONS]
    translations = await asyncio.gather(*(_translate_for_chat(text) for text in texts[:MAX_CHAT_TRANSLATIONS]))
    cards: list[dict[str, object]] = []
    for text, translated in itertools.zip_longest(texts, translations):
        try:
            request = OverlayCompareRequest(raw_text=text, without_build=True)
            comparison = as_dict((await _compare_item(request, publish=False, translated=translated))["comparison"])
        except (HTTPException, ValidationError) as exc:
            logger.info("Pasted item was not judged: %s", exc)
            continue
        if comparison.get("item_value"):
            cards.append({"raw_text": text, "comparison": comparison, "other_slots": []})
    return cards


# Every pasted item goes through PoB2 (about 10 ms each). The cap only stops a pasted stash tab;
# the prompt names the items beyond it as not calculated.
MAX_CHAT_COMPARISONS = 20
# An item the game text table cannot translate costs an AI CLI run
MAX_CHAT_TRANSLATIONS = 4


async def _compare_items_for_chat(session_id: str, item_texts: list[str]) -> list[dict[str, object]]:
    """Comparison cards for items pasted into the chat; ``other_slots`` (second ring...) is for the model.

    A single item becomes the "last compared" one, so "I equipped it" works for it. With several
    items that would be a guess, so none is published.
    """
    cards: list[dict[str, object]] = []
    texts = item_texts[:MAX_CHAT_COMPARISONS]
    translations = await asyncio.gather(*(_translate_for_chat(text) for text in texts[:MAX_CHAT_TRANSLATIONS]))
    for text, translated in itertools.zip_longest(texts, translations):
        try:
            first = await _compare_item(
                OverlayCompareRequest(raw_text=text, session_id=session_id),
                publish=len(item_texts) == 1,
                translated=translated,
            )
            comparison = as_dict(first["comparison"])
            if not comparison.get("matched_slot"):
                continue  # a gem, currency...: nothing to swap
            others = [
                (
                    await _compare_item(
                        OverlayCompareRequest(raw_text=text, session_id=session_id, slot_override=str(s["slot"])),
                        publish=False,
                        translated=translated,
                    )
                )["comparison"]
                for s in as_dict_list(comparison.get("available_slots"))
                if s["slot"] != comparison["matched_slot"]
            ]
        except (HTTPException, ValidationError) as exc:
            logger.info("Pasted item was not compared: %s", exc)
            continue
        cards.append({"raw_text": text, "comparison": comparison, "other_slots": others})
    return cards


async def _compare_item(req: OverlayCompareRequest, publish: bool = True, translated: JsonDict | None = None) -> JsonDict:
    return await _ov.run_compare_item(req, publish=publish, translated=translated, ctx=_ov_ctx())


_local_change_lock = asyncio.Lock()


async def _refresh_comparison_card(session_id: str, build: JsonDict, build_xml: str | None, applied: JsonDict | None) -> JsonDict | None:
    return await _ov.run_refresh_card(session_id, build, build_xml, applied, ctx=_ov_ctx())


def _publish_build_updated(session_id: str, build: JsonDict) -> None:
    overlay_hub.publish("build_updated", {"session_id": session_id, "local_changes": as_list(build.get("local_changes"))})


async def _local_changes_replaced(session_id: str, build: JsonDict) -> None:
    try:
        await _refresh_comparison_card(session_id, build, read_build_xml(build), None)
    except CARD_REFRESH_ERRORS:
        logger.debug("Could not refresh the comparison card after a PoB2 refresh", exc_info=True)
    _publish_build_updated(session_id, build)


async def _equip_item_into_session(session_id: str, raw_text: str, slot: str) -> JsonDict:
    return await _ov.run_equip_item(session_id, raw_text, slot, ctx=_ov_ctx())


async def _undo_local_changes(session_id: str) -> JsonDict:
    return await _ov.run_undo_changes(session_id, ctx=_ov_ctx())


@app.post("/api/overlay/equip-item")
async def overlay_equip_item_endpoint(req: OverlayEquipRequest):
    """The player equipped this item in game: put it into the session build (a local change)."""
    try:
        return await _equip_item_into_session(req.session_id, req.raw_text, req.slot)
    except LocalChangeRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@app.post("/api/overlay/undo-local-changes")
async def overlay_undo_local_changes_endpoint(req: OverlayUndoLocalChangesRequest):
    """Discard every local change of the session and restore the build as it was imported."""
    try:
        return await _undo_local_changes(req.session_id)
    except LocalChangeRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


def _last_compared_equip_target(session_id: str, slot: str | None) -> tuple[str, str]:
    return _ov.last_compared_equip_target(session_id, slot, comparison=overlay_hub.latest_comparison, raw=overlay_hub.latest_comparison_raw, meta=overlay_hub.latest_comparison_meta)


@app.post("/api/overlay/equip-last-compared")
async def overlay_equip_last_compared_endpoint(req: OverlayEquipLastComparedRequest):
    """Chat tool: equip the item of the last overlay comparison of this session.

    Always answers 200; a refusal is ``{"ok": false, "error": <code>, "message": <text to relay>}``
    and changes nothing.
    """
    session_id = req.session_id or overlay_hub.latest_comparison_meta.get("session_id") or ""
    try:
        raw, slot = _last_compared_equip_target(session_id, req.slot)
        result = await _equip_item_into_session(session_id, raw, slot)
    except LocalChangeRefused as exc:
        return exc.as_result()
    # The agent needs the outcome, not the whole build
    return {k: v for k, v in result.items() if k not in ("loaded_build", "comparison")}


@app.post("/api/overlay/clear-comparison", dependencies=[Depends(require_auth)])
async def overlay_clear_comparison_endpoint():
    overlay_hub.clear_comparison()
    return {"cleared": True}


@app.post("/api/overlay/config")
async def overlay_config_endpoint(req: OverlayConfigRequest):
    try:
        return overlay_hub.update_config(
            client_txt_path=req.client_txt_path,
            auto_compare_clipboard=req.auto_compare_clipboard,
            auto_hide_outside_poe2=req.auto_hide_outside_poe2,
            opacity=req.opacity,
            click_through=req.click_through,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/overlay/command")
async def overlay_command_endpoint(req: OverlayCommandRequest):
    event = overlay_hub.publish(
        "overlay_command",
        {"command": req.command, "payload": req.payload or {}},
    )
    return {"ok": True, "event": event}


OVERLAY_SETTINGS_PATH = Path(__file__).resolve().parent.parent / "data" / "overlay_settings.json"
# The overlay process this server started last; guards against a double click launching two overlays
# in the second or two before the first one's window exists.
_overlay_proc: subprocess.Popen[bytes] | None = None


def _overlay_drawer_key_label() -> str:
    return _ov.read_drawer_key_label(OVERLAY_SETTINGS_PATH)


def _find_running_overlay_hwnd() -> int:
    return _ov.find_overlay_hwnd()


@app.post("/api/open-trade-link", dependencies=[Depends(require_auth)])
async def open_trade_link_endpoint(req: TradeLinkRequest):
    """Open a trade search in the user's default browser; the app itself may run in another browser's window."""
    if not _ov.is_safe_trade_url(req.url):
        raise HTTPException(status_code=400, detail="Only links to the official trade site can be opened.")
    try:
        opened = await asyncio.to_thread(webbrowser.open, req.url)
    except BROWSER_ERRORS:
        opened = False
    return {"opened": bool(opened)}


def _spawn_overlay_process(cmd: list[str], cwd: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@app.post("/api/overlay/launch", dependencies=[Depends(require_auth)])
async def overlay_launch_endpoint():
    """Launch the native Windows WebView2 In-Game Overlay from the main workspace (idempotent)."""
    if sys.platform != "win32":
        raise HTTPException(status_code=400, detail="Native In-Game Overlay is currently supported on Windows.")
    global _overlay_proc
    key = _overlay_drawer_key_label()
    pob_engine.warm_up()
    already = _ov.existing_overlay_response(_find_running_overlay_hwnd(), _overlay_proc, key)
    if already is not None:
        return already
    backend_dir = Path(__file__).resolve().parent.parent
    overlay_script = backend_dir / "overlay_app.py"
    if not overlay_script.is_file():
        raise HTTPException(status_code=404, detail="overlay_app.py not found.")
    cmd = [_ov.resolve_overlay_executable(backend_dir), str(overlay_script), *_ov.read_overlay_port_args(backend_dir)]
    try:
        proc = _overlay_proc = await asyncio.to_thread(_spawn_overlay_process, cmd, str(backend_dir))
    except OVERLAY_LAUNCH_ERRORS as exc:
        logger.exception("Failed to launch In-Game Overlay")
        raise HTTPException(status_code=500, detail=f"Failed to launch overlay: {exc}") from exc
    return {
        "launched": True,
        "already_running": False,
        "pid": proc.pid,
        "message": f"In-Game Overlay launched! Press {key} to toggle the drawer over PoE 2.",
    }


@app.get("/api/overlay/events")
async def overlay_events_endpoint():
    """Live Server-Sent Events stream for the In-Game Overlay (clipboard compares, Client.txt zone/level, hotkeys)."""
    queue = overlay_hub.subscribe()

    async def event_stream():
        try:
            yield f"data: {json.dumps({'type': 'connected', 'payload': {'client_log': overlay_hub.client_log.state.to_dict(), 'preferences': overlay_hub.preferences}}, ensure_ascii=False)}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            overlay_hub.unsubscribe(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/update/status")
async def update_status_endpoint(force: bool = False):
    cancel_update_on_close()
    return await check_update_status(app.version, force=force)


@app.post("/api/update", dependencies=[Depends(require_auth)])
async def apply_update_endpoint():
    cancel_update_on_close()
    result = await apply_update(app.version)
    raise HTTPException(status_code=410, detail=result["message"])


@app.post("/api/update/restart", dependencies=[Depends(require_auth)])
async def restart_after_update_endpoint():
    cancel_update_on_close()
    result = trigger_restart()
    raise HTTPException(status_code=410, detail=result["message"])


@app.post("/api/update/on-close", dependencies=[Depends(require_auth)])
async def update_on_close_endpoint():
    cancel_update_on_close()
    result = await apply_update(app.version)
    raise HTTPException(status_code=410, detail=result["message"])


# Serve static exported Next.js frontend when running as a single-server desktop app
FRONTEND_OUT_DIR = Path(__file__).resolve().parent.parent.parent / "frontend" / "out"


@app.get("/overlay", include_in_schema=False)
@app.get("/overlay/", include_in_schema=False)
async def serve_overlay_page() -> FileResponse:
    primary = FRONTEND_OUT_DIR / "overlay.html"
    if primary.is_file():
        return FileResponse(str(primary))
    fallback = FRONTEND_OUT_DIR / "overlay" / "index.html"
    if fallback.is_file():
        return FileResponse(str(fallback))
    raise HTTPException(status_code=404, detail="Overlay UI not built yet. Run npm run build in frontend/.")


if FRONTEND_OUT_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_OUT_DIR), html=True), name="frontend")
