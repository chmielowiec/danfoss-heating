"""Shared grid connection with automatic re-establishment.

Devices call `await manager.grid()` whenever they (re)connect; the manager hands
out the live GridConnection or builds a new one, serialising concurrent callers
so only one handshake runs at a time.
"""

from __future__ import annotations

import asyncio
import logging

from .sdg.grid import DANFOSS_GRID, Endpoint, GridConnection

_LOGGER = logging.getLogger(__name__)


class GridManager:
    def __init__(
        self,
        private_key: bytes,
        *,
        endpoints: tuple[Endpoint, ...] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.private_key = private_key
        # resolved at call time so tests can point the whole integration at a fake grid
        self.endpoints = endpoints
        self.timeout = timeout
        self._grid: GridConnection | None = None
        self._lock = asyncio.Lock()
        self.connect_failures = 0

    @property
    def current(self) -> GridConnection | None:
        return self._grid if self._grid is not None and self._grid.connected else None

    async def grid(self) -> GridConnection:
        async with self._lock:
            if self._grid is not None and self._grid.connected:
                return self._grid
            if self._grid is not None:
                await self._grid.close()

            grid = GridConnection(
                self.private_key,
                endpoints=self.endpoints or DANFOSS_GRID,
                timeout=self.timeout,
            )
            try:
                await grid.connect()
            except Exception:
                self.connect_failures += 1
                raise
            self.connect_failures = 0
            self._grid = grid
            return grid

    async def close(self) -> None:
        async with self._lock:
            if self._grid is not None:
                await self._grid.close()
                self._grid = None
