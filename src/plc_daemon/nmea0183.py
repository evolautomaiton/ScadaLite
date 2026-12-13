"""Driver NMEA 0183 (frasi di testo da GPS, bussole, ecoscandagli, anemometri, multiplexer…).

Sola lettura, in ascolto: da porta seriale (4800 bit/s standard, 38400 per AIS/alta velocità),
da client TCP (multiplexer, gateway Wi-Fi: tcp://192.168.1.20:10110) o in ascolto UDP (udp://:10110).
Il checksum (*hh) è verificato; le frasi con checksum errato sono scartate.

Indirizzi:
  RMC.lat         campo con nome della frase RMC, da qualunque talker (GP, GN, II…)
  GPRMC.lat       solo dal talker GP          RMC:7   7° campo grezzo (dopo l'identificativo)
  MWV/R.speed     vento apparente (R) / MWV/T vento vero; RPM/E1.rpm motore 1 (E) o asse (S)
  XDR/Barometer   valore del trasduttore XDR con quel nome (anche XDR/Barometer.unit, .type)
  PGRME:1         frase proprietaria (P…), campo grezzo
Latitudine e longitudine in gradi decimali (S e W negativi). Con stato «non valido»
(RMC/GLL = V, GGA qualità 0, MWV/ROT/RPM/XTE = V) i campi della frase sono BAD.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from functools import reduce
from typing import Any

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError
from scada_core.models import DataType, TagValue
from scada_core.registry import TagRegistry

from .ais import AisAddress, AisTracker, ais_tag_value, is_ais_address, parse_ais_address, tracker_from_settings
from .listening import ListeningTagSource, LineTransport, make_line_transport
from .polling import soft_coerce

# Campi con nome: (tipo, posizione 1-based dopo l'identificativo[, lettere negative]).
# num, int, str, valid (A = vero), lat/lon (valore + emisfero), signed (valore + direzione), time, date
FIELDS: dict[str, dict[str, tuple[Any, ...]]] = {
    "RMC": {"time": ("time", 1), "valid": ("valid", 2), "lat": ("lat", 3), "lon": ("lon", 5), "sog": ("num", 7),
            "cog": ("num", 8), "date": ("date", 9), "variation": ("signed", 10, "W")},
    "GGA": {"time": ("time", 1), "lat": ("lat", 2), "lon": ("lon", 4), "quality": ("int", 6), "satellites": ("int", 7),
            "hdop": ("num", 8), "altitude": ("num", 9), "geoid": ("num", 11)},
    "GLL": {"lat": ("lat", 1), "lon": ("lon", 3), "time": ("time", 5), "valid": ("valid", 6)},
    "VTG": {"cog": ("num", 1), "cog_mag": ("num", 3), "sog": ("num", 5), "sog_kmh": ("num", 7)},
    "HDG": {"heading": ("num", 1), "deviation": ("signed", 2, "W"), "variation": ("signed", 4, "W")},
    "HDT": {"heading": ("num", 1)},
    "HDM": {"heading": ("num", 1)},
    "THS": {"heading": ("num", 1), "mode": ("str", 2)},
    "ROT": {"rate": ("num", 1), "valid": ("valid", 2)},
    "RSA": {"rudder": ("num", 1), "rudder_port": ("num", 3)},
    "DPT": {"depth": ("num", 1), "offset": ("num", 2), "range": ("num", 3)},
    "DBT": {"depth_ft": ("num", 1), "depth": ("num", 3), "depth_fathom": ("num", 5)},
    "DBS": {"depth_ft": ("num", 1), "depth": ("num", 3), "depth_fathom": ("num", 5)},
    "DBK": {"depth_ft": ("num", 1), "depth": ("num", 3), "depth_fathom": ("num", 5)},
    "MTW": {"temperature": ("num", 1)},
    "MWV": {"angle": ("num", 1), "reference": ("str", 2), "speed": ("num", 3), "unit": ("str", 4), "valid": ("valid", 5)},
    "MWD": {"direction": ("num", 1), "direction_mag": ("num", 3), "speed": ("num", 5), "speed_ms": ("num", 7)},
    "VWR": {"angle": ("signed", 1, "L"), "speed": ("num", 3), "speed_ms": ("num", 5), "speed_kmh": ("num", 7)},
    "VHW": {"heading": ("num", 1), "heading_mag": ("num", 3), "stw": ("num", 5), "stw_kmh": ("num", 7)},
    "VLW": {"total": ("num", 1), "trip": ("num", 3)},
    "XTE": {"valid": ("valid", 1), "xte": ("signed", 3, "L"), "unit": ("str", 5)},
    "RPM": {"source": ("str", 1), "number": ("int", 2), "rpm": ("num", 3), "pitch": ("num", 4), "valid": ("valid", 5)},
    "XDR": {"type": ("str", 1), "value": ("num", 2), "unit": ("str", 3), "name": ("str", 4)},
    "MDA": {"pressure_inhg": ("num", 1), "pressure_bar": ("num", 3), "air_temp": ("num", 5), "water_temp": ("num", 7),
            "humidity": ("num", 9), "dew_point": ("num", 11), "wind_dir": ("num", 13), "wind_dir_mag": ("num", 15),
            "wind_speed": ("num", 17), "wind_speed_ms": ("num", 19)},
    "ZDA": {"time": ("time", 1), "day": ("int", 2), "month": ("int", 3), "year": ("int", 4)},
}
DESCRIPTIONS = {
    "RMC": "posizione, velocità e rotta (minimo raccomandato)", "GGA": "posizione e qualità del fix GPS",
    "GLL": "posizione", "VTG": "rotta e velocità sul fondo", "HDG": "prua con deviazione e variazione",
    "HDT": "prua vera", "HDM": "prua magnetica", "THS": "prua vera e modo", "ROT": "velocità di accostata [°/min]",
    "RSA": "angolo del timone", "DPT": "profondità [m]", "DBT": "profondità sotto il trasduttore",
    "DBS": "profondità sotto la superficie", "DBK": "profondità sotto la chiglia", "MTW": "temperatura dell'acqua [°C]",
    "MWV": "vento (R apparente, T vero)", "MWD": "direzione e velocità del vento vero", "VWR": "vento apparente",
    "VHW": "velocità sull'acqua e prua", "VLW": "distanza percorsa [nm]", "XTE": "errore di fuori rotta",
    "RPM": "giri motore (E) o asse (S)", "XDR": "trasduttori (pressione, temperatura, tensione…)",
    "MDA": "dati meteo", "ZDA": "data e ora UTC",
}
# Frasi con più varianti, distinte da un qualificatore dopo «/» (obbligatorio dove indicato).
QUALIFIED = {"MWV": True, "XDR": True, "RPM": False}
# Stato di validità: (campo, valore valido); "nonzero" = diverso da 0.
VALIDITY = {"RMC": (2, "A"), "GLL": (6, "A"), "GGA": (6, "nonzero"), "MWV": (5, "A"), "ROT": (2, "A"),
            "RPM": (5, "A"), "XTE": (1, "A")}
STATUS_FIELDS = {"valid", "quality", "time", "date"}
# Frasi da cui prendere i dati della nave propria: chiave AIS -> campo della frase.
OWN_SHIP = {
    "RMC": {"lat": "lat", "lon": "lon", "sog": "sog", "cog": "cog"},
    "GGA": {"lat": "lat", "lon": "lon"},
    "GLL": {"lat": "lat", "lon": "lon"},
    "VTG": {"cog": "cog", "sog": "sog"},
    "HDT": {"heading": "heading"},
}

_ADDRESS = re.compile(r"^\s*(?P<id>[A-Za-z]{3,6})(?:/(?P<qual>[^.:\s]+))?(?:\.(?P<name>[A-Za-z_]+)|:(?P<index>\d{1,2}))?\s*$")


class FieldError(ValueError):
    pass


@dataclass(frozen=True)
class SentenceAddress:
    sentence: str            # tipo (RMC) o frase proprietaria completa (PGRME)
    talker: str | None       # GP, II… (None = qualunque)
    qualifier: str | None = None
    field: str | None = None
    index: int | None = None

    @property
    def key(self) -> str:
        return self.sentence


def split_identifier(identifier: str) -> tuple[str | None, str]:
    """GPRMC → (GP, RMC); PGRME → (None, PGRME); RMC → (None, RMC)."""
    ident = identifier.upper()
    if ident.startswith("P") and len(ident) != 3:
        return None, ident
    if len(ident) == 3:
        return None, ident
    if len(ident) == 5:
        return ident[:2], ident[2:]
    raise ValueError(f"identificativo {identifier!r} non valido: tipo di frase (RMC), talker + tipo (GPRMC) o frase proprietaria (PGRME)")


def parse_address(text: str) -> SentenceAddress | AisAddress:
    if is_ais_address(text):
        return parse_ais_address(text)
    match = _ADDRESS.match(str(text))
    if not match:
        raise ValueError(f"indirizzo NMEA 0183 {text!r} non valido (es. RMC.lat, GPGGA.altitude, MWV/R.speed, XDR/Barometer, RMC:7)")
    talker, sentence = split_identifier(match["id"])
    qualifier, name = match["qual"], match["name"]
    index = int(match["index"]) if match["index"] else None
    if sentence == "XDR" and qualifier and name is None and index is None:
        name = "value"                                   # XDR/Barometer = valore del trasduttore
    if name is None and index is None:
        raise ValueError(f"indirizzo NMEA 0183 {text!r}: manca il campo (es. {sentence}.{next(iter(FIELDS.get(sentence, {'lat': 0})))} o {sentence}:1)")
    if index is not None and not 1 <= index <= 40:
        raise ValueError(f"indirizzo NMEA 0183 {text!r}: campo {index} fuori intervallo 1-40")
    if name is not None:
        name = name.lower()
        fields = FIELDS.get(sentence)
        if fields is None:
            raise ValueError(f"indirizzo NMEA 0183 {text!r}: la frase {sentence} non ha campi con nome, usare il numero del campo ({sentence}:1)")
        if name not in fields:
            raise ValueError(f"indirizzo NMEA 0183 {text!r}: campo {name!r} sconosciuto per {sentence} (disponibili: {', '.join(fields)})")
    if qualifier is not None and sentence not in QUALIFIED:
        raise ValueError(f"indirizzo NMEA 0183 {text!r}: la frase {sentence} non prevede il qualificatore /{qualifier}")
    if qualifier is None and QUALIFIED.get(sentence):
        hint = "MWV/R (apparente) o MWV/T (vero)" if sentence == "MWV" else "XDR/<nome del trasduttore>"
        raise ValueError(f"indirizzo NMEA 0183 {text!r}: serve il qualificatore, es. {hint}")
    return SentenceAddress(sentence, talker, qualifier.upper() if qualifier else None, name, index)


def validate_address(text: str) -> str:
    try:
        parse_address(text)
    except ValueError as exc:
        return str(exc)
    return ""


# ---- frasi -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Sentence:
    talker: str | None
    sentence: str
    fields: list[str]          # campi dopo l'identificativo

    @property
    def identifier(self) -> str:
        return (self.talker or "") + self.sentence


def checksum(body: str) -> int:
    return reduce(lambda acc, ch: acc ^ ord(ch), body, 0)


def parse_sentence(line: str, *, require_checksum: bool = False) -> Sentence:
    """Riga NMEA → Sentence; ValueError se non è una frase valida (checksum compreso)."""
    text = line.strip()
    start = max(text.find("$"), text.find("!"))     # eventuale prefisso (tag block, timestamp)
    if start < 0:
        raise ValueError("non è una frase NMEA (manca $ o !)")
    text = text[start:]
    body, star, given = text[1:].partition("*")
    if star:
        try:
            expected = int(given[:2], 16)
        except ValueError:
            raise ValueError(f"checksum {given[:2]!r} non valido") from None
        if checksum(body) != expected:
            raise ValueError(f"checksum errato ({given[:2]} invece di {checksum(body):02X})")
    elif require_checksum:
        raise ValueError("checksum mancante")
    parts = body.split(",")
    if not parts[0].isalpha():
        raise ValueError(f"identificativo {parts[0]!r} non valido")
    talker, sentence = split_identifier(parts[0])
    return Sentence(talker, sentence, parts[1:])


def _qualifiers(sentence: Sentence) -> list[tuple[str | None, list[str]]]:
    """Varianti della frase: (qualificatore, campi). XDR ne ha una per trasduttore."""
    f = sentence.fields
    if sentence.sentence == "MWV":
        return [((f[1] if len(f) > 1 else "").upper(), f)]
    if sentence.sentence == "RPM":
        return [((f[0] if f else "").upper() + (f[1] if len(f) > 1 else ""), f)]
    if sentence.sentence == "XDR":
        return [(f[i + 3].upper(), f[i:i + 4]) for i in range(0, len(f) - 3, 4)]
    return [(None, f)]


def _raw(fields: list[str], index: int) -> str:
    if index > len(fields):
        raise FieldError(f"la frase ha {len(fields)} campi: manca il campo {index}")
    value = fields[index - 1].strip()
    if value == "":
        raise FieldError(f"campo {index} vuoto")
    return value


def _number(fields: list[str], index: int) -> float:
    text = _raw(fields, index)
    try:
        return float(text)
    except ValueError:
        raise FieldError(f"campo {index} non numerico ({text!r})") from None


def _coordinate(fields: list[str], index: int, degree_digits: int) -> float:
    text = _raw(fields, index)
    hemisphere = _raw(fields, index + 1).upper()
    try:
        degrees = int(text[:degree_digits])
        minutes = float(text[degree_digits:])
    except ValueError:
        raise FieldError(f"coordinata {text!r} non valida") from None
    value = degrees + minutes / 60
    if hemisphere not in ("N", "S", "E", "W"):
        raise FieldError(f"emisfero {hemisphere!r} non valido")
    return round(-value if hemisphere in ("S", "W") else value, 8)


def decode_field(spec: tuple[Any, ...], fields: list[str]) -> Any:
    kind, index = spec[0], spec[1]
    if kind == "num":
        return _number(fields, index)
    if kind == "int":
        return int(_number(fields, index))
    if kind == "str":
        return _raw(fields, index)
    if kind == "valid":
        return _raw(fields, index).upper() == "A"
    if kind == "lat":
        return _coordinate(fields, index, 2)
    if kind == "lon":
        return _coordinate(fields, index, 3)
    if kind == "signed":
        value = _number(fields, index)
        direction = fields[index].strip().upper() if index < len(fields) else ""
        return -value if direction and direction in spec[2] else value
    if kind == "time":
        text = _raw(fields, index)
        if len(text) < 6 or not text[:6].isdigit():
            raise FieldError(f"ora {text!r} non valida")
        return f"{text[0:2]}:{text[2:4]}:{text[4:6]}"
    if kind == "date":
        text = _raw(fields, index)
        if len(text) != 6 or not text.isdigit():
            raise FieldError(f"data {text!r} non valida")
        year = int(text[4:6])
        return f"{2000 + year if year < 80 else 1900 + year}-{text[2:4]}-{text[0:2]}"
    raise FieldError(f"tipo di campo {kind!r} sconosciuto")


def invalid_reason(sentence: str, fields: list[str]) -> str:
    """Motivo per cui i dati della frase non sono validi ("" se validi)."""
    rule = VALIDITY.get(sentence)
    if rule is None:
        return ""
    index, expected = rule
    value = fields[index - 1].strip().upper() if index <= len(fields) else ""
    if expected == "nonzero":
        return "" if value not in ("", "0") else "fix GPS assente (qualità 0)"
    return "" if value == expected else f"dati non validi (stato {value or 'vuoto'})"


def raw_value(text: str, data_type: DataType) -> Any:
    """Campo grezzo convertito secondo il tipo del tag."""
    if data_type is DataType.STRING:
        return text
    if data_type is DataType.BOOL:
        upper = text.upper()
        if upper in ("A", "1", "Y", "T", "TRUE"):
            return True
        if upper in ("V", "0", "N", "F", "FALSE"):
            return False
        raise FieldError(f"{text!r} non è un valore booleano")
    try:
        return float(text)
    except ValueError:
        raise FieldError(f"{text!r} non numerico") from None


# ---- sorgente --------------------------------------------------------------------------------
class Nmea0183TagSource(ListeningTagSource):
    driver_label = "NMEA 0183"

    def __init__(self, registry: TagRegistry, transport: LineTransport, *, require_checksum: bool = False,
                 ais: AisTracker | None = None, **kwargs: Any) -> None:
        self.transport = transport
        self.ais = ais or AisTracker()
        self.require_checksum = require_checksum
        self.bad_sentences = 0
        self.last_problem = ""
        super().__init__(registry, **kwargs)
        self._by_sentence: dict[str, list[str]] = {}
        for name, address in self.addresses.items():
            if isinstance(address, SentenceAddress):
                self._by_sentence.setdefault(address.key, []).append(name)

    def parse(self, text: str) -> SentenceAddress | AisAddress:
        return parse_address(text)

    @classmethod
    def from_connection(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "Nmea0183TagSource":
        from scada_core.connections import driver_settings

        settings = driver_settings(config, spec)
        try:
            baudrate = int(settings.get("baudrate") or 4800)
        except (TypeError, ValueError):
            raise ConfigError(f"connessione {spec.name}: baudrate deve essere un intero (es. 4800)") from None
        checksum_mode = str(settings.get("checksum") or "optional").lower()
        if checksum_mode not in ("optional", "required"):
            raise ConfigError(f"connessione {spec.name}: checksum deve essere optional o required")
        from .marine_sim import SimulatedLines, is_simulated

        port = str(settings.get("port") or "")
        return cls(
            registry,
            SimulatedLines() if is_simulated(port) else make_line_transport(port, baudrate, spec.name, float(settings.get("timeout_s") or 5.0)),
            require_checksum=checksum_mode == "required",
            ais=tracker_from_settings(settings, spec.name),
            rx_timeout_ms=float(settings.get("rx_timeout_ms") if settings.get("rx_timeout_ms") not in (None, "") else 5000),
            name=spec.name,
            poll_ms=float(settings.get("poll_ms") or 500),
            timeout_s=float(settings.get("timeout_s") or 5.0),
            reconnect=settings.get("reconnect") or None,
        )

    @classmethod
    def simulated(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "Nmea0183TagSource":
        """Connessione con la simulazione di bordo al posto della porta (licenza DEMO)."""
        from scada_core.connections import ConnectionSpec

        return cls.from_connection(registry, config, ConnectionSpec(spec.name, spec.driver, spec.description,
                                                                    {**spec.settings, "port": "sim"}))

    def missing_text(self, name: str) -> str:
        address: SentenceAddress = self.addresses[name]
        ident = (address.talker or "") + address.sentence + (f"/{address.qualifier}" if address.qualifier else "")
        return f"nessuna frase {ident} ricevuta"

    async def _open_transport(self) -> None:
        await self.transport.open()

    async def _close_transport(self) -> None:
        await self.transport.close()

    async def _receive_once(self) -> None:
        line = await self.transport.readline(1.0)
        if line:
            self.feed(line)

    def feed(self, line: str) -> Sentence | None:
        """Elabora una riga ricevuta; restituisce la frase se valida."""
        try:
            sentence = parse_sentence(line, require_checksum=self.require_checksum)
        except ValueError as exc:
            if line.lstrip()[:1] in ("$", "!"):
                self.bad_sentences += 1
                self.last_problem = str(exc)
            return None
        self._received()
        if sentence.sentence in ("VDM", "VDO"):
            self.ais.feed_vdm(sentence.fields, own=sentence.sentence == "VDO")
        elif sentence.sentence in OWN_SHIP:
            self._own_ship(sentence)
        names = self._by_sentence.get(sentence.sentence)
        if names:
            self._dispatch_sentence(sentence, names)
        return sentence

    def _own_ship(self, sentence: Sentence) -> None:
        """Posizione, rotta e velocità della nave propria (per distanza e CPA dei bersagli AIS)."""
        kind, f = sentence.sentence, sentence.fields
        if invalid_reason(kind, f):
            return
        values: dict[str, Any] = {}
        for key, field_name in OWN_SHIP[kind].items():
            try:
                values[key] = decode_field(FIELDS[kind][field_name], f)
            except FieldError:
                pass
        if values:
            self.ais.update_own(**values)

    def _computed(self, name: str, address: Any) -> TagValue | None:
        if isinstance(address, AisAddress):
            return ais_tag_value(self.ais, self.registry.get(name), address)
        return None

    def _dispatch_sentence(self, sentence: Sentence, names: list[str]) -> None:
        variants = _qualifiers(sentence)
        for name in names:
            address: SentenceAddress = self.addresses[name]
            if address.talker and address.talker != sentence.talker:
                continue
            for qualifier, fields in variants:
                if address.qualifier is not None and address.qualifier != qualifier:
                    continue
                self._update(name, self._value(name, address, sentence.sentence, fields))
                break

    def _value(self, name: str, address: SentenceAddress, sentence: str, fields: list[str]) -> TagValue:
        definition = self.registry.get(name)
        try:
            if address.index is not None:
                value = raw_value(_raw(fields, address.index), definition.data_type)
            else:
                assert address.field is not None
                if address.field not in STATUS_FIELDS and (reason := invalid_reason(sentence, fields)):
                    return TagValue.bad(name, reason)
                value = decode_field(FIELDS[sentence][address.field], fields)
        except FieldError as exc:
            return TagValue.bad(name, str(exc))
        return TagValue(name, soft_coerce(definition, value))


# ---- prova di connessione -----------------------------------------------------------------------
def probe_connection(config: ConfigFile, spec: Any, listen_s: float = 2.0) -> str:
    """Ascolta per due secondi ed elenca le frasi ricevute."""
    source = Nmea0183TagSource.from_connection(TagRegistry(), config, spec)

    async def run() -> str:
        await source.transport.open()
        seen: dict[str, int] = {}
        lines = 0
        try:
            deadline = time.monotonic() + listen_s
            while (remaining := deadline - time.monotonic()) > 0:
                line = await source.transport.readline(remaining)
                if line is None:
                    continue
                lines += 1
                sentence = source.feed(line)
                if sentence is not None:
                    seen[sentence.identifier] = seen.get(sentence.identifier, 0) + 1
        finally:
            await source.transport.close()
        where = source.transport.describe()
        if not seen:
            if lines:
                return f"{where} aperto: {lines} righe in {listen_s:.0f} s ma nessuna frase NMEA valida ({source.last_problem or 'velocità errata?'})"
            return f"{where} aperto, nessun dato ricevuto in {listen_s:.0f} s"
        shown = ", ".join(sorted(seen)[:16]) + (" …" if len(seen) > 16 else "")
        bad = f"; {source.bad_sentences} scartate ({source.last_problem})" if source.bad_sentences else ""
        ais = f"; {len(source.ais.targets)} bersagli AIS" if source.ais.targets else ""
        return f"{where} aperto: {sum(seen.values())} frasi in {listen_s:.0f} s — {shown}{bad}{ais}"

    return asyncio.run(run())
