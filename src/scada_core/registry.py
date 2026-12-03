"""Registro dei tag, caricato da una tabella esterna CSV o XLSX.

Colonne obbligatorie: `name, node_id, data_type`. Facoltative: `writable` (default false),
`description`. Ogni altra colonna è conservata in `TagDefinition.extra`, così la tabella si
può estendere (unità, allarmi, area impianto...) senza toccare questo modulo.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Iterator

import pandas as pd

from .errors import ConfigError, TagValueError, UnknownTagError
from .models import DataType, TagDefinition, parse_bool

REQUIRED_COLUMNS = ("name", "node_id", "data_type")
OPTIONAL_COLUMNS = ("writable", "description")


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

    # ---- caricamento ------------------------------------------------------
    @classmethod
    def from_file(cls, path: str | Path, sheet: str | int = 0) -> "TagRegistry":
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
        return cls.from_dataframe(frame, source=str(path))

    @classmethod
    def from_dataframe(cls, frame: pd.DataFrame, source: str = "<dataframe>") -> "TagRegistry":
        frame = frame.rename(columns=lambda c: str(c).strip().lower())
        missing = [c for c in REQUIRED_COLUMNS if c not in frame.columns]
        if missing:
            raise ConfigError(f"{source}: colonne mancanti {missing} (presenti: {list(frame.columns)})")

        extra_columns = [c for c in frame.columns if c not in REQUIRED_COLUMNS + OPTIONAL_COLUMNS]
        errors: list[str] = []
        tags: list[TagDefinition] = []
        seen: set[str] = set()

        for index, row in frame.iterrows():
            line = int(index) + 2  # +1 intestazione, +1 numerazione da 1 come in Excel
            name = _cell(row, "name")
            if not name and not _cell(row, "node_id"):
                continue  # riga vuota
            try:
                if not name:
                    raise ConfigError("nome vuoto")
                if name in seen:
                    raise ConfigError(f"nome duplicato {name!r}")
                node_id = _cell(row, "node_id")
                if not node_id:
                    raise ConfigError("node_id vuoto")
                data_type = DataType.parse(_cell(row, "data_type"))
                writable = parse_bool(_cell(row, "writable")) if "writable" in frame.columns else False
            except (ConfigError, TagValueError) as exc:
                errors.append(f"riga {line}: {exc}")
                continue
            seen.add(name)
            tags.append(
                TagDefinition(
                    name=name,
                    node_id=node_id,
                    data_type=data_type,
                    writable=writable,
                    description=_cell(row, "description"),
                    extra={c: _cell(row, c) for c in extra_columns if _cell(row, c)},
                )
            )

        if errors:
            raise ConfigError(f"{source}: tabella tag non valida:\n  " + "\n  ".join(errors))
        return cls(tags)


def _cell(row: "pd.Series[str]", column: str) -> str:
    value = row.get(column, "")
    return "" if value is None else str(value).strip()


def _detect_delimiter(path: Path) -> str:
    """Rileva `;` (Excel in locale italiano) oppure `,` dalla riga di intestazione.

    L'intestazione non contiene node_id (che includono `;`), quindi il conteggio è affidabile.
    """
    with path.open(encoding="utf-8-sig") as handle:
        header = handle.readline()
    return ";" if header.count(";") > header.count(",") else ","
