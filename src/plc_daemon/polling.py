"""Base dei driver a polling (Rockwell EtherNet/IP, Omron FINS e simili).

A differenza di OPC UA questi protocolli non notificano le variazioni: si leggono i tag a
intervalli. Qui stanno le parti comuni:
- connessione supervisionata, con riconnessione e backoff esponenziale;
- tag letti solo se qualcuno li segue, raggruppati per intervallo di polling (poll_ms del tag,
  altrimenti quello della connessione), letti in blocco a ogni scadenza del gruppo;
- notifica agli iscritti solo quando valore o qualità cambiano;
- rilettura immediata di un tag appena scritto, così l'HMI si aggiorna subito;
- un tag con indirizzo sbagliato diventa BAD senza fermare gli altri; un errore di
  comunicazione porta tutti i tag a BAD e avvia la riconnessione.

Un driver implementa `_open`, `_close`, `_read` e `_write`. I driver basati su librerie
sincrone usano `_blocking`: tutte le chiamate passano da un solo thread dedicato, in ordine.
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, TypeVar

from loguru import logger

from scada_core.errors import SourceNotConnectedError, TagCommunicationError
from scada_core.interfaces import BaseTagSource
from scada_core.models import TagDefinition, TagValue, TagValueError, coerce_value
from scada_core.registry import TagRegistry

from .backoff import ExponentialBackoff

T = TypeVar("T")
MIN_POLL_MS = 10


def describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


def soft_coerce(definition: TagDefinition, value: Any) -> Any:
    """Valore letto convertito nel tipo della tabella tag, se possibile (altrimenti invariato)."""
    if value is None:
        return None
    try:
        return coerce_value(definition.data_type, value)
    except (TagValueError, TypeError, ValueError):
        return value


class PollingTagSource(BaseTagSource):
    driver_label = "PLC"

    def __init__(
        self,
        registry: TagRegistry,
        *,
        name: str = "",
        poll_ms: float = 500,
        timeout_s: float = 3.0,
        reconnect: dict[str, float] | None = None,
    ) -> None:
        super().__init__(registry)
        self.name = name or self.driver_label
        self.poll_ms = max(MIN_POLL_MS, float(poll_ms))
        self.timeout_s = float(timeout_s)
        self.reconnect = dict(reconnect or {})
        self._supervisor: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._wake: asyncio.Event | None = None
        self._io_lock: asyncio.Lock | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._attempted = False
        self._next_due: dict[float, float] = {}
        self._urgent: set[str] = set()
        self.make_backoff()   # parametri non validi: errore subito, non al primo distacco

    # ---- da implementare nei driver ----------------------------------------
    async def _open(self) -> None:
        """Apre la connessione; solleva se non riesce."""
        raise NotImplementedError

    async def _close(self) -> None:
        """Chiude la connessione (senza sollevare)."""

    async def _read(self, names: list[str]) -> dict[str, TagValue]:
        """Legge i tag: un TagValue per nome (BAD per i singoli tag non leggibili).
        Solleva per gli errori di comunicazione: la connessione viene riaperta."""
        raise NotImplementedError

    async def _write(self, definition: TagDefinition, value: Any) -> None:
        """Scrive un valore già convertito nel tipo del tag; solleva TagCommunicationError."""
        raise NotImplementedError

    # ---- utilità per i driver ----------------------------------------------
    async def _blocking(self, func: Callable[..., T], *args: Any) -> T:
        """Esegue una chiamata sincrona nel thread della connessione, con il timeout del driver."""
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"plc-{self.name}")
        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(loop.run_in_executor(self._executor, func, *args), timeout=self.timeout_s * 2 + 1)

    def make_backoff(self) -> ExponentialBackoff:
        return ExponentialBackoff(
            initial_s=float(self.reconnect.get("initial_s", 1.0)),
            max_s=float(self.reconnect.get("max_s", 30.0)),
            factor=float(self.reconnect.get("factor", 2.0)),
            jitter=float(self.reconnect.get("jitter", 0.1)),
        )

    def poll_interval_ms(self, name: str) -> float:
        return max(MIN_POLL_MS, float(self.registry.get(name).poll_ms or self.poll_ms))

    # ---- ciclo di vita -----------------------------------------------------
    async def start(self) -> None:
        if self._supervisor is not None:
            return
        self._stop_event = asyncio.Event()
        self._wake = asyncio.Event()
        self._io_lock = asyncio.Lock()
        self._supervisor = asyncio.create_task(self._supervise(), name=f"{self.driver_label}-{self.name}")

    async def stop(self) -> None:
        if self._supervisor is None:
            return
        assert self._stop_event is not None
        self._stop_event.set()
        self._supervisor.cancel()
        try:
            await self._supervisor
        except asyncio.CancelledError:
            pass
        self._supervisor = None
        await self._safe_close()
        self._set_connected(False)
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None
        logger.info("{} {}: sorgente fermata", self.driver_label, self.name)

    @property
    def _stopping(self) -> bool:
        return self._stop_event is not None and self._stop_event.is_set()

    async def _safe_close(self) -> None:
        try:
            await asyncio.wait_for(self._close(), timeout=self.timeout_s)
        except Exception as exc:
            logger.debug("{} {}: chiusura non pulita: {}", self.driver_label, self.name, describe(exc))

    async def _supervise(self) -> None:
        backoff = self.make_backoff()
        while not self._stopping:
            try:
                await asyncio.wait_for(self._open(), timeout=self.timeout_s * 3)
                self._attempted = True
                backoff.reset()
                self._set_connected(True)
                logger.success("{} {}: connesso", self.driver_label, self.name)
                self._next_due.clear()
                await self._poll_loop()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self._stopping:
                    state = "persa" if self.connected else "non riuscita"
                    logger.warning("{} {}: connessione {}: {}", self.driver_label, self.name, state, describe(exc))
            self._attempted = True
            self._set_connected(False)
            self._mark_all_bad(f"Connessione {self.driver_label} assente")
            await self._safe_close()
            if self._stopping:
                break
            delay = backoff.next_delay()
            logger.info("{} {}: nuovo tentativo tra {:.1f} s (tentativo {})", self.driver_label, self.name, delay, backoff.attempt)
            assert self._stop_event is not None
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    # ---- polling -----------------------------------------------------------
    def _groups(self) -> dict[float, list[str]]:
        groups: dict[float, list[str]] = {}
        for name in self.subscribed_names():
            groups.setdefault(self.poll_interval_ms(name), []).append(name)
        return groups

    async def _poll_loop(self) -> None:
        """Legge i gruppi alla loro scadenza; ritorna solo sollevando (connessione persa)."""
        assert self._wake is not None
        while not self._stopping:
            now = time.monotonic()
            groups = self._groups()
            due: list[str] = sorted(self._urgent)
            self._urgent.clear()
            for interval, names in groups.items():
                if self._next_due.get(interval, 0.0) <= now:
                    due.extend(n for n in names if n not in due)
                    self._next_due[interval] = now + interval / 1000
            for interval in list(self._next_due):
                if interval not in groups:
                    del self._next_due[interval]
            if due:
                await self._poll(due)
            wait = min((t for t in self._next_due.values()), default=now + 1.0) - time.monotonic()
            self._wake.clear()
            if wait > 0 and not self._urgent:
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=wait)
                except asyncio.TimeoutError:
                    pass

    async def _poll(self, names: list[str]) -> None:
        assert self._io_lock is not None
        async with self._io_lock:
            values = await self._read(names)
        for name in names:
            value = values.get(name) or TagValue.bad(name, "nessuna risposta per il tag")
            if name in self._subscribers:
                self._publish(value)

    def _publish(self, value: TagValue) -> None:
        """Notifica solo le variazioni di valore o di qualità."""
        previous = self._cache.get(value.name)
        if previous is not None and previous.quality == value.quality and previous.value == value.value and previous.status == value.status:
            return
        if not value.is_good and (previous is None or previous.is_good):
            logger.warning("{} {}: tag {} {}", self.driver_label, self.name, value.name, value.status or value.quality.value)
        self._dispatch(value)

    def _on_first_subscriber(self, name: str) -> None:
        if self.connected:
            self._urgent.add(name)          # primo valore subito, senza attendere il giro
            if self._wake is not None:
                self._wake.set()
        elif self._attempted and name not in self._cache:
            self._dispatch(TagValue.bad(name, f"Connessione {self.driver_label} assente"))

    # ---- lettura / scrittura -------------------------------------------------
    async def read_tag(self, name: str) -> TagValue:
        self.registry.get(name)
        if not self.connected or self._io_lock is None:
            return TagValue.bad(name, f"Connessione {self.driver_label} assente")
        try:
            async with self._io_lock:
                values = await self._read([name])
        except Exception as exc:
            logger.warning("{} {}: lettura di {} fallita: {}", self.driver_label, self.name, name, describe(exc))
            return TagValue.bad(name, describe(exc))
        return values.get(name) or TagValue.bad(name, "nessuna risposta per il tag")

    async def write_tag(self, name: str, value: Any) -> None:
        definition, coerced = self._validate_write(name, value)
        if not self.connected or self._io_lock is None:
            raise SourceNotConnectedError(f"scrittura di {name} impossibile: PLC non connesso")
        try:
            async with self._io_lock:
                await self._write(definition, coerced)
        except TagCommunicationError as exc:
            logger.error("WRITE {} = {!r} fallita: {}", name, coerced, exc)
            raise
        except Exception as exc:
            logger.error("WRITE {} = {!r} fallita: {}", name, coerced, describe(exc))
            raise TagCommunicationError(f"scrittura di {name} fallita: {describe(exc)}") from exc
        logger.info("WRITE {} = {!r}", name, coerced)
        if name in self._subscribers:      # rilettura immediata: l'HMI vede subito il nuovo valore
            self._urgent.add(name)
            if self._wake is not None:
                self._wake.set()
