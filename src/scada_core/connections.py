"""Connessioni ai PLC (una per PLC o per driver), definite in `connections.yaml`.

    connections:
      - name: plc1
        driver: opcua
        description: S7-1500 linea 1
        endpoint: ${PLC_ENDPOINT:-opc.tcp://127.0.0.1:4840}
        poll_ms: 500
      - name: caldaia
        driver: opcua
        endpoint: opc.tcp://10.0.0.21:4840

Il file è indicato da `connections_file` in plant.yaml (default: `connections.yaml` accanto a
plant.yaml) ed è scritto dall'editor dei tag dell'HMI. Le impostazioni comuni di un driver
(sicurezza, timeout, riconnessione) restano nella sua sezione di plant.yaml (es. `opcua`) e
ogni connessione può sovrascriverle. Se il file non esiste vale la configurazione storica:
una sola connessione `plc` con il driver `source` e la sezione `opcua`.

Ogni tag indica la sua connessione nella colonna `connection` (vuota = la prima).
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from .config import ConfigFile, expand_env, load_structured_file, replace_file
from .errors import ConfigError

LEGACY_NAME = "plc"
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class DriverField:
    """Impostazione di una connessione mostrata dall'editor."""

    key: str
    label: str
    kind: str = "str"          # str | int | float | password | choice
    default: Any = None
    help: str = ""
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class DriverInfo:
    name: str
    label: str
    address_help: str
    fields: tuple[DriverField, ...]
    address_validator: str = ""   # "modulo:funzione" (str) -> messaggio d'errore o ""
    example_address: str = ""
    probe: str = ""               # "modulo:funzione" (config, ConnectionSpec) -> descrizione; solleva se fallisce

    def probe_connection(self, config: ConfigFile, spec: "ConnectionSpec") -> str:
        """Prova di connessione con le impostazioni (anche non salvate) di `spec`."""
        if not self.probe:
            raise ConfigError(f"il driver {self.name} non prevede la prova di connessione")
        module, _, attr = self.probe.partition(":")
        expanded = ConnectionSpec(spec.name, spec.driver, spec.description, expand_env(dict(spec.settings)))
        return getattr(importlib.import_module(module), attr)(config, expanded)

    def validate_address(self, address: str) -> str:
        if not address.strip():
            return "indirizzo vuoto"
        if not self.address_validator:
            return ""
        module, _, attr = self.address_validator.partition(":")
        func: Callable[[str], str] = getattr(importlib.import_module(module), attr)
        return func(address)


DRIVERS: dict[str, DriverInfo] = {
    "opcua": DriverInfo(
        "opcua",
        "OPC UA (S7-1500 e altri server OPC UA)",
        "NodeId OPC UA, es. ns=3;s=\"DB_HMI\".\"Motor_Start\" (S7-1500: ns=3;s=\"<DB>\".\"<variabile>\")",
        (
            DriverField("endpoint", "Endpoint", "str", None, "opc.tcp://indirizzo:porta (vuoto = quello della sezione opcua)"),
            DriverField("poll_ms", "Polling [ms]", "int", 500, "intervallo di aggiornamento dei tag (publishing interval)"),
            DriverField("username", "Utente", "str", None, "vuoto = anonimo"),
            DriverField("password", "Password", "password", None, "consigliato: ${VARIABILE} d'ambiente"),
            DriverField("timeout_s", "Timeout [s]", "float", 4.0),
            DriverField("security_policy", "Sicurezza", "choice", None,
                        "vuoto = quella della sezione opcua di plant.yaml",
                        ("", "None", "Basic256Sha256", "Aes128Sha256RsaOaep", "Aes256Sha256RsaPss")),
        ),
        "plc_daemon.client:validate_node_id",
        'ns=3;s="DB_HMI"."Variabile"',
        "plc_daemon.client:probe_connection",
    ),
    "mock": DriverInfo(
        "mock",
        "Simulato (senza PLC)",
        "qualunque testo: i valori sono generati dalla simulazione (sezione mock di plant.yaml)",
        (DriverField("poll_ms", "Aggiornamento [ms]", "int", 250),),
        example_address="sim",
    ),
}


def register_driver(info: DriverInfo) -> None:
    DRIVERS[info.name] = info


