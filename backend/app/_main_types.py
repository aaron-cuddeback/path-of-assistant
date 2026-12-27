from __future__ import annotations

import subprocess
import webbrowser
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from typing import Protocol, TypeGuard

import httpx

from app.pob_engine import PobEngineError

JsonDict = dict[str, object]
JsonList = list[object]

POLL_ERRORS: tuple[type[Exception], ...] = (OSError, ValueError, KeyError, TypeError, RuntimeError)
POB_IMPORT_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    RuntimeError,
    ET.ParseError,
    httpx.HTTPError,
)
MOBALYTICS_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    RuntimeError,
    httpx.HTTPError,
)
SKILL_DETAIL_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    KeyError,
    LookupError,
    TypeError,
    RuntimeError,
    PobEngineError,
)
CHAT_TURN_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    KeyError,
    LookupError,
    TypeError,
    RuntimeError,
    httpx.HTTPError,
    PobEngineError,
)
TRANSLATION_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    RuntimeError,
    httpx.HTTPError,
    TimeoutError,
)
ITEM_VALUE_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    RuntimeError,
    PobEngineError,
)
TRANSLATED_DPS_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    RuntimeError,
    httpx.HTTPError,
    TimeoutError,
    PobEngineError,
)
CARD_REFRESH_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    RuntimeError,
    PobEngineError,
)
OVERLAY_SETTINGS_ERRORS: tuple[type[Exception], ...] = (OSError, ValueError, KeyError, TypeError)
WIN32_ERRORS: tuple[type[Exception], ...] = (OSError, AttributeError, TypeError, ValueError)
BROWSER_ERRORS: tuple[type[Exception], ...] = (OSError, webbrowser.Error, ValueError, RuntimeError)
OVERLAY_LAUNCH_ERRORS: tuple[type[Exception], ...] = (OSError, ValueError, subprocess.SubprocessError)


class LocalChangeRefused(Exception):
    """An equip / undo that was not carried out. ``message`` is plain English for the user."""

    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code

    def as_result(self) -> JsonDict:
        return {"ok": False, "error": self.code, "message": self.message}


class SessionStoreProtocol(Protocol):
    def list_sessions(self) -> list[dict[str, object]]: ...
    def get_session(
        self,
        session_id: str,
        include_messages: bool = False,
        include_build: bool = False,
    ) -> dict[str, object] | None: ...
    def create_session(
        self,
        *,
        title: str = ...,
        character_memory: dict[str, object] | None = ...,
        env_key: str = ...,
        env_title: str = ...,
        loaded_build: dict[str, object] | None = ...,
    ) -> dict[str, object]: ...
    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = ...,
        character_memory: dict[str, object] | None = ...,
        env_key: str | None = ...,
        env_title: str | None = ...,
        loaded_build: dict[str, object] | None = ...,
    ) -> dict[str, object] | None: ...
    def get_guide(self, session: dict[str, object]) -> dict[str, object] | None: ...
    def set_guide(self, session: dict[str, object], guide: dict[str, object] | None) -> None: ...


def is_obj_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def is_obj_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def is_obj_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(value, tuple)


def as_dict(value: object) -> JsonDict:
    if not is_obj_mapping(value):
        return {}
    out: JsonDict = {}
    for key, item in value.items():
        if isinstance(key, str):
            out[key] = item
    return out


def as_opt_dict(value: object) -> JsonDict | None:
    if not is_obj_mapping(value):
        return None
    return as_dict(value)


def as_list(value: object) -> JsonList:
    if is_obj_list(value):
        return list(value)
    if is_obj_tuple(value):
        return list(value)
    return []


def as_dict_list(value: object) -> list[JsonDict]:
    items = as_list(value)
    return [as_dict(item) for item in items if is_obj_mapping(item)]


def as_str_list(value: object) -> list[str]:
    return [item for item in as_list(value) if isinstance(item, str)]


def as_str(value: object, default: str = "") -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return default
    return str(value)


def _parse_int_str(raw: str, default: int) -> int:
    try:
        return int(raw)
    except ValueError:
        return default


def as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    return _parse_int_str(value, default) if isinstance(value, str) else default


def _parse_float_str(raw: str, default: float) -> float:
    try:
        return float(raw)
    except ValueError:
        return default


def as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    return _parse_float_str(value, default) if isinstance(value, str) else default


def as_bool(value: object) -> bool:
    return bool(value)


def first_variant(build: object) -> JsonDict:
    variants = as_list(as_dict(build).get("variants"))
    if not variants:
        return {}
    return as_dict(variants[0])


def _filter_str_dict(inner: JsonDict) -> dict[str, str]:
    return {key: val for key, val in inner.items() if isinstance(val, str)}


def as_str_dict_map(value: object) -> dict[str, dict[str, str]]:
    outer = as_dict(value)
    result: dict[str, dict[str, str]] = {}
    for outer_key, outer_val in outer.items():
        inner = as_opt_dict(outer_val)
        if inner is not None:
            result[outer_key] = _filter_str_dict(inner)
    return result


def get_str(mapping: object, key: str, default: str = "") -> str:
    return as_str(as_dict(mapping).get(key), default)


def get_dict(mapping: object, key: str) -> JsonDict:
    return as_dict(as_dict(mapping).get(key))


def get_list(mapping: object, key: str) -> JsonList:
    return as_list(as_dict(mapping).get(key))


def get_opt_dict(mapping: object, key: str) -> JsonDict | None:
    return as_opt_dict(as_dict(mapping).get(key))


def get_bool(mapping: object, key: str) -> bool:
    return as_bool(as_dict(mapping).get(key))
