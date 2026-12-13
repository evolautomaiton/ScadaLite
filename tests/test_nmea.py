"""Driver NMEA 0183 e NMEA 2000, contro trasmettitori simulati (TCP, UDP, bus CAN virtuale)."""

from __future__ import annotations

import asyncio
import math
import socket
import struct
from typing import Any

import pytest

from plc_daemon import nmea0183, nmea2000
from plc_daemon.canbus import CanFrame
from plc_daemon.nmea0183 import Nmea0183TagSource, checksum, parse_address, parse_sentence
from plc_daemon.nmea2000 import FastPacketAssembler, N2kAddress, Nmea2000TagSource, make_can_id, split_can_id
from scada_core.config import ConfigFile
from scada_core.connections import DRIVERS, ConnectionSpec, check_connections
from scada_core.errors import ConfigError, TagCommunicationError
from scada_core.models import DataType, TagDefinition
from scada_core.registry import TagRegistry

from .test_fieldbus import FakeCanNetwork, FakeCanTransport, free_port, wait_for


def nmea(body: str) -> str:
    return f"${body}*{checksum(body):02X}"


RMC = nmea("GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W")


# ---- NMEA 0183 ---------------------------------------------------------------------------------
def test_0183_addresses_and_sentences():
    assert parse_address("RMC.lat") == nmea0183.SentenceAddress("RMC", None, None, "lat")
    assert parse_address("gprmc.LAT").talker == "GP"
    assert parse_address("XDR/Barometer") == nmea0183.SentenceAddress("XDR", None, "BAROMETER", "value")
    assert parse_address("RMC:7").index == 7 and parse_address("PGRME:1").sentence == "PGRME"
    for bad in ("RMC", "MWV.speed", "RMC.foo", "XYZ.lat", "RMC:0", "HDT/X.heading", "GPRMCX.lat", "RMC lat"):
        assert nmea0183.validate_address(bad), bad
    sentence = parse_sentence(RMC)
    assert (sentence.talker, sentence.sentence, sentence.fields[6]) == ("GP", "RMC", "022.4")
    with pytest.raises(ValueError, match="checksum errato"):
        parse_sentence(RMC[:-2] + "00")
    with pytest.raises(ValueError, match="mancante"):
        parse_sentence("$GPHDT,123.4,T", require_checksum=True)
    assert parse_sentence("\\s:GPS1*2C\\$GPHDT,123.4,T").fields == ["123.4", "T"]   # tag block prima della frase


TAGS_0183 = [
    TagDefinition("Lat", "RMC.lat", DataType.DOUBLE),
    TagDefinition("Lon", "RMC.lon", DataType.DOUBLE),
    TagDefinition("Sog", "RMC.sog", DataType.FLOAT),
    TagDefinition("Var", "RMC.variation", DataType.FLOAT),
    TagDefinition("Date", "RMC.date", DataType.STRING),
    TagDefinition("Fix", "RMC.valid", DataType.BOOL),
    TagDefinition("SogRaw", "RMC:7", DataType.STRING),
    TagDefinition("Alt", "GNGGA.altitude", DataType.FLOAT),     # solo dal talker GN
    TagDefinition("Aws", "MWV/R.speed", DataType.FLOAT),
    TagDefinition("Tws", "MWV/T.speed", DataType.FLOAT),
    TagDefinition("Baro", "XDR/Barometer", DataType.FLOAT),
    TagDefinition("AirT", "XDR/AirTemp.value", DataType.FLOAT),
    TagDefinition("Rpm2", "RPM/E2.rpm", DataType.FLOAT),
    TagDefinition("Depth", "DPT.depth", DataType.FLOAT),
    TagDefinition("Bad", "RMC.nope", DataType.FLOAT),
]


async def _serve_lines(lines_queue: asyncio.Queue[str]) -> tuple[asyncio.AbstractServer, int, list[Any]]:
    writers: list[Any] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        try:
            while True:
                writer.write((await lines_queue.get()).encode() + b"\r\n")
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], writers


