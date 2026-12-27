from __future__ import annotations

import ctypes
import json
import logging
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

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
    WIN32_ERRORS,
    JsonDict,
    LocalChangeRefused,
    as_dict,
    as_dict_list,
    as_float,
    as_int,
    as_list,
    as_str,
    as_str_dict_map,
    get_dict,
    get_opt_dict,
    get_str,
)
from app.item_compare import SLOT_LABELS, character_unavailable, normalise_slot
from app.item_parser import parse_single_item
from app.item_translate import is_english_item
from app.pob_parser import POB_SLOT_MAP, read_build_xml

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


def prepare_comparison_context(
    loaded_build: JsonDict | None,
    *,
    engine: object,
    available: bool,
    read_xml: Callable[[JsonDict], str | None] | None = None,
) -> tuple[str | None, JsonDict | None]:
    if not loaded_build or not available:
        reason = as_dict(character_unavailable("no_build")) if not loaded_build else engine_unavailable_reason(engine)
        return None, reason
    reader = read_xml or read_build_xml
    build_xml = reader(loaded_build)
    if not build_xml:
        return None, as_dict(character_unavailable(missing_build_xml_code(loaded_build)))
    return as_str(build_xml), None


def is_safe_trade_url(url: str) -> bool:
    link = urlsplit(url)
    if link.scheme != "https" or link.netloc != "www.pathofexile.com":
        return False
    return link.path.startswith("/trade2/")
