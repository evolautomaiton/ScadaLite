"""Cartella dei log: lettura e modifica in plant.yaml, controllo del disco di destinazione.

I log vanno preferibilmente su un disco diverso da quello di sistema: scritture continue e un
disco pieno non devono fermare Windows (o Linux). Qui niente Qt: lo usano anche gli script
di avvio (`python -m scada_core.log_paths -c config/plant.yaml` stampa la cartella).

La cartella è quella di `logging.file` (es. ``D:/SCADA-log/{component}.log``); le stesse
impostazioni spostano anche il registro dell'accesso remoto (`remote.audit_file`) e i log
della console scritti da scada.sh / scada.bat.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .config import ConfigFile

DEFAULT_FILE = "../logs/{component}.log"
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
TAIL_BYTES = 2 * 1024 * 1024     # di un file di log si mostrano gli ultimi 2 MB
LEVEL_ORDER = {"TRACE": 0, "DEBUG": 1, "INFO": 2, "SUCCESS": 2, "WARNING": 3, "ERROR": 4, "CRITICAL": 5}
_LEVEL_RE = re.compile(r"\|\s*(TRACE|DEBUG|INFO|SUCCESS|WARNING|ERROR|CRITICAL)\s*\|")


# ---- file di log ------------------------------------------------------------------------------
def list_log_files(directory: Path) -> list[Path]:
    """File di log della cartella (anche quelli ruotati), dal più recente."""
    try:
        files = [p for p in directory.iterdir() if p.is_file() and ".log" in p.name and not p.name.startswith(".")]
    except OSError:
        return []
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def read_tail(path: Path, max_bytes: int = TAIL_BYTES) -> tuple[str, bool]:
    """Ultimi `max_bytes` del file; True se il file è stato troncato."""
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - max_bytes))
        data = handle.read()
    truncated = size > max_bytes
    if truncated:   # dalla prima riga completa
        data = data[data.find(b"\n") + 1:]
    return data.decode("utf-8", errors="replace"), truncated


def filter_lines(lines: Iterable[str], min_level: str = "", text: str = "") -> list[str]:
    """Righe con livello almeno `min_level` e che contengono `text` (senza maiuscole).
    Le righe senza livello (traceback, continuazioni) seguono quella che le precede."""
    threshold = LEVEL_ORDER.get(min_level.upper(), 0) if min_level else 0
    needle = text.lower()
    result, current = [], 0
    for line in lines:
        match = _LEVEL_RE.search(line)
        if match:
            current = LEVEL_ORDER[match.group(1)]
        if current >= threshold and (not needle or needle in line.lower()):
            result.append(line)
    return result


# ---- lettura ------------------------------------------------------------------------------
def log_dir(config: ConfigFile) -> Path:
    """Cartella dei log configurata (`logging.file`), oppure `logs` accanto a config."""
    option = config.section("logging").get("file") or DEFAULT_FILE
    path = Path(str(option).replace("{component}", "x")).expanduser()
    if not path.is_absolute():
        path = config.base_dir / path
    return Path(os.path.normpath(path.parent))


@dataclass
class LogSettings:
    directory: str                 # come scritto in plant.yaml (relativo a config o assoluto)
    level: str = "INFO"
    rotation_mb: int = 10
    retention_days: int = 30
    move_audit: bool = True        # anche il registro dell'accesso remoto nella stessa cartella

    @classmethod
    def from_config(cls, config: ConfigFile) -> "LogSettings":
        section = config.section("logging")
        option = str(section.get("file") or DEFAULT_FILE)
        directory = option.replace("\\", "/").rsplit("/", 1)[0] if "/" in option.replace("\\", "/") else "."
        audit = str(config.section("remote").get("audit_file") or "")
        return cls(
            directory=directory,
            level=str(section.get("level", "INFO")).upper(),
            rotation_mb=_number(section.get("rotation"), 10),
            retention_days=_number(section.get("retention"), 30),
            move_audit=not audit or Path(audit.replace("\\", "/")).parent == Path(directory),
        )

    def resolved(self, config: ConfigFile) -> Path:
        path = Path(self.directory).expanduser()
        return Path(os.path.normpath(path if path.is_absolute() else config.base_dir / path))


def _number(value: Any, default: int) -> int:
    match = re.match(r"\s*(\d+)", str(value or ""))
    return int(match.group(1)) if match else default


# ---- controllo del disco ------------------------------------------------------------------
@dataclass
class DiskInfo:
    path: Path
    exists: bool
    free_bytes: int | None
    total_bytes: int | None
    system_disk: bool | None       # None = non determinabile
    system_label: str

    @property
    def free_text(self) -> str:
        if self.free_bytes is None or self.total_bytes is None:
            return "spazio libero sconosciuto"
        return f"{self.free_bytes / 1e9:.1f} GB liberi su {self.total_bytes / 1e9:.1f} GB"


def system_root() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("SystemDrive", "C:") + "\\")
    return Path("/")


def _existing_ancestor(path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return None


def disk_info(path: Path) -> DiskInfo:
    """Disco che ospita `path` (o la sua prima cartella esistente): spazio e se è quello di sistema."""
    path = Path(os.path.normpath(path))
    anchor = _existing_ancestor(path)
    root = system_root()
    label = str(root).rstrip("\\") if sys.platform == "win32" else "/"
    if anchor is None:
        return DiskInfo(path, False, None, None, None, label)
    try:
        usage = shutil.disk_usage(anchor)
        free, total = usage.free, usage.total
    except OSError:
        free = total = None
    try:
        same = os.stat(anchor).st_dev == os.stat(root).st_dev
    except OSError:
        same = None
    if sys.platform == "win32" and path.drive:
        same = path.drive.rstrip(":").upper() == label.rstrip(":").upper() if same is None else same
    return DiskInfo(path, path.exists(), free, total, same, label)


def check_writable(path: Path) -> str:
    """Crea la cartella se manca e prova a scriverci; restituisce l'errore ("" se va bene)."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path, prefix=".prova-", delete=True) as handle:
            handle.write(b"ok")
    except OSError as exc:
        return f"impossibile scrivere in {path}: {exc.strerror or exc}"
    return ""


