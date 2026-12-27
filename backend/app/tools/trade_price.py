"""Live PoE 2 price check against the trade site's ``api/trade2`` endpoints (opt-in).

Runs the same query the trade link opens (``build_trade_query``), then reads the
cheapest listings: one ``search`` request plus up to two ``fetch`` requests.

These endpoints are not part of Grinding Gear Games' documented developer API and
GGG has not approved this use, so the feature is OFF unless the user sets
``TRADE_PRICE_CHECK_ENABLED=true`` (``backend/.env`` or the process environment).
While it is off nothing is sent at all; every successful result carries a
``disclosure`` saying the same.

GGG locks an IP out for minutes when it goes past a trade rate limit, so this
module never queues or waits. Before every price check it works out, from the
limits the API itself reports in ``X-Rate-Limit-*`` headers, whether the whole
check fits inside this tool's share of every rule (``BUDGET_SHARE``; the rest is
left for the user's own browsing) and inside its own cap of new checks per
minute. If it does not, it sends nothing and answers "try again in N".

The web app's agent runs every check in a new ``poe2_tool.py`` process, so the
guard's counters and the result cache live in ``data/trade_price_state.json``
(wall-clock times), guarded by a lock file: each process sees what the previous
ones sent, and two processes never check at the same moment. The state is saved
before each request goes out; if it cannot be saved, no request is sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import time
import uuid
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict
from urllib.parse import quote

import httpx

from app.tools import trade as _trade
from app.tools._trade_price_helpers import (
    CacheEntry,
    RuleTriple,
    ServerStateEntry,
    SummaryThresholds,
    as_str_dict,
    blocked_error_payload,
    empty_listings_result,
    extract_search_ids,
    fmt_amount,
    format_wait,
    fuzzy_refusal,
    http_error_payload,
    is_obj_list,
    is_obj_tuple,
    limited_payload,
    link_fields,
    merge_blocked_until,
    merge_cache,
    merge_checks,
    merge_rules,
    merge_sent,
    merge_server_state,
    no_filters_refusal,
    parse_env_flag,
    parse_triples,
    refusal_detail_from_body,
    retry_after,
    serialize_rules,
    serialize_sent,
    serialize_server_state,
    state_unavailable_payload,
    summarize_listings_with,
    unexpected_response_payload,
    unknown_league_refusal,
    unresolved_refusal,
)
from app.tools.trade import HEADERS, TRADE_SITE, build_trade_query, load_trade_data

SEARCH_URL = TRADE_SITE + "/api/trade2/search/poe2/{league}"
FETCH_URL = TRADE_SITE + "/api/trade2/fetch/{ids}?query={query_id}"
FETCH_BATCH = 10  # the fetch endpoint takes at most 10 ids per request
LISTINGS_TO_READ = 20  # -> two fetch requests
CHEAPEST_SHOWN = 5
CACHE_TTL_SECONDS = 5 * 60
# Share of every rate-limit rule this tool may use. The other half stays free for the
# user's own searches in the browser, which count against the same limits.
BUDGET_SHARE = 0.5
# Own cap on price checks that actually send requests (cache hits do not count).
MAX_CHECKS_PER_MINUTE = 4
CHECK_WINDOW_SECONDS = 60.0
# After HTTP 403/503 or a non-JSON body (Cloudflare challenge page) nothing is sent for this long.
BLOCK_BACKOFF_SECONDS = 5 * 60
REQUEST_TIMEOUT_SECONDS = 15.0
MIN_LISTINGS_FOR_CONFIDENCE = 5
MAIN_CURRENCY_MIN_SHARE = 0.6
BACKEND_DIR = Path(__file__).resolve().parents[2]
STATE_PATH = BACKEND_DIR / "data" / "trade_price_state.json"
LOCK_TIMEOUT_SECONDS = 20.0
STALE_LOCK_SECONDS = 60.0  # a crashed process's lock file is ignored after this
LOCK_POLL_SECONDS = 0.05
SAVE_ATTEMPTS = 5

ENABLE_ENV = "TRADE_PRICE_CHECK_ENABLED"
ENV_FILE = BACKEND_DIR / ".env"
# Written by the app's Settings dialog (app/app_settings.py); shared by every process that runs a check.
SETTINGS_FILE = BACKEND_DIR / "data" / "app_settings.json"
SETTING_KEY = "trade_price_check_enabled"
_TRUE_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on", "y", "t"})

DISCLOSURE = (
    "This price check uses the trade site's undocumented API (api/trade2). It is not approved by "
    "Grinding Gear Games and is used at your own risk."
)
DISABLED_MESSAGE = (
    "The live price check is turned off, so nothing was sent. When on, it runs your trade search and "
    "reads the cheapest listings through the trade site's undocumented API (api/trade2). That use is "
    "not approved by Grinding Gear Games and is at your own risk. To turn it on, open Settings in the "
    'app and switch on "Live price check"; the choice is saved. (Without the app: add the line '
    f"{ENABLE_ENV}=true to backend/.env, or set it as an environment variable of the process, e.g. in "
    "the `env` block of your MCP client config.) The trade search link works without it."
)

# Limits the API reported on 2026-12-18 ("max:period:penalty", seconds). Used until the
# first response tells us the live values, so the very first check is guarded too.
DEFAULT_RULES: dict[str, str] = {
    "search": "5:10:60,15:60:300,30:300:1800,600:21600:3600",
    "fetch": "12:4:10,16:12:300,50:300:300,1000:21600:1800",
}

_parse_triples = parse_triples
_fmt_amount = fmt_amount
_link_fields = link_fields
_retry_after = retry_after
__all__ = [
    "BACKEND_DIR",
    "BLOCK_BACKOFF_SECONDS",
    "BUDGET_SHARE",
    "CACHE_TTL_SECONDS",
    "CHEAPEST_SHOWN",
    "CHECK_WINDOW_SECONDS",
    "DEFAULT_RULES",
    "DISABLED_MESSAGE",
    "DISCLOSURE",
    "ENABLE_ENV",
    "ENV_FILE",
    "FETCH_BATCH",
    "FETCH_URL",
    "GUARD",
    "LISTINGS_TO_READ",
    "LOCK_POLL_SECONDS",
    "LOCK_TIMEOUT_SECONDS",
    "MAIN_CURRENCY_MIN_SHARE",
    "MAX_CHECKS_PER_MINUTE",
    "MIN_LISTINGS_FOR_CONFIDENCE",
    "REQUEST_TIMEOUT_SECONDS",
    "SAVE_ATTEMPTS",
    "SEARCH_URL",
    "SETTINGS_FILE",
    "SETTING_KEY",
    "STALE_LOCK_SECONDS",
    "STATE_PATH",
    "LockBusy",
    "PriceCheckStatus",
    "RateGuard",
    "budget",
    "format_wait",
    "price_check",
    "price_check_enabled",
    "price_check_status",
    "summarize_listings",
]


class PriceCheckStatus(TypedDict):
    enabled: bool
    source: str


@dataclass(frozen=True)
class _FetchContext:
    client: httpx.AsyncClient
    guard: RateGuard
    link: Mapping[str, object]
    query_id: str


def _saved_setting() -> bool | None:
    """The choice saved from the app's Settings dialog, or None when it was never made."""
    try:
        raw: object = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    parsed = as_str_dict(raw)
    if parsed is None:
        return None
    value = parsed.get(SETTING_KEY)
    return value if isinstance(value, bool) else None


