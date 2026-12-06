"""Driver Modbus (TCP, RTU su TCP, RTU seriale), contro dispositivi simulati."""

from __future__ import annotations

import asyncio
import socket
import struct
import sys
import types
from typing import Any

import pytest

from plc_daemon import modbus
from plc_daemon.modbus import ModbusAddress, ModbusTagSource, crc16, decode, encode, parse_address, plan_reads, register_count
from scada_core.config import ConfigFile
from scada_core.connections import DRIVERS, ConnectionSpec, check_connections
from scada_core.errors import ConfigError
from scada_core.models import DataType, Quality, TagDefinition
from scada_core.registry import TagRegistry


async def wait_for(predicate, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condizione non raggiunta")
        await asyncio.sleep(0.01)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---- Modbus: indirizzi e codifica -------------------------------------------------------
def test_modbus_addresses():
    assert parse_address("HR100") == ModbusAddress("HR", 100)
    assert parse_address("40001") == parse_address("400001") == ModbusAddress("HR", 0)
    assert parse_address("30010") == ModbusAddress("IR", 9)
    assert parse_address("10001") == ModbusAddress("DI", 0) and parse_address("00005") == ModbusAddress("CO", 4)
    assert parse_address("c7") == parse_address("CO7") == ModbusAddress("CO", 7)
    assert parse_address("hr10.3") == ModbusAddress("HR", 10, 3)
    assert parse_address("HR200[20]") == ModbusAddress("HR", 200, None, 20)
    assert parse_address("2:HR10") == parse_address("2/40011") == ModbusAddress("HR", 10, unit=2)
    assert str(parse_address("3:hr5.2")) == "3:HR5.2"
    for bad in ("HR", "40000", "50001", "CO1.2", "DI1[3]", "HR1.16", "HR70000", "300:HR1", "XX1", "4001"):
        assert modbus.validate_address(bad), bad
    assert parse_address("HR0").function == 3 and parse_address("DI0").function == 2 and parse_address("CO0").is_bit_table


@pytest.mark.parametrize("order, words", [("ABCD", [0x4048, 0xF5C3]), ("CDAB", [0xF5C3, 0x4048]),
                                          ("BADC", [0x4840, 0xC3F5]), ("DCBA", [0xC3F5, 0x4840])])
def test_modbus_byte_orders(order, words):
    address = ModbusAddress("HR", 0)
    assert encode(3.14, address, DataType.FLOAT, order) == words
    assert decode(words, address, DataType.FLOAT, order) == pytest.approx(3.14, rel=1e-6)
    assert decode(encode(-123456789, address, DataType.INT32, order), address, DataType.INT32, order) == -123456789
    assert decode(encode(2**40 + 7, address, DataType.UINT64, order), address, DataType.UINT64, order) == 2**40 + 7


def test_modbus_codec_details():
    address = ModbusAddress("HR", 0, None, 5)
    assert register_count(address, DataType.STRING) == 3
    assert encode("ABCDE", address, DataType.STRING) == [0x4142, 0x4344, 0x4500]
    assert encode("ABCDE", address, DataType.STRING, "BADC") == [0x4241, 0x4443, 0x0045]
    assert decode([0x4241, 0x4443, 0x0045], address, DataType.STRING, "DCBA") == "ABCDE"
    assert decode([0xFFFE], ModbusAddress("HR", 0), DataType.INT16, "BADC") == decode([0xFEFF], ModbusAddress("HR", 0), DataType.INT16)
    assert decode([0b1000], ModbusAddress("HR", 0, 3), DataType.BOOL) is True
    assert register_count(ModbusAddress("HR", 0), DataType.DOUBLE) == 4 and register_count(ModbusAddress("CO", 0), DataType.INT32) == 1
    assert crc16(bytes.fromhex("01030000000A")) == 0xCDC5          # esempio classico: 01 03 00 00 00 0A C5 CD
    items = [((1, "HR"), 0, 2), ((1, "HR"), 5, 1), ((1, "HR"), 30, 1), ((2, "HR"), 0, 1), ((1, "CO"), 0, 1), ((1, "CO"), 100, 1)]
    assert sorted(plan_reads(items, 8)) == [((1, "CO"), 0, 101), ((1, "HR"), 0, 6), ((1, "HR"), 30, 1), ((2, "HR"), 0, 1)]
    assert len(plan_reads([((1, "HR"), i * 10, 1) for i in range(30)], 9)) == 3   # massimo 125 registri per lettura


# ---- dispositivo Modbus simulato ------------------------------------------------------------
class FakeModbusDevice:
    def __init__(self) -> None:
        self.tables: dict[str, dict[int, Any]] = {"HR": {}, "IR": {}, "CO": {}, "DI": {}}
        self.holes: set[int] = set()        # registri HR inesistenti (eccezione 02)
        self.units = {1, 2}
        self.requests: list[bytes] = []
        self.silent = False

    def handle(self, unit: int, pdu: bytes) -> bytes | None:
        if self.silent:
            return None
        self.requests.append(bytes([unit]) + pdu)
        function = pdu[0]
        if unit not in self.units:
            return bytes([function | 0x80, 11])
        table = {1: "CO", 2: "DI", 3: "HR", 4: "IR", 5: "CO", 6: "HR", 16: "HR"}.get(function)
        if table is None:
            return bytes([function | 0x80, 1])
        address, count = struct.unpack(">HH", pdu[1:5])
        if function in (5, 6):
            count = 1
        if table == "HR" and any(a in self.holes for a in range(address, address + count)):
            return bytes([function | 0x80, 2])
        data = self.tables[table]
        if function in (1, 2):
            bits = [bool(data.get(address + i, False)) for i in range(count)]
            packed = bytes(sum(1 << j for j in range(8) if i + j < count and bits[i + j]) for i in range(0, count, 8))
            return bytes([function, len(packed)]) + packed
        if function in (3, 4):
            return bytes([function, count * 2]) + struct.pack(f">{count}H", *[data.get(address + i, 0) for i in range(count)])
        if function == 5:
            data[address] = count == 1 and pdu[3:5] == b"\xff\x00"
        elif function == 6:
            data[address] = struct.unpack(">H", pdu[3:5])[0]
        else:
            for i, value in enumerate(struct.unpack(f">{count}H", pdu[6:6 + count * 2])):
                data[address + i] = value
        return pdu[:5]


async def start_modbus_server(device: FakeModbusDevice, port: int, framing: str = "tcp"):
    async def client(reader, writer):
        try:
            while True:
                if framing == "tcp":
                    tid, _protocol, length, unit = struct.unpack(">HHHB", await reader.readexactly(7))
                    pdu = await reader.readexactly(length - 1)
                    reply = device.handle(unit, pdu)
                    if reply is not None:
                        writer.write(struct.pack(">HHHB", tid, 0, len(reply) + 1, unit) + reply)
                else:
                    head = await reader.readexactly(2)
                    rest = await reader.readexactly(4 if head[1] in (1, 2, 3, 4, 5, 6) else 5)
                    if head[1] == 16:
                        rest += await reader.readexactly(rest[4])
                    frame = head + rest + await reader.readexactly(2)
                    assert crc16(frame[:-2]) == int.from_bytes(frame[-2:], "little")
                    reply = device.handle(frame[0], frame[1:-2])
                    if reply is not None:
                        body = bytes([frame[0]]) + reply
                        writer.write(body + crc16(body).to_bytes(2, "little"))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    return await asyncio.start_server(client, "127.0.0.1", port)


MODBUS_TAGS = [
    TagDefinition("Temp", "HR0", DataType.FLOAT, writable=True),
    TagDefinition("Count", "40003", DataType.INT32, writable=True),
    TagDefinition("Speed", "HR4", DataType.INT16, writable=True),
    TagDefinition("Alarm", "HR5.2", DataType.BOOL, writable=True),
    TagDefinition("Name", "HR6[4]", DataType.STRING, writable=True),
    TagDefinition("Pump", "CO3", DataType.BOOL, writable=True),
    TagDefinition("Door", "DI1", DataType.BOOL),
    TagDefinition("Level", "IR7", DataType.UINT16),
    TagDefinition("Remote", "2:HR0", DataType.UINT16),
    TagDefinition("Offline", "9:HR0", DataType.UINT16),
    TagDefinition("Wrong", "HR", DataType.UINT16),
]


def modbus_spec(driver: str, **settings: Any) -> ConnectionSpec:
    return ConnectionSpec("mb", driver, "", {"poll_ms": 40, "timeout_s": 0.3, "reconnect": {"initial_s": 0.05, "max_s": 0.1}, **settings})


@pytest.mark.parametrize("framing", ["tcp", "rtu"])
async def test_modbus_reads_writes(framing):
    device = FakeModbusDevice()
    device.tables["HR"].update({0: 0x4048, 1: 0xF5C3, 2: 0, 3: 5, 4: 0xFFFF, 5: 0b100, 6: 0x4F4B})
    device.tables["CO"][3] = True
    device.tables["DI"][1] = True
    device.tables["IR"][7] = 900
    port = free_port()
    server = await start_modbus_server(device, port, framing)
    spec = (modbus_spec("modbus_tcp", host="127.0.0.1", port=port) if framing == "tcp"
            else modbus_spec("modbus_rtu", port=f"tcp://127.0.0.1:{port}"))
    source = ModbusTagSource.from_connection(TagRegistry(MODBUS_TAGS), ConfigFile(), spec)
    values: dict[str, Any] = {}
    try:
        for tag in MODBUS_TAGS:
            source.subscribe(tag.name, lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: len(values) == len(MODBUS_TAGS))
        assert {n: values[n].value for n in ("Count", "Speed", "Alarm", "Name", "Pump", "Door", "Level", "Remote")} == {
            "Count": 5, "Speed": -1, "Alarm": True, "Name": "OK", "Pump": True, "Door": True, "Level": 900, "Remote": 0x4048}
        assert values["Temp"].value == pytest.approx(3.14, rel=1e-6)
        assert values["Offline"].quality is Quality.BAD and "gateway" in values["Offline"].status
        assert values["Wrong"].quality is Quality.BAD and "non valido" in values["Wrong"].status
        hr_reads = [r for r in device.requests if r[0] == 1 and r[1] == 3]
        assert struct.unpack(">HH", hr_reads[0][2:6]) == (0, 8)           # HR0..HR7 in una lettura

        await source.write_tag("Speed", 1500)
        await source.write_tag("Count", 70000)
        await source.write_tag("Alarm", False)
        await source.write_tag("Pump", False)
        await source.write_tag("Name", "ABC")
        await source.write_tag("Temp", 1.5)
        hr = device.tables["HR"]
        assert hr[4] == 1500 and (hr[2], hr[3]) == (1, 70000 - 65536) and hr[5] == 0 and device.tables["CO"][3] is False
        assert (hr[6], hr[7]) == (0x4142, 0x4300) and (hr[0], hr[1]) == (0x3FC0, 0)
        writes = [r[1] for r in device.requests if r[1] in (5, 6, 16)]
        assert writes.count(6) == 2 and writes.count(16) == 3 and writes.count(5) == 1
        await wait_for(lambda: values["Speed"].value == 1500 and values["Name"].value == "ABC" and values["Pump"].value is False)
        with pytest.raises(Exception, match="non è scrivibile"):
            await source.write_tag("Level", 1)
    finally:
        await source.stop()
        server.close()


async def test_modbus_splits_blocks_with_holes_and_reconnects():
    device = FakeModbusDevice()
    device.tables["HR"].update({0: 11, 4: 44})
    device.holes = {2}
    port = free_port()
    server = await start_modbus_server(device, port)
    tags = [TagDefinition("A", "HR0", DataType.UINT16), TagDefinition("B", "HR4", DataType.UINT16), TagDefinition("C", "HR2", DataType.UINT16)]
    source = ModbusTagSource.from_connection(TagRegistry(tags), ConfigFile(), modbus_spec("modbus_tcp", host="127.0.0.1", port=port))
    values: dict[str, Any] = {}
    try:
        source.subscribe("A", lambda v: values.__setitem__(v.name, v))
        source.subscribe("B", lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: values.get("A") and values.get("B") and values["A"].value == 11 and values["B"].value == 44)
        assert source._split                                               # HR0..HR4 rifiutato: letti uno per uno
        source.subscribe("C", lambda v: values.__setitem__(v.name, v))
        await wait_for(lambda: "C" in values)
        assert values["C"].quality is Quality.BAD and "indirizzo non valido" in values["C"].status and values["A"].is_good

        device.silent = True                                               # nessuna risposta: connessione persa
        await wait_for(lambda: not source.connected and not values["A"].is_good)
        device.silent = False
        device.tables["HR"][0] = 12
        await wait_for(lambda: values["A"].is_good and values["A"].value == 12, timeout=4)
    finally:
        await source.stop()
        server.close()


class FakeSerial:
    """pyserial finta collegata a un FakeModbusDevice (framing RTU)."""

    device: FakeModbusDevice
    opened: list[dict[str, Any]] = []

    def __init__(self, **kwargs: Any) -> None:
        FakeSerial.opened.append(kwargs)
        self._out = bytearray()

    def reset_input_buffer(self) -> None:
        self._out.clear()

    def write(self, frame: bytes) -> None:
        reply = self.device.handle(frame[0], frame[1:-2])
        if reply is not None:
            body = bytes([frame[0]]) + reply
            self._out.extend(body + crc16(body).to_bytes(2, "little"))

    def flush(self) -> None:
        pass

    def read(self, n: int) -> bytes:
        data = bytes(self._out[:n])
        del self._out[:n]
        return data

    def close(self) -> None:
        pass


async def test_modbus_rtu_serial(monkeypatch):
    device = FakeModbusDevice()
    device.tables["HR"][10] = 321
    FakeSerial.device, FakeSerial.opened = device, []
    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=FakeSerial))
    tags = [TagDefinition("A", "HR10", DataType.UINT16, writable=True), TagDefinition("Lost", "7:HR0", DataType.UINT16)]
    spec = modbus_spec("modbus_rtu", port="/dev/ttyUSB0", baudrate="19200", parity="E", stopbits="1")
    source = ModbusTagSource.from_connection(TagRegistry(tags), ConfigFile(), spec)
    assert source.client.delay_s == pytest.approx(38.5 / 19200)
    values: dict[str, Any] = {}
    try:
        source.subscribe("A", lambda v: values.__setitem__(v.name, v))
        source.subscribe("Lost", lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: "A" in values and "Lost" in values)
        assert values["A"].value == 321 and FakeSerial.opened[0]["parity"] == "E" and FakeSerial.opened[0]["baudrate"] == 19200
        # sulla seriale un dispositivo muto (unit 7 risponde con eccezione 11 qui) non chiude la porta
        assert values["Lost"].quality is Quality.BAD and source.connected
        device.units.add(7)
        device.silent = True
        await wait_for(lambda: "non risponde" in values["A"].status)
        assert source.connected
        device.silent = False
        await source.write_tag("A", 5)
        assert device.tables["HR"][10] == 5
    finally:
        await source.stop()


