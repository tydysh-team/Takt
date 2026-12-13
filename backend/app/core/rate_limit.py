import hashlib
import hmac
import math
import time
from asyncio import Lock
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    retry_after: int = 0
    next_allowed_after: int = 0


@dataclass(frozen=True, slots=True)
class RateLimitRule:
    scope: str
    subject_key: str
    limit: int
    window_seconds: int


class RateLimiter(Protocol):
    async def check(
        self,
        *,
        scope: str,
        subject_key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitResult: ...

    async def check_all(self, *rules: RateLimitRule) -> RateLimitResult: ...


class InMemoryRateLimiter:
    """Atomic rolling windows within one process, with bounded hashed state."""

    def __init__(
        self, clock: Callable[[], float] = time.monotonic, *, max_buckets: int = 50_000
    ) -> None:
        self._clock = clock
        self._events: dict[tuple[str, str, int], deque[float]] = {}
        self._max_buckets = max_buckets
        self._next_cleanup = 0.0
        self._lock = Lock()

    async def check(
        self,
        *,
        scope: str,
        subject_key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitResult:
        return await self.check_all(RateLimitRule(scope, subject_key, limit, window_seconds))

    async def check_all(self, *rules: RateLimitRule) -> RateLimitResult:
        async with self._lock:
            now = self._clock()
            if now >= self._next_cleanup:
                self._events = {
                    key: events for key, events in self._events.items()
                    if events and events[-1] + key[2] > now
                }
                self._next_cleanup = now + 30

            pending: dict[tuple[str, str, int], tuple[deque[float], int]] = {}
            retry_after = 0
            for rule in rules:
                key = (rule.scope, rule.subject_key, rule.window_seconds)
                events = self._events.get(key, deque())
                while events and events[0] + rule.window_seconds <= now:
                    events.popleft()
                if len(events) >= rule.limit:
                    release = events[len(events) - rule.limit] + rule.window_seconds
                    retry_after = max(retry_after, math.ceil(release - now))
                pending[key] = (events, rule.limit)
            new_keys = pending.keys() - self._events.keys()
            if len(self._events) + len(new_keys) > self._max_buckets:
                retry_after = max(retry_after, math.ceil(self._next_cleanup - now))
            if retry_after:
                return RateLimitResult(allowed=False, retry_after=retry_after)

            next_allowed_after = 0
            for key, (events, limit) in pending.items():
                events.append(now)
                self._events[key] = events
                if len(events) >= limit:
                    next_allowed_after = max(
                        next_allowed_after, math.ceil(events[0] + key[2] - now)
                    )
            return RateLimitResult(allowed=True, next_allowed_after=next_allowed_after)


class RateLimitKeyFactory:
    def __init__(self, hmac_key: str) -> None:
        self._key = hmac_key.encode()

    def for_ip(self, ip_address: str) -> str:
        return hmac.new(self._key, ip_address.encode(), hashlib.sha256).hexdigest()

    def for_user(self, user_id: str) -> str:
        return hmac.new(self._key, user_id.encode(), hashlib.sha256).hexdigest()