def _env_file_value() -> str | None:
    try:
        text = ENV_FILE.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    return parse_env_flag(text, ENABLE_ENV)


def price_check_status() -> PriceCheckStatus:
    """Whether the opt-in switch is on, and which source decided it.

    Order: the process environment (a deliberate setup choice, e.g. an MCP client's ``env`` block),
    then the choice saved from the app's Settings dialog, then ``backend/.env``. The web app,
    ``scripts/poe2_tool.py`` and ``mcp_server.py`` are separate processes with different working
    directories, so both files are found by absolute path and read on every call.
    """
    raw = os.environ.get(ENABLE_ENV)
    if raw is not None:
        return {"enabled": raw.strip().lower() in _TRUE_VALUES, "source": "environment"}
    saved = _saved_setting()
    if saved is not None:
        return {"enabled": saved, "source": "settings"}
    raw = _env_file_value()
    if raw is not None:
        return {"enabled": raw.strip().lower() in _TRUE_VALUES, "source": "env_file"}
    return {"enabled": False, "source": "default"}


def price_check_enabled() -> bool:
    """The opt-in switch (see ``price_check_status`` for where it is read from)."""
    return price_check_status()["enabled"]


def budget(limit: int) -> int:
    """How many requests of a rule this tool may use: BUDGET_SHARE of it, never the last one."""
    return max(0, min(limit - 1, int(limit * BUDGET_SHARE)))


