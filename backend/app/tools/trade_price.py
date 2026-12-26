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
import statistics
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable
from urllib.parse import quote

import httpx

from app.tools import trade as _trade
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
_TRUE_VALUES = {"1", "true", "yes", "on", "y", "t"}

DISCLOSURE = (
    "This price check uses the trade site's undocumented API (api/trade2). It is not approved by "
    "Grinding Gear Games and is used at your own risk."
)
DISABLED_MESSAGE = (
    "The live price check is turned off, so nothing was sent. When on, it runs your trade search and "
    "reads the cheapest listings through the trade site's undocumented API (api/trade2). That use is "
    "not approved by Grinding Gear Games and is at your own risk. To turn it on, open Settings in the "
    "app and switch on \"Live price check\"; the choice is saved. (Without the app: add the line "
    f"{ENABLE_ENV}=true to backend/.env, or set it as an environment variable of the process, e.g. in "
    "the `env` block of your MCP client config.) The trade search link works without it."
)

# Limits the API reported on 2026-12-18 ("max:period:penalty", seconds). Used until the
# first response tells us the live values, so the very first check is guarded too.
DEFAULT_RULES = {
    "search": "5:10:60,15:60:300,30:300:1800,600:21600:3600",
    "fetch": "12:4:10,16:12:300,50:300:300,1000:21600:1800",
}


def _saved_setting() -> bool | None:
    """The choice saved from the app's Settings dialog, or None when it was never made."""
    try:
        value = json.loads(SETTINGS_FILE.read_text(encoding="utf-8")).get(SETTING_KEY)
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, bool) else None


def _env_file_value() -> str | None:
    try:
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and name.strip().upper() == ENABLE_ENV:
                return value.split(" #", 1)[0].strip().strip("'\"")
    except OSError:
        pass
    return None


def price_check_status() -> dict[str, Any]:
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
    return bool(price_check_status()["enabled"])


def _parse_triples(header: str | None) -> list[tuple[int, int, int]]:
    out = []
    for part in (header or "").split(","):
        bits = part.strip().split(":")
        if len(bits) == 3 and all(b.strip().isdigit() for b in bits):
            out.append((int(bits[0]), int(bits[1]), int(bits[2])))
    return out


def format_wait(seconds: float) -> str:
    """12.3 -> '13 seconds', 61 -> '2 minutes', 3600 -> '60 minutes'."""
    s = max(1, math.ceil(seconds))
    if s < 60:
        return f"{s} second{'s' if s != 1 else ''}"
    m = math.ceil(s / 60)
    return f"{m} minute{'s' if m != 1 else ''}"


def budget(limit: int) -> int:
    """How many requests of a rule this tool may use: BUDGET_SHARE of it, never the last one."""
    return max(0, min(limit - 1, int(limit * BUDGET_SHARE)))


