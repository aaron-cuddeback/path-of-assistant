from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from app.tools import trade_price
from app.tools.trade_price import RateGuard, format_wait, price_check, summarize_listings
from tests.test_trade import DATA


@pytest.fixture(autouse=True)
def _price_check_on(monkeypatch, tmp_path):
    """The feature is opt-in: tests run with it switched on unless they say otherwise.

    ENV_FILE points at a file that does not exist so the developer's own backend/.env is never read.
    """
    monkeypatch.setenv(trade_price.ENABLE_ENV, "true")
    monkeypatch.setattr(trade_price, "ENV_FILE", tmp_path / "no.env")
    monkeypatch.setattr(trade_price, "SETTINGS_FILE", tmp_path / "no_settings.json")


async def _no_network(*_a, **_k):
    raise AssertionError("trade data was requested")


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def listing(amount, currency="exalted", name="Rage Gyre", base="Iron Ring"):
    return {
        "listing": {"price": {"type": "~b/o", "amount": amount, "currency": currency}, "indexed": "2026-12-17T10:00:00Z"},
        "item": {"name": name, "typeLine": base},
    }


SEARCH_HEADERS = {
    "x-rate-limit-ip": "5:10:60,15:60:300,30:300:1800",
    "x-rate-limit-ip-state": "1:10:0,1:60:0,1:300:0",
}
FETCH_HEADERS = {
    "x-rate-limit-ip": "12:4:10,16:12:300,50:300:300",
    "x-rate-limit-ip-state": "1:4:0,1:12:0,1:300:0",
}


def test_format_wait():
    assert format_wait(0.2) == "1 second"
    assert format_wait(9.1) == "10 seconds"
    assert format_wait(60) == "1 minute"
    assert format_wait(61) == "2 minutes"


def test_guard_refuses_before_the_limit_and_says_when():
    clock = Clock()
    guard = RateGuard(clock)
    # search allows 5 per 10 s; this tool uses at most half of a rule, so it stops after 2
    assert trade_price.budget(5) == 2 and trade_price.budget(30) == 15 and trade_price.budget(1) == 0
    for _ in range(2):
        assert guard.wait_needed("search") == 0
        guard.record_sent("search")
        clock.t += 1
    wait = guard.wait_needed("search")
    assert wait > 0
    # the first request (t=1000) leaves the 10 s window at t=1010; now t=1002
    assert abs(wait - 8) < 1e-6
    clock.t += wait
    assert guard.wait_needed("search") == 0


def test_guard_trusts_the_servers_count_of_requests_made_elsewhere():
    clock = Clock()
    guard = RateGuard(clock)
    # the browser already used 4 of the 5 searches allowed per 10 s from this IP
    guard.update("search", {"x-rate-limit-ip": "5:10:60", "x-rate-limit-ip-state": "4:10:0"}, 200)
    assert guard.wait_needed("search") == 10
    clock.t += 10
    assert guard.wait_needed("search") == 0


def test_guard_honours_restriction_and_429():
    clock = Clock()
    guard = RateGuard(clock)
    guard.update("search", {"x-rate-limit-ip": "5:10:60", "x-rate-limit-ip-state": "6:10:60"}, 200)
    assert guard.wait_needed("search") == 60
    guard2 = RateGuard(clock)
    guard2.update("fetch", {"retry-after": "30"}, 429)
    assert guard2.wait_needed("fetch") == 30


def test_guard_checks_room_for_several_requests():
    clock = Clock()
    guard = RateGuard(clock)
    guard.update("fetch", {"x-rate-limit-ip": "12:4:10", "x-rate-limit-ip-state": "0:4:0"}, 200)
    for _ in range(5):
        guard.record_sent("fetch")
    assert guard.wait_needed("fetch", 1) == 0  # 6th of 12 is still inside our half
    assert guard.wait_needed("fetch", 2) > 0  # the 7th would eat into the user's half


def test_summary_uses_main_currency_and_drops_bait():
    items = [listing(0.01)] + [listing(a) for a in (2, 2, 3, 3, 3, 4, 5, 6, 8)] + [listing(1, "divine")]
    out = summarize_listings(items, total=391)
    assert out["price"] == {"currency": "exalted", "min": 0.01, "median": 3, "max": 8, "listings": 10}
    assert out["cheapest_price"] == {"amount": 0.01, "currency": "exalted"}
    assert out["other_currencies"] == [{"currency": "divine", "listings": 1, "min": 1}]
    assert out["cheapest"][0] == {"price": "0.01 exalted", "item": "Rage Gyre Iron Ring", "listed": "2026-12-17T10:00:00Z"}
    assert len(out["cheapest"]) == 5
    assert out["summary"].startswith(
        "Cheapest listing: 0.01 exalted. Median asking price among the 10 cheapest exalted listings: 3 exalted "
        "(asking prices, not a market price)."
    )
    assert "391 listings match" in out["summary"]
    assert out["summary"].endswith("Also listed: 1 in divine (from 1).")
    assert out["reliability"] == {
        "listings": 10, "listings_read": 11, "low_confidence": False, "partial": False,
        "mixed_currency": False, "main_currency_share": 0.91,
    }


