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


def _parse_float_str(value: str) -> Number | None:
    try:
        candidate = float(value.strip().replace(",", "."))
    except ValueError:
        return None
    return candidate if math.isfinite(candidate) else None


def parse_finite_float(value: object) -> Number | None:
    if is_finite_number(value):
        return value
    if isinstance(value, str):
        return _parse_float_str(value)
    return None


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


def _is_nonempty_obj_list(val: object) -> TypeGuard[list[object]]:
    return is_obj_list(val) and bool(val)


def parse_cache_entry(entry: object) -> CacheEntry | None:
    parsed = as_str_dict(entry)
    if parsed is None:
        return None
    stamp, result = parsed.get("fetched_at"), parsed.get("result")
    if is_finite_number(stamp) and _is_nonempty_obj_list(result):
        return (float(stamp), result)
    return None


def _extract_cache_entries(kinds: dict[str, object]) -> CacheMap:
    entries: CacheMap = {}
    for kind, entry in kinds.items():
        parsed = parse_cache_entry(entry)
        if parsed is not None:
            entries[kind] = parsed
    return entries


def _parse_failed_at(raw: dict[str, object]) -> float:
    failed_at = raw.get("failed_at")
    return float(failed_at) if is_finite_number(failed_at) else 0.0


def parse_disk_cache(raw_obj: object) -> tuple[CacheMap, float]:
    raw = as_str_dict(raw_obj)
    if raw is None:
        return {}, 0.0
    kinds = as_str_dict(raw.get("kinds"))
    if kinds is None:
        return {}, 0.0
    return _extract_cache_entries(kinds), _parse_failed_at(raw)


def is_cache_fresh(stamp: float, now: float, ttl_seconds: float) -> bool:
    return 0 <= now - stamp <= ttl_seconds


def missing_cache_kinds(cache: CacheMap, kinds: tuple[str, ...], now: float, ttl_seconds: float) -> list[str]:
    missing: list[str] = []
    for kind in kinds:
        entry = cache.get(kind)
        if entry is None or not is_cache_fresh(entry[0], now, ttl_seconds):
            missing.append(kind)
    return missing


def hydrate_cache_from_disk(
    cache: CacheMap,
    missing: list[str],
    disk: CacheMap,
    *,
    now: float,
    ttl_seconds: float,
) -> list[str]:
    still_missing: list[str] = []
    for kind in missing:
        cached = disk.get(kind)
        if cached is not None and is_cache_fresh(cached[0], now, ttl_seconds):
            cache[kind] = cached
        else:
            still_missing.append(kind)
    return still_missing


def collect_cache_fallbacks(cache: CacheMap, missing: list[str], disk: CacheMap) -> CacheMap:
    fallback: CacheMap = {}
    for kind in missing:
        entry = disk.get(kind) or cache.get(kind)
        if entry is not None:
            fallback[kind] = entry
    return fallback


def stale_cache_summary(stale: CacheMap, now: float, reason: str) -> dict[str, object]:
    oldest = min(stamp for stamp, _ in stale.values())
    return {"kinds": sorted(stale), "age_hours": round(max(0.0, now - oldest) / 3600, 1), "reason": reason}


def select_loaded_cache(cache: CacheMap, kinds: tuple[str, ...], stale: CacheMap) -> dict[str, object]:
    return {k: (stale[k][1] if k in stale else cache[k][1]) for k in kinds}


def is_retry_blocked(now: float, failed_at: float, missing: list[str], *, fallback: CacheMap, retry_seconds: float) -> bool:
    return 0 <= now - failed_at < retry_seconds and len(fallback) == len(missing)


def raise_if_unrecovered(still_missing: list[str], fallback: CacheMap, error: Exception | None) -> None:
    if error is not None and any(k not in fallback for k in still_missing):
        raise error


def _resolve_status_option(spec: dict[str, object], status_options: frozenset[str] | set[str]) -> str:
    status = spec.get("status")
    if isinstance(status, str) and status in status_options:
        return status
    return "available"


def build_initial_state(
    spec: Mapping[str, object],
    data: Mapping[str, object],
    status_options: frozenset[str] | set[str],
) -> QueryState:
    spec_dict = as_str_dict(spec)
    valid_spec = spec_dict if spec_dict is not None else {}
    valid_data = to_str_dict(data)
    filters: dict[str, dict[str, object]] = {}
    query: dict[str, object] = {"status": {"option": _resolve_status_option(valid_spec, status_options)}, "stats": [], "filters": filters}
    state = QueryState(spec=valid_spec, data=valid_data, query=query, filters=filters)
    if spec_dict is None:
        state.reject("spec", spec, "expected an object of filters")
    return state


def dedupe_strs(items: tuple[str, ...] | list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def select_fallback_entries(missing: list[str], fallback: CacheMap) -> CacheMap:
    return {k: fallback[k] for k in missing}


def unfetched_kinds(missing: list[str], fetched: CacheMap) -> list[str]:
    return [k for k in missing if k not in fetched]


def finish_missing_kinds(
    missing: list[str],
    fetched: CacheMap,
    fallback: CacheMap,
    error: Exception | None,
) -> tuple[CacheMap, str]:
    still_missing = unfetched_kinds(missing, fetched)
    raise_if_unrecovered(still_missing, fallback, error)
    reason = f"{type(error).__name__}: {error}" if error is not None else ""
    return select_fallback_entries(still_missing, fallback), reason
