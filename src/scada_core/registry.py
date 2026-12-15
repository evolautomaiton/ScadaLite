"""Registro dei tag, caricato da (e salvato in) una tabella CSV o XLSX.

Colonne obbligatorie: `name, node_id` (o `address`), `data_type`. Facoltative:

| colonna          | significato                                                          |
|------------------|----------------------------------------------------------------------|
| connection       | connessione/PLC del tag (vuota = la prima definita)                  |
| write_formula    | tag calcolati: formula di scrittura «Destinazione = f(value)»        |
| writable         | true/false (default false)                                           |
| description      | descrizione                                                          |
| unit             | unità di misura                                                      |
| poll_ms          | tempo di aggiornamento in ms (vuoto = quello della connessione)      |
| log              | registrazione: off, on_change, periodic (vuoto = config. del logger) |
| log_interval_s   | intervallo di registrazione per `periodic`                           |
| log_deadband     | variazione minima per `on_change` (numerici)                         |
| alarm_on         | Bool: valore che attiva l'allarme (true/false)                       |
| alarm_low/high   | numerici: soglie di allarme di minimo/massimo                        |
| alarm_deadband   | isteresi di rientro delle soglie                                     |
| alarm_text       | testo dell'allarme (vuoto = descrizione)                             |

Ogni altra colonna è conservata in `TagDefinition.extra` (e riscritta al salvataggio), così la
tabella si può estendere (area impianto, note...) senza toccare questo modulo.
"""

from __future__ import annotations

import csv
import math
import shutil
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

import pandas as pd

from .config import replace_file
from .errors import ConfigError, TagValueError, UnknownTagError
from .models import LOG_MODES, AlarmSpec, DataType, LogSpec, TagDefinition, parse_bool

REQUIRED_COLUMNS = ("name", "node_id", "data_type")
TAG_COLUMNS = (
    "name",
    "connection",
    "node_id",
    "data_type",
    "writable",
    "write_formula",
    "description",
    "unit",
    "poll_ms",
    "log",
    "log_interval_s",
    "log_deadband",
    "alarm_on",
    "alarm_low",
    "alarm_high",
    "alarm_deadband",
    "alarm_text",
)
# colonne interpretate (le altre finiscono in `extra`); `unit` resta in extra per compatibilità
_PARSED = set(TAG_COLUMNS) - {"unit"}
_ALIASES = {"address": "node_id", "indirizzo": "node_id", "type": "data_type"}
MIN_POLL_MS = 10


class TagRegistry:
    def __init__(self, tags: Iterable[TagDefinition] = ()) -> None:
        self._tags: dict[str, TagDefinition] = {}
        for tag in tags:
            if tag.name in self._tags:
                raise ConfigError(f"tag duplicato: {tag.name}")
            self._tags[tag.name] = tag

    # ---- accesso ----------------------------------------------------------
    def get(self, name: str) -> TagDefinition:
        try:
            return self._tags[name]
        except KeyError:
            raise UnknownTagError(name) from None

    def __contains__(self, name: object) -> bool:
        return name in self._tags

    def __iter__(self) -> Iterator[TagDefinition]:
        return iter(self._tags.values())

    def __len__(self) -> int:
        return len(self._tags)

    def names(self) -> list[str]:
        return list(self._tags)

    def subset(self, names: Iterable[str]) -> "TagRegistry":
        return TagRegistry(self._tags[n] for n in names)

    def by_connection(self, default: str) -> dict[str, list[TagDefinition]]:
        """Tag raggruppati per connessione; quelli senza connessione vanno su `default`."""
        groups: dict[str, list[TagDefinition]] = {}
        for tag in self:
            groups.setdefault(tag.connection or default, []).append(tag)
        return groups

    def alarm_tags(self) -> list[TagDefinition]:
        return [tag for tag in self if tag.alarm.enabled]

    # ---- caricamento ------------------------------------------------------
    @classmethod
    def from_file(cls, path: str | Path, sheet: str | int = 0) -> "TagRegistry":
        return cls(read_tag_file(path, sheet))

    @classmethod
    def from_dataframe(cls, frame: pd.DataFrame, source: str = "<dataframe>") -> "TagRegistry":
        return cls(tags_from_dataframe(frame, source))

    # ---- salvataggio ------------------------------------------------------
    def save(self, path: str | Path, *, backup: bool = True) -> Path:
        return write_tag_file(list(self), path, backup=backup)