def test_cheapest_is_the_first_listing_in_its_own_currency():
    # The API sorts by value across currencies: 8 exalted listings come before 12 dearer divine ones.
    items = [listing(a) for a in (5, 6, 7, 8, 9, 10, 11, 12)] + [listing(1 + i, "divine") for i in range(12)]
    out = summarize_listings(items, total=40)
    assert out["cheapest_price"] == {"amount": 5, "currency": "exalted"}
    assert out["summary"].startswith("Cheapest listing: 5 exalted. ")
    assert "Cheapest listing: 1 divine" not in out["summary"]
    assert out["price"]["currency"] == "divine" and out["price"]["listings"] == 12
    assert "Median asking price among the 12 cheapest divine listings" in out["summary"]
    assert "not a market price" in out["summary"]
    # 12 of 20 = exactly 60%: not flagged; one fewer divine listing is
    assert out["reliability"]["mixed_currency"] is False
    mixed = summarize_listings(items[:-3], total=40)  # 9 divine of 17
    assert mixed["reliability"]["mixed_currency"] is True
    assert mixed["reliability"]["main_currency_share"] == 0.53
    assert "Mixed currencies: only 53% of the 17 listings read are priced in divine" in mixed["summary"]


def test_summary_flags_few_listings_and_partial_reads():
    out = summarize_listings([listing(3), listing(4)], total=2)
    assert out["reliability"]["listings"] == 2
    assert out["reliability"]["low_confidence"] is True
    assert "Low confidence: the median rests on only 2 listings." in out["summary"]
    five = summarize_listings([listing(3)] * 5, total=5)
    assert five["reliability"]["low_confidence"] is False and "Low confidence" not in five["summary"]
    part = summarize_listings([listing(3)] * 10, total=391, partial=True)
    assert part["reliability"]["partial"] is True
    assert "Partial: not all of the cheapest listings could be read." in part["summary"]
    none = summarize_listings([{"listing": {}, "item": {}}], total=1)
    assert none["price"] is None and none["cheapest_price"] is None
    assert none["reliability"]["listings"] == 0 and none["reliability"]["low_confidence"] is True


def test_summary_says_10000_plus_at_the_api_cap():
    out = summarize_listings([listing(1)], total=10000)
    assert "10,000+ listings match" in out["summary"]


def _client(calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.method == "POST":
            return httpx.Response(200, headers=SEARCH_HEADERS,
                                  json={"id": "Q1", "total": 391, "result": [f"id{i}" for i in range(25)]})
        n = len(request.url.path.rsplit("/", 1)[1].split(","))
        return httpx.Response(200, headers=FETCH_HEADERS, json={"result": [listing(1 + i % 3) for i in range(n)]})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_price_check_reads_two_batches_and_caches(tmp_path):
    calls: list[httpx.Request] = []
    spec = {"category": "ring", "rarity": "rare", "stats": ["+60 to maximum Life"]}
    state = tmp_path / "state.json"

    async def run():
        async with _client(calls) as client:
            # two guards on the same state file = two poe2_tool.py processes, one after the other
            first = await price_check(spec, client=client, guard=RateGuard(state_path=state), data=DATA)
            second = await price_check(spec, client=client, guard=RateGuard(state_path=state), data=DATA)
        return first, second

    first, second = asyncio.run(run())
    assert [c.method for c in calls] == ["POST", "GET", "GET"]  # 1 search + 2 fetches of 10, then cache
    assert "/api/trade2/search/poe2/" in str(calls[0].url)
    assert "query=Q1" in str(calls[1].url)
    assert first["price"]["listings"] == 20
    assert first["total"] == 391
    assert first["url"].startswith("https://www.pathofexile.com/trade2/search/poe2/")
    assert first["cached"] is False and second["cached"] is True
    # every successful result says what it used, cached or not
    assert first["disclosure"] == trade_price.DISCLOSURE == second["disclosure"]
    assert "undocumented" in first["disclosure"] and "not approved by Grinding Gear Games" in first["disclosure"]
    assert "own risk" in first["disclosure"]
    assert first["reliability"]["listings"] == 20 and first["reliability"]["partial"] is False


def test_price_check_sends_nothing_near_the_limit():
    clock = Clock()
    guard = RateGuard(clock)
    for _ in range(2):  # half of the 5 searches allowed per 10 s
        guard.record_sent("search")
    calls: list[httpx.Request] = []

    async def run():
        async with _client(calls) as client:
            return await price_check({"category": "ring"}, client=client, guard=guard, data=DATA)

    out = asyncio.run(run())
    assert calls == []
    assert out["error"] == "rate_limited"
    assert out["retry_after_seconds"] == 10
    assert "Try again in 10 seconds" in out["message"]
    assert out["url"].startswith("https://www.pathofexile.com/trade2/")


def test_price_check_on_429_returns_retry_message():

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "120"}, text="Rate limit exceeded")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await price_check({"category": "ring"}, client=client, guard=RateGuard(), data=DATA)

    out = asyncio.run(run())
    assert out["error"] == "rate_limited"
    assert out["retry_after_seconds"] == 120
    assert "2 minutes" in out["message"]


