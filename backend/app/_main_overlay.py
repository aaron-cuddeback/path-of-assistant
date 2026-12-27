from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeGuard
from urllib.parse import urlsplit

from fastapi import HTTPException

from app._main_builds import (
    engine_last_error as engine_last_error,
)
from app._main_builds import (
    engine_unavailable_reason as engine_unavailable_reason,
)
from app._main_builds import (
    is_pob2_build,
    missing_build_xml_code,
)
from app._main_types import (
    OVERLAY_SETTINGS_ERRORS,
    TRANSLATED_DPS_ERRORS,
    TRANSLATION_ERRORS,
    WIN32_ERRORS,
    JsonDict,
    LocalChangeRefused,
    as_dict,
    as_dict_list,
    as_float,
    as_int,
    as_list,
    as_opt_dict,
    as_str,
    as_str_dict_map,
    first_variant,
    get_dict,
    get_opt_dict,
    get_str,
)
from app.build_guide import format_guide_context
from app.item_compare import (
    SLOT_LABELS,
    active_weapon_slot,
    character_unavailable,
    compare_item_against_build,
    normalise_slot,
)
from app.item_parser import NOT_AN_ITEM_MESSAGE, looks_like_item_copy, parse_single_item
from app.item_translate import is_english_item
from app.pob_parser import POB_SLOT_MAP, read_build_xml
from app.squire import merge_squire_gear, merge_squire_skills

logger = logging.getLogger(__name__)

PAPERDOLL_TO_POB_SLOT: dict[str, str] = {paperdoll: pob for pob, paperdoll in POB_SLOT_MAP.items()}
EQUIP_LAST_COMPARED_MAX_AGE_S = 15 * 60


@dataclass(frozen=True)
class EquipTarget:
    session_id: str
    paperdoll_slot: str
    pob_slot: str
    slot_label: str
    raw_text: str


@dataclass(frozen=True)
class EquipResultData:
    change: JsonDict
    engine_result: JsonDict
    comparison: JsonDict | None
    new_build: JsonDict


def prune_translation_failures(failures: dict[str, tuple[float, str]], now: float) -> None:
    expired = [key for key, (until, _err) in failures.items() if until <= now]
    for key in expired:
        failures.pop(key, None)


def translation_info(result: Mapping[str, object]) -> JsonDict:
    """Where the English text PoB2 read came from: the game's own table or the AI CLI."""
    source = "game_data" if result.get("source") == "game data" else "ai_cli"
    info: JsonDict = {"source": source, "cached": bool(result.get("cached"))}
    if result.get("note"):
        info["note"] = as_str(result.get("note"))
    return info


def _mark_character_translated(comparison: JsonDict, deltas: JsonDict | None, character: JsonDict | None) -> None:
    if deltas is not None and character is not None:
        comparison["deltas"] = {**deltas, "character": {**character, "translated": True}}


def _set_missing_character_reason(
    comparison: JsonDict,
    character: JsonDict | None,
    reason: JsonDict | None,
) -> None:
    if character or not reason:
        return
    comparison.setdefault("character_unavailable", reason)


def annotate_comparison(
    comparison: JsonDict,
    reason: JsonDict | None,
    translation: JsonDict | None,
) -> None:
    """Attach translation metadata and character unavailability reason."""
    deltas = get_opt_dict(comparison, "deltas")
    character = get_opt_dict(deltas, "character") if deltas is not None else None
    if translation:
        comparison["translation"] = translation
        _mark_character_translated(comparison, deltas, character)
    _set_missing_character_reason(comparison, character, reason)


def engine_paused_seconds(engine: object) -> float:
    fn = getattr(engine, "paused_for_s", None)
    return as_float(fn()) if callable(fn) else 0.0


def engine_failure_reason(engine: object) -> JsonDict:
    """Explain why ``pob_engine.compare_item`` returned nothing."""
    paused_for = engine_paused_seconds(engine)
    detail = engine_last_error(engine)
    if paused_for > 0:
        return as_dict(character_unavailable("engine_paused", detail=detail, retry_in_s=paused_for))
    kind = as_str(getattr(engine, "last_error_kind", ""))
    if kind == "not_installed":
        return as_dict(character_unavailable("pob2_not_installed"))
    code = "pob2_build_unreadable" if kind == "build" else "pob2_item_unreadable"
    return as_dict(character_unavailable(code, detail=detail))


def resolve_equip_slot(slot: str) -> tuple[str, str]:
    """Return ``(paperdoll_slot, pob_slot)`` for either spelling of a slot."""
    cleaned = (slot or "").strip()
    paperdoll = normalise_slot(cleaned)
    if paperdoll and paperdoll in PAPERDOLL_TO_POB_SLOT:
        return paperdoll, PAPERDOLL_TO_POB_SLOT[paperdoll]
    raise LocalChangeRefused("unknown_slot", f"'{cleaned}' is not an equipment slot.", status_code=400)


def player_item_name(raw_text: str) -> str | None:
    """Return the player's own item name when PoB2 must store an ASCII spelling."""
    name = get_str(parse_single_item(raw_text), "name").strip()
    if not name:
        return None
    if name.isascii() and is_english_item(raw_text):
        return None
    return name


def _restore_single_pob_name(item: JsonDict, names: Mapping[str, Mapping[str, str]]) -> JsonDict:
    entry = names.get(get_str(item, "slot"))
    if entry is not None and item.get("name") == entry.get("name"):
        return {**item, "name": entry["pob_name"]}
    return item


def _restore_pob_names_in_list(items: object, names: Mapping[str, Mapping[str, str]]) -> list[JsonDict]:
    return [_restore_single_pob_name(item, names) for item in as_dict_list(items)]


def with_pob_item_names(build: Mapping[str, object]) -> JsonDict:
    """Copy a build with PoB2's ASCII item names restored for icon matching."""
    names = as_str_dict_map(build.get("local_item_names"))
    variants = as_list(build.get("variants"))
    if not names or not variants:
        return as_dict(build)
    v0 = dict(as_dict(variants[0]))
    v0["items"] = _restore_pob_names_in_list(v0.get("items"), names)
    v0["swap_items"] = _restore_pob_names_in_list(v0.get("swap_items"), names)
    return {**as_dict(build), "variants": [v0, *variants[1:]]}