@dataclass
class ConnectionSpec:
    name: str
    driver: str = "opcua"
    description: str = ""
    settings: dict[str, Any] = field(default_factory=dict)

    @property
    def info(self) -> DriverInfo | None:
        return DRIVERS.get(self.driver)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "driver": self.driver}
        if self.description:
            data["description"] = self.description
        data.update({k: v for k, v in self.settings.items() if v not in (None, "")})
        return data

    @classmethod
    def from_dict(cls, data: Any, where: str) -> "ConnectionSpec":
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: ogni connessione deve essere una mappa")
        rest = dict(data)
        name = str(rest.pop("name", "") or "").strip()
        driver = str(rest.pop("driver", "opcua") or "opcua").strip().lower()
        description = str(rest.pop("description", "") or "")
        return cls(name, driver, description, rest)


def check_connections(specs: list[ConnectionSpec]) -> list[str]:
    problems = []
    seen: set[str] = set()
    if not specs:
        problems.append("serve almeno una connessione")
    for spec in specs:
        if not spec.name or not _NAME_RE.match(spec.name):
            problems.append(f"nome connessione {spec.name!r} non valido (lettere, cifre, _ . -)")
        elif spec.name in seen:
            problems.append(f"connessione duplicata {spec.name!r}")
        seen.add(spec.name)
        if spec.driver not in DRIVERS:
            problems.append(f"{spec.name}: driver {spec.driver!r} sconosciuto (disponibili: {', '.join(DRIVERS)})")
        elif spec.driver == "opcua":
            endpoint = str(spec.settings.get("endpoint") or "")  # vuoto = quello della sezione opcua
            if endpoint and not endpoint.startswith(("opc.tcp://", "${")):
                problems.append(f"{spec.name}: endpoint {endpoint!r} non valido (atteso opc.tcp://host:porta)")
        poll = spec.settings.get("poll_ms")
        if poll not in (None, ""):
            try:
                if int(poll) < 10:
                    raise ValueError
            except (TypeError, ValueError):
                problems.append(f"{spec.name}: poll_ms deve essere un intero >= 10")
    return problems


def connections_path(config: ConfigFile) -> Path:
    path = config.resolve(config.data.get("connections_file") or "connections.yaml")
    assert path is not None
    return path


def load_connections(config: ConfigFile, *, raw: bool = False) -> list[ConnectionSpec]:
    """Connessioni configurate. `raw=True` lascia le `${VAR}` non espanse (per l'editor)."""
    path = connections_path(config)
    if not path.exists():
        return [ConnectionSpec(LEGACY_NAME, str(config.data.get("source", "opcua")), "connessione della sezione opcua")]
    data = load_structured_file(path)
    if not raw:
        data = expand_env(data)
    items = data.get("connections") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ConfigError(f"{path}: atteso 'connections:' con un elenco di connessioni")
    specs = [ConnectionSpec.from_dict(item, f"{path}: connessione #{i + 1}") for i, item in enumerate(items)]
    problems = check_connections(specs)
    if problems:
        raise ConfigError(f"{path}: " + "; ".join(problems))
    return specs


HEADER = """\
# Connessioni ai PLC. Scritto dall'HMI (Modifica > Tag e connessioni), modificabile anche a mano.
# Le impostazioni comuni di ogni driver (sicurezza, riconnessione...) sono in plant.yaml.
# Le password si possono indicare come ${VARIABILE} d'ambiente, così non restano in chiaro.
"""


def save_connections(path: Path, specs: list[ConnectionSpec]) -> Path:
    problems = check_connections(specs)
    if problems:
        raise ConfigError("; ".join(problems))
    text = HEADER + yaml.safe_dump({"connections": [s.to_dict() for s in specs]}, sort_keys=False, allow_unicode=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    replace_file(tmp, path)
    return path


def driver_settings(config: ConfigFile, spec: ConnectionSpec) -> dict[str, Any]:
    """Impostazioni effettive: sezione del driver in plant.yaml + quelle della connessione."""
    merged = dict(config.section(spec.driver)) if isinstance(config.data.get(spec.driver), dict) else {}
    for key, value in spec.settings.items():
        if value in (None, ""):
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return merged