# --- state shared between processes ------------------------------------------------------
# The web app's agent runs `poe2_tool.py trade-price` as a new process for every check, so
# everything the guard knows has to survive in the state file.


def test_a_new_process_sees_the_searches_of_the_previous_ones(tmp_path):
    state = tmp_path / "state.json"
    script = (
        "import sys; sys.path.insert(0, sys.argv[2]);"
        "from pathlib import Path; from app.tools.trade_price import RateGuard;"
        "g = RateGuard(state_path=Path(sys.argv[1])); g.load();"
        "g.record_sent('search'); g.save()"
    )
    backend = str(Path(__file__).resolve().parents[1])
    for _ in range(2):  # two separate processes, one search each
        subprocess.run([sys.executable, "-c", script, str(state), backend], check=True)
    guard = RateGuard(state_path=state)
    guard.load()
    assert len(guard.sent["search"]) == 2
    wait = guard.wait_needed("search")
    assert 0 < wait <= 10  # 2 of 5 used: that is this tool's half, so refuse until the oldest expires


def test_state_survives_between_guards(tmp_path):
    clock = Clock()
    state = tmp_path / "state.json"
    first = RateGuard(clock, state_path=state)
    first.update("search", {"x-rate-limit-ip": "7:10:60", "x-rate-limit-ip-state": "2:10:0"}, 200)
    first.update("fetch", {"retry-after": "30"}, 429)
    first.cache["k"] = (clock.t, {"summary": "x"})
    first.save()

    second = RateGuard(clock, state_path=state)
    second.load()
    assert second.rules["search"] == [(7, 10, 60)]  # live limits learned by the earlier process
    assert second.server_state["search"] == (clock.t, [(2, 10, 0)])
    assert second.wait_needed("search", 1) == 0  # 2 + 1 <= 3 (half of 7)
    assert second.wait_needed("search", 2) == 10
    assert second.wait_needed("fetch") == 30  # the 429 block is still honoured
    assert second.cache["k"] == (clock.t, {"summary": "x"})


def test_load_merges_instead_of_overwriting(tmp_path):
    clock = Clock()
    state = tmp_path / "state.json"
    other = RateGuard(clock, state_path=state)
    other.record_sent("search")
    other.save()
    clock.t += 1
    mine = RateGuard(clock, state_path=state)
    mine.record_sent("search")
    mine.load()
    assert list(mine.sent["search"]) == [1000.0, 1001.0]
    # an older server reading in the file does not replace a newer one already held
    mine.server_state["search"] = (clock.t, [(3, 10, 0)])
    other.server_state["search"] = (clock.t - 1, [(1, 10, 0)])
    other.save()
    mine.load()
    assert mine.server_state["search"] == (clock.t, [(3, 10, 0)])
    # a block saved elsewhere is not shortened by a shorter one held here
    other.blocked_until["fetch"] = clock.t + 50
    other.save()
    mine.blocked_until["fetch"] = clock.t + 5
    mine.load()
    assert mine.wait_needed("fetch") == 50


def test_save_drops_what_has_expired(tmp_path):
    clock = Clock()
    state = tmp_path / "state.json"
    guard = RateGuard(clock, state_path=state)
    guard.record_sent("search")
    guard.update("fetch", {"retry-after": "5"}, 429)
    guard.cache["old"] = (clock.t, {"summary": "old"})
    clock.t += 21600  # past the longest search window, the block and the cache TTL
    guard.cache["new"] = (clock.t, {"summary": "new"})
    guard.record_sent("search")
    guard.save()
    raw = json.loads(state.read_text(encoding="utf-8"))
    assert raw["sent"]["search"] == [clock.t]
    assert raw["blocked_until"] == {}
    assert list(raw["cache"]) == ["new"]


def test_a_broken_state_file_is_ignored(tmp_path):
    state = tmp_path / "state.json"
    state.write_text("{not json", encoding="utf-8")
    guard = RateGuard(state_path=state)
    guard.load()
    assert guard.wait_needed("search") == 0


