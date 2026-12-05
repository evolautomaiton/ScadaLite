"""Sorgente composta: un driver per connessione, un'unica `TagSource` verso logger e HMI.

Ogni tag è instradato alla sorgente della sua connessione. Lo stato `connected` aggregato è
vero solo se tutte le connessioni sono attive; lo stato di ciascuna è disponibile con
`states()` e `add_status_listener()`.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from loguru import logger

from .interfaces import ConnectionListener, Subscription, TagCallback, TagSource
from .models import TagValue
from .registry import TagRegistry

StatusListener = Callable[[str, bool], None]


class MultiTagSource(TagSource):
    def __init__(self, registry: TagRegistry, children: dict[str, TagSource]) -> None:
        self.registry = registry
        self.children = children
        self._route: dict[str, TagSource] = {}
        for child in children.values():
            for tag in child.registry:
                self._route[tag.name] = child
        self._listeners: list[ConnectionListener] = []
        self._status_listeners: list[StatusListener] = []
        self._connected = False
        for name, child in children.items():
            child.add_connection_listener(lambda value, n=name: self._on_child(n, value))

    # ---- stato ---------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return bool(self.children) and all(child.connected for child in self.children.values())

    def states(self) -> dict[str, bool]:
        return {name: child.connected for name, child in self.children.items()}

    def connection_of(self, tag: str) -> str:
        child = self._child(tag)
        return next(name for name, c in self.children.items() if c is child)

    def add_connection_listener(self, listener: ConnectionListener) -> None:
        self._listeners.append(listener)

    def add_status_listener(self, listener: StatusListener) -> None:
        self._status_listeners.append(listener)

    def _on_child(self, name: str, value: bool) -> None:
        for listener in list(self._status_listeners):
            try:
                listener(name, value)
            except Exception:
                logger.exception("Errore in un listener di stato connessione")
        connected = self.connected
        if connected != self._connected:
            self._connected = connected
            for listener in list(self._listeners):
                try:
                    listener(connected)
                except Exception:
                    logger.exception("Errore in un listener di connessione")

    # ---- ciclo di vita ---------------------------------------------------------
    async def start(self) -> None:
        await asyncio.gather(*(child.start() for child in self.children.values()))

    async def stop(self) -> None:
        results = await asyncio.gather(*(child.stop() for child in self.children.values()), return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                logger.warning("Arresto di una connessione non pulito: {}", result)

    async def wait_connected(self, timeout: float | None = None) -> bool:
        results = await asyncio.gather(*(child.wait_connected(timeout) for child in self.children.values()))
        return all(results)

    # ---- tag -----------------------------------------------------------------------
    def _child(self, name: str) -> TagSource:
        self.registry.get(name)  # UnknownTagError se non esiste
        return self._route[name]

    async def read_tag(self, name: str) -> TagValue:
        return await self._child(name).read_tag(name)

    async def write_tag(self, name: str, value: Any) -> None:
        await self._child(name).write_tag(name, value)

    def subscribe(self, name: str, callback: TagCallback) -> Subscription:
        return self._child(name).subscribe(name, callback)

    def last_value(self, name: str) -> TagValue | None:
        child = self._route.get(name)
        return child.last_value(name) if child is not None else None