class RateGuard:
    """Tracks trade API rate limits per policy and refuses requests that would get close to them."""

    def __init__(self, clock: Callable[[], float] = time.time, state_path: Path | None = None) -> None:
        # Wall-clock time: timestamps saved by one process must mean the same to the next one
        self.clock = clock
        self.state_path = state_path
        self.rules: dict[str, list[RuleTriple]] = {p: _parse_triples(r) for p, r in DEFAULT_RULES.items()}
        self.sent: dict[str, deque[float]] = {p: deque[float]() for p in DEFAULT_RULES}
        # start times of price checks that sent requests (own per-minute cap)
        self.checks: deque[float] = deque[float]()
        # (time of response, [(hits, period, restricted_seconds)]) as last reported by the server
        self.server_state: dict[str, ServerStateEntry] = {}
        self.blocked_until: dict[str, float] = {}
        # query key -> (time, result); shared through the state file like the counters
        self.cache: dict[str, CacheEntry] = {}
        # set when the state file could not be read or written: the counts cannot be trusted
        self.state_error: str | None = None

    def _read_raw_state(self, state_path: Path) -> dict[str, object] | None:
        try:
            raw: object = json.loads(state_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None
        except OSError as exc:
            self.state_error = f"could not read {state_path.name}: {exc}"
            return None
        return as_str_dict(raw)

    # -- persistence (only with a state_path) -------------------------------------------
    def load(self) -> None:
        """Merge what other processes saved: their sent requests, the server's counters, blocks, cache."""
        state_path = self.state_path
        if state_path is None:
            return
        raw = self._read_raw_state(state_path)
        if raw is None:
            return
        merge_rules(self.rules, raw.get("rules"))
        merge_sent(self.sent, raw.get("sent"))
        self.checks = merge_checks(self.checks, raw.get("checks"))
        merge_server_state(self.server_state, raw.get("server_state"))
        merge_blocked_until(self.blocked_until, raw.get("blocked_until"))
        merge_cache(self.cache, raw.get("cache"))

    def _serialize_state(self) -> dict[str, object]:
        now = self.clock()
        return {
            "rules": serialize_rules(self.rules),
            "sent": serialize_sent(self.sent, self.rules, now),
            "checks": [t for t in self.checks if now - t < CHECK_WINDOW_SECONDS],
            "server_state": serialize_server_state(self.server_state),
            "blocked_until": {p: t for p, t in self.blocked_until.items() if t > now},
            "cache": {k: [at, res] for k, (at, res) in self.cache.items() if now - at < CACHE_TTL_SECONDS},
        }

    def _replace_state_file(self, tmp: Path, target: Path, attempt: int = 0) -> None:
        try:
            os.replace(tmp, target)
        except PermissionError:
            # Windows: a scanner or indexer briefly holds the file just written
            if attempt >= SAVE_ATTEMPTS - 1:
                raise
            time.sleep(0.02 * (attempt + 1))
            self._replace_state_file(tmp, target, attempt + 1)

    def _write_atomic(self, state_path: Path, payload: str) -> None:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix(f".{os.getpid()}.tmp")
        try:
            tmp.write_text(payload, encoding="utf-8")
            self._replace_state_file(tmp, state_path)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()

    def save(self) -> bool:
        """Write the state file. False (and ``state_error`` set) when that was not possible."""
        state_path = self.state_path
        if state_path is None:
            return True
        try:
            self._write_atomic(state_path, json.dumps(self._serialize_state()))
        except (OSError, TypeError, ValueError) as exc:
            self.state_error = f"could not write {state_path.name}: {exc}"
            return False
        self.state_error = None
        return True

    def _server_hits_in_window(self, policy: str, period: int, now: float) -> tuple[float, int]:
        snap = self.server_state.get(policy)
        if snap is None:
            return (0.0, 0)
        reported_at, reported = snap
        if now - reported_at >= period:
            return (reported_at, 0)
        return (reported_at, next((h for h, p, _ in reported if p == period), 0))

    def _rule_wait(self, policy: str, rule: RuleTriple, *, now: float, count: int) -> float:
        limit, period, _penalty = rule
        sent = self.sent.setdefault(policy, deque[float]())
        ours = [t for t in sent if now - t < period]
        # The server's count also includes requests made elsewhere from this IP (the trade site
        # in a browser, other tools): trust it for as long as its window can still hold them.
        reported_at, server_hits = self._server_hits_in_window(policy, period, now)
        used = max(len(ours), server_hits)
        allowed = budget(limit)
        if used + count <= allowed:
            return 0.0
        if count > allowed:
            # can never fit in this rule's share: wait a full window rather than pretend
            return float(period)
        if len(ours) >= server_hits and ours:
            # oldest requests have to leave the window until `count` fit
            must_expire = used + count - allowed
            free_at = ours[min(must_expire, len(ours)) - 1] + period
        else:
            free_at = reported_at + period
        return free_at - now

    def wait_needed(self, policy: str, count: int = 1) -> float:
        """Seconds until `count` more requests fit inside this tool's share of every rule; 0 = send now."""
        now = self.clock()
        wait = max(0.0, self.blocked_until.get(policy, 0.0) - now)
        for rule in self.rules.get(policy, []):
            wait = max(wait, self._rule_wait(policy, rule, now=now, count=count))
        return wait

    def check_wait(self) -> float:
        """Seconds until another uncached price check fits under MAX_CHECKS_PER_MINUTE; 0 = now."""
        now = self.clock()
        recent = [t for t in self.checks if now - t < CHECK_WINDOW_SECONDS]
        if len(recent) < MAX_CHECKS_PER_MINUTE:
            return 0.0
        return max(0.0, recent[len(recent) - MAX_CHECKS_PER_MINUTE] + CHECK_WINDOW_SECONDS - now)

    def record_check(self) -> None:
        now = self.clock()
        self.checks.append(now)
        while self.checks and now - self.checks[0] >= CHECK_WINDOW_SECONDS:
            self.checks.popleft()

    def record_sent(self, policy: str) -> None:
        now = self.clock()
        sent = self.sent.setdefault(policy, deque[float]())
        sent.append(now)
        longest = max((p for _, p, _ in self.rules.get(policy, [])), default=0)
        while sent and now - sent[0] >= longest:
            sent.popleft()

    def block(self, seconds: float, policies: tuple[str, ...] = ("search", "fetch")) -> None:
        """Send nothing on these policies for `seconds` (the site refused or answered with a non-API page)."""
        until = self.clock() + seconds
        for policy in policies:
            self.blocked_until[policy] = max(self.blocked_until.get(policy, 0.0), until)

    def update(self, policy: str, headers: Mapping[str, str], status: int) -> None:
        """Learn the live limits and state from a response's X-Rate-Limit-* / Retry-After headers."""
        now = self.clock()
        rules = _parse_triples(headers.get("x-rate-limit-ip"))
        if rules:
            self.rules[policy] = rules
        state = _parse_triples(headers.get("x-rate-limit-ip-state"))
        if state:
            self.server_state[policy] = (now, state)
            restricted = max((r for _, _, r in state), default=0)
            if restricted:
                self.blocked_until[policy] = max(self.blocked_until.get(policy, 0.0), now + restricted)
        if status == 429:
            self.blocked_until[policy] = max(self.blocked_until.get(policy, 0.0), now + _retry_after(headers, 60.0))


GUARD = RateGuard(state_path=STATE_PATH)
_lock = asyncio.Lock()


class LockBusy(Exception):
    pass


def _restore_if_fresh(lock: Path, grave: Path, seen: bytes) -> None:
    try:
        if grave.read_bytes() != seen or time.time() - grave.stat().st_mtime <= STALE_LOCK_SECONDS:
            with contextlib.suppress(OSError):
                os.link(grave, lock)  # fails when a newer lock already exists: then theirs stands
    except OSError:
        return


def _clear_stale_lock(lock: Path) -> None:
    """Remove a lock file left by a crashed process, without touching a live one.

    The file is renamed away first (atomic) and only then checked again: if another process
    replaced the stale lock with a fresh one between our look and our rename, the fresh lock
    is put back. Any OS error (e.g. PermissionError on Windows while the holder has the file
    open) just means "not cleared"; the caller sleeps and tries again until its deadline.
    """
    try:
        if time.time() - lock.stat().st_mtime <= STALE_LOCK_SECONDS:
            return
        seen = lock.read_bytes()
        grave = lock.with_name(f"{lock.name}.{uuid.uuid4().hex}.stale")
        os.rename(lock, grave)
    except OSError:
        return
    try:
        _restore_if_fresh(lock, grave, seen)
    finally:
        with contextlib.suppress(OSError):
            grave.unlink()


def _try_acquire_lock(lock: Path, token: bytes) -> bool:
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        _clear_stale_lock(lock)
        return False
    except OSError:
        return False  # e.g. Windows: the file is being deleted by its holder
    try:
        os.write(fd, token)
    except OSError:
        return False
    finally:
        os.close(fd)  # closed at once so the file can be inspected and removed on Windows
    return True


@contextlib.asynccontextmanager
async def _process_lock(guard: RateGuard) -> AsyncGenerator[None, None]:
    """Cross-process lock next to the state file (no-op for an in-memory guard)."""
    state_path = guard.state_path
    if state_path is None:
        yield
        return
    lock = state_path.with_suffix(".lock")
    token = f"{os.getpid()}-{uuid.uuid4().hex}".encode()
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    while not _try_acquire_lock(lock, token):
        if time.monotonic() > deadline:
            raise LockBusy() from None
        await asyncio.sleep(LOCK_POLL_SECONDS)
    try:
        yield
    finally:
        # Only remove the lock if it is still ours: after a steal it belongs to another process.
        with contextlib.suppress(OSError):
            if lock.read_bytes() == token:
                lock.unlink()


def summarize_listings(items: Sequence[object], total: int, partial: bool = False) -> dict[str, object]:
    """Cheapest listing and the median asking price among the cheapest listings (asking prices, not sales).

    The API returns listings sorted by value across currencies, so the first priced one is the cheapest.
    """
    thresholds: SummaryThresholds = {
        "cheapest_shown": CHEAPEST_SHOWN,
        "min_confidence": MIN_LISTINGS_FOR_CONFIDENCE,
        "main_currency_min_share": MAIN_CURRENCY_MIN_SHARE,
    }
    return summarize_listings_with(items, total, partial, thresholds)


def _limited(wait: float, link: Mapping[str, object] | None, own_cap: bool = False) -> dict[str, object]:
    return limited_payload(wait, link, own_cap=own_cap, max_checks=MAX_CHECKS_PER_MINUTE)


def _state_unavailable(guard: RateGuard, link: Mapping[str, object] | None) -> dict[str, object]:
    return state_unavailable_payload(guard.state_error, link)


def _memory_trade_data() -> dict[str, object] | None:
    """Trade data this process already holds in memory, or None. Never touches the network."""
    try:
        cache_raw: object = getattr(_trade, "_data_cache", None)
        cache = as_str_dict(cache_raw)
        if cache is None:
            return None
        out: dict[str, object] = {}
        for kind in _trade.DATA_KINDS:
            entry: object = cache[kind]
            if not (is_obj_tuple(entry) and len(entry) == 2):
                return None
            out[kind] = entry[1]
        return out
    except (AttributeError, KeyError, TypeError):
        return None


def _disabled(spec: dict[str, object], data: dict[str, object] | None) -> dict[str, object]:
    out: dict[str, object] = {
        "error": "price_check_disabled",
        "enable_with": f"{ENABLE_ENV}=true",
        "message": DISABLED_MESSAGE,
    }
    if data is not None:
        # the link is only included when it can be built from data already in memory
        with contextlib.suppress(AttributeError, KeyError, LookupError, TypeError, ValueError):
            out.update(_link_fields(build_trade_query(spec, data)))
    return out


def _refusal(link: Mapping[str, object], data: Mapping[str, object]) -> dict[str, object] | None:
    """Reasons not to price this search at all. Nothing is sent and no rate-limit budget is spent."""
    base: dict[str, object] = {
        "url": link.get("url"),
        "league": link.get("league"),
        "warnings": link.get("warnings"),
    }
    return (
        unresolved_refusal(base, link)
        or fuzzy_refusal(base, link)
        or unknown_league_refusal(base, link, data)
        or no_filters_refusal(base, link)
    )


def _before_sending(guard: RateGuard, keys: list[str], link: Mapping[str, object] | None) -> dict[str, object] | None:
    """A cached result or a refusal that needs no network; None = the check may go ahead."""
    for key in keys:
        hit = guard.cache.get(key)
        if hit and guard.clock() - hit[0] < CACHE_TTL_SECONDS:
            return {**hit[1], "cached": True}
    if guard.state_error:
        return _state_unavailable(guard, link)
    fetches = math.ceil(LISTINGS_TO_READ / FETCH_BATCH)
    wait = max(guard.wait_needed("search", 1), guard.wait_needed("fetch", fetches))
    if wait > 0:
        return _limited(wait, link)
    wait = guard.check_wait()
    if wait > 0:
        return _limited(wait, link, own_cap=True)
    return None


async def _load_data_or_error(
    guard: RateGuard, spec_key: str
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    # Building the query needs the trade data, which may have to be downloaded. First see,
    # without any network access, whether this check is cached or would be refused anyway.
    async with _lock, _process_lock(guard):
        guard.load()
        early = _before_sending(guard, [spec_key], None)
    if early is not None:
        return None, early
    try:
        loaded: dict[str, object] = await load_trade_data()
        return loaded, None
    except (httpx.HTTPError, httpx.InvalidURL, OSError, RuntimeError, ValueError) as exc:
        return None, {
            "error": "trade_data_unavailable",
            "message": f"Could not load official trade data from pathofexile.com: {exc}",
        }


async def _prepare_link(
    spec: dict[str, object],
    guard: RateGuard,
    spec_key: str,
    active_data: dict[str, object] | None,
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    if active_data is None:
        active_data, error = await _load_data_or_error(guard, spec_key)
        if error is not None or active_data is None:
            return None, error or {"error": "trade_data_unavailable", "message": "Trade data could not be loaded."}
    link: dict[str, object] = build_trade_query(spec, active_data)
    refusal = _refusal(link, active_data)
    if refusal is not None:
        return None, refusal
    return link, None


async def _execute_checked(
    link: Mapping[str, object],
    spec_key: str,
    client: httpx.AsyncClient | None,
    guard: RateGuard,
) -> dict[str, object]:
    key_payload: list[object] = [link.get("league"), link.get("query")]
    keys = [spec_key, json.dumps(key_payload, sort_keys=True)]
    async with _lock, _process_lock(guard):
        guard.load()
        try:
            return await _locked_price_check(link, keys, client, guard)
        finally:
            guard.save()


async def price_check(
    spec: dict[str, object],
    *,
    client: httpx.AsyncClient | None = None,
    guard: RateGuard = GUARD,
    data: dict[str, object] | None = None,
) -> dict[str, object]:
    """Price-check the search a trade link would open. Never waits on a rate limit: it refuses instead."""
    active_data = data if data is not None else _memory_trade_data()
    if not price_check_enabled():
        return _disabled(spec, active_data)
    spec_key = "spec:" + json.dumps(spec, sort_keys=True, default=str)
    try:
        link, early = await _prepare_link(spec, guard, spec_key, active_data)
        if early is not None or link is None:
            return early or {"error": "trade_data_unavailable", "message": "Trade data could not be loaded."}
        return await _execute_checked(link, spec_key, client, guard)
    except LockBusy:
        return {"error": "busy", "message": "Another price check is running. Try again in a few seconds."}


def _refusal_detail(resp: httpx.Response) -> str:
    """The reason in the trade site's JSON error, as one short line of printable text ("" without one)."""
    try:
        body: object = resp.json()
    except (ValueError, RecursionError):
        return ""
    return refusal_detail_from_body(body)


def _parse_ok_payload(
    guard: RateGuard, policy: str, resp: httpx.Response
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    try:
        payload_raw: object = resp.json()
    except ValueError:
        payload_raw = None
    payload = as_str_dict(payload_raw)
    if payload is not None:
        return payload, None
    # e.g. a Cloudflare challenge page served with status 200
    guard.block(BLOCK_BACKOFF_SECONDS)
    return None, unexpected_response_payload(f"Trade {policy}", BLOCK_BACKOFF_SECONDS)


def _classify_response(
    guard: RateGuard, policy: str, resp: httpx.Response, link: Mapping[str, object]
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    status = resp.status_code
    guard.update(policy, resp.headers, status)
    if status == 429:
        return None, _limited(guard.wait_needed(policy), link)
    if status in (403, 503):
        wait = max(BLOCK_BACKOFF_SECONDS, _retry_after(resp.headers, 0.0))
        guard.block(wait)
        return None, blocked_error_payload(status, wait)
    if status != 200:
        return None, http_error_payload(f"Trade {policy}", status, _refusal_detail(resp))
    return _parse_ok_payload(guard, policy, resp)


async def _request(
    guard: RateGuard,
    policy: str,
    send: Callable[[], Awaitable[httpx.Response]],
    link: Mapping[str, object],
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """Send one counted request. Returns (JSON object, None) or (None, structured error)."""
    guard.record_sent(policy)
    if not guard.save():  # the count must be on disk before the request leaves
        return None, _state_unavailable(guard, link)
    try:
        resp = await send()
    except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
        kind = "timed out" if isinstance(exc, httpx.TimeoutException) else f"failed ({type(exc).__name__})"
        return None, {
            "error": "network_error",
            "message": f"Trade {policy} request {kind}; no price was read. Try again later.",
        }
    payload, error = _classify_response(guard, policy, resp, link)
    guard.save()
    if error is not None:
        return None, {**error, **_link_fields(link)}
    return payload, None


def _cache_and_tag(guard: RateGuard, keys: list[str], result: dict[str, object]) -> dict[str, object]:
    now = guard.clock()
    for key in keys:
        guard.cache[key] = (now, result)
    return {**result, "cached": False}


async def _fetch_one_batch(
    ctx: _FetchContext, batch_ids: list[str]
) -> tuple[list[object], dict[str, object] | None]:
    wait = ctx.guard.wait_needed("fetch", 1)
    if wait > 0:
        return [], _limited(wait, ctx.link)
    fetch_url = FETCH_URL.format(ids=",".join(batch_ids), query_id=quote(ctx.query_id))

    async def _send_fetch() -> httpx.Response:
        return await ctx.client.get(fetch_url)

    got, error = await _request(ctx.guard, "fetch", _send_fetch, ctx.link)
    if error is not None or got is None:
        return [], error or {"error": "unexpected_response", "message": "Trade fetch returned no data."}
    batch = got.get("result")
    if not is_obj_list(batch):
        return [], None
    return [entry for entry in batch if entry], None


async def _fetch_listings(
    ctx: _FetchContext,
    ids: list[str],
    *,
    start: int = 0,
    collected: list[object] | None = None,
) -> tuple[list[object], bool, dict[str, object] | None]:
    items = list(collected) if collected is not None else []
    if start >= min(len(ids), LISTINGS_TO_READ):
        return items, False, None
    batch_items, error = await _fetch_one_batch(ctx, ids[start : start + FETCH_BATCH])
    if error is not None:
        return (items, True, None) if items else ([], False, error)
    items.extend(batch_items)
    return await _fetch_listings(ctx, ids, start=start + FETCH_BATCH, collected=items)


async def _run_search_and_fetch(
    active_client: httpx.AsyncClient,
    link: Mapping[str, object],
    keys: list[str],
    guard: RateGuard,
) -> dict[str, object]:
    base: dict[str, object] = {
        "url": link.get("url"),
        "league": link.get("league"),
        "warnings": link.get("warnings"),
    }
    guard.record_check()
    league = str(link.get("league") or "")
    url = SEARCH_URL.format(league=quote(league))

    async def _send_search() -> httpx.Response:
        return await active_client.post(url, json=link.get("query"))

    found, error = await _request(guard, "search", _send_search, link)
    if error is not None or found is None:
        return {**base, **(error or {})}
    ids, total = extract_search_ids(found)
    if not ids:
        return _cache_and_tag(guard, keys, empty_listings_result(base, DISCLOSURE))
    ctx = _FetchContext(client=active_client, guard=guard, link=link, query_id=str(found.get("id", "")))
    items, partial, fetch_error = await _fetch_listings(ctx, ids)
    if fetch_error is not None:
        return {**base, **fetch_error}
    result: dict[str, object] = {
        **base,
        **summarize_listings(items, total, partial=partial),
        "note": "Asking prices of live listings (instant buyout / in person), cheapest first; not completed sales.",
        "disclosure": DISCLOSURE,
    }
    return _cache_and_tag(guard, keys, result)


async def _locked_price_check(
    link: Mapping[str, object],
    keys: list[str],
    client: httpx.AsyncClient | None,
    guard: RateGuard,
) -> dict[str, object]:
    early = _before_sending(guard, keys, link)
    if early is not None:
        return early
    own_client = client is None
    active_client = client if client is not None else httpx.AsyncClient(headers=HEADERS, timeout=REQUEST_TIMEOUT_SECONDS)
    try:
        return await _run_search_and_fetch(active_client, link, keys, guard)
    finally:
        if own_client:
            await active_client.aclose()