# ---- lettura ------------------------------------------------------------------------
def read_tag_file(path: str | Path, sheet: str | int = 0) -> list[TagDefinition]:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"tabella tag non trovata: {path}")
    suffix = path.suffix.lower()
    try:
        if suffix == ".csv":
            frame = pd.read_csv(
                path,
                sep=_detect_delimiter(path),
                dtype=str,
                keep_default_na=False,
                encoding="utf-8-sig",
                skipinitialspace=True,
            )
        elif suffix in (".xlsx", ".xlsm"):
            frame = pd.read_excel(path, sheet_name=sheet, dtype=str, keep_default_na=False, engine="openpyxl")
        else:
            raise ConfigError(f"formato tabella tag non supportato: {suffix} (usa .csv o .xlsx)")
    except ConfigError:
        raise
    except Exception as exc:
        raise ConfigError(f"impossibile leggere {path}: {exc}") from exc
    return tags_from_dataframe(frame, source=str(path))


def tags_from_dataframe(frame: pd.DataFrame, source: str = "<dataframe>") -> list[TagDefinition]:
    frame = frame.rename(columns=lambda c: _ALIASES.get(str(c).strip().lower(), str(c).strip().lower()))
    missing = [c for c in REQUIRED_COLUMNS if c not in frame.columns]
    if missing:
        raise ConfigError(f"{source}: colonne mancanti {missing} (presenti: {list(frame.columns)})")
    errors: list[str] = []
    tags: list[TagDefinition] = []
    seen: set[str] = set()
    for index, row in frame.iterrows():
        line = int(index) + 2  # +1 intestazione, +1 numerazione da 1 come in Excel
        cells = {str(c): _clean(row.get(c, "")) for c in frame.columns}
        if not cells.get("name") and not cells.get("node_id"):
            continue  # riga vuota
        try:
            tag = tag_from_row(cells)
            if tag.name in seen:
                raise ConfigError(f"nome duplicato {tag.name!r}")
        except ConfigError as exc:
            errors.append(f"riga {line}: {exc}")
            continue
        seen.add(tag.name)
        tags.append(tag)
    if errors:
        raise ConfigError(f"{source}: tabella tag non valida:\n  " + "\n  ".join(errors))
    return tags


def tag_from_row(cells: Mapping[str, Any]) -> TagDefinition:
    """Tag da una riga della tabella (valori testuali). Solleva ConfigError con tutti i problemi."""
    cells = {_ALIASES.get(str(k).strip().lower(), str(k).strip().lower()): v for k, v in cells.items()}
    get = lambda key: _clean(cells.get(key, ""))  # noqa: E731
    name, node_id = get("name"), get("node_id")
    if not name:
        raise ConfigError("nome vuoto")
    if not node_id:
        raise ConfigError(f"{name}: indirizzo (node_id) vuoto")
    try:
        data_type = DataType.parse(get("data_type"))
        writable = parse_bool(get("writable")) if get("writable") else False
        alarm_on = parse_bool(get("alarm_on")) if get("alarm_on") else None
    except TagValueError as exc:
        raise ConfigError(f"{name}: {exc}") from None
    problems: list[str] = []

    def number(key: str, integer: bool = False) -> Any:
        text = get(key).replace(",", ".")
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            problems.append(f"{key} {get(key)!r} non è un numero")
            return None
        if not math.isfinite(value):
            problems.append(f"{key} non finito")
            return None
        if integer:
            if not value.is_integer():
                problems.append(f"{key} deve essere un intero")
                return None
            return int(value)
        return value

    tag = TagDefinition(
        name=name,
        node_id=node_id,
        data_type=data_type,
        writable=writable,
        description=get("description"),
        extra={k: get(k) for k in cells if k not in _PARSED and get(k)},
        connection=get("connection"),
        poll_ms=number("poll_ms", integer=True),
        log=LogSpec(get("log").lower(), number("log_interval_s"), number("log_deadband")),
        alarm=AlarmSpec(
            on=alarm_on,
            low=number("alarm_low"),
            high=number("alarm_high"),
            deadband=number("alarm_deadband") or 0.0,
            text=get("alarm_text"),
        ),
        write_formula=get("write_formula"),
    )
    problems += check_tag(tag)
    if problems:
        raise ConfigError(f"{name}: " + "; ".join(problems))
    return tag