async def test_0183_over_tcp_decodes_validates_and_times_out():
    queue: asyncio.Queue[str] = asyncio.Queue()
    server, port, _ = await _serve_lines(queue)
    spec = ConnectionSpec("gps", "nmea0183", "", {"port": f"tcp://127.0.0.1:{port}", "rx_timeout_ms": 400, "poll_ms": 50})
    source = Nmea0183TagSource.from_connection(TagRegistry(TAGS_0183), ConfigFile(), spec)
    values: dict[str, Any] = {}
    try:
        for tag in TAGS_0183:
            source.subscribe(tag.name, lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: source.connected and "Lat" in values)
        assert "nessuna frase RMC ricevuta" in values["Lat"].status and "sconosciuto" in values["Bad"].status
        for line in (RMC, nmea("GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"),
                     nmea("GNGGA,123519,4807.038,N,01131.000,E,1,08,0.9,12.5,M,46.9,M,,"),
                     nmea("WIMWV,045.0,R,12.5,N,A"), nmea("WIMWV,050.0,T,9.8,N,A"),
                     nmea("WIXDR,P,1.0132,B,Barometer,C,21.5,C,AirTemp"), nmea("ERRPM,E,1,800,,A"), nmea("ERRPM,E,2,1250.5,,A"),
                     nmea("SDDPT,12.3,0.5,") , RMC[:-2] + "00"):
            await queue.put(line)
        await wait_for(lambda: all(values[n].is_good for n in ("Lat", "Alt", "Aws", "Tws", "Baro", "AirT", "Rpm2", "Depth")))
        assert math.isclose(values["Lat"].value, 48.1173) and math.isclose(values["Lon"].value, 11.516666667, rel_tol=1e-9)
        assert values["Sog"].value == pytest.approx(22.4) and values["Var"].value == pytest.approx(-3.1)
        assert values["Date"].value == "1994-03-23" and values["Fix"].value is True and values["SogRaw"].value == "022.4"
        assert values["Alt"].value == pytest.approx(12.5)                       # GPGGA (545,4) ignorata: talker GN
        assert values["Aws"].value == pytest.approx(12.5) and values["Tws"].value == pytest.approx(9.8)
        assert values["Baro"].value == pytest.approx(1.0132) and values["AirT"].value == pytest.approx(21.5)
        assert values["Rpm2"].value == pytest.approx(1250.5) and values["Depth"].value == pytest.approx(12.3)
        await wait_for(lambda: source.bad_sentences == 1)
        assert "checksum errato" in source.last_problem

        await queue.put(nmea("GPRMC,123520,V,,,,,,,230394,,"))                  # fix perso
        await wait_for(lambda: not values["Lat"].is_good)
        assert "stato V" in values["Lat"].status and values["Fix"].value is False and values["Fix"].is_good

        with pytest.raises(TagCommunicationError, match="sola lettura"):
            await source._write(TagRegistry(TAGS_0183).get("Sog"), 1.0)
        await wait_for(lambda: not values["Depth"].is_good, timeout=2)          # frase non più ricevuta
        assert "non ricevuto da" in values["Depth"].status
    finally:
        await source.stop()
        server.close()


async def test_0183_udp_listener():
    port = free_port()
    tags = [TagDefinition("Hdg", "HDT.heading", DataType.FLOAT)]
    spec = ConnectionSpec("bussola", "nmea0183", "", {"port": f"udp://127.0.0.1:{port}", "poll_ms": 50})
    source = Nmea0183TagSource.from_connection(TagRegistry(tags), ConfigFile(), spec)
    values: dict[str, Any] = {}
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        source.subscribe("Hdg", lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: source.connected)
        sender.sendto((nmea("HEHDT,271.5,T") + "\r\n" + nmea("HEHDG,270.0,,,,") + "\r\n").encode(), ("127.0.0.1", port))
        await wait_for(lambda: "Hdg" in values and values["Hdg"].is_good)
        assert values["Hdg"].value == pytest.approx(271.5)
    finally:
        sender.close()
        await source.stop()


