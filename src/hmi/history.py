"""Storico dei tag per i trend: lettura dalla tabella `tag_log` scritta dal logger.

Le query sono bloccanti (PyMySQL) e girano nel pool di thread di Qt tramite `HistoryLoader`:
la GUI non aspetta mai il database. Su intervalli lunghi i campioni vengono mediati per
intervalli di tempo (al massimo `max_points` punti per tag), così un trend di 24 ore resta leggero.
"""

from __future__ import annotations

import itertools
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from loguru import logger
from PySide6.QtCore import QObject, QThreadPool, Signal

Point = tuple[float, float]  # (epoch UTC in secondi, valore)
# record grezzo per la consultazione dello storico: (epoch UTC, tag, valore, testo, qualità)
Record = tuple[float, str, "float | None", "str | None", str]

PREVIOUS_SQL = (
    "SELECT UNIX_TIMESTAMP(timestamp_utc), `value` FROM tag_log"
    " WHERE tag_name = %s AND timestamp_utc < %s AND quality = 'GOOD' AND `value` IS NOT NULL"
    " ORDER BY timestamp_utc DESC LIMIT 1"
)
RAW_SQL = (
    "SELECT UNIX_TIMESTAMP(timestamp_utc), `value` FROM tag_log"
    " WHERE tag_name = %s AND timestamp_utc >= %s AND timestamp_utc < %s AND quality = 'GOOD' AND `value` IS NOT NULL"
    " ORDER BY timestamp_utc LIMIT %s"
)
BUCKET_SQL = (
    "SELECT FLOOR(UNIX_TIMESTAMP(timestamp_utc) / %s) * %s AS t, AVG(`value`) FROM tag_log"
    " WHERE tag_name = %s AND timestamp_utc >= %s AND timestamp_utc < %s AND quality = 'GOOD' AND `value` IS NOT NULL"
    " GROUP BY t ORDER BY t"
)


RECORDS_SQL = (
    "SELECT UNIX_TIMESTAMP(timestamp_utc), tag_name, `value`, value_text, quality FROM tag_log"
    " WHERE timestamp_utc >= %s AND timestamp_utc < %s{tags} ORDER BY timestamp_utc DESC, id DESC LIMIT %s"
)


class HistoryError(Exception):
    pass


class HistoryProvider(ABC):
    @abstractmethod
    def query(self, tag: str, start: datetime, end: datetime, max_points: int = 1000) -> list[Point]:
        """Campioni nell'intervallo [start, end) più l'ultimo precedente a `start` (da cui parte la
        linea). Bloccante: chiamato da un thread di lavoro. Solleva HistoryError."""

    def records(self, tags: Iterable[str], start: datetime, end: datetime, limit: int = 5000) -> list[Record]:
        """Record dell'intervallo [start, end), dal più recente, di tutte le qualità; `tags` vuoto =
        tutti i tag. Bloccante. Solleva HistoryError."""
        raise HistoryError("questo storico non permette la consultazione dei record")


@dataclass
class DbSettings:
    host: str = "127.0.0.1"
    port: int = 3306
    user: str = "scada_logger"
    password: str = ""
    database: str = "scada"
    connect_timeout_s: float = 5.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DbSettings":
        return cls(
            host=str(data.get("host", "127.0.0.1")),
            port=int(data.get("port", 3306)),
            user=str(data.get("user", "scada_logger")),
            password=str(data.get("password", "")),
            database=str(data.get("database", "scada")),
            connect_timeout_s=float(data.get("connect_timeout_s", 5.0)),
        )


def _naive_utc(ts: datetime) -> datetime:
    return ts.astimezone(timezone.utc).replace(tzinfo=None)


