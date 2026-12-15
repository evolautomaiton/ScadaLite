"""Modelli dati condivisi: tipi di dato, definizioni tag, valori con qualità e timestamp."""

from __future__ import annotations

import enum
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

from .errors import TagValueError


def utc_now() -> datetime:
    """Istante corrente, timezone-aware in UTC."""
    return datetime.now(timezone.utc)


def ensure_utc(ts: datetime) -> datetime:
    """Normalizza un datetime a UTC aware. Un datetime naive è interpretato come UTC."""
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


class DataType(str, enum.Enum):
    """Tipi di dato supportati. I valori coincidono con i nomi `ua.VariantType` di OPC UA."""

    BOOL = "Boolean"
    SBYTE = "SByte"
    BYTE = "Byte"
    INT16 = "Int16"
    UINT16 = "UInt16"
    INT32 = "Int32"
    UINT32 = "UInt32"
    INT64 = "Int64"
    UINT64 = "UInt64"
    FLOAT = "Float"
    DOUBLE = "Double"
    STRING = "String"

    @classmethod
    def parse(cls, text: str) -> "DataType":
        """Accetta sia i nomi OPC UA (`Int16`) sia quelli Siemens (`INT`, `REAL`, `DINT`...)."""
        key = str(text).strip().lower()
        if key in _ALIASES:
            return _ALIASES[key]
        raise TagValueError(f"tipo di dato sconosciuto: {text!r}")

    @property
    def is_bool(self) -> bool:
        return self is DataType.BOOL

    @property
    def is_integer(self) -> bool:
        return self in _INT_RANGES

    @property
    def is_float(self) -> bool:
        return self in (DataType.FLOAT, DataType.DOUBLE)

    @property
    def is_numeric(self) -> bool:
        """Numerico in senso stretto (bool escluso)."""
        return self.is_integer or self.is_float

    @property
    def siemens_name(self) -> str:
        """Nome TIA Portal (Bool, Int, DInt, Real...), usato nella tabella tag e nell'editor."""
        return _SIEMENS_NAMES[self]


_INT_RANGES: dict[DataType, tuple[int, int]] = {
    DataType.SBYTE: (-(2**7), 2**7 - 1),
    DataType.BYTE: (0, 2**8 - 1),
    DataType.INT16: (-(2**15), 2**15 - 1),
    DataType.UINT16: (0, 2**16 - 1),
    DataType.INT32: (-(2**31), 2**31 - 1),
    DataType.UINT32: (0, 2**32 - 1),
    DataType.INT64: (-(2**63), 2**63 - 1),
    DataType.UINT64: (0, 2**64 - 1),
}

_FLOAT32_MAX = 3.4028234663852886e38

_SIEMENS_NAMES: dict[DataType, str] = {
    DataType.BOOL: "Bool",
    DataType.SBYTE: "SInt",
    DataType.BYTE: "USInt",
    DataType.INT16: "Int",
    DataType.UINT16: "UInt",
    DataType.INT32: "DInt",
    DataType.UINT32: "UDInt",
    DataType.INT64: "LInt",
    DataType.UINT64: "ULInt",
    DataType.FLOAT: "Real",
    DataType.DOUBLE: "LReal",
    DataType.STRING: "String",
}

_ALIASES: dict[str, DataType] = {dt.value.lower(): dt for dt in DataType}
_ALIASES.update(
    {
        # Nomi Siemens TIA Portal
        "bool": DataType.BOOL,
        "sint": DataType.SBYTE,
        "usint": DataType.BYTE,
        "int": DataType.INT16,
        "uint": DataType.UINT16,
        "word": DataType.UINT16,
        "dint": DataType.INT32,
        "udint": DataType.UINT32,
        "dword": DataType.UINT32,
        "lint": DataType.INT64,
        "ulint": DataType.UINT64,
        "lword": DataType.UINT64,
        "real": DataType.FLOAT,
        "lreal": DataType.DOUBLE,
        "wstring": DataType.STRING,
        # Abbreviazioni comuni
        "float32": DataType.FLOAT,
        "float64": DataType.DOUBLE,
        "str": DataType.STRING,
    }
)

_TRUE_WORDS = {"true", "1", "on", "yes", "y", "si", "sì", "x", "vero"}
_FALSE_WORDS = {"false", "0", "off", "no", "n", "", "falso"}