def test_0183_probe_and_settings():
    async def scenario() -> str:
        queue: asyncio.Queue[str] = asyncio.Queue()
        server, port, _ = await _serve_lines(queue)
        for line in (RMC, nmea("IIMTW,18.5,C"), RMC, "rumore", RMC[:-2] + "00"):
            queue.put_nowait(line)
        spec = ConnectionSpec("gps", "nmea0183", "", {"port": f"tcp://127.0.0.1:{port}"})
        try:
            return await asyncio.get_running_loop().run_in_executor(
                None, lambda: nmea0183.probe_connection(ConfigFile(), spec, listen_s=0.5))
        finally:
            server.close()

    text = asyncio.run(scenario())
    assert "3 frasi" in text and "GPRMC" in text and "IIMTW" in text and "1 scartate" in text
    with pytest.raises(ConfigError, match="manca la porta"):
        Nmea0183TagSource.from_connection(TagRegistry(), ConfigFile(), ConnectionSpec("x", "nmea0183", "", {}))
    with pytest.raises(ConfigError, match="non valido"):
        Nmea0183TagSource.from_connection(TagRegistry(), ConfigFile(), ConnectionSpec("x", "nmea0183", "", {"port": "tcp://host"}))
    serial_source = Nmea0183TagSource.from_connection(TagRegistry(), ConfigFile(),
                                                      ConnectionSpec("x", "nmea0183", "", {"port": "/dev/ttyUSB0", "baudrate": "38400"}))
    assert serial_source.transport.describe() == "/dev/ttyUSB0 38400 bit/s"


# ---- NMEA 2000 ---------------------------------------------------------------------------------
def frame(pgn: int, source: int, data: bytes, priority: int = 2) -> CanFrame:
    return CanFrame(make_can_id(pgn, source, priority), data, True)


def fast_frames(pgn: int, source: int, payload: bytes, sequence: int = 1) -> list[CanFrame]:
    frames = [frame(pgn, source, bytes([sequence << 5, len(payload)]) + payload[:6])]
    for counter, offset in enumerate(range(6, len(payload), 7), start=1):
        chunk = payload[offset:offset + 7]
        frames.append(frame(pgn, source, bytes([(sequence << 5) | counter]) + chunk.ljust(7, b"\xff")))
    return frames


def engine_rapid(instance: int, rpm: float) -> bytes:
    return struct.pack("<BHHbH", instance, int(rpm / 0.25), 0xFFFF, 0x7F, 0xFFFF)


def test_2000_ids_addresses_and_fast_packet():
    assert split_can_id(make_can_id(127488, 0x23, 2)) == nmea2000.N2kId(2, 127488, 0x23, 255)
    assert split_can_id(0x0CEA2317).pgn == 59904 and split_can_id(0x0CEA2317).destination == 0x23   # PDU1
    assert nmea2000.parse_address("127488[1]@23.rpm") == N2kAddress(127488, (("instance", 1),), 23, "rpm")
    assert nmea2000.parse_address("130312[instance=0, source=2].temperature").filters == (("instance", 0), ("source", 2))
    assert nmea2000.parse_address("65280:2.3") == N2kAddress(65280, (), None, None, 2, 3)
    assert nmea2000.parse_address("127488.rpm").filters == (("instance", 0),)        # senza [n]: istanza 0
    assert nmea2000.parse_address("128267.depth").filters == ()
    for bad in ("127488", "130306.speed", "127488.foo", "99999.rpm", "129025[1].lat", "127488@254.rpm", "127488[x].rpm", "127488:300"):
        assert nmea2000.validate_address(bad), bad

    payload = bytes(range(43))
    assembler = FastPacketAssembler()
    parts = fast_frames(129029, 7, payload)
    assert [assembler.add(129029, 7, f.data) for f in parts[:-1]] == [None] * (len(parts) - 1)
    assert assembler.add(129029, 7, parts[-1].data) == payload
    assembler.add(129029, 7, parts[0].data)
    assert assembler.add(129029, 7, parts[2].data) is None and assembler.add(129029, 7, parts[3].data) is None   # frame perso


