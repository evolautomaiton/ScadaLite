"""Simulazione di bordo per i driver NMEA 0183 e NMEA 2000 (licenza DEMO, `port: sim`, `interface: sim`).

Produce frasi NMEA 0183 e frame NMEA 2000 veri, decodificati dai driver come quelli di bordo:
così funzionano tutti gli indirizzi dei tag. Tutto è calcolato dall'ora di sistema, per cui HMI,
accesso remoto e daemon vedono la stessa scena.

Scena: nave propria in navigazione su un cerchio di 1,5 nm al largo di Genova a 6,5 nodi; vento,
profondità, temperature, due motori, serbatoi, batteria; traffico AIS con navi in transito, una
all'ancora, un peschereccio, due imbarcazioni di classe B, una boa e una stazione costiera. Ogni
25 minuti una nave da carico arriva in rotta di collisione (CPA 0,2 nm), per vedere l'allarme.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from . import ais
from .canbus import CanFrame

CENTER = (44.36, 8.90)           # al largo di Genova
OWN_RADIUS_NM = 1.5
OWN_SPEED_KN = 6.5
OWN_MMSI = 247999000
VARIATION = 1.8                  # declinazione magnetica (E)


def offset(lat: float, lon: float, north_nm: float, east_nm: float) -> tuple[float, float]:
    return lat + north_nm / 60, lon + east_nm / 60 / math.cos(math.radians(lat))


def wobble(t: float, period: float, phase: float = 0.0) -> float:
    """Oscillazione lenta e deterministica (-1..1), somma di due sinusoidi."""
    return 0.7 * math.sin(2 * math.pi * t / period + phase) + 0.3 * math.sin(2 * math.pi * t / (period * 0.37) + phase * 2)


@dataclass(frozen=True)
class Vessel:
    mmsi: int
    name: str
    cls: str                     # A, B, AtoN, base
    ship_type: int = 0
    callsign: str = ""
    length: float = 0.0
    beam: float = 0.0
    draught: float = 0.0
    destination: str = ""
    status: int = 0
    sog: float = 0.0
    cog: float = 0.0
    through: tuple[float, float] = (0.0, 0.0)   # punto della rotta (nm a nord, nm a est del centro)
    half_length: float = 8.0                    # metà del tratto percorso prima di ricominciare [nm]
    phase: float = 0.0                          # frazione del ciclo all'istante 0
    heading: float | None = None


TRAFFIC = (
    Vessel(247406200, "COSTA SMERALDA", "A", 60, "IBSC", 337, 42, 8.6, "SAVONA", 0, 16.0, 200.0, (1.2, 0.8), 9.0, 0.1),
    Vessel(255806000, "MSC GIULIA", "A", 70, "CQAB7", 294, 32, 12.1, "LA SPEZIA", 0, 13.0, 95.0, (-2.4, 1.5), 9.0, 0.55),
    Vessel(247123000, "ALPI LIGURI", "A", 80, "IBAL", 183, 32, 9.8, "GENOVA", 0, 11.0, 310.0, (2.6, -1.2), 9.0, 0.8),
    Vessel(247700100, "LIBECCIO", "B", 36, "IZLB", 14, 4.3, 0, "", 8, 5.5, 130.0, (-1.0, -2.0), 4.0, 0.3),
    Vessel(247700200, "TRAMONTANA", "B", 37, "IZTR", 18, 5, 0, "", 0, 18.0, 45.0, (0.5, 3.0), 7.0, 0.7),
    Vessel(247512300, "PESCATORE II", "A", 30, "IPES", 22, 6, 2.5, "", 7, 3.0, 170.0, (-3.0, -0.5), 2.0, 0.4),
    Vessel(247880000, "MOBY AKI", "A", 60, "IBMA", 175, 27, 6.6, "GENOVA", 1, 0.0, 0.0, (3.2, -3.0), 0.0, 0.0, 118.0),
    Vessel(992471234, "DIGA FORANEA", "AtoN", through=(4.0, 0.8)),
    Vessel(2470010, "GENOVA RADIO", "base", through=(5.5, 1.5)),
)
INTERCEPTOR = Vessel(247555000, "GRANDE NAVIGATORE", "A", 70, "IBGN", 225, 32, 11.0, "BARCELLONA", 0, 14.0, 250.0)
INTERCEPT_PERIOD_S = 1500.0
INTERCEPT_CPA_NM = 0.2


class MarineWorld:
    """Stato della scena all'istante `t` (secondi Unix)."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock

    # ---- nave propria ----
    def own(self, t: float) -> dict[str, float]:
        omega = OWN_SPEED_KN / OWN_RADIUS_NM / 3600          # rad/s
        theta = (t * omega) % (2 * math.pi)
        lat, lon = offset(*CENTER, OWN_RADIUS_NM * math.cos(theta), OWN_RADIUS_NM * math.sin(theta))
        cog = (math.degrees(theta) + 90) % 360
        sog = OWN_SPEED_KN + 0.3 * wobble(t, 47)
        heading = (cog + 3 * wobble(t, 61, 1.0)) % 360
        return {"lat": lat, "lon": lon, "cog": cog, "sog": sog, "heading": heading,
                "rot": math.degrees(omega) * 60, "rudder": 4.5 + 2 * wobble(t, 23)}

    # ---- strumenti ----
    def instruments(self, t: float) -> dict[str, float]:
        own = self.own(t)
        tws = 12 + 4 * wobble(t, 180)
        twd = (225 + 20 * wobble(t, 300, 2.0)) % 360
        # vento apparente: aria rispetto alla barca
        we, wn = -tws * math.sin(math.radians(twd)), -tws * math.cos(math.radians(twd))
        be, bn = own["sog"] * math.sin(math.radians(own["cog"])), own["sog"] * math.cos(math.radians(own["cog"]))
        ae, an = we - be, wn - bn
        aws = math.hypot(ae, an)
        awd = math.degrees(math.atan2(-ae, -an)) % 360
        rpm = 1850 + 40 * wobble(t, 37)
        hours = 1234.0 + (t / 3600) % 1000
        return {
            "depth": 28 + 9 * wobble(t, 240, 0.5), "water_temp": 18.4 + 0.4 * wobble(t, 900), "air_temp": 21.5 + 1.2 * wobble(t, 1200),
            "pressure": 1013.2 + 2.5 * wobble(t, 3600), "humidity": 64 + 6 * wobble(t, 1500),
            "tws": tws, "twd": twd, "twa": (twd - own["heading"]) % 360, "aws": aws, "awa": (awd - own["heading"]) % 360,
            "rpm": rpm, "rpm2": rpm + 15 + 10 * wobble(t, 29, 1.3), "oil_pressure": 4.1 + 0.15 * wobble(t, 53),
            "oil_temp": 92 + 2 * wobble(t, 300), "coolant": 81.5 + 1.5 * wobble(t, 200), "alternator": 14.1 + 0.1 * wobble(t, 31),
            "fuel_rate": 17.5 + 1.5 * wobble(t, 41), "hours": hours, "boost": 0.9 + 0.1 * wobble(t, 37),
            "fuel": 72 - (t / 600) % 40, "water": 55 + 10 * wobble(t, 7200), "battery_v": 12.9 + 0.2 * wobble(t, 97),
            "battery_a": 6 + 8 * wobble(t, 73), "battery_t": 24 + wobble(t, 900), "soc": 86 + 4 * wobble(t, 3000),
            "log": 1520.0 + (t / 3600 * OWN_SPEED_KN) % 10000, "trip": (t / 3600 * OWN_SPEED_KN) % 100,
            "engine_room": 38 + 2 * wobble(t, 600),
        }

    # ---- traffico ----
    def vessel_state(self, vessel: Vessel, t: float) -> dict[str, Any]:
        if vessel.sog <= 0 or vessel.half_length <= 0:
            lat, lon = offset(*CENTER, *vessel.through)
            return {"lat": lat, "lon": lon, "sog": vessel.sog, "cog": vessel.cog, "heading": vessel.heading}
        cycle = 2 * vessel.half_length / vessel.sog * 3600
        s = ((t / cycle + vessel.phase) % 1.0) * 2 * vessel.half_length - vessel.half_length   # nm lungo la rotta
        course = math.radians(vessel.cog)
        north = vessel.through[0] + s * math.cos(course)
        east = vessel.through[1] + s * math.sin(course)
        lat, lon = offset(*CENTER, north, east)
        heading = (vessel.cog + 1.5 * wobble(t, 70, vessel.mmsi % 7)) % 360
        return {"lat": lat, "lon": lon, "sog": vessel.sog + 0.2 * wobble(t, 50, vessel.mmsi % 5), "cog": vessel.cog, "heading": heading}

    def interceptor_state(self, t: float) -> dict[str, Any]:
        """Nave in rotta di collisione: passa a INTERCEPT_CPA_NM dalla nave propria a metà di ogni ciclo."""
        meet = (math.floor(t / INTERCEPT_PERIOD_S) + 0.5) * INTERCEPT_PERIOD_S
        own = self.own(meet)
        course = math.radians(INTERCEPTOR.cog)
        side = course + math.pi / 2
        north = INTERCEPT_CPA_NM * math.cos(side) + INTERCEPTOR.sog * (t - meet) / 3600 * math.cos(course)
        east = INTERCEPT_CPA_NM * math.sin(side) + INTERCEPTOR.sog * (t - meet) / 3600 * math.sin(course)
        lat, lon = offset(own["lat"], own["lon"], north, east)
        return {"lat": lat, "lon": lon, "sog": INTERCEPTOR.sog, "cog": INTERCEPTOR.cog, "heading": INTERCEPTOR.cog}

    def traffic(self, t: float) -> list[tuple[Vessel, dict[str, Any]]]:
        return [(v, self.vessel_state(v, t)) for v in TRAFFIC] + [(INTERCEPTOR, self.interceptor_state(t))]

    @staticmethod
    def due(vessel: Vessel, t: float, period: int) -> bool:
        return (int(t) + vessel.mmsi) % period == 0

    # ---- NMEA 0183 ----
    def nmea0183(self, t: float) -> list[str]:
        own, ins = self.own(t), self.instruments(t)
        when = dt.datetime.fromtimestamp(t, dt.timezone.utc)
        hms = when.strftime("%H%M%S") + f".{int(t * 100) % 100:02d}"
        lat = _nmea_lat(own["lat"])
        lon = _nmea_lon(own["lon"])
        bodies = [
            f"GPRMC,{hms},A,{lat},{lon},{own['sog']:.1f},{own['cog']:.1f},{when:%d%m%y},{VARIATION:.1f},E,A",
            f"GPGGA,{hms},{lat},{lon},1,11,0.8,4.2,M,47.9,M,,",
            f"GPGLL,{lat},{lon},{hms},A,A",
            f"GPVTG,{own['cog']:.1f},T,{(own['cog'] - VARIATION) % 360:.1f},M,{own['sog']:.1f},N,{own['sog'] * 1.852:.1f},K,A",
            f"GPZDA,{hms},{when:%d},{when:%m},{when:%Y},00,00",
            f"HEHDT,{own['heading']:.1f},T",
            f"HEHDG,{(own['heading'] - VARIATION) % 360:.1f},0.0,E,{VARIATION:.1f},E",
            f"HEROT,{own['rot']:.1f},A",
            f"IIRSA,{own['rudder']:.1f},A,,",
            f"IIVHW,{own['heading']:.1f},T,{(own['heading'] - VARIATION) % 360:.1f},M,{own['sog'] - 0.2:.1f},N,{(own['sog'] - 0.2) * 1.852:.1f},K",
            f"IIVLW,{ins['log']:.1f},N,{ins['trip']:.2f},N",
            f"SDDPT,{ins['depth']:.1f},0.5,100",
            f"SDDBT,{ins['depth'] / 0.3048:.1f},f,{ins['depth']:.1f},M,{ins['depth'] / 1.8288:.1f},F",
            f"IIMTW,{ins['water_temp']:.1f},C",
            f"WIMWV,{ins['awa']:.1f},R,{ins['aws']:.1f},N,A",
            f"WIMWV,{ins['twa']:.1f},T,{ins['tws']:.1f},N,A",
            f"WIMWD,{ins['twd']:.1f},T,{(ins['twd'] - VARIATION) % 360:.1f},M,{ins['tws']:.1f},N,{ins['tws'] * 0.5144:.1f},M",
            f"WIMDA,{ins['pressure'] / 33.8639:.3f},I,{ins['pressure'] / 1000:.4f},B,{ins['air_temp']:.1f},C,{ins['water_temp']:.1f},C,"
            f"{ins['humidity']:.0f},,,C,{ins['twd']:.1f},T,{(ins['twd'] - VARIATION) % 360:.1f},M,{ins['tws']:.1f},N,{ins['tws'] * 0.5144:.1f},M",
            f"IIXDR,P,{ins['pressure'] / 1000:.4f},B,Barometer,C,{ins['air_temp']:.1f},C,AirTemp,H,{ins['humidity']:.0f},P,Humidity,"
            f"U,{ins['battery_v']:.2f},V,Battery1,C,{ins['engine_room']:.1f},C,EngineRoom",
            f"ERRPM,E,1,{ins['rpm']:.0f},,A",
            f"ERRPM,E,2,{ins['rpm2']:.0f},,A",
        ]
        lines = [f"${body}*{_checksum(body):02X}" for body in bodies]
        for index, (vessel, state) in enumerate(self.traffic(t)):
            lines += self._ais_lines(vessel, state, t, index)
        if int(t) % 5 == 0:
            lines += ais.nmea_sentences(ais.encode_position_a(OWN_MMSI, own["lat"], own["lon"], own["sog"], own["cog"],
                                                              own["heading"]), own=True)
        return lines

    def _ais_lines(self, vessel: Vessel, state: dict[str, Any], t: float, index: int) -> list[str]:
        out: list[str] = []
        seq = int(t + index) % 10
        if vessel.cls == "A":
            if self.due(vessel, t, 3 if vessel.sog else 10):
                out += ais.nmea_sentences(ais.encode_position_a(vessel.mmsi, state["lat"], state["lon"], state["sog"], state["cog"],
                                                                state["heading"], vessel.status), channel="AB"[index % 2])
            if self.due(vessel, t, 30):
                out += ais.nmea_sentences(ais.encode_static_a(vessel.mmsi, vessel.name, vessel.callsign, vessel.ship_type,
                                                              vessel.length, vessel.beam, vessel.draught, vessel.destination,
                                                              9_000_000 + vessel.mmsi % 999_999), sequence=seq)
        elif vessel.cls == "B":
            if self.due(vessel, t, 5):
                out += ais.nmea_sentences(ais.encode_position_b(vessel.mmsi, state["lat"], state["lon"], state["sog"], state["cog"]))
            if self.due(vessel, t, 30):
                out += ais.nmea_sentences(ais.encode_static_b(vessel.mmsi, 0, name=vessel.name))
                out += ais.nmea_sentences(ais.encode_static_b(vessel.mmsi, 1, ship_type=vessel.ship_type, callsign=vessel.callsign,
                                                              length=vessel.length, beam=vessel.beam))
        elif vessel.cls == "AtoN" and self.due(vessel, t, 15):
            out += ais.nmea_sentences(ais.encode_aton(vessel.mmsi, vessel.name, state["lat"], state["lon"]))
        elif vessel.cls == "base" and self.due(vessel, t, 10):
            out += ais.nmea_sentences(ais.encode_base_station(vessel.mmsi, state["lat"], state["lon"]))
        return out

    # ---- NMEA 2000 ----
    def nmea2000(self, t: float) -> list[CanFrame]:
        from .nmea2000 import encode_ais_n2k, encode_pgn, fast_packet_frames

        own, ins = self.own(t), self.instruments(t)
        days = int(t // 86400)
        date = (dt.date(1970, 1, 1) + dt.timedelta(days=days)).isoformat()
        clock = time.strftime("%H:%M:%S", time.gmtime(t))
        seq = int(t) % 8
        messages: list[tuple[int, int, dict[str, Any]]] = [
            (129025, 2, {"lat": own["lat"], "lon": own["lon"]}),
            (129026, 2, {"sid": seq, "reference": 0, "cog": own["cog"], "sog": own["sog"]}),
            (129029, 2, {"sid": seq, "date": date, "time": clock, "lat": own["lat"], "lon": own["lon"], "altitude": 4.2,
                         "gnss_type": 0, "method": 1, "satellites": 11, "hdop": 0.8, "pdop": 1.4, "geoid": 47.9}),
            (126992, 2, {"sid": seq, "source": 0, "date": date, "time": clock}),
            (127250, 3, {"sid": seq, "heading": own["heading"], "deviation": 0.0, "variation": VARIATION, "reference": 0}),
            (127251, 3, {"sid": seq, "rate": own["rot"]}),
            (127257, 3, {"sid": seq, "yaw": own["heading"] - 360 if own["heading"] > 180 else own["heading"],
                         "pitch": 1.5 * wobble(t, 7), "roll": 4 * wobble(t, 9, 0.4)}),
            (127245, 6, {"instance": 0, "direction_order": 0, "position": own["rudder"]}),
            (128259, 4, {"sid": seq, "stw": own["sog"] - 0.2, "sog": own["sog"]}),
            (128267, 4, {"sid": seq, "depth": ins["depth"], "offset": 0.5, "range": 100}),
            (128275, 4, {"date": date, "time": clock, "total": ins["log"], "trip": ins["trip"]}),
            (130306, 5, {"sid": seq, "speed": ins["aws"], "angle": ins["awa"], "reference": 2}),
            (130306, 5, {"sid": seq, "speed": ins["tws"], "angle": ins["twa"], "reference": 3}),
            (130306, 5, {"sid": seq, "speed": ins["tws"], "angle": ins["twd"], "reference": 0}),
            (130310, 7, {"sid": seq, "water_temp": ins["water_temp"], "air_temp": ins["air_temp"], "pressure": ins["pressure"]}),
            (130311, 7, {"sid": seq, "temp_source": 1, "humidity_source": 1, "temperature": ins["air_temp"],
                         "humidity": ins["humidity"], "pressure": ins["pressure"]}),
            (130312, 7, {"sid": seq, "instance": 0, "source": 0, "temperature": ins["water_temp"]}),
            (130312, 7, {"sid": seq, "instance": 1, "source": 3, "temperature": ins["engine_room"]}),
            (130313, 7, {"sid": seq, "instance": 0, "source": 1, "humidity": ins["humidity"]}),
            (130314, 7, {"sid": seq, "instance": 0, "source": 0, "pressure": ins["pressure"]}),
            (127488, 10, {"instance": 0, "rpm": ins["rpm"], "boost": ins["boost"], "tilt": 0}),
            (127488, 11, {"instance": 1, "rpm": ins["rpm2"], "boost": ins["boost"], "tilt": 0}),
            (127493, 10, {"instance": 0, "gear": 0, "oil_pressure": 18.0, "oil_temp": 65.0}),
            (127505, 20, {"instance": 0, "type": 0, "level": ins["fuel"], "capacity": 400}),
            (127505, 20, {"instance": 1, "type": 1, "level": ins["water"], "capacity": 200}),
            (127508, 21, {"instance": 0, "voltage": ins["battery_v"], "current": ins["battery_a"], "temperature": ins["battery_t"], "sid": seq}),
            (127506, 21, {"sid": seq, "instance": 0, "type": 0, "soc": ins["soc"], "soh": 97, "time_remaining": 600,
                          "ripple": 0.02, "capacity": 200}),
            (127501, 22, {"instance": 0, **{f"s{i}": 1 if i in (1, 3) or (i == 4 and int(t / 20) % 2) else 0 for i in range(1, 9)}}),
        ]
        if int(t) % 2 == 0:
            for instance, rpm in ((0, ins["rpm"]), (1, ins["rpm2"])):
                messages.append((127489, 10 + instance, {
                    "instance": instance, "oil_pressure": ins["oil_pressure"], "oil_temp": ins["oil_temp"], "temperature": ins["coolant"],
                    "alternator": ins["alternator"], "fuel_rate": ins["fuel_rate"] * rpm / 1850, "hours": ins["hours"],
                    "coolant_pressure": 1.1, "fuel_pressure": 3.2, "status1": 0, "status2": 0, "load": 62, "torque": 55}))
        frames: list[CanFrame] = []
        for number, (pgn, source, values) in enumerate(messages):
            frames += fast_packet_frames(pgn, source, encode_pgn(pgn, values), sequence=seq + number, priority=2)
        for vessel, state in self.traffic(t):
            frames += self._ais_frames(vessel, state, t, encode_ais_n2k, fast_packet_frames)
        return frames

    def _ais_frames(self, vessel: Vessel, state: dict[str, Any], t: float, encode: Any, split: Any) -> list[CanFrame]:
        out: list[tuple[int, dict[str, Any]]] = []
        if vessel.cls == "A":
            if self.due(vessel, t, 3 if vessel.sog else 10):
                out.append((129038, {**state, "status": vessel.status}))
            if self.due(vessel, t, 30):
                out.append((129794, {"name": vessel.name, "callsign": vessel.callsign, "ship_type": vessel.ship_type,
                                     "length": vessel.length, "beam": vessel.beam, "draught": vessel.draught,
                                     "destination": vessel.destination, "imo": 9_000_000 + vessel.mmsi % 999_999}))
        elif vessel.cls == "B":
            if self.due(vessel, t, 5):
                out.append((129039, state))
            if self.due(vessel, t, 30):
                out.append((129809, {"name": vessel.name}))
                out.append((129810, {"ship_type": vessel.ship_type, "callsign": vessel.callsign,
                                     "length": vessel.length, "beam": vessel.beam}))
        elif vessel.cls == "AtoN" and self.due(vessel, t, 15):
            out.append((129041, {"name": vessel.name, **state}))
        frames: list[CanFrame] = []
        for number, (pgn, values) in enumerate(out):
            frames += split(pgn, 43, encode(pgn, vessel.mmsi, **values), sequence=int(t) + number, priority=4)
        return frames


def _checksum(body: str) -> int:
    value = 0
    for ch in body:
        value ^= ord(ch)
    return value


def _nmea_lat(lat: float) -> str:
    degrees = int(abs(lat))
    return f"{degrees:02d}{(abs(lat) - degrees) * 60:07.4f},{'N' if lat >= 0 else 'S'}"


def _nmea_lon(lon: float) -> str:
    degrees = int(abs(lon))
    return f"{degrees:03d}{(abs(lon) - degrees) * 60:07.4f},{'E' if lon >= 0 else 'W'}"


# ---- trasporti simulati -------------------------------------------------------------------------------
class _Simulated:
    reconnect_on_silence = False

    def __init__(self, world: MarineWorld | None = None, period_s: float = 1.0) -> None:
        self.world = world or MarineWorld()
        self.period_s = period_s
        self._pending: deque[Any] = deque()
        self._next = 0.0
        self._open = False

    def describe(self) -> str:
        return "simulazione di bordo"

    async def open(self) -> None:
        self._open = True
        self._pending.clear()
        self._next = time.monotonic()

    async def close(self) -> None:
        self._open = False

    def batch(self, t: float) -> list[Any]:
        raise NotImplementedError

    async def _get(self, timeout: float) -> Any:
        if not self._open:
            raise ConnectionError("simulazione chiusa")
        if not self._pending:
            wait = self._next - time.monotonic()
            if wait > timeout:
                await asyncio.sleep(timeout)
                return None
            if wait > 0:
                await asyncio.sleep(wait)
            self._pending.extend(self.batch(self.world.clock()))
            self._next = max(self._next + self.period_s, time.monotonic() - self.period_s)
        return self._pending.popleft() if self._pending else None


class SimulatedLines(_Simulated):
    """Frasi NMEA 0183 della scena simulata, una raffica al secondo."""

    def batch(self, t: float) -> list[str]:
        return self.world.nmea0183(t)

    async def readline(self, timeout: float) -> str | None:
        return await self._get(timeout)


class SimulatedCan(_Simulated):
    """Frame NMEA 2000 della scena simulata, una raffica al secondo."""

    def batch(self, t: float) -> list[CanFrame]:
        return self.world.nmea2000(t)

    async def recv(self, timeout: float) -> CanFrame | None:
        return await self._get(timeout)

    async def send(self, frame: CanFrame) -> None:
        raise ConnectionError("la simulazione è in sola lettura")


def is_simulated(text: Any) -> bool:
    return str(text or "").strip().lower() in ("sim", "sim://", "simulazione")