def check_tag(tag: TagDefinition) -> list[str]:
    """Problemi di coerenza di un tag (oltre al formato delle singole celle)."""
    problems = []
    if any(ch.isspace() for ch in tag.name):
        problems.append("il nome non può contenere spazi")
    if tag.poll_ms is not None and tag.poll_ms < MIN_POLL_MS:
        problems.append(f"poll_ms deve essere almeno {MIN_POLL_MS}")
    log = tag.log
    if log.mode and log.mode not in LOG_MODES:
        problems.append(f"log {log.mode!r} non valido (ammessi: {', '.join(LOG_MODES)})")
    if log.mode == "periodic" and not (log.interval_s and log.interval_s > 0):
        problems.append("la registrazione periodic richiede log_interval_s > 0")
    if log.deadband is not None and log.deadband < 0:
        problems.append("log_deadband non può essere negativa")
    alarm = tag.alarm
    if alarm.on is not None and not tag.data_type.is_bool:
        problems.append("alarm_on vale solo per i tag Bool (per i numerici usare alarm_low/alarm_high)")
    if (alarm.low is not None or alarm.high is not None) and not tag.data_type.is_numeric:
        problems.append("le soglie alarm_low/alarm_high valgono solo per i tag numerici")
    if alarm.low is not None and alarm.high is not None and alarm.low >= alarm.high:
        problems.append("alarm_low deve essere minore di alarm_high")
    if alarm.deadband < 0:
        problems.append("alarm_deadband non può essere negativa")
    return problems


# ---- scrittura ----------------------------------------------------------------------
def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def tag_to_row(tag: TagDefinition) -> dict[str, str]:
    row = {
        "name": tag.name,
        "connection": tag.connection,
        "node_id": tag.node_id,
        "data_type": tag.data_type.siemens_name,
        "writable": _fmt(tag.writable),
        "write_formula": tag.write_formula,
        "description": tag.description,
        "unit": tag.unit,
        "poll_ms": _fmt(tag.poll_ms),
        "log": tag.log.mode,
        "log_interval_s": _fmt(tag.log.interval_s),
        "log_deadband": _fmt(tag.log.deadband),
        "alarm_on": _fmt(tag.alarm.on),
        "alarm_low": _fmt(tag.alarm.low),
        "alarm_high": _fmt(tag.alarm.high),
        "alarm_deadband": _fmt(tag.alarm.deadband or None),
        "alarm_text": tag.alarm.text,
    }
    row.update({k: str(v) for k, v in tag.extra.items() if k != "unit"})
    return row


def tags_to_rows(tags: Iterable[TagDefinition]) -> tuple[list[str], list[dict[str, str]]]:
    """Colonne e righe; le colonne facoltative sempre vuote non vengono scritte."""
    rows = [tag_to_row(t) for t in tags]
    columns = [c for c in TAG_COLUMNS if c in REQUIRED_COLUMNS or c == "writable" or any(r.get(c) for r in rows)]
    for row in rows:
        columns += [k for k in row if k not in columns]
    return columns, rows


def write_tag_file(tags: Iterable[TagDefinition], path: str | Path, *, backup: bool = True) -> Path:
    """Salva la tabella in CSV (UTF-8, separatore `,`) o XLSX, in base all'estensione.

    Con `backup` la versione precedente resta in `<file>.bak`. La scrittura è atomica.
    """
    path = Path(path)
    columns, rows = tags_to_rows(tags)
    tmp = path.with_name(path.name + ".tmp")
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with tmp.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, restval="")
            writer.writeheader()
            writer.writerows(rows)
    elif suffix in (".xlsx", ".xlsm"):
        frame = pd.DataFrame(rows, columns=columns).fillna("")
        with pd.ExcelWriter(tmp, engine="openpyxl") as writer:
            frame.to_excel(writer, index=False, sheet_name="tags")
            sheet = writer.sheets["tags"]
            for index, column in enumerate(columns):
                width = max([len(column)] + [len(r.get(column, "")) for r in rows])
                sheet.column_dimensions[sheet.cell(row=1, column=index + 1).column_letter].width = min(60, width + 2)
            sheet.freeze_panes = "B2"
    else:
        raise ConfigError(f"formato tabella tag non supportato: {suffix} (usa .csv o .xlsx)")
    if backup and path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    replace_file(tmp, path)
    return path


def _clean(value: Any) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value).strip()


def _detect_delimiter(path: Path) -> str:
    """Rileva `;` (Excel in locale italiano) oppure `,` dalla riga di intestazione.

    L'intestazione non contiene node_id (che includono `;`), quindi il conteggio è affidabile.
    """
    with path.open(encoding="utf-8-sig") as handle:
        header = handle.readline()
    return ";" if header.count(";") > header.count(",") else ","