TAGS_2000 = [
    TagDefinition("Rpm", "127488.rpm", DataType.FLOAT),
    TagDefinition("Rpm1", "127488[1].rpm", DataType.FLOAT),
    TagDefinition("Rpm1Src", "127488[1]@40.rpm", DataType.FLOAT),
    TagDefinition("Boost", "127488[0].boost", DataType.FLOAT),
    TagDefinition("OilP", "127489[0].oil_pressure", DataType.FLOAT),
    TagDefinition("Hours", "127489[0].hours", DataType.FLOAT),
    TagDefinition("Lat", "129029.lat", DataType.DOUBLE),
    TagDefinition("Fix", "129029.date", DataType.STRING),
    TagDefinition("Aws", "130306[2].speed", DataType.FLOAT),
    TagDefinition("AwsMs", "130306[2].speed_ms", DataType.FLOAT),
    TagDefinition("Awa", "130306[2].angle", DataType.FLOAT),
    TagDefinition("Fuel", "127505[1].level", DataType.FLOAT),
    TagDefinition("SeaT", "130312[instance=0,source=0].temperature", DataType.FLOAT),
    TagDefinition("Sw3", "127501[0].s3", DataType.BOOL),
    TagDefinition("RawByte", "127488[1]:0", DataType.BYTE),
]


async def test_2000_bus_decodes_filters_and_fast_packets():
    network = FakeCanNetwork()
    device = FakeCanTransport(network)
    await device.open()
    source = Nmea2000TagSource(TagRegistry(TAGS_2000), FakeCanTransport(network), rx_timeout_ms=500, name="n2k",
                               poll_ms=40, timeout_s=0.5)
    values: dict[str, Any] = {}
    try:
        for tag in TAGS_2000:
            source.subscribe(tag.name, lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: source.connected and "Rpm" in values)
        assert "nessun PGN 127488 (motore, aggiornamento rapido) [instance=0] ricevuto" in values["Rpm"].status

        await device.send(frame(127488, 30, engine_rapid(0, 1500)))
        await device.send(frame(127488, 31, engine_rapid(1, 1720.5)))
        dynamic = struct.pack("<BHHHhhIHHBHHbb", 0, 3500, 3631, 35315, 1410, 52, 3600 * 1234, 0xFFFF, 0xFFFF, 0xFF, 0, 0, 40, 30)
        gnss = (struct.pack("<BHI", 1, 19700, 432000000) + struct.pack("<qqq", int(45.4642035 * 1e16), int(9.19 * 1e16), 0)
                + bytes([0x11, 0xFC, 12]) + struct.pack("<hhi", 80, 150, 4690) + b"\x00\x00\x00")
        for part in fast_frames(127489, 30, dynamic, 2) + fast_frames(129029, 5, gnss, 3):
            await device.send(part)
        await device.send(frame(130306, 9, struct.pack("<BHHB", 0, 1000, int(math.radians(45) / 1e-4), 0xFA)))      # vero: ignorato
        await device.send(frame(130306, 9, struct.pack("<BHHB", 0, 643, int(math.radians(30) / 1e-4), 0xFA | 2)))   # apparente
        await device.send(frame(127505, 12, bytes([0x01 | (0 << 4)]) + struct.pack("<hI", int(62.5 / 0.004), 4000) + b"\xff"))
        await device.send(frame(130312, 14, struct.pack("<BBBHH", 0, 0, 0, round((18.25 + 273.15) / 0.01), 0xFFFF)))
        await device.send(frame(127501, 16, bytes([0, 0b00010000, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF])))
        await wait_for(lambda: all(values[n].is_good for n in ("Rpm", "Rpm1", "OilP", "Lat", "Aws", "Fuel", "SeaT", "Sw3")))

        assert values["Rpm"].value == 1500 and values["Rpm1"].value == pytest.approx(1720.5) and values["RawByte"].value == 1
        assert not values["Rpm1Src"].is_good                                     # motore 1 trasmesso da 31, non da 40
        assert not values["Boost"].is_good and "non disponibile" in values["Boost"].status
        assert values["OilP"].value == pytest.approx(3.5) and values["Hours"].value == pytest.approx(1234)
        assert values["Lat"].value == pytest.approx(45.4642035) and values["Fix"].value == "2023-12-09"
        assert values["Aws"].value == pytest.approx(12.499, abs=0.01) and values["AwsMs"].value == pytest.approx(6.43)
        assert values["Awa"].value == pytest.approx(30, abs=0.01)
        assert values["Fuel"].value == pytest.approx(62.5) and values["SeaT"].value == pytest.approx(18.25)
        assert values["Sw3"].value is True
        assert source.seen[(129029, 5)] == 1 and source.seen[(127489, 30)] == 1

        await device.send(CanFrame(0x181, b"\x01", False))                       # ID a 11 bit: non NMEA 2000
        await wait_for(lambda: not values["Rpm"].is_good, timeout=2)
        assert "non ricevuto da" in values["Rpm"].status
    finally:
        await source.stop()