def test_a_check_waits_for_another_process_and_gives_up_when_it_takes_too_long(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    lock = state.with_suffix(".lock")
    lock.write_text("", encoding="utf-8")  # another process is mid-check
    monkeypatch.setattr(trade_price, "LOCK_TIMEOUT_SECONDS", 0.2)
    calls: list[httpx.Request] = []

    async def run():
        async with _client(calls) as client:
            return await price_check({"category": "ring"}, client=client, guard=RateGuard(state_path=state), data=DATA)

    out = asyncio.run(run())
    assert out["error"] == "busy"
    assert "Try again in a few seconds" in out["message"]
    assert calls == []
    assert lock.exists()  # someone else's lock is not removed


def test_a_stale_lock_from_a_crashed_process_is_cleared(tmp_path):
    state = tmp_path / "state.json"
    lock = state.with_suffix(".lock")
    lock.write_text("", encoding="utf-8")
    old = time.time() - trade_price.STALE_LOCK_SECONDS - 5
    os.utime(lock, (old, old))
    calls: list[httpx.Request] = []

    async def run():
        async with _client(calls) as client:
            return await price_check({"category": "ring"}, client=client, guard=RateGuard(state_path=state), data=DATA)

    out = asyncio.run(run())
    assert "error" not in out
    assert len(calls) == 3
    assert not lock.exists()  # released after the check
    assert len(json.loads(state.read_text(encoding="utf-8"))["sent"]["search"]) == 1


def test_the_default_guard_persists_to_the_data_folder():
    assert trade_price.GUARD.state_path == trade_price.STATE_PATH
    assert trade_price.STATE_PATH.parent.name == "data"
    assert trade_price.GUARD.clock is time.time  # wall clock: comparable across processes


def test_save_prunes_old_requests_even_without_a_new_one(tmp_path):
    clock = Clock()
    state = tmp_path / "state.json"
    guard = RateGuard(clock, state_path=state)
    guard.record_sent("search")
    clock.t += 21600  # nothing sent since: only save() can drop the old timestamp
    guard.save()
    assert json.loads(state.read_text(encoding="utf-8"))["sent"]["search"] == []


def test_a_cached_price_older_than_five_minutes_is_checked_again(tmp_path):
    clock = Clock()
    state = tmp_path / "state.json"
    calls: list[httpx.Request] = []

    async def run():
        async with _client(calls) as client:
            await price_check({"category": "ring"}, client=client, guard=RateGuard(clock, state_path=state), data=DATA)
            clock.t += trade_price.CACHE_TTL_SECONDS - 1
            fresh = await price_check({"category": "ring"}, client=client, guard=RateGuard(clock, state_path=state), data=DATA)
            clock.t += 2
            stale = await price_check({"category": "ring"}, client=client, guard=RateGuard(clock, state_path=state), data=DATA)
        return fresh, stale

    fresh, stale = asyncio.run(run())
    assert fresh["cached"] is True
    assert stale["cached"] is False
    assert [c.method for c in calls] == ["POST", "GET", "GET"] * 2


def test_price_check_refuses_when_search_fits_but_both_fetches_do_not():
    clock = Clock()
    guard = RateGuard(clock)
    for _ in range(5):  # fetch allows 12 per 4 s: in our half (6) only one more fits, the check needs two
        guard.record_sent("fetch")
    assert guard.wait_needed("search") == 0
    calls: list[httpx.Request] = []

    async def run():
        async with _client(calls) as client:
            return await price_check({"category": "ring"}, client=client, guard=guard, data=DATA)

    out = asyncio.run(run())
    assert out["error"] == "rate_limited"
    assert calls == []  # not even the search: it would be wasted without its fetches


def test_price_check_refuses_when_a_filter_could_not_be_matched():
    calls = []

    async def run():
        async with _client(calls) as client:
            return await price_check(
                {"category": "ring", "stats": ["+60 do maksymalnego życia"]},
                client=client, guard=RateGuard(), data=DATA,
            )

    out = asyncio.run(run())
    assert calls == []  # nothing was sent, so no rate-limit budget is spent on a wrong search
    assert out["error"] == "unresolved_filters"
    assert out["unresolved"] == ["stat: +60 do maksymalnego życia"]
    assert "English" in out["message"] and out["url"]


# --- opt-in switch -----------------------------------------------------------------------


def test_the_price_check_is_off_by_default_and_sends_nothing(monkeypatch):
    monkeypatch.delenv(trade_price.ENABLE_ENV)
    monkeypatch.setattr(trade_price, "load_trade_data", _no_network)
    monkeypatch.setattr(trade_price, "_memory_trade_data", lambda: None)
    assert trade_price.price_check_enabled() is False
    calls: list[httpx.Request] = []

    async def run():
        async with _client(calls) as client:
            return await price_check({"category": "ring"}, client=client, guard=RateGuard())

    out = asyncio.run(run())
    assert calls == []
    assert out["error"] == "price_check_disabled"
    assert "url" not in out  # building the link would have needed the network
    msg = out["message"]
    assert "undocumented API" in msg and "not approved by Grinding Gear Games" in msg and "own risk" in msg
    assert "TRADE_PRICE_CHECK_ENABLED=true" in msg and "backend/.env" in msg


def test_a_disabled_check_still_gives_the_link_when_no_network_is_needed(monkeypatch):
    monkeypatch.setenv(trade_price.ENABLE_ENV, "false")
    out = asyncio.run(price_check({"category": "ring"}, guard=RateGuard(), data=DATA))
    assert out["error"] == "price_check_disabled"
    assert out["url"].startswith("https://www.pathofexile.com/trade2/search/poe2/")


def test_the_switch_is_read_from_the_environment_or_backend_env_file(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    monkeypatch.setattr(trade_price, "ENV_FILE", env_file)
    monkeypatch.delenv(trade_price.ENABLE_ENV)
    assert trade_price.price_check_enabled() is False  # no file, no variable
    env_file.write_text("CLI_PROVIDER=agy\n# TRADE_PRICE_CHECK_ENABLED=true\n", encoding="utf-8")
    assert trade_price.price_check_enabled() is False  # a commented-out line does not count
    env_file.write_text("CLI_PROVIDER=agy\nTRADE_PRICE_CHECK_ENABLED=true\n", encoding="utf-8")
    assert trade_price.price_check_enabled() is True
    env_file.write_text('TRADE_PRICE_CHECK_ENABLED="True"  # opted in\n', encoding="utf-8")
    assert trade_price.price_check_enabled() is True
    monkeypatch.setenv(trade_price.ENABLE_ENV, "0")  # the process environment wins over the file
    assert trade_price.price_check_enabled() is False
    monkeypatch.setenv(trade_price.ENABLE_ENV, "1")
    env_file.write_text("TRADE_PRICE_CHECK_ENABLED=false\n", encoding="utf-8")
    assert trade_price.price_check_enabled() is True


def test_the_setting_exists_in_config_and_is_off_by_default(monkeypatch):
    from app.config import Settings

    monkeypatch.delenv(trade_price.ENABLE_ENV)
    assert Settings(_env_file=None).trade_price_check_enabled is False
    monkeypatch.setenv(trade_price.ENABLE_ENV, "true")
    assert Settings(_env_file=None).trade_price_check_enabled is True


# --- nothing is sent when the answer is already known -------------------------------------


def test_a_blocked_or_over_budget_check_does_not_even_load_trade_data(monkeypatch):
    monkeypatch.setattr(trade_price, "load_trade_data", _no_network)
    monkeypatch.setattr(trade_price, "_memory_trade_data", lambda: None)
    clock = Clock()
    blocked = RateGuard(clock)
    blocked.update("search", {"retry-after": "90"}, 429)
    out = asyncio.run(price_check({"category": "ring"}, guard=blocked))
    assert out["error"] == "rate_limited" and out["retry_after_seconds"] == 90

    busy = RateGuard(clock)
    for _ in range(2):
        busy.record_sent("search")
    out = asyncio.run(price_check({"category": "ring"}, guard=busy))
    assert out["error"] == "rate_limited" and out["retry_after_seconds"] == 10


def test_a_cache_hit_needs_no_trade_data(monkeypatch, tmp_path):
    state = tmp_path / "state.json"
    calls: list[httpx.Request] = []
    spec = {"category": "ring", "rarity": "rare"}

    async def run():
        async with _client(calls) as client:
            first = await price_check(spec, client=client, guard=RateGuard(state_path=state), data=DATA)
            # a later process: no trade data in memory, and downloading it would fail the test
            monkeypatch.setattr(trade_price, "load_trade_data", _no_network)
            monkeypatch.setattr(trade_price, "_memory_trade_data", lambda: None)
            second = await price_check(dict(spec), client=client, guard=RateGuard(state_path=state))
        return first, second

    first, second = asyncio.run(run())
    assert len(calls) == 3
    assert second["cached"] is True and second["summary"] == first["summary"]


def test_trade_data_that_cannot_be_loaded_is_a_structured_error(monkeypatch):
    async def boom():
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(trade_price, "load_trade_data", boom)
    monkeypatch.setattr(trade_price, "_memory_trade_data", lambda: None)
    out = asyncio.run(price_check({"category": "ring"}, guard=RateGuard()))
    assert out["error"] == "trade_data_unavailable" and "no route" in out["message"]


# --- searches that must not be priced -----------------------------------------------------


def _refused(spec, monkeypatch=None, link_patch=None):
    calls: list[httpx.Request] = []
    if link_patch:
        real = trade_price.build_trade_query
        monkeypatch.setattr(trade_price, "build_trade_query", lambda s, d: {**real(s, d), **link_patch})

    async def run():
        async with _client(calls) as client:
            return await price_check(spec, client=client, guard=RateGuard(), data=DATA)

    out = asyncio.run(run())
    assert calls == []
    return out


def test_price_check_refuses_a_fuzzy_matched_mod(monkeypatch):
    fuzzy = [{
        "requested": "increased Life", "matched": "#% increased maximum Life", "id": "explicit.stat_983749596",
        "type": "explicit", "exact": False,
        "alternatives": [{"id": "x.1", "text": "#% increased Life Regeneration rate", "type": "explicit"}],
    }]
    out = _refused({"category": "ring", "stats": ["increased Life"]}, monkeypatch, {"resolved_stats": fuzzy})
    assert out["error"] == "fuzzy_filters"
    assert out["fuzzy"] == [{
        "requested": "increased Life", "matched": "#% increased maximum Life",
        "alternatives": fuzzy[0]["alternatives"],
    }]
    assert "'increased Life'" in out["message"] and "#% increased maximum Life" in out["message"]
    assert "#% increased Life Regeneration rate" in out["message"]
    assert out["url"]


def test_price_check_refuses_an_unknown_league(monkeypatch):
    # refused here even if the link builder only warns about the league
    out = _refused({"category": "ring", "league": "Settlers of Nowhere"}, monkeypatch, {"unresolved": []})
    assert out["error"] == "unknown_league"
    assert "Conquerors of Wraeclast" in out["valid_leagues"]
    assert "Settlers of Nowhere" in out["message"] and "Standard" in out["message"]


def test_price_check_refuses_a_search_without_filters():
    for spec in ({}, {"league": "Standard"}, {"status": "securable"}):
        out = _refused(spec)
        assert out["error"] == "no_filters", spec
        assert "no filters" in out["message"]


# --- own cap and the user's reserve -------------------------------------------------------


def test_at_most_four_uncached_checks_per_minute_shared_through_the_state_file(tmp_path):
    clock = Clock()
    state = tmp_path / "state.json"
    calls: list[httpx.Request] = []
    assert trade_price.MAX_CHECKS_PER_MINUTE == 4

    async def run():
        outs = []
        async with _client(calls) as client:
            for i in range(5):
                # a new guard each time = a new process; 13 s apart keeps every API rule satisfied
                guard = RateGuard(clock, state_path=state)
                outs.append(await price_check({"category": "ring", "min_item_level": i}, client=client, guard=guard, data=DATA))
                clock.t += 13
            clock.t = 1000.0 + 60
            again = await price_check({"category": "ring", "min_item_level": 4}, client=client,
                                      guard=RateGuard(clock, state_path=state), data=DATA)
        return outs, again

    outs, again = asyncio.run(run())
    assert all("error" not in o for o in outs[:4])
    assert outs[4]["error"] == "rate_limited"
    assert "at most 4 new price checks per minute" in outs[4]["message"]
    assert outs[4]["retry_after_seconds"] == 8  # the first check (t=1000) leaves the minute at t=1060; now t=1052
    assert len(calls) == 15  # four checks, none for the refused one, one more after the minute
    assert len(json.loads(state.read_text(encoding="utf-8"))["checks"]) >= 1
    assert "error" not in again


def test_the_tool_leaves_half_of_the_five_minute_search_budget_to_the_browser():
    clock = Clock()
    guard = RateGuard(clock)
    sent = 0
    for _ in range(600):  # one search every 6 s for an hour, whenever the guard allows it
        if guard.wait_needed("search") == 0:
            guard.record_sent("search")
            sent += 1
        clock.t += 6
        in_window = [t for t in guard.sent["search"] if clock.t - t < 300]
        assert len(in_window) <= 15  # 30 allowed per 5 min: 15 stay free for manual searches
    assert sent > 15


# --- failures on the wire -----------------------------------------------------------------


def _run_with(handler, guard=None, spec=None, **kw):
    calls: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request, len(calls))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(wrapped)) as client:
            return await price_check(spec or {"category": "ring"}, client=client, guard=guard or RateGuard(), data=DATA, **kw)

    return asyncio.run(run()), calls


