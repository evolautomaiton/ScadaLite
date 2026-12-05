from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import pytest

from scada_core.errors import ConfigError
from scada_core.mock_source import MockTagSource
from scada_core.models import Quality, TagValue
from tag_logger import LoggerConfig, LogMode, MemoryStore, TagLoggerService, TagLogRule
from tag_logger.mariadb_store import MariaDBStore, record_to_row
from tag_logger.policies import OnChangePolicy, PeriodicPolicy
from tag_logger.schema import MIGRATIONS, TAG_LOG_DDL, migrate
from tag_logger.store import LogRecord, StoreError

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def tv(value, quality=Quality.GOOD, seconds=0.0, name="X"):
    return TagValue(name, value, quality, T0 + timedelta(seconds=seconds))


# ---- politiche ---------------------------------------------------------------
def test_on_change_with_deadband():
    policy = OnChangePolicy(TagLogRule("X", LogMode.ON_CHANGE, deadband=1.0))
    logged = [policy.on_value(tv(v)) is not None for v in (10.0, 10.5, 10.9, 11.5, 11.0, 9.0)]
    assert logged == [True, False, False, True, False, True]


def test_on_change_without_deadband_and_quality_change():
    policy = OnChangePolicy(TagLogRule("X", LogMode.ON_CHANGE))
    values = [tv(True), tv(True), tv(False), tv(False, Quality.BAD), tv(False, Quality.BAD), tv(False)]
    assert [policy.on_value(v) is not None for v in values] == [True, False, True, True, False, True]


def test_periodic_samples_latest_value_at_interval():
    policy = PeriodicPolicy(TagLogRule("X", LogMode.PERIODIC, interval_s=5))
    assert policy.on_tick(T0) is None  # nessun valore ancora
    policy.on_value(tv(1.0))
    first = policy.on_tick(T0)
    assert first.value == 1.0 and first.timestamp == T0
    policy.on_value(tv(2.0, seconds=1))
    assert policy.on_tick(T0 + timedelta(seconds=4.9)) is None
    second = policy.on_tick(T0 + timedelta(seconds=5))
    assert second.value == 2.0 and second.timestamp == T0 + timedelta(seconds=5)
    # dopo una lunga pausa non recupera i campioni persi
    assert policy.on_tick(T0 + timedelta(seconds=60)) is not None
    assert policy.on_tick(T0 + timedelta(seconds=61)) is None


# ---- configurazione ---------------------------------------------------------
def test_config_from_example(config, registry):
    cfg = LoggerConfig.from_config(config, registry)
    rules = {r.tag: r for r in cfg.rules}
    assert rules["Tank_Level"].mode is LogMode.PERIODIC and rules["Tank_Level"].interval_s == 5
    assert rules["Speed_Actual"].deadband == 5.0
    assert not rules["Motor_Start"].enabled
    assert "Motor_Start" not in {r.tag for r in cfg.active_rules}


@pytest.mark.parametrize(
    "tags",
    [{"Nope": {}}, {"Speed_Setpoint": {"mode": "periodic"}}, {"Tank_Level": {"mode": "sometimes"}},
     {"Tank_Level": {"deadband": -1}}],
)
def test_config_errors(registry, tags):
    with pytest.raises(ConfigError):
        LoggerConfig.from_dict({"tags": tags}, registry)


def without_table_rules(registry):
    """Tabella senza colonne log*: le regole vengono solo dalla configurazione del test."""
    from dataclasses import replace

    from scada_core.models import LogSpec
    from scada_core.registry import TagRegistry

    return TagRegistry(replace(t, log=LogSpec()) for t in registry)


def test_include_all(registry):
    plain = without_table_rules(registry)
    cfg = LoggerConfig.from_dict({"include_all": True, "tags": {"Tank_Level": {"enabled": False}}}, plain)
    assert len(cfg.rules) == len(plain) and len(cfg.active_rules) == len(plain) - 1