async def test_2000_raw_gateway_over_tcp():
    queue: asyncio.Queue[str] = asyncio.Queue()
    server, port, _ = await _serve_lines(queue)
    tags = [TagDefinition("Depth", "128267.depth", DataType.FLOAT), TagDefinition("Rpm", "127488[0].rpm", DataType.FLOAT)]
    spec = ConnectionSpec("n2k", "nmea2000", "", {"interface": "ydraw", "channel": f"tcp://127.0.0.1:{port}", "poll_ms": 50})
    source = Nmea2000TagSource.from_connection(TagRegistry(tags), ConfigFile(), spec)
    values: dict[str, Any] = {}

    def raw(f: CanFrame) -> str:
        return f"17:33:21.107 R {f.arbitration_id:08X} " + " ".join(f"{b:02X}" for b in f.data)

    try:
        for tag in tags:
            source.subscribe(tag.name, lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: source.connected)
        await queue.put(raw(frame(128267, 35, struct.pack("<BIhB", 1, 1234, 500, 0xFF), 3)))
        await queue.put(f"(1.0) can0 {make_can_id(127488, 30, 2):08X}#{engine_rapid(0, 900).hex()}")
        await wait_for(lambda: all(n in values and values[n].is_good for n in ("Depth", "Rpm")))
        assert values["Depth"].value == pytest.approx(12.34) and values["Rpm"].value == 900
        assert source.transport.describe().startswith("gateway RAW tcp://")
    finally:
        await source.stop()
        server.close()


def test_2000_probe_and_settings():
    async def scenario() -> str:
        queue: asyncio.Queue[str] = asyncio.Queue()
        server, port, _ = await _serve_lines(queue)
        for f in (frame(127488, 30, engine_rapid(0, 900)), frame(127488, 30, engine_rapid(0, 905)), frame(128267, 35, bytes(8))):
            queue.put_nowait(f"{f.arbitration_id:08X} " + " ".join(f"{b:02X}" for b in f.data))
        spec = ConnectionSpec("n2k", "nmea2000", "", {"interface": "ydraw", "channel": f"tcp://127.0.0.1:{port}"})
        try:
            return await asyncio.get_running_loop().run_in_executor(
                None, lambda: nmea2000.probe_connection(ConfigFile(), spec, listen_s=0.5))
        finally:
            server.close()

    text = asyncio.run(scenario())
    assert "3 messaggi" in text and "2 dispositivi" in text and "127488 motore" in text and "128267 profondità" in text
    source = Nmea2000TagSource.from_connection(TagRegistry(), ConfigFile(),
                                               ConnectionSpec("n", "nmea2000", "", {"interface": "pcan", "fast_packet": "130820, 65280"}))
    assert source.transport.bitrate == 250000 and source.fast_extra == {130820, 65280}
    with pytest.raises(ConfigError, match="elenco di PGN"):
        Nmea2000TagSource.from_connection(TagRegistry(), ConfigFile(),
                                          ConnectionSpec("n", "nmea2000", "", {"interface": "pcan", "fast_packet": "abc"}))
    with pytest.raises(ConfigError, match="ydraw"):
        Nmea2000TagSource.from_connection(TagRegistry(), ConfigFile(), ConnectionSpec("n", "nmea2000", "", {"interface": "ydraw"}))


