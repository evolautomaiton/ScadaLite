"""Tabella tag + connessioni come un'unica configurazione modificabile (editor dei tag dell'HMI).

Carica i due file, valida l'insieme (nomi, tipi, indirizzi secondo il driver della
connessione, soglie di allarme, regole di registrazione) e li salva insieme. La tabella tag
mantiene il proprio formato (CSV o XLSX); la versione precedente resta in `<file>.bak`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .config import ConfigFile
from .connections import ConnectionSpec, check_connections, connections_path, load_connections, save_connections
from .errors import ConfigError
from .formulas import DERIVED_DRIVER, check_derived_tags
from .models import TagDefinition
from .registry import TagRegistry, check_tag, read_tag_file, write_tag_file


@dataclass
class ValidationResult:
    errors: list[str] = field(default_factory=list)      # bloccano il salvataggio
    warnings: list[str] = field(default_factory=list)
    tag_errors: dict[str, list[str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors


class TagConfiguration:
    def __init__(self, config: ConfigFile) -> None:
        self.config = config

    @property
    def tags_path(self) -> Path:
        return self.config.tags_file

    @property
    def connections_path(self) -> Path:
        return connections_path(self.config)

    @property
    def has_connections_file(self) -> bool:
        return self.connections_path.exists()

    def load(self) -> tuple[list[TagDefinition], list[ConnectionSpec]]:
        """Tag e connessioni da modificare (connessioni con le ${VAR} non espanse)."""
        tags = read_tag_file(self.tags_path, self.config.data.get("tags_sheet", 0))
        return tags, load_connections(self.config, raw=True)

    def yaml_log_overrides(self) -> set[str]:
        """Tag con una regola in logger.tags di plant.yaml (prevale sulla tabella)."""
        section = self.config.section("logger").get("tags") or {}
        return set(section) if isinstance(section, dict) else set()

    def validate(self, tags: list[TagDefinition], connections: list[ConnectionSpec]) -> ValidationResult:
        result = ValidationResult()
        result.errors += check_connections(connections)
        drivers = {spec.name: spec.info for spec in connections}
        default = connections[0].name if connections else ""
        seen: set[str] = set()
        derived = check_derived_tags(tags, [c.name for c in connections if c.driver == DERIVED_DRIVER], default)
        for tag in tags:
            problems = check_tag(tag) + derived.get(tag.name, [])
            if not tag.name:
                problems.append("nome vuoto")
            elif tag.name in seen:
                problems.append("nome duplicato")
            seen.add(tag.name)
            connection = tag.connection or default
            if connection not in drivers:
                problems.append(f"connessione {connection!r} inesistente")
            else:
                info = drivers[connection]
                message = info.validate_address(tag.node_id) if info is not None else ""
                if message:
                    problems.append(message)
            if problems:
                result.tag_errors[tag.name or "(senza nome)"] = problems
                result.errors += [f"{tag.name or '(senza nome)'}: {p}" for p in problems]
        overridden = sorted(self.yaml_log_overrides() & {t.name for t in tags if t.log.defined})
        if overridden:
            result.warnings.append(
                f"logger.tags in plant.yaml sovrascrive la registrazione di: {', '.join(overridden)}"
            )
        return result

    def save(self, tags: list[TagDefinition], connections: list[ConnectionSpec]) -> None:
        result = self.validate(tags, connections)
        if not result.ok:
            raise ConfigError("configurazione tag non valida:\n  " + "\n  ".join(result.errors))
        save_connections(self.connections_path, connections)
        write_tag_file(tags, self.tags_path)

    def registry(self) -> TagRegistry:
        return TagRegistry.from_file(self.tags_path, sheet=self.config.data.get("tags_sheet", 0))
