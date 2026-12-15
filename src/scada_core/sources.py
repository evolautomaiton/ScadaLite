"""Factory delle sorgenti dati: punto di estensione per nuovi driver.

Un nuovo driver si aggiunge con `register_source("nome", "pacchetto.modulo:Classe.from_config")`
(o passando direttamente un callable) senza modificare il core. La factory riceve
`(registry, config)` e restituisce un `TagSource`.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Callable, Union

from .config import ConfigFile
from .errors import ConfigError
from .interfaces import TagSource
from .registry import TagRegistry

if TYPE_CHECKING:
    from .connections import ConnectionSpec

SourceFactory = Callable[[TagRegistry, ConfigFile], TagSource]

_FACTORIES: dict[str, Union[str, SourceFactory]] = {
    "mock": "scada_core.mock_source:MockTagSource.from_config",
    "opcua": "plc_daemon.client:OpcUaTagSource.from_config",
}


def register_source(kind: str, factory: Union[str, SourceFactory]) -> None:
    _FACTORIES[kind] = factory


def available_sources() -> list[str]:
    return sorted(_FACTORIES)


def _resolve(target: str) -> SourceFactory:
    module_name, _, attr_path = target.partition(":")
    obj: object = importlib.import_module(module_name)
    for attr in attr_path.split("."):
        obj = getattr(obj, attr)
    return obj  # type: ignore[return-value]


def create_source(kind: str, registry: TagRegistry, config: ConfigFile) -> TagSource:
    try:
        factory = _FACTORIES[kind]
    except KeyError:
        raise ConfigError(f"sorgente {kind!r} sconosciuta; disponibili: {available_sources()}") from None
    if isinstance(factory, str):
        factory = _resolve(factory)
    return factory(registry, config)


def load_registry(config: ConfigFile) -> TagRegistry:
    return TagRegistry.from_file(config.tags_file, sheet=config.data.get("tags_sheet", 0))


# ---- connessioni multiple ---------------------------------------------------------
ConnectionFactory = Callable[[TagRegistry, ConfigFile, "ConnectionSpec"], TagSource]

_CONNECTION_FACTORIES: dict[str, Union[str, ConnectionFactory]] = {
    "mock": "scada_core.mock_source:MockTagSource.from_connection",
    "opcua": "plc_daemon.client:OpcUaTagSource.from_connection",
    "rockwell": "plc_daemon.rockwell:RockwellTagSource.from_connection",
    "omron": "plc_daemon.omron:OmronFinsTagSource.from_connection",
    "modbus_tcp": "plc_daemon.modbus:ModbusTagSource.from_connection",
    "modbus_rtu": "plc_daemon.modbus:ModbusTagSource.from_connection",
    "can": "plc_daemon.canbus:CanTagSource.from_connection",
    "canopen": "plc_daemon.canbus:CanOpenTagSource.from_connection",
    "nmea0183": "plc_daemon.nmea0183:Nmea0183TagSource.from_connection",
    "nmea2000": "plc_daemon.nmea2000:Nmea2000TagSource.from_connection",
    "derived": "scada_core.derived:DerivedTagSource.from_connection",
}


# Con la licenza DEMO (nessun dispositivo reale) questi driver usano una simulazione dedicata
# invece della sorgente simulata generica: i loro indirizzi non hanno senso per quest'ultima.
_SIMULATED_FACTORIES: dict[str, Union[str, ConnectionFactory]] = {
    "nmea0183": "plc_daemon.nmea0183:Nmea0183TagSource.simulated",
    "nmea2000": "plc_daemon.nmea2000:Nmea2000TagSource.simulated",
    # i tag calcolati non contattano dispositivi: anche in demo si calcolano sui valori simulati
    "derived": "scada_core.derived:DerivedTagSource.from_connection",
}


def register_connection_driver(driver: str, factory: Union[str, ConnectionFactory]) -> None:
    """Driver per `connections.yaml`; la factory riceve (registry della connessione, config, spec)."""
    _CONNECTION_FACTORIES[driver] = factory


def build_source(registry: TagRegistry, config: ConfigFile, kind_override: str | None = None, *,
                 plc_allowed: bool = True) -> TagSource:
    """Sorgente per tutti i tag.

    Con `kind_override` (opzione --source) un unico driver serve tutti i tag, come in passato;
    altrimenti una sorgente per ogni connessione di `connections.yaml`, riunite in una
    `MultiTagSource`. Con `plc_allowed` falso (licenza demo o limiti superati) ogni driver è
    sostituito dalla simulazione: tag e pagine funzionano, ma nessun PLC viene contattato.
    """
    from .connections import load_connections
    from .multi_source import MultiTagSource

    if kind_override:
        kind = kind_override if plc_allowed else "mock"
        derived = _derived_tag_names(registry, config)
        if not derived:
            return create_source(kind, registry, config)
        # un driver per tutti i tag, ma i tag calcolati restano calcolati
        from .derived import DerivedTagSource

        others = [t.name for t in registry if t.name not in derived]
        override: dict[str, TagSource] = {"plc": create_source(kind, registry.subset(others), config)} if others else {}
        override["calcolati"] = DerivedTagSource(registry.subset(t.name for t in registry if t.name in derived))
        multi = MultiTagSource(registry, override)
        _bind_derived(multi)
        return multi
    specs = load_connections(config)
    by_name = {spec.name: spec for spec in specs}
    groups = registry.by_connection(specs[0].name)
    unknown = {name: [t.name for t in tags] for name, tags in groups.items() if name not in by_name}
    if unknown:
        details = "; ".join(f"{name!r} (tag {', '.join(tags[:5])})" for name, tags in unknown.items())
        raise ConfigError(f"connessioni inesistenti nella tabella tag: {details}")
    children: dict[str, TagSource] = {}
    for spec in specs:
        tags = groups.get(spec.name)
        if not tags:
            continue  # connessione senza tag: non serve collegarsi
        if spec.driver not in _CONNECTION_FACTORIES:
            raise ConfigError(f"connessione {spec.name}: driver {spec.driver!r} sconosciuto")
        factory = _CONNECTION_FACTORIES[spec.driver] if plc_allowed else _SIMULATED_FACTORIES.get(spec.driver, _CONNECTION_FACTORIES["mock"])
        if isinstance(factory, str):
            factory = _resolve(factory)
        children[spec.name] = factory(registry.subset(t.name for t in tags), config, spec)
    multi = MultiTagSource(registry, children)
    _bind_derived(multi)
    return multi


def _bind_derived(multi: "TagSource") -> None:
    """Collega le sorgenti dei tag calcolati alla sorgente complessiva e controlla le formule."""
    from .derived import DerivedTagSource
    from .formulas import find_cycles

    derived = [c for c in getattr(multi, "children", {}).values() if isinstance(c, DerivedTagSource)]
    deps: dict[str, frozenset[str]] = {}
    for child in derived:
        for name in child.registry.names():
            deps[name] = child.dependencies(name)
            missing = sorted(d for d in deps[name] if d not in multi.registry)
            if missing:
                raise ConfigError(f"tag calcolato {name}: la formula usa tag inesistenti: {', '.join(missing)}")
        child.bind(multi)
    cycles = find_cycles(deps)
    if cycles:
        raise ConfigError(f"riferimento circolare tra tag calcolati: {', '.join(cycles)}")


def _derived_tag_names(registry: TagRegistry, config: ConfigFile) -> set[str]:
    """Tag delle connessioni `derived` di connections.yaml (vuoto se il file manca o non è valido)."""
    from .connections import load_connections
    from .formulas import DERIVED_DRIVER

    try:
        specs = load_connections(config)
    except ConfigError:
        return set()
    derived = {spec.name for spec in specs if spec.driver == DERIVED_DRIVER}
    default = specs[0].name if specs else ""
    return {t.name for t in registry if (t.connection or default) in derived}
