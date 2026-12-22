from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

from pydantic import JsonValue, TypeAdapter, ValidationError

from app.config import get_settings

logger = logging.getLogger(__name__)
_JSON_VALUE_ADAPTER: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)


class TTLCache:
    """Async TTL cache using Redis when configured, with in-memory fallback."""

    def __init__(self, default_ttl: int | None = None, max_memory_items: int = 500) -> None:
        settings = get_settings()
        self.default_ttl = default_ttl or settings.cache_ttl_seconds
        self.max_memory_items = max_memory_items
        self._memory: dict[str, tuple[float, str]] = {}
        self._redis = None
        self._redis_url = settings.redis_url.strip()

    async def _get_redis(self):
        if not self._redis_url:
            return None
        if self._redis is None:
            try:
                import redis.asyncio as aioredis

                client = aioredis.from_url(
                    self._redis_url,
                    encoding="utf-8",
                    decode_responses=True,
                    socket_connect_timeout=2,
                    socket_timeout=2,
                )
                await client.ping()
                self._redis = client
                logger.info("Connected to Redis cache.")
            except Exception as exc:
                logger.warning("Redis unavailable (%s); falling back to in-memory cache.", exc)
                self._redis_url = ""
                return None
        return self._redis

    @staticmethod
    def make_key(namespace: str, raw: str) -> str:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
        return f"poe2:{namespace}:{digest}"

    async def get(self, key: str) -> JsonValue | None:
        redis_client = await self._get_redis()
        if redis_client is not None:
            try:
                val = await redis_client.get(key)
                if val is None:
                    return None
                decoded_redis: object = json.loads(val)
                parsed_redis = _JSON_VALUE_ADAPTER.validate_python(decoded_redis)
                return parsed_redis
            except Exception as exc:
                logger.warning("Redis GET failed (%s); checking memory cache.", exc)

        entry = self._memory.get(key)
        if not entry:
            return None
        expires_at, payload = entry
        if time.time() > expires_at:
            self._memory.pop(key, None)
            return None
        decoded_mem: object = json.loads(payload)
        try:
            parsed_mem = _JSON_VALUE_ADAPTER.validate_python(decoded_mem)
        except ValidationError:
            self._memory.pop(key, None)
            return None
        return parsed_mem

    async def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        ttl_seconds = ttl or self.default_ttl
        serialized = json.dumps(value, ensure_ascii=False)

        redis_client = await self._get_redis()
        if redis_client is not None:
            try:
                await redis_client.set(key, serialized, ex=ttl_seconds)
                return
            except Exception as exc:
                logger.warning("Redis SET failed (%s); writing to memory cache.", exc)

        if len(self._memory) >= self.max_memory_items:
            now = time.time()
            expired = [k for k, (exp, _) in self._memory.items() if exp <= now]
            for k in expired:
                self._memory.pop(k, None)
            if len(self._memory) >= self.max_memory_items:
                oldest_key = min(self._memory.items(), key=lambda item: item[1][0])[0]
                self._memory.pop(oldest_key, None)

        self._memory[key] = (time.time() + ttl_seconds, serialized)

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None


cache = TTLCache()