def _previous_display_name(
    previous: Mapping[str, Mapping[str, str]],
    it_slot: str,
    pob_name: str,
) -> str | None:
    known = previous.get(it_slot)
    if known is not None and known.get("pob_name") == pob_name:
        return known.get("name")
    return None


def _display_name_for_item(
    item: JsonDict,
    *,
    previous: Mapping[str, Mapping[str, str]],
    slot: str,
    player_name: str | None,
) -> tuple[str, str, str] | None:
    it_slot = get_str(item, "slot")
    pob_name = get_str(item, "name")
    display = player_name if it_slot == slot else _previous_display_name(previous, it_slot, pob_name)
    if display and display != pob_name:
        return it_slot, display, pob_name
    return None


def _rewrite_display_names_in_list(
    raw_items: object,
    *,
    previous: Mapping[str, Mapping[str, str]],
    slot: str,
    player_name: str | None,
    names: dict[str, dict[str, str]],
) -> list[JsonDict]:
    items = as_dict_list(raw_items)
    for item in items:
        match = _display_name_for_item(item, previous=previous, slot=slot, player_name=player_name)
        if match is not None:
            it_slot, display, pob_name = match
            names[it_slot] = {"name": display, "pob_name": pob_name}
            item["name"] = display
            item["pob_name"] = pob_name
    return items


def apply_item_display_names(
    build: JsonDict,
    *,
    previous: Mapping[str, Mapping[str, str]],
    slot: str,
    player_name: str | None,
) -> None:
    """Restore player-facing item names in a build rebuilt from PoB2 XML."""
    variants = as_list(build.get("variants"))
    if not variants:
        return
    v0 = as_dict(variants[0])
    names: dict[str, dict[str, str]] = {}
    v0["items"] = _rewrite_display_names_in_list(
        v0.get("items"), previous=previous, slot=slot, player_name=player_name, names=names
    )
    v0["swap_items"] = _rewrite_display_names_in_list(
        v0.get("swap_items"), previous=previous, slot=slot, player_name=player_name, names=names
    )
    build["variants"] = [v0, *variants[1:]]
    if names:
        build["local_item_names"] = names


def _matches_applied_target(meta: Mapping[str, object], applied: JsonDict, target: EquipTarget) -> bool:
    if meta.get("session_id") != target.session_id:
        return False
    return applied.get("slot") == target.paperdoll_slot


def check_not_already_equipped(
    meta: Mapping[str, object],
    latest_raw: str,
    target: EquipTarget,
) -> None:
    applied = get_dict(meta, "applied")
    if not applied or not _matches_applied_target(meta, applied, target):
        return
    if latest_raw.strip() == target.raw_text.strip():
        raise LocalChangeRefused(
            "already_equipped",
            f"This item is already equipped as {target.slot_label} in this session's build.",
        )


def refuse_unavailable_engine(engine: object) -> None:
    reason = engine_unavailable_reason(engine)
    code = get_str(reason, "code", "pob2_not_installed")
    if code == "pob2_not_installed":
        message = "Path of Building 2 was not found on this PC, so the item cannot be equipped into the build."
    else:
        message = get_str(reason, "message")
    raise LocalChangeRefused(code, message)


def refuse_missing_build_xml(loaded_build: Mapping[str, object]) -> None:
    if is_pob2_build(loaded_build):
        raise LocalChangeRefused(
            "no_pob2_snapshot",
            "This session has no PoB2 snapshot. Import the build from PoB2 again or press Refresh PoB2 first.",
        )
    raise LocalChangeRefused(
        "not_pob2_build",
        "This session's build is not a PoB2 build, so an item cannot be equipped into it.",
    )


def _replaced_item_name(
    old_names: Mapping[str, Mapping[str, str]],
    build_slot: str,
    result: Mapping[str, object],
) -> object:
    prev = old_names.get(build_slot)
    if prev is not None and prev.get("name"):
        return prev["name"]
    return result.get("replaced") or None


def build_equip_change(
    target: EquipTarget,
    *,
    player_name: str | None,
    result: Mapping[str, object],
    old_names: Mapping[str, Mapping[str, str]],
    build_slot: str,
) -> JsonDict:
    return {
        "slot": target.paperdoll_slot,
        "slot_label": target.slot_label,
        "pob_slot": target.pob_slot,
        "item": player_name or get_str(result, "item", "Item"),
        "replaced": _replaced_item_name(old_names, build_slot, result),
        "at": time.time(),
    }


def build_equip_response(session_id: str, data: EquipResultData) -> JsonDict:
    slot_label = get_str(data.change, "slot_label")
    item_name = get_str(data.change, "item")
    replaced = data.change.get("replaced")
    replaced_text = f", replacing {replaced}" if replaced else ""
    changes = as_list(data.new_build.get("local_changes"))
    return {
        "ok": True,
        "session_id": session_id,
        **data.change,
        "dps_stat": data.engine_result.get("dps_stat"),
        "stats": get_dict(data.engine_result, "stats"),
        "local_changes": changes,
        "message": (
            f"Equipped {item_name} as {slot_label}{replaced_text}. The session build now includes it "
            f"({len(changes)} local change(s)); the PoB2 save file was not touched."
        ),
        "comparison": data.comparison,
        "loaded_build": data.new_build,
    }


