"""Driver NMEA 2000 (bus CAN a 250 kbit/s, ID estesi a 29 bit): motori, serbatoi, batterie,
strumenti di navigazione, meteo.

Sola lettura e solo ascolto: non serve un indirizzo sul bus (nessun address claim) e il driver
non trasmette nulla, quindi non può disturbare la rete. Accesso al bus:
  - adattatore CAN con python-can (socketcan, pcan, kvaser, ixxat, vector, slcan/CANable…);
  - gateway in formato RAW (interfaccia `ydraw`): Yacht Devices YDWG-02 / YDEN-02 (tcp://… o
    udp://…), YDNU-02 su porta seriale, e in generale righe «ID dati» in esadecimale.
I messaggi fast-packet (oltre 8 byte, es. 129029 posizione GNSS, 127489 parametri motore) sono
ricomposti automaticamente.

Indirizzi:
  127488.rpm             campo con nome del PGN 127488, istanza 0 (senza [n] l'istanza è 0)
  127488[1].rpm          istanza 1 (motore, serbatoio, batteria…) o riferimento (vento, obbligatorio:
                         130306[2] apparente, 130306[3] vero rispetto alla barca, 130306[0] vero rispetto al nord)
  130312[instance=0,source=2].temperature    filtro su più campi
  127488@23.rpm          solo dal dispositivo con indirizzo sorgente 23
  127488:1               byte 1 del messaggio, lunghezza secondo il tipo del tag (little endian)
  127501[0].s3           stato del 3° interruttore del banco 0
Unità: angoli in gradi, velocità in nodi (con _ms: m/s), temperature in °C, pressioni motore in
bar, pressione atmosferica in hPa, profondità e altitudine in metri, distanze in miglia nautiche.
I valori «non disponibile» (tutti i bit a 1) rendono il tag BAD.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import math
import re
import struct
import time
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError
from scada_core.models import TagValue
from scada_core.registry import TagRegistry

from .ais import AIS_PGNS, AisAddress, AisTracker, ais_tag_value, is_ais_address, parse_ais_address, tracker_from_settings
from .canbus import CanFrame, byte_size, decode_bytes, make_transport
from .listening import ListeningTagSource, LineTransport, make_line_transport
from .polling import describe, soft_coerce

DEFAULT_BITRATE = 250000


class Field(NamedTuple):
    name: str
    byte: int
    kind: str                 # u8 i8 u16 i16 u24 u32 i32 u64 i64, oppure bits
    resolution: float = 1.0
    conv: str = ""            # deg deg360 kn C bar hPa degmin h nm Ah date time
    start: int = 0            # bits: primo bit nel byte
    length: int = 0           # bits: numero di bit


def B(name: str, byte: int, start: int, length: int) -> Field:
    return Field(name, byte, "bits", 1.0, "", start, length)


@dataclass(frozen=True)
class Pgn:
    name: str
    fields: tuple[Field, ...]
    selector: str = ""        # campo usato da [n]; «instance» vale 0 se non indicato
    fast: bool = False
    selector_required: bool = False


_RAD = "deg"
PGNS: dict[int, Pgn] = {
    126992: Pgn("ora di sistema", (Field("sid", 0, "u8"), B("source", 1, 0, 4), Field("date", 2, "u16", 1, "date"),
                                   Field("time", 4, "u32", 1e-4, "time"))),
    127245: Pgn("timone", (Field("instance", 0, "u8"), B("direction_order", 1, 0, 3), Field("angle_order", 2, "i16", 1e-4, _RAD),
                           Field("position", 4, "i16", 1e-4, _RAD)), "instance"),
    127250: Pgn("prua", (Field("sid", 0, "u8"), Field("heading", 1, "u16", 1e-4, "deg360"), Field("deviation", 3, "i16", 1e-4, _RAD),
                         Field("variation", 5, "i16", 1e-4, _RAD), B("reference", 7, 0, 2)), "reference"),
    127251: Pgn("velocità di accostata", (Field("sid", 0, "u8"), Field("rate", 1, "i32", 3.125e-8, "degmin"))),
    127257: Pgn("assetto", (Field("sid", 0, "u8"), Field("yaw", 1, "i16", 1e-4, _RAD), Field("pitch", 3, "i16", 1e-4, _RAD),
                            Field("roll", 5, "i16", 1e-4, _RAD))),
    127258: Pgn("variazione magnetica", (Field("sid", 0, "u8"), B("source", 1, 0, 4), Field("age", 2, "u16", 1, "date"),
                                         Field("variation", 4, "i16", 1e-4, _RAD))),
    127488: Pgn("motore, aggiornamento rapido", (Field("instance", 0, "u8"), Field("rpm", 1, "u16", 0.25),
                                                 Field("boost", 3, "u16", 100, "bar"), Field("tilt", 5, "i8")), "instance"),
    127489: Pgn("motore, parametri", (Field("instance", 0, "u8"), Field("oil_pressure", 1, "u16", 100, "bar"),
                                      Field("oil_temp", 3, "u16", 0.1, "C"), Field("temperature", 5, "u16", 0.01, "C"),
                                      Field("alternator", 7, "i16", 0.01), Field("fuel_rate", 9, "i16", 0.1),
                                      Field("hours", 11, "u32", 1, "h"), Field("coolant_pressure", 15, "u16", 100, "bar"),
                                      Field("fuel_pressure", 17, "u16", 1000, "bar"), Field("status1", 20, "u16"),
                                      Field("status2", 22, "u16"), Field("load", 24, "i8"), Field("torque", 25, "i8")),
                "instance", fast=True),
    127493: Pgn("trasmissione", (Field("instance", 0, "u8"), B("gear", 1, 0, 2), Field("oil_pressure", 2, "u16", 100, "bar"),
                                 Field("oil_temp", 4, "u16", 0.1, "C")), "instance"),
    127501: Pgn("stato banco interruttori", (Field("instance", 0, "u8"),
                                             *(B(f"s{i}", 1 + (i - 1) // 4, ((i - 1) % 4) * 2, 2) for i in range(1, 29))), "instance"),
    127505: Pgn("livello serbatoio", (B("instance", 0, 0, 4), B("type", 0, 4, 4), Field("level", 1, "i16", 0.004),
                                      Field("capacity", 3, "u32", 0.1)), "instance"),
    127506: Pgn("batteria, stato dettagliato", (Field("sid", 0, "u8"), Field("instance", 1, "u8"), Field("type", 2, "u8"),
                                                Field("soc", 3, "u8"), Field("soh", 4, "u8"), Field("time_remaining", 5, "u16"),
                                                Field("ripple", 7, "u16", 0.001), Field("capacity", 9, "u16", 1, "Ah")),
                "instance", fast=True),
    127508: Pgn("batteria", (Field("instance", 0, "u8"), Field("voltage", 1, "i16", 0.01), Field("current", 3, "i16", 0.1),
                             Field("temperature", 5, "u16", 0.01, "C"), Field("sid", 7, "u8")), "instance"),
    128259: Pgn("velocità", (Field("sid", 0, "u8"), Field("stw", 1, "u16", 0.01, "kn"), Field("sog", 3, "u16", 0.01, "kn"))),
    128267: Pgn("profondità", (Field("sid", 0, "u8"), Field("depth", 1, "u32", 0.01), Field("offset", 5, "i16", 0.001),
                               Field("range", 7, "u8", 10))),
    128275: Pgn("distanza percorsa", (Field("date", 0, "u16", 1, "date"), Field("time", 2, "u32", 1e-4, "time"),
                                      Field("total", 6, "u32", 1, "nm"), Field("trip", 10, "u32", 1, "nm")), fast=True),
    129025: Pgn("posizione, aggiornamento rapido", (Field("lat", 0, "i32", 1e-7), Field("lon", 4, "i32", 1e-7))),
    129026: Pgn("rotta e velocità sul fondo", (Field("sid", 0, "u8"), B("reference", 1, 0, 2), Field("cog", 2, "u16", 1e-4, "deg360"),
                                               Field("sog", 4, "u16", 0.01, "kn"))),
    129029: Pgn("posizione GNSS", (Field("sid", 0, "u8"), Field("date", 1, "u16", 1, "date"), Field("time", 3, "u32", 1e-4, "time"),
                                   Field("lat", 7, "i64", 1e-16), Field("lon", 15, "i64", 1e-16), Field("altitude", 23, "i64", 1e-6),
                                   B("gnss_type", 31, 0, 4), B("method", 31, 4, 4), Field("satellites", 33, "u8"),
                                   Field("hdop", 34, "i16", 0.01), Field("pdop", 36, "i16", 0.01), Field("geoid", 38, "i32", 0.01)),
                fast=True),
    129283: Pgn("errore di fuori rotta", (Field("sid", 0, "u8"), B("mode", 1, 0, 4), B("terminated", 1, 6, 2),
                                          Field("xte", 2, "i32", 0.01))),
    129539: Pgn("DOP GNSS", (Field("sid", 0, "u8"), B("desired_mode", 1, 0, 3), B("actual_mode", 1, 3, 3),
                             Field("hdop", 2, "i16", 0.01), Field("vdop", 4, "i16", 0.01), Field("tdop", 6, "i16", 0.01))),
    130306: Pgn("vento", (Field("sid", 0, "u8"), Field("speed", 1, "u16", 0.01, "kn"), Field("angle", 3, "u16", 1e-4, "deg360"),
                          B("reference", 5, 0, 3)), "reference", selector_required=True),
    130310: Pgn("ambiente esterno", (Field("sid", 0, "u8"), Field("water_temp", 1, "u16", 0.01, "C"),
                                     Field("air_temp", 3, "u16", 0.01, "C"), Field("pressure", 5, "u16", 100, "hPa"))),
    130311: Pgn("parametri ambientali", (Field("sid", 0, "u8"), B("temp_source", 1, 0, 6), B("humidity_source", 1, 6, 2),
                                         Field("temperature", 2, "u16", 0.01, "C"), Field("humidity", 4, "i16", 0.004),
                                         Field("pressure", 6, "u16", 100, "hPa")), "temp_source"),
    130312: Pgn("temperatura", (Field("sid", 0, "u8"), Field("instance", 1, "u8"), Field("source", 2, "u8"),
                                Field("temperature", 3, "u16", 0.01, "C"), Field("set_temperature", 5, "u16", 0.01, "C")), "instance"),
    130313: Pgn("umidità", (Field("sid", 0, "u8"), Field("instance", 1, "u8"), Field("source", 2, "u8"),
                            Field("humidity", 3, "i16", 0.004), Field("set_humidity", 5, "i16", 0.004)), "instance"),
    130314: Pgn("pressione", (Field("sid", 0, "u8"), Field("instance", 1, "u8"), Field("source", 2, "u8"),
                              Field("pressure", 3, "i32", 0.1, "hPa")), "instance"),
    130316: Pgn("temperatura estesa", (Field("sid", 0, "u8"), Field("instance", 1, "u8"), Field("source", 2, "u8"),
                                       Field("temperature", 3, "u24", 0.001, "C"), Field("set_temperature", 6, "u16", 0.1, "C")),
                "instance"),
}
# Altri PGN trasmessi in fast-packet (oltre a quelli della tabella): servono anche per gli
# indirizzi a byte grezzi. Gli intervalli proprietari 126720 e 130816-131071 sono fast-packet.
FAST_PACKET = {
    126208, 126464, 126720, 126983, 126984, 126985, 126986, 126987, 126988, 126996, 126998, 127233, 127237, 127489,
    127496, 127497, 127498, 127503, 127504, 127506, 127507, 127509, 127510, 127511, 127512, 127513, 127514, 128275,
    128520, 129029, 129038, 129039, 129040, 129041, 129044, 129045, 129284, 129285, 129301, 129302, 129538, 129540,
    129541, 129542, 129545, 129547, 129549, 129551, 129556, 129792, 129793, 129794, 129795, 129796, 129797, 129798,
    129799, 129800, 129801, 129802, 129803, 129804, 129805, 129806, 129807, 129808, 129809, 129810, 130060, 130061,
    130064, 130065, 130066, 130067, 130068, 130069, 130070, 130071, 130072, 130073, 130074, 130320, 130321, 130322,
    130323, 130324, 130567, 130569, 130570, 130571, 130572, 130573, 130574, 130577, 130578, 130579, 130580, 130581,
    130582, 130583, 130584, 130585, 130586,
}


OWN_SHIP = {
    129025: {"lat": "lat", "lon": "lon"},
    129029: {"lat": "lat", "lon": "lon"},
    129026: {"cog": "cog", "sog": "sog"},
    127250: {"heading": "heading"},
}


def is_fast_packet(pgn: int, extra: frozenset[int] = frozenset()) -> bool:
    return pgn in FAST_PACKET or pgn in extra or 130816 <= pgn <= 131071 or (pgn in PGNS and PGNS[pgn].fast)


def _field_names(pgn: Pgn) -> list[str]:
    names = [f.name for f in pgn.fields]
    names += [f"{f.name}_ms" for f in pgn.fields if f.conv == "kn"]
    return names


def _field(pgn: Pgn, name: str) -> tuple[Field, bool]:
    """Campo per nome; con il suffisso _ms una velocità resta in m/s."""
    for item in pgn.fields:
        if item.name == name:
            return item, False
    if name.endswith("_ms"):
        for item in pgn.fields:
            if item.name == name[:-3] and item.conv == "kn":
                return item, True
    raise KeyError(name)


# ---- identificativo CAN ----------------------------------------------------------------------
class N2kId(NamedTuple):
    priority: int
    pgn: int
    source: int
    destination: int


def split_can_id(can_id: int) -> N2kId:
    priority = (can_id >> 26) & 0x7
    data_page = (can_id >> 24) & 0x3
    pdu_format = (can_id >> 16) & 0xFF
    pdu_specific = (can_id >> 8) & 0xFF
    source = can_id & 0xFF
    if pdu_format < 240:                      # PDU1: indirizzato, PS = destinazione
        return N2kId(priority, (data_page << 16) | (pdu_format << 8), source, pdu_specific)
    return N2kId(priority, (data_page << 16) | (pdu_format << 8) | pdu_specific, source, 255)


def make_can_id(pgn: int, source: int, priority: int = 6, destination: int = 255) -> int:
    pdu_format = (pgn >> 8) & 0xFF
    low = destination if pdu_format < 240 else pgn & 0xFF
    return (priority << 26) | ((pgn >> 16) & 0x3) << 24 | pdu_format << 16 | low << 8 | source


# ---- indirizzi -------------------------------------------------------------------------------
_ADDRESS = re.compile(
    r"^\s*(?P<pgn>\d{4,6})(?:\[(?P<sel>[^\]]*)\])?(?:@(?P<src>\d{1,3}))?"
    r"(?:\.(?P<field>[A-Za-z_][A-Za-z_0-9]*)|:(?P<byte>\d{1,3})(?:\.(?P<bit>[0-7]))?(?:\[(?P<length>\d{1,3})\])?)\s*$"
)


@dataclass(frozen=True)
class N2kAddress:
    pgn: int
    filters: tuple[tuple[str, int], ...] = ()
    source: int | None = None
    field: str | None = None
    byte: int | None = None
    bit: int | None = None
    length: int | None = None


def parse_address(text: str) -> N2kAddress | AisAddress:
    if is_ais_address(text):
        return parse_ais_address(text)
    match = _ADDRESS.match(str(text))
    if not match:
        raise ValueError(f"indirizzo NMEA 2000 {text!r} non valido (es. 127488.rpm, 127488[1].rpm, 130306[2].speed, 127488@23:1)")
    pgn = int(match["pgn"])
    if not 0 < pgn <= 0x3FFFF:
        raise ValueError(f"indirizzo NMEA 2000 {text!r}: PGN {pgn} fuori intervallo")
    known = PGNS.get(pgn)
    source = int(match["src"]) if match["src"] else None
    if source is not None and source > 253:
        raise ValueError(f"indirizzo NMEA 2000 {text!r}: indirizzo sorgente {source} fuori intervallo 0-253")
    filters: list[tuple[str, int]] = []
    if match["sel"] is not None:
        if known is None:
            raise ValueError(f"indirizzo NMEA 2000 {text!r}: filtri [..] disponibili solo per i PGN conosciuti")
        for part in filter(None, (p.strip() for p in match["sel"].split(","))):
            key, eq, value = part.partition("=")
            if not eq:
                if not known.selector:
                    raise ValueError(f"indirizzo NMEA 2000 {text!r}: il PGN {pgn} non ha istanza, usare [campo=valore]")
                key, value = known.selector, part
            key = key.strip().lower()
            try:
                _field(known, key)
                number = int(value.strip(), 0)
            except KeyError:
                raise ValueError(f"indirizzo NMEA 2000 {text!r}: campo {key!r} sconosciuto per il PGN {pgn}") from None
            except ValueError:
                raise ValueError(f"indirizzo NMEA 2000 {text!r}: valore {value.strip()!r} del filtro non intero") from None
            filters.append((key, number))
    if known is not None and known.selector and known.selector not in {k for k, _ in filters}:
        if known.selector_required:
            raise ValueError(f"indirizzo NMEA 2000 {text!r}: serve il riferimento, es. {pgn}[2] (apparente) o {pgn}[3] (vero)")
        if known.selector == "instance":
            filters.append(("instance", 0))     # senza [n]: istanza 0 (un solo motore, serbatoio…)
    if match["field"]:
        name = match["field"].lower()
        if known is None:
            raise ValueError(f"indirizzo NMEA 2000 {text!r}: PGN {pgn} senza campi con nome, usare il byte (es. {pgn}:0)")
        try:
            _field(known, name)
        except KeyError:
            raise ValueError(f"indirizzo NMEA 2000 {text!r}: campo {name!r} sconosciuto per il PGN {pgn} "
                             f"(disponibili: {', '.join(_field_names(known))})") from None
        return N2kAddress(pgn, tuple(filters), source, field=name)
    byte = int(match["byte"])
    if byte > 222:
        raise ValueError(f"indirizzo NMEA 2000 {text!r}: byte {byte} oltre la lunghezza massima (223)")
    bit = int(match["bit"]) if match["bit"] is not None else None
    length = int(match["length"]) if match["length"] else None
    if bit is not None and length:
        raise ValueError(f"indirizzo NMEA 2000 {text!r}: un bit non può avere una lunghezza")
    return N2kAddress(pgn, tuple(filters), source, byte=byte, bit=bit, length=length)


def validate_address(text: str) -> str:
    try:
        parse_address(text)
    except ValueError as exc:
        return str(exc)
    return ""


# ---- decodifica -------------------------------------------------------------------------------
class Unavailable(ValueError):
    pass


_SIZES = {"u8": (1, False), "i8": (1, True), "u16": (2, False), "i16": (2, True), "u24": (3, False),
          "u32": (4, False), "i32": (4, True), "u64": (8, False), "i64": (8, True)}


def field_raw(item: Field, payload: bytes) -> int:
    """Valore intero del campo; Unavailable se «non disponibile» o fuori range, ValueError se manca."""
    if item.kind == "bits":
        if len(payload) <= item.byte:
            raise ValueError(f"messaggio di {len(payload)} byte: manca il byte {item.byte}")
        raw = (payload[item.byte] >> item.start) & ((1 << item.length) - 1)
        if item.length >= 2 and raw == (1 << item.length) - 1:
            raise Unavailable("dato non disponibile")
        return raw
    size, signed = _SIZES[item.kind]
    if len(payload) < item.byte + size:
        raise ValueError(f"messaggio di {len(payload)} byte: il campo {item.name} ne richiede {item.byte + size}")
    raw = int.from_bytes(payload[item.byte:item.byte + size], "little", signed=signed)
    bits = size * 8
    top = (1 << (bits - 1)) - 1 if signed else (1 << bits) - 1
    if raw == top:
        raise Unavailable("dato non disponibile")
    if raw == top - 1 and size > 1:
        raise Unavailable("dato fuori intervallo o in errore")
    return raw


def convert(value: float, conv: str) -> Any:
    if conv == "deg":
        return round(math.degrees(value), 4)
    if conv == "deg360":
        return round(math.degrees(value) % 360, 4)
    if conv == "kn":
        return round(value * 3600 / 1852, 3)
    if conv == "C":
        return round(value - 273.15, 3)
    if conv == "bar":
        return round(value / 1e5, 4)
    if conv == "hPa":
        return round(value / 100, 2)
    if conv == "degmin":
        return round(math.degrees(value) * 60, 3)
    if conv == "h":
        return round(value / 3600, 2)
    if conv == "nm":
        return round(value / 1852, 3)
    if conv == "Ah":
        return round(value / 3600, 2)
    if conv == "date":
        return (dt.date(1970, 1, 1) + dt.timedelta(days=int(value))).isoformat()
    if conv == "time":
        seconds = int(value) % 86400
        return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
    return value


def decode_field(pgn: Pgn, name: str, payload: bytes) -> Any:
    item, keep_ms = _field(pgn, name)
    value = field_raw(item, payload) * item.resolution
    if item.resolution == 1 and item.conv in ("", "date"):
        value = int(value)
    if keep_ms:
        return round(value, 3)
    value = convert(value, item.conv)
    return round(value, 6) if isinstance(value, float) else value


# ---- codifica (simulazione e prove) -------------------------------------------------------------------
def unconvert(value: Any, conv: str) -> float:
    """Inverso di `convert`: dall'unità mostrata a quella del bus."""
    if conv in ("deg", "deg360"):
        return math.radians(float(value))
    if conv == "kn":
        return float(value) * 1852 / 3600
    if conv == "C":
        return float(value) + 273.15
    if conv == "bar":
        return float(value) * 1e5
    if conv == "hPa":
        return float(value) * 100
    if conv == "degmin":
        return math.radians(float(value)) / 60
    if conv in ("h", "Ah"):
        return float(value) * 3600
    if conv == "nm":
        return float(value) * 1852
    if conv == "date" and isinstance(value, str):
        return float((dt.date.fromisoformat(value) - dt.date(1970, 1, 1)).days)
    if conv == "time" and isinstance(value, str):
        h, m, sec = (int(x) for x in value.split(":"))
        return float(h * 3600 + m * 60 + sec)
    return float(value)


