"""Pure, strictly-typed helpers for ``app.tools.trade_price``.

Kept free of I/O, module-level mutable state, and external dependencies so
all monkeypatch hooks and path attributes remain on ``app.tools.trade_price``.
"""

from __future__ import annotations

import math
import statistics
from collections import deque
from collections.abc import Mapping, Sequence
from typing import TypedDict, TypeGuard

RuleTriple = tuple[int, int, int]
CacheEntry = tuple[float, dict[str, object]]
ServerStateEntry = tuple[float, list[RuleTriple]]


class ListingAccum(TypedDict):
    by_currency: dict[str, list[float]]
    cheapest: list[dict[str, object]]
    first: tuple[float, str] | None
    read: int


class SummaryThresholds(TypedDict):
    cheapest_shown: int
    min_confidence: int
    main_currency_min_share: float


class SummaryDetails(TypedDict):
    main: str
    total: int
    matched: str
    read: int
    partial: bool
    price: dict[str, object]
    cheapest_price: dict[str, object]
    others: list[dict[str, object]]
    reliability: dict[str, object]
    cheapest: list[dict[str, object]]
    count: int
    share: float


def is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    """Narrow ``object`` to ``dict[object, object]`` without introducing ``Unknown``."""
    return isinstance(val, dict)


def is_obj_list(val: object) -> TypeGuard[list[object]]:
    """Narrow ``object`` to ``list[object]`` without introducing ``Unknown``."""
    return isinstance(val, list)


def is_obj_tuple(val: object) -> TypeGuard[tuple[object, ...]]:
    """Narrow ``object`` to ``tuple[object, ...]`` without introducing ``Unknown``."""
    return isinstance(val, tuple)


def as_str_dict(val: object) -> dict[str, object] | None:
    """Return a shallow ``dict[str, object]`` when ``val`` is a dict with string keys."""
    if not is_obj_dict(val):
        return None
    out: dict[str, object] = {}
    for k, v in val.items():
        if not isinstance(k, str):
            return None
        out[k] = v
    return out


def as_str_list(val: object) -> list[str]:
    """Extract only string entries from a list-like value."""
    if not is_obj_list(val):
        return []
    return [item for item in val if isinstance(item, str)]


