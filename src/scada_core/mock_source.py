"""Sorgente simulata, per sviluppo e demo senza PLC."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from loguru import logger

from .config import ConfigFile
from .interfaces import BaseTagSource
from .models import TagValue
from .registry import TagRegistry
from .simulation import Simulator


class MockTagSource(BaseTagSource):
    def __init__(
        self,
        registry: TagRegistry,
        *,
        update_interval_s: float = 0.25,
        simulation: dict[str, Any] | None = None,
        seed: int | None = None,
    ) -> None:
        super().__init__(registry)
        self._interval = update_interval_s
        self._simulator = Simulator(registry, simulation, seed=seed)
        self._values: dict[str, Any] = {}
        self._task: asyncio.Task[None] | None = None
        self._t0 = 0.0

    @classmethod
    def from_config(cls, registry: TagRegistry, config: ConfigFile) -> "MockTagSource":
        from .simulation import simulation_for

        section = config.section("mock")
        rules = section.get("simulation") or {}
        unknown = [name for name in rules if name not in registry]
        if unknown:  # un tag rinominato o eliminato non deve impedire l'avvio della simulazione
            logger.warning("Simulazione: regole per tag inesistenti ignorate: {}", unknown)
        return cls(
            registry,
            update_interval_s=float(section.get("update_interval_s", 0.25)),
            simulation=simulation_for(registry, rules),
            seed=section.get("seed"),
        )

    @classmethod
    def from_connection(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "MockTagSource":
        """Connessione simulata di `connections.yaml`: regole della sezione mock per i suoi tag."""
        from .simulation import simulation_for

        section = config.section("mock")
        poll = spec.settings.get("poll_ms")
        return cls(
            registry,
            update_interval_s=int(poll) / 1000 if poll else float(section.get("update_interval_s", 0.25)),
            simulation=simulation_for(registry, section.get("simulation") or {}),
            seed=section.get("seed"),
        )

    async def start(self) -> None:
        if self._task is not None:
            return
        self._values = self._simulator.initial_values()
        for name, value in self._values.items():
            self._dispatch(TagValue(name, value))
        self._t0 = time.monotonic()
        self._task = asyncio.create_task(self._run(), name="mock-source")
        self._set_connected(True)
        logger.info("Sorgente mock avviata ({} tag)", len(self.registry))

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None
        self._set_connected(False)

    async def _run(self) -> None:
        last = 0.0
        while True:
            await asyncio.sleep(self._interval)
            t = time.monotonic() - self._t0
            self._apply(self._simulator.step(t, t - last, self._values))
            last = t

    def _apply(self, changes: dict[str, Any]) -> None:
        for name, value in changes.items():
            if self._values.get(name) != value:
                self._values[name] = value
                self._dispatch(TagValue(name, value))

    async def read_tag(self, name: str) -> TagValue:
        self.registry.get(name)
        cached = self._cache.get(name)
        return cached if cached is not None else TagValue(name, self._values.get(name))

    async def write_tag(self, name: str, value: Any) -> None:
        _, coerced = self._validate_write(name, value)
        logger.info("WRITE (mock) {} = {!r}", name, coerced)
        self._apply({name: coerced})
