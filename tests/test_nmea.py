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
