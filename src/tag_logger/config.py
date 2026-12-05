"""Configurazione del logger (sezioni `logger` e `mariadb`)."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError
from scada_core.registry import TagRegistry


class LogMode(str, enum.Enum):
    PERIODIC = "periodic"
    ON_CHANGE = "on_change"


@dataclass(frozen=True)
class TagLogRule:
    tag: str
    mode: LogMode
    interval_s: float | None = None
    deadband: float = 0.0
    enabled: bool = True


@dataclass
class DatabaseConfig:
    host: str = "127.0.0.1"
    port: int = 3306
    user: str = "scada_logger"
    password: str = ""
    database: str = "scada"
    connect_timeout_s: float = 5.0
    pool_size: int = 2

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DatabaseConfig":
        return cls(
            host=str(data.get("host", "127.0.0.1")),
            port=int(data.get("port", 3306)),
            user=str(data.get("user", "scada_logger")),
            password=str(data.get("password", "")),
            database=str(data.get("database", "scada")),
            connect_timeout_s=float(data.get("connect_timeout_s", 5.0)),
            pool_size=int(data.get("pool_size", 2)),
        )


@dataclass
class LoggerConfig:
    enabled: bool = True
    flush_interval_s: float = 2.0
    batch_size: int = 500
    max_queue_size: int = 100_000
    rules: list[TagLogRule] = field(default_factory=list)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)

    @property
    def active_rules(self) -> list[TagLogRule]:
        return [rule for rule in self.rules if rule.enabled]

    @classmethod
    def from_config(cls, config: ConfigFile, registry: TagRegistry) -> "LoggerConfig":
        return cls.from_dict(config.section("logger"), registry, database=config.section("mariadb"))

    @classmethod
    def from_dict(cls, data: dict[str, Any], registry: TagRegistry, database: dict[str, Any] | None = None) -> "LoggerConfig":
        defaults = data.get("defaults") or {}
        tags_section = data.get("tags") or {}
        if not isinstance(tags_section, dict):
            raise ConfigError("logger.tags deve essere una mappa nome_tag -> regola")

        # Regole: colonne log* della tabella tag, poi logger.tags di plant.yaml (che prevale).
        table = {tag.name: _table_spec(tag) for tag in registry if tag.log.defined}
        names = list(table) + [name for name in tags_section if name not in table]
        if data.get("include_all", False):
            names += [name for name in registry.names() if name not in names]

        rules: list[TagLogRule] = []
        errors: list[str] = []
        for name in names:
            spec = {**defaults, **table.get(name, {}), **(tags_section.get(name) or {})}
            try:
                rules.append(_build_rule(name, spec, registry))
            except ConfigError as exc:
                errors.append(str(exc))
        if errors:
            raise ConfigError("configurazione logger non valida:\n  " + "\n  ".join(errors))

        result = cls(
            enabled=bool(data.get("enabled", True)),
            flush_interval_s=float(data.get("flush_interval_s", 2.0)),
            batch_size=int(data.get("batch_size", 500)),
            max_queue_size=int(data.get("max_queue_size", 100_000)),
            rules=rules,
            database=DatabaseConfig.from_dict(database or {}),
        )
        if result.flush_interval_s <= 0 or result.batch_size <= 0 or result.max_queue_size < result.batch_size:
            raise ConfigError("logger: flush_interval_s e batch_size devono essere > 0 e max_queue_size >= batch_size")
        return result


def _table_spec(tag: Any) -> dict[str, Any]:
    log = tag.log
    if log.mode == "off":
        return {"enabled": False}
    spec: dict[str, Any] = {"mode": log.mode}
    if log.interval_s is not None:
        spec["interval_s"] = log.interval_s
    if log.deadband is not None:
        spec["deadband"] = log.deadband
    return spec


def _build_rule(name: str, spec: dict[str, Any], registry: TagRegistry) -> TagLogRule:
    if name not in registry:
        raise ConfigError(f"{name}: tag non presente nella tabella tag")
    if spec.get("enabled") is False and "mode" not in spec:
        return TagLogRule(tag=name, mode=LogMode.ON_CHANGE, enabled=False)
    try:
        mode = LogMode(str(spec.get("mode", "on_change")).lower())
    except ValueError:
        raise ConfigError(f"{name}: mode deve essere 'periodic' o 'on_change'") from None

    interval = spec.get("interval_s")
    if mode is LogMode.PERIODIC:
        if interval is None or float(interval) <= 0:
            raise ConfigError(f"{name}: la modalità periodic richiede interval_s > 0")
        interval = float(interval)
    else:
        interval = None

    deadband = float(spec.get("deadband", 0) or 0)
    if deadband < 0:
        raise ConfigError(f"{name}: deadband non può essere negativa")
    if deadband and not registry.get(name).data_type.is_numeric:
        logger.warning("Logger: deadband ignorata per il tag non numerico {}", name)
        deadband = 0.0

    return TagLogRule(tag=name, mode=mode, interval_s=interval, deadband=deadband, enabled=bool(spec.get("enabled", True)))