def test_nmea_drivers_registered():
    from scada_core.sources import _CONNECTION_FACTORIES

    for name in ("nmea0183", "nmea2000"):
        assert name in DRIVERS and name in _CONNECTION_FACTORIES and DRIVERS[name].probe
    assert DRIVERS["nmea0183"].validate_address("RMC.lat") == "" and DRIVERS["nmea2000"].validate_address("127488.rpm") == ""
    assert DRIVERS["nmea2000"].validate_address("RMC.lat")
    problems = check_connections([ConnectionSpec("a", "nmea0183", "", {}), ConnectionSpec("b", "nmea2000", "", {}),
                                  ConnectionSpec("c", "nmea0183", "", {"port": "COM3"})])
    assert problems == ["a: manca la porta (seriale, tcp://host:porta o udp://:porta)", "b: manca l'interfaccia CAN"]


# ---- AIS -----------------------------------------------------------------------------------------
from plc_daemon.ais import AisAddress, AisTracker, AisUnavailable, parse_ais_address  # noqa: E402

AIS_POSITION = "!AIVDM,1,1,,B,177KQJ5000G?tO`K>RA1wUbN0TKH,0*5C"           # esempi della documentazione gpsd
AIS_STATIC = ["!AIVDM,2,1,1,A,55?MbV02;H;s<HtKR20EHE:0@T4@Dn2222222216L961O5Gf0NSQEp6ClRp8,0*1C",
              "!AIVDM,2,2,1,A,88888888880,2*25"]


def ais_bits(*parts: tuple[int, int]) -> str:
    """Campi (valore, bit) in un'unica stringa di bit (complemento a due per i negativi)."""
    return "".join(format(value & ((1 << bits) - 1), f"0{bits}b") for value, bits in parts)


def vdm(bits: str, kind: str = "VDM") -> str:
    fill = -len(bits) % 6
    bits += "0" * fill
    payload = "".join(chr(v + 48 if v < 40 else v + 56) for v in (int(bits[i:i + 6], 2) for i in range(0, len(bits), 6)))
    body = f"AI{kind},1,1,,A,{payload},{fill}"
    return f"!{body}*{checksum(body):02X}"


def class_a(mmsi: int, lat: float, lon: float, sog: float, cog: float, status: int = 0) -> str:
    return vdm(ais_bits((1, 6), (0, 2), (mmsi, 30), (status, 4), (0, 8), (round(sog * 10), 10), (1, 1),
                        (round(lon * 600000), 28), (round(lat * 600000), 27), (round(cog * 10), 12), (511, 9), (0, 6), (0, 25)))


def test_ais_addresses_and_known_messages():
    assert parse_ais_address("AIS/NEAREST.distance") == AisAddress("distance", rank="nearest")
    assert parse_ais_address("ais/cpa3.Name") == AisAddress("name", rank="cpa", index=3)
    assert parse_ais_address("AIS/247123456.sog") == AisAddress("sog", 247123456)
    assert parse_ais_address("AIS.count").rank == "count" and parse_ais_address("AIS/OWN.lat").rank == "own"
    for bad in ("AIS.sog", "AIS/1234.sog", "AIS/NEAREST.foo", "AIS/OWN.name", "AIS/NEAREST99.sog", "AIS/NEAREST"):
        assert nmea0183.validate_address(bad) and nmea2000.validate_address(bad), bad
    assert nmea0183.validate_address("AISSD:1") == ""                       # frase AISSD, non un indirizzo AIS

    tracker = AisTracker()
    assert tracker.feed_vdm(parse_sentence(AIS_POSITION).fields)
    assert not tracker.feed_vdm(parse_sentence(AIS_STATIC[0]).fields) and tracker.feed_vdm(parse_sentence(AIS_STATIC[1]).fields)
    moored, ship = tracker.targets[477553000], tracker.targets[351759000]
    assert (moored.nav_status, moored.lat, moored.lon, moored.cog, moored.heading) == (5, 47.5828333, -122.3458333, 51.0, 181.0)
    assert (ship.name, ship.callsign, ship.imo, ship.ship_type, ship.destination) == ("EVER DIADEM", "3FOF8", 9134270, 70, "NEW YORK")
    assert (ship.length, ship.beam, ship.draught) == (295.0, 32.0, 12.2)
    assert tracker.value(AisAddress("nav_status_text", 477553000)) == "ormeggiata"
    assert tracker.value(AisAddress("ship_type_text", 351759000)) == "carico"


