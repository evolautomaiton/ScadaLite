"""Registrazione storica dei tag su MariaDB."""

from __future__ import annotations

from scada_core.config import ConfigFile
from scada_core.interfaces import TagSource
from scada_core.registry import TagRegistry

from .config import DatabaseConfig, LoggerConfig, LogMode, TagLogRule
from .policies import LogPolicy, OnChangePolicy, PeriodicPolicy, make_policy
from .service import TagLoggerService
from .store import ConsoleStore, LogRecord, MemoryStore, RecordStore, StoreError


def build_logger_service(
    source: TagSource, config: ConfigFile, registry: TagRegistry, *, dry_run: bool = False
) -> TagLoggerService:
    """Costruisce il servizio dalla configurazione. `dry_run` scrive su console invece che su MariaDB."""
    logger_config = LoggerConfig.from_config(config, registry)
    if dry_run:
        store: RecordStore = ConsoleStore()
    else:
        from .mariadb_store import MariaDBStore

        store = MariaDBStore(logger_config.database)
    return TagLoggerService(source, logger_config, store)


__all__ = [
    "ConsoleStore",
    "DatabaseConfig",
    "LogMode",
    "LogPolicy",
    "LogRecord",
    "LoggerConfig",
    "MemoryStore",
    "OnChangePolicy",
    "PeriodicPolicy",
    "RecordStore",
    "StoreError",
    "TagLogRule",
    "TagLoggerService",
    "build_logger_service",
    "make_policy",
]
