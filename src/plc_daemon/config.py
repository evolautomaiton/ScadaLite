"""Configurazione della connessione OPC UA (sezione `opcua` del file di configurazione)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError

from .backoff import ExponentialBackoff

SECURITY_POLICIES = ("None", "Basic256Sha256", "Aes128Sha256RsaOaep", "Aes256Sha256RsaPss")
SECURITY_MODES = ("None", "Sign", "SignAndEncrypt")
TIMESTAMP_MODES = ("pc", "plc")


@dataclass
class SecurityConfig:
    policy: str = "None"
    mode: str = "SignAndEncrypt"
    certificate: Path | None = None
    private_key: Path | None = None
    private_key_password: str | None = None
    server_certificate: Path | None = None

    @property
    def enabled(self) -> bool:
        return self.policy != "None"


@dataclass
class OpcUaConfig:
    endpoint: str
    username: str | None = None
    password: str | None = None
    application_uri: str = "urn:scada-lite:client"
    timeout_s: float = 4.0
    watchdog_interval_s: float = 2.0
    session_timeout_s: float = 600.0
    publishing_interval_ms: float = 500.0
    sampling_interval_ms: float = 250.0
    security: SecurityConfig = field(default_factory=SecurityConfig)
    reconnect: dict[str, float] = field(default_factory=dict)
    # ora dei campioni: "pc" = ora di ricezione su questo PC (predefinita: trend e storico non
    # dipendono dall'orologio del PLC); "plc" = SourceTimestamp del PLC, solo con orologio sincronizzato
    timestamps: str = "pc"

    def make_backoff(self) -> ExponentialBackoff:
        return ExponentialBackoff(
            initial_s=float(self.reconnect.get("initial_s", 1.0)),
            max_s=float(self.reconnect.get("max_s", 60.0)),
            factor=float(self.reconnect.get("factor", 2.0)),
            jitter=float(self.reconnect.get("jitter", 0.1)),
        )

    @classmethod
    def from_config(cls, config: ConfigFile) -> "OpcUaConfig":
        return cls.from_dict(config.section("opcua"), config)

    @classmethod
    def from_dict(cls, data: dict[str, Any], config: ConfigFile | None = None) -> "OpcUaConfig":
        config = config or ConfigFile()
        endpoint = data.get("endpoint")
        if not endpoint or not str(endpoint).startswith("opc.tcp://"):
            raise ConfigError("opcua.endpoint mancante o non valido (atteso opc.tcp://host:porta)")

        sec = dict(data.get("security") or {})
        if data.get("security_policy"):  # scorciatoia dell'editor delle connessioni
            sec["policy"] = data["security_policy"]
        poll_ms = data.get("poll_ms")  # scorciatoia: intervallo di aggiornamento della connessione
        if poll_ms not in (None, ""):
            data = {**data, "publishing_interval_ms": float(poll_ms), "sampling_interval_ms": float(poll_ms) / 2}
        security = SecurityConfig(
            policy=str(sec.get("policy", "None")),
            mode=str(sec.get("mode", "SignAndEncrypt")),
            certificate=config.resolve(sec.get("certificate")),
            private_key=config.resolve(sec.get("private_key")),
            private_key_password=sec.get("private_key_password") or None,
            server_certificate=config.resolve(sec.get("server_certificate")),
        )
        if security.policy not in SECURITY_POLICIES:
            raise ConfigError(f"opcua.security.policy {security.policy!r} non valida; ammesse {SECURITY_POLICIES}")
        if security.mode not in SECURITY_MODES:
            raise ConfigError(f"opcua.security.mode {security.mode!r} non valida; ammesse {SECURITY_MODES}")
        if security.enabled and (security.certificate is None or security.private_key is None):
            raise ConfigError("opcua.security: con una policy di sicurezza servono certificate e private_key")

        reconnect = data.get("reconnect") or {}
        timestamps = str(data.get("timestamps") or "pc").strip().lower()
        if timestamps not in TIMESTAMP_MODES:
            raise ConfigError(f"opcua.timestamps {timestamps!r} non valido; ammessi {TIMESTAMP_MODES}")
        result = cls(
            endpoint=str(endpoint),
            username=data.get("username") or None,
            password=data.get("password") or None,
            application_uri=str(data.get("application_uri", "urn:scada-lite:client")),
            timeout_s=float(data.get("timeout_s", 4.0)),
            watchdog_interval_s=float(data.get("watchdog_interval_s", 2.0)),
            session_timeout_s=float(data.get("session_timeout_s", 600.0)),
            publishing_interval_ms=float(data.get("publishing_interval_ms", 500)),
            sampling_interval_ms=float(data.get("sampling_interval_ms", 250)),
            security=security,
            reconnect={k: float(v) for k, v in reconnect.items()},
            timestamps=timestamps,
        )
        try:
            result.make_backoff()
        except ValueError as exc:
            raise ConfigError(f"opcua.reconnect: {exc}") from exc
        return result