def test_ais_cpa_ranking_and_expiry():
    now = [1000.0]
    tracker = AisTracker(timeout_min=10, cpa_horizon_min=30, clock=lambda: now[0])
    with pytest.raises(AisUnavailable, match="posizione propria"):
        tracker.value(AisAddress("distance", rank="nearest"))
    tracker.update_own(lat=45.0, lon=10.0, sog=10.0, cog=0.0)
    tracker.update_target(111111111, "A", lat=45.0 + 2 / 60, lon=10.0, sog=10.0, cog=180.0, name="ROTTA OPPOSTA")   # 2 nm a nord
    tracker.update_target(222222222, "B", lat=45.0, lon=10.0 + 1 / 60 / math.cos(math.radians(45)), sog=0.0, cog=0.0)  # 1 nm a est, ferma
    tracker.update_target(333333333, "A", lat=45.0 - 1.5 / 60, lon=10.0, sog=5.0, cog=180.0)   # dietro, si allontana
    assert tracker.value(AisAddress("mmsi", rank="nearest")) == 222222222
    assert tracker.value(AisAddress("distance", rank="nearest")) == pytest.approx(1.0, abs=0.01)
    assert tracker.value(AisAddress("bearing", rank="nearest")) == pytest.approx(90, abs=0.2)
    assert tracker.value(AisAddress("name", rank="cpa")) == "ROTTA OPPOSTA"
    assert tracker.value(AisAddress("cpa", rank="cpa")) == pytest.approx(0, abs=0.01)
    assert tracker.value(AisAddress("tcpa", rank="cpa")) == pytest.approx(6.0, abs=0.05)      # 2 nm a 20 kn relativi
    assert tracker.value(AisAddress("tcpa", 333333333)) < 0                                      # già passata
    assert tracker.value(AisAddress("mmsi", rank="cpa", index=2)) == 222222222
    with pytest.raises(AisUnavailable, match="3° bersaglio"):
        tracker.value(AisAddress("mmsi", rank="cpa", index=3))
    with pytest.raises(AisUnavailable, match="non ancora ricevuto"):
        tracker.value(AisAddress("name", 222222222))
    assert tracker.value(AisAddress("count", rank="count")) == 3
    now[0] += 601
    tracker.update_own(lat=45.0, lon=10.0)
    assert tracker.value(AisAddress("count", rank="count")) == 0
    with pytest.raises(AisUnavailable, match="non ricevuto"):
        tracker.value(AisAddress("sog", 111111111))