class MariaDBHistory(HistoryProvider):
    """Una connessione per richiesta: le query sono rare (apertura trend, cambio intervallo)."""

    def __init__(self, settings: DbSettings) -> None:
        self.settings = settings

    def _connect(self):  # type: ignore[no-untyped-def]
        import pymysql

        s = self.settings
        return pymysql.connect(
            host=s.host,
            port=s.port,
            user=s.user,
            password=s.password,
            database=s.database,
            connect_timeout=max(1, int(s.connect_timeout_s)),
            read_timeout=30,
            charset="utf8mb4",
            autocommit=True,
            init_command="SET time_zone = '+00:00'",  # timestamp_utc è UTC: UNIX_TIMESTAMP non deve convertire
        )

    def query(self, tag: str, start: datetime, end: datetime, max_points: int = 1000) -> list[Point]:
        span = (end - start).total_seconds()
        if span <= 0:
            return []
        bucket = span / max(1, max_points)
        lo, hi = _naive_utc(start), _naive_utc(end)
        try:
            conn = self._connect()
        except Exception as exc:
            raise HistoryError(f"MariaDB {self.settings.host}:{self.settings.port} non disponibile: {exc}") from exc
        try:
            with conn.cursor() as cur:
                cur.execute(PREVIOUS_SQL, (tag, lo))
                rows: list[Any] = list(cur.fetchall())
                if bucket <= 1.0:
                    cur.execute(RAW_SQL, (tag, lo, hi, max_points * 4))
                    rows += cur.fetchall()
                else:
                    cur.execute(BUCKET_SQL, (bucket, bucket, tag, lo, hi))
                    rows += [(t + bucket / 2, v) for t, v in cur.fetchall()]  # punto al centro dell'intervallo
        except Exception as exc:
            raise HistoryError(f"lettura storico di {tag} non riuscita: {exc}") from exc
        finally:
            conn.close()
        return [(float(t), float(v)) for t, v in rows if t is not None and v is not None]

    def records(self, tags: Iterable[str], start: datetime, end: datetime, limit: int = 5000) -> list[Record]:
        names = list(tags)
        where = f" AND tag_name IN ({', '.join(['%s'] * len(names))})" if names else ""
        try:
            conn = self._connect()
        except Exception as exc:
            raise HistoryError(f"MariaDB {self.settings.host}:{self.settings.port} non disponibile: {exc}") from exc
        try:
            with conn.cursor() as cur:
                cur.execute(RECORDS_SQL.format(tags=where), (_naive_utc(start), _naive_utc(end), *names, int(limit)))
                rows = cur.fetchall()
        except Exception as exc:
            raise HistoryError(f"lettura dello storico non riuscita: {exc}") from exc
        finally:
            conn.close()
        return [(float(t), str(n), None if v is None else float(v), None if x is None else str(x), str(q))
                for t, n, v, x, q in rows if t is not None]


class MemoryHistory(HistoryProvider):
    """Storico in memoria (test e demo): {tag: [(epoch, valore), ...]} ordinati."""

    def __init__(self, data: dict[str, list[Point]] | None = None) -> None:
        self.data = data or {}
        self.queries: list[tuple[str, datetime, datetime]] = []

    def query(self, tag: str, start: datetime, end: datetime, max_points: int = 1000) -> list[Point]:
        self.queries.append((tag, start, end))
        t0, t1 = start.timestamp(), end.timestamp()
        points = self.data.get(tag, [])
        before = [p for p in points if p[0] < t0][-1:]
        return before + [p for p in points if t0 <= p[0] < t1]

    def records(self, tags: Iterable[str], start: datetime, end: datetime, limit: int = 5000) -> list[Record]:
        names = set(tags) or set(self.data)
        t0, t1 = start.timestamp(), end.timestamp()
        rows = [(t, name, v, None, "GOOD") for name in names for t, v in self.data.get(name, []) if t0 <= t < t1]
        return sorted(rows, key=lambda r: r[0], reverse=True)[:limit]


class HistoryLoader(QObject):
    """Esegue le query nel pool di thread; il risultato arriva nel thread GUI con `finished`.

    Unico per applicazione (vedi `history_loader()`): i widget si collegano al segnale e
    filtrano per token, così un widget distrutto nel frattempo non riceve nulla.
    """

    finished = Signal(int, object, str)  # token, {tag: [punti]}, errore ("" se nessuno)

    def __init__(self) -> None:
        super().__init__()
        self._tokens = itertools.count(1)
        self.pool = QThreadPool.globalInstance()

    def request(self, provider: HistoryProvider, tags: Iterable[str], start: datetime, end: datetime, max_points: int = 1000) -> int:
        token = next(self._tokens)
        names = list(tags)

        def run() -> None:
            result: dict[str, list[Point]] = {}
            errors = []
            for name in names:
                try:
                    result[name] = provider.query(name, start, end, max_points)
                except Exception as exc:  # anche errori imprevisti: il trend mostra solo il tempo reale
                    errors.append(str(exc))
            if errors:
                logger.debug("Storico non disponibile: {}", errors[0])
            self.finished.emit(token, result, errors[0] if errors else "")

        self.pool.start(run)
        return token


_loader: HistoryLoader | None = None


def history_loader() -> HistoryLoader:
    global _loader
    if _loader is None:
        _loader = HistoryLoader()
    return _loader
