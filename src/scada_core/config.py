"""Caricamento dei file di configurazione YAML/JSON.

Supporta l'espansione di variabili d'ambiente `${NOME}` e `${NOME:-default}`, così le
credenziali (PLC, database) non devono stare in chiaro nel file. I percorsi relativi sono
risolti rispetto alla cartella del file di configurazione.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError

REPLACE_RETRIES = 10
REPLACE_RETRY_S = 0.2


def replace_file(tmp: Path, target: Path) -> None:
    """Sostituisce `target` con `tmp` (scrittura atomica). Su Windows la sostituzione fallisce
    finché un altro processo tiene il file aperto (antivirus, il daemon che rilegge, Excel):
    si riprova per un paio di secondi, poi si segnala con un messaggio comprensibile."""
    for attempt in range(REPLACE_RETRIES):
        try:
            tmp.replace(target)
            return
        except PermissionError as exc:
            if attempt == REPLACE_RETRIES - 1:
                tmp.unlink(missing_ok=True)
                raise PermissionError(f"impossibile salvare {target}: file in uso da un altro programma (es. aperto in Excel)") from exc
            time.sleep(REPLACE_RETRY_S)


_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def expand_env(value: Any) -> Any:
    """Espande ricorsivamente `${VAR}` / `${VAR:-default}` nelle stringhe."""
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            if name in os.environ:
                return os.environ[name]
            if default is not None:
                return default
            raise ConfigError(f"variabile d'ambiente {name} non definita e senza default")

        return _ENV_PATTERN.sub(replace, value)
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    return value


def load_structured_file(path: str | Path) -> Any:
    """Legge un file YAML o JSON (in base all'estensione), senza espansione."""
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"file non trovato: {path}")
    text = path.read_text(encoding="utf-8")
    try:
        if path.suffix.lower() == ".json":
            return json.loads(text)
        return yaml.safe_load(text) or {}
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path}: sintassi non valida: {exc}") from exc


@dataclass
class ConfigFile:
    """Configurazione caricata. Ogni sottosistema legge la propria sezione."""

    data: dict[str, Any] = field(default_factory=dict)
    base_dir: Path = field(default_factory=Path.cwd)
    path: Path | None = None

    @classmethod
    def load(cls, path: str | Path) -> "ConfigFile":
        path = Path(path).resolve()
        data = load_structured_file(path)
        if not isinstance(data, dict):
            raise ConfigError(f"{path}: la radice deve essere una mappa chiave/valore")
        return cls(data=expand_env(data), base_dir=path.parent, path=path)

    def section(self, key: str) -> dict[str, Any]:
        value = self.data.get(key) or {}
        if not isinstance(value, dict):
            raise ConfigError(f"la sezione {key!r} deve essere una mappa")
        return value

    def resolve(self, value: str | Path | None) -> Path | None:
        """Percorso assoluto; i relativi partono dalla cartella del file di configurazione."""
        if value in (None, ""):
            return None
        candidate = Path(value).expanduser()
        return candidate if candidate.is_absolute() else (self.base_dir / candidate).resolve()

    @property
    def tags_file(self) -> Path:
        path = self.resolve(self.data.get("tags_file"))
        if path is None:
            raise ConfigError("chiave 'tags_file' mancante nella configurazione")
        return path
