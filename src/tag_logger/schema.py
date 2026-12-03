"""Schema del database e migrazioni idempotenti, applicate all'avvio.

Ogni migrazione ha un numero di versione; quelle già applicate sono registrate in
`schema_migrations`. Le istruzioni usano comunque `IF NOT EXISTS`, così l'esecuzione è sicura
anche su un database creato a mano con `sql/bootstrap.sql`. Un lock applicativo (`GET_LOCK`)
evita che due istanze migrino in contemporanea.

Per evolvere lo schema: aggiungere una `Migration(version=N+1, ...)` in coda a `MIGRATIONS`
(mai modificare una migrazione già rilasciata) e riportare la modifica in `sql/bootstrap.sql`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from loguru import logger

LOCK_NAME = "scada_lite_schema_migration"

MIGRATIONS_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version      INT          NOT NULL PRIMARY KEY,
    description  VARCHAR(255) NOT NULL,
    applied_at   DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

TAG_LOG_DDL = """
CREATE TABLE IF NOT EXISTS tag_log (
    id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tag_name       VARCHAR(128)    NOT NULL,
    `value`        DOUBLE          NULL COMMENT 'valori numerici e booleani (0/1)',
    value_text     VARCHAR(1024)   NULL COMMENT 'valori stringa',
    quality        ENUM('GOOD','UNCERTAIN','BAD') NOT NULL,
    timestamp_utc  DATETIME(6)     NOT NULL COMMENT 'sempre UTC',
    PRIMARY KEY (id),
    KEY ix_tag_log_tag_time (tag_name, timestamp_utc),
    KEY ix_tag_log_time (timestamp_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


@dataclass(frozen=True)
class Migration:
    version: int
    description: str
    statements: tuple[str, ...]


MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "tabella tag_log", (TAG_LOG_DDL,)),
)


async def migrate(conn: Any) -> list[int]:
    """Applica le migrazioni mancanti. Restituisce le versioni applicate in questa chiamata."""
    applied_now: list[int] = []
    async with conn.cursor() as cur:
        await cur.execute("SELECT GET_LOCK(%s, 30)", (LOCK_NAME,))
        row = await cur.fetchone()
        if not row or row[0] != 1:
            raise RuntimeError("impossibile ottenere il lock di migrazione dello schema")
        try:
            await cur.execute(MIGRATIONS_TABLE_DDL)
            await cur.execute("SELECT version FROM schema_migrations")
            done = {int(r[0]) for r in await cur.fetchall()}
            for migration in MIGRATIONS:
                if migration.version in done:
                    continue
                for statement in migration.statements:
                    await cur.execute(statement)
                await cur.execute(
                    "INSERT INTO schema_migrations (version, description) VALUES (%s, %s)",
                    (migration.version, migration.description),
                )
                await conn.commit()
                applied_now.append(migration.version)
                logger.info("Schema DB: applicata migrazione {} ({})", migration.version, migration.description)
        finally:
            await cur.execute("SELECT RELEASE_LOCK(%s)", (LOCK_NAME,))
            await cur.fetchone()
    return applied_now