def test_a_timeout_or_connection_error_is_a_structured_error():
    def timeout(request, n):
        raise httpx.ReadTimeout("slow", request=request)

    out, calls = _run_with(timeout)
    assert out["error"] == "network_error" and "timed out" in out["message"] and out["url"]

    def refused(request, n):
        raise httpx.ConnectError("refused", request=request)

    out, _ = _run_with(refused)
    assert out["error"] == "network_error" and "ConnectError" in out["message"]


def test_a_cloudflare_page_is_a_structured_error_and_starts_a_back_off():
    for status in (200, 403, 503):
        clock = Clock()
        guard = RateGuard(clock)
        out, calls = _run_with(lambda request, n: httpx.Response(status, text="<html>Just a moment...</html>"), guard)
        assert out["error"] == ("unexpected_response" if status == 200 else "trade_site_blocked"), status
        assert out["retry_after_seconds"] == trade_price.BLOCK_BACKOFF_SECONDS
        assert "<html>" not in out["message"]
        assert len(calls) == 1
        # a loop cannot keep sending: the next check is refused without a request
        again, more = _run_with(lambda request, n: httpx.Response(200, json={}), guard, spec={"category": "boots"})
        assert again["error"] == "rate_limited" and more == []
        assert again["retry_after_seconds"] == trade_price.BLOCK_BACKOFF_SECONDS
        clock.t += trade_price.BLOCK_BACKOFF_SECONDS
        assert guard.wait_needed("search") == 0 and guard.wait_needed("fetch") == 0


