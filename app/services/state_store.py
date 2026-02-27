"""
State store backed by Redis.
Falls back to an in-memory dict when Redis is unavailable (graceful degradation).
"""
from __future__ import annotations
import json
import time
import logging
from typing import Optional

try:
    import redis.asyncio as aioredis
    REDIS_AVAILABLE = True
except ImportError:
    REDIS_AVAILABLE = False

from app.core.config import settings

logger = logging.getLogger(__name__)


class InMemoryFallback:
    """Minimal TTL-aware in-memory store used when Redis is down."""

    def __init__(self):
        self._store: dict = {}       # key → (value, expires_at)

    def _clean(self, key: str):
        if key in self._store:
            _, exp = self._store[key]
            if exp and time.time() > exp:
                del self._store[key]

    async def get(self, key: str) -> Optional[str]:
        self._clean(key)
        entry = self._store.get(key)
        return entry[0] if entry else None

    async def set(self, key: str, value: str, ex: Optional[int] = None):
        exp = time.time() + ex if ex else None
        self._store[key] = (value, exp)

    async def incr(self, key: str) -> int:
        self._clean(key)
        entry = self._store.get(key)
        current = int(entry[0]) if entry else 0
        new_val = current + 1
        exp = entry[1] if entry else None
        self._store[key] = (str(new_val), exp)
        return new_val

    async def expire(self, key: str, seconds: int):
        if key in self._store:
            val, _ = self._store[key]
            self._store[key] = (val, time.time() + seconds)

    async def exists(self, key: str) -> bool:
        self._clean(key)
        return key in self._store

    async def ping(self) -> bool:
        return True

    async def latency_ms(self) -> float:
        return 0.0


class StateStore:
    def __init__(self):
        self._redis = None
        self._fallback = InMemoryFallback()
        self._using_fallback = False

    async def connect(self):
        if not REDIS_AVAILABLE:
            logger.warning("redis-py not installed — using in-memory fallback")
            self._using_fallback = True
            return
        try:
            self._redis = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
            await self._redis.ping()
            logger.info("Connected to Redis at %s", settings.REDIS_URL)
        except Exception as e:
            logger.warning("Redis unavailable (%s) — using in-memory fallback", e)
            self._using_fallback = True

    async def disconnect(self):
        if self._redis:
            await self._redis.aclose()

    @property
    def _backend(self):
        return self._fallback if self._using_fallback else self._redis

    # ── Dedup ─────────────────────────────────────────────────────────────────

    async def check_and_set_dedup(self, fingerprint: str, event_id: str) -> bool:
        """Returns True if this is a DUPLICATE (key already existed)."""
        key = f"notif:dedup:{fingerprint}"
        try:
            exists = await self._backend.exists(key)
            if exists:
                return True
            await self._backend.set(key, event_id, ex=settings.DEDUP_EXACT_TTL_SECONDS)
            return False
        except Exception as e:
            logger.error("Dedup check failed: %s", e)
            return False   # fail open — allow the event through

    # ── Embedding history for near-dup detection ──────────────────────────────

    async def get_embed_history(self, user_id: str) -> list[list[float]]:
        key = f"notif:user:{user_id}:last_embeds"
        try:
            raw = await self._backend.get(key)
            return json.loads(raw) if raw else []
        except Exception:
            return []

    async def push_embed_history(self, user_id: str, vector: list[float]):
        key = f"notif:user:{user_id}:last_embeds"
        try:
            history = await self.get_embed_history(user_id)
            history.append(vector)
            history = history[-settings.DEDUP_EMBED_HISTORY_SIZE:]
            await self._backend.set(
                key, json.dumps(history), ex=settings.DEDUP_EMBED_TTL_SECONDS
            )
        except Exception as e:
            logger.error("push_embed_history failed: %s", e)

    # ── Fatigue counters ──────────────────────────────────────────────────────

    async def increment_counter(self, user_id: str, window_seconds: int) -> int:
        key = f"notif:user:{user_id}:count:{window_seconds}"
        try:
            count = await self._backend.incr(key)
            if count == 1:
                await self._backend.expire(key, window_seconds)
            return count
        except Exception as e:
            logger.error("increment_counter failed: %s", e)
            return 0

    async def get_counter(self, user_id: str, window_seconds: int) -> int:
        key = f"notif:user:{user_id}:count:{window_seconds}"
        try:
            raw = await self._backend.get(key)
            return int(raw) if raw else 0
        except Exception:
            return 0

    # ── User preferences ──────────────────────────────────────────────────────

    async def get_user_prefs(self, user_id: str) -> dict:
        key = f"notif:user:{user_id}:prefs"
        try:
            raw = await self._backend.get(key)
            return json.loads(raw) if raw else {}
        except Exception:
            return {}

    async def set_user_prefs(self, user_id: str, prefs: dict):
        key = f"notif:user:{user_id}:prefs"
        try:
            await self._backend.set(key, json.dumps(prefs))
        except Exception as e:
            logger.error("set_user_prefs failed: %s", e)

    # ── Health ────────────────────────────────────────────────────────────────

    async def ping(self) -> tuple[bool, float]:
        if self._using_fallback:
            return True, 0.0
        try:
            start = time.perf_counter()
            await self._redis.ping()
            latency = (time.perf_counter() - start) * 1000
            return True, round(latency, 2)
        except Exception:
            return False, -1.0

    @property
    def using_fallback(self) -> bool:
        return self._using_fallback


state_store = StateStore()
