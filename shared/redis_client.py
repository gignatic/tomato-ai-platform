from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict, deque
from typing import Any

from shared.config import get_settings

try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None  # type: ignore


class AsyncStateBackend:
    """Unified Redis + In-Memory fallback backend for rate limits, streams, and circuit breakers.

    Uses real Redis Streams (`XADD`/`XREAD`) and sliding-window sorted sets when `REDIS_URL` is configured,
    and falls back to an asyncio-safe in-memory store for zero-dependency local dev and testing.
    """

    def __init__(self, redis_url: str = "") -> None:
        self.redis_url = redis_url
        self._redis = None
        self._connected = False
        # In-memory fallbacks
        self._lock = asyncio.Lock()
        self._rpm_buckets: dict[str, deque[float]] = defaultdict(deque)
        self._kv: dict[str, tuple[str, float | None]] = {}
        self._trace_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=10_000)
        self._counters: dict[str, float] = defaultdict(float)

    async def connect(self) -> None:
        if self.redis_url and aioredis is not None and not self._connected:
            try:
                client = aioredis.from_url(self.redis_url, decode_responses=True)
                await client.ping()
                self._redis = client
                self._connected = True
            except Exception:
                self._redis = None
                self._connected = False

    @property
    def using_redis(self) -> bool:
        return self._redis is not None and self._connected

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None
            self._connected = False

    async def check_and_increment_rpm(self, key_id: str, rpm_limit: int) -> tuple[bool, int, int]:
        """Sliding window 60-second RPM limiter.

        Returns: (allowed, current_count, retry_after_seconds)
        """
        if rpm_limit <= 0:
            return False, 0, 60
        now = time.time()
        window_start = now - 60.0

        if self.using_redis:
            rkey = f"tomato:rpm:{key_id}"
            pipe = self._redis.pipeline()
            pipe.zremrangebyscore(rkey, 0, window_start)
            pipe.zcard(rkey)
            _, count = await pipe.execute()
            if count >= rpm_limit:
                oldest = await self._redis.zrange(rkey, 0, 0, withscores=True)
                retry_after = max(1, int(60 - (now - oldest[0][1]))) if oldest else 5
                return False, count, retry_after
            member = f"{now}:{time.monotonic_ns()}"
            pipe = self._redis.pipeline()
            pipe.zadd(rkey, {member: now})
            pipe.expire(rkey, 65)
            await pipe.execute()
            return True, count + 1, 0

        async with self._lock:
            bucket = self._rpm_buckets[key_id]
            while bucket and bucket[0] <= window_start:
                bucket.popleft()
            if len(bucket) >= rpm_limit:
                retry_after = max(1, int(60 - (now - bucket[0])))
                return False, len(bucket), retry_after
            bucket.append(now)
            return True, len(bucket), 0

    async def enqueue_trace(self, trace_data: dict[str, Any]) -> None:
        """Fire-and-forget enqueue onto Redis Stream (or in-memory queue). Never blocks hot path."""
        stream_key = get_settings().trace_stream_key
        if self.using_redis:
            try:
                await self._redis.xadd(
                    stream_key,
                    {"payload": json.dumps(trace_data, default=str)},
                    maxlen=100_000,
                    approximate=True,
                )
                return
            except Exception:
                pass
        try:
            self._trace_queue.put_nowait(trace_data)
        except asyncio.QueueFull:
            # Drop oldest trace rather than blocking a customer request on the hot path
            try:
                self._trace_queue.get_nowait()
                self._trace_queue.put_nowait(trace_data)
            except Exception:
                pass

    async def dequeue_traces(self, max_items: int = 50, timeout_ms: int = 500) -> list[dict[str, Any]]:
        """Read a batch of traces from Redis Stream or in-memory queue."""
        stream_key = get_settings().trace_stream_key
        if self.using_redis:
            try:
                resp = await self._redis.xread({stream_key: "0-0"}, count=max_items, block=timeout_ms)
                results: list[dict[str, Any]] = []
                ids_to_del: list[str] = []
                for _stream, entries in resp:
                    for entry_id, fields in entries:
                        payload = fields.get("payload")
                        if payload:
                            results.append(json.loads(payload))
                        ids_to_del.append(entry_id)
                if ids_to_del:
                    await self._redis.xdel(stream_key, *ids_to_del)
                return results
            except Exception:
                return []

        items: list[dict[str, Any]] = []
        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while len(items) < max_items:
            remaining = deadline - time.monotonic()
            if remaining <= 0 and items:
                break
            try:
                item = await asyncio.wait_for(
                    self._trace_queue.get(),
                    timeout=max(0.01, min(remaining, 0.2)),
                )
                items.append(item)
            except asyncio.TimeoutError:
                break
        return items

    async def incr_metric(self, name: str, delta: float = 1.0) -> None:
        if self.using_redis:
            try:
                await self._redis.incrbyfloat(f"tomato:metric:{name}", delta)
                return
            except Exception:
                pass
        async with self._lock:
            self._counters[name] += delta

    async def get_metrics_snapshot(self) -> dict[str, float]:
        if self.using_redis:
            try:
                keys = await self._redis.keys("tomato:metric:*")
                out: dict[str, float] = {}
                for k in keys:
                    val = await self._redis.get(k)
                    out[k.replace("tomato:metric:", "")] = float(val or 0.0)
                return out
            except Exception:
                pass
        async with self._lock:
            return dict(self._counters)


_backend_singleton: AsyncStateBackend | None = None


def get_state_backend() -> AsyncStateBackend:
    global _backend_singleton
    if _backend_singleton is None:
        _backend_singleton = AsyncStateBackend(redis_url=get_settings().redis_url)
    return _backend_singleton