def test_another_http_error_is_structured_too():
    out, _ = _run_with(lambda request, n: httpx.Response(500, text="oops"))
    assert out["error"] == "trade_http_error" and out["status"] == 500
    assert "detail" not in out  # a non-JSON body adds nothing


@pytest.mark.parametrize(
    "body, detail",
    [
        ({"error": {"code": 2, "message": "Invalid query"}}, "Invalid query"),
        ({"error": "Query is too complex."}, "Query is too complex."),
    ],
)
def test_an_http_error_says_why_the_trade_site_refused(body, detail):
    out, _ = _run_with(lambda request, n: httpx.Response(400, json=body))
    assert out["error"] == "trade_http_error" and out["status"] == 400
    assert out["detail"] == detail
    assert f"(HTTP 400) ({detail})" in out["message"]


@pytest.mark.parametrize(
    "body, detail",
    [
        (b'{"error": {"message": "Bad\\n\\n# query\\u001b[31m \\u202ehere\\ud800"}}', "Bad # query[31m here"),
        (b'{"error": {"message": ["not", "text"]}}', None),
        (b"[" * 200_000, None),
        (b'["not", "an", "object"]', None),
        (b'{"error": "' + b"x" * 5000 + b'"}', "x" * 200),
    ],
)
def test_an_odd_refusal_body_stays_a_structured_error(body, detail):
    out, _ = _run_with(lambda request, n: httpx.Response(400, content=body))
    assert out["error"] == "trade_http_error" and out.get("detail") == detail


