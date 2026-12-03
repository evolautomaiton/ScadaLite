"""Factory delle sorgenti dati: punto di estensione per nuovi driver.

Un nuovo driver si aggiunge con `register_source("nome", "pacchetto.modulo:Classe.from_config")`
(o passando direttamente un callable) senza modificare il core. La factory riceve
`(registry, config)` e restituisce un `TagSource`.
"""

from __future__ import annotations

import importlib
from typing import Callable, Union

from .config import ConfigFile
from .errors import ConfigError
from .interfaces import TagSource
from .registry import TagRegistry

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
