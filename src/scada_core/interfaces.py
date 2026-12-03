"""Interfacce esplicite tra i sottosistemi.

`TagSource` è il contratto che ogni sorgente dati (PLC via OPC UA, mock, futuri driver) deve
rispettare. Logger e HMI dipendono solo da questa interfaccia, mai da un'implementazione.
`BaseTagSource` fornisce la parte comune (gestione subscriber, cache, validazione scritture),
così un nuovo driver implementa solo la comunicazione.
"""

from __future__ import annotations

import asyncio
import inspect
from abc import ABC, abstractmethod
from collections import defaultdict
from typing import Any, Awaitable, Callable, Protocol

from loguru import logger

from .errors import TagNotWritableError
from .models import TagDefinition, TagValue, coerce_value
from .registry import TagRegistry

TagCallback = Callable[[TagValue], "None | Awaitable[None]"]
ConnectionListener = Callable[[bool], None]


class Subscription(Protocol):
    """Handle restituito da `TagSource.subscribe`."""

    def unsubscribe(self) -> None: ...


class TagSource(ABC):
    """Contratto di una sorgente di tag. Tutti i metodi vanno chiamati dal loop asyncio della sorgente."""

    registry: TagRegistry

    @abstractmethod
    async def start(self) -> None:
        """Avvia la sorgente. Non deve bloccare in attesa della connessione al PLC."""

    @abstractmethod
    async def stop(self) -> None:
        """Ferma la sorgente e rilascia le risorse."""

    @property
    @abstractmethod
    def connected(self) -> bool: ...

    @abstractmethod
    async def read_tag(self, name: str) -> TagValue:
        """Lettura puntuale. In caso di errore di comunicazione restituisce qualità BAD (non solleva)."""

    @abstractmethod
    async def write_tag(self, name: str, value: Any) -> None:
        """Scrittura. Solleva `TagNotWritableError`, `TagValueError` o `TagCommunicationError`."""

    @abstractmethod
    def subscribe(self, name: str, callback: TagCallback) -> Subscription:
        """Registra una callback (sync o async) chiamata a ogni variazione del tag."""

    @abstractmethod
    def add_connection_listener(self, listener: ConnectionListener) -> None:
        """Registra una callback chiamata a ogni cambio di stato della connessione."""

    def last_value(self, name: str) -> TagValue | None:
        """Ultimo valore noto (da subscription), se disponibile."""
        return None

    async def wait_connected(self, timeout: float | None = None) -> bool:
        """Attende la connessione. Restituisce False allo scadere del timeout."""
        return self.connected

    async def __aenter__(self) -> "TagSource":
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.stop()


class _SubscriptionHandle:
    def __init__(self, source: "BaseTagSource", name: str, callback: TagCallback) -> None:
        self._source = source
        self.name = name
        self.callback = callback
        self._active = True

    def unsubscribe(self) -> None:
        if self._active:
            self._active = False
            self._source._remove_subscriber(self)


class BaseTagSource(TagSource):
    """Implementazione di base riutilizzabile dai driver concreti."""

    def __init__(self, registry: TagRegistry) -> None:
        self.registry = registry
        self._subscribers: dict[str, list[_SubscriptionHandle]] = defaultdict(list)
        self._cache: dict[str, TagValue] = {}
        self._connection_listeners: list[ConnectionListener] = []
        self._connected = False
        self._connected_event: asyncio.Event | None = None
        self._pending_tasks: set[asyncio.Task[Any]] = set()

    # ---- stato connessione -------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._connected

    def add_connection_listener(self, listener: ConnectionListener) -> None:
        self._connection_listeners.append(listener)

    def _set_connected(self, value: bool) -> None:
        if value == self._connected:
            return
        self._connected = value
        if self._connected_event is not None:
            if value:
                self._connected_event.set()
            else:
                self._connected_event.clear()
        for listener in list(self._connection_listeners):
            try:
                listener(value)
            except Exception:
                logger.exception("Errore in un listener di connessione")

    async def wait_connected(self, timeout: float | None = None) -> bool:
        if self._connected:
            return True
        if self._connected_event is None:
            self._connected_event = asyncio.Event()
        try:
            await asyncio.wait_for(self._connected_event.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return True

    # ---- subscription -----------------------------------------------------
    def subscribe(self, name: str, callback: TagCallback) -> Subscription:
        self.registry.get(name)  # valida il nome: UnknownTagError se non esiste
        handle = _SubscriptionHandle(self, name, callback)
        first = not self._subscribers[name]
        self._subscribers[name].append(handle)
        if first:
            self._on_first_subscriber(name)
        cached = self._cache.get(name)
        if cached is not None:
            # L'iscritto riceve subito l'ultimo valore noto, senza attendere la prossima variazione.
            self._invoke(handle, cached)
        return handle

    def _remove_subscriber(self, handle: _SubscriptionHandle) -> None:
        handles = self._subscribers.get(handle.name, [])
        if handle in handles:
            handles.remove(handle)
        if not handles:
            self._subscribers.pop(handle.name, None)
            self._on_last_unsubscribe(handle.name)

    def subscribed_names(self) -> list[str]:
        return list(self._subscribers)

    def _on_first_subscriber(self, name: str) -> None:
        """Hook per i driver: il tag ha ora almeno un iscritto."""

    def _on_last_unsubscribe(self, name: str) -> None:
        """Hook per i driver: il tag non ha più iscritti."""

    def last_value(self, name: str) -> TagValue | None:
        return self._cache.get(name)

    def _dispatch(self, value: TagValue) -> None:
        """Aggiorna la cache e notifica gli iscritti. Le eccezioni delle callback non si propagano."""
        self._cache[value.name] = value
        for handle in list(self._subscribers.get(value.name, ())):
            self._invoke(handle, value)

    def _invoke(self, handle: _SubscriptionHandle, value: TagValue) -> None:
        try:
            result = handle.callback(value)
            if inspect.isawaitable(result):
                task = asyncio.ensure_future(result)
                self._pending_tasks.add(task)
                task.add_done_callback(self._task_done)
        except Exception:
            logger.exception("Errore nella callback di subscription del tag {}", value.name)

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        self._pending_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.opt(exception=task.exception()).error("Errore in una callback asincrona di subscription")

    def _mark_all_bad(self, status: str) -> None:
        """Propaga qualità BAD a tutti i tag sottoscritti (es. perdita connessione)."""
        for name in list(self._subscribers):
            previous = self._cache.get(name)
            if previous is not None and not previous.is_good and previous.status == status:
                continue  # già segnalato: niente notifiche ripetute a ogni tentativo di riconnessione
            self._dispatch(TagValue.bad(name, status, previous.value if previous else None))

    # ---- scrittura --------------------------------------------------------
    def _validate_write(self, name: str, value: Any) -> tuple[TagDefinition, Any]:
        """Controlli comuni a ogni driver: tag esistente, scrivibile, valore convertibile."""
        definition = self.registry.get(name)
        if not definition.writable:
            raise TagNotWritableError(f"il tag {name} non è scrivibile (writable=false)")
        return definition, coerce_value(definition.data_type, value)