class RateGuard:
    """Tracks trade API rate limits per policy and refuses requests that would get close to them."""

    def __init__(self, clock: Callable[[], float] = time.time, state_path: Path | None = None) -> None:
        # Wall-clock time: timestamps saved by one process must mean the same to the next one
        self.clock = clock
        self.state_path = state_path
        self.rules: dict[str, list[tuple[int, int, int]]] = {p: _parse_triples(r) for p, r in DEFAULT_RULES.items()}
        self.sent: dict[str, deque[float]] = {p: deque() for p in DEFAULT_RULES}
        # start times of price checks that sent requests (own per-minute cap)
        self.checks: deque[float] = deque()
        # (time of response, [(hits, period, restricted_seconds)]) as last reported by the server
        self.server_state: dict[str, tuple[float, list[tuple[int, int, int]]]] = {}
        self.blocked_until: dict[str, float] = {}
        # query key -> (time, result); shared through the state file like the counters
        self.cache: dict[str, tuple[float, dict[str, Any]]] = {}
        # set when the state file could not be read or written: the counts cannot be trusted
        self.state_error: str | None = None

    # -- persistence (only with a state_path) -------------------------------------------
    def load(self) -> None:
        """Merge what other processes saved: their sent requests, the server's counters, blocks, cache."""
        if not self.state_path:
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except OSError as exc:
            self.state_error = f"could not read {self.state_path.name}: {exc}"
            return
        except ValueError:
            return
        if not isinstance(raw, dict):
            return
        with contextlib.suppress(TypeError, ValueError, AttributeError):
            for policy, rules in (raw.get("rules") or {}).items():
                parsed = [tuple(int(x) for x in r) for r in rules if len(r) == 3]
                if parsed:
                    self.rules[policy] = parsed
            for policy, times in (raw.get("sent") or {}).items():
                merged = sorted(set(self.sent.get(policy, deque())) | {float(t) for t in times})
                self.sent[policy] = deque(merged)
            self.checks = deque(sorted(set(self.checks) | {float(t) for t in raw.get("checks") or []}))
            for policy, (at, state) in (raw.get("server_state") or {}).items():
                if float(at) >= self.server_state.get(policy, (0.0, []))[0]:
                    self.server_state[policy] = (float(at), [tuple(int(x) for x in r) for r in state])
            for policy, until in (raw.get("blocked_until") or {}).items():
                self.blocked_until[policy] = max(self.blocked_until.get(policy, 0.0), float(until))
            for key, (at, result) in (raw.get("cache") or {}).items():
                if float(at) > self.cache.get(key, (0.0, {}))[0]:
                    self.cache[key] = (float(at), result)

    def save(self) -> bool:
        """Write the state file. False (and ``state_error`` set) when that was not possible."""
        if not self.state_path:
            return True
        now = self.clock()
        longest = {p: max((per for _, per, _ in r), default=0) for p, r in self.rules.items()}
        data = {
            "rules": {p: [list(r) for r in rules] for p, rules in self.rules.items()},
            "sent": {p: [t for t in q if now - t < longest.get(p, 0)] for p, q in self.sent.items()},
            "checks": [t for t in self.checks if now - t < CHECK_WINDOW_SECONDS],
            "server_state": {p: [at, [list(r) for r in st]] for p, (at, st) in self.server_state.items()},
            "blocked_until": {p: t for p, t in self.blocked_until.items() if t > now},
            "cache": {k: [at, res] for k, (at, res) in self.cache.items() if now - at < CACHE_TTL_SECONDS},
        }
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(f".{os.getpid()}.tmp")
            try:
                tmp.write_text(json.dumps(data), encoding="utf-8")
                for attempt in range(SAVE_ATTEMPTS):
                    try:
                        os.replace(tmp, self.state_path)
                        break
                    except PermissionError:
                        # Windows: a scanner or indexer briefly holds the file just written
                        if attempt == SAVE_ATTEMPTS - 1:
                            raise
                        time.sleep(0.02 * (attempt + 1))
            finally:
                with contextlib.suppress(OSError):
                    tmp.unlink()
        except (OSError, TypeError, ValueError) as exc:
            self.state_error = f"could not write {self.state_path.name}: {exc}"
            return False
        self.state_error = None
        return True

    def wait_needed(self, policy: str, count: int = 1) -> float:
        """Seconds until `count` more requests fit inside this tool's share of every rule; 0 = send now."""
        now = self.clock()
        wait = max(0.0, self.blocked_until.get(policy, 0.0) - now)
        sent = self.sent.setdefault(policy, deque())
        reported_at, reported = self.server_state.get(policy, (0.0, []))
        for limit, period, _penalty in self.rules.get(policy, []):
            ours = [t for t in sent if now - t < period]
            # The server's count also includes requests made elsewhere from this IP (the trade site
            # in a browser, other tools): trust it for as long as its window can still hold them.
            server_hits = next((h for h, p, _ in reported if p == period), 0) if now - reported_at < period else 0
            used = max(len(ours), server_hits)
            allowed = budget(limit)
            if used + count <= allowed:
                continue
            if count > allowed:
                # can never fit in this rule's share: wait a full window rather than pretend
                free_at = now + period
            elif len(ours) >= server_hits and ours:
                # oldest requests have to leave the window until `count` fit
                must_expire = used + count - allowed
                free_at = ours[min(must_expire, len(ours)) - 1] + period
            else:
                free_at = reported_at + period
            wait = max(wait, free_at - now)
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
        sent = self.sent.setdefault(policy, deque())
        sent.append(now)
        longest = max((p for _, p, _ in self.rules.get(policy, [])), default=0)
        while sent and now - sent[0] >= longest:
            sent.popleft()

    def block(self, seconds: float, policies: tuple[str, ...] = ("search", "fetch")) -> None:
        """Send nothing on these policies for `seconds` (the site refused or answered with a non-API page)."""
        until = self.clock() + seconds
        for policy in policies:
            self.blocked_until[policy] = max(self.blocked_until.get(policy, 0.0), until)

    def update(self, policy: str, headers: Any, status: int) -> None:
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