def test_table_rules_and_yaml_override(registry):
    cfg = LoggerConfig.from_dict({"tags": {"Temperature": {"mode": "on_change"}}}, registry)
    rules = {r.tag: r for r in cfg.rules}
    assert rules["Boiler_Pressure"].mode is LogMode.PERIODIC and rules["Boiler_Pressure"].interval_s == 5
    assert rules["Temperature"].mode is LogMode.ON_CHANGE  # plant.yaml prevale sulla tabella
    assert not rules["Motor_Start"].enabled  # log=off
    assert "Recipe_Number" not in rules  # nessuna regola


# ---- servizio ---------------------------------------------------------------
class FlakyStore(MemoryStore):
    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures
        self.batches: list[int] = []

    async def write_batch(self, records):
        if self.failures:
            self.failures -= 1
            raise StoreError("DB giù")
        self.batches.append(len(records))
        await super().write_batch(records)


def service_for(registry, store, tags, **options):
    registry = without_table_rules(registry)
    source = MockTagSource(registry, update_interval_s=0.01, simulation={"Motor_Running": {"kind": "follow", "source": "Motor_Start"}})
    cfg = LoggerConfig.from_dict({"tags": tags, "flush_interval_s": 0.05, **options}, registry)
    return source, TagLoggerService(source, cfg, store)


async def test_service_logs_on_change_and_skips_disabled(registry):
    store = MemoryStore()
    source, service = service_for(
        registry, store, {"Motor_Running": {}, "Motor_Start": {"enabled": False}, "Speed_Setpoint": {}}
    )
    async with source:
        await service.start()
        await source.write_tag("Speed_Setpoint", 10)
        await source.write_tag("Speed_Setpoint", 10)  # nessuna variazione
        await source.write_tag("Speed_Setpoint", 20)
        await source.write_tag("Motor_Start", True)
        await asyncio.sleep(0.15)
        await service.stop()
    assert [r.value for r in store.for_tag("Speed_Setpoint")] == [0.0, 10.0, 20.0]
    assert [r.value for r in store.for_tag("Motor_Running")] == [False, True]
    assert store.for_tag("Motor_Start") == []
    assert all(r.timestamp_utc.tzinfo is timezone.utc for r in store.records)


async def test_service_periodic(registry):
    store = MemoryStore()
    source, service = service_for(registry, store, {"Tank_Level": {"mode": "periodic", "interval_s": 0.1}})
    async with source:
        await service.start()
        await asyncio.sleep(0.55)
        await service.stop()
    assert 4 <= len(store.for_tag("Tank_Level")) <= 7


async def test_service_retries_after_store_failure(registry):
    store = FlakyStore(failures=2)
    source, service = service_for(registry, store, {"Speed_Setpoint": {}})
    async with source:
        await service.start()
        for v in range(1, 6):
            await source.write_tag("Speed_Setpoint", v)
        await asyncio.sleep(0.3)
        await service.stop()
    assert [r.value for r in store.records] == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]  # nessuna perdita, ordine preservato
    assert service.stats.failed_flushes == 2


async def test_service_batches_and_drops_oldest_when_full(registry):
    store = FlakyStore(failures=10**6)
    source, service = service_for(registry, store, {"Speed_Setpoint": {}}, batch_size=2, max_queue_size=3)
    async with source:
        await service.start()
        for v in range(1, 6):
            await source.write_tag("Speed_Setpoint", v)
        assert service.queue_size == 3 and service.stats.dropped == 3
        store.failures = 0
        await service.flush()
        await service.stop()
    assert [r.value for r in store.records] == [3.0, 4.0, 5.0]
    assert store.batches == [2, 1]


