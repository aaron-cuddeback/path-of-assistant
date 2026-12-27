from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from app._main_types import (
    JsonDict,
    SessionStoreProtocol,
    as_dict,
    as_dict_list,
    as_float,
    as_list,
    as_opt_dict,
    as_str,
    first_variant,
    get_dict,
    get_list,
    get_opt_dict,
    get_str,
    is_obj_list,
)
from app.item_compare import character_unavailable, items_in_use
from app.pob_parser import passives_in_use, read_build_xml, reuse_icons

_AUTOMATIC_TITLE = re.compile(r"(.+) — (Character|New Chat|Chat 1)")
_BUILD_LEVEL = re.compile(r" \(Lv \d+\)$")
_POB2_KEYS = ("pob_stats", "pob_config", "pob_xml_path", "local_file")
_SNAPSHOT_SKILL_KEYS = ("main_skill", "auto_main_skill")
_STRIPPED_SNAPSHOT_KEYS = frozenset({"pob_xml_path", "pob_skill_details"})


def is_pob2_build(loaded_build: Mapping[str, object]) -> bool:
    """True for a build imported from PoB2, False for e.g. Mobalytics."""
    if any(key in loaded_build for key in _POB2_KEYS):
        return True
    return get_str(loaded_build, "url").startswith("pob2")


def missing_build_xml_code(loaded_build: Mapping[str, object] | None) -> str:
    if not loaded_build:
        return "no_build"
    return "no_pob2_snapshot" if is_pob2_build(loaded_build) else "not_pob2_build"


def unavailable_message(code: str) -> str:
    return get_str(character_unavailable(code), "message")


def _raw_unavailable_dict(engine: object) -> JsonDict:
    fn = getattr(engine, "unavailable_reason", None)
    raw_why = fn() if callable(fn) else None
    return as_dict(raw_why) if raw_why else {"code": "pob2_not_installed"}


def engine_unavailable_reason(engine: object) -> JsonDict:
    why = _raw_unavailable_dict(engine)
    code = get_str(why, "code", "pob2_not_installed")
    detail = get_str(why, "error") or None
    retry = why.get("retry_in_s")
    retry_val = as_float(retry) if retry is not None else None
    return as_dict(character_unavailable(code, detail=detail, retry_in_s=retry_val))


def engine_last_error(engine: object) -> str:
    return as_str(getattr(engine, "last_error", "")).strip()


def _format_equipped_item(item: Mapping[str, object]) -> JsonDict:
    return {
        "name": get_str(item, "name"),
        "base_type": get_str(item, "item_class"),
        "rarity": get_str(item, "rarity"),
        "mods": get_list(item, "modifiers")[:6],
    }


def _name_of_entry(entry: Mapping[str, object]) -> str:
    return get_str(entry, "name")


def _skill_names(variant: JsonDict) -> list[str]:
    return list(map(_name_of_entry, as_dict_list(variant.get("skills"))[:6]))


def _passive_names(passives: JsonDict) -> list[str]:
    keystones = list(map(_name_of_entry, as_dict_list(passives_in_use(passives, "keystones"))))
    notables = list(map(_name_of_entry, as_dict_list(passives_in_use(passives, "notables"))[:20]))
    return keystones + notables


def character_memory_from_build(build: Mapping[str, object]) -> JsonDict:
    """Character memory derived from a PoB2 build."""
    v0 = first_variant(build)
    passives = get_dict(v0, "passives")
    level = build.get("level")
    return {
        "class_name": get_str(build, "class_name"),
        "ascendancy": get_str(build, "ascendancy"),
        "level_or_stage": f"Lv {level}" if level else "",
        "main_skills": _skill_names(v0),
        "equipped_items": list(map(_format_equipped_item, as_dict_list(items_in_use(v0)))),
        "passive_nodes": _passive_names(passives),
        "notes": get_str(build, "guide_notes"),
    }


