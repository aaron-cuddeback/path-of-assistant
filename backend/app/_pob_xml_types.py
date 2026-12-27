"""Strict runtime narrowing and XML lookup helpers for PoB2 parser modules."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from typing import Literal, TypeGuard, TypeVar, overload

_T = TypeVar("_T")

_BuildStrKey = Literal[
    "url",
    "title",
    "author",
    "class_name",
    "ascendancy",
    "guide_notes",
    "pob_character",
    "main_skill",
    "local_file",
]


class BuildVariantDict(dict[str, object]):
    """Typed dictionary wrapper for a parsed build variant."""

    @overload
    def __getitem__(self, key: Literal["id", "title"]) -> str: ...
    @overload
    def __getitem__(self, key: Literal["passives", "gem_requirements"]) -> dict[str, object]: ...
    @overload
    def __getitem__(
        self, key: Literal["items", "swap_items", "squire_items", "skills"]
    ) -> list[dict[str, object]]: ...
    @overload
    def __getitem__(self, key: str) -> object: ...
    def __getitem__(self, key: str) -> object:
        return super().__getitem__(key)

    @overload
    def get(self, key: Literal["id", "title"], default: None = None) -> str | None: ...
    @overload
    def get(self, key: Literal["id", "title"], default: _T) -> str | _T: ...
    @overload
    def get(self, key: Literal["passives", "gem_requirements"], default: None = None) -> dict[str, object] | None: ...
    @overload
    def get(self, key: Literal["passives", "gem_requirements"], default: _T) -> dict[str, object] | _T: ...
    @overload
    def get(
        self, key: Literal["items", "swap_items", "squire_items", "skills"], default: None = None
    ) -> list[dict[str, object]] | None: ...
    @overload
    def get(
        self, key: Literal["items", "swap_items", "squire_items", "skills"], default: _T
    ) -> list[dict[str, object]] | _T: ...
    @overload
    def get(self, key: str, default: None = None) -> object: ...
    @overload
    def get(self, key: str, default: _T) -> object | _T: ...
    def get(self, key: str, default: object = None) -> object:
        return super().get(key, default)


class BuildDict(dict[str, object]):
    """Typed dictionary wrapper for a parsed PoB2 or Mobalytics build."""

    @overload
    def __getitem__(self, key: _BuildStrKey) -> str: ...
    @overload
    def __getitem__(self, key: Literal["variants"]) -> list[BuildVariantDict]: ...
    @overload
    def __getitem__(self, key: Literal["pob_stats", "pob_config"]) -> dict[str, object]: ...
    @overload
    def __getitem__(self, key: str) -> object: ...
    def __getitem__(self, key: str) -> object:
        return super().__getitem__(key)

    @overload
    def get(self, key: _BuildStrKey, default: None = None) -> str | None: ...
    @overload
    def get(self, key: _BuildStrKey, default: _T) -> str | _T: ...
    @overload
    def get(self, key: Literal["pob_xml_path"], default: None = None) -> str | None: ...
    @overload
    def get(self, key: Literal["pob_xml_path"], default: _T) -> str | _T: ...
    @overload
    def get(self, key: Literal["variants"], default: None = None) -> list[BuildVariantDict] | None: ...
    @overload
    def get(self, key: Literal["variants"], default: _T) -> list[BuildVariantDict] | _T: ...
    @overload
    def get(self, key: Literal["pob_stats", "pob_config"], default: None = None) -> dict[str, object] | None: ...
    @overload
    def get(self, key: Literal["pob_stats", "pob_config"], default: _T) -> dict[str, object] | _T: ...
    @overload
    def get(self, key: Literal["local_changes", "tags"], default: None = None) -> list[object] | None: ...
    @overload
    def get(self, key: Literal["local_changes", "tags"], default: _T) -> list[object] | _T: ...
    @overload
    def get(self, key: str, default: None = None) -> object: ...
    @overload
    def get(self, key: str, default: _T) -> object | _T: ...
    def get(self, key: str, default: object = None) -> object:
        return super().get(key, default)


class LocalBuildDict(dict[str, object]):
    """Typed dictionary wrapper for a discovered local PoB2 build file."""

    @overload
    def __getitem__(self, key: Literal["name", "path"]) -> str: ...
    @overload
    def __getitem__(self, key: Literal["modified_at"]) -> float: ...
    @overload
    def __getitem__(self, key: str) -> object: ...
    def __getitem__(self, key: str) -> object:
        return super().__getitem__(key)


def _match_child_id(children: Sequence[ET.Element], active_id: str | None) -> ET.Element | None:
    if not active_id:
        return None
    return next((c for c in children if c.attrib.get("id") == active_id), None)


def active_child_set(parent: ET.Element, tag: str, active_id: str | None) -> ET.Element | None:
    children = parent.findall(tag)
    if not children:
        return None
    return _match_child_id(children, active_id) or children[0]


def csv_digit_ids(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip().isdigit()]


def _parse_finite_float(text: str) -> float | None:
    try:
        val = float(text)
    except ValueError:
        return None
    # PoB2 writes "inf" for e.g. the max chaos hit of an immune build; JSON has no inf or NaN
    return val if math.isfinite(val) else None


def _round_number(val: float) -> int | float:
    return int(val) if val.is_integer() else round(val, 2)


def to_number(raw: str | None) -> int | float | None:
    text = (raw or "").strip()
    val = _parse_finite_float(text) if text else None
    return _round_number(val) if val is not None else None


def is_obj_dict(raw: object) -> TypeGuard[dict[object, object]]:
    return isinstance(raw, dict)


def _finite_number(val: int | float) -> int | float | None:
    if isinstance(val, int):
        return val
    return val if math.isfinite(val) else None


def as_opt_number(val: object) -> int | float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return _finite_number(val)
    return to_number(val) if isinstance(val, str) else None


def is_obj_tuple(raw: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(raw, tuple)


def as_float(val: object) -> float | None:
    num = as_opt_number(val)
    return float(num) if num is not None else None


def _is_mapping(raw: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(raw, Mapping)


def as_dict(val: object) -> dict[str, object]:
    if not _is_mapping(val):
        return {}
    return {k: v for k, v in val.items() if isinstance(k, str)}


def as_opt_dict(val: object) -> dict[str, object] | None:
    if not _is_mapping(val):
        return None
    return {k: v for k, v in val.items() if isinstance(k, str)}


def _is_seq(raw: object) -> TypeGuard[Sequence[object]]:
    return isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray))


def as_list(val: object) -> list[object]:
    return list(val) if _is_seq(val) else []


def as_dict_list(val: object) -> list[dict[str, object]]:
    return [as_dict(item) for item in as_list(val) if _is_mapping(item)]


def as_str(val: object, default: str = "") -> str:
    if isinstance(val, str):
        return val
    return default if val is None else str(val)


def as_str_list(val: object) -> list[str]:
    return [str(item) for item in as_list(val)]


def _is_list(raw: object) -> TypeGuard[list[object]]:
    return isinstance(raw, list)


def _nonempty_str_items(entry: object) -> list[str] | None:
    if not _is_list(entry) or not entry:
        return None
    return [str(item) for item in entry]


def dict_of_str_lists(val: object) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key, entry in as_dict(val).items():
        items = _nonempty_str_items(entry)
        if items is not None:
            out[key] = items
    return out


def first_dict_item(val: object) -> dict[str, object]:
    items = as_list(val)
    return as_dict(items[0]) if items else {}


def _is_str_key_dict(raw: object) -> TypeGuard[dict[str, object]]:
    return is_obj_dict(raw) and all(isinstance(k, str) for k in raw)


def as_mutable_dict_list(val: object) -> list[dict[str, object]]:
    if not _is_list(val):
        return []
    return [item for item in val if _is_str_key_dict(item)]
