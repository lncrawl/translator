"""The live config and router, swapped atomically.

Config mutations build a fresh Router from the new config, swap it in, then
persist the config to the YAML file (when a path is configured) and retire the
old router. In-flight requests keep the router instance they started with.

This is also the narrowest waist every live config passes through, so it is
where per-kind ``settings`` get validated — the config layer sits below
``engines`` and cannot do it itself.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, TypeVar

from ..config import AppConfig, save_config
from ..engines import validate_config
from .router import Router, build_router

logger = logging.getLogger(__name__)

T = TypeVar("T")

# How long a replaced router lingers before its HTTP clients are closed, so
# in-flight translations (up to ~15 min on slow lanes) can finish on it.
RETIRED_ROUTER_GRACE_SECONDS = 900.0


class ConfigStore:
    """Holds the current config + router; serializes mutations."""

    def __init__(
        self, config: AppConfig, router: Router, path: Path | None = None
    ) -> None:
        validate_config(config)
        self.config = config
        self.router = router
        self._path = path
        self._lock: asyncio.Lock | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._retired: set[asyncio.Task[None]] = set()

    async def run(self, coro: Coroutine[Any, Any, T]) -> T:
        """Await ``coro`` on the store's dedicated loop when one is set and
        differs from the current one; otherwise inline."""
        if self.loop is None or self.loop is asyncio.get_running_loop():
            return await coro
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return await asyncio.wrap_future(future)

    async def apply(self, new_config: AppConfig) -> None:
        """Swap in ``new_config`` atomically and persist it."""
        await self.update(lambda _: new_config)

    async def update(self, build: Callable[[AppConfig], AppConfig]) -> AppConfig:
        """Derive the next config from the live one and swap it in.

        ``build`` runs under the mutation lock, so two edits cannot both start
        from the same config and have the later one undo the earlier. It runs
        on the store's loop: keep it synchronous and quick.
        """
        return await self.run(self._update(build))

    async def _update(self, build: Callable[[AppConfig], AppConfig]) -> AppConfig:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            new_config = build(self.config)
            validate_config(new_config)
            new_router = build_router(new_config)
            old_router = self.router
            self.config = new_config
            self.router = new_router
            if self._path is not None:
                save_config(new_config, self._path)
                logger.info("config updated and saved to %s", self._path)
            else:
                logger.info("config updated (in-memory only, no config path)")
            task = asyncio.create_task(self._retire(old_router))
            self._retired.add(task)
            task.add_done_callback(self._retired.discard)
            return new_config

    @staticmethod
    async def _retire(router: Router) -> None:
        try:
            await asyncio.sleep(RETIRED_ROUTER_GRACE_SECONDS)
        finally:
            # Cancellation (shutdown) still closes the retired router.
            await router.close()

    async def close(self) -> None:
        """Shutdown: cancel pending retirements and close everything now."""
        for task in list(self._retired):
            task.cancel()
        await self.router.close()
