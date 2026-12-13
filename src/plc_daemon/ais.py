"""Decodifica AIS e tabella dei bersagli, comune ai driver NMEA 0183 (!AIVDM/!AIVDO) e NMEA 2000
(PGN 129038, 129039, 129041, 129794, 129809, 129810).

Indirizzi dei tag (in entrambi i driver):
  AIS/247123456.sog      campo del bersaglio con quell'MMSI
  AIS/NEAREST.name       bersaglio più vicino (NEAREST2, NEAREST3… i successivi)
  AIS/CPA.cpa            bersaglio con il CPA minore tra quelli in avvicinamento (CPA2… i successivi)
  AIS/OWN.lat            nave propria (posizione da GPS o da !AIVDO)
  AIS.count              numero di bersagli ricevuti negli ultimi `ais_timeout_min` minuti
  AIS.targets            elenco in JSON (tag String) dei 100 bersagli più vicini e della nave propria,
                         per l'oggetto HMI «Bersagli AIS»; da non registrare nello storico
Campi: mmsi, name, callsign, imo, class (A, B, AtoN, base), ship_type, ship_type_text, nav_status,
nav_status_text, lat, lon, sog [kn], cog, heading [°], rot [°/min], length, beam, draught [m],
destination, age [s], distance [nm], bearing [°], cpa [nm], tcpa [min].
Distanza, rilevamento, CPA e TCPA richiedono la posizione propria (e per CPA/TCPA rotta e velocità).
"""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass, fields
from typing import Any, Callable

NM_EARTH_RADIUS = 3440.065
MAX_TARGETS = 2000
SNAPSHOT_TARGETS = 100

NAV_STATUS = {
    0: "in navigazione a motore", 1: "all'ancora", 2: "non governabile", 3: "manovrabilità limitata",
    4: "condizionata dal pescaggio", 5: "ormeggiata", 6: "incagliata", 7: "in pesca", 8: "in navigazione a vela",
    11: "rimorchio a poppavia", 12: "rimorchio a spinta", 14: "AIS-SART / emergenza", 15: "non definito",
}