def encode_pgn(pgn: int, values: dict[str, Any]) -> bytes:
    """Messaggio del PGN dai valori nelle unità mostrate; i campi non indicati valgono «non disponibile»
    (i byte di soli bit non indicati restano a 1, come i riservati)."""
    known = PGNS[pgn]
    size = max((f.byte + (1 if f.kind == "bits" else _SIZES[f.kind][0]) for f in known.fields), default=0)
    payload = bytearray(b"\xff" * size)
    for item in known.fields:
        if item.name not in values:
            continue
        raw = round(unconvert(values[item.name], item.conv) / item.resolution)
        if item.kind == "bits":
            mask = ((1 << item.length) - 1) << item.start
            payload[item.byte] = (payload[item.byte] & ~mask) | ((int(raw) << item.start) & mask)
            continue
        length, signed = _SIZES[item.kind]
        bits = length * 8
        top = (1 << (bits - 1)) - 3 if signed else (1 << bits) - 3
        low = -(1 << (bits - 1)) if signed else 0
        raw = max(low, min(top, int(raw)))
        payload[item.byte:item.byte + length] = raw.to_bytes(length, "little", signed=signed)
    return bytes(payload)


def fast_packet_frames(pgn: int, source: int, payload: bytes, sequence: int = 0, priority: int = 6) -> list[CanFrame]:
    """Frame fast-packet di un messaggio lungo (o un solo frame se non è fast-packet)."""
    can_id = make_can_id(pgn, source, priority)
    if not is_fast_packet(pgn):
        return [CanFrame(can_id, payload[:8].ljust(8, b"\xff"), True)]
    seq = (sequence & 0x7) << 5
    frames = [CanFrame(can_id, bytes([seq, len(payload)]) + payload[:6].ljust(6, b"\xff"), True)]
    for counter, offset in enumerate(range(6, len(payload), 7), start=1):
        frames.append(CanFrame(can_id, bytes([seq | counter]) + payload[offset:offset + 7].ljust(7, b"\xff"), True))
    return frames


