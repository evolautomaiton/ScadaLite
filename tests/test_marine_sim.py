"""Simulazione di bordo NMEA 0183 / NMEA 2000 e codifica AIS."""

from __future__ import annotations

import asyncio
import json
import math

from plc_daemon import ais
from plc_daemon.marine_sim import INTERCEPT_CPA_NM, INTERCEPT_PERIOD_S, INTERCEPTOR, MarineWorld, SimulatedLines
from plc_daemon.nmea0183 import Nmea0183TagSource, parse_sentence
from plc_daemon.nmea2000 import Nmea2000TagSource, PGNS, decode_field, encode_ais_n2k, encode_pgn, fast_packet_frames
from scada_core.config import ConfigFile
from scada_core.connections import ConnectionSpec
from scada_core.models import DataType, TagDefinition
from scada_core.registry import TagRegistry

T0 = 1_797_000_000.0


def test_ais_encoders_round_trip() -> None:
    tracker = ais.AisTracker()
    messages = [
        ais.encode_position_a(247000001, 44.36, 8.9, 12.3, 215.4, 214, 0, 10.0),
        ais.encode_static_a(247000001, "COSTA SERENA", "IBNY", 60, 290, 35, 8.2, "GENOVA", 9343132),
        ais.encode_position_b(247000002, 44.37, 8.91, 5.5, 95.0),
        ais.encode_static_b(247000002, 0, name="LIBECCIO"),
        ais.encode_static_b(247000002, 1, ship_type=36, callsign="IABC", length=12, beam=4),
        ais.encode_aton(992471234, "DIGA FORANEA", 44.40, 8.92),
        ais.encode_base_station(2470010, 44.41, 8.93),
    ]
    for number, bits in enumerate(messages):
        for line in ais.nmea_sentences(bits, sequence=number):
            tracker.feed_vdm(parse_sentence(line).fields)
    a, b, aton, base = (tracker.targets[m] for m in (247000001, 247000002, 992471234, 2470010))
    assert (a.name, a.callsign, a.destination, a.length, a.beam, a.draught, a.imo) == ("COSTA SERENA", "IBNY", "GENOVA", 290, 35, 8.2, 9343132)
    assert (a.lat, a.lon, a.sog, a.cog, a.heading) == (44.36, 8.9, 12.3, 215.4, 214)
    assert (b.cls, b.name, b.ship_type, b.callsign, b.sog) == ("B", "LIBECCIO", 36, "IABC", 5.5)
    assert (aton.cls, aton.name, base.cls, base.lat) == ("AtoN", "DIGA FORANEA", "base", 44.41)


def test_n2k_encoders_round_trip() -> None:
    for pgn, values in [(127489, {"instance": 0, "oil_pressure": 4.2, "temperature": 82.5, "hours": 1234.5}),
                        (129029, {"lat": 44.36, "lon": 8.9, "date": "2026-12-13", "time": "12:00:00", "satellites": 11})]:
        payload = encode_pgn(pgn, values)
        assert {name: decode_field(PGNS[pgn], name, payload) for name in values} == values
    source = Nmea2000TagSource(TagRegistry(), None)
    for pgn, mmsi, values in [(129038, 247000001, {"lat": 44.36, "lon": 8.9, "sog": 12.3, "cog": 215, "heading": 214}),
                              (129794, 247000001, {"name": "COSTA SERENA", "destination": "GENOVA", "length": 290}),
                              (129041, 992471234, {"name": "DIGA FORANEA", "lat": 44.4, "lon": 8.92})]:
        for frame in fast_packet_frames(pgn, 43, encode_ais_n2k(pgn, mmsi, **values)):
            source.feed(frame)
    ship, aton = source.ais.targets[247000001], source.ais.targets[992471234]
    assert (ship.name, ship.destination, ship.length, ship.sog, ship.cog) == ("COSTA SERENA", "GENOVA", 290, 12.3, 215)
    assert (aton.name, aton.lat) == ("DIGA FORANEA", 44.4)


def _scene(feed, frames, t_end: float, seconds: int = 35) -> None:
    for t in range(int(t_end) - seconds, int(t_end) + 1):
        for item in frames(t):
            feed(item)


def test_scene_has_traffic_and_collision_course() -> None:
    world = MarineWorld()
    meet = (math.floor(T0 / INTERCEPT_PERIOD_S) + 0.5) * INTERCEPT_PERIOD_S
    for build, frames in ((Nmea0183TagSource, world.nmea0183), (Nmea2000TagSource, world.nmea2000)):
        source = build(TagRegistry(), None)
        _scene(source.feed, frames, meet - 300)
        snapshot = json.loads(source.ais.value(ais.parse_ais_address("AIS.targets")))
        names = {t.get("name") for t in snapshot["targets"]}
        assert {"COSTA SMERALDA", "LIBECCIO", "DIGA FORANEA", INTERCEPTOR.name} <= names
        assert snapshot["own"]["lat"] and snapshot["own"]["sog"] > 5
        danger = next(t for t in snapshot["targets"] if t.get("name") == INTERCEPTOR.name)
        assert danger["cpa"] < INTERCEPT_CPA_NM + 0.1 and 4 < danger["tcpa"] < 6


def test_demo_connection_uses_marine_simulation() -> None:
    tags = [TagDefinition("Lat", "RMC.lat", DataType.DOUBLE), TagDefinition("Depth", "DPT.depth", DataType.FLOAT),
            TagDefinition("Count", "AIS.count", DataType.INT32)]
    source = Nmea0183TagSource.simulated(TagRegistry(tags), ConfigFile(), ConnectionSpec("gps", "nmea0183", "", {"port": "COM3"}))
    assert isinstance(source.transport, SimulatedLines)
    values: dict = {}

    async def run() -> None:
        for tag in tags:
            source.subscribe(tag.name, lambda v: values.__setitem__(v.name, v))
        await source.start()
        for _ in range(60):
            await asyncio.sleep(0.1)
            if all(name in values and values[name].is_good for name in ("Lat", "Depth")):
                break
        await source.stop()

    asyncio.run(run())
    assert 44.3 < values["Lat"].value < 44.4 and values["Depth"].value > 10