# ---- MariaDB ------------------------------------------------------------------
def test_record_to_row():
    ts = datetime(2026, 6, 1, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    assert record_to_row(LogRecord("A", True, Quality.GOOD, ts)) == ("A", 1.0, None, "GOOD", datetime(2026, 6, 1, 12, 0))
    assert record_to_row(LogRecord("A", 7, Quality.BAD, ts))[1:4] == (7.0, None, "BAD")
    assert record_to_row(LogRecord("A", "ciao", Quality.GOOD, ts))[1:3] == (None, "ciao")
    assert record_to_row(LogRecord("A", None, Quality.BAD, ts))[1:3] == (None, None)


def _normalize(sql: str) -> str:
    sql = re.sub(r"--[^\n]*", "", sql)
    return re.sub(r"\s+", " ", sql).strip().rstrip(";").strip()


def test_bootstrap_sql_matches_migration():
    bootstrap = (Path(__file__).resolve().parents[1] / "sql" / "bootstrap.sql").read_text(encoding="utf-8")
    statements = [_normalize(s) for s in bootstrap.split(";")]
    assert _normalize(TAG_LOG_DDL) in statements


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._result = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, sql, params=None):
        self.conn.executed.append(_normalize(sql))
        if sql.startswith("SELECT GET_LOCK") or sql.startswith("SELECT RELEASE_LOCK"):
            self._result = [(1,)]
        elif sql.startswith("SELECT version"):
            self._result = [(v,) for v in sorted(self.conn.applied)]
        elif sql.startswith("INSERT INTO schema_migrations"):
            self.conn.applied.add(params[0])

    async def fetchone(self):
        return self._result[0] if self._result else None

    async def fetchall(self):
        return self._result


class FakeConnection:
    def __init__(self):
        self.executed: list[str] = []
        self.applied: set[int] = set()

    def cursor(self):
        return FakeCursor(self)

    async def commit(self):
        pass


async def test_migrations_are_idempotent():
    conn = FakeConnection()
    assert await migrate(conn) == [m.version for m in MIGRATIONS]
    assert _normalize(TAG_LOG_DDL) in conn.executed
    conn.executed.clear()
    assert await migrate(conn) == []
    assert _normalize(TAG_LOG_DDL) not in conn.executed
    assert conn.executed[-1].startswith("SELECT RELEASE_LOCK")


async def test_mariadb_store_unreachable_raises_store_error(free_port):
    from tag_logger.config import DatabaseConfig

    store = MariaDBStore(DatabaseConfig(host="127.0.0.1", port=free_port, connect_timeout_s=1))
    with pytest.raises(StoreError):
        await store.write_batch([LogRecord("A", 1, Quality.GOOD, T0)])


@pytest.mark.mariadb
@pytest.mark.skipif(not os.environ.get("SCADA_TEST_MARIADB"), reason="imposta SCADA_TEST_MARIADB=mysql://user:pwd@host:3306/db")
async def test_mariadb_roundtrip():
    from tag_logger.config import DatabaseConfig

    url = urlparse(os.environ["SCADA_TEST_MARIADB"])
    store = MariaDBStore(
        DatabaseConfig(host=url.hostname, port=url.port or 3306, user=url.username, password=url.password or "", database=url.path.lstrip("/"))
    )
    marker = f"pytest_{os.getpid()}"
    try:
        await store.open()
        await store.open()  # idempotente
        await store.write_batch([LogRecord(marker, 1.5, Quality.GOOD, T0), LogRecord(marker, "x", Quality.BAD, T0)])
        async with store._pool.acquire() as conn, conn.cursor() as cur:
            await cur.execute("SELECT `value`, value_text, quality, timestamp_utc FROM tag_log WHERE tag_name=%s ORDER BY id", (marker,))
            rows = await cur.fetchall()
            await cur.execute("DELETE FROM tag_log WHERE tag_name=%s", (marker,))
            await conn.commit()
        assert rows == ((1.5, None, "GOOD", T0.replace(tzinfo=None)), (None, "x", "BAD", T0.replace(tzinfo=None)))
    finally:
        await store.close()
