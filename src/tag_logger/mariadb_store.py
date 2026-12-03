"""Persistenza su MariaDB con aiomysql (driver puro Python: nessuna compilazione su Windows)."""

from __future__ import annotations

from datetime import timezone
from typing import Any, Sequence

import aiomysql
from loguru import logger

from .config import DatabaseConfig
from .schema import migrate
from .store import LogRecord, RecordStore, StoreError

INSERT_SQL = "INSERT INTO tag_log (tag_name, `value`, value_text, quality, timestamp_utc) VALUES (%s, %s, %s, %s, %s)"


def record_to_row(record: LogRecord) -> tuple[Any, ...]:
    """Mappa un record sulle colonne: numeri e bool in `value`, stringhe in `value_text`."""
    value = record.value
    if value is None:
        number, text = None, None
    elif isinstance(value, bool):
        number, text = (1.0 if value else 0.0), None
    elif isinstance(value, (int, float)):
        number, text = float(value), None
    else:
        number, text = None, str(value)[:1024]
    timestamp = record.timestamp_utc.astimezone(timezone.utc).replace(tzinfo=None)
    return (record.tag_name, number, text, record.quality.value, timestamp)


class MariaDBStore(RecordStore):
    def __init__(self, config: DatabaseConfig) -> None:
        self.config = config
        self._pool: aiomysql.Pool | None = None

    async def open(self) -> None:
        if self._pool is not None:
            return
        cfg = self.config
        try:
            pool = await aiomysql.create_pool(
                host=cfg.host,
                port=cfg.port,
                user=cfg.user,
                password=cfg.password,
                db=cfg.database,
                minsize=1,
                maxsize=max(1, cfg.pool_size),
                connect_timeout=cfg.connect_timeout_s,
                autocommit=False,
                charset="utf8mb4",
                init_command="SET time_zone = '+00:00'",  # le DATETIME sono UTC per costruzione
                pool_recycle=3600,
            )
            async with pool.acquire() as conn:
                await migrate(conn)
        except Exception as exc:
            raise StoreError(f"MariaDB {cfg.host}:{cfg.port}/{cfg.database} non disponibile: {exc}") from exc
        self._pool = pool
        logger.success("Connesso a MariaDB {}:{}/{}", cfg.host, cfg.port, cfg.database)

    async def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.close()
            await pool.wait_closed()

    async def write_batch(self, records: Sequence[LogRecord]) -> None:
        if not records:
            return
        await self.open()
        assert self._pool is not None
        try:
            async with self._pool.acquire() as conn:
                try:
                    async with conn.cursor() as cur:
                        await cur.executemany(INSERT_SQL, [record_to_row(r) for r in records])
                    await conn.commit()
                except Exception:
                    await conn.rollback()
                    raise
        except Exception as exc:
            # Pool scartato: al prossimo flush si riconnette da zero (connessioni morte dopo un riavvio del DB).
            await self._discard_pool()
            raise StoreError(f"inserimento di {len(records)} record fallito: {exc}") from exc

    async def _discard_pool(self) -> None:
        pool, self._pool = self._pool, None
        if pool is None:
            return
        try:
            pool.terminate()
            await pool.wait_closed()
        except Exception:
            pass