def test_modbus_probe_and_settings():
    async def run() -> tuple[str, str]:
        device = FakeModbusDevice()
        device.tables["HR"][0] = 77
        port = free_port()
        server = await start_modbus_server(device, port)
        loop = asyncio.get_running_loop()
        try:
            ok = await loop.run_in_executor(None, modbus.probe_connection, ConfigFile(),
                                            modbus_spec("modbus_tcp", host="127.0.0.1", port=port))
            device.holes = {0}
            exc = await loop.run_in_executor(None, modbus.probe_connection, ConfigFile(),
                                             modbus_spec("modbus_tcp", host="127.0.0.1", port=port))
            return ok, exc
        finally:
            server.close()

    ok, exc = asyncio.run(run())
    assert ok.endswith("risponde, HR0 = 77") and "eccezione Modbus 02" in exc
    registry = TagRegistry()
    for settings, message in (({}, "host"), ({"host": "x", "byte_order": "XYZW"}, "byte_order")):
        with pytest.raises(ConfigError, match=message):
            ModbusTagSource.from_connection(registry, ConfigFile(), ConnectionSpec("m", "modbus_tcp", "", settings))
    for settings, message in (({}, "porta seriale"), ({"port": "tcp://nohost"}, "gateway"), ({"port": "COM3", "parity": "X"}, "parity")):
        with pytest.raises(ConfigError, match=message):
            ModbusTagSource.from_connection(registry, ConfigFile(), ConnectionSpec("m", "modbus_rtu", "", settings))


def test_modbus_serial_needs_pyserial(monkeypatch):
    monkeypatch.setitem(sys.modules, "serial", None)
    source = ModbusTagSource.from_connection(TagRegistry(), ConfigFile(), ConnectionSpec("m", "modbus_rtu", "", {"port": "COM3"}))
    with pytest.raises(ConfigError, match="pyserial"):
        source.client.stream._open_sync()


def test_fieldbus_drivers_registered():
    from scada_core.sources import _CONNECTION_FACTORIES

    for name in ("modbus_tcp", "modbus_rtu"):
        assert name in DRIVERS and name in _CONNECTION_FACTORIES
    assert DRIVERS["modbus_tcp"].validate_address("40001") == "" and DRIVERS["modbus_rtu"].validate_address("HR")
    problems = check_connections([ConnectionSpec("a", "modbus_tcp", "", {}), ConnectionSpec("b", "modbus_rtu", "", {})])
    assert problems == ["a: manca l'indirizzo IP del PLC", "b: manca la porta seriale"]