def _retry_after(headers: Any, default: float) -> float:
    try:
        return max(0.0, float(headers.get("retry-after") or default))
    except (TypeError, ValueError):
        return default


GUARD = RateGuard(state_path=STATE_PATH)
_lock = asyncio.Lock()


class LockBusy(Exception):
    pass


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
        if grave.read_bytes() != seen or time.time() - grave.stat().st_mtime <= STALE_LOCK_SECONDS:
            with contextlib.suppress(OSError):
                os.link(grave, lock)  # fails when a newer lock already exists: then theirs stands
    except OSError:
        pass
    with contextlib.suppress(OSError):
        grave.unlink()


@contextlib.asynccontextmanager
async def _process_lock(guard: RateGuard) -> AsyncIterator[None]:
    """Cross-process lock next to the state file (no-op for an in-memory guard)."""
    if not guard.state_path:
        yield
        return
    lock = guard.state_path.with_suffix(".lock")
    token = f"{os.getpid()}-{uuid.uuid4().hex}".encode()
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    while True:
        try:
            lock.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, token)
            finally:
                os.close(fd)  # closed at once so the file can be inspected and removed on Windows
            break
        except FileExistsError:
            _clear_stale_lock(lock)
        except OSError:
            pass  # e.g. Windows: the file is being deleted by its holder
        # Every failed attempt ends here: give up at the deadline, otherwise yield to the event loop.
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


