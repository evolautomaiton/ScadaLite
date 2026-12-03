"""Servizio di logging: collega una `TagSource` alle politiche e allo store, con coda e flush a lotti."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from loguru import logger

from scada_core.interfaces import Subscription, TagSource
from scada_core.models import TagValue, utc_now

from .config import LoggerConfig, LogMode
from .policies import LogPolicy, make_policy
from .store import LogRecord, RecordStore, StoreError


@dataclass
class LoggerStats:
    queued: int = 0
    written: int = 0
    dropped: int = 0
    failed_flushes: int = 0


class TagLoggerService:
    MAX_TICK_S = 0.2  # risoluzione dei campionamenti periodici (ridotta per intervalli molto brevi)

    def __init__(
        self,
        source: TagSource,
        config: LoggerConfig,
        store: RecordStore,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.source = source
        self.config = config
        self.store = store
        self.stats = LoggerStats()
        self._clock = clock
        self._policies: dict[str, LogPolicy] = {r.tag: make_policy(r) for r in config.active_rules}
        self._periodic = [p for p in self._policies.values() if p.rule.mode is LogMode.PERIODIC]
        intervals = [p.rule.interval_s for p in self._periodic if p.rule.interval_s]
        self._tick_s = min([self.MAX_TICK_S] + [i / 4 for i in intervals])
        self._queue: deque[LogRecord] = deque()
        self._subscriptions: list[Subscription] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._flush_now = asyncio.Event()
        self._flush_lock = asyncio.Lock()
        self._last_error_log = 0.0

    @property
    def queue_size(self) -> int:
        return len(self._queue)

    async def start(self) -> None:
        if not self._policies:
            logger.warning("Logger: nessun tag abilitato alla registrazione")
        try:
            await self.store.open()
        except StoreError as exc:
            logger.warning("{} - i record restano in coda, nuovo tentativo a ogni flush", exc)
        for name, policy in self._policies.items():
            self._subscriptions.append(self.source.subscribe(name, self._make_callback(policy)))
        self._tasks = [asyncio.create_task(self._flush_loop(), name="logger-flush")]
        if self._periodic:
            self._tasks.append(asyncio.create_task(self._tick_loop(), name="logger-tick"))
        logger.info(
            "Logger avviato: {} tag ({} periodic, {} on_change)",
            len(self._policies),
            len(self._periodic),
            len(self._policies) - len(self._periodic),
        )

    async def stop(self, flush_timeout_s: float = 10.0) -> None:
        for sub in self._subscriptions:
            sub.unsubscribe()
        self._subscriptions.clear()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks.clear()
        try:
            await asyncio.wait_for(self.flush(), timeout=flush_timeout_s)
        except asyncio.TimeoutError:
            logger.error("Logger: flush finale non completato, {} record persi", len(self._queue))
        if self._queue:
            logger.error("Logger: {} record non scritti alla chiusura", len(self._queue))
        await self.store.close()

    # ---- ingresso dati ------------------------------------------------------
    def _make_callback(self, policy: LogPolicy) -> Callable[[TagValue], None]:
        def callback(value: TagValue) -> None:
            record = policy.on_value(value)
            if record is not None:
                self._enqueue(record)

        return callback

    def _enqueue(self, value: TagValue) -> None:
        if len(self._queue) >= self.config.max_queue_size:
            self._queue.popleft()  # si sacrifica il dato più vecchio, mai il processo
            self.stats.dropped += 1
            if self.stats.dropped == 1 or self.stats.dropped % 1000 == 0:
                logger.error("Logger: coda piena ({}), scartati {} record", self.config.max_queue_size, self.stats.dropped)
        self._queue.append(LogRecord.from_tag_value(value))
        self.stats.queued += 1
        if len(self._queue) >= self.config.batch_size:
            self._flush_now.set()

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(self._tick_s)
            now = self._clock()
            for policy in self._periodic:
                record = policy.on_tick(now)
                if record is not None:
                    self._enqueue(record)

    # ---- uscita verso lo store -------------------------------------------
    async def _flush_loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._flush_now.wait(), timeout=self.config.flush_interval_s)
            except asyncio.TimeoutError:
                pass
            self._flush_now.clear()
            await self.flush()

    async def flush(self) -> int:
        """Scrive la coda a lotti. Su errore rimette il lotto in testa e si ferma fino al prossimo giro."""
        written = 0
        async with self._flush_lock:
            while self._queue:
                batch = [self._queue.popleft() for _ in range(min(self.config.batch_size, len(self._queue)))]
                try:
                    await self.store.write_batch(batch)
                except Exception as exc:
                    self._queue.extendleft(reversed(batch))
                    self.stats.failed_flushes += 1
                    self._log_store_error(exc)
                    break
                written += len(batch)
                self.stats.written += len(batch)
        if written:
            logger.debug("Logger: scritti {} record", written)
        return written

    def _log_store_error(self, exc: Exception) -> None:
        now = time.monotonic()
        if now - self._last_error_log > 30:  # niente flood di log con il DB giù
            level = "WARNING" if isinstance(exc, StoreError) else "ERROR"
            logger.log(level, "Logger: scrittura fallita ({}); {} record in coda", exc, len(self._queue))
            self._last_error_log = now
