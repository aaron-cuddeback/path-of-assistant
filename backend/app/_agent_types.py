from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TypeGuard

from app._main_types import (
    as_dict as as_obj_dict,
)
from app._main_types import (
    as_dict_list as as_dict_list,
)
from app._main_types import (
    as_int as as_int,
)
from app._main_types import (
    is_obj_list as is_obj_list,
)
from app._main_types import (
    is_obj_mapping as is_obj_mapping,
)

ObjMap = Mapping[str, object]
ObjDict = dict[str, object]
DictList = list[ObjDict]
StrList = list[str]
StrDict = dict[str, str]
StrListMap = dict[str, StrList]
SquireGear = dict[str, ObjDict]
CompareItemsFn = Callable[[list[str]], Awaitable[list[ObjDict]]]


def is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    """Narrow an arbitrary value to a raw dict with object keys and values."""
    return isinstance(val, dict)


def is_obj_sequence(val: object) -> TypeGuard[Sequence[object]]:
    """Narrow a non-string, non-bytes sequence to Sequence[object]."""
    return isinstance(val, Sequence) and not isinstance(val, (str, bytes, bytearray))


def is_real_number(val: object) -> TypeGuard[int | float]:
    """True for int or float values, excluding bool."""
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def as_obj_list(val: object) -> list[object]:
    """Return a shallow list copy for a list or tuple/sequence, else empty."""
    if is_obj_list(val):
        return list(val)
    if is_obj_sequence(val):
        return list(val)
    return []


def as_str_list(val: object) -> StrList:
    """Stringify every item in a sequence (empty for non-sequences)."""
    return [str(item) for item in as_obj_list(val)]


def as_str_list_map(val: object) -> StrListMap:
    """Coerce a mapping of string keys to list-of-str values."""
    if not is_obj_mapping(val):
        return {}
    out: StrListMap = {}
    for key, item in val.items():
        if isinstance(key, str):
            out[key] = as_str_list(item)
    return out


def _put_squire_slot(out: SquireGear, key: object, item: object) -> None:
    if isinstance(key, str) and is_obj_mapping(item):
        out[key] = as_obj_dict(item)


def as_squire_gear(val: object) -> SquireGear | None:
    """Convert optional squire gear mapping into dict[str, dict[str, object]]."""
    if not is_obj_mapping(val):
        return None
    out: SquireGear = {}
    for key, item in val.items():
        _put_squire_slot(out, key, item)
    return out


def dict_str(data: ObjMap, key: str, default: str = "") -> str:
    """Read a stringified value from a mapping, falling back when falsy."""
    val = data.get(key)
    return str(val) if val else default


def as_raw_sequence_dicts(items: Sequence[ObjMap] | None) -> DictList:
    """Copy a sequence of string-keyed mappings into mutable dicts."""
    if not items:
        return []
    return [dict(item) for item in items]