def encode_ais_n2k(pgn: int, mmsi: int, **v: Any) -> bytes:
    """PGN AIS 129038, 129039, 129041, 129794, 129809, 129810 (per la simulazione)."""
    def u16(x: float | None, res: float) -> bytes:
        return b"\xff\xff" if x is None else struct.pack("<H", max(0, min(0xFFFD, round(x / res))))

    def angle(x: float | None) -> bytes:
        return u16(None if x is None else math.radians(x % 360), 1e-4)

    def speed(x: float | None) -> bytes:
        return u16(None if x is None else x * 1852 / 3600, 0.01)

    def pos(lat: float | None, lon: float | None) -> bytes:
        return struct.pack("<ii", round((lon or 0) * 1e7), round((lat or 0) * 1e7)) if lat is not None else b"\xff" * 8

    def text(x: str | None, n: int) -> bytes:
        return (x or "").upper().encode("latin-1", "replace")[:n].ljust(n, b"@")

    head = struct.pack("<BI", {129038: 1, 129039: 18, 129041: 21, 129794: 5, 129809: 24, 129810: 24}[pgn], mmsi)
    if pgn == 129038:
        return (head + pos(v.get("lat"), v.get("lon")) + b"\x01" + angle(v.get("cog")) + speed(v.get("sog")) + b"\x00\x00\x00"
                + angle(v.get("heading")) + struct.pack("<h", 0) + bytes([(v.get("status", 0) & 0x0F) | 0xF0, 0xFF]))
    if pgn == 129039:
        return (head + pos(v.get("lat"), v.get("lon")) + b"\x01" + angle(v.get("cog")) + speed(v.get("sog")) + b"\x00\x00\x00"
                + angle(v.get("heading")) + b"\xff\x00\xff")
    if pgn == 129041:
        name = (v.get("name") or "").encode("latin-1", "replace")[:34]
        return (head + pos(v.get("lat"), v.get("lon")) + b"\x01" + b"\xff" * 8 + bytes([v.get("aid_type", 1) & 0x1F, 0, 0, 0])
                + bytes([len(name) + 2, 1]) + name)
    if pgn == 129794:
        return (head + struct.pack("<I", v.get("imo", 0)) + text(v.get("callsign"), 7) + text(v.get("name"), 20)
                + bytes([v.get("ship_type", 0)]) + u16(v.get("length"), 0.1) + u16(v.get("beam"), 0.1) + b"\xff" * 4
                + b"\xff" * 6 + u16(v.get("draught"), 0.01) + text(v.get("destination"), 20) + b"\xff\xff")
    if pgn == 129809:
        return head + text(v.get("name"), 20) + b"\xff"
    return (head + bytes([v.get("ship_type", 0)]) + b"@" * 7 + text(v.get("callsign"), 7) + u16(v.get("length"), 0.1)
            + u16(v.get("beam"), 0.1) + b"\xff" * 4 + b"\xff" * 4 + b"\xff")


