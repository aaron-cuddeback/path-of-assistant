"""Strict runtime narrowing and XML lookup helpers for PoB2 parser modules."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from typing import TypeGuard


def is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def is_obj_mapping(val: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(val, Mapping)


def is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def is_obj_tuple(val: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(val, tuple)


def is_obj_seq(val: object) -> TypeGuard[Sequence[object]]:
    return isinstance(val, Sequence) and not isinstance(val, (str, bytes, bytearray))


def is_str_dict(val: object) -> TypeGuard[dict[str, object]]:
    return is_obj_dict(val) and all(isinstance(k, str) for k in val)


def as_dict(val: object) -> dict[str, object]:
    if not is_obj_mapping(val):
        return {}
    return {k: v for k, v in val.items() if isinstance(k, str)}


def as_opt_dict(val: object) -> dict[str, object] | None:
    if not is_obj_mapping(val):
        return None
    return {k: v for k, v in val.items() if isinstance(k, str)}


def as_list(val: object) -> list[object]:
    if not is_obj_seq(val):
        return []
    return list(val)


def as_dict_list(val: object) -> list[dict[str, object]]:
    return [as_dict(item) for item in as_list(val) if is_obj_mapping(item)]


def as_str(val: object, default: str = "") -> str:
    if isinstance(val, str):
        return val
    return default if val is None else str(val)


def as_str_list(val: object) -> list[str]:
    return [str(item) for item in as_list(val)]


def as_opt_number(val: object) -> int | float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, str):
        return to_number(val)
    return None


def as_float(val: object) -> float | None:
    num = as_opt_number(val)
    return float(num) if num is not None else None


def to_number(raw: str | None) -> int | float | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    # PoB2 writes "inf" for e.g. the max chaos hit of an immune build; JSON has no inf or NaN
    if not math.isfinite(val):
        return None
    return int(val) if val.is_integer() else round(val, 2)


def active_child_set(parent: ET.Element, tag: str, active_id: str | None) -> ET.Element | None:
    children = parent.findall(tag)
    if not children:
        return None
    if active_id:
        for child in children:
            if child.attrib.get("id") == active_id:
                return child
    return children[0]


def csv_digit_ids(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip().isdigit()]


def dict_of_str_lists(val: object) -> dict[str, list[str]]:
    raw_map = as_dict(val)
    out: dict[str, list[str]] = {}
    for key, entry in raw_map.items():
        if is_obj_list(entry) and entry:
            out[key] = [str(item) for item in entry]
    return out


def first_dict_item(val: object) -> dict[str, object]:
    items = as_list(val)
    if not items:
        return {}
    return as_dict(items[0])


def as_mutable_dict_list(val: object) -> list[dict[str, object]]:
    if not is_obj_list(val):
        return []
    return [item for item in val if is_str_dict(item)]


def as_opt_str_list(val: object) -> list[str]:
    if not is_obj_list(val):
        return []
    return [item for item in val if isinstance(item, str)]


def as_json_object(val: object) -> dict[str, object]:
    return as_dict(val)