async def test_ais_over_nmea0183():
    queue: asyncio.Queue[str] = asyncio.Queue()
    server, port, _ = await _serve_lines(queue)
    tags = [TagDefinition("Count", "AIS.count", DataType.INT32),
            TagDefinition("NearName", "AIS/NEAREST.name", DataType.STRING),
            TagDefinition("NearDist", "AIS/NEAREST.distance", DataType.FLOAT),
            TagDefinition("CpaMmsi", "AIS/CPA.mmsi", DataType.UINT32),
            TagDefinition("Tcpa", "AIS/CPA.tcpa", DataType.FLOAT),
            TagDefinition("Status", "AIS/477553000.nav_status_text", DataType.STRING),
            TagDefinition("OwnMmsi", "AIS/OWN.mmsi", DataType.UINT32),
            TagDefinition("Sog", "RMC.sog", DataType.FLOAT)]
    spec = ConnectionSpec("ais", "nmea0183", "", {"port": f"tcp://127.0.0.1:{port}", "poll_ms": 50, "cpa_horizon_min": 30})
    source = Nmea0183TagSource.from_connection(TagRegistry(tags), ConfigFile(), spec)
    values: dict[str, Any] = {}
    try:
        for tag in tags:
            source.subscribe(tag.name, lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: source.connected and "NearDist" in values)
        assert "posizione propria" in values["NearDist"].status
        for line in (nmea("GPRMC,120000,A,4500.000,N,01000.000,E,10.0,0.0,131226,,"), AIS_POSITION, *AIS_STATIC,
                     class_a(247000001, 45 + 2 / 60, 10.0, 10.0, 180.0), vdm(ais_bits((5, 6), (0, 2), (247000001, 30), (0, 2),
                     (0, 30), *[(0, 6)] * 7, *[(ord(c) - 64 if c != " " else 32, 6) for c in "PERICOLO".ljust(20, "@")], (0, 192))),
                     class_a(247999999, 45.0, 10.0, 10.0, 0.0).replace("AIVDM", "AIVDO").rsplit("*", 1)[0]):
            await queue.put(line)
        await wait_for(lambda: values["Count"].value == 3 and values["NearName"].is_good and values["OwnMmsi"].is_good)
        assert values["NearName"].value == "PERICOLO" and values["NearDist"].value == pytest.approx(2.0, abs=0.01)
        assert values["CpaMmsi"].value == 247000001 and values["Tcpa"].value == pytest.approx(6.0, abs=0.05)
        assert values["Status"].value == "ormeggiata" and values["OwnMmsi"].value == 247999999
        assert values["Sog"].value == pytest.approx(10.0)
    finally:
        await source.stop()
        server.close()


async def test_ais_over_nmea2000():
    network = FakeCanNetwork()
    device = FakeCanTransport(network)
    await device.open()
    tags = [TagDefinition("Name", "AIS/366123456.name", DataType.STRING),
            TagDefinition("Sog", "AIS/366123456.sog", DataType.FLOAT),
            TagDefinition("Cls", "AIS/NEAREST.class", DataType.STRING),
            TagDefinition("Dist", "AIS/NEAREST.distance", DataType.FLOAT),
            TagDefinition("Status", "AIS/366123456.nav_status", DataType.BYTE)]
    source = Nmea2000TagSource(TagRegistry(tags), FakeCanTransport(network), name="n2k", poll_ms=40, timeout_s=0.5)
    values: dict[str, Any] = {}
    try:
        for tag in tags:
            source.subscribe(tag.name, lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: source.connected and "Name" in values)
        await device.send(frame(129025, 3, struct.pack("<ii", int(45.0 * 1e7), int(10.0 * 1e7))))
        await device.send(frame(129026, 3, struct.pack("<BBHH", 0, 0xFC, 0, int(5 * 1852 / 3600 / 0.01)) + b"\xff\xff"))
        position = (bytes([18]) + struct.pack("<Iii", 366123456, int(10.0 * 1e7), int((45.0 + 3 / 60) * 1e7)) + b"\x00"
                    + struct.pack("<HH", int(math.radians(90) / 1e-4), int(12 * 1852 / 3600 / 0.01)) + b"\x00\x00\x00"
                    + struct.pack("<Hh", 0xFFFF, 0) + bytes([0x01, 0, 0]))
        for part in fast_frames(129038, 43, position, 4) + fast_frames(129809, 43, bytes([24]) + struct.pack("<I", 366123456)
                                                                          + b"NAVE AMICA@@@@@@@@@@" + b"\x00", 5):
            await device.send(part)
        await wait_for(lambda: all(values[n].is_good for n in ("Name", "Sog", "Dist")))
        assert values["Name"].value == "NAVE AMICA" and values["Sog"].value == pytest.approx(12.0, abs=0.01)
        assert values["Cls"].value == "B" and values["Dist"].value == pytest.approx(3.0, abs=0.01)
        assert values["Status"].value == 1
    finally:
        await source.stop()
