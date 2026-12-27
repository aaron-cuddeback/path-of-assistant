"""Strict typing primitives and data coercion helpers for trade query building."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TypedDict, TypeGuard

Number = int | float
CacheEntry = tuple[float, list[object]]
CacheMap = dict[str, CacheEntry]
TranslateNameFn = object


class StatEntry(TypedDict):
    id: str
    text: str
    type: str
    norm: str
    words: frozenset[str]
    filler: frozenset[str]


class StatBrief(TypedDict):
    id: str
    text: str
    type: str


class StatFilter(TypedDict, total=False):
    id: str
    disabled: bool
    value: dict[str, Number]


class StatGroup(TypedDict, total=False):
    type: str
    disabled: bool
    value: dict[str, Number]
    filters: list[StatFilter]


@dataclass(frozen=True)
class StatSearchCtx:
    query: str
    words: frozenset[str]
    has_number: bool
    percent: bool
    raw_text: str


def _new_str_list() -> list[str]:
    return []


def _new_str_dict_list() -> list[dict[str, str]]:
    return []


def _new_obj_dict_list() -> list[dict[str, object]]:
    return []


@dataclass
class QueryState:
    spec: dict[str, object]
    data: dict[str, object]
    query: dict[str, object]
    filters: dict[str, dict[str, object]]
    warnings: list[str] = field(default_factory=_new_str_list)
    unresolved: list[str] = field(default_factory=_new_str_list)
    translations: list[dict[str, str]] = field(default_factory=_new_str_dict_list)
    resolved_stats: list[dict[str, object]] = field(default_factory=_new_obj_dict_list)
    stat_candidates: list[dict[str, object]] = field(default_factory=_new_obj_dict_list)
    either_groups: list[dict[str, object]] = field(default_factory=_new_obj_dict_list)
    and_filters: list[dict[str, object]] = field(default_factory=_new_obj_dict_list)

    def reject(self, label: str, value: object, why: str) -> None:
        shown = repr(value)
        self.warnings.append(f"{label} {shown} ignored: {why}.")
        self.unresolved.append(f"{label}: {shown}")

    def text_field(self, key: str) -> str:
        value = self.spec.get(key)
        if value is None or value == "":
            return ""
        if not isinstance(value, str):
            self.reject(key, value, "expected text")
            return ""
        return value.strip()

    def number(self, value: object, label: str) -> Number | None:
        if value is None:
            return None
        parsed = parse_finite_float(value)
        if parsed is None:
            self.reject(label, value, "expected a finite number")
            return None
        return clean_num(parsed)

    def amount(self, key: str, why: str = "this filter cannot be negative") -> Number | None:
        raw = self.spec.get(key)
        parsed = self.number(raw, key)
        if parsed is not None and parsed < 0:
            self.reject(key, raw, why)
            return None
        return parsed

    def put(self, group: str, key: str, value: object) -> None:
        entry = self.filters.setdefault(group, {"filters": {}, "disabled": False})
        existing = entry.get("filters")
        if is_obj_dict(existing):
            existing[key] = value
        else:
            entry["filters"] = {key: value}


def is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def is_obj_mapping(val: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(val, Mapping)


def is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def is_obj_tuple(val: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(val, tuple)


def is_finite_number(val: object) -> TypeGuard[Number]:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(val)


def as_str_dict(val: object) -> dict[str, object] | None:
    if not is_obj_dict(val):
        return None
    out: dict[str, object] = {}
    for k, v in val.items():
        if isinstance(k, str):
            out[k] = v
    return out


def to_str_dict(val: object) -> dict[str, object]:
    return as_str_dict(val) or {}


def to_obj_list(val: object) -> list[object]:
    return list(val) if is_obj_list(val) else []


def to_dict_list(val: object) -> list[dict[str, object]]:
    if not is_obj_list(val):
        return []
    out: list[dict[str, object]] = []
    for item in val:
        parsed = as_str_dict(item)
        if parsed is not None:
            out.append(parsed)
    return out


def parse_finite_float(value: object) -> Number | None:
    parsed: Number | None = None
    if is_finite_number(value):
        parsed = value
    elif isinstance(value, str):
        try:
            candidate = float(value.strip().replace(",", "."))
        except ValueError:
            return None
        parsed = candidate if math.isfinite(candidate) else None
    return parsed


def clean_num(value: Number) -> Number:
    """Keep URLs tidy: 12.0 -> 12."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def to_range(
    min_value: Number | None = None,
    max_value: Number | None = None,
) -> dict[str, Number] | None:
    result: dict[str, Number] = {}
    if min_value is not None:
        result["min"] = clean_num(min_value)
    if max_value is not None:
        result["max"] = clean_num(max_value)
    return result or None


def has_non_ascii_letter(text: str) -> bool:
    return any(ord(ch) > 127 and ch.isalpha() for ch in text)