def summarize_listings(items: list[dict[str, Any]], total: int, partial: bool = False) -> dict[str, Any]:
    """Cheapest listing and the median asking price among the cheapest listings (asking prices, not sales).

    The API returns listings sorted by value across currencies, so the first priced one is the cheapest.
    """
    by_currency: dict[str, list[float]] = {}
    cheapest = []
    first: tuple[float, str] | None = None
    read = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        price = (it.get("listing") or {}).get("price") or {}
        amount, currency = price.get("amount"), price.get("currency")
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            continue
        if not currency:
            continue
        read += 1
        if first is None:
            first = (amount, currency)
        by_currency.setdefault(currency, []).append(amount)
        item = it.get("item") or {}
        if len(cheapest) < CHEAPEST_SHOWN:
            name = " ".join(x for x in (item.get("name"), item.get("typeLine") or item.get("baseType")) if x)
            cheapest.append({
                "price": f"{_fmt_amount(amount)} {currency}",
                "item": name,
                "listed": (it.get("listing") or {}).get("indexed"),
            })
    matched = "10,000+" if total >= 10000 else str(total)  # the search API stops counting at 10,000
    if first is None:
        summary = f"No priced listings among the cheapest results ({matched} match)."
        if partial:
            summary += " Partial: not all of the cheapest listings could be read."
        return {"summary": summary, "total": total, "price": None, "cheapest_price": None,
                "other_currencies": [], "cheapest": cheapest,
                "reliability": {"listings": 0, "listings_read": 0, "low_confidence": True, "partial": partial,
                                "mixed_currency": False, "main_currency_share": None}}

    main = max(by_currency, key=lambda c: len(by_currency[c]))
    amounts = sorted(by_currency[main])
    # Drop the cheapest 10% when there are enough listings: bait listings that never sell sit there.
    trimmed = amounts[len(amounts) // 10:] if len(amounts) >= 10 else amounts
    price = {
        "currency": main,
        "min": _fmt_amount(amounts[0]),
        "median": _fmt_amount(statistics.median(trimmed)),
        "max": _fmt_amount(amounts[-1]),
        "listings": len(amounts),
    }
    cheapest_price = {"amount": _fmt_amount(first[0]), "currency": first[1]}
    others = [
        {"currency": c, "listings": len(v), "min": _fmt_amount(min(v))}
        for c, v in sorted(by_currency.items(), key=lambda kv: -len(kv[1])) if c != main
    ]
    share = len(amounts) / read
    reliability = {
        "listings": len(amounts),  # how many listings the median rests on
        "listings_read": read,
        "low_confidence": len(amounts) < MIN_LISTINGS_FOR_CONFIDENCE,
        "partial": partial,
        "mixed_currency": share < MAIN_CURRENCY_MIN_SHARE,
        "main_currency_share": round(share, 2),
    }
    n = len(amounts)
    summary = (
        f"Cheapest listing: {cheapest_price['amount']} {cheapest_price['currency']}. "
        f"Median asking price among the {n} cheapest {main} listing{'s' if n != 1 else ''}: "
        f"{price['median']} {main} (asking prices, not a market price). {matched} listings match."
    )
    if others:
        # The trade site sorts across currencies by value, so these sit among the same cheapest listings.
        also = ", ".join(f"{o['listings']} in {o['currency']} (from {o['min']})" for o in others)
        summary += f" Also listed: {also}."
    if reliability["low_confidence"]:
        summary += f" Low confidence: the median rests on only {n} listing{'s' if n != 1 else ''}."
    if reliability["mixed_currency"]:
        summary += (
            f" Mixed currencies: only {round(share * 100)}% of the {read} listings read are priced in {main}, "
            "so compare the currencies before relying on it."
        )
    if partial:
        summary += " Partial: not all of the cheapest listings could be read."
    return {"summary": summary, "total": total, "price": price, "cheapest_price": cheapest_price,
            "other_currencies": others, "cheapest": cheapest, "reliability": reliability}


def _fmt_amount(value: float) -> float | int:
    value = round(float(value), 2)
    return int(value) if value.is_integer() else value


def _link_fields(link: dict[str, Any] | None) -> dict[str, Any]:
    return {"url": link.get("url"), "league": link.get("league")} if link else {}


def _limited(wait: float, link: dict[str, Any] | None, own_cap: bool = False) -> dict[str, Any]:
    if own_cap:
        message = (
            f"This tool sends at most {MAX_CHECKS_PER_MINUTE} new price checks per minute, so no request was "
            f"sent. Try again in {format_wait(wait)}."
        )
    else:
        message = (
            f"The trade API limit is close, so no request was sent. Try again in {format_wait(wait)}. "
            "Going over the limit gets this IP locked out of trade for minutes."
        )
    return {"error": "rate_limited", "retry_after_seconds": math.ceil(wait), "message": message, **_link_fields(link)}


def _state_unavailable(guard: RateGuard, link: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "error": "state_unavailable",
        "message": (
            "No price check was sent: the request counter file (backend/data/trade_price_state.json) could "
            f"not be saved ({guard.state_error or 'unknown error'}), so the trade rate limit cannot be "
            "tracked safely. Fix the file's permissions or free disk space and try again."
        ),
        **_link_fields(link),
    }


def _memory_trade_data() -> dict[str, Any] | None:
    """Trade data this process already holds in memory, or None. Never touches the network."""
    try:
        cache = getattr(_trade, "_data_cache", None) or {}
        out = {}
        for kind in _trade.DATA_KINDS:
            entry = cache[kind]
            if not (isinstance(entry, tuple) and len(entry) == 2):
                return None
            out[kind] = entry[1]
        return out
    except Exception:
        return None


def _disabled(spec: dict[str, Any], data: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {"error": "price_check_disabled", "enable_with": f"{ENABLE_ENV}=true", "message": DISABLED_MESSAGE}
    if data:
        # the link is only included when it can be built from data already in memory
        with contextlib.suppress(Exception):
            out.update(_link_fields(build_trade_query(spec, data)))
    return out


def _refusal(link: dict[str, Any], data: dict[str, Any]) -> dict[str, Any] | None:
    """Reasons not to price this search at all. Nothing is sent and no rate-limit budget is spent."""
    base = {"url": link["url"], "league": link["league"], "warnings": link["warnings"]}
    if link.get("unresolved"):
        # A dropped filter would price a broader search (any ring instead of the ring asked for).
        # Mod text that could mean several trade stats is dropped too; its candidates come along.
        candidates = [c for c in link.get("stat_candidates") or [] if isinstance(c, dict)]
        hint = ""
        if candidates:
            hint = " Candidates: " + "; ".join(
                f"'{c.get('requested')}' could be "
                + ", ".join(f"'{o.get('text')}'" for o in c.get("candidates") or [] if isinstance(o, dict))
                for c in candidates
            ) + ". Repeat the check with the exact text of the one that is meant."
        return {
            **base,
            "error": "unresolved_filters",
            "unresolved": link["unresolved"],
            **({"stat_candidates": candidates} if candidates else {}),
            "message": (
                "No price check was sent because these filters could not be matched: "
                + "; ".join(link["unresolved"])
                + ". Use English PoE 2 names and mod text (exact lines from the game client work in any client language) and try again."
                + hint
            ),
        }
    fuzzy = [
        {"requested": s.get("requested"), "matched": s.get("matched"), "alternatives": s.get("alternatives") or []}
        for s in link.get("resolved_stats") or [] if s.get("exact") is False
    ]
    if fuzzy:
        # A guessed mod is a different mod: its price says nothing about the item asked for.
        def describe(f: dict[str, Any]) -> str:
            alts = ", ".join(f"'{a.get('text')}'" for a in f["alternatives"] if isinstance(a, dict))
            return f"'{f['requested']}' (closest: '{f['matched']}'" + (f"; other candidates: {alts})" if alts else ")")

        return {
            **base,
            "error": "fuzzy_filters",
            "fuzzy": fuzzy,
            "message": (
                "No price check was sent because these mods were not matched exactly, and a near match would "
                "price a different mod: " + "; ".join(describe(f) for f in fuzzy)
                + ". Repeat the check with the exact mod text of the one that is meant."
            ),
        }
    valid = sorted(str(lg.get("id")) for lg in data.get("leagues") or [] if isinstance(lg, dict) and lg.get("id"))
    if link["league"] not in valid:
        return {
            **base,
            "error": "unknown_league",
            "valid_leagues": valid,
            "message": (
                f"No price check was sent because '{link['league']}' is not a trade league the site lists. "
                f"Valid leagues: {', '.join(valid) or 'none could be read'}."
            ),
        }
    query = (link.get("query") or {}).get("query") or {}
    if not (query.get("name") or query.get("type") or query.get("stats") or query.get("filters")):
        return {
            **base,
            "error": "no_filters",
            "message": (
                "No price check was sent because the search has no filters: it would price every listing in "
                "the league. Give an item name, a base type, a category or at least one mod."
            ),
        }
    return None


def _before_sending(guard: RateGuard, keys: list[str], link: dict[str, Any] | None) -> dict[str, Any] | None:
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


async def price_check(
    spec: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
    guard: RateGuard = GUARD,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Price-check the search a trade link would open. Never waits on a rate limit: it refuses instead."""
    data = data or _memory_trade_data()
    if not price_check_enabled():
        return _disabled(spec, data)

    spec_key = "spec:" + json.dumps(spec, sort_keys=True, default=str)
    try:
        if data is None:
            # Building the query needs the trade data, which may have to be downloaded. First see,
            # without any network access, whether this check is cached or would be refused anyway.
            async with _lock, _process_lock(guard):
                guard.load()
                early = _before_sending(guard, [spec_key], None)
            if early:
                return early
            try:
                data = await load_trade_data()
            except Exception as exc:
                return {
                    "error": "trade_data_unavailable",
                    "message": f"Could not load official trade data from pathofexile.com: {exc}",
                }
        link = build_trade_query(spec, data)
        refusal = _refusal(link, data)
        if refusal:
            return refusal
        keys = [spec_key, json.dumps([link["league"], link["query"]], sort_keys=True)]
        async with _lock, _process_lock(guard):
            guard.load()
            try:
                return await _locked_price_check(link, keys, client, guard)
            finally:
                guard.save()
    except LockBusy:
        return {"error": "busy", "message": "Another price check is running. Try again in a few seconds."}


def _refusal_detail(resp: httpx.Response) -> str:
    """The reason in the trade site's JSON error, as one short line of printable text ("" without one)."""
    try:
        body = resp.json()
    except (ValueError, RecursionError):
        return ""
    reason = body.get("error") if isinstance(body, dict) else None
    if isinstance(reason, dict):
        reason = reason.get("message")
    if not isinstance(reason, str):
        return ""
    return "".join(c for c in " ".join(reason[:1000].split()) if c.isprintable())[:200]


async def _request(
    guard: RateGuard, policy: str, send: Callable[[], Awaitable[httpx.Response]], link: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Send one counted request. Returns (JSON object, None) or (None, structured error)."""
    guard.record_sent(policy)
    if not guard.save():  # the count must be on disk before the request leaves
        return None, _state_unavailable(guard, link)
    what = f"Trade {policy}"
    try:
        resp = await send()
    except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
        kind = "timed out" if isinstance(exc, httpx.TimeoutException) else f"failed ({type(exc).__name__})"
        return None, {"error": "network_error", "message": f"{what} request {kind}; no price was read. Try again later."}
    status = resp.status_code
    guard.update(policy, resp.headers, status)
    payload: Any = None
    error: dict[str, Any] | None = None
    if status == 429:
        error = _limited(guard.wait_needed(policy), link)
    elif status in (403, 503):
        wait = max(BLOCK_BACKOFF_SECONDS, _retry_after(resp.headers, 0.0))
        guard.block(wait)
        error = {
            "error": "trade_site_blocked",
            "retry_after_seconds": math.ceil(wait),
            "message": (
                f"The trade site refused the request (HTTP {status}). No price was read and no further price "
                f"check will be sent for {format_wait(wait)}."
            ),
        }
    elif status != 200:
        detail = _refusal_detail(resp)
        suffix = f" ({detail})" if detail else ""
        error = {
            "error": "trade_http_error",
            "status": status,
            **({"detail": detail} if detail else {}),
            "message": f"{what} failed (HTTP {status}){suffix}; no price was read.",
        }
    else:
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            # e.g. a Cloudflare challenge page served with status 200
            guard.block(BLOCK_BACKOFF_SECONDS)
            error = {
                "error": "unexpected_response",
                "retry_after_seconds": BLOCK_BACKOFF_SECONDS,
                "message": (
                    f"{what} did not return trade data (the site answered with something else, such as a "
                    f"challenge page). No price was read and no further price check will be sent for "
                    f"{format_wait(BLOCK_BACKOFF_SECONDS)}."
                ),
            }
    guard.save()
    if error:
        return None, {**error, **_link_fields(link)}
    return payload, None


async def _locked_price_check(
    link: dict[str, Any], keys: list[str], client: httpx.AsyncClient | None, guard: RateGuard
) -> dict[str, Any]:
    early = _before_sending(guard, keys, link)
    if early:
        return early
    base = {"url": link["url"], "league": link["league"], "warnings": link["warnings"]}

    def remember(result: dict[str, Any]) -> dict[str, Any]:
        now = guard.clock()
        for key in keys:
            guard.cache[key] = (now, result)
        return {**result, "cached": False}

    own_client = client is None
    client = client or httpx.AsyncClient(headers=HEADERS, timeout=REQUEST_TIMEOUT_SECONDS)
    partial = False
    try:
        guard.record_check()
        url = SEARCH_URL.format(league=quote(link["league"]))
        found, error = await _request(guard, "search", lambda: client.post(url, json=link["query"]), link)
        if error:
            return {**base, **error}
        ids = [i for i in (found.get("result") or []) if isinstance(i, str)] if isinstance(found.get("result"), list) else []
        try:
            total = int(found.get("total") or len(ids))
        except (TypeError, ValueError):
            total = len(ids)
        if not ids:
            return remember({
                **base, "summary": "No listings match these filters right now.", "total": 0,
                "price": None, "cheapest_price": None, "other_currencies": [], "cheapest": [],
                "reliability": {"listings": 0, "listings_read": 0, "low_confidence": True, "partial": False,
                                "mixed_currency": False, "main_currency_share": None},
                "disclosure": DISCLOSURE,
            })

        items: list[dict[str, Any]] = []
        for start in range(0, min(len(ids), LISTINGS_TO_READ), FETCH_BATCH):
            wait = guard.wait_needed("fetch", 1)
            if wait > 0:
                if items:
                    partial = True
                    break  # summarise what we already have rather than risk the limit
                return {**base, **_limited(wait, link)}
            fetch_url = FETCH_URL.format(ids=",".join(ids[start:start + FETCH_BATCH]), query_id=quote(str(found.get("id", ""))))
            got, error = await _request(guard, "fetch", lambda: client.get(fetch_url), link)
            if error:
                if items:
                    partial = True
                    break
                return {**base, **error}
            batch = got.get("result")
            items.extend(x for x in (batch if isinstance(batch, list) else []) if x)
    finally:
        if own_client:
            await client.aclose()

    return remember({
        **base,
        **summarize_listings(items, total, partial=partial),
        "note": "Asking prices of live listings (instant buyout / in person), cheapest first; not completed sales.",
        "disclosure": DISCLOSURE,
    })
