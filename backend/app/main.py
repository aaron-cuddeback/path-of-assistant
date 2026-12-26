from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import functools
import itertools
import json
import logging
import re
import subprocess
import sys
import time
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator, ValidationError

from app.agent import active_quota_cooldowns, stream_poe2_chat
from app.app_settings import apply_saved_cli_choices, router as app_settings_router
from app.build_guide import (
    MAX_UPLOAD_BYTES,
    build_level,
    format_guide_context,
    guide_view,
    parse_guide,
    suggest_stage,
)
from app.cache import cache
from app.cli_models import list_cli_models
from app.cli_quota import cli_quota
from app.config import CliProvider, get_settings
from app.item_compare import (
    SLOT_LABELS,
    active_weapon_slot,
    character_unavailable,
    compare_item_against_build,
    items_in_use,
    normalise_slot,
)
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
from app.passive_respec import MAX_POINTS, passive_respec, remember_for_chat
from app.mobalytics_parser import MobalyticsBlockedError, fetch_and_parse_mobalytics_build
from app.overlay_state import overlay_hub
from app.passive_tree import get_passive_tree
from app.pob_engine import installed_pob2_stamp, pob_engine
from app.pob_parser import (
    POB_SLOT_MAP,
    cache_build_xml,
    find_local_pob2_builds,
    import_local_pob2_xml,
    import_pob2_build,
    main_skill_of,
    passives_in_use,
    read_build_xml,
    rebuild_build_from_xml,
    reuse_icons,
)
from app.security.http_guard import (
    cleanup_server_token,
    install_security_middleware,
    require_auth,
    write_server_token,
)
from app.sessions import session_store
from app.squire import (
    has_squire_build,
    is_two_handed_weapon,
    merge_squire_gear,
    merge_squire_skills,
    ordered_squire_items,
    parse_squire_item,
    squire_gear_from_build,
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


async def _client_log_poll_loop() -> None:
    """Background 1.5s read-only tailer for PoE 2 Client.txt (100% ToS-safe)."""
    while True:
        try:
            overlay_hub.poll_client_log()
        except Exception:
            logger.debug("Client.txt poll iteration failed", exc_info=True)
        await asyncio.sleep(1.5)


@asynccontextmanager
async def lifespan(_app: FastAPI):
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
    attached_elements: list[dict] | None = None
    loaded_build: dict | None = None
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
    def _latest_message_has_something_to_answer(self) -> "ChatRequest":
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
    character_memory: dict | None = None
    env_key: str = "general"
    env_title: str = "General"
    loaded_build: dict | None = None


class UpdateSessionRequest(BaseModel):
    title: str | None = None
    character_memory: dict | None = None
    env_key: str | None = None
    env_title: str | None = None
    loaded_build: dict | None = None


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
    skills: list[SquireSkillEntry] = Field(default_factory=list, max_length=5)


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
    payload: dict | None = None


@app.get("/api/health")
async def health():
    from app.ai.mcp_chat import resolve_gemini_api_key

    tree = get_passive_tree()
    return {
        "status": "ok",
        "version": app.version,
        "backend_engine": "gemini-mcp",
        "cli_provider": settings.cli_provider,
        "gemini_configured": bool(resolve_gemini_api_key()),
        "redis_configured": bool(settings.redis_url),
        "passive_tree": {
            "version": tree.version,
            "nodes": len(tree.nodes),
        },
        "models": settings.active_cli_models(),
    }


@app.get("/api/models")
async def list_models_endpoint(cli: CliProvider):
    """Models to choose from for one CLI; empty when it cannot list them."""
    return {"models": await asyncio.to_thread(list_cli_models, cli)}


@app.get("/api/usage")
async def cli_usage_endpoint():
    """AI requests made through this app, and the models waiting for their quota to reset."""
    return {"requests": session_store.cli_request_counts(), "cooldowns": active_quota_cooldowns()}


@app.delete("/api/usage")
async def clear_cli_usage_endpoint():
    session_store.clear_cli_requests()
    return {"cleared": True}


@app.get("/api/usage/quota")
async def cli_quota_endpoint(cli: CliProvider):
    """What the CLI says is left of the account's quota (takes seconds).

    No groups when it cannot say; ``unavailable`` when it normally can but the reading failed.
    """
    groups = await asyncio.to_thread(cli_quota, cli)
    return {"groups": groups or [], "unavailable": groups is None}


class LocalizeGameTextRequest(BaseModel):
    lang: str = "en"
    names: list[str] = Field(default_factory=list)
    stats: list[str] = Field(default_factory=list)


@app.post("/api/i18n/localize")
async def localize_game_text_endpoint(req: LocalizeGameTextRequest):
    """Translate English PoE 2 names (items, skills, classes, passives) and stat lines with the game's own text."""
    from app.item_text_table import (
        load_gem_table,
        load_passive_table,
        load_reverse_table,
        localize_class_name,
        localize_item_name,
    )

    rev = load_reverse_table(req.lang)
    passives = load_passive_table(req.lang)
    gems = load_gem_table(req.lang)
    if not rev or not passives:
        return {"names": {}, "stats": {}}

    names_out: dict[str, str] = {}
    for name in dict.fromkeys(req.names[:400]):
        # Exact official tables first so uniques, bases, gems and passives are never split as rare names.
        localized = (
            localize_class_name(req.lang, name)
            or rev.localize_exact_name(name)
            or (gems.localize_exact_name(name) if gems else None)
            or passives.localize_name(name)
            or localize_item_name(req.lang, name)
            or rev.localize_name(name)
        )
        if localized and localized != name:
            names_out[name] = localized

    stats_out: dict[str, str] = {}
    for stat in dict.fromkeys(req.stats[:600]):
        localized = rev.localize_stat(stat)
        if not localized or localized == stat:
            localized = passives.localize_stat(stat)
        if localized and localized != stat:
            stats_out[stat] = localized

    return {"names": names_out, "stats": stats_out}


class GemDetailsRequest(BaseModel):
    names: list[str] = Field(default_factory=list)
    lang: str = "en"


@app.post("/api/gems/details")
async def gem_details_endpoint(req: GemDetailsRequest):
    """Return PoB2 gem descriptions & effects (with localized names, descriptions, and effects from game data)."""
    from app.item_text_table import load_gem_table
    from app.pob_gems import load_gems

    gems = load_gems()
    if not gems:
        return {"gems": {}}

    by_lower: dict[str, dict[str, Any]] = {}
    for g in gems:
        if g.get("legacy") or g.get("hidden"):
            continue
        gname = (g.get("name") or "").strip()
        if gname and gname.lower() not in by_lower:
            by_lower[gname.lower()] = g

    gtable = load_gem_table(req.lang) if req.lang and req.lang.lower() != "en" else None
    out: dict[str, dict[str, Any]] = {}

    for raw_name in dict.fromkeys(req.names[:120]):
        clean = (raw_name or "").strip()
        if not clean:
            continue
        g = by_lower.get(clean.lower())
        if not g:
            # Strip trailing Roman numeral tier if PoB2 stores base name
            parts = clean.rsplit(" ", 1)
            if len(parts) == 2 and parts[1] in ("I", "II", "III", "IV", "V"):
                g = by_lower.get(parts[0].lower())
        if not g:
            continue
        raw_effects = list(g.get("effects") or [])
        effects = [gtable.localize_stat(e) for e in raw_effects] if gtable else raw_effects
        raw_desc = g.get("description") or ""
        desc = gtable.localize_description(raw_desc) if gtable else raw_desc
        loc_name = gtable.localize_name(clean) if gtable else None
        out[raw_name] = {
            "name": clean,
            "localized_name": loc_name if loc_name and loc_name != clean else None,
            "support": bool(g.get("support")),
            "tags": g.get("tags") or "",
            "weapon": g.get("weapon") or "",
            "description": desc,
            "effects": effects[:10],
        }

    return {"gems": out}


@app.get("/api/passive-tree/layout")
async def passive_tree_layout_endpoint(
    class_name: str = "", ascendancy: str = "", lang: str = "en"
):
    """Return compact x/y coordinates, types, and edges for the interactive PoE 2 Passive Skill Tree canvas."""
    from app.item_text_table import load_passive_table

    tree = get_passive_tree().for_character(class_name, ascendancy)
    ptable = load_passive_table(lang) if lang and lang.lower() != "en" else None
    nodes_out = []
    edges_out = []
    seen_edges: set[tuple[str, str]] = set()
    valid_ids: set[str] = set()

    for nid, n in tree.nodes.items():
        if n.get("isOnlyImage") or n.get("ascendancyName"):
            continue
        x, y = n.get("x"), n.get("y")
        if x is None or y is None:
            continue
        valid_ids.add(nid)
        ntype = (
            "keystone"
            if n.get("isKeystone")
            else (
                "notable"
                if n.get("isNotable")
                else (
                    "jewel"
                    if n.get("isJewelSocket")
                    else ("start" if n.get("classesStart") else "small")
                )
            )
        )
        en_name = n.get("name") or ""
        raw_stats = (n.get("stats") or [])[:4]
        localized_stats = [ptable.localize_stat(st) for st in raw_stats] if ptable else raw_stats
        loc_name = ptable.localize_name(en_name) if ptable else None
        node_entry: dict[str, Any] = {
            "id": nid,
            "x": x,
            "y": y,
            "t": ntype,
            "n": en_name,
            "s": localized_stats,
        }
        if loc_name and loc_name != en_name:
            node_entry["ln"] = loc_name
        nodes_out.append(node_entry)

    for nid in valid_ids:
        for nb in tree.nodes[nid].get("neighbors") or []:
            if nb not in valid_ids:
                continue
            edge = (nid, nb) if nid < nb else (nb, nid)
            if edge not in seen_edges:
                seen_edges.add(edge)
                edges_out.append([edge[0], edge[1]])

    return {
        "version": tree.version,
        "nodes": nodes_out,
        "edges": edges_out,
    }


@app.post("/api/parse-item")
async def parse_item_endpoint(req: ParseItemRequest):
    items = parse_poe2_items(req.raw_text)
    return {"count": len(items), "items": items}


def _session_build_xml(session_id: str) -> str:
    """The PoB2 XML of a session's build; an HTTP error says why there is none."""
    session = session_store.get_session(session_id, include_messages=False, include_build=True)
    if not session:
        raise HTTPException(status_code=404, detail="That session does not exist.")
    loaded_build = session.get("loaded_build")
    if not loaded_build:
        raise HTTPException(status_code=400, detail=character_unavailable("no_build")["message"])
    build_xml = read_build_xml(loaded_build)
    if not build_xml:
        code = "no_pob2_snapshot" if _is_pob2_build(loaded_build) else "not_pob2_build"
        raise HTTPException(status_code=400, detail=character_unavailable(code)["message"])
    return build_xml


async def _audit_items(build_xml: str) -> dict[str, Any]:
    if not pob_engine.available():
        why = getattr(pob_engine, "unavailable_reason", lambda: None)() or {"code": "pob2_not_installed"}
        reason = character_unavailable(why["code"], detail=why.get("error"), retry_in_s=why.get("retry_in_s"))
        raise HTTPException(status_code=503, detail=reason["message"])
    audit = await asyncio.to_thread(pob_engine.audit_items, build_xml)
    if not audit:
        detail = str(getattr(pob_engine, "last_error", "") or "").strip()
        raise HTTPException(status_code=502, detail=detail or "PoB2 could not check the items of this build.")
    return audit


def _ratings_key(build_xml: str) -> str:
    """Ratings depend on the build, on how this app version rates and on what the installed PoB2 calculates."""
    parts = (app.version, installed_pob2_stamp(), build_xml)
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


@app.post("/api/item-ratings")
async def item_ratings_endpoint(req: ItemRatingsRequest):
    """Rate every equipped item of a session's PoB2 build with the user's installed PoB2."""
    build_xml = _session_build_xml(req.session_id)
    key = _ratings_key(build_xml)
    audit = await _audit_items(build_xml)
    rated = await asyncio.to_thread(rate_equipped_items, audit, functools.partial(pob_engine.try_mods, build_xml))
    session_store.save_item_ratings(key, rated)
    return rated


@app.get("/api/item-ratings")
async def saved_item_ratings_endpoint(session_id: str = Query(..., max_length=100)):
    """The ratings already made for this exact build, without starting PoB2; ``items`` is null when there are none."""
    try:
        build_xml = _session_build_xml(session_id)
    except HTTPException as exc:
        if exc.status_code == 400:  # a chat without a PoB2 build simply has no ratings
            return {"items": None}
        raise
    return session_store.get_item_ratings(_ratings_key(build_xml)) or {"items": None}


@app.post("/api/item-upgrade")
async def item_upgrade_endpoint(req: ItemUpgradeRequest):
    """The most helpful mods for one paperdoll slot with a trade search link; null when nothing is clearly better."""
    build_xml = _session_build_xml(req.session_id)
    audit = await _audit_items(build_xml)
    found = await asyncio.to_thread(
        find_upgrades, audit, functools.partial(pob_engine.try_mods, build_xml), req.slot
    )
    if not found:
        return {"upgrade": None}
    upgrade = found[0]
    spec = upgrade.pop("trade_spec")
    # The main link looks for the mods the card shows. PoB2's weighted search ranks every helpful mod, so its
    # results can look nothing like the card, and it needs a login: it is the second link
    by_mods = await build_trade_search_link(spec)
    weighted = await slot_trade_link(
        build_xml, upgrade["pob_slot"], {"max_level": spec["max_level"]}, None, build_trade_search_link
    )
    # A search that lost a filter would show items that do not fit: better no link
    upgrade["trade_url"], upgrade["weighted_trade_url"] = (
        None if link.get("unresolved") else link.get("url") for link in (by_mods, weighted)
    )
    upgrade["weighted_unavailable"] = weighted.get("weighted_unavailable")
    return {"upgrade": upgrade}


@app.post("/api/passive-respec")
async def passive_respec_endpoint(req: PassiveRespecRequest):
    """The best passives found to take next or to swap, measured with the user's installed PoB2.

    Always answers 200 for a known session; without a result it is ``{"ok": false, "error": <code>, "message"}``.
    """
    session = session_store.get_session(req.session_id, include_messages=False, include_build=True)
    if not session:
        raise HTTPException(status_code=404, detail="That session does not exist.")
    loaded_build = session.get("loaded_build")
    build_xml = read_build_xml(loaded_build)
    if not build_xml:
        code = "no_build" if not loaded_build else "no_pob2_snapshot" if _is_pob2_build(loaded_build) else "not_pob2_build"
        return {"ok": False, "error": code, "message": character_unavailable(code)["message"]}
    result = await asyncio.to_thread(
        passive_respec, build_xml, pob_engine,
        goal=req.goal, points=req.points, mode=req.mode, weapon_set=req.weapon_set,
    )
    if result["ok"]:
        # The app compares it with the loaded build, so an outdated result is not taken for a current one
        result["build_id"] = Path(str(loaded_build.get("pob_xml_path") or "")).stem
    if req.from_chat and result["ok"]:
        remember_for_chat(req.session_id, result)
    return result


def _guide_session(session_id: str) -> dict[str, Any]:
    session = session_store.get_session(session_id, include_messages=False, include_build=True)
    if not session:
        raise HTTPException(status_code=404, detail="That session does not exist.")
    return session


@app.get("/api/build-guide")
async def get_build_guide_endpoint(session_id: str = Query(..., max_length=100), variant: int = Query(0, ge=0)):
    """The guide added to this build, with each wanted stat checked against the equipped items."""
    session = _guide_session(session_id)
    guide = session_store.get_guide(session)
    return {"guide": guide_view(guide, session.get("loaded_build"), variant) if guide else None}


@app.post("/api/build-guide")
async def upload_build_guide_endpoint(req: GuideUploadRequest):
    """Add a .build file or a Mobalytics .zip as this build's guide."""
    session = _guide_session(req.session_id)
    try:
        content = base64.b64decode(req.content_base64, validate=True)
        guide = await asyncio.to_thread(parse_guide, req.filename, content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    guide["stage"] = suggest_stage(guide, build_level(session.get("loaded_build")))
    session_store.set_guide(session, guide)
    return {"guide": guide_view(guide, session.get("loaded_build"))}


@app.post("/api/build-guide/stage")
async def set_build_guide_stage_endpoint(req: GuideStageRequest):
    session = _guide_session(req.session_id)
    guide = session_store.get_guide(session)
    if not guide or req.stage >= len(guide["stages"]):
        raise HTTPException(status_code=404, detail="That guide stage does not exist.")
    guide["stage"] = req.stage
    session_store.set_guide(session, guide)
    return {"guide": guide_view(guide, session.get("loaded_build"))}


@app.delete("/api/build-guide")
async def delete_build_guide_endpoint(session_id: str = Query(..., max_length=100)):
    session_store.set_guide(_guide_session(session_id), None)
    return {"guide": None}


def _squire_payload(session: dict[str, Any], stored: dict[str, Any] | None = None) -> dict[str, Any]:
    raw_stored = stored if stored is not None else session_store.get_squire_gear(session)
    loaded_build = session.get("loaded_build")
    merged = merge_squire_gear(loaded_build, raw_stored)
    skills = merge_squire_skills(loaded_build, raw_stored)
    items = ordered_squire_items(merged)
    has_overrides = bool(raw_stored)
    available = bool(has_squire_build(loaded_build) or items or skills or has_overrides)
    return {
        "items": items,
        "skills": skills,
        "has_overrides": has_overrides,
        "available": available,
    }


@app.get("/api/squire")
async def get_squire_endpoint(session_id: str = Query(..., max_length=100)):
    return _squire_payload(_guide_session(session_id))


@app.post("/api/squire/item")
async def set_squire_item_endpoint(req: SquireItemRequest):
    session = _guide_session(req.session_id)
    try:
        resolved_slot, item = parse_squire_item(req.raw_text, req.slot)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    build_gear = squire_gear_from_build(session.get("loaded_build"))
    gear = session_store.get_squire_gear(session)
    gear[resolved_slot] = item
    # Keep 2H weapon and off-hand mutually exclusive on Squire.
    if resolved_slot == "mainHand" and is_two_handed_weapon(item):
        if "offHand" in build_gear:
            gear["offHand"] = None
        else:
            gear.pop("offHand", None)
    elif resolved_slot == "offHand":
        current_main = merge_squire_gear(session.get("loaded_build"), gear).get("mainHand")
        if is_two_handed_weapon(current_main):
            if "mainHand" in build_gear:
                gear["mainHand"] = None
            else:
                gear.pop("mainHand", None)
    session_store.set_squire_gear(session, gear)
    return {**_squire_payload(session, gear), "slot": resolved_slot, "item": item}


@app.post("/api/squire/skills")
async def set_squire_skills_endpoint(req: SquireSkillsRequest):
    session = _guide_session(req.session_id)
    gear = session_store.get_squire_gear(session)
    loaded_build = session.get("loaded_build")
    accepted = [*squire_skills_from_build(loaded_build), *merge_squire_skills(loaded_build, gear)]
    try:
        validated = validate_squire_skills([s.model_dump() for s in req.skills], accepted)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    gear["_skills"] = validated
    session_store.set_squire_gear(session, gear)
    return _squire_payload(session, gear)


@app.post("/api/squire/reset")
async def reset_squire_endpoint(req: SquireResetRequest):
    session = _guide_session(req.session_id)
    session_store.set_squire_gear(session, None)
    return _squire_payload(session, {})


@app.delete("/api/squire/item")
async def delete_squire_item_endpoint(
    session_id: str = Query(..., max_length=100),
    slot: str | None = Query(None, max_length=32),
):
    session = _guide_session(session_id)
    build_gear = squire_gear_from_build(session.get("loaded_build"))
    gear = session_store.get_squire_gear(session)
    if slot:
        target = slot.strip()
        if target in build_gear:
            gear[target] = None
        else:
            gear.pop(target, None)
    else:
        saved_skills = gear.get("_skills") if "_skills" in gear else None
        has_saved_skills = "_skills" in gear
        gear = {s: None for s in build_gear}
        if has_saved_skills:
            gear["_skills"] = saved_skills
    session_store.set_squire_gear(session, gear)
    return _squire_payload(session, gear)


@app.get("/api/sessions")
async def list_sessions_endpoint():
    cancel_update_on_close()
    return {"sessions": session_store.list_sessions()}


@app.post("/api/sessions")
async def create_session_endpoint(req: CreateSessionRequest):
    return session_store.create_session(
        title=req.title,
        character_memory=req.character_memory,
        env_key=req.env_key,
        env_title=req.env_title,
        loaded_build=req.loaded_build,
    )


@app.get("/api/sessions/{session_id}")
async def get_session_endpoint(session_id: str):
    session = session_store.get_session(session_id, include_messages=True, include_build=True)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


@app.patch("/api/sessions/{session_id}")
async def update_session_endpoint(session_id: str, req: UpdateSessionRequest):
    session = session_store.update_session(
        session_id,
        title=req.title,
        character_memory=req.character_memory,
        env_key=req.env_key,
        env_title=req.env_title,
        loaded_build=req.loaded_build,
    )
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


@app.delete("/api/sessions/{session_id}")
async def delete_session_endpoint(session_id: str):
    deleted = session_store.delete_session(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"deleted": True}


@app.get("/api/pob/local-builds")
async def list_local_pob_builds_endpoint():
    return {"builds": find_local_pob2_builds()}


def _character_memory_from_build(build: dict) -> dict:
    """Character memory derived from a PoB2 build (used by import, Refresh PoB2 and local equips)."""
    v0 = build["variants"][0] if build.get("variants") else {}
    passives = v0.get("passives") or {}
    return {
        "class_name": build.get("class_name") or "",
        "ascendancy": build.get("ascendancy") or "",
        "level_or_stage": f"Lv {build['level']}" if build.get("level") else "",
        "main_skills": [s["name"] for s in (v0.get("skills") or [])[:6]],
        "equipped_items": [
            {
                "name": it["name"],
                "base_type": it.get("item_class") or "",
                "rarity": it.get("rarity") or "",
                "mods": (it.get("modifiers") or [])[:6],
            }
            for it in items_in_use(v0)
        ],
        "passive_nodes": (
            [k["name"] for k in passives_in_use(passives, "keystones")]
            + [n["name"] for n in passives_in_use(passives, "notables")[:20]]
        ),
        "notes": build.get("guide_notes") or "",
    }


def _notes_after_sync(notes: str, old_build: dict | None, new_build: dict) -> str:
    """Build Memory notes after Refresh PoB2: notes the player wrote stay, a copy of PoB2's own notes follows PoB2."""
    notes = notes or ""
    copied = str((old_build or {}).get("guide_notes") or "")
    if notes.strip() and notes.strip() != copied.strip():
        return notes
    return new_build.get("guide_notes") or ""


def _keep_known_icons(build: dict, session_id: str | None) -> None:
    """Pictures the wiki did not deliver come from the open chat, else from the newest chat on this build."""
    newest = next((s["id"] for s in session_store.list_sessions() if s["env_key"] == build["url"]), None)
    for known_id in (session_id, newest):
        known = session_store.get_session(known_id, include_messages=False, include_build=True) if known_id else None
        if known and known.get("loaded_build"):
            reuse_icons(build, known["loaded_build"])


def _session_for_synced_build(session_id: str | None, build: dict) -> dict | None:
    """The session a local PoB2 sync updates in place, or None when the build needs a new one.

    The open session is used when it holds this build or character, or is an empty general chat.
    Otherwise the newest session already on this build is reopened, unless that would drop items
    marked as equipped there: the user was only asked about the open session.
    """
    if not session_id:
        return None
    env_key = build["url"]
    current = session_store.get_session(session_id, include_messages=True, include_build=True)
    if current:
        character = build.get("pob_character")
        if (
            current["env_key"] == env_key
            or (character and (current.get("loaded_build") or {}).get("pob_character") == character)
            or (current["env_key"] == "general" and not current.get("messages"))
        ):
            return current
    other = next((s for s in session_store.list_sessions() if s["env_key"] == env_key), None)
    if other and not _session_local_changes(other["id"]):
        return other
    return None


_AUTOMATIC_TITLE = re.compile(r"(.+) — (Character|New Chat|Chat 1)")
_BUILD_LEVEL = re.compile(r" \(Lv \d+\)$")


def _synced_title(title: str, old_env_title: str, env_title: str) -> str:
    """The session title after a sync: an automatic one follows the build, the user's own is kept."""
    match = _AUTOMATIC_TITLE.fullmatch(title)
    if not match or _BUILD_LEVEL.sub("", match[1]) != _BUILD_LEVEL.sub("", old_env_title):
        return title
    return f"{env_title} — {match[2]}"


@app.post("/api/pob/sync-local")
async def sync_local_pob_endpoint(req: SyncLocalPoBRequest):
    try:
        open_session = (
            session_store.get_session(req.session_id, include_messages=False, include_build=True)
            if req.session_id
            else None
        )
        build = await import_local_pob2_xml(
            file_path=req.file_path, prefer_skill=main_skill_of((open_session or {}).get("loaded_build"))
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to read PoB2 file: {exc}")

    _keep_known_icons(build, req.session_id)
    mem = _character_memory_from_build(build)

    env_key = build["url"]
    env_title = build["title"]

    # Update a session IN PLACE (preserving chat history!) only if it belongs to this build;
    # a different character gets a new session below.
    updated_session = None
    replaced_local_changes = 0
    existing = _session_for_synced_build(req.session_id, build)
    if existing:
        # A session found by its build key was read from the list, which leaves the build out
        old = session_store.get_session(existing["id"], include_messages=False, include_build=True) or {}
        merged_mem = {
            **existing["character_memory"],
            **mem,
            "notes": _notes_after_sync(existing["character_memory"].get("notes"), old.get("loaded_build"), build),
        }
        # The build saved in PoB2 replaces items equipped from the overlay: the fresh import
        # carries no ``local_changes``, so storing it clears them.
        replaced_local_changes = len(_session_local_changes(existing["id"]))
        updated_session = session_store.update_session(
            existing["id"],
            title=_synced_title(existing["title"], existing["env_title"], env_title),
            character_memory=merged_mem,
            env_key=env_key,
            env_title=env_title,
            loaded_build=build,
        )
        if updated_session is not None and existing["env_key"] != env_key:
            # Guides are stored per build key: bring this session's along unless the new key has one
            guide = session_store.get_guide(existing)
            if guide and not session_store.get_guide(updated_session):
                session_store.set_guide(updated_session, guide)
        if updated_session is not None and replaced_local_changes:
            await _local_changes_replaced(existing["id"], build)

    if updated_session is None:
        replaced_local_changes = 0
        updated_session = session_store.create_session(
            title=f"{env_title} — Character",
            character_memory=mem,
            env_key=env_key,
            env_title=env_title,
            loaded_build=build,
        )

    return {**build, "session": updated_session, "replaced_local_changes": replaced_local_changes}


@app.post("/api/pob/import")
async def import_pob_endpoint(req: ImportPoBRequest):
    try:
        build = await import_pob2_build(req.code_or_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("PoB2 import failed")
        raise HTTPException(status_code=502, detail="Could not read the PoB2 code or link.")

    _keep_known_icons(build, req.session_id)
    mem = _character_memory_from_build(build)

    env_key = build["url"]
    env_title = build["title"]
    created_session = session_store.create_session(
        title=f"{env_title} — Character",
        character_memory=mem,
        env_key=env_key,
        env_title=env_title,
        loaded_build=build,
    )
    return {**build, "session": created_session}


@app.post("/api/mobalytics/parse")
async def parse_mobalytics_endpoint(req: ParseMobalyticsRequest):
    try:
        build = await fetch_and_parse_mobalytics_build(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except MobalyticsBlockedError as exc:  # word for word: the UI translates this message
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not read the Mobalytics page: {exc}")

    # Create or attach an isolated Environment for this Mobalytics build URL!
    env_key = build["url"]
    env_title = build["title"]
    created_session = None

    if req.session_id:
        existing = session_store.get_session(req.session_id, include_messages=True, include_build=False)
        # If current session is empty & general, bind it to this build environment;
        # otherwise create a brand-new isolated session under this build's environment so builds NEVER mix!
        if existing and existing["env_key"] == "general" and len(existing.get("messages") or []) == 0:
            created_session = session_store.update_session(
                req.session_id,
                title=f"{env_title} — Chat 1",
                env_key=env_key,
                env_title=env_title,
                loaded_build=build,
            )
        else:
            created_session = session_store.create_session(
                title=f"{env_title} — New Chat",
                env_key=env_key,
                env_title=env_title,
                loaded_build=build,
            )
    else:
        created_session = session_store.create_session(
            title=f"{env_title} — Chat 1",
            env_key=env_key,
            env_title=env_title,
            loaded_build=build,
        )

    return {**build, "session": created_session}


def _overlay_build_from_session(build: dict, stored: dict) -> dict:
    """The session's own build when the client sent the overlay's reduced copy of it.

    The overlay HUD works from ``/api/overlay/state``, which has no node ids, tags or jewels. Its only
    variant is the session's first one, so the model gets that and knows as much as in the main chat.
    """
    variants = build.get("variants")
    if not isinstance(variants, list) or len(variants) != 1 or not isinstance(variants[0], dict):
        return build
    stored_tree = ((stored.get("variants") or [{}])[0] or {}).get("passives") or {}
    if (variants[0].get("passives") or {}).get("selected_ids") or not stored_tree.get("selected_ids"):
        return build
    return {**stored, "variants": [stored["variants"][0]]}


def _chat_build_with_snapshot(loaded_build: dict | None, session: dict | None) -> dict | None:
    """The build the client sent for a chat turn, plus where the session keeps its PoB2 XML snapshot.

    The web UI sends the active variant without ``pob_xml_path``. With it the prompt can read runes
    and gem levels for a build stored before the import kept them. The path is taken from the
    session, never from the client, and only when both are the same build.
    """
    if not loaded_build:
        return loaded_build
    stored = (session or {}).get("loaded_build") or {}
    build = {k: v for k, v in loaded_build.items() if k not in ("pob_xml_path", "pob_skill_details")}
    if stored and stored.get("url") == loaded_build.get("url"):
        build = _overlay_build_from_session(build, stored)
    if stored.get("pob_xml_path") and stored.get("url") == loaded_build.get("url"):
        build["pob_xml_path"] = stored["pob_xml_path"]
        # Which skill the DPS is for comes with the snapshot, not from what the tab had open
        for key in ("main_skill", "auto_main_skill"):
            build.pop(key, None)
            if stored.get(key):
                build[key] = stored[key]
        if stored.get("local_item_names"):
            build.setdefault("local_item_names", stored["local_item_names"])
    return build


@functools.lru_cache(maxsize=16)
def _skill_details(xml_path: str) -> list[dict]:
    """PoB2's numbers and gem texts for every skill of a snapshot (snapshots never change)."""
    details = pob_engine.skill_details(Path(xml_path).read_text(encoding="utf-8", errors="replace"))
    if not details:
        raise LookupError("PoB2 gave no skill details")  # not cached: the engine may only be paused
    return details


async def _with_skill_details(build: dict | None) -> dict | None:
    """``build`` with what PoB2 calculates for each of its skills, when PoB2 can."""
    if not build or not build.get("pob_xml_path"):
        return build
    try:
        details = await asyncio.to_thread(_skill_details, str(build["pob_xml_path"]))
    except Exception as exc:  # noqa: BLE001 - the chat also works without these numbers
        logger.info("No PoB2 skill details for the chat: %s", exc)
        return build
    return {**build, "pob_skill_details": details}


@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest, request: Request):
    history = [m.model_dump() for m in req.messages]
    # An unknown session would be answered without the reply ever being saved.
    session = (
        session_store.get_session(req.session_id, include_messages=False, include_build=True)
        if req.session_id
        else None
    )
    if req.session_id and not session:
        raise HTTPException(status_code=404, detail="Session not found")
    chat_build = await _with_skill_details(_chat_build_with_snapshot(req.loaded_build, session))
    # Where the agent's `equip-compared` tool reaches this server: the port it is bound to
    # (never the Host header, which the caller controls).
    server_port = (request.scope.get("server") or (None, None))[1]
    api_base_url = f"http://127.0.0.1:{server_port}" if server_port else None

    # Only the build this session holds can be calculated and changed
    compare_items = (
        functools.partial(_compare_items_for_chat, req.session_id)
        if session and session.get("loaded_build")
        else _judge_items_for_chat
    )

    raw_squire = session_store.get_squire_gear(session) if session else None
    # The page sends its build without the Squire's items: use the one the Squire panel shows
    squire_build = (session or {}).get("loaded_build") or chat_build
    squire_gear = merge_squire_gear(squire_build, raw_squire)
    squire_skills = merge_squire_skills(squire_build, raw_squire)
    # The page sends the open variant but not its level
    guide_build = {"level": (squire_build or {}).get("level"), **(chat_build or squire_build or {})}
    guide_block = format_guide_context(session_store.get_guide(session), guide_build) if session else ""

    async def events():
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
_turn_tasks: dict[str, asyncio.Task] = {}


@app.post("/api/chat/stop/{turn_id}")
async def stop_chat_turn_endpoint(turn_id: str):
    """End one turn and its CLI. By turn, not session: the overlay and the web UI can share a chat."""
    task = _turn_tasks.get(turn_id)
    return {"stopped": task is not None and task.cancel()}


async def _run_in_background(events, session_id: str, turn_id: str | None = None):
    """Relay ``events`` from a task that finishes even when the reader stops early."""
    queue: asyncio.Queue = asyncio.Queue()
    lock = _session_turn_locks.setdefault(session_id, asyncio.Lock())

    async def run() -> None:
        try:
            if lock.locked():
                queue.put_nowait({"type": "status", "tool": "chat", "label": "Finishing the previous answer first..."})
            async with lock:
                async for event in events:
                    queue.put_nowait(event)
        except Exception:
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


def _resolve_active_overlay_session(session_id: str | None = None) -> dict | None:
    """Resolve the requested session or fall back to the most recently updated build session."""
    if session_id:
        found = session_store.get_session(session_id, include_messages=False, include_build=True)
        if found:
            return found

    sessions = session_store.list_sessions()
    # Prefer the newest session that has a loaded PoB2/Mobalytics build
    for s in sessions:
        if s.get("has_build"):
            detail = session_store.get_session(s["id"], include_messages=False, include_build=True)
            if detail:
                return detail
    if sessions:
        return session_store.get_session(sessions[0]["id"], include_messages=False, include_build=True)
    return None


@app.get("/api/overlay/state")
async def overlay_state_endpoint(session_id: str | None = Query(default=None)):
    """Return a lightweight HUD snapshot (active build stats, equipped gear, Client.txt status, last compare)."""
    client_log_state = overlay_hub.poll_client_log()
    active_session = _resolve_active_overlay_session(session_id)

    build_summary = None
    if active_session and active_session.get("loaded_build"):
        lb = active_session["loaded_build"]
        v0 = (lb.get("variants") or [{}])[0] if lb.get("variants") else {}
        passives = v0.get("passives") or {}
        build_summary = {
            "title": lb.get("title") or active_session.get("env_title") or "Loaded Build",
            "url": lb.get("url") or "",
            "class_name": lb.get("class_name") or active_session.get("character_memory", {}).get("class_name") or "",
            "ascendancy": lb.get("ascendancy") or active_session.get("character_memory", {}).get("ascendancy") or "",
            "level": lb.get("level"),
            "pob_stats": lb.get("pob_stats") or {},
            "pob_config": lb.get("pob_config") or {},
            "guide_notes": lb.get("guide_notes") or "",
            "items": v0.get("items") or [],
            "swap_items": v0.get("swap_items") or [],
            "skills": v0.get("skills") or [],
            "keystones": passives_in_use(passives, "keystones"),
            "notables": passives_in_use(passives, "notables")[:16],
            # Items equipped from the overlay since the last PoB2 import (see /api/overlay/equip-item)
            "local_changes": list(lb.get("local_changes") or []),
        }

    return {
        "sessions": session_store.list_sessions(),
        "active_session": (
            {
                "id": active_session["id"],
                "title": active_session["title"],
                "env_key": active_session["env_key"],
                "env_title": active_session["env_title"],
                "character_memory": active_session["character_memory"],
            }
            if active_session
            else None
        ),
        "build": build_summary,
        "client_log": client_log_state,
        "preferences": dict(overlay_hub.preferences),
        "latest_comparison": overlay_hub.latest_comparison,
        "latest_comparison_raw": overlay_hub.latest_comparison_raw,
        "latest_comparison_at": overlay_hub.latest_comparison_at,
        "overlay_running": bool(_find_running_overlay_hwnd()),
        "drawer_key": _overlay_drawer_key_label(),
    }


_background_tasks: set[asyncio.Task] = set()

# One AI CLI translation per item text at a time: copying the same item again or toggling the
# ring slot joins the running translation instead of starting another CLI process.
_translations_in_flight: dict[str, asyncio.Future] = {}
# A failed translation is remembered briefly so the same item does not start the CLI over and over.
TRANSLATION_FAILURE_TTL_S = 120.0
_translation_failures: dict[str, tuple[float, str]] = {}
# Longest the card waits for a background translation: the CLI limit for the configured CLI
# and once more for the fallback CLI, plus a little slack.
TRANSLATION_PENDING_TIMEOUT_S = TRANSLATE_TIMEOUT_S * 2 + 15


def _translation_key(raw_text: str) -> str:
    return hashlib.sha1(raw_text.strip().encode("utf-8")).hexdigest()


def _recent_translation_failure(raw_text: str) -> str | None:
    """The error of a translation of this exact item that failed in the last couple of minutes."""
    hit = _translation_failures.get(_translation_key(raw_text))
    if not hit:
        return None
    if hit[0] <= time.monotonic():
        _translation_failures.pop(_translation_key(raw_text), None)
        return None
    return hit[1]


async def _translate_item_shared(raw_text: str) -> dict[str, Any]:
    """``translate_item_to_english`` with in-flight de-duplication and a short failure cache."""
    failed = _recent_translation_failure(raw_text)
    if failed:
        return {"ok": False, "error": failed}
    key = _translation_key(raw_text)
    task = _translations_in_flight.get(key)
    if task is None or task.done():
        task = asyncio.ensure_future(translate_item_to_english(raw_text))
        _translations_in_flight[key] = task

        def _forget(done: asyncio.Future, key: str = key) -> None:
            if _translations_in_flight.get(key) is done:
                _translations_in_flight.pop(key, None)
            if not done.cancelled():
                done.exception()  # mark as retrieved; every waiter gets it through shield()

        task.add_done_callback(_forget)
    try:
        result = await asyncio.wait_for(asyncio.shield(task), timeout=TRANSLATION_PENDING_TIMEOUT_S)
    except asyncio.TimeoutError:
        result = {"ok": False, "error": f"The AI CLI did not finish within {int(TRANSLATION_PENDING_TIMEOUT_S)} s."}
    except Exception as exc:  # never leave the card stuck on "translating"
        logger.warning("Item translation failed: %s", exc)
        result = {"ok": False, "error": "The translation crashed; see the backend log."}
    if not result.get("ok"):
        now = time.monotonic()
        for old in [k for k, (until, _e) in _translation_failures.items() if until <= now]:
            _translation_failures.pop(old, None)
        _translation_failures[key] = (now + TRANSLATION_FAILURE_TTL_S, str(result.get("error") or "unknown error"))
    return result


def _is_pob2_build(loaded_build: dict) -> bool:
    """True for a build imported from PoB2 (share code, pobb.in or local save), False for e.g. Mobalytics."""
    if any(key in loaded_build for key in ("pob_stats", "pob_config", "pob_xml_path", "local_file")):
        return True
    return str(loaded_build.get("url") or "").startswith("pob2")


def _engine_failure_reason() -> dict[str, Any]:
    """Why ``pob_engine.compare_item`` just returned nothing, for the note on the card."""
    paused_for = getattr(pob_engine, "paused_for_s", lambda: 0.0)()
    detail = str(getattr(pob_engine, "last_error", "") or "")
    if paused_for > 0:
        return character_unavailable("engine_paused", detail=detail, retry_in_s=paused_for)
    kind = getattr(pob_engine, "last_error_kind", "")
    if kind == "not_installed":
        return character_unavailable("pob2_not_installed")
    if kind == "build":
        return character_unavailable("pob2_build_unreadable", detail=detail)
    return character_unavailable("pob2_item_unreadable", detail=detail)


def _translation_info(result: dict[str, Any]) -> dict[str, Any]:
    """Where the English text PoB2 read came from, for the card: the game's own table or the AI CLI."""
    source = "game_data" if result.get("source") == "game data" else "ai_cli"
    info: dict[str, Any] = {"source": source, "cached": bool(result.get("cached"))}
    if result.get("note"):
        info["note"] = str(result["note"])
    return info


def _annotate_comparison(
    comparison: dict[str, Any], reason: dict[str, Any] | None, translation: dict[str, Any] | None
) -> None:
    """Say on the comparison why there is no PoB2 character result, and how the item was translated."""
    character = comparison.get("deltas", {}).get("character")
    if translation:
        comparison["translation"] = translation
        if character:
            character["translated"] = True
    if not character and reason and "character_unavailable" not in comparison:
        comparison["character_unavailable"] = reason


async def _add_item_value(comparison: dict[str, Any], english_text: str | None) -> None:
    """Add ``item_value``: the item's mod tiers and whether it suits some other build."""
    if not english_text:
        return
    try:
        value = assess_item(await asyncio.to_thread(pob_engine.item_mods, english_text))
    except Exception:  # noqa: BLE001 - an extra on the card; the comparison itself is done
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
    loaded_build: dict | None,
    build_xml: str,
    raw_text: str,
    stamp: float | None = None,
) -> None:
    """Translate a non-English item, let PoB2 equip it, and update the overlay card."""
    reason: dict[str, Any] | None = None
    translation: dict[str, Any] | None = None
    pob_calc = None
    try:
        translated = await _translate_item_shared(raw_text)
        if translated.get("ok"):
            translation = _translation_info(translated)
            pob_calc = await asyncio.to_thread(pob_engine.compare_item, build_xml, translated["text"])
            if not pob_calc:
                reason = _engine_failure_reason()
        else:
            reason = character_unavailable("translation_failed", detail=str(translated.get("error") or ""))
    except Exception as exc:  # never leave the card stuck on "translating"
        logger.warning("Translated character DPS failed: %s", exc)
        reason = character_unavailable("translation_failed")

    if overlay_hub.latest_comparison_raw != raw_text:
        return  # the player has copied another item since
    if stamp is not None and overlay_hub.latest_comparison_at != stamp:
        return  # the same item was compared again (e.g. other ring slot): that card has its own update
    try:
        comparison = compare_item_against_build(
            raw_text,
            loaded_build=loaded_build,
            slot_override=req.slot_override,
            pob_calc=pob_calc,
        )
    except ValueError:
        return
    _annotate_comparison(comparison, reason, translation)
    await _add_item_value(comparison, translated["text"] if translation else None)
    if overlay_hub.latest_comparison_raw != raw_text:
        return
    comparison["session_id"] = overlay_hub.latest_comparison_meta.get("session_id")
    overlay_hub.record_comparison(
        raw_text,
        comparison,
        source=req.source,
        update=True,
        meta={"pob_text": translated["text"]} if pob_calc else None,
    )


@app.post("/api/overlay/compare-item")
async def overlay_compare_item_endpoint(req: OverlayCompareRequest):
    """Parse a PoE 2 Ctrl+C item, compare against equipped PoB2 gear, and broadcast to the Overlay HUD.

    Without a PoB2 character result the comparison carries ``character_unavailable``
    (``{"code", "message", ...}``, see ``item_compare.CHARACTER_UNAVAILABLE_MESSAGES``).
    """
    return await _compare_item(req, publish=not req.without_build)


@app.post("/api/overlay/item-price")
async def overlay_item_price_endpoint(req: ItemPriceRequest):
    """Live asking prices of items like the copied one. Runs on a click only, never on Ctrl+C.

    ``price_check`` keeps the rate limits; its result or ``{"error", "message"}`` is passed on.
    """
    if not price_check_enabled():
        return {"error": "price_check_disabled", "message": "The live price check is off. Turn it on in Settings."}
    if not looks_like_item_copy(req.raw_text):
        raise HTTPException(status_code=400, detail=NOT_AN_ITEM_MESSAGE)
    text = _english_item_text(req.raw_text)
    if not text and overlay_hub.latest_comparison_raw == req.raw_text:
        text = overlay_hub.latest_comparison_meta.get("pob_text")
    item = await asyncio.to_thread(pob_engine.item_mods, text) if text else None
    spec = price_spec(item, parse_single_item(text)) if item else None
    if not spec:
        return {"error": "nothing_to_search", "message": "No mods of this item are worth a price search."}
    return await price_check(spec)


# How long a chat answer waits for the AI translation of an item the game text table does not cover
CHAT_TRANSLATION_WAIT_S = 90.0


async def _translate_for_chat(item_text: str) -> dict[str, Any] | None:
    """The AI translation of an item the game text table does not cover, so the answer has PoB2's result.

    After CHAT_TRANSLATION_WAIT_S the translation goes on in the background and the card shows it later.
    """
    if is_english_item(item_text) or _recent_translation_failure(item_text):
        return None
    offline = translate_item_offline(item_text)
    if offline.get("ok") or offline.get("cli_can_help") is False:
        return None
    try:
        return await asyncio.wait_for(asyncio.shield(_translate_item_shared(item_text)), CHAT_TRANSLATION_WAIT_S)
    except Exception as exc:  # noqa: BLE001 - the comparison itself reports what is missing
        logger.info("Pasted item is not translated yet: %s", exc or type(exc).__name__)
        return None


async def _judge_items_for_chat(item_texts: list[str]) -> list[dict]:
    """Cards for items pasted into a chat without a build: only what the item is worth to other builds."""
    texts = item_texts[:MAX_CHAT_COMPARISONS]
    translations = await asyncio.gather(*(_translate_for_chat(text) for text in texts[:MAX_CHAT_TRANSLATIONS]))
    cards = []
    for text, translated in itertools.zip_longest(texts, translations):
        try:
            request = OverlayCompareRequest(raw_text=text, without_build=True)
            comparison = (await _compare_item(request, publish=False, translated=translated))["comparison"]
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


async def _compare_items_for_chat(session_id: str, item_texts: list[str]) -> list[dict]:
    """Comparison cards for items pasted into the chat; ``other_slots`` (second ring...) is for the model.

    A single item becomes the "last compared" one, so "I equipped it" works for it. With several
    items that would be a guess, so none is published.
    """
    cards = []
    texts = item_texts[:MAX_CHAT_COMPARISONS]
    translations = await asyncio.gather(*(_translate_for_chat(text) for text in texts[:MAX_CHAT_TRANSLATIONS]))
    for text, translated in itertools.zip_longest(texts, translations):
        try:
            first = await _compare_item(
                OverlayCompareRequest(raw_text=text, session_id=session_id),
                publish=len(item_texts) == 1,
                translated=translated,
            )
            comparison = first["comparison"]
            if not comparison.get("matched_slot"):
                continue  # a gem, currency...: nothing to swap
            others = [
                (
                    await _compare_item(
                        OverlayCompareRequest(raw_text=text, session_id=session_id, slot_override=s["slot"]),
                        publish=False,
                        translated=translated,
                    )
                )["comparison"]
                for s in comparison.get("available_slots") or []
                if s["slot"] != comparison["matched_slot"]
            ]
        except (HTTPException, ValidationError) as exc:
            logger.info("Pasted item was not compared: %s", exc)
            continue
        cards.append({"raw_text": text, "comparison": comparison, "other_slots": others})
    return cards


async def _compare_item(
    req: OverlayCompareRequest, publish: bool = True, translated: dict[str, Any] | None = None
) -> dict:
    """Compare an item with the session's build.

    ``publish`` shows it on the overlay as the last compared item. ``translated`` is the item's
    translation when the caller already has it.
    """
    # Free text, a URL or JSON is refused here, before any translation or PoB2 call
    if not looks_like_item_copy(req.raw_text):
        raise HTTPException(status_code=400, detail=NOT_AN_ITEM_MESSAGE)
    # Any spelling equip accepts ('Ring 2', 'Right Ring', 'rightRing') is the same slot here
    req.slot_override = normalise_slot(req.slot_override) or req.slot_override
    if req.session_id and not session_store.get_session(req.session_id, include_messages=False, include_build=False):
        # Never compare against some other session's build without saying so
        raise HTTPException(status_code=404, detail="That session does not exist.")
    active_session = None if req.without_build else _resolve_active_overlay_session(req.session_id)
    loaded_build = active_session.get("loaded_build") if active_session else None
    # Exact character stats from the user's own PoB2 install; ``reason`` says why there are none
    pob_calc = None
    build_xml = None
    reason: dict[str, Any] | None = None
    translation: dict[str, Any] | None = None
    pending = False
    if not loaded_build:
        reason = character_unavailable("no_build")
    elif not pob_engine.available():
        why = getattr(pob_engine, "unavailable_reason", lambda: None)() or {"code": "pob2_not_installed"}
        reason = character_unavailable(why["code"], detail=why.get("error"), retry_in_s=why.get("retry_in_s"))
    else:
        build_xml = read_build_xml(loaded_build)
        if not build_xml:
            reason = character_unavailable("no_pob2_snapshot" if _is_pob2_build(loaded_build) else "not_pob2_build")
    pob_text = None
    if build_xml:
        if is_english_item(req.raw_text):
            pob_text = req.raw_text
        else:
            # Non-English copy: the game's own text table translates it instantly when it can
            offline = translated if (translated or {}).get("ok") else translate_item_offline(req.raw_text)
            if offline.get("ok"):
                pob_text = offline["text"]
                translation = _translation_info(offline)
            else:
                logger.info(
                    "Game text table could not translate the item (%s): %s",
                    offline.get("error"), offline.get("unknown"),
                )
                recent_failure = _recent_translation_failure(req.raw_text)
                if offline.get("cli_can_help") is False:
                    # e.g. the table names the base exactly and it does not give the damage shown:
                    # the AI CLI would fail the same check, so it is not started.
                    reason = character_unavailable("translation_failed", detail=str(offline.get("error") or ""))
                elif recent_failure:
                    reason = character_unavailable("translation_failed", detail=recent_failure)
                else:
                    pending = True
    if pob_text:
        pob_calc = await asyncio.to_thread(pob_engine.compare_item, build_xml, pob_text)
        if not pob_calc:
            reason = _engine_failure_reason()
    try:
        comparison = compare_item_against_build(
            req.raw_text,
            loaded_build=loaded_build,
            slot_override=req.slot_override,
            pob_calc=pob_calc,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    _annotate_comparison(comparison, reason, translation)
    known_english = translated["text"] if (translated or {}).get("ok") else None
    await _add_item_value(comparison, pob_text or known_english or _english_item_text(req.raw_text))
    # Which session's build this was compared against: "Equipped" goes into that same build
    comparison["session_id"] = active_session["id"] if active_session else None
    if pending and not publish:
        # The AI translation only reports to the published comparison
        comparison["character_unavailable"] = character_unavailable("translation_failed")
        pending = False
    if pending:
        # Lines the game text table does not know: show the instant result now, let the AI CLI
        # translate in the background and update the same card with PoB2's character DPS.
        comparison["character_pending"] = True
        comparison["character_pending_timeout_s"] = int(TRANSLATION_PENDING_TIMEOUT_S)

    if publish:
        overlay_hub.record_comparison(
            req.raw_text,
            comparison,
            source=req.source,
            meta={
                "session_id": active_session["id"] if active_session else None,
                # The English text PoB2 read: an equip reuses it instead of translating again
                "pob_text": pob_text if pob_calc else None,
                "slot_fixed": bool(req.slot_override) and comparison.get("matched_slot") == req.slot_override,
            },
        )
    if pending:
        task = asyncio.create_task(
            _overlay_translated_character_dps(
                req, loaded_build, build_xml, req.raw_text, overlay_hub.latest_comparison_at
            )
        )
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
    return {
        "session_id": active_session["id"] if active_session else None,
        "comparison": comparison,
    }


# ---------------------------------------------------------------------------------------------
# "I equipped it": put the compared item into the session build without a PoB2 re-import
# ---------------------------------------------------------------------------------------------
# The chat tool only equips the item of a comparison made at most this long ago.
EQUIP_LAST_COMPARED_MAX_AGE_S = 15 * 60
_PAPERDOLL_TO_POB_SLOT = {paperdoll: pob for pob, paperdoll in POB_SLOT_MAP.items()}
# One build change at a time: an equip reads, changes and stores the session build
_local_change_lock = asyncio.Lock()


class LocalChangeRefused(Exception):
    """An equip / undo that was not carried out. ``message`` is plain English for the user."""

    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code

    def as_result(self) -> dict[str, Any]:
        return {"ok": False, "error": self.code, "message": self.message}


def _session_local_changes(session_id: str | None) -> list[dict[str, Any]]:
    if not session_id:
        return []
    session = session_store.get_session(session_id, include_messages=False, include_build=True)
    return list(((session or {}).get("loaded_build") or {}).get("local_changes") or [])


def _resolve_equip_slot(slot: str) -> tuple[str, str]:
    """``(paperdoll slot, PoB2 slot name)`` for either spelling of a slot."""
    cleaned = (slot or "").strip()
    paperdoll = normalise_slot(cleaned)
    if paperdoll in _PAPERDOLL_TO_POB_SLOT:
        return paperdoll, _PAPERDOLL_TO_POB_SLOT[paperdoll]
    raise LocalChangeRefused("unknown_slot", f"'{cleaned}' is not an equipment slot.", status_code=400)


async def _refresh_comparison_card(
    session_id: str, build: dict, build_xml: str | None, applied: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Recompute the comparison on screen against the changed build of its session and publish it."""
    raw = overlay_hub.latest_comparison_raw
    previous = overlay_hub.latest_comparison
    meta = overlay_hub.latest_comparison_meta
    if not raw or not previous or meta.get("session_id") != session_id:
        return None
    pob_text = meta.get("pob_text")
    pob_calc = None
    reason = None
    if pob_text and build_xml:
        pob_calc = await asyncio.to_thread(pob_engine.compare_item, build_xml, pob_text)
        if not pob_calc:
            reason = _engine_failure_reason()
    else:
        reason = previous.get("character_unavailable")
    try:
        comparison = compare_item_against_build(
            raw, loaded_build=build, slot_override=previous.get("matched_slot"), pob_calc=pob_calc
        )
    except ValueError:
        return None
    _annotate_comparison(comparison, reason, previous.get("translation"))
    comparison["session_id"] = session_id
    if previous.get("item_value"):
        comparison["item_value"] = previous["item_value"]  # the same item: only the build changed
    if applied:
        comparison["applied"] = applied
    overlay_hub.record_comparison(raw, comparison, update=True, meta={"applied": applied})
    return comparison


def _publish_build_updated(session_id: str, build: dict) -> None:
    overlay_hub.publish(
        "build_updated",
        {"session_id": session_id, "local_changes": list(build.get("local_changes") or [])},
    )


async def _local_changes_replaced(session_id: str, build: dict) -> None:
    """After Refresh PoB2 replaced local changes: drop the "equipped" mark from the card on screen."""
    try:
        await _refresh_comparison_card(session_id, build, read_build_xml(build), None)
    except Exception:  # noqa: BLE001 - the refresh itself succeeded; the card is cosmetic
        logger.debug("Could not refresh the comparison card after a PoB2 refresh", exc_info=True)
    _publish_build_updated(session_id, build)


async def _pob_text_for_equip(raw_text: str) -> str:
    """The English item text PoB2 reads, reusing the translation of the comparison on screen."""
    if is_english_item(raw_text):
        return raw_text
    meta = overlay_hub.latest_comparison_meta
    if meta.get("pob_text") and overlay_hub.latest_comparison_raw.strip() == raw_text.strip():
        return str(meta["pob_text"])
    offline = translate_item_offline(raw_text)
    if offline.get("ok"):
        return str(offline["text"])
    translated = (
        await _translate_item_shared(raw_text)
        if offline.get("cli_can_help") is not False
        else {"ok": False, "error": offline.get("error")}
    )
    if translated.get("ok"):
        return str(translated["text"])
    detail = str(translated.get("error") or "").strip()
    raise LocalChangeRefused(
        "translation_failed",
        "The item could not be translated to English for PoB2, so it was not equipped."
        + (f" ({detail})" if detail else ""),
    )


def _player_item_name(raw_text: str) -> str | None:
    """The item's name as the player's own client shows it, when PoB2 holds another spelling.

    PoB2 computes with the English translation and cannot store non-ASCII text (it would write
    'Engerek Halkas??'), so the engine gives it an ASCII name. Items, local changes and messages
    show this name instead. None for an English ASCII item: PoB2's own name is right then.
    """
    name = str(parse_single_item(raw_text).get("name") or "").strip()
    if not name or (name.isascii() and is_english_item(raw_text)):
        return None
    return name


def _with_pob_item_names(build: dict) -> dict:
    """A copy of the build whose items carry PoB2's names again (``rebuild_build_from_xml`` matches icons by name)."""
    names = build.get("local_item_names") or {}
    if not names or not build.get("variants"):
        return build
    v0 = dict(build["variants"][0] or {})
    for key in ("items", "swap_items"):
        v0[key] = [
            {**it, "name": names[it["slot"]]["pob_name"]}
            if it.get("slot") in names and it.get("name") == names[it["slot"]].get("name")
            else it
            for it in v0.get(key) or []
        ]
    return {**build, "variants": [v0, *build["variants"][1:]]}


def _apply_item_display_names(
    build: dict, previous: dict[str, dict[str, str]], slot: str, player_name: str | None
) -> None:
    """Show the player's own item names in a build rebuilt from PoB2 XML.

    ``local_item_names`` on the session build maps a paperdoll slot to ``{"name", "pob_name"}``.
    The names live there and not in the XML, which PoB2 can only keep in ASCII. Entries of other
    slots are kept while PoB2 still has that same item there.
    """
    names: dict[str, dict[str, str]] = {}
    v0 = (build.get("variants") or [{}])[0]
    for it in [*(v0.get("items") or []), *(v0.get("swap_items") or [])]:
        it_slot = str(it.get("slot") or "")
        pob_name = str(it.get("name") or "")
        if it_slot == slot:
            display = player_name
        else:
            known = previous.get(it_slot) or {}
            display = known.get("name") if known.get("pob_name") == pob_name else None
        if display and display != pob_name:
            names[it_slot] = {"name": display, "pob_name": pob_name}
            it["name"] = display
            it["pob_name"] = pob_name
    if names:
        build["local_item_names"] = names


async def _equip_item_into_session(session_id: str, raw_text: str, slot: str) -> dict[str, Any]:
    """Equip an item into the session's build and store the result as a local change.

    Raises LocalChangeRefused (nothing changed) when it cannot be done. The user's PoB2 save file
    is never written: the new build XML is a snapshot under ``backend/data/pob_builds``.
    """
    if not looks_like_item_copy(raw_text):
        raise LocalChangeRefused("not_an_item", "Nothing was equipped. " + NOT_AN_ITEM_MESSAGE, status_code=400)
    paperdoll_slot, pob_slot = _resolve_equip_slot(slot)
    slot_label = SLOT_LABELS.get(paperdoll_slot, pob_slot)
    async with _local_change_lock:
        session = session_store.get_session(session_id, include_messages=False, include_build=True)
        if not session:
            raise LocalChangeRefused("unknown_session", "That session does not exist.", status_code=404)
        loaded_build = session.get("loaded_build")
        if not loaded_build:
            raise LocalChangeRefused("no_build", "This session has no build loaded, so there is nothing to equip the item into.")
        meta = overlay_hub.latest_comparison_meta
        applied = meta.get("applied") or {}
        if (
            applied
            and meta.get("session_id") == session_id
            and applied.get("slot") == paperdoll_slot
            and overlay_hub.latest_comparison_raw.strip() == raw_text.strip()
        ):
            raise LocalChangeRefused(
                "already_equipped", f"This item is already equipped as {slot_label} in this session's build."
            )
        if not pob_engine.available():
            why = getattr(pob_engine, "unavailable_reason", lambda: None)() or {"code": "pob2_not_installed"}
            reason = character_unavailable(why["code"], detail=why.get("error"), retry_in_s=why.get("retry_in_s"))
            message = (
                "Path of Building 2 was not found on this PC, so the item cannot be equipped into the build."
                if why["code"] == "pob2_not_installed"
                else reason["message"]
            )
            raise LocalChangeRefused(why["code"], message)
        build_xml = read_build_xml(loaded_build)
        if not build_xml:
            if _is_pob2_build(loaded_build):
                raise LocalChangeRefused(
                    "no_pob2_snapshot",
                    "This session has no PoB2 snapshot. Import the build from PoB2 again or press Refresh PoB2 first.",
                )
            raise LocalChangeRefused(
                "not_pob2_build",
                "This session's build is not a PoB2 build, so an item cannot be equipped into it.",
            )
        # A weapon goes into the weapon set PoB2 calculates with, the one it was compared against
        build_slot, pob_slot = active_weapon_slot(
            (loaded_build.get("variants") or [{}])[0] or {}, paperdoll_slot, pob_slot
        )
        pob_text = await _pob_text_for_equip(raw_text)
        result = await asyncio.to_thread(pob_engine.equip_item, build_xml, pob_text, pob_slot)
        if not result or not result.get("xml"):
            paused_for = getattr(pob_engine, "paused_for_s", lambda: 0.0)()
            if paused_for > 0:
                raise LocalChangeRefused("engine_paused", character_unavailable("engine_paused", retry_in_s=paused_for)["message"])
            detail = str(getattr(pob_engine, "last_error", "") or "").strip()
            raise LocalChangeRefused("equip_failed", detail or "PoB2 could not equip this item.")

        new_xml = str(result["xml"])
        previous_changes = list(loaded_build.get("local_changes") or [])
        # The snapshot from before the FIRST local change is what "undo" restores
        base_path = (loaded_build.get("local_changes_base_xml_path") if previous_changes else None) or cache_build_xml(build_xml)
        new_build = await rebuild_build_from_xml(new_xml, _with_pob_item_names(loaded_build))
        if not new_build.get("pob_xml_path") or not base_path:
            raise LocalChangeRefused("snapshot_failed", "The updated build could not be saved, so nothing was changed.")
        # PoB2 holds an ASCII form of a non-English name; the build shows the player's own spelling
        old_names = dict(loaded_build.get("local_item_names") or {})
        player_name = _player_item_name(raw_text)
        _apply_item_display_names(new_build, old_names, build_slot, player_name)
        change = {
            "slot": paperdoll_slot,
            "slot_label": slot_label,
            "pob_slot": pob_slot,
            "item": player_name or str(result.get("item") or "Item"),
            "replaced": (old_names.get(build_slot) or {}).get("name") or result.get("replaced") or None,
            "at": time.time(),
        }
        new_build["local_changes"] = previous_changes + [change]
        new_build["local_changes_base_xml_path"] = base_path
        memory = {
            **session["character_memory"],
            "equipped_items": _character_memory_from_build(new_build)["equipped_items"],
        }
        session_store.update_session(session_id, character_memory=memory, loaded_build=new_build)
        comparison = await _refresh_comparison_card(session_id, new_build, new_xml, change)
        _publish_build_updated(session_id, new_build)
        replaced_text = f", replacing {change['replaced']}" if change["replaced"] else ""
        return {
            "ok": True,
            "session_id": session_id,
            **change,
            "dps_stat": result.get("dps_stat"),
            "stats": result.get("stats") or {},
            "local_changes": new_build["local_changes"],
            "message": (
                f"Equipped {change['item']} as {slot_label}{replaced_text}. The session build now includes it "
                f"({len(new_build['local_changes'])} local change(s)); the PoB2 save file was not touched."
            ),
            "comparison": comparison,
            "loaded_build": new_build,
        }


async def _undo_local_changes(session_id: str) -> dict[str, Any]:
    async with _local_change_lock:
        session = session_store.get_session(session_id, include_messages=False, include_build=True)
        if not session:
            raise LocalChangeRefused("unknown_session", "That session does not exist.", status_code=404)
        loaded_build = session.get("loaded_build") or {}
        changes = list(loaded_build.get("local_changes") or [])
        if not changes:
            raise LocalChangeRefused("no_local_changes", "This session has no local changes to undo.")
        base_path = str(loaded_build.get("local_changes_base_xml_path") or "")
        try:
            base_xml = Path(base_path).read_text(encoding="utf-8", errors="replace") if base_path else ""
        except OSError:
            base_xml = ""
        if not base_xml:
            raise LocalChangeRefused(
                "original_snapshot_missing",
                "The build from before the local changes is no longer on disk. Press Refresh PoB2 to load "
                "the build saved in PoB2 instead.",
            )
        restored = await rebuild_build_from_xml(base_xml, loaded_build)
        if not restored.get("pob_xml_path"):
            raise LocalChangeRefused("snapshot_failed", "The original build could not be restored.")
        memory = {
            **session["character_memory"],
            "equipped_items": _character_memory_from_build(restored)["equipped_items"],
        }
        session_store.update_session(session_id, character_memory=memory, loaded_build=restored)
        comparison = await _refresh_comparison_card(session_id, restored, base_xml, None)
        _publish_build_updated(session_id, restored)
        return {
            "ok": True,
            "session_id": session_id,
            "undone": len(changes),
            "local_changes": [],
            "message": f"Discarded {len(changes)} local change(s) and restored the build as it was imported from PoB2.",
            "comparison": comparison,
            "loaded_build": restored,
        }


@app.post("/api/overlay/equip-item")
async def overlay_equip_item_endpoint(req: OverlayEquipRequest):
    """The player equipped this item in game: put it into the session build (a local change)."""
    try:
        return await _equip_item_into_session(req.session_id, req.raw_text, req.slot)
    except LocalChangeRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@app.post("/api/overlay/undo-local-changes")
async def overlay_undo_local_changes_endpoint(req: OverlayUndoLocalChangesRequest):
    """Discard every local change of the session and restore the build as it was imported."""
    try:
        return await _undo_local_changes(req.session_id)
    except LocalChangeRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


def _last_compared_equip_target(session_id: str, slot: str | None) -> tuple[str, str]:
    """``(raw item text, paperdoll slot)`` of the comparison on screen, or LocalChangeRefused.

    The chat assistant may only equip what the player just compared in this very session.
    """
    comparison = overlay_hub.latest_comparison
    raw = overlay_hub.latest_comparison_raw
    meta = overlay_hub.latest_comparison_meta
    if not comparison or not raw:
        raise LocalChangeRefused(
            "no_recent_comparison",
            "Nothing was equipped: there is no item comparison on the overlay. Copy the item in game with "
            "Ctrl+C so the overlay compares it, then say you equipped it.",
        )
    if meta.get("session_id") != session_id:
        raise LocalChangeRefused(
            "different_session",
            "Nothing was equipped: the last overlay comparison belongs to a different session than this chat. "
            "Compare the item with this session selected in the overlay, or press Equipped on the overlay card.",
        )
    age = time.time() - float(meta.get("compared_at") or 0)
    if age > EQUIP_LAST_COMPARED_MAX_AGE_S:
        raise LocalChangeRefused(
            "comparison_too_old",
            f"Nothing was equipped: the last overlay comparison is {int(age // 60)} minutes old (limit "
            f"{EQUIP_LAST_COMPARED_MAX_AGE_S // 60}). Copy the item again with Ctrl+C, then say you equipped it.",
        )
    applied = meta.get("applied")
    if applied:
        raise LocalChangeRefused(
            "already_equipped",
            f"Nothing changed: {applied.get('item') or 'that item'} is already equipped as "
            f"{applied.get('slot_label') or 'that slot'} in this session's build.",
        )
    if not (comparison.get("deltas") or {}).get("character"):
        why = (comparison.get("character_unavailable") or {}).get("message") or (
            "PoB2 is still calculating it." if comparison.get("character_pending") else ""
        )
        raise LocalChangeRefused(
            "no_character_result",
            "Nothing was equipped: the last comparison has no PoB2 character result, so PoB2 cannot place "
            "the item in the build." + (f" {why}" if why else ""),
        )
    options = [s for s in comparison.get("available_slots") or [] if s.get("slot")]
    matched = str(comparison.get("matched_slot") or "")
    if slot:
        wanted, _pob = _resolve_equip_slot(slot)
        if wanted != matched and wanted not in [s["slot"] for s in options]:
            raise LocalChangeRefused(
                "slot_not_available",
                f"Nothing was equipped: this item does not go in {SLOT_LABELS.get(wanted, wanted)}.",
            )
        return raw, wanted
    if len(options) > 1 and not meta.get("slot_fixed"):
        labels = " or ".join(str(s.get("label") or s["slot"]) for s in options)
        raise LocalChangeRefused(
            "slot_required",
            f"Nothing was equipped: this item fits more than one slot ({labels}). Ask the user which one "
            "they put it in, then call the tool again with --slot.",
        )
    if not matched:
        raise LocalChangeRefused("no_character_result", "Nothing was equipped: the comparison matched no slot.")
    return raw, matched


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
        raise HTTPException(status_code=400, detail=str(exc))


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
_overlay_proc: subprocess.Popen | None = None


def _overlay_drawer_key_label() -> str:
    """The drawer key as the user bound it in the overlay settings (default `"`)."""
    try:
        label = json.loads(OVERLAY_SETTINGS_PATH.read_text(encoding="utf-8"))["hotkey"]["label"]
        if isinstance(label, str) and label.strip():
            return label.strip()
    except Exception:
        pass
    return '"'


def _find_running_overlay_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    try:
        user32 = ctypes.WinDLL("user32")
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.FindWindowW.restype = ctypes.c_void_p
        return int(user32.FindWindowW(None, "Path of Assistant Overlay") or 0)
    except Exception:
        return 0


@app.post("/api/open-trade-link", dependencies=[Depends(require_auth)])
async def open_trade_link_endpoint(req: TradeLinkRequest):
    """Open a trade search in the user's default browser; the app itself may run in another browser's window."""
    link = urlsplit(req.url)
    if link.scheme != "https" or link.netloc != "www.pathofexile.com" or not link.path.startswith("/trade2/"):
        raise HTTPException(status_code=400, detail="Only links to the official trade site can be opened.")
    try:
        opened = await asyncio.to_thread(webbrowser.open, req.url)
    except Exception:
        opened = False
    return {"opened": bool(opened)}


@app.post("/api/overlay/launch", dependencies=[Depends(require_auth)])
async def overlay_launch_endpoint():
    """Launch the native Windows WebView2 In-Game Overlay from the main workspace (idempotent)."""
    if sys.platform != "win32":
        raise HTTPException(
            status_code=400,
            detail="Native In-Game Overlay is currently supported on Windows.",
        )

    global _overlay_proc
    key = _overlay_drawer_key_label()
    # Boot PoB2's calc engine now so the first in-game Ctrl+C compare is instant
    pob_engine.warm_up()
    existing_hwnd = _find_running_overlay_hwnd()
    if not existing_hwnd and _overlay_proc is not None and _overlay_proc.poll() is None:
        return {
            "launched": False,
            "already_running": True,
            "message": f"In-Game Overlay is starting. Press {key} to toggle the drawer.",
        }
    if existing_hwnd:
        try:
            user32 = ctypes.WinDLL("user32")
            user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            user32.ShowWindow(existing_hwnd, 4)  # SW_SHOWNOACTIVATE
        except Exception:
            pass
        return {
            "launched": False,
            "already_running": True,
            "message": f"In-Game Overlay is already running. Press {key} to toggle the drawer.",
        }

    backend_dir = Path(__file__).resolve().parent.parent
    overlay_script = backend_dir / "overlay_app.py"
    if not overlay_script.is_file():
        raise HTTPException(status_code=404, detail="overlay_app.py not found.")

    pythonw = backend_dir / ".venv" / "Scripts" / "pythonw.exe"
    python_exe = backend_dir / ".venv" / "Scripts" / "python.exe"
    exe = str(pythonw if pythonw.is_file() else (python_exe if python_exe.is_file() else Path(sys.executable)))

    port_args: list[str] = []
    port_file = backend_dir / "data" / "server_port.txt"
    try:
        saved_port = port_file.read_text(encoding="utf-8").strip()
        if saved_port.isdigit():
            port_args = ["--port", saved_port]
    except OSError:
        pass

    try:
        proc = _overlay_proc = subprocess.Popen(
            [exe, str(overlay_script), *port_args],
            cwd=str(backend_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        logger.exception("Failed to launch In-Game Overlay")
        raise HTTPException(status_code=500, detail=f"Failed to launch overlay: {exc}")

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
                except asyncio.TimeoutError:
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
async def serve_overlay_page():
    for candidate in (
        FRONTEND_OUT_DIR / "overlay.html",
        FRONTEND_OUT_DIR / "overlay" / "index.html",
    ):
        if candidate.is_file():
            return FileResponse(str(candidate))
    raise HTTPException(status_code=404, detail="Overlay UI not built yet. Run npm run build in frontend/.")


if FRONTEND_OUT_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_OUT_DIR), html=True), name="frontend")