def notes_after_sync(notes: str, old_build: Mapping[str, object] | None, new_build: Mapping[str, object]) -> str:
    """Keep player-written notes; let copied PoB2 notes follow PoB2."""
    current = (notes or "").strip()
    copied = get_str(old_build, "guide_notes").strip()
    if current and current != copied:
        return notes
    return get_str(new_build, "guide_notes")


def _newest_session_id_for_url(env_key: str, store: SessionStoreProtocol) -> str | None:
    sessions = store.list_sessions()
    for session in sessions:
        if get_str(session, "env_key") == env_key:
            return get_str(session, "id") or None
    return None


def _reuse_icons_from_session(build: JsonDict, known_id: str | None, store: SessionStoreProtocol) -> None:
    if not known_id:
        return
    known = store.get_session(known_id, include_messages=False, include_build=True)
    known_build = get_opt_dict(known, "loaded_build")
    if known_build is not None:
        reuse_icons(build, known_build)


def keep_known_icons(build: JsonDict, session_id: str | None, *, store: SessionStoreProtocol) -> None:
    """Reuse icons from the open chat, else from the newest chat on this build."""
    newest = _newest_session_id_for_url(get_str(build, "url"), store)
    _reuse_icons_from_session(build, session_id, store)
    _reuse_icons_from_session(build, newest, store)


def session_local_changes(session_id: str | None, *, store: SessionStoreProtocol) -> list[JsonDict]:
    if not session_id:
        return []
    session = store.get_session(session_id, include_messages=False, include_build=True)
    loaded = get_dict(session, "loaded_build")
    return as_dict_list(loaded.get("local_changes"))


def _is_empty_general_session(session: JsonDict | None) -> bool:
    if session is None or get_str(session, "env_key") != "general":
        return False
    return len(get_list(session, "messages")) == 0


def _same_pob_character(current: JsonDict, build: Mapping[str, object]) -> bool:
    character = build.get("pob_character")
    if not character:
        return False
    return get_dict(current, "loaded_build").get("pob_character") == character


def _matches_synced_character(current: JsonDict, build: Mapping[str, object], env_key: str) -> bool:
    if get_str(current, "env_key") == env_key or _same_pob_character(current, build):
        return True
    return _is_empty_general_session(current)


def _fallback_synced_session(env_key: str, store: SessionStoreProtocol) -> JsonDict | None:
    other_id = _newest_session_id_for_url(env_key, store)
    if other_id is None or session_local_changes(other_id, store=store):
        return None
    return as_opt_dict(store.get_session(other_id, include_messages=False, include_build=False))


def session_for_synced_build(
    session_id: str | None,
    build: Mapping[str, object],
    *,
    store: SessionStoreProtocol,
) -> JsonDict | None:
    """Return the session a local PoB2 sync updates in place, or None for a new one."""
    if not session_id:
        return None
    env_key = get_str(build, "url")
    current = as_opt_dict(store.get_session(session_id, include_messages=True, include_build=True))
    if current is not None and _matches_synced_character(current, build, env_key):
        return current
    return _fallback_synced_session(env_key, store)


def synced_title(title: str, old_env_title: str, env_title: str) -> str:
    """Automatic titles follow the build; user titles are kept."""
    match = _AUTOMATIC_TITLE.fullmatch(title)
    if match is None:
        return title
    if _BUILD_LEVEL.sub("", match[1]) != _BUILD_LEVEL.sub("", old_env_title):
        return title
    return f"{env_title} — {match[2]}"


def _carry_guide_across_keys(
    existing: JsonDict,
    updated: JsonDict,
    *,
    store: SessionStoreProtocol,
) -> None:
    guide = store.get_guide(existing)
    if guide and not store.get_guide(updated):
        store.set_guide(updated, guide)


