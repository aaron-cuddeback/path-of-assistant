from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import TypeGuard
from urllib.parse import unquote, urlsplit

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from app.config import get_settings

logger = logging.getLogger(__name__)

type JsonValue = dict[str, "JsonValue"] | list["JsonValue"] | str | int | float | bool | None

_CACHE_BACKEND_ERRORS = (RedisError, OSError, RuntimeError, ValueError, TypeError)


def _is_obj_dict(val: object) -> TypeGuard[dict[object, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeGuard[list[object]]:
    return isinstance(val, list)


def _to_json_value(val: object) -> JsonValue:
    if val is None or isinstance(val, (str, int, float, bool)):
        return val
    if _is_obj_list(val):
        return [_to_json_value(item) for item in val]
    if _is_obj_dict(val):
        return {str(k): _to_json_value(v) for k, v in val.items()}
    return str(val)


def _opt_unquote(raw: str | None) -> str | None:
    return unquote(raw) if raw else None


def _connect_redis_client(url: str) -> aioredis.Redis:
    parts = urlsplit(url)
    if parts.scheme not in {"redis", "rediss", "unix"}:
        raise ValueError(f"Unsupported Redis URL scheme: {parts.scheme or '<empty>'}")
    if parts.scheme == "unix":
        return aioredis.Redis(
            unix_socket_path=parts.path,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    raw_db = parts.path.lstrip("/")
    return aioredis.Redis(
        host=parts.hostname or "localhost",
        port=parts.port or 6379,
        db=int(raw_db) if raw_db.isdigit() else 0,
        username=_opt_unquote(parts.username),
        password=_opt_unquote(parts.password),
        ssl=parts.scheme == "rediss",
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


class TTLCache:
    """Async TTL cache using Redis when configured, with in-memory fallback."""

    def __init__(self, default_ttl: int | None = None, max_memory_items: int = 500) -> None:
        settings = get_settings()
        self.default_ttl = default_ttl or settings.cache_ttl_seconds
        self.max_memory_items = max_memory_items
        self._memory: dict[str, tuple[float, str]] = {}
        self._redis: aioredis.Redis | None = None
        self._redis_url = settings.redis_url.strip()

    async def _get_redis(self) -> aioredis.Redis | None:
        if not self._redis_url:
            return None
        if self._redis is None:
            try:
                client = _connect_redis_client(self._redis_url)
                await client.get("__poa_ping__")
                self._redis = client
                logger.info("Connected to Redis cache.")
            except _CACHE_BACKEND_ERRORS as exc:
                logger.warning("Redis unavailable (%s); falling back to in-memory cache.", exc)
                self._redis_url = ""
                return None
        return self._redis

    @staticmethod
    def make_key(namespace: str, raw: str) -> str:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
        return f"poe2:{namespace}:{digest}"

    async def get_json(self, key: str) -> JsonValue:
        redis_client = await self._get_redis()
        if redis_client is not None:
            try:
                raw_val: object = await redis_client.get(key)
                if raw_val is None:
                    return None
                text_val = raw_val.decode("utf-8") if isinstance(raw_val, bytes) else str(raw_val)
                parsed_redis: object = json.loads(text_val)
                return _to_json_value(parsed_redis)
            except _CACHE_BACKEND_ERRORS as exc:
                logger.warning("Redis GET failed (%s); checking memory cache.", exc)

        entry = self._memory.get(key)
        if not entry:
            return None
        expires_at, payload = entry
        if time.time() > expires_at:
            self._memory.pop(key, None)
            return None
        parsed_mem: object = json.loads(payload)
        return _to_json_value(parsed_mem)

    async def get(self, key: str) -> dict[str, JsonValue] | None:
        val = await self.get_json(key)
        return val if isinstance(val, dict) else None

    def _evict_if_full(self) -> None:
        if len(self._memory) < self.max_memory_items:
            return
        now = time.time()
        expired = [k for k, (exp, _) in self._memory.items() if exp <= now]
        for k in expired:
            self._memory.pop(k, None)
        if len(self._memory) >= self.max_memory_items and self._memory:
            oldest_key = min(self._memory.items(), key=lambda item: item[1][0])[0]
            self._memory.pop(oldest_key, None)

    async def set(self, key: str, value: object, ttl: int | None = None) -> None:
        ttl_seconds = ttl or self.default_ttl
        serialized = json.dumps(value, ensure_ascii=False)

        redis_client = await self._get_redis()
        if redis_client is not None:
            try:
                await redis_client.set(key, serialized, ex=ttl_seconds)
                return
            except _CACHE_BACKEND_ERRORS as exc:
                logger.warning("Redis SET failed (%s); writing to memory cache.", exc)

        self._evict_if_full()
        self._memory[key] = (time.time() + ttl_seconds, serialized)

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None


cache = TTLCache()
