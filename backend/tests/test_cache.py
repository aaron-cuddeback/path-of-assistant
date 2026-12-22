from __future__ import annotations

import asyncio

from app.cache import TTLCache


def test_memory_cache_round_trips_json_values() -> None:
    store = TTLCache(default_ttl=60)
    store._redis_url = ""
    cases: list[object] = [
        {"skill": "Spark", "level": 1},
        ["Spark", "Fireball"],
        "Spark",
        7,
        True,
        None,
    ]
    for index, value in enumerate(cases):
        key = f"case-{index}"
        asyncio.run(store.set(key, value))
        assert asyncio.run(store.get(key)) == value