# ---- ricomposizione fast-packet ------------------------------------------------------------------
@dataclass
class _Partial:
    sequence: int
    total: int
    data: bytearray = field(default_factory=bytearray)
    next_frame: int = 1


class FastPacketAssembler:
    def __init__(self) -> None:
        self._partial: dict[tuple[int, int], _Partial] = {}

    def add(self, pgn: int, source: int, data: bytes) -> bytes | None:
        """Aggiunge un frame; restituisce il messaggio completo quando è arrivato tutto."""
        if not data:
            return None
        key = (pgn, source)
        sequence, counter = data[0] >> 5, data[0] & 0x1F
        if counter == 0:
            if len(data) < 2:
                return None
            partial = _Partial(sequence, data[1], bytearray(data[2:8]))
            if len(partial.data) >= partial.total:
                self._partial.pop(key, None)
                return bytes(partial.data[: partial.total])
            self._partial[key] = partial
            return None
        partial = self._partial.get(key)
        if partial is None or partial.sequence != sequence or partial.next_frame != counter:
            self._partial.pop(key, None)        # frame perso o fuori ordine: messaggio scartato
            return None
        partial.data.extend(data[1:8])
        partial.next_frame += 1
        if len(partial.data) >= partial.total:
            del self._partial[key]
            return bytes(partial.data[: partial.total])
        return None


