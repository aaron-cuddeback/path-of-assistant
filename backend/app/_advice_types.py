"""Shared runtime narrowing helpers for item valuation, ratings, upgrades, and gem/rune advice modules."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TypeGuard


def is_obj_mapping(val: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(val, Mapping)


def is_obj_seq(val: object) -> TypeGuard[Sequence[object]]:
    return isinstance(val, (list, tuple))


def as_dict(value: object) -> dict[str, object]:
    if is_obj_mapping(value):
        return {str(k): v for k, v in value.items()}
    return {}


def as_dict_list(value: object) -> list[dict[str, object]]:
    if not is_obj_seq(value):
        return []
    return [as_dict(item) for item in value if is_obj_mapping(item)]


def as_str_list(value: object) -> list[str]:
    if not is_obj_seq(value):
        return []
    return [str(item) for item in value]


def as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return default
    return default


def as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return default
    return default


def opt_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def opt_float(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None