def ship_type_text(code: int | None) -> str:
    if code is None:
        return ""
    specific = {30: "pesca", 31: "rimorchio", 32: "rimorchio lungo", 33: "dragaggio", 34: "attività subacquee",
                35: "militare", 36: "vela", 37: "diporto", 50: "pilota", 51: "soccorso (SAR)", 52: "rimorchiatore",
                53: "tender portuale", 54: "antinquinamento", 55: "forze dell'ordine", 58: "trasporto sanitario"}
    if code in specific:
        return specific[code]
    groups = {2: "WIG", 4: "unità veloce (HSC)", 6: "passeggeri", 7: "carico", 8: "cisterna", 9: "altro"}
    return groups.get(code // 10, "non specificato")


FIELDS = ("mmsi", "name", "callsign", "imo", "class", "ship_type", "ship_type_text", "nav_status", "nav_status_text",
          "lat", "lon", "sog", "cog", "heading", "rot", "length", "beam", "draught", "destination",
          "age", "distance", "bearing", "cpa", "tcpa")
OWN_FIELDS = ("mmsi", "lat", "lon", "sog", "cog", "heading", "age")
_SELECTOR = re.compile(r"^(?:(?P<mmsi>\d{9})|(?P<rank>NEAREST|CPA)(?P<n>\d{0,2})|(?P<own>OWN))$")
_PREFIX = re.compile(r"^\s*AIS\s*[/.]", re.IGNORECASE)
_ADDRESS = re.compile(r"^\s*AIS(?:/(?P<sel>[A-Za-z0-9]+))?\.(?P<field>[A-Za-z_]+)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class AisAddress:
    field: str
    mmsi: int | None = None
    rank: str = ""             # nearest | cpa | own | count
    index: int = 1


def is_ais_address(text: str) -> bool:
    return bool(_PREFIX.match(str(text)))


def parse_ais_address(text: str) -> AisAddress:
    match = _ADDRESS.match(str(text))
    if not match:
        raise ValueError(f"indirizzo AIS {text!r} non valido (es. AIS/NEAREST.distance, AIS/247123456.sog, AIS/CPA.cpa, AIS.count)")
    name = match["field"].lower()
    selector = (match["sel"] or "").upper()
    if not selector:
        if name not in ("count", "targets"):
            raise ValueError(f"indirizzo AIS {text!r}: senza bersaglio ci sono solo AIS.count e AIS.targets; per un bersaglio"
                             f" AIS/<MMSI>.{name}, AIS/NEAREST.{name} o AIS/CPA.{name}")
        return AisAddress(name, rank=name)
    sel = _SELECTOR.match(selector)
    if not sel:
        raise ValueError(f"indirizzo AIS {text!r}: bersaglio {selector!r} non valido (MMSI di 9 cifre, NEAREST, NEAREST2…, CPA, CPA2…, OWN)")
    allowed = OWN_FIELDS if sel["own"] else FIELDS
    if name not in allowed:
        raise ValueError(f"indirizzo AIS {text!r}: campo {name!r} sconosciuto (disponibili: {', '.join(allowed)})")
    if sel["own"]:
        return AisAddress(name, rank="own")
    if sel["mmsi"]:
        return AisAddress(name, int(sel["mmsi"]))
    index = int(sel["n"] or 1)
    if not 1 <= index <= 50:
        raise ValueError(f"indirizzo AIS {text!r}: posizione {index} fuori intervallo 1-50")
    return AisAddress(name, rank=sel["rank"].lower(), index=index)


# ---- bersagli -------------------------------------------------------------------------------------
@dataclass
class Target:
    mmsi: int
    cls: str = ""
    name: str | None = None
    callsign: str | None = None
    imo: int | None = None
    ship_type: int | None = None
    nav_status: int | None = None
    lat: float | None = None
    lon: float | None = None
    sog: float | None = None
    cog: float | None = None
    heading: float | None = None
    rot: float | None = None
    length: float | None = None
    beam: float | None = None
    draught: float | None = None
    destination: str | None = None
    last: float = 0.0

    def update(self, **values: Any) -> None:
        known = {f.name for f in fields(self)}
        for key, value in values.items():
            if key in known and value is not None:
                setattr(self, key, value)


@dataclass
class OwnShip:
    mmsi: int | None = None
    lat: float | None = None
    lon: float | None = None
    sog: float | None = None
    cog: float | None = None
    heading: float | None = None
    last: float = 0.0


def distance_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    """Distanza [nm] e rilevamento vero [°] da 1 a 2 (ortodromia)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    distance = 2 * NM_EARTH_RADIUS * math.asin(min(1.0, math.sqrt(a)))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return distance, math.degrees(math.atan2(y, x)) % 360


def cpa_tcpa(own: OwnShip, target: Target) -> tuple[float, float]:
    """CPA [nm] e TCPA [min] con moto rettilineo uniforme; TCPA negativo = già passato
    (allora il CPA è la distanza attuale)."""
    assert own.lat is not None and own.lon is not None and target.lat is not None and target.lon is not None
    scale = math.cos(math.radians(own.lat))
    px, py = (target.lon - own.lon) * 60 * scale, (target.lat - own.lat) * 60
    vx = (target.sog or 0) * math.sin(math.radians(target.cog or 0)) - (own.sog or 0) * math.sin(math.radians(own.cog or 0))
    vy = (target.sog or 0) * math.cos(math.radians(target.cog or 0)) - (own.sog or 0) * math.cos(math.radians(own.cog or 0))
    speed2 = vx * vx + vy * vy
    if speed2 < 1e-9:
        return math.hypot(px, py), 0.0
    t = -(px * vx + py * vy) / speed2           # ore
    when = max(t, 0.0)
    return math.hypot(px + vx * when, py + vy * when), t * 60


class AisUnavailable(ValueError):
    pass


class AisTracker:
    def __init__(self, timeout_min: float = 10.0, cpa_horizon_min: float = 60.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.timeout_s = max(1.0, float(timeout_min) * 60)
        self.cpa_horizon_min = float(cpa_horizon_min)
        self.clock = clock
        self.targets: dict[int, Target] = {}
        self.own = OwnShip()
        self.messages = 0
        self._parts: dict[tuple[str, str, int], tuple[list[str | None], float]] = {}

    # ---- aggiornamenti ----
    def update_target(self, mmsi: int, cls: str, **values: Any) -> None:
        if not 0 < mmsi < 1_000_000_000:
            return
        if self.own.mmsi == mmsi:
            return
        target = self.targets.get(mmsi)
        if target is None:
            if len(self.targets) >= MAX_TARGETS:
                self.prune(force=True)
            target = self.targets[mmsi] = Target(mmsi)
        if cls:
            target.cls = cls
        target.update(**values)
        target.last = self.clock()
        self.messages += 1

    def update_own(self, **values: Any) -> None:
        for key, value in values.items():
            if value is not None:
                setattr(self.own, key, value)
        self.own.last = self.clock()
        if self.own.mmsi is not None:
            self.targets.pop(self.own.mmsi, None)

    def prune(self, force: bool = False) -> None:
        now = self.clock()
        for mmsi in [m for m, t in self.targets.items() if now - t.last > self.timeout_s]:
            del self.targets[mmsi]
        if force and len(self.targets) >= MAX_TARGETS:
            for target in sorted(self.targets.values(), key=lambda t: t.last)[: MAX_TARGETS // 10]:
                del self.targets[target.mmsi]

    # ---- lettura ----
    def live(self) -> list[Target]:
        now = self.clock()
        return [t for t in self.targets.values() if now - t.last <= self.timeout_s]

    def _own_position(self) -> tuple[float, float]:
        if self.own.lat is None or self.own.lon is None or self.clock() - self.own.last > self.timeout_s:
            raise AisUnavailable("posizione propria non disponibile (serve un GPS sulla stessa connessione)")
        return self.own.lat, self.own.lon

    def _ranked(self, rank: str) -> list[Target]:
        lat, lon = self._own_position()
        moving = [t for t in self.live() if t.lat is not None and t.lon is not None]
        if rank == "nearest":
            return sorted(moving, key=lambda t: distance_bearing(lat, lon, t.lat, t.lon)[0])  # type: ignore[arg-type]
        if self.own.sog is None or self.own.cog is None:
            raise AisUnavailable("rotta e velocità proprie non disponibili")
        scored = []
        for target in moving:
            if target.sog is None or target.cog is None:
                continue
            cpa, tcpa = cpa_tcpa(self.own, target)
            if 0 <= tcpa <= self.cpa_horizon_min:
                scored.append((cpa, tcpa, target))
        return [t for _, _, t in sorted(scored, key=lambda s: (s[0], s[1]))]

    def value(self, address: AisAddress) -> Any:
        if address.rank == "count":
            return len(self.live())
        if address.rank == "targets":
            return self.snapshot()
        if address.rank == "own":
            return self._own_value(address.field)
        if address.mmsi is not None:
            target = self.targets.get(address.mmsi)
            if target is None or self.clock() - target.last > self.timeout_s:
                raise AisUnavailable(f"bersaglio {address.mmsi} non ricevuto")
        else:
            ranked = self._ranked(address.rank)
            if len(ranked) < address.index:
                what = "bersagli" if address.rank == "nearest" else "bersagli in avvicinamento"
                raise AisUnavailable(f"nessun {address.index}° bersaglio ({len(ranked)} {what})")
            target = ranked[address.index - 1]
        return self.target_value(target, address.field)

    def snapshot(self, limit: int = SNAPSHOT_TARGETS) -> str:
        """Nave propria e bersagli più vicini in JSON compatto (per l'oggetto HMI «Bersagli AIS»).
        Senza posizione propria: i bersagli più recenti, senza distanza né CPA."""
        own_ok = (self.own.lat is not None and self.own.lon is not None and self.clock() - self.own.last <= self.timeout_s)
        own = None
        if own_ok:
            own = _compact({"mmsi": self.own.mmsi, "lat": _r(self.own.lat, 6), "lon": _r(self.own.lon, 6), "sog": _r(self.own.sog, 1),
                            "cog": _r(self.own.cog, 1), "hdg": _r(self.own.heading, 1)})
        rows = []
        for target in self.live():
            row: dict[str, Any] = {
                "mmsi": target.mmsi, "name": target.name, "cls": target.cls, "type": target.ship_type,
                "type_text": ship_type_text(target.ship_type) or None, "status": target.nav_status,
                "status_text": NAV_STATUS.get(target.nav_status, "riservato") if target.nav_status is not None else None,
                "lat": _r(target.lat, 6), "lon": _r(target.lon, 6), "sog": _r(target.sog, 1), "cog": _r(target.cog, 1),
                "hdg": _r(target.heading, 1), "len": target.length, "beam": target.beam, "dest": target.destination,
                "callsign": target.callsign,
            }
            if own_ok and target.lat is not None and target.lon is not None:
                distance, bearing = distance_bearing(self.own.lat, self.own.lon, target.lat, target.lon)  # type: ignore[arg-type]
                row["dist"], row["brg"] = round(distance, 3), round(bearing, 1)
                if None not in (self.own.sog, self.own.cog, target.sog, target.cog):
                    cpa, tcpa = cpa_tcpa(self.own, target)
                    row["cpa"], row["tcpa"] = round(cpa, 3), round(tcpa, 1)
            rows.append((row.get("dist", math.inf), -target.last, _compact(row)))
        rows.sort(key=lambda r: (r[0], r[1]))
        return json.dumps({"own": own, "targets": [r[2] for r in rows[:limit]], "total": len(rows)},
                          separators=(",", ":"), ensure_ascii=False)

    def _own_value(self, name: str) -> Any:
        if name == "age":
            if not self.own.last:
                raise AisUnavailable("nessun dato della nave propria")
            return round(self.clock() - self.own.last, 1)
        value = getattr(self.own, name)
        if value is None:
            raise AisUnavailable(f"{name} della nave propria non disponibile")
        return value

    def target_value(self, target: Target, name: str) -> Any:
        if name == "class":
            return target.cls
        if name == "age":
            return round(self.clock() - target.last, 1)
        if name == "ship_type_text":
            return ship_type_text(target.ship_type) if target.ship_type is not None else self._missing(name)
        if name == "nav_status_text":
            return NAV_STATUS.get(target.nav_status, "riservato") if target.nav_status is not None else self._missing(name)
        if name in ("distance", "bearing", "cpa", "tcpa"):
            if target.lat is None or target.lon is None:
                raise AisUnavailable("posizione del bersaglio non ancora ricevuta")
            lat, lon = self._own_position()
            if name in ("distance", "bearing"):
                distance, bearing = distance_bearing(lat, lon, target.lat, target.lon)
                return round(distance if name == "distance" else bearing, 3 if name == "distance" else 1)
            if self.own.sog is None or self.own.cog is None:
                raise AisUnavailable("rotta e velocità proprie non disponibili")
            if target.sog is None or target.cog is None:
                raise AisUnavailable("rotta e velocità del bersaglio non disponibili")
            cpa, tcpa = cpa_tcpa(self.own, target)
            return round(cpa, 3) if name == "cpa" else round(tcpa, 1)
        value = getattr(target, name)
        return self._missing(name) if value is None else value

    @staticmethod
    def _missing(name: str) -> Any:
        raise AisUnavailable(f"{name} non ancora ricevuto")

    # ---- NMEA 0183: !AIVDM / !AIVDO ----
    def feed_vdm(self, fields_: list[str], own: bool = False) -> bool:
        """Campi di una frase VDM/VDO (dopo l'identificativo). True se un messaggio è stato decodificato."""
        if len(fields_) < 6:
            return False
        try:
            count, number = int(fields_[0]), int(fields_[1])
        except ValueError:
            return False
        sequence, channel, payload = fields_[2], fields_[3], fields_[4]
        try:
            fill = int(fields_[5][:1] or 0)
        except ValueError:
            fill = 0
        if count > 1:
            key = (sequence, channel, count)
            now = self.clock()
            parts, started = self._parts.get(key, ([None] * count, now))
            if number == 1 or now - started > 10:
                parts, started = [None] * count, now
            if not 1 <= number <= count:
                return False
            parts[number - 1] = payload
            self._parts[key] = (parts, started)
            if any(p is None for p in parts):
                return False
            del self._parts[key]
            payload = "".join(p for p in parts if p is not None)
        try:
            bits = armored_bits(payload, fill)
        except ValueError:
            return False
        return self.decode_message(bits, own)

    def decode_message(self, bits: str, own: bool = False) -> bool:
        if len(bits) < 38:
            return False
        kind = _uint(bits, 0, 6)
        mmsi = _uint(bits, 8, 30)
        decoded = decode_ais(kind, bits)
        if decoded is None:
            return False
        cls, values = decoded
        if own:
            self.update_own(mmsi=mmsi, **{k: values.get(k) for k in ("lat", "lon", "sog", "cog", "heading")})
        else:
            self.update_target(mmsi, cls, **values)
        return True

    # ---- NMEA 2000 ----
    def feed_n2k(self, pgn: int, payload: bytes) -> bool:
        decoded = decode_n2k_ais(pgn, payload)
        if decoded is None:
            return False
        mmsi, cls, values = decoded
        self.update_target(mmsi, cls, **values)
        return True


def ais_tag_value(tracker: AisTracker, definition: Any, address: AisAddress) -> Any:
    """TagValue di un tag AIS (BAD con il motivo se il dato non è disponibile)."""
    from scada_core.models import TagValue

    from .polling import soft_coerce

    try:
        value = tracker.value(address)
    except AisUnavailable as exc:
        return TagValue.bad(definition.name, str(exc))
    return TagValue(definition.name, soft_coerce(definition, value))


def tracker_from_settings(settings: dict[str, Any], name: str) -> AisTracker:
    from scada_core.errors import ConfigError

    try:
        timeout = float(settings.get("ais_timeout_min") or 10)
        horizon = float(settings.get("cpa_horizon_min") or 60)
    except (TypeError, ValueError):
        raise ConfigError(f"connessione {name}: ais_timeout_min e cpa_horizon_min devono essere numeri") from None
    return AisTracker(timeout, horizon)


def _r(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def _compact(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if v is not None and v != ""}


# ---- bit AIS (NMEA 0183) ---------------------------------------------------------------------------
def armored_bits(payload: str, fill: int = 0) -> str:
    out = []
    for ch in payload:
        value = ord(ch) - 48
        if value > 40:
            value -= 8
        if not 0 <= value < 64:
            raise ValueError(f"carattere AIS {ch!r} non valido")
        out.append(format(value, "06b"))
    bits = "".join(out)
    return bits[: len(bits) - fill] if 0 < fill < 6 else bits


def _uint(bits: str, start: int, length: int) -> int:
    chunk = bits[start:start + length]
    if len(chunk) < length:
        raise IndexError
    return int(chunk, 2)


def _int(bits: str, start: int, length: int) -> int:
    value = _uint(bits, start, length)
    return value - (1 << length) if value >> (length - 1) else value


def _text(bits: str, start: int, length: int) -> str | None:
    chunk = bits[start:start + length]
    chars = []
    for i in range(0, len(chunk) - 5, 6):
        value = int(chunk[i:i + 6], 2)
        chars.append(chr(value + 64) if value < 32 else chr(value))
    text = "".join(chars).split("@", 1)[0].strip()
    return text or None


def _position(bits: str, lon_at: int, lat_at: int, lon_bits: int = 28, lat_bits: int = 27, scale: float = 600000.0) -> dict[str, Any]:
    lon, lat = _int(bits, lon_at, lon_bits) / scale, _int(bits, lat_at, lat_bits) / scale
    if abs(lon) > 180 or abs(lat) > 90:       # 181 / 91 = non disponibile
        return {}
    return {"lat": round(lat, 7), "lon": round(lon, 7)}


def _speed_course(bits: str, sog_at: int, cog_at: int, heading_at: int | None) -> dict[str, Any]:
    values: dict[str, Any] = {}
    sog = _uint(bits, sog_at, 10)
    if sog != 1023:
        values["sog"] = sog / 10
    cog = _uint(bits, cog_at, 12)
    if cog < 3600:
        values["cog"] = cog / 10
    if heading_at is not None:
        heading = _uint(bits, heading_at, 9)
        if heading < 360:
            values["heading"] = float(heading)
    return values


def _dimensions(bits: str, at: int) -> dict[str, Any]:
    bow, stern, port, starboard = _uint(bits, at, 9), _uint(bits, at + 9, 9), _uint(bits, at + 18, 6), _uint(bits, at + 24, 6)
    values: dict[str, Any] = {}
    if bow + stern:
        values["length"] = float(bow + stern)
    if port + starboard:
        values["beam"] = float(port + starboard)
    return values


def decode_ais(kind: int, bits: str) -> tuple[str, dict[str, Any]] | None:
    """(classe, valori) di un messaggio AIS; None se il tipo non è gestito o è troppo corto."""
    try:
        if kind in (1, 2, 3):
            values = {"nav_status": _uint(bits, 38, 4), **_position(bits, 61, 89), **_speed_course(bits, 50, 116, 128)}
            rot = _int(bits, 42, 8)
            if rot == 0:
                values["rot"] = 0.0
            elif abs(rot) < 127:
                values["rot"] = round(math.copysign((rot / 4.733) ** 2, rot), 1)
            return "A", values
        if kind == 4:
            return "base", _position(bits, 79, 107)
        if kind == 5:
            values = {"imo": _uint(bits, 40, 30) or None, "callsign": _text(bits, 70, 42), "name": _text(bits, 112, 120),
                      "ship_type": _uint(bits, 232, 8), **_dimensions(bits, 240), "destination": _text(bits, 302, 120)}
            draught = _uint(bits, 294, 8)
            if draught:
                values["draught"] = draught / 10
            return "A", values
        if kind in (18, 19):
            values = {**_position(bits, 57, 85), **_speed_course(bits, 46, 112, 124)}
            if kind == 19:
                values.update(name=_text(bits, 143, 120), ship_type=_uint(bits, 263, 8), **_dimensions(bits, 271))
            return "B", values
        if kind == 21:
            return "AtoN", {"name": _text(bits, 43, 120), **_position(bits, 164, 192), **_dimensions(bits, 219)}
        if kind == 24:
            part = _uint(bits, 38, 2)
            if part == 0:
                return "B", {"name": _text(bits, 40, 120)}
            if part == 1:
                return "B", {"ship_type": _uint(bits, 40, 8), "callsign": _text(bits, 90, 42), **_dimensions(bits, 132)}
            return None
        if kind == 27:
            values = {"nav_status": _uint(bits, 40, 4), **_position(bits, 44, 62, 18, 17, 600.0)}
            sog, cog = _uint(bits, 79, 6), _uint(bits, 85, 9)
            if sog != 63:
                values["sog"] = float(sog)
            if cog != 511:
                values["cog"] = float(cog)
            return "A", values
    except (IndexError, ValueError):
        return None
    return None


# ---- PGN AIS (NMEA 2000) -------------------------------------------------------------------------
def _n2k_text(raw: bytes) -> str | None:
    text = raw.split(b"\x00", 1)[0].decode("latin-1").replace("@", " ").strip()
    return text or None


def _n2k_int(payload: bytes, at: int, size: int, signed: bool) -> int | None:
    if len(payload) < at + size:
        return None
    value = int.from_bytes(payload[at:at + size], "little", signed=signed)
    top = (1 << (size * 8 - 1)) - 1 if signed else (1 << (size * 8)) - 1
    return None if value in (top, top - 1) else value


def _n2k_scaled(payload: bytes, at: int, size: int, signed: bool, resolution: float) -> float | None:
    value = _n2k_int(payload, at, size, signed)
    return None if value is None else value * resolution


def _n2k_position(payload: bytes, at: int) -> dict[str, Any]:
    lon, lat = _n2k_scaled(payload, at, 4, True, 1e-7), _n2k_scaled(payload, at + 4, 4, True, 1e-7)
    if lon is None or lat is None or abs(lon) > 180 or abs(lat) > 90:
        return {}
    return {"lat": round(lat, 7), "lon": round(lon, 7)}


def _n2k_motion(payload: bytes, cog_at: int, sog_at: int, heading_at: int | None) -> dict[str, Any]:
    values: dict[str, Any] = {}
    cog = _n2k_scaled(payload, cog_at, 2, False, 1e-4)
    if cog is not None:
        values["cog"] = round(math.degrees(cog) % 360, 1)
    sog = _n2k_scaled(payload, sog_at, 2, False, 0.01)
    if sog is not None:
        values["sog"] = round(sog * 3600 / 1852, 2)
    if heading_at is not None:
        heading = _n2k_scaled(payload, heading_at, 2, False, 1e-4)
        if heading is not None:
            values["heading"] = round(math.degrees(heading) % 360, 1)
    return values


def _n2k_size(payload: bytes, length_at: int, beam_at: int) -> dict[str, Any]:
    values: dict[str, Any] = {}
    length, beam = _n2k_scaled(payload, length_at, 2, False, 0.1), _n2k_scaled(payload, beam_at, 2, False, 0.1)
    if length:
        values["length"] = round(length, 1)
    if beam:
        values["beam"] = round(beam, 1)
    return values


AIS_PGNS = (129038, 129039, 129041, 129794, 129809, 129810)


def decode_n2k_ais(pgn: int, payload: bytes) -> tuple[int, str, dict[str, Any]] | None:
    """(MMSI, classe, valori) da un PGN AIS; None se non gestito o incompleto."""
    mmsi = _n2k_int(payload, 1, 4, False)
    if mmsi is None:
        return None
    if pgn == 129038 and len(payload) >= 26:
        values = {**_n2k_position(payload, 5), **_n2k_motion(payload, 14, 16, 21)}
        rot = _n2k_scaled(payload, 23, 2, True, 3.125e-5)
        if rot is not None:
            values["rot"] = round(math.degrees(rot) * 60, 1)
        values["nav_status"] = payload[25] & 0x0F
        return mmsi, "A", values
    if pgn == 129039 and len(payload) >= 23:
        return mmsi, "B", {**_n2k_position(payload, 5), **_n2k_motion(payload, 14, 16, 21)}
    if pgn == 129041 and len(payload) >= 13:
        values = _n2k_position(payload, 5)
        if len(payload) >= 28 and payload[26] >= 2:      # nome: stringa a lunghezza variabile (lunghezza, codifica, testo)
            raw = payload[28:26 + payload[26]]
            values["name"] = (raw.decode("utf-16-le", "replace") if payload[27] == 0 else _n2k_text(raw)) or None
        return mmsi, "AtoN", values
    if pgn == 129794 and len(payload) >= 73:
        imo = _n2k_int(payload, 5, 4, False)
        values = {"imo": imo or None, "callsign": _n2k_text(payload[9:16]), "name": _n2k_text(payload[16:36]),
                  "ship_type": payload[36], **_n2k_size(payload, 37, 39), "destination": _n2k_text(payload[53:73])}
        draught = _n2k_scaled(payload, 51, 2, False, 0.01)
        if draught:
            values["draught"] = round(draught, 2)
        return mmsi, "A", values
    if pgn == 129809 and len(payload) >= 25:
        return mmsi, "B", {"name": _n2k_text(payload[5:25])}
    if pgn == 129810 and len(payload) >= 24:
        return mmsi, "B", {"ship_type": payload[5], "callsign": _n2k_text(payload[13:20]), **_n2k_size(payload, 20, 22)}
    return None



# ---- codifica (simulazione e prove) ------------------------------------------------------------------
def _bits(value: int, length: int) -> str:
    return format(value & ((1 << length) - 1), f"0{length}b")


def _text_bits(text: str | None, chars: int) -> str:
    out = []
    for ch in (text or "").upper()[:chars].ljust(chars, "@"):
        code = ord(ch)
        value = code - 64 if 64 <= code < 96 else code if 32 <= code < 64 else 0
        out.append(_bits(value, 6))
    return "".join(out)


def _lonlat_bits(lat: float | None, lon: float | None) -> str:
    return _bits(round((181 if lon is None else lon) * 600000), 28) + _bits(round((91 if lat is None else lat) * 600000), 27)


def _motion_bits(sog: float | None, cog: float | None) -> tuple[str, str]:
    return _bits(1023 if sog is None else round(sog * 10), 10), _bits(3600 if cog is None else round(cog * 10) % 3600, 12)


def _dims_bits(length: float | None, beam: float | None) -> str:
    bow = round((length or 0) * 0.6)
    port = round((beam or 0) / 2)
    return _bits(bow, 9) + _bits(round(length or 0) - bow, 9) + _bits(port, 6) + _bits(round(beam or 0) - port, 6)


def encode_position_a(mmsi: int, lat: float | None, lon: float | None, sog: float | None, cog: float | None,
                      heading: float | None = None, status: int = 0, rot: float | None = 0.0) -> str:
    """Messaggio AIS tipo 1 (posizione classe A), come stringa di bit."""
    sog_bits, cog_bits = _motion_bits(sog, cog)
    rot_raw = -128 if rot is None else int(math.copysign(min(126, round(4.733 * math.sqrt(abs(rot)))), rot))
    return ("".join((_bits(1, 6), _bits(0, 2), _bits(mmsi, 30), _bits(status, 4), _bits(rot_raw, 8), sog_bits, "1"))
            + _lonlat_bits(lat, lon) + cog_bits + _bits(511 if heading is None else round(heading) % 360, 9)
            + _bits(60, 6) + _bits(0, 25))


def encode_position_b(mmsi: int, lat: float | None, lon: float | None, sog: float | None, cog: float | None,
                      heading: float | None = None) -> str:
    """Messaggio AIS tipo 18 (posizione classe B)."""
    sog_bits, cog_bits = _motion_bits(sog, cog)
    return ("".join((_bits(18, 6), _bits(0, 2), _bits(mmsi, 30), _bits(0, 8), sog_bits, "1")) + _lonlat_bits(lat, lon)
            + cog_bits + _bits(511 if heading is None else round(heading) % 360, 9) + _bits(60, 6) + _bits(0, 28))


def encode_static_a(mmsi: int, name: str, callsign: str = "", ship_type: int = 0, length: float | None = None,
                    beam: float | None = None, draught: float | None = None, destination: str = "", imo: int = 0) -> str:
    """Messaggio AIS tipo 5 (dati statici e di viaggio, 424 bit)."""
    return ("".join((_bits(5, 6), _bits(0, 2), _bits(mmsi, 30), _bits(0, 2), _bits(imo, 30), _text_bits(callsign, 7),
                     _text_bits(name, 20), _bits(ship_type, 8), _dims_bits(length, beam), _bits(1, 4), _bits(0, 20),
                     _bits(round((draught or 0) * 10), 8), _text_bits(destination, 20), "0", "0")))


def encode_static_b(mmsi: int, part: int, name: str = "", ship_type: int = 0, callsign: str = "",
                    length: float | None = None, beam: float | None = None) -> str:
    """Messaggio AIS tipo 24, parte A (nome) o B (tipo, nominativo, dimensioni)."""
    head = _bits(24, 6) + _bits(0, 2) + _bits(mmsi, 30) + _bits(part, 2)
    if part == 0:
        return head + _text_bits(name, 20)
    return head + _bits(ship_type, 8) + _bits(0, 42) + _text_bits(callsign, 7) + _dims_bits(length, beam) + _bits(0, 6)


def encode_aton(mmsi: int, name: str, lat: float, lon: float, aid_type: int = 1) -> str:
    """Messaggio AIS tipo 21 (ausilio alla navigazione)."""
    return (_bits(21, 6) + _bits(0, 2) + _bits(mmsi, 30) + _bits(aid_type, 5) + _text_bits(name, 20) + "1"
            + _lonlat_bits(lat, lon) + _dims_bits(0, 0) + _bits(1, 4) + _bits(60, 6) + _bits(0, 8) + _bits(0, 4))


def encode_base_station(mmsi: int, lat: float, lon: float) -> str:
    """Messaggio AIS tipo 4 (stazione base)."""
    return (_bits(4, 6) + _bits(0, 2) + _bits(mmsi, 30) + _bits(0, 40) + "1" + _lonlat_bits(lat, lon)
            + _bits(1, 4) + _bits(0, 29))


def nmea_sentences(bits: str, own: bool = False, channel: str = "A", sequence: int = 0, max_chars: int = 60) -> list[str]:
    """Frasi !AIVDM (o !AIVDO) per un messaggio AIS, divise in più parti se lungo."""
    fill = -len(bits) % 6
    bits += "0" * fill
    payload = "".join(chr(v + 48 if v < 40 else v + 56) for v in (int(bits[i:i + 6], 2) for i in range(0, len(bits), 6)))
    parts = [payload[i:i + max_chars] for i in range(0, len(payload), max_chars)]
    kind = "VDO" if own else "VDM"
    lines = []
    for number, part in enumerate(parts, start=1):
        seq = str(sequence % 10) if len(parts) > 1 else ""
        body = f"AI{kind},{len(parts)},{number},{seq},{channel},{part},{fill if number == len(parts) else 0}"
        checksum = 0
        for ch in body:
            checksum ^= ord(ch)
        lines.append(f"!{body}*{checksum:02X}")
    return lines