# ---- trasporto RAW (gateway Yacht Devices e simili) -----------------------------------------------
_HEX_ID = re.compile(r"^[0-9A-Fa-f]{8}$")
_HEX_BYTE = re.compile(r"^[0-9A-Fa-f]{2}$")


def parse_raw_line(line: str) -> CanFrame | None:
    """Riga RAW: «17:33:21.107 R 19F51323 01 2F 30 70 00 2F 30 70», anche «19F51323#012F3070» (candump)."""
    tokens = line.replace("#", " # ").split()
    for i, token in enumerate(tokens):
        if _HEX_ID.match(token):
            rest = tokens[i + 1:]
            if rest and rest[0] == "#":
                packed = rest[1] if len(rest) > 1 else ""
                try:
                    data = bytes.fromhex(packed)
                except ValueError:
                    return None
            else:
                data = bytes(int(t, 16) for t in rest if _HEX_BYTE.match(t))
            if len(data) > 8:
                return None
            return CanFrame(int(token, 16) & 0x1FFFFFFF, data, True)
    return None


class RawLineCanTransport:
    """Frame CAN da righe di testo RAW (gateway su TCP, UDP o seriale)."""

    def __init__(self, lines: LineTransport) -> None:
        self.lines = lines
        self.reconnect_on_silence = lines.reconnect_on_silence

    def describe(self) -> str:
        return f"gateway RAW {self.lines.describe()}"

    async def open(self) -> None:
        await self.lines.open()

    async def close(self) -> None:
        await self.lines.close()

    async def send(self, frame: CanFrame) -> None:
        raise ConnectionError("il gateway RAW è usato in sola lettura")

    async def recv(self, timeout: float) -> CanFrame | None:
        line = await self.lines.readline(timeout)
        return parse_raw_line(line) if line else None


