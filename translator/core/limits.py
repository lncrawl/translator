"""Live health and throughput state of providers and engines.

Everything the router needs to decide *whether* an engine may be used right
now: the shared per-account rate limit and concurrency pool, quota benching,
and per-engine failure cooldowns. Pure state — nothing here makes a request.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime

from ..config import FailurePolicy
from ..engines import Engine, EngineError, EngineStatus, ProviderSettings


def min_interval(settings: ProviderSettings) -> float:
    """Seconds between requests implied by the provider's rate limit."""
    if settings.rps:
        return 1.0 / settings.rps
    if settings.rpm:
        return 60.0 / settings.rpm
    return 0.0


def retry_delay(policy: FailurePolicy, attempt: int, error: EngineError) -> float:
    """Seconds to wait before trying again after failed ``attempt`` (from 0):
    the policy's backoff, or what the provider asked for when that is longer."""
    backoff = policy.backoff_base_seconds * (2**attempt)
    return max(backoff, float(error.retry_after_seconds or 0))


@dataclass
class ProviderRuntime:
    """Shared per-account state: every engine on the provider throttles,
    queues, and exhausts quota together."""

    id: str
    min_interval: float
    max_concurrency: int
    next_allowed: float = 0.0
    quota_resets_at: datetime | None = None
    active_requests: int = 0
    semaphore: asyncio.Semaphore = field(init=False, repr=False)
    rate_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, init=False, repr=False
    )

    def __post_init__(self) -> None:
        self.semaphore = asyncio.Semaphore(self.max_concurrency)

    def quota_blocked(self, now: datetime) -> bool:
        return self.quota_resets_at is not None and now < self.quota_resets_at

    def has_free_slot(self) -> bool:
        """True if a concurrency slot can be taken right now without queueing.

        The event loop is single-threaded and ``Semaphore.acquire()`` on a
        free slot returns without suspending, so a caller that checks this and
        immediately enters ``async with semaphore`` cannot be raced out of it.
        """
        return not self.semaphore.locked()

    async def throttle(self) -> None:
        async with self.rate_lock:
            now = time.monotonic()
            wait = self.next_allowed - now
            self.next_allowed = max(now, self.next_allowed) + self.min_interval
        if wait > 0:
            await asyncio.sleep(wait)


@dataclass
class EngineRuntime:
    engine: Engine
    provider: ProviderRuntime
    # Resolved engine > provider > global, so each lane can be tuned to how it
    # actually fails: a slow local model wants fewer retries, a 50-a-day free
    # tier a much longer cooldown.
    policy: FailurePolicy = field(default_factory=FailurePolicy)
    consecutive_failures: int = 0
    cooldown_until: datetime | None = None
    last_error: str | None = None

    def status(self, now: datetime) -> EngineStatus:
        if self.provider.quota_blocked(now):
            return EngineStatus.QUOTA_EXHAUSTED
        if self.cooldown_until and now < self.cooldown_until:
            return EngineStatus.ERROR
        return EngineStatus.OK

    def retry_at(self, now: datetime) -> datetime | None:
        """When this engine becomes eligible again, if currently blocked."""
        if self.provider.quota_blocked(now):
            return self.provider.quota_resets_at
        if self.cooldown_until and now < self.cooldown_until:
            return self.cooldown_until
        return None