def read_undo_base_xml(loaded_build: Mapping[str, object]) -> str:
    base_path = get_str(loaded_build, "local_changes_base_xml_path")
    if not base_path:
        return ""
    try:
        return Path(base_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def build_undo_response(
    session_id: str,
    *,
    undone: int,
    comparison: JsonDict | None,
    restored: JsonDict,
) -> JsonDict:
    return {
        "ok": True,
        "session_id": session_id,
        "undone": undone,
        "local_changes": [],
        "message": f"Discarded {undone} local change(s) and restored the build as it was imported from PoB2.",
        "comparison": comparison,
        "loaded_build": restored,
    }


def _require_recent_comparison(comparison: JsonDict | None, raw: str) -> JsonDict:
    if not comparison or not raw:
        raise LocalChangeRefused(
            "no_recent_comparison",
            "Nothing was equipped: there is no item comparison on the overlay. Copy the item in game with "
            "Ctrl+C so the overlay compares it, then say you equipped it.",
        )
    return comparison


def _check_comparison_preconditions(
    comparison: JsonDict | None,
    raw: str,
    meta: JsonDict,
    session_id: str,
) -> JsonDict:
    checked = _require_recent_comparison(comparison, raw)
    if meta.get("session_id") != session_id:
        raise LocalChangeRefused(
            "different_session",
            "Nothing was equipped: the last overlay comparison belongs to a different session than this chat. "
            "Compare the item with this session selected in the overlay, or press Equipped on the overlay card.",
        )
    age = time.time() - as_float(meta.get("compared_at"))
    if age > EQUIP_LAST_COMPARED_MAX_AGE_S:
        raise LocalChangeRefused(
            "comparison_too_old",
            f"Nothing was equipped: the last overlay comparison is {int(age // 60)} minutes old (limit "
            f"{EQUIP_LAST_COMPARED_MAX_AGE_S // 60}). Copy the item again with Ctrl+C, then say you equipped it.",
        )
    return checked


def _missing_character_reason_suffix(comparison: JsonDict) -> str:
    why = get_str(get_dict(comparison, "character_unavailable"), "message")
    if not why and comparison.get("character_pending"):
        why = "PoB2 is still calculating it."
    return f" {why}" if why else ""


def _check_comparison_equippable(comparison: JsonDict, meta: JsonDict) -> None:
    applied = get_dict(meta, "applied")
    if applied:
        raise LocalChangeRefused(
            "already_equipped",
            f"Nothing changed: {get_str(applied, 'item', 'that item')} is already equipped as "
            f"{get_str(applied, 'slot_label', 'that slot')} in this session's build.",
        )
    if get_dict(get_dict(comparison, "deltas"), "character"):
        return
    raise LocalChangeRefused(
        "no_character_result",
        "Nothing was equipped: the last comparison has no PoB2 character result, so PoB2 cannot place "
        "the item in the build." + _missing_character_reason_suffix(comparison),
    )


def _validate_explicit_slot(slot: str, matched: str, options: list[JsonDict]) -> str:
    wanted, _pob = resolve_equip_slot(slot)
    option_slots = [get_str(opt, "slot") for opt in options]
    if wanted != matched and wanted not in option_slots:
        raise LocalChangeRefused(
            "slot_not_available",
            f"Nothing was equipped: this item does not go in {SLOT_LABELS.get(wanted, wanted)}.",
        )
    return wanted


def _option_display_label(opt: JsonDict) -> str:
    return get_str(opt, "label") or get_str(opt, "slot")


def _pick_default_slot(matched: str, options: list[JsonDict], *, slot_fixed: bool) -> str:
    if len(options) > 1 and not slot_fixed:
        labels = " or ".join(map(_option_display_label, options))
        raise LocalChangeRefused(
            "slot_required",
            f"Nothing was equipped: this item fits more than one slot ({labels}). Ask the user which one "
            "they put it in, then call the tool again with --slot.",
        )
    if not matched:
        raise LocalChangeRefused("no_character_result", "Nothing was equipped: the comparison matched no slot.")
    return matched


def _pick_last_compared_slot(comparison: JsonDict, meta: JsonDict, slot: str | None) -> str:
    options = [opt for opt in as_dict_list(comparison.get("available_slots")) if opt.get("slot")]
    matched = get_str(comparison, "matched_slot")
    if slot:
        return _validate_explicit_slot(slot, matched, options)
    return _pick_default_slot(matched, options, slot_fixed=bool(meta.get("slot_fixed")))


def last_compared_equip_target(
    session_id: str,
    slot: str | None,
    *,
    comparison: JsonDict | None,
    raw: str,
    meta: JsonDict,
) -> tuple[str, str]:
    """Return ``(raw item text, paperdoll slot)`` of the comparison on screen."""
    checked = _check_comparison_preconditions(comparison, raw, meta, session_id)
    _check_comparison_equippable(checked, meta)
    return raw, _pick_last_compared_slot(checked, meta, slot)


def read_drawer_key_label(settings_path: Path) -> str:
    """Return the bound overlay drawer key label (default ``\"``)."""
    try:
        parsed = as_dict(json.loads(settings_path.read_text(encoding="utf-8")))
        label = get_dict(parsed, "hotkey").get("label")
        if isinstance(label, str) and label.strip():
            return label.strip()
    except OVERLAY_SETTINGS_ERRORS:
        logger.debug("Using default overlay drawer key label", exc_info=True)
    return '"'


def _configure_win_func(func: object, argtypes: list[object], restype: object | None = None) -> None:
    attr_pairs: list[tuple[str, object]] = [("argtypes", argtypes)]
    if restype is not None:
        attr_pairs.append(("restype", restype))
    for attr_name, attr_val in attr_pairs:
        setattr(func, attr_name, attr_val)


def _load_user32_func(func_name: str) -> Callable[..., object] | None:
    win_dll = getattr(ctypes, "WinDLL", None)
    if not callable(win_dll):
        return None
    user32: object = win_dll("user32")
    target = getattr(user32, func_name, None)
    return target if callable(target) else None


def find_overlay_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    try:
        find_fn = _load_user32_func("FindWindowW")
        if find_fn is None:
            return 0
        _configure_win_func(find_fn, [ctypes.c_wchar_p, ctypes.c_wchar_p], ctypes.c_void_p)
        return as_int(find_fn(None, "Path of Assistant Overlay"), 0)
    except WIN32_ERRORS:
        return 0


def show_overlay_window_noactivate(hwnd: int) -> None:
    try:
        show_fn = _load_user32_func("ShowWindow")
        if show_fn is None:
            return
        _configure_win_func(show_fn, [ctypes.c_void_p, ctypes.c_int])
        show_fn(hwnd, 4)
    except WIN32_ERRORS:
        logger.debug("Could not restore overlay window", exc_info=True)


def resolve_overlay_executable(backend_dir: Path) -> str:
    pythonw = backend_dir / ".venv" / "Scripts" / "pythonw.exe"
    if pythonw.is_file():
        return str(pythonw)
    python_exe = backend_dir / ".venv" / "Scripts" / "python.exe"
    if python_exe.is_file():
        return str(python_exe)
    return sys.executable


def read_overlay_port_args(backend_dir: Path) -> list[str]:
    port_file = backend_dir / "data" / "server_port.txt"
    try:
        saved_port = port_file.read_text(encoding="utf-8").strip()
    except OSError:
        return []
    if saved_port.isdigit() and 1 <= int(saved_port) <= 65535:
        return ["--port", saved_port]
    return []


def _read_xml_or_missing(
    loaded_build: JsonDict,
    read_xml: Callable[[JsonDict], str | None] | None,
) -> tuple[str | None, JsonDict | None]:
    reader = read_xml or read_build_xml
    build_xml = reader(loaded_build)
    if not build_xml:
        return None, as_dict(character_unavailable(missing_build_xml_code(loaded_build)))
    return as_str(build_xml), None


def prepare_comparison_context(
    loaded_build: JsonDict | None,
    *,
    engine: object,
    available: bool,
    read_xml: Callable[[JsonDict], str | None] | None = None,
) -> tuple[str | None, JsonDict | None]:
    if not loaded_build:
        return None, as_dict(character_unavailable("no_build"))
    if not available:
        return None, engine_unavailable_reason(engine)
    return _read_xml_or_missing(loaded_build, read_xml)


def is_safe_trade_url(url: str) -> bool:
    link = urlsplit(url)
    if link.scheme != "https" or link.netloc != "www.pathofexile.com":
        return False
    return link.path.startswith("/trade2/")


@dataclass(frozen=True)
class CompareTextState:
    pob_text: str | None
    translation: JsonDict | None
    reason: JsonDict | None
    pending: bool


@dataclass(frozen=True)
class TranslatedCompareOutcome:
    translated_text: str | None
    pob_calc: object
    reason: JsonDict | None
    translation: JsonDict | None


def _is_port_pair(val: object) -> TypeGuard[tuple[object, ...] | list[object]]:
    return isinstance(val, (tuple, list))


def chat_api_base_url(server: object) -> str | None:
    if _is_port_pair(server) and len(server) >= 2 and server[1]:
        return f"http://127.0.0.1:{server[1]}"
    return None


def chat_guide_build(squire_build: JsonDict | None, chat_build: JsonDict | None) -> JsonDict:
    merged = chat_build if chat_build else squire_build
    return {"level": (squire_build or {}).get("level"), **(merged or {})}


def _offline_failure_state(offline: JsonDict, recent_failure: str | None) -> CompareTextState:
    if offline.get("cli_can_help") is False:
        err = as_dict(character_unavailable("translation_failed", detail=get_str(offline, "error")))
        return CompareTextState(None, None, err, False)
    if recent_failure:
        err = as_dict(character_unavailable("translation_failed", detail=recent_failure))
        return CompareTextState(None, None, err, False)
    return CompareTextState(None, None, None, True)


def _chosen_translation(translated: JsonDict | None, offline: JsonDict) -> JsonDict:
    if translated and translated.get("ok"):
        return translated
    return offline


def resolve_compare_text(
    raw_text: str,
    translated: JsonDict | None,
    *,
    is_english: bool,
    offline: JsonDict,
    recent_failure: str | None,
) -> CompareTextState:
    if is_english:
        return CompareTextState(raw_text, None, None, False)
    chosen = _chosen_translation(translated, offline)
    if chosen.get("ok"):
        return CompareTextState(get_str(chosen, "text"), translation_info(chosen), None, False)
    logger.info("Game text table could not translate %s (%s): %s", raw_text[:24], chosen.get("error"), chosen.get("unknown"))
    return _offline_failure_state(chosen, recent_failure)


def mark_pending_state(comparison: JsonDict, *, pending: bool, publish: bool, timeout_s: int) -> bool:
    if pending and not publish:
        comparison["character_unavailable"] = character_unavailable("translation_failed")
        return False
    if pending:
        comparison["character_pending"] = True
        comparison["character_pending_timeout_s"] = int(timeout_s)
    return pending


def compare_meta(
    session_id: str | None,
    *,
    pob_text: str | None,
    pob_calc: object,
    slot_override: str | None,
    comparison: JsonDict,
) -> JsonDict:
    slot_fixed = bool(slot_override) and comparison.get("matched_slot") == slot_override
    return {
        "session_id": session_id,
        "pob_text": pob_text if pob_calc else None,
        "slot_fixed": slot_fixed,
    }


def comparison_is_stale(latest_raw: str, latest_at: float | None, raw_text: str, stamp: float | None) -> bool:
    if latest_raw != raw_text:
        return True
    return stamp is not None and latest_at != stamp


def cached_pob_text_for_equip(meta: Mapping[str, object], latest_raw: str, raw_text: str) -> str | None:
    pob_text = get_str(meta, "pob_text")
    if pob_text and latest_raw.strip() == raw_text.strip():
        return pob_text
    return None


def make_equip_target(session_id: str, raw_text: str, slot: str) -> EquipTarget:
    paperdoll_slot, pob_slot = resolve_equip_slot(slot)
    return EquipTarget(session_id, paperdoll_slot, pob_slot, SLOT_LABELS.get(paperdoll_slot, pob_slot), raw_text)


def check_equip_session(session: JsonDict | None, meta: Mapping[str, object], latest_raw: str, target: EquipTarget) -> JsonDict:
    if session is None:
        raise LocalChangeRefused("unknown_session", "That session does not exist.", status_code=404)
    loaded_build = get_opt_dict(session, "loaded_build")
    if not loaded_build:
        raise LocalChangeRefused("no_build", "This session has no build loaded, so there is nothing to equip the item into.")
    check_not_already_equipped(meta, latest_raw, target)
    return loaded_build


def raise_equip_failed(engine: object) -> None:
    paused_for = engine_paused_seconds(engine)
    if paused_for > 0:
        msg = get_str(character_unavailable("engine_paused", retry_in_s=paused_for), "message")
        raise LocalChangeRefused("engine_paused", msg)
    raise LocalChangeRefused("equip_failed", engine_last_error(engine) or "PoB2 could not equip this item.")


def finalize_equipped_build(
    new_build: JsonDict,
    *,
    loaded_build: JsonDict,
    target: EquipTarget,
    active_pob_slot: str,
    build_slot: str,
    result: JsonDict,
    base_path: str,
) -> JsonDict:
    old_names = as_str_dict_map(loaded_build.get("local_item_names"))
    player_name = player_item_name(target.raw_text)
    apply_item_display_names(new_build, previous=old_names, slot=build_slot, player_name=player_name)
    final_target = EquipTarget(target.session_id, target.paperdoll_slot, active_pob_slot, target.slot_label, target.raw_text)
    change = build_equip_change(final_target, player_name=player_name, result=result, old_names=old_names, build_slot=build_slot)
    new_build["local_changes"] = [*as_list(loaded_build.get("local_changes")), change]
    new_build["local_changes_base_xml_path"] = base_path
    return change


def check_undo_session(session: JsonDict | None) -> tuple[JsonDict, list[object], str]:
    if session is None:
        raise LocalChangeRefused("unknown_session", "That session does not exist.", status_code=404)
    loaded_build = get_dict(session, "loaded_build")
    changes = as_list(loaded_build.get("local_changes"))
    if not changes:
        raise LocalChangeRefused("no_local_changes", "This session has no local changes to undo.")
    base_xml = read_undo_base_xml(loaded_build)
    if not base_xml:
        raise LocalChangeRefused(
            "original_snapshot_missing",
            "The build from before the local changes is no longer on disk. Press Refresh PoB2 to load "
            "the build saved in PoB2 instead.",
        )
    return loaded_build, changes, base_xml


def _proc_is_running(proc: object) -> bool:
    poll = getattr(proc, "poll", None)
    return callable(poll) and poll() is None


def existing_overlay_response(existing_hwnd: int, proc: object, key: str) -> JsonDict | None:
    if existing_hwnd:
        show_overlay_window_noactivate(existing_hwnd)
        msg = f"In-Game Overlay is already running. Press {key} to toggle the drawer."
        return {"launched": False, "already_running": True, "message": msg}
    if _proc_is_running(proc):
        msg = f"In-Game Overlay is starting. Press {key} to toggle the drawer."
        return {"launched": False, "already_running": True, "message": msg}
    return None


def base_xml_path_for_equip(loaded_build: JsonDict, build_xml: str, cache_fn: Callable[[str], str | None]) -> str | None:
    if as_list(loaded_build.get("local_changes")):
        existing = get_str(loaded_build, "local_changes_base_xml_path")
        if existing:
            return existing
    return cache_fn(build_xml)


def translated_error_outcome(detail: str = "") -> TranslatedCompareOutcome:
    return TranslatedCompareOutcome(None, None, as_dict(character_unavailable("translation_failed", detail=detail)), None)


def apply_card_metadata(comparison: JsonDict, previous: JsonDict, session_id: str, applied: JsonDict | None) -> None:
    comparison["session_id"] = session_id
    if previous.get("item_value"):
        comparison["item_value"] = previous["item_value"]
    if applied:
        comparison["applied"] = applied


def pick_compare_text_state(
    raw_text: str,
    translated: JsonDict | None,
    *,
    build_xml: str | None,
    reason: JsonDict | None,
    offline_fn: Callable[[str], object],
    recent_failure_fn: Callable[[str], str | None],
) -> CompareTextState:
    if not build_xml:
        return CompareTextState(None, None, reason, False)
    is_en = is_english_item(raw_text)
    offline = {} if is_en else as_dict(offline_fn(raw_text))
    return resolve_compare_text(raw_text, translated, is_english=is_en, offline=offline, recent_failure=recent_failure_fn(raw_text))


def card_matches_session(raw: str, previous: JsonDict | None, meta: Mapping[str, object], session_id: str) -> bool:
    if not raw or not previous:
        return False
    return meta.get("session_id") == session_id


def check_rebuild_saved(new_build: JsonDict, base_path: str | None, message: str) -> str:
    if not new_build.get("pob_xml_path") or not base_path:
        raise LocalChangeRefused("snapshot_failed", message)
    return base_path


def equip_translation_result(offline: JsonDict, fallback: JsonDict) -> JsonDict:
    if offline.get("ok"):
        return offline
    return {"ok": False, "error": offline.get("error")} if offline.get("cli_can_help") is False else fallback


def raise_equip_translation_failed(translated: JsonDict) -> None:
    detail = get_str(translated, "error").strip()
    suffix = f" ({detail})" if detail else ""
    raise LocalChangeRefused(
        "translation_failed",
        f"The item could not be translated to English for PoB2, so it was not equipped.{suffix}",
    )


def require_session_dict(session: JsonDict | None) -> JsonDict:
    if session is None:
        raise LocalChangeRefused("unknown_session", "That session does not exist.", status_code=404)
    return session


def require_engine_build_xml(loaded_build: JsonDict, engine: object, available: bool, read_xml: Callable[[JsonDict], str | None]) -> str:
    if not available:
        refuse_unavailable_engine(engine)
    build_xml = read_xml(loaded_build)
    if not build_xml:
        refuse_missing_build_xml(loaded_build)
    return as_str(build_xml)


def equip_session_memory(session: JsonDict, equipped_items: object) -> JsonDict:
    return {**get_dict(session, "character_memory"), "equipped_items": equipped_items}


def require_session_id_or_none(active_session: JsonDict | None) -> str | None:
    return as_str(active_session.get("id")) if active_session else None


def resolve_translation_fallback(translated: JsonDict | None, pob_text: str | None, fallback_text: str | None) -> str | None:
    if pob_text:
        return pob_text
    if translated and translated.get("ok"):
        return get_str(translated, "text")
    return fallback_text


def should_record_comparison(publish: bool) -> bool:
    return publish


def compare_item_or_raise(
    fn: Callable[..., object],
    raw_text: str,
    *,
    loaded_build: JsonDict | None,
    slot_override: str | None,
    pob_calc: object,
) -> JsonDict | None:
    try:
        return as_dict(fn(raw_text, loaded_build=loaded_build, slot_override=slot_override, pob_calc=pob_calc))
    except ValueError:
        return None


def prune_and_store_translation_failure(
    failures: dict[str, tuple[float, str]],
    key: str,
    *,
    now: float,
    ttl_s: float,
    result: JsonDict,
) -> None:
    if result.get("ok"):
        return
    prune_translation_failures(failures, now)
    failures[key] = (now + ttl_s, get_str(result, "error", "unknown error"))


class _OverlayHubPort(Protocol):
    @property
    def latest_comparison(self) -> JsonDict | None: ...
    @property
    def latest_comparison_raw(self) -> str: ...
    @property
    def latest_comparison_at(self) -> float | None: ...
    @property
    def latest_comparison_meta(self) -> JsonDict: ...
    def record_comparison(
        self,
        raw_text: str,
        comparison: JsonDict,
        source: str = ...,
        update: bool = ...,
        meta: JsonDict | None = ...,
    ) -> object: ...
    def publish(self, event_type: str, payload: JsonDict) -> object: ...


class _EnginePort(Protocol):
    def available(self) -> bool: ...
    def compare_item(self, build_xml: str, item_text: str) -> object: ...
    def equip_item(self, build_xml: str, item_text: str, slot: str) -> object: ...


class _StorePort(Protocol):
    def get_session(self, session_id: str, include_messages: bool = False, include_build: bool = False) -> Mapping[str, object] | None: ...
    def update_session(
        self,
        session_id: str,
        title: str | None = ...,
        character_memory: JsonDict | None = ...,
        env_key: str | None = ...,
        env_title: str | None = ...,
        loaded_build: JsonDict | None = ...,
    ) -> Mapping[str, object] | None: ...
    def get_guide(self, session: JsonDict) -> Mapping[str, object] | None: ...
    def get_squire_gear(self, session: JsonDict) -> Mapping[str, object] | None: ...


class _CompareReqPort(Protocol):
    @property
    def raw_text(self) -> str: ...
    @property
    def session_id(self) -> str | None: ...
    slot_override: str | None
    @property
    def source(self) -> str: ...
    @property
    def without_build(self) -> bool: ...


@dataclass(frozen=True)
class OverlayCtx:
    hub: _OverlayHubPort
    engine: _EnginePort
    store: _StorePort
    read_xml: Callable[[JsonDict], str | None]
    resolve_session: Callable[[str | None], JsonDict | None]
    translate_fn: Callable[[str], Awaitable[JsonDict]]
    create_task: Callable[..., asyncio.Task[None]]
    cache_xml: Callable[[str], str | None]
    rebuild_xml: Callable[[str, JsonDict], Awaitable[JsonDict]]
    add_item_value: Callable[[JsonDict, str | None], Awaitable[None]]
    memory_fn: Callable[[JsonDict], JsonDict]
    bg_tasks: set[asyncio.Task[None]]
    in_flight: dict[str, asyncio.Future[JsonDict]]
    failures: dict[str, tuple[float, str]]
    key_fn: Callable[[str], str]
    failure_ttl_s: float
    timeout_s: float
    lock: asyncio.Lock
    english_text_fn: Callable[[str], str | None]
    recent_failure_fn: Callable[[str], str | None]
    translate_shared_fn: Callable[[str], Awaitable[JsonDict]]
    dps_fn: Callable[..., Awaitable[None]]
    refresh_card_fn: Callable[[str, JsonDict, str | None, JsonDict | None], Awaitable[JsonDict | None]]
    offline_fn: Callable[[str], Mapping[str, object]]


def _require_chat_session(session_id: str | None, store: _StorePort) -> JsonDict | None:
    if not session_id:
        return None
    session = as_opt_dict(store.get_session(session_id, include_messages=False, include_build=True))
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


def _chat_compare_cb(
    session_id: str | None,
    session: JsonDict | None,
    compare_fn: Callable[[str, list[str]], Awaitable[list[JsonDict]]],
    judge_fn: Callable[[list[str]], Awaitable[list[JsonDict]]],
) -> Callable[[list[str]], Awaitable[list[JsonDict]]]:
    if session_id and session and session.get("loaded_build"):
        def _compare_cb(texts: list[str]) -> Awaitable[list[JsonDict]]:
            return compare_fn(session_id, texts)

        return _compare_cb
    return judge_fn


def _chat_guide_text(store: _StorePort, session: JsonDict | None, squire_build: JsonDict | None, chat_build: JsonDict | None) -> str:
    if session is None:
        return ""
    return format_guide_context(as_opt_dict(store.get_guide(session)), chat_guide_build(squire_build, chat_build))


async def prepare_chat_turn(
    session_id: str | None,
    loaded_build: JsonDict | None,
    server: object,
    *,
    store: _StorePort,
    enrich_fn: Callable[[JsonDict | None], Awaitable[JsonDict | None]],
    chat_build_fn: Callable[[JsonDict | None, JsonDict | None], JsonDict | None],
    compare_fn: Callable[[str, list[str]], Awaitable[list[JsonDict]]],
    judge_fn: Callable[[list[str]], Awaitable[list[JsonDict]]],
) -> tuple[
    JsonDict | None,
    str | None,
    Callable[[list[str]], Awaitable[list[JsonDict]]],
    dict[str, dict[str, object]],
    list[dict[str, object]],
    str,
]:
    session = _require_chat_session(session_id, store)
    chat_build = await enrich_fn(chat_build_fn(loaded_build, session))
    compare_items = _chat_compare_cb(session_id, session, compare_fn, judge_fn)
    raw_squire = as_opt_dict(store.get_squire_gear(session)) if session else None
    squire_build = get_opt_dict(session, "loaded_build") or chat_build
    guide_block = _chat_guide_text(store, session, squire_build, chat_build)
    return chat_build, chat_api_base_url(server), compare_items, merge_squire_gear(squire_build, raw_squire), merge_squire_skills(squire_build, raw_squire), guide_block


def _forget_translation(in_flight: dict[str, asyncio.Future[JsonDict]], key: str, done: asyncio.Future[JsonDict]) -> None:
    if in_flight.get(key) is done:
        in_flight.pop(key, None)
    if not done.cancelled():
        done.exception()


def _start_or_reuse_translation(ctx: OverlayCtx, key: str, raw_text: str) -> asyncio.Future[JsonDict]:
    existing = ctx.in_flight.get(key)
    if existing is not None and not existing.done():
        return existing
    task: asyncio.Future[JsonDict] = asyncio.ensure_future(ctx.translate_fn(raw_text))
    ctx.in_flight[key] = task
    task.add_done_callback(lambda done: _forget_translation(ctx.in_flight, key, done))
    return task


async def run_translate_item_shared(raw_text: str, ctx: OverlayCtx) -> JsonDict:
    failed = ctx.recent_failure_fn(raw_text)
    if failed:
        return {"ok": False, "error": failed}
    key = ctx.key_fn(raw_text)
    task = _start_or_reuse_translation(ctx, key, raw_text)
    result: JsonDict
    try:
        result = as_dict(await asyncio.wait_for(asyncio.shield(task), timeout=ctx.timeout_s))
    except TimeoutError:
        result = {"ok": False, "error": f"The AI CLI did not finish within {int(ctx.timeout_s)} s."}
    except TRANSLATION_ERRORS as exc:
        logger.warning("Item translation failed: %s", exc)
        result = {"ok": False, "error": "The translation crashed; see the backend log."}
    prune_and_store_translation_failure(ctx.failures, key, now=time.monotonic(), ttl_s=ctx.failure_ttl_s, result=result)
    return result


async def _run_translated_compare(ctx: OverlayCtx, build_xml: str, raw_text: str) -> TranslatedCompareOutcome:
    try:
        translated = await ctx.translate_shared_fn(raw_text)
        if not translated.get("ok"):
            return translated_error_outcome(get_str(translated, "error"))
        text = get_str(translated, "text")
        pob_calc = await asyncio.to_thread(ctx.engine.compare_item, build_xml, text)
        reason = None if pob_calc else engine_failure_reason(ctx.engine)
        return TranslatedCompareOutcome(text, pob_calc, reason, translation_info(translated))
    except TRANSLATED_DPS_ERRORS as exc:
        logger.warning("Translated character DPS failed: %s", exc)
        return translated_error_outcome()


def _record_translated_comparison(
    ctx: OverlayCtx,
    req: _CompareReqPort,
    raw_text: str,
    *,
    comparison: JsonDict,
    outcome: TranslatedCompareOutcome,
) -> None:
    if ctx.hub.latest_comparison_raw != raw_text:
        return
    comparison["session_id"] = ctx.hub.latest_comparison_meta.get("session_id")
    meta: JsonDict | None = {"pob_text": outcome.translated_text} if outcome.pob_calc else None
    ctx.hub.record_comparison(raw_text, comparison, source=req.source, update=True, meta=meta)


async def run_translated_dps(
    req: _CompareReqPort,
    loaded_build: JsonDict | None,
    build_xml: str,
    raw_text: str,
    *,
    stamp: float | None,
    ctx: OverlayCtx,
) -> None:
    outcome = await _run_translated_compare(ctx, build_xml, raw_text)
    if comparison_is_stale(ctx.hub.latest_comparison_raw, ctx.hub.latest_comparison_at, raw_text, stamp):
        return
    comparison = compare_item_or_raise(compare_item_against_build, raw_text, loaded_build=loaded_build, slot_override=req.slot_override, pob_calc=outcome.pob_calc)
    if comparison is None:
        return
    annotate_comparison(comparison, outcome.reason, outcome.translation)
    text_for_value = outcome.translated_text if outcome.translation else None
    await ctx.add_item_value(comparison, text_for_value)
    _record_translated_comparison(ctx, req, raw_text, comparison=comparison, outcome=outcome)


def _check_compare_session(session_id: str | None, store: _StorePort) -> None:
    if session_id and not store.get_session(session_id, include_messages=False, include_build=False):
        raise HTTPException(status_code=404, detail="That session does not exist.")


def _validate_compare_req(req: _CompareReqPort, store: _StorePort) -> None:
    if not looks_like_item_copy(req.raw_text):
        raise HTTPException(status_code=400, detail=NOT_AN_ITEM_MESSAGE)
    req.slot_override = normalise_slot(req.slot_override) or req.slot_override
    _check_compare_session(req.session_id, store)


async def _eval_pob_calc(ctx: OverlayCtx, build_xml: str | None, state: CompareTextState) -> tuple[object, JsonDict | None]:
    if not build_xml or not state.pob_text:
        return None, state.reason
    pob_calc = await asyncio.to_thread(ctx.engine.compare_item, build_xml, state.pob_text)
    return pob_calc, state.reason if pob_calc else engine_failure_reason(ctx.engine)


def _record_and_schedule(ctx: OverlayCtx, req: _CompareReqPort, *, loaded_build: JsonDict | None, build_xml: str | None, comparison: JsonDict, sid: str | None, state: CompareTextState, pob_calc: object, publish: bool) -> None:
    pending = mark_pending_state(comparison, pending=state.pending, publish=publish, timeout_s=int(ctx.timeout_s))
    if publish:
        ctx.hub.record_comparison(req.raw_text, comparison, source=req.source, meta=compare_meta(sid, pob_text=state.pob_text, pob_calc=pob_calc, slot_override=req.slot_override, comparison=comparison))
    if pending and build_xml:
        task = ctx.create_task(ctx.dps_fn(req, loaded_build, build_xml, req.raw_text, ctx.hub.latest_comparison_at))
        ctx.bg_tasks.add(task)
        task.add_done_callback(ctx.bg_tasks.discard)


async def run_compare_item(
    req: _CompareReqPort,
    *,
    publish: bool,
    translated: JsonDict | None,
    ctx: OverlayCtx,
) -> JsonDict:
    _validate_compare_req(req, ctx.store)
    active_session = None if req.without_build else ctx.resolve_session(req.session_id)
    loaded_build = get_opt_dict(active_session, "loaded_build")
    build_xml, reason = prepare_comparison_context(loaded_build, engine=ctx.engine, available=bool(ctx.engine.available()), read_xml=ctx.read_xml)
    state = pick_compare_text_state(req.raw_text, translated, build_xml=build_xml, reason=reason, offline_fn=ctx.offline_fn, recent_failure_fn=ctx.recent_failure_fn)
    pob_calc, reason = await _eval_pob_calc(ctx, build_xml, state)
    try:
        comparison = as_dict(
            compare_item_against_build(
                req.raw_text,
                loaded_build=loaded_build,
                slot_override=req.slot_override,
                pob_calc=as_opt_dict(pob_calc),
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    annotate_comparison(comparison, reason, state.translation)
    known_en = resolve_translation_fallback(translated, state.pob_text, None)
    await ctx.add_item_value(comparison, known_en if known_en is not None else ctx.english_text_fn(req.raw_text))
    sid = require_session_id_or_none(active_session)
    comparison["session_id"] = sid
    _record_and_schedule(ctx, req, loaded_build=loaded_build, build_xml=build_xml, comparison=comparison, sid=sid, state=state, pob_calc=pob_calc, publish=publish)
    return {"session_id": sid, "comparison": comparison}


async def _card_pob_calc(ctx: OverlayCtx, prev: JsonDict, build_xml: str | None, pob_text: str) -> tuple[object, JsonDict | None]:
    if not pob_text or not build_xml:
        return None, get_opt_dict(prev, "character_unavailable")
    pob_calc = await asyncio.to_thread(ctx.engine.compare_item, build_xml, pob_text)
    return pob_calc, None if pob_calc else engine_failure_reason(ctx.engine)


async def run_refresh_card(
    session_id: str,
    build: JsonDict,
    build_xml: str | None,
    applied: JsonDict | None,
    *,
    ctx: OverlayCtx,
) -> JsonDict | None:
    raw, previous, meta = ctx.hub.latest_comparison_raw, ctx.hub.latest_comparison, ctx.hub.latest_comparison_meta
    if not card_matches_session(raw, previous, meta, session_id):
        return None
    prev = as_dict(previous)
    pob_calc, reason = await _card_pob_calc(ctx, prev, build_xml, get_str(meta, "pob_text"))
    comparison = compare_item_or_raise(compare_item_against_build, raw, loaded_build=build, slot_override=get_str(prev, "matched_slot") or None, pob_calc=pob_calc)
    if comparison is None:
        return None
    annotate_comparison(comparison, reason, get_opt_dict(prev, "translation"))
    apply_card_metadata(comparison, prev, session_id, applied)
    ctx.hub.record_comparison(raw, comparison, update=True, meta={"applied": applied})
    return comparison


async def _translate_equip_text(raw_text: str, ctx: OverlayCtx) -> str:
    offline = as_dict(ctx.offline_fn(raw_text))
    skip_cli = bool(offline.get("ok")) or offline.get("cli_can_help") is False
    fallback: JsonDict = {} if skip_cli else await ctx.translate_shared_fn(raw_text)
    translated = equip_translation_result(offline, fallback)
    if translated.get("ok"):
        return get_str(translated, "text")
    raise_equip_translation_failed(translated)
    return ""


async def _pob_text_for_equip_ctx(raw_text: str, ctx: OverlayCtx) -> str:
    if is_english_item(raw_text):
        return raw_text
    cached = cached_pob_text_for_equip(ctx.hub.latest_comparison_meta, ctx.hub.latest_comparison_raw, raw_text)
    if cached:
        return cached
    return await _translate_equip_text(raw_text, ctx)


async def _exec_engine_equip(ctx: OverlayCtx, build_xml: str, raw_text: str, active_pob_slot: str) -> JsonDict:
    pob_text = await _pob_text_for_equip_ctx(raw_text, ctx)
    result = as_opt_dict(await asyncio.to_thread(ctx.engine.equip_item, build_xml, pob_text, active_pob_slot))
    if not result or not result.get("xml"):
        raise_equip_failed(ctx.engine)
    return as_dict(result)


async def run_equip_item(session_id: str, raw_text: str, slot: str, *, ctx: OverlayCtx) -> JsonDict:
    if not looks_like_item_copy(raw_text):
        raise LocalChangeRefused("not_an_item", "Nothing was equipped. " + NOT_AN_ITEM_MESSAGE, status_code=400)
    target = make_equip_target(session_id, raw_text, slot)
    async with ctx.lock:
        session = as_opt_dict(ctx.store.get_session(session_id, include_messages=False, include_build=True))
        loaded_build = check_equip_session(session, ctx.hub.latest_comparison_meta, ctx.hub.latest_comparison_raw, target)
        build_xml = require_engine_build_xml(loaded_build, ctx.engine, bool(ctx.engine.available()), ctx.read_xml)
        build_slot, active_pob_slot = active_weapon_slot(first_variant(loaded_build), target.paperdoll_slot, target.pob_slot)
        res = await _exec_engine_equip(ctx, build_xml, raw_text, active_pob_slot)
        new_xml = get_str(res, "xml")
        new_build = as_dict(await ctx.rebuild_xml(new_xml, with_pob_item_names(loaded_build)))
        base_path = check_rebuild_saved(new_build, base_xml_path_for_equip(loaded_build, build_xml, ctx.cache_xml), "The updated build could not be saved, so nothing was changed.")
        change = finalize_equipped_build(new_build, loaded_build=loaded_build, target=target, active_pob_slot=active_pob_slot, build_slot=build_slot, result=res, base_path=base_path)
        ctx.store.update_session(session_id, character_memory=equip_session_memory(as_dict(session), ctx.memory_fn(new_build)["equipped_items"]), loaded_build=new_build)
        comparison = await ctx.refresh_card_fn(session_id, new_build, new_xml, change)
        ctx.hub.publish("build_updated", {"session_id": session_id, "local_changes": as_list(new_build.get("local_changes"))})
        return build_equip_response(session_id, EquipResultData(change, res, comparison, new_build))


async def run_undo_changes(session_id: str, *, ctx: OverlayCtx) -> JsonDict:
    async with ctx.lock:
        session = as_opt_dict(ctx.store.get_session(session_id, include_messages=False, include_build=True))
        loaded_build, changes, base_xml = check_undo_session(session)
        restored = as_dict(await ctx.rebuild_xml(base_xml, loaded_build))
        check_rebuild_saved(restored, "ok", "The original build could not be restored.")
        ctx.store.update_session(session_id, character_memory=equip_session_memory(as_dict(session), ctx.memory_fn(restored)["equipped_items"]), loaded_build=restored)
        comparison = await ctx.refresh_card_fn(session_id, restored, base_xml, None)
        ctx.hub.publish("build_updated", {"session_id": session_id, "local_changes": as_list(restored.get("local_changes"))})
        return build_undo_response(session_id, undone=len(changes), comparison=comparison, restored=restored)