def update_synced_session(
    existing: JsonDict,
    *,
    build: JsonDict,
    mem: JsonDict,
    store: SessionStoreProtocol,
) -> tuple[JsonDict | None, int]:
    env_key = get_str(build, "url")
    env_title = get_str(build, "title")
    existing_id = get_str(existing, "id")
    old = as_dict(store.get_session(existing_id, include_messages=False, include_build=True))
    old_mem = get_dict(existing, "character_memory")
    merged_notes = notes_after_sync(get_str(old_mem, "notes"), get_opt_dict(old, "loaded_build"), build)
    merged_mem: JsonDict = {**old_mem, **mem, "notes": merged_notes}
    replaced = len(session_local_changes(existing_id, store=store))
    updated = as_opt_dict(
        store.update_session(
            existing_id,
            title=synced_title(get_str(existing, "title"), get_str(existing, "env_title"), env_title),
            character_memory=merged_mem,
            env_key=env_key,
            env_title=env_title,
            loaded_build=build,
        )
    )
    if updated is not None and get_str(existing, "env_key") != env_key:
        _carry_guide_across_keys(existing, updated, store=store)
    return updated, replaced


def _create_mobalytics_session(
    store: SessionStoreProtocol,
    build: JsonDict,
    suffix: str,
) -> JsonDict:
    env_title = get_str(build, "title")
    return as_dict(
        store.create_session(
            title=f"{env_title} — {suffix}",
            env_key=get_str(build, "url"),
            env_title=env_title,
            loaded_build=build,
        )
    )


def save_mobalytics_session(
    session_id: str | None,
    build: JsonDict,
    *,
    store: SessionStoreProtocol,
) -> JsonDict | None:
    if not session_id:
        return _create_mobalytics_session(store, build, "Chat 1")
    existing = as_opt_dict(store.get_session(session_id, include_messages=True, include_build=False))
    if not _is_empty_general_session(existing):
        return _create_mobalytics_session(store, build, "New Chat")
    env_title = get_str(build, "title")
    return as_opt_dict(
        store.update_session(
            session_id,
            title=f"{env_title} — Chat 1",
            env_key=get_str(build, "url"),
            env_title=env_title,
            loaded_build=build,
        )
    )


def _single_variant_dict(build: Mapping[str, object]) -> JsonDict | None:
    raw_variants = build.get("variants")
    if not is_obj_list(raw_variants) or len(raw_variants) != 1:
        return None
    return as_opt_dict(raw_variants[0])


def _has_selected_passives(variant: JsonDict) -> bool:
    return bool(get_dict(variant, "passives").get("selected_ids"))


def _first_stored_variant(stored: Mapping[str, object]) -> JsonDict:
    stored_variants = as_list(stored.get("variants"))
    return as_dict(stored_variants[0]) if stored_variants else {}


def overlay_build_from_session(build: Mapping[str, object], stored: Mapping[str, object]) -> JsonDict:
    """Use the session's full first variant when the client sent the overlay's reduced copy."""
    first = _single_variant_dict(build)
    if first is None or _has_selected_passives(first):
        return as_dict(build)
    stored_first = _first_stored_variant(stored)
    if not _has_selected_passives(stored_first):
        return as_dict(build)
    return {**as_dict(stored), "variants": [stored_first]}


def _attach_snapshot_fields(build: JsonDict, stored: JsonDict) -> None:
    build["pob_xml_path"] = stored["pob_xml_path"]
    for key in _SNAPSHOT_SKILL_KEYS:
        build.pop(key, None)
        if stored.get(key):
            build[key] = stored[key]
    if stored.get("local_item_names"):
        build.setdefault("local_item_names", stored["local_item_names"])


def _strip_snapshot_keys(loaded_build: Mapping[str, object]) -> JsonDict:
    out: JsonDict = {}
    for key, val in as_dict(loaded_build).items():
        if key not in _STRIPPED_SNAPSHOT_KEYS:
            out[key] = val
    return out