def test_a_failed_second_fetch_gives_a_partial_result():
    def handler(request, n):
        if request.method == "POST":
            return httpx.Response(200, headers=SEARCH_HEADERS, json={"id": "Q1", "total": 391, "result": [f"id{i}" for i in range(25)]})
        if n == 2:
            return httpx.Response(200, headers=FETCH_HEADERS, json={"result": [listing(2) for _ in range(10)]})
        raise httpx.ReadTimeout("slow", request=request)

    out, calls = _run_with(handler)
    assert "error" not in out and len(calls) == 3
    assert out["reliability"]["partial"] is True and out["reliability"]["listings"] == 10
    assert "Partial: not all of the cheapest listings could be read." in out["summary"]


def test_a_fetch_refused_by_the_guard_gives_a_partial_result():
    clock = Clock()
    guard = RateGuard(clock)

    def handler(request, n):
        if request.method == "POST":
            return httpx.Response(200, headers=SEARCH_HEADERS, json={"id": "Q1", "total": 30, "result": [f"id{i}" for i in range(25)]})
        # the server says the fetch window is nearly full (someone else is fetching from this IP)
        return httpx.Response(200, headers={"x-rate-limit-ip": "12:4:10", "x-rate-limit-ip-state": "11:4:0"},
                              json={"result": [listing(2) for _ in range(10)]})

    out, calls = _run_with(handler, guard)
    assert [c.method for c in calls] == ["POST", "GET"]
    assert out["reliability"]["partial"] is True


# --- state file ---------------------------------------------------------------------------


def test_the_count_is_on_disk_before_the_request_goes_out(tmp_path):
    state = tmp_path / "state.json"
    seen: list[dict] = []

    def handler(request, n):
        seen.append(json.loads(state.read_text(encoding="utf-8")))  # what a killed process would leave behind
        if request.method == "POST":
            return httpx.Response(200, headers=SEARCH_HEADERS, json={"id": "Q1", "total": 5, "result": ["a", "b"]})
        return httpx.Response(200, headers=FETCH_HEADERS, json={"result": [listing(2), listing(3)]})

    out, calls = _run_with(handler, RateGuard(state_path=state))
    assert "error" not in out and len(calls) == 2
    assert len(seen[0]["sent"]["search"]) == 1 and len(seen[0]["checks"]) == 1
    assert len(seen[1]["sent"]["fetch"]) == 1
    assert seen[1]["server_state"]["search"][1] == [[1, 10, 0], [1, 60, 0], [1, 300, 0]]  # saved after the response too


def test_an_unwritable_state_file_refuses_instead_of_assuming_a_full_budget(tmp_path, monkeypatch):
    state = tmp_path / "state.json"

    def no_write(src, dst):
        raise PermissionError("read-only")

    monkeypatch.setattr(trade_price.os, "replace", no_write)
    out, calls = _run_with(lambda request, n: httpx.Response(200, json={}), RateGuard(state_path=state))
    assert calls == []
    assert out["error"] == "state_unavailable"
    assert "trade_price_state.json" in out["message"] and "read-only" in out["message"] and out["url"]
    assert list(tmp_path.glob("*.tmp")) == []