def make_n2k_transport(settings: dict[str, Any], name: str) -> Any:
    from .marine_sim import SimulatedCan, is_simulated

    interface = str(settings.get("interface") or "").strip().lower()
    if is_simulated(interface):
        return SimulatedCan()
    if interface == "ydraw":
        channel = str(settings.get("channel") or "").strip()
        if not channel:
            raise ConfigError(f"connessione {name}: con ydraw il canale è tcp://host:porta, udp://:porta o la porta seriale")
        return RawLineCanTransport(make_line_transport(channel, 115200, name, float(settings.get("timeout_s") or 5.0)))
    merged = dict(settings)
    merged.setdefault("bitrate", DEFAULT_BITRATE)
    if merged.get("bitrate") in (None, ""):
        merged["bitrate"] = DEFAULT_BITRATE
    return make_transport(merged, name)


def _fast_extra(text: Any, name: str) -> frozenset[int]:
    if text in (None, ""):
        return frozenset()
    try:
        return frozenset(int(p) for p in re.split(r"[\s,;]+", str(text).strip()) if p)
    except ValueError:
        raise ConfigError(f"connessione {name}: fast_packet deve essere un elenco di PGN (es. 130820, 65280)") from None


# ---- sorgente --------------------------------------------------------------------------------
class Nmea2000TagSource(ListeningTagSource):
    driver_label = "NMEA 2000"

    def __init__(self, registry: TagRegistry, transport: Any, *, fast_packet: frozenset[int] = frozenset(),
                 ais: AisTracker | None = None, **kwargs: Any) -> None:
        self.transport = transport
        self.ais = ais or AisTracker()
        self.fast_extra = frozenset(fast_packet)
        self.assembler = FastPacketAssembler()
        self.seen: dict[tuple[int, int], int] = {}
        super().__init__(registry, **kwargs)
        self._by_pgn: dict[int, list[str]] = {}
        for name, address in self.addresses.items():
            if isinstance(address, N2kAddress):
                self._by_pgn.setdefault(address.pgn, []).append(name)

    def parse(self, text: str) -> N2kAddress | AisAddress:
        return parse_address(text)

    @classmethod
    def from_connection(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "Nmea2000TagSource":
        from scada_core.connections import driver_settings

        settings = driver_settings(config, spec)
        return cls(
            registry,
            make_n2k_transport(settings, spec.name),
            fast_packet=_fast_extra(settings.get("fast_packet"), spec.name),
            ais=tracker_from_settings(settings, spec.name),
            rx_timeout_ms=float(settings.get("rx_timeout_ms") if settings.get("rx_timeout_ms") not in (None, "") else 5000),
            name=spec.name,
            poll_ms=float(settings.get("poll_ms") or 500),
            timeout_s=float(settings.get("timeout_s") or 5.0),
            reconnect=settings.get("reconnect") or None,
        )

    @classmethod
    def simulated(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "Nmea2000TagSource":
        """Connessione con la simulazione di bordo al posto del bus (licenza DEMO)."""
        from scada_core.connections import ConnectionSpec

        return cls.from_connection(registry, config, ConnectionSpec(spec.name, spec.driver, spec.description,
                                                                    {**spec.settings, "interface": "sim"}))

    def missing_text(self, name: str) -> str:
        address: N2kAddress = self.addresses[name]
        known = PGNS.get(address.pgn)
        filters = ", ".join(f"{k}={v}" for k, v in address.filters)
        return (f"nessun PGN {address.pgn}" + (f" ({known.name})" if known else "") + (f" [{filters}]" if filters else "")
                + (f" dalla sorgente {address.source}" if address.source is not None else "") + " ricevuto")

    async def _open_transport(self) -> None:
        self.assembler = FastPacketAssembler()
        await self.transport.open()

    async def _close_transport(self) -> None:
        await self.transport.close()

    async def _receive_once(self) -> None:
        frame = await self.transport.recv(1.0)
        if frame is not None:
            self.feed(frame)

    def feed(self, frame: CanFrame) -> tuple[int, int, bytes] | None:
        """Elabora un frame; restituisce (PGN, sorgente, dati) quando un messaggio è completo."""
        if not frame.extended:
            return None                           # NMEA 2000 usa solo ID a 29 bit
        self._received()
        ident = split_can_id(frame.arbitration_id)
        payload: bytes | None = frame.data
        if is_fast_packet(ident.pgn, self.fast_extra):
            payload = self.assembler.add(ident.pgn, ident.source, frame.data)
            if payload is None:
                return None
        key = (ident.pgn, ident.source)
        self.seen[key] = self.seen.get(key, 0) + 1
        if ident.pgn in AIS_PGNS:
            self.ais.feed_n2k(ident.pgn, payload)
        elif ident.pgn in OWN_SHIP:
            self._own_ship(ident.pgn, payload)
        for name in self._by_pgn.get(ident.pgn, ()):
            self._match(name, ident.source, payload)
        return ident.pgn, ident.source, payload

    def _own_ship(self, pgn: int, payload: bytes) -> None:
        """Posizione, rotta e velocità della nave propria (per distanza e CPA dei bersagli AIS)."""
        known = PGNS[pgn]
        if pgn in (129026, 127250):           # solo riferimento vero
            try:
                if field_raw(_field(known, "reference")[0], payload) != 0:
                    return
            except ValueError:
                return
        values: dict[str, Any] = {}
        for key, name in OWN_SHIP[pgn].items():
            try:
                values[key] = decode_field(known, name, payload)
            except ValueError:
                pass
        if values:
            self.ais.update_own(**values)

    def _computed(self, name: str, address: Any) -> TagValue | None:
        if isinstance(address, AisAddress):
            return ais_tag_value(self.ais, self.registry.get(name), address)
        return None

    def _match(self, name: str, source: int, payload: bytes) -> None:
        address: N2kAddress = self.addresses[name]
        if address.source is not None and address.source != source:
            return
        known = PGNS.get(address.pgn)
        for key, wanted in address.filters:
            assert known is not None
            try:
                item, _ = _field(known, key)
                if field_raw(item, payload) != wanted:
                    return
            except ValueError:
                return
        self._update(name, self._value(name, address, payload))

    def _value(self, name: str, address: N2kAddress, payload: bytes) -> TagValue:
        definition = self.registry.get(name)
        try:
            if address.field is not None:
                value = decode_field(PGNS[address.pgn], address.field, payload)
            else:
                assert address.byte is not None
                size = byte_size(definition.data_type, address.bit, address.length, max(1, len(payload) - address.byte))
                if len(payload) < address.byte + size:
                    return TagValue.bad(name, f"messaggio di {len(payload)} byte: il tag ne richiede {address.byte + size}")
                value = decode_bytes(payload[address.byte:address.byte + size], definition.data_type, address.bit, True)
        except Unavailable as exc:
            return TagValue.bad(name, str(exc))
        except (ValueError, KeyError) as exc:
            return TagValue.bad(name, f"decodifica fallita: {describe(exc)}")
        return TagValue(name, soft_coerce(definition, value))


# ---- prova di connessione -----------------------------------------------------------------------
def probe_connection(config: ConfigFile, spec: Any, listen_s: float = 2.0) -> str:
    """Ascolta il bus per due secondi ed elenca PGN e dispositivi."""
    source = Nmea2000TagSource.from_connection(TagRegistry(), config, spec)

    async def run() -> str:
        await source.transport.open()
        frames = 0
        try:
            deadline = time.monotonic() + listen_s
            while (remaining := deadline - time.monotonic()) > 0:
                frame = await source.transport.recv(remaining)
                if frame is not None:
                    frames += 1
                    source.feed(frame)
        finally:
            await source.transport.close()
        where = source.transport.describe()
        if not source.seen:
            return f"{where} aperto, " + (f"{frames} frame ma nessun messaggio NMEA 2000" if frames else f"nessun frame ricevuto in {listen_s:.0f} s")
        pgns: dict[int, set[int]] = {}
        for pgn, src in source.seen:
            pgns.setdefault(pgn, set()).add(src)
        devices = sorted({src for _, src in source.seen})
        shown = ", ".join(f"{pgn}" + (f" {PGNS[pgn].name}" if pgn in PGNS else "") for pgn in sorted(pgns)[:14])
        more = " …" if len(pgns) > 14 else ""
        ais = f"; {len(source.ais.targets)} bersagli AIS" if source.ais.targets else ""
        return (f"{where} aperto: {sum(source.seen.values())} messaggi in {listen_s:.0f} s da {len(devices)} dispositivi "
                f"(sorgenti {', '.join(map(str, devices[:12]))}) — PGN {shown}{more}{ais}")

    return asyncio.run(run())