def _parse_float_str(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


def to_float(value: object) -> float | None:
    """Convert numeric scalars or numeric strings to ``float``; reject booleans."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return _parse_float_str(value)
    return None


def _parse_int_str(value: str) -> int | None:
    try:
        return int(value)
    except ValueError:
        return None


def _numeric_to_int(value: object) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        return _parse_int_str(value)
    return None


def to_int(value: object) -> int | None:
    """Convert numeric scalars or integer strings to ``int``; reject booleans."""
    if isinstance(value, bool):
        return None
    return _numeric_to_int(value)


def parse_env_flag(text: str, env_name: str) -> str | None:
    """Extract ``env_name`` from dotenv-style text, stripping inline comments and quotes."""
    target = env_name.upper()
    for line in text.splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name.strip().upper() == target:
            return value.split(" #", 1)[0].strip().strip("'\"")
    return None


def _digits_to_triple(bits: list[str]) -> RuleTriple | None:
    for bit in bits:
        if not bit.isdigit():
            return None
    return (int(bits[0]), int(bits[1]), int(bits[2]))


def _parse_one_triple(part: str) -> RuleTriple | None:
    bits = [b.strip() for b in part.strip().split(":")]
    if len(bits) != 3:
        return None
    return _digits_to_triple(bits)


def parse_triples(header: str | None) -> list[RuleTriple]:
    """Parse ``X-Rate-Limit-*`` header triples (``a:b:c,...``)."""
    out: list[RuleTriple] = []
    for part in (header or "").split(","):
        triple = _parse_one_triple(part)
        if triple is not None:
            out.append(triple)
    return out


def _int_triple_from_items(items: Sequence[object]) -> RuleTriple | None:
    a = to_int(items[0])
    b = to_int(items[1])
    c = to_int(items[2])
    if a is None or b is None or c is None:
        return None
    return (a, b, c)


def parse_rule_triple(raw: object) -> RuleTriple | None:
    """Parse a JSON-deserialized 3-element rule triple."""
    if not is_obj_list(raw) or len(raw) != 3:
        return None
    return _int_triple_from_items(raw)


def format_wait(seconds: float) -> str:
    """12.3 -> '13 seconds', 61 -> '2 minutes', 3600 -> '60 minutes'."""
    s = max(1, math.ceil(seconds))
    if s < 60:
        return f"{s} second{'s' if s != 1 else ''}"
    m = math.ceil(s / 60)
    return f"{m} minute{'s' if m != 1 else ''}"


def fmt_amount(value: float) -> float | int:
    """Round a listing price to two decimals, returning ``int`` for whole numbers."""
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


def retry_after(headers: Mapping[str, str], default: float) -> float:
    """Parse a ``Retry-After`` header as non-negative seconds, falling back to ``default``."""
    raw = headers.get("retry-after")
    parsed = to_float(raw) if raw else None
    return max(0.0, parsed) if parsed is not None else default


def link_fields(link: Mapping[str, object] | None) -> dict[str, object]:
    """Extract ``url`` and ``league`` fields from a built trade link dict."""
    return {"url": link.get("url"), "league": link.get("league")} if link is not None else {}


def _as_float_list(raw: object) -> list[float]:
    if not is_obj_list(raw):
        return []
    out: list[float] = []
    for entry in raw:
        val = to_float(entry)
        if val is not None:
            out.append(val)
    return out


def _pair_from_seq(seq: Sequence[object]) -> tuple[object, object] | None:
    if len(seq) != 2:
        return None
    return (seq[0], seq[1])


def _as_pair(raw: object) -> tuple[object, object] | None:
    if is_obj_list(raw):
        return _pair_from_seq(raw)
    if is_obj_tuple(raw):
        return _pair_from_seq(raw)
    return None


def _parse_rule_list(entries: object) -> list[RuleTriple]:
    if not is_obj_list(entries):
        return []
    out: list[RuleTriple] = []
    for entry in entries:
        triple = parse_rule_triple(entry)
        if triple is not None:
            out.append(triple)
    return out


def merge_rules(target: dict[str, list[RuleTriple]], raw_rules: object) -> None:
    """Merge persisted rate-limit rules into ``target``."""
    rules_map = as_str_dict(raw_rules)
    if rules_map is None:
        return
    for policy, entries in rules_map.items():
        parsed = _parse_rule_list(entries)
        if parsed:
            target[policy] = parsed


def merge_sent(target: dict[str, deque[float]], raw_sent: object) -> None:
    """Merge persisted send timestamps into ``target``."""
    sent_map = as_str_dict(raw_sent)
    if sent_map is None:
        return
    for policy, times in sent_map.items():
        existing = target.get(policy)
        base = set(existing) if existing is not None else set[float]()
        target[policy] = deque(sorted(base | set(_as_float_list(times))))


def merge_checks(existing: deque[float], raw_checks: object) -> deque[float]:
    """Return a sorted merged deque of check start timestamps."""
    return deque(sorted(set(existing) | set(_as_float_list(raw_checks))))


def _parse_server_state_entry(entry: object) -> ServerStateEntry | None:
    pair = _as_pair(entry)
    if pair is None:
        return None
    at = to_float(pair[0])
    if at is None or not is_obj_list(pair[1]):
        return None
    return (at, _parse_rule_list(pair[1]))


def _merge_one_server_state(target: dict[str, ServerStateEntry], policy: str, entry: object) -> None:
    parsed = _parse_server_state_entry(entry)
    if parsed is None:
        return
    current = target.get(policy)
    if current is None or parsed[0] >= current[0]:
        target[policy] = parsed


def merge_server_state(target: dict[str, ServerStateEntry], raw_state: object) -> None:
    """Merge persisted server counter snapshots, keeping the newest per policy."""
    state_map = as_str_dict(raw_state)
    if state_map is None:
        return
    for policy, entry in state_map.items():
        _merge_one_server_state(target, policy, entry)


def merge_blocked_until(target: dict[str, float], raw_blocked: object) -> None:
    """Merge persisted block deadlines, keeping the latest per policy."""
    blocked_map = as_str_dict(raw_blocked)
    if blocked_map is None:
        return
    for policy, raw_until in blocked_map.items():
        until = to_float(raw_until)
        if until is not None:
            target[policy] = max(target.get(policy, 0.0), until)


def _parse_cache_entry(entry: object) -> CacheEntry | None:
    pair = _as_pair(entry)
    if pair is None:
        return None
    at = to_float(pair[0])
    result = as_str_dict(pair[1])
    if at is None or result is None:
        return None
    return (at, result)


def _merge_one_cache_entry(target: dict[str, CacheEntry], key: str, entry: object) -> None:
    parsed = _parse_cache_entry(entry)
    if parsed is None:
        return
    current = target.get(key)
    if current is None or parsed[0] > current[0]:
        target[key] = parsed


def merge_cache(target: dict[str, CacheEntry], raw_cache: object) -> None:
    """Merge persisted result cache entries, keeping the newest per key."""
    cache_map = as_str_dict(raw_cache)
    if cache_map is None:
        return
    for key, entry in cache_map.items():
        _merge_one_cache_entry(target, key, entry)


def serialize_rules(rules: Mapping[str, list[RuleTriple]]) -> dict[str, list[list[int]]]:
    """Serialize rule triples into JSON-ready nested lists."""
    out: dict[str, list[list[int]]] = {}
    for policy, entries in rules.items():
        out[policy] = [[a, b, c] for a, b, c in entries]
    return out


def _prune_window(queue: deque[float], window: int, now: float) -> list[float]:
    return [t for t in queue if now - t < window]


def serialize_sent(
    sent: Mapping[str, deque[float]],
    rules: Mapping[str, list[RuleTriple]],
    now: float,
) -> dict[str, list[float]]:
    """Serialize sent timestamps pruned to each policy's longest rule window."""
    out: dict[str, list[float]] = {}
    for policy, queue in sent.items():
        window = max((period for _, period, _ in rules.get(policy, [])), default=0)
        out[policy] = _prune_window(queue, window, now)
    return out


def serialize_server_state(server_state: Mapping[str, ServerStateEntry]) -> dict[str, list[object]]:
    """Serialize server counter snapshots into JSON-ready lists."""
    out: dict[str, list[object]] = {}
    for policy, (at, triples) in server_state.items():
        out[policy] = [at, [[a, b, c] for a, b, c in triples]]
    return out


def _non_empty_str(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _price_dict(raw_item: dict[str, object]) -> dict[str, object] | None:
    listing = as_str_dict(raw_item.get("listing"))
    if listing is None:
        return None
    return as_str_dict(listing.get("price"))


def _extract_listing_price(raw_item: dict[str, object]) -> tuple[float, str] | None:
    price = _price_dict(raw_item)
    if price is None:
        return None
    amount = to_float(price.get("amount"))
    currency = _non_empty_str(price.get("currency"))
    if amount is None or currency is None:
        return None
    return (amount, currency)


def _format_item_name(item: dict[str, object]) -> str:
    base = item.get("typeLine") or item.get("baseType")
    parts: list[str] = []
    for candidate in (item.get("name"), base):
        text = _non_empty_str(candidate)
        if text is not None:
            parts.append(text)
    return " ".join(parts)


def _cheapest_entry(raw_item: dict[str, object], amount: float, currency: str) -> dict[str, object]:
    item = as_str_dict(raw_item.get("item"))
    listing = as_str_dict(raw_item.get("listing"))
    name = _format_item_name(item) if item is not None else ""
    listed = listing.get("indexed") if listing is not None else None
    return {
        "price": f"{fmt_amount(amount)} {currency}",
        "item": name,
        "listed": listed,
    }


def _record_priced_listing(
    accum: ListingAccum,
    raw_item: dict[str, object],
    priced: tuple[float, str],
    cheapest_shown: int,
) -> None:
    amount, currency = priced
    accum["read"] += 1
    if accum["first"] is None:
        accum["first"] = priced
    accum["by_currency"].setdefault(currency, []).append(amount)
    if len(accum["cheapest"]) < cheapest_shown:
        accum["cheapest"].append(_cheapest_entry(raw_item, amount, currency))


def _record_listing(accum: ListingAccum, raw: object, cheapest_shown: int) -> None:
    raw_item = as_str_dict(raw)
    if raw_item is None:
        return
    priced = _extract_listing_price(raw_item)
    if priced is None:
        return
    _record_priced_listing(accum, raw_item, priced, cheapest_shown)


def _collect_listing_stats(items: Sequence[object], cheapest_shown: int) -> ListingAccum:
    accum: ListingAccum = {"by_currency": {}, "cheapest": [], "first": None, "read": 0}
    for raw in items:
        _record_listing(accum, raw, cheapest_shown)
    return accum


def _empty_reliability(partial: bool) -> dict[str, object]:
    return {
        "listings": 0,
        "listings_read": 0,
        "low_confidence": True,
        "partial": partial,
        "mixed_currency": False,
        "main_currency_share": None,
    }


def _empty_summary(total: int, matched: str, partial: bool, cheapest: list[dict[str, object]]) -> dict[str, object]:
    summary = f"No priced listings among the cheapest results ({matched} match)."
    if partial:
        summary += " Partial: not all of the cheapest listings could be read."
    return {
        "summary": summary,
        "total": total,
        "price": None,
        "cheapest_price": None,
        "other_currencies": [],
        "cheapest": cheapest,
        "reliability": _empty_reliability(partial),
    }


def _format_other_currencies(others: list[dict[str, object]]) -> str:
    return ", ".join(f"{o['listings']} in {o['currency']} (from {o['min']})" for o in others)


def _summary_notes(details: SummaryDetails, noun: str) -> list[str]:
    notes: list[str] = []
    others = details["others"]
    if others:
        notes.append(f" Also listed: {_format_other_currencies(others)}.")
    if details["reliability"]["low_confidence"]:
        notes.append(f" Low confidence: the median rests on only {details['count']} {noun}.")
    if details["reliability"]["mixed_currency"]:
        pct = round(details["share"] * 100)
        notes.append(
            f" Mixed currencies: only {pct}% of the {details['read']} listings read are priced in {details['main']}, "
            "so compare the currencies before relying on it."
        )
    return notes


def _format_summary_text(details: SummaryDetails) -> str:
    n = details["count"]
    main = details["main"]
    noun = "listing" if n == 1 else "listings"
    cheapest_price = details["cheapest_price"]
    price = details["price"]
    summary = (
        f"Cheapest listing: {cheapest_price['amount']} {cheapest_price['currency']}. "
        f"Median asking price among the {n} cheapest {main} {noun}: "
        f"{price['median']} {main} (asking prices, not a market price). {details['matched']} listings match."
    )
    summary += "".join(_summary_notes(details, noun))
    if details["partial"]:
        summary += " Partial: not all of the cheapest listings could be read."
    return summary


def _currency_bucket_len(item: tuple[str, list[float]]) -> int:
    return len(item[1])


def _neg_currency_bucket_len(item: tuple[str, list[float]]) -> int:
    return -len(item[1])


def _main_currency(by_currency: dict[str, list[float]]) -> str:
    return max(by_currency.items(), key=_currency_bucket_len)[0]


def _other_currency_entries(by_currency: dict[str, list[float]], main: str) -> list[dict[str, object]]:
    ranked = sorted(by_currency.items(), key=_neg_currency_bucket_len)
    return [{"currency": c, "listings": len(v), "min": fmt_amount(min(v))} for c, v in ranked if c != main]


def _build_main_price(main: str, amounts: list[float]) -> dict[str, object]:
    trimmed = amounts[len(amounts) // 10 :] if len(amounts) >= 10 else amounts
    return {
        "currency": main,
        "min": fmt_amount(amounts[0]),
        "median": fmt_amount(statistics.median(trimmed)),
        "max": fmt_amount(amounts[-1]),
        "listings": len(amounts),
    }


def _build_reliability(
    count: int,
    read: int,
    partial: bool,
    thresholds: SummaryThresholds,
) -> dict[str, object]:
    share = count / read
    return {
        "listings": count,
        "listings_read": read,
        "low_confidence": count < thresholds["min_confidence"],
        "partial": partial,
        "mixed_currency": share < thresholds["main_currency_min_share"],
        "main_currency_share": round(share, 2),
    }


def summarize_listings_with(
    items: Sequence[object],
    total: int,
    partial: bool,
    thresholds: SummaryThresholds,
) -> dict[str, object]:
    """Summarize fetched listings using explicit confidence and display thresholds."""
    accum = _collect_listing_stats(items, thresholds["cheapest_shown"])
    matched = "10,000+" if total >= 10000 else str(total)
    first = accum["first"]
    if first is None:
        return _empty_summary(total, matched, partial, accum["cheapest"])
    by_currency = accum["by_currency"]
    main = _main_currency(by_currency)
    amounts = sorted(by_currency[main])
    count = len(amounts)
    read = accum["read"]
    price = _build_main_price(main, amounts)
    cheapest_price: dict[str, object] = {"amount": fmt_amount(first[0]), "currency": first[1]}
    others = _other_currency_entries(by_currency, main)
    reliability = _build_reliability(count, read, partial, thresholds)
    details: SummaryDetails = {
        "main": main,
        "total": total,
        "matched": matched,
        "read": read,
        "partial": partial,
        "price": price,
        "cheapest_price": cheapest_price,
        "others": others,
        "reliability": reliability,
        "cheapest": accum["cheapest"],
        "count": count,
        "share": count / read,
    }
    return {
        "summary": _format_summary_text(details),
        "total": total,
        "price": price,
        "cheapest_price": cheapest_price,
        "other_currencies": others,
        "cheapest": accum["cheapest"],
        "reliability": reliability,
    }


def _candidate_option_texts(raw_options: object) -> str:
    if not is_obj_list(raw_options):
        return ""
    texts: list[str] = []
    for option in raw_options:
        parsed = as_str_dict(option)
        if parsed is not None:
            texts.append(f"'{parsed.get('text')}'")
    return ", ".join(texts)


def _candidate_hint(candidates: list[dict[str, object]]) -> str:
    if not candidates:
        return ""
    parts = [
        f"'{cand.get('requested')}' could be {_candidate_option_texts(cand.get('candidates'))}"
        for cand in candidates
    ]
    return " Candidates: " + "; ".join(parts) + ". Repeat the check with the exact text of the one that is meant."


def _dict_items(raw: object) -> list[dict[str, object]]:
    if not is_obj_list(raw):
        return []
    out: list[dict[str, object]] = []
    for entry in raw:
        parsed = as_str_dict(entry)
        if parsed is not None:
            out.append(parsed)
    return out


def unresolved_refusal(base: dict[str, object], link: Mapping[str, object]) -> dict[str, object] | None:
    """Build refusal payload when filters could not be resolved."""
    unresolved = as_str_list(link.get("unresolved"))
    if not unresolved:
        return None
    candidates = _dict_items(link.get("stat_candidates"))
    extra: dict[str, object] = {"stat_candidates": candidates} if candidates else {}
    return {
        **base,
        "error": "unresolved_filters",
        "unresolved": unresolved,
        **extra,
        "message": (
            "No price check was sent because these filters could not be matched: "
            + "; ".join(unresolved)
            + ". Use English PoE 2 names and mod text (exact lines from the game client work in any client language) and try again."
            + _candidate_hint(candidates)
        ),
    }


def _describe_fuzzy(entry: dict[str, object]) -> str:
    alts = ", ".join(f"'{a.get('text')}'" for a in _dict_items(entry.get("alternatives")))
    suffix = f"; other candidates: {alts})" if alts else ")"
    return f"'{entry.get('requested')}' (closest: '{entry.get('matched')}'" + suffix


def _fuzzy_entry(entry: dict[str, object]) -> dict[str, object]:
    raw_alts = entry.get("alternatives")
    alts: list[object] = raw_alts if is_obj_list(raw_alts) else []
    return {
        "requested": entry.get("requested"),
        "matched": entry.get("matched"),
        "alternatives": alts,
    }


def _fuzzy_matches(link: Mapping[str, object]) -> list[dict[str, object]]:
    resolved = _dict_items(link.get("resolved_stats"))
    return [_fuzzy_entry(s) for s in resolved if s.get("exact") is False]


def fuzzy_refusal(base: dict[str, object], link: Mapping[str, object]) -> dict[str, object] | None:
    """Build refusal payload when any resolved stat was only a fuzzy match."""
    fuzzy = _fuzzy_matches(link)
    if not fuzzy:
        return None
    details = "; ".join(_describe_fuzzy(f) for f in fuzzy)
    return {
        **base,
        "error": "fuzzy_filters",
        "fuzzy": fuzzy,
        "message": (
            "No price check was sent because these mods were not matched exactly, and a near match would "
            f"price a different mod: {details}. Repeat the check with the exact mod text of the one that is meant."
        ),
    }


def _valid_league_ids(data: Mapping[str, object]) -> list[str]:
    return sorted(str(lg.get("id")) for lg in _dict_items(data.get("leagues")) if lg.get("id"))


def unknown_league_refusal(
    base: dict[str, object], link: Mapping[str, object], data: Mapping[str, object]
) -> dict[str, object] | None:
    """Build refusal payload when ``link['league']`` is not listed by the trade site."""
    valid = _valid_league_ids(data)
    league = link.get("league")
    if league in valid:
        return None
    return {
        **base,
        "error": "unknown_league",
        "valid_leagues": valid,
        "message": (
            f"No price check was sent because '{league}' is not a trade league the site lists. "
            f"Valid leagues: {', '.join(valid) or 'none could be read'}."
        ),
    }


_FILTER_KEYS: tuple[str, ...] = ("name", "type", "stats", "filters")


def _has_query_filter(link: Mapping[str, object]) -> bool:
    outer = as_str_dict(link.get("query"))
    if outer is None:
        return False
    query = as_str_dict(outer.get("query"))
    if query is None:
        return False
    return any(bool(query.get(key)) for key in _FILTER_KEYS)


def no_filters_refusal(base: dict[str, object], link: Mapping[str, object]) -> dict[str, object] | None:
    """Build refusal payload when the search query specifies no filters at all."""
    if _has_query_filter(link):
        return None
    return {
        **base,
        "error": "no_filters",
        "message": (
            "No price check was sent because the search has no filters: it would price every listing in "
            "the league. Give an item name, a base type, a category or at least one mod."
        ),
    }


def _extract_error_reason(body: object) -> str | None:
    body_dict = as_str_dict(body)
    if body_dict is None:
        return None
    reason: object = body_dict.get("error")
    reason_dict = as_str_dict(reason)
    if reason_dict is not None:
        reason = reason_dict.get("message")
    return reason if isinstance(reason, str) else None


def refusal_detail_from_body(body: object) -> str:
    """Format a trade API JSON error body into one short printable line."""
    reason = _extract_error_reason(body)
    if reason is None:
        return ""
    collapsed = " ".join(reason[:1000].split())
    return "".join(c for c in collapsed if c.isprintable())[:200]


def blocked_error_payload(status: int, wait: float) -> dict[str, object]:
    """Build structured error payload for HTTP 403/503 responses."""
    return {
        "error": "trade_site_blocked",
        "retry_after_seconds": math.ceil(wait),
        "message": (
            f"The trade site refused the request (HTTP {status}). No price was read and no further price "
            f"check will be sent for {format_wait(wait)}."
        ),
    }


def http_error_payload(what: str, status: int, detail: str) -> dict[str, object]:
    """Build structured error payload for non-200 trade API responses."""
    suffix = f" ({detail})" if detail else ""
    extra: dict[str, object] = {"detail": detail} if detail else {}
    return {
        "error": "trade_http_error",
        "status": status,
        **extra,
        "message": f"{what} failed (HTTP {status}){suffix}; no price was read.",
    }


def unexpected_response_payload(what: str, backoff_seconds: int) -> dict[str, object]:
    """Build structured error payload when a 200 response is not a JSON object."""
    return {
        "error": "unexpected_response",
        "retry_after_seconds": backoff_seconds,
        "message": (
            f"{what} did not return trade data (the site answered with something else, such as a "
            f"challenge page). No price was read and no further price check will be sent for "
            f"{format_wait(backoff_seconds)}."
        ),
    }


def limited_payload(
    wait: float,
    link: Mapping[str, object] | None,
    *,
    own_cap: bool,
    max_checks: int,
) -> dict[str, object]:
    """Build structured rate-limit refusal payload."""
    if own_cap:
        message = (
            f"This tool sends at most {max_checks} new price checks per minute, so no request was "
            f"sent. Try again in {format_wait(wait)}."
        )
    else:
        message = (
            f"The trade API limit is close, so no request was sent. Try again in {format_wait(wait)}. "
            "Going over the limit gets this IP locked out of trade for minutes."
        )
    return {"error": "rate_limited", "retry_after_seconds": math.ceil(wait), "message": message, **link_fields(link)}


def state_unavailable_payload(state_error: str | None, link: Mapping[str, object] | None) -> dict[str, object]:
    """Build structured refusal payload when the state file cannot be read or written."""
    return {
        "error": "state_unavailable",
        "message": (
            "No price check was sent: the request counter file (backend/data/trade_price_state.json) could "
            f"not be saved ({state_error or 'unknown error'}), so the trade rate limit cannot be "
            "tracked safely. Fix the file's permissions or free disk space and try again."
        ),
        **link_fields(link),
    }


def empty_listings_result(base: dict[str, object], disclosure: str) -> dict[str, object]:
    """Build cached result payload when a search returns zero listing IDs."""
    return {
        **base,
        "summary": "No listings match these filters right now.",
        "total": 0,
        "price": None,
        "cheapest_price": None,
        "other_currencies": [],
        "cheapest": [],
        "reliability": _empty_reliability(partial=False),
        "disclosure": disclosure,
    }


def extract_search_ids(found: Mapping[str, object]) -> tuple[list[str], int]:
    """Extract listing IDs and total match count from a search response payload."""
    ids = as_str_list(found.get("result"))
    raw_total = to_int(found.get("total"))
    total = raw_total if raw_total else len(ids)
    return ids, total
