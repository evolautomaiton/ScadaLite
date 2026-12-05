"""Ponte tra una `TagSource` asyncio e il `TagBus` Qt.

La sorgente gira in un loop asyncio su un thread dedicato: la GUI non si blocca mai sulla
rete e non serve integrare i due event loop. Le scritture vengono inoltrate al loop con
`run_coroutine_threadsafe`; gli errori tornano alla GUI tramite il bus.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import Future
from typing import Any, Iterable

from loguru import logger

from scada_core.interfaces import Subscription, TagSource

from .tag_bus import TagBus


class SourceBridge:
    def __init__(self, source: TagSource, bus: TagBus) -> None:
        self.source = source
        self.bus = bus
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="tag-source", daemon=True)
        self._subscriptions: dict[str, Subscription] = {}
        bus.set_writer(self.write)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _call(self, coro: Any) -> Future[Any]:
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def start(self, tag_names: Iterable[str]) -> None:
        self._thread.start()
        self._attach(self.source)
        self._call(self.source.start()).result(timeout=10)
        self.ensure_subscribed(tag_names)

    def _attach(self, source: TagSource) -> None:
        """Collega gli stati di connessione al bus; una sorgente sostituita non notifica più."""

        def on_connection(value: bool) -> None:
            if self.source is source:
                self.bus.report_connection(value)

        def on_status(name: str, value: bool) -> None:
            if self.source is source:
                self.bus.report_connection_status(name, value)

        source.add_connection_listener(on_connection)
        add_status = getattr(source, "add_status_listener", None)
        if add_status is not None:  # MultiTagSource: stato di ogni connessione
            self.bus.reset_connections(list(getattr(source, "children", {})))
            add_status(on_status)

    def replace_source(self, source: TagSource, tag_names: Iterable[str]) -> None:
        """Sostituisce la sorgente (tag o connessioni modificati) senza riavviare l'HMI."""
        old, self.source = self.source, source
        subscriptions, self._subscriptions = self._subscriptions, {}

        async def swap() -> None:
            for subscription in subscriptions.values():
                subscription.unsubscribe()
            try:
                await old.stop()
            except Exception as exc:
                logger.warning("Arresto della sorgente precedente non pulito: {}", exc)
            await source.start()

        self._attach(source)
        self._call(swap()).result(timeout=15)
        self.ensure_subscribed(tag_names)

    def ensure_subscribed(self, tag_names: Iterable[str]) -> None:
        """Iscrive i tag non ancora seguiti (es. dopo il caricamento di un altro progetto)."""
        names = [n for n in tag_names if n not in self._subscriptions and n in self.source.registry]

        async def subscribe_all() -> None:
            for name in names:
                self._subscriptions[name] = self.source.subscribe(name, self.bus.publish)

        if names:
            self._call(subscribe_all()).result(timeout=10)

    def write(self, name: str, value: Any) -> None:
        future = self._call(self.source.write_tag(name, value))

        def done(fut: Future[Any]) -> None:
            exc = fut.exception()
            if exc is not None:
                logger.warning("Scrittura da HMI di {} = {!r} fallita: {}", name, value, exc)
                self.bus.report_write_error(name, str(exc))

        future.add_done_callback(done)

    def stop(self) -> None:
        if not self._thread.is_alive():
            return
        try:
            self._call(self.source.stop()).result(timeout=10)
        except Exception as exc:
            logger.warning("Arresto della sorgente non pulito: {}", exc)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