# ---- scrittura in plant.yaml --------------------------------------------------------------
def _section_header(name: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(name)}:[ \t]*(#.*)?$", re.M)


_VALUE = re.compile(r"""^(?P<value>'(?:[^']|'')*'|"(?:[^"\\]|\\.)*"|[^#\n]*?)(?P<rest>[ \t]+#.*)?[ \t]*$""")


def yaml_scalar(value: Any) -> str:
    """Valore YAML su una riga: stringhe tra apici singoli se servono (percorsi Windows)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if re.fullmatch(r"[A-Za-z0-9_./-][A-Za-z0-9_./{} -]*", text) and not text.endswith(" "):
        return text
    return "'" + text.replace("'", "''") + "'"


def set_section_value(text: str, section: str, key: str, value: Any) -> str:
    """Imposta `section.key` (primo livello della sezione) cambiando solo quella riga: commenti e
    ordine restano. Aggiunge la chiave o la sezione se mancano."""
    scalar = yaml_scalar(value)
    match = _section_header(section).search(text)
    if match is None:
        return text.rstrip("\n") + f"\n\n{section}:\n  {key}: {scalar}\n"
    start = match.end()
    end = re.search(r"^\S", text[start + 1:], re.M)
    block_end = start + 1 + end.start() if end else len(text)
    block = text[start:block_end]
    indent_match = re.search(r"^([ \t]+)[^\s#]", block, re.M)
    indent = indent_match.group(1) if indent_match else "  "
    line = re.compile(rf"^({re.escape(indent)}{re.escape(key)}:[ \t]*)([^\n]*)$", re.M)
    found = line.search(block)
    if found:
        old = _VALUE.match(found.group(2))
        comment = old.group("rest") if old and old.group("rest") else ""
        block = block[:found.start()] + found.group(1) + scalar + comment + block[found.end():]
    else:
        block = f"\n{indent}{key}: {scalar}" + block
    return text[:start] + block + text[block_end:]


def write_settings(path: Path, settings: LogSettings) -> None:
    """Scrive le impostazioni in plant.yaml (copia .bak della versione precedente)."""
    path = Path(path)
    original = path.read_text(encoding="utf-8")
    directory = settings.directory.replace("\\", "/").rstrip("/") or "."
    text = set_section_value(original, "logging", "file", f"{directory}/{{component}}.log")
    text = set_section_value(text, "logging", "level", settings.level.upper())
    text = set_section_value(text, "logging", "rotation", f"{int(settings.rotation_mb)} MB")
    text = set_section_value(text, "logging", "retention", f"{int(settings.retention_days)} days")
    if settings.move_audit:
        text = set_section_value(text, "remote", "audit_file", f"{directory}/remote_audit.log")
    if text == original:
        return
    shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ---- riga di comando (scada.sh, scada.bat) ------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stampa (e crea) la cartella dei log configurata")
    parser.add_argument("-c", "--config", default="config/plant.yaml")
    args = parser.parse_args(argv)
    try:
        directory = log_dir(ConfigFile.load(args.config))
        directory.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001 - lo script ripiega sulla cartella logs
        print(f"cartella dei log non disponibile: {exc}", file=sys.stderr)
        return 1
    print(directory)
    return 0


if __name__ == "__main__":
    sys.exit(main())
