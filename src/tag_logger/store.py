"""Interfaccia di persistenza dei record e implementazioni non-DB (memoria, console)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Sequence

from loguru import logger

from scada_core.models import Quality, TagValue, ensure_utc


@dataclass(frozen=True)
class LogRecord:
    tag_name: str
    value: Any
    quality: Quality
    timestamp_utc: datetime

    @classmethod
    def from_tag_value(cls, value: TagValue) -> "LogRecord":
        return cls(value.name, value.value, value.quality, ensure_utc(value.timestamp))


class StoreError(Exception):
    """Errore di persistenza: il servizio rimette in coda i record e riprova."""


class RecordStore(ABC):
    async def open(self) -> None:
        """Connessione e migrazione schema. Può fallire: il servizio riproverà a ogni flush."""

    async def close(self) -> None: ...

    @abstractmethod
    async def write_batch(self, records: Sequence[LogRecord]) -> None:
        """Scrive i record atomicamente; solleva `StoreError` in caso di errore."""


class MemoryStore(RecordStore):
    """Store in memoria, per test e demo."""

    def __init__(self, max_records: int | None = None) -> None:
        self.records: deque[LogRecord] = deque(maxlen=max_records)

    async def write_batch(self, records: Sequence[LogRecord]) -> None:
        self.records.extend(records)

    def for_tag(self, name: str) -> list[LogRecord]:
        return [r for r in self.records if r.tag_name == name]


class ConsoleStore(RecordStore):
    """Stampa i record nel log: utile con `--dry-run` per verificare la configurazione."""

    async def write_batch(self, records: Iterable[LogRecord]) -> None:
        for r in records:
            logger.info("LOG {} = {!r} [{}] @ {}", r.tag_name, r.value, r.quality.value, r.timestamp_utc.isoformat())