def parse_bool(raw: Any) -> bool:
    """Converte in bool in modo esplicito: niente `bool("false") == True`."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if raw in (0, 1):
            return bool(raw)
        raise TagValueError(f"valore booleano non valido: {raw!r}")
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key in _TRUE_WORDS:
            return True
        if key in _FALSE_WORDS:
            return False
    raise TagValueError(f"valore booleano non valido: {raw!r}")


def coerce_value(data_type: DataType, raw: Any) -> Any:
    """Converte `raw` nel tipo Python corrispondente a `data_type`, con controllo di range.

    Solleva `TagValueError` se la conversione non è possibile senza perdita di informazione.
    """
    if data_type.is_bool:
        return parse_bool(raw)

    if data_type.is_integer:
        if isinstance(raw, bool):
            value = int(raw)
        elif isinstance(raw, int):
            value = raw
        elif isinstance(raw, float):
            if not math.isfinite(raw) or not raw.is_integer():
                raise TagValueError(f"{raw!r} non è un intero valido per {data_type.value}")
            value = int(raw)
        elif isinstance(raw, str):
            text = raw.strip().replace(",", ".")
            try:
                as_float = float(text)
            except ValueError as exc:
                raise TagValueError(f"{raw!r} non è un numero") from exc
            if not as_float.is_integer():
                raise TagValueError(f"{raw!r} non è un intero valido per {data_type.value}")
            value = int(text) if text.lstrip("+-").isdigit() else int(as_float)
        else:
            raise TagValueError(f"{raw!r} non convertibile in {data_type.value}")
        lo, hi = _INT_RANGES[data_type]
        if not lo <= value <= hi:
            raise TagValueError(f"{value} fuori range per {data_type.value} [{lo}, {hi}]")
        return value

    if data_type.is_float:
        if isinstance(raw, str):
            raw = raw.strip().replace(",", ".")
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise TagValueError(f"{raw!r} non è un numero") from exc
        if not math.isfinite(value):
            raise TagValueError(f"valore non finito non ammesso: {raw!r}")
        if data_type is DataType.FLOAT and abs(value) > _FLOAT32_MAX:
            raise TagValueError(f"{value} fuori range per Float (32 bit)")
        return value

    # STRING
    if raw is None:
        return ""
    return str(raw)


def int_range(data_type: DataType) -> tuple[int, int] | None:
    """Range ammesso per un tipo intero, None per gli altri tipi."""
    return _INT_RANGES.get(data_type)


LOG_MODES = ("off", "on_change", "periodic")


@dataclass(frozen=True)
class LogSpec:
    """Registrazione storica definita nella tabella tag. `mode` "" = non specificata."""

    mode: str = ""                      # "" | off | on_change | periodic
    interval_s: float | None = None     # periodic: intervallo di campionamento
    deadband: float | None = None       # on_change, numerici: variazione minima

    @property
    def defined(self) -> bool:
        return bool(self.mode)


@dataclass(frozen=True)
class AlarmSpec:
    """Allarme di un tag.

    - Bool: `on` = valore che attiva l'allarme (True o False); None = nessun allarme.
    - Numerici: `low` / `high` = soglie di minimo e massimo (una o entrambe); l'allarme
      rientra quando il valore torna oltre la soglia di almeno `deadband` (isteresi).
    """

    on: bool | None = None
    low: float | None = None
    high: float | None = None
    deadband: float = 0.0
    text: str = ""

    @property
    def enabled(self) -> bool:
        return self.on is not None or self.low is not None or self.high is not None


@dataclass(frozen=True)
class TagDefinition:
    """Definizione statica di un tag, come letta dalla tabella tag (CSV/XLSX).

    `node_id` è l'indirizzo nel PLC, nel formato del driver della connessione (per OPC UA un
    NodeId, es. `ns=3;s="DB_HMI"."Motor_Start"`). `connection` vuota = prima connessione.
    Per i tag calcolati (connessione con driver `derived`) `node_id` è la formula e
    `write_formula` l'eventuale formula inversa per la scrittura.
    """

    name: str
    node_id: str
    data_type: DataType
    writable: bool = False
    description: str = ""
    extra: Mapping[str, str] = field(default_factory=dict, compare=False, hash=False)
    connection: str = ""
    poll_ms: int | None = None          # None = polling della connessione
    log: LogSpec = field(default_factory=LogSpec)
    alarm: AlarmSpec = field(default_factory=AlarmSpec)
    write_formula: str = ""             # tag calcolati: «Destinazione = espressione con value»

    @property
    def address(self) -> str:
        return self.node_id

    @property
    def unit(self) -> str:
        return str(self.extra.get("unit", "") or "")


class Quality(str, enum.Enum):
    GOOD = "GOOD"
    UNCERTAIN = "UNCERTAIN"
    BAD = "BAD"


@dataclass(frozen=True)
class TagValue:
    """Campione di un tag. Il timestamp è sempre timezone-aware in UTC."""

    name: str
    value: Any
    quality: Quality = Quality.GOOD
    timestamp: datetime = field(default_factory=utc_now)
    status: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))

    @property
    def is_good(self) -> bool:
        return self.quality is Quality.GOOD

    @classmethod
    def bad(cls, name: str, status: str, value: Any = None) -> "TagValue":
        return cls(name=name, value=value, quality=Quality.BAD, status=status)