def _merge_stored_snapshot(build: JsonDict, stored: JsonDict) -> JsonDict:
    if not stored or stored.get("url") != build.get("url"):
        return build
    merged = overlay_build_from_session(build, stored)
    if stored.get("pob_xml_path"):
        _attach_snapshot_fields(merged, stored)
    return merged


def chat_build_with_snapshot(
    loaded_build: Mapping[str, object] | None,
    session: Mapping[str, object] | None,
) -> JsonDict | None:
    """Attach the session's trusted PoB2 XML snapshot path to a chat turn's build."""
    if loaded_build is None:
        return None
    if not loaded_build:
        return as_dict(loaded_build)
    return _merge_stored_snapshot(_strip_snapshot_keys(loaded_build), get_dict(session, "loaded_build"))


def _non_empty_id(session: JsonDict) -> str | None:
    sid = get_str(session, "id")
    return sid if sid else None


def _pick_overlay_fallback_id(sessions: list[JsonDict]) -> str | None:
    for session in sessions:
        if session.get("has_build"):
            return _non_empty_id(session)
    return _non_empty_id(sessions[0]) if sessions else None


def _lookup_overlay_session(session_id: str | None, store: SessionStoreProtocol) -> JsonDict | None:
    if not session_id:
        return None
    return as_opt_dict(store.get_session(session_id, include_messages=False, include_build=True))


def resolve_active_overlay_session(
    session_id: str | None,
    *,
    store: SessionStoreProtocol,
) -> JsonDict | None:
    """Resolve the requested session or fall back to the newest build session."""
    direct = _lookup_overlay_session(session_id, store)
    if direct is not None:
        return direct
    sessions = list(map(as_dict, store.list_sessions()))
    return _lookup_overlay_session(_pick_overlay_fallback_id(sessions), store)


def _first_non_empty(*values: str) -> str:
    for val in values:
        if val:
            return val
    return ""


def overlay_build_summary(active_session: JsonDict | None) -> JsonDict | None:
    lb = get_opt_dict(active_session, "loaded_build")
    if not lb:
        return None
    v0 = first_variant(lb)
    passives = get_dict(v0, "passives")
    mem = get_dict(active_session, "character_memory")
    return {
        "title": _first_non_empty(get_str(lb, "title"), get_str(active_session, "env_title"), "Loaded Build"),
        "url": get_str(lb, "url"),
        "class_name": _first_non_empty(get_str(lb, "class_name"), get_str(mem, "class_name")),
        "ascendancy": _first_non_empty(get_str(lb, "ascendancy"), get_str(mem, "ascendancy")),
        "level": lb.get("level"),
        "pob_stats": get_dict(lb, "pob_stats"),
        "pob_config": get_dict(lb, "pob_config"),
        "guide_notes": get_str(lb, "guide_notes"),
        "items": get_list(v0, "items"),
        "swap_items": get_list(v0, "swap_items"),
        "skills": get_list(v0, "skills"),
        "keystones": passives_in_use(passives, "keystones"),
        "notables": as_list(passives_in_use(passives, "notables"))[:16],
        "local_changes": get_list(lb, "local_changes"),
    }


def overlay_session_summary(active_session: JsonDict | None) -> JsonDict | None:
    if active_session is None:
        return None
    return {
        "id": active_session.get("id"),
        "title": active_session.get("title"),
        "env_key": active_session.get("env_key"),
        "env_title": active_session.get("env_title"),
        "character_memory": active_session.get("character_memory"),
    }


def read_session_build_xml(
    loaded_build: Mapping[str, object] | None,
    *,
    read_xml: Callable[[JsonDict], str | None] | None = None,
) -> str | None:
    if not loaded_build:
        return None
    reader = read_xml or read_build_xml
    xml = reader(as_dict(loaded_build))
    return as_str(xml) if xml else None


def link_url_or_none(link: Mapping[str, object]) -> str | None:
    if link.get("unresolved"):
        return None
    val = link.get("url")
    return val if isinstance(val, str) else None
