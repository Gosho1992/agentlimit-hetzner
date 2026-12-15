"""Heartbeat watchdog (F8): a governor that stops beating for 15 s is killed.

The watchdog runs independently of the governor loops so a stalled or starved
governor cannot hide its own failure. Kill is delegated to a callback supplied by
the session manager (which performs verified termination + evidence).
"""
from __future__ import annotations

import asyncio
import time

from backend.config import Settings, settings as default_settings


class Watchdog:
    def __init__(self, kill_callback, cfg: Settings | None = None, interval: float = 1.0):
        self._kill_callback = kill_callback
        self._cfg = cfg or default_settings
        self._interval = interval
        self._governors: dict[str, object] = {}
        self._task: asyncio.Task | None = None

    def register(self, governor) -> None:
        self._governors[governor.session_id] = governor

    def unregister(self, session_id: str) -> None:
        self._governors.pop(session_id, None)

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        while True:
            await self._tick()
            await asyncio.sleep(self._interval)

    async def _tick(self) -> None:
        now = time.monotonic()
        for session_id, governor in list(self._governors.items()):
            if governor.finished:
                self.unregister(session_id)
                continue
            stall = now - governor.last_heartbeat
            if stall > self._cfg.watchdog_stall_seconds:
                self.unregister(session_id)
                await self._kill_callback(
                    session_id,
                    f"watchdog: governor heartbeat stalled {stall:.1f}s "
                    f"(> {self._cfg.watchdog_stall_seconds}s)",
                )