def test_an_unreadable_state_file_refuses_too(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")
    real = Path.read_text

    def no_read(self, *a, **k):
        if self == state:
            raise PermissionError("locked")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", no_read)
    out, calls = _run_with(lambda request, n: httpx.Response(200, json={}), RateGuard(state_path=state))
    assert calls == [] and out["error"] == "state_unavailable"


# --- lock file ----------------------------------------------------------------------------


def test_a_stale_lock_that_cannot_be_removed_does_not_freeze_the_event_loop(tmp_path, monkeypatch):
    # Windows: the holder is alive and has the file open, so removing its stale lock raises PermissionError.
    state = tmp_path / "state.json"
    lock = state.with_suffix(".lock")
    lock.write_text("someone-else", encoding="utf-8")
    old = time.time() - trade_price.STALE_LOCK_SECONDS - 5
    os.utime(lock, (old, old))

    def denied(*a, **k):
        raise PermissionError("in use")

    monkeypatch.setattr(trade_price.os, "rename", denied)
    monkeypatch.setattr(trade_price, "LOCK_TIMEOUT_SECONDS", 0.3)
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def counting_sleep(delay, *a, **k):
        sleeps.append(delay)
        await real_sleep(delay)

    monkeypatch.setattr(trade_price.asyncio, "sleep", counting_sleep)
    started = time.monotonic()
    out, calls = _run_with(lambda request, n: httpx.Response(200, json={}), RateGuard(state_path=state))
    assert time.monotonic() - started < 5
    assert out["error"] == "busy" and calls == []
    assert len(sleeps) >= 2  # it yielded to the event loop on every attempt
    assert lock.read_text(encoding="utf-8") == "someone-else"


def test_a_lock_taken_over_by_another_process_is_not_deleted_on_exit(tmp_path):
    state = tmp_path / "state.json"
    lock = state.with_suffix(".lock")

    def handler(request, n):
        # we were slow, another process judged our lock stale and now holds its own
        lock.write_text("other-process", encoding="utf-8")
        return httpx.Response(200, headers=SEARCH_HEADERS, json={"id": "Q1", "total": 0, "result": []})

    out, calls = _run_with(handler, RateGuard(state_path=state))
    assert "error" not in out
    assert lock.read_text(encoding="utf-8") == "other-process"


def test_a_fresh_lock_is_put_back_if_it_replaced_the_stale_one_mid_steal(tmp_path, monkeypatch):
    lock = tmp_path / "state.lock"
    lock.write_text("crashed", encoding="utf-8")
    old = time.time() - trade_price.STALE_LOCK_SECONDS - 5
    os.utime(lock, (old, old))
    real_rename = os.rename

    def racing_rename(src, dst):
        # between our look and our rename the stale lock is replaced by a live process's lock
        Path(src).unlink()
        Path(src).write_text("live", encoding="utf-8")
        real_rename(src, dst)

    monkeypatch.setattr(trade_price.os, "rename", racing_rename)
    trade_price._clear_stale_lock(lock)
    assert lock.read_text(encoding="utf-8") == "live"
    assert [p.name for p in tmp_path.iterdir()] == ["state.lock"]


def test_the_cli_tool_honours_the_switch_in_its_own_process(tmp_path):
    # `poe2_tool.py trade-price` is how the web app's agent runs a check: a separate process.
    backend = Path(__file__).resolve().parents[1]
    env = {**os.environ, trade_price.ENABLE_ENV: "false", "PYTHONIOENCODING": "utf-8",
           # nothing may leave the machine even if the switch were ignored
           "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "ALL_PROXY": "http://127.0.0.1:9"}
    done = subprocess.run(
        [sys.executable, str(backend / "scripts" / "poe2_tool.py"), "trade-price", "--name", "Greentusk"],
        capture_output=True, text=True, encoding="utf-8", env=env, cwd=tmp_path, timeout=120,
    )
    out = json.loads(done.stdout)
    assert out["error"] == "price_check_disabled"
    assert "TRADE_PRICE_CHECK_ENABLED=true" in out["message"] and "url" not in out


def test_price_check_refuses_an_ambiguous_mod_and_passes_on_its_candidates():
    # 'physical damage' could be the flat or the percentage mod: no search, no price, candidates instead.
    out = _refused({"category": "ring", "stats": ["physical damage"]})
    assert out["error"] == "unresolved_filters"
    assert out["unresolved"] == ["stat: physical damage"]
    texts = [c["text"] for c in out["stat_candidates"][0]["candidates"]]
    assert texts[:2] == ["#% increased Physical Damage", "Adds # to # Physical Damage"]
    assert "'physical damage' could be '#% increased Physical Damage', 'Adds # to # Physical Damage'" in out["message"]


def test_price_check_sends_a_same_text_mod_as_one_either_group():
    calls: list[httpx.Request] = []

    async def run():
        async with _client(calls) as client:
            return await price_check({"category": "ring", "stats": ["+30 to Spirit"]}, client=client,
                                     guard=RateGuard(), data=DATA)

    out = asyncio.run(run())
    assert "error" not in out
    sent = json.loads(calls[0].content)["query"]["stats"]
    assert [g["type"] for g in sent] == ["count"] and sent[0]["value"] == {"min": 1}
    assert [f["id"] for f in sent[0]["filters"]] == ["explicit.stat_3981240776", "explicit.stat_2704225257"]
