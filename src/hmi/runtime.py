"""Registro, sorgente e bridge dell'HMI, ricaricabili dopo la modifica di tag e connessioni."""

from __future__ import annotations

from typing import Iterable

from scada_core.config import ConfigFile
from scada_core.licensing import LicenseStatus, evaluate
from scada_core.registry import TagRegistry
from scada_core.sources import build_source, load_registry
from scada_core.tag_config import TagConfiguration

from .bridge import SourceBridge
from .tag_bus import TagBus


class HmiRuntime:
    def __init__(self, config: ConfigFile, bus: TagBus, kind_override: str | None = None) -> None:
        self.config = config
        self.bus = bus
        self.kind_override = kind_override
        self.tag_config = TagConfiguration(config)
        self.registry: TagRegistry = load_registry(config)
        self.license: LicenseStatus = evaluate(config, tags=len(self.registry))
        self.source = build_source(self.registry, config, kind_override, plc_allowed=self.license.plc_allowed)
        self.bridge = SourceBridge(self.source, bus)
        self._wanted: set[str] = set()

    @property
    def label(self) -> str:
        if not self.license.plc_allowed:
            return "SIMULAZIONE"
        return (self.kind_override or "PLC").upper()

    def _names(self, project_tags: Iterable[str]) -> set[str]:
        self._wanted |= set(project_tags)
        alarm_tags = {t.name for t in self.registry.alarm_tags()}
        return {n for n in self._wanted | alarm_tags if n in self.registry}

    def start(self, project_tags: Iterable[str]) -> None:
        self.bridge.start(self._names(project_tags))

    def subscribe(self, project_tags: Iterable[str]) -> None:
        """Tag usati dal progetto (e degli allarmi) da seguire."""
        self.bridge.ensure_subscribed(self._names(project_tags))

    def reload(self) -> TagRegistry:
        """Nuova tabella tag/connessioni: nuovo registro e nuova sorgente. ConfigError se non valide."""
        registry = load_registry(self.config)
        status = evaluate(self.config, tags=len(registry))   # rilegge anche una licenza appena attivata
        source = build_source(registry, self.config, self.kind_override, plc_allowed=status.plc_allowed)
        self.license = status
        self.registry = registry
        self.source = source
        self.bridge.replace_source(source, self._names(()))
        return registry

    def tick_license(self) -> bool:
        """Contatore della licenza a tempo; True se è appena scaduta: sorgente passata in simulazione."""
        if not self.license.tick():
            return False
        self.reload()
        return True

    def stop(self) -> None:
        self.bridge.stop()
