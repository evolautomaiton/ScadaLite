"""Driver Modbus (TCP, RTU su TCP, RTU seriale) e CAN / CANopen, contro dispositivi simulati."""

from __future__ import annotations

import asyncio
import socket
import struct
import sys
import types
from typing import Any

import pytest

from plc_daemon import canbus, modbus
from plc_daemon.canbus import CanFrame, CanOpenTagSource, CanTagSource, FrameAddress, SdoAddress
from plc_daemon.modbus import ModbusAddress, ModbusTagSource, crc16, decode, encode, parse_address, plan_reads, register_count
from scada_core.config import ConfigFile
from scada_core.connections import DRIVERS, ConnectionSpec, check_connections
from scada_core.errors import ConfigError, TagCommunicationError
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


# ---- CAN: indirizzi e codifica ------------------------------------------------------------
def test_can_addresses_and_codec():
    assert canbus.parse_frame_address("0x181:2.3") == FrameAddress(0x181, False, 2, 3)
    assert canbus.parse_frame_address("385") == FrameAddress(385, False, 0)
    assert canbus.parse_frame_address("0x18FF50E5:4").extended
    assert canbus.parse_frame_address("0x100x:0").extended and canbus.parse_frame_address("PDO:0x185:1[4]").length == 4
    for bad in ("0x181:2.8", "0x20000000:0", "0x181:64", "0x181:0.1[2]", "ciao"):
        assert canbus.validate_address(bad), bad
    assert canbus.parse_canopen_address("6041:00") == SdoAddress(0x6041, 0)
    assert canbus.parse_canopen_address("5/6064:0") == SdoAddress(0x6064, 0, 5)
    assert canbus.parse_canopen_address("SDO:1008:00[16]") == SdoAddress(0x1008, 0, None, None, 16)
    assert canbus.parse_canopen_address("6041:00.3").bit == 3
    assert canbus.parse_canopen_address("5/HB") == FrameAddress(0x705, False, heartbeat=True)
    assert canbus.parse_canopen_address("0x185:2") == FrameAddress(0x185, False, 2)
    for bad in ("1801:00:00", "385:0", "200/6041:00", "130/HB"):
        assert canbus.validate_canopen_address(bad), bad
    assert canbus.encode_bytes(-2, DataType.INT16, 2) == b"\xfe\xff"
    assert canbus.encode_bytes(-2, DataType.INT16, 2, little=False) == b"\xff\xfe"
    assert canbus.decode_bytes(b"\x00\x00\xc0\x3f", DataType.FLOAT, None) == 1.5
    assert canbus.decode_bytes(b"\x08", DataType.BOOL, 3) is True and canbus.decode_bytes(b"OK\x00x", DataType.STRING, None) == "OK"


# ---- bus CAN simulato ------------------------------------------------------------------------
class FakeCanNetwork:
    def __init__(self) -> None:
        self.endpoints: list[Any] = []
        self.log: list[CanFrame] = []

    def broadcast(self, frame: CanFrame, sender: Any) -> None:
        self.log.append(frame)
        for endpoint in list(self.endpoints):
            if endpoint is not sender:
                endpoint.deliver(frame)


class FakeCanTransport:
    def __init__(self, network: FakeCanNetwork) -> None:
        self.network = network
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.opens = 0
        self.fail: Exception | None = None

    def describe(self) -> str:
        return "virtual test"

    async def open(self) -> None:
        self.opens += 1
        self.queue = asyncio.Queue()
        self.network.endpoints.append(self)

    async def close(self) -> None:
        if self in self.network.endpoints:
            self.network.endpoints.remove(self)

    def deliver(self, frame: CanFrame) -> None:
        self.queue.put_nowait(frame)

    async def send(self, frame: CanFrame) -> None:
        self.network.broadcast(frame, self)

    async def recv(self, timeout: float) -> CanFrame | None:
        if self.fail is not None:
            raise self.fail
        try:
            item = await asyncio.wait_for(self.queue.get(), timeout)
        except asyncio.TimeoutError:
            return None
        if isinstance(item, Exception):
            raise item
        return item


class FakeCanopenNode:
    """Server SDO (accelerato e segmentato) con un dizionario degli oggetti."""

    def __init__(self, network: FakeCanNetwork, node: int) -> None:
        self.network, self.node = network, node
        self.od: dict[tuple[int, int], bytes] = {}
        self.read_only: set[tuple[int, int]] = set()
        self.nmt: list[bytes] = []
        self.silent = False
        self._upload = b""
        self._download = bytearray()
        self._mux: tuple[int, int] = (0, 0)
        network.endpoints.append(self)

    def reply(self, data: bytes) -> None:
        self.network.broadcast(CanFrame(0x580 + self.node, data.ljust(8, b"\x00")), self)

    def abort(self, mux: bytes, code: int) -> None:
        self.reply(b"\x80" + mux + struct.pack("<I", code))

    def deliver(self, frame: CanFrame) -> None:
        if frame.arbitration_id == 0:
            self.nmt.append(frame.data)
            return
        if frame.arbitration_id != 0x600 + self.node or self.silent:
            return
        data = frame.data
        command = data[0] >> 5
        mux = data[1:4]
        key = (struct.unpack("<H", mux[:2])[0], mux[2])
        if command == 2:                                   # upload initiate
            if key not in self.od:
                return self.abort(mux, 0x06020000)
            value = self.od[key]
            if len(value) <= 4:
                self.reply(bytes([0x43 | ((4 - len(value)) << 2)]) + mux + value)
            else:
                self._upload = value
                self.reply(b"\x41" + mux + struct.pack("<I", len(value)))
        elif command == 3:                                 # upload segment
            chunk, self._upload = self._upload[:7], self._upload[7:]
            toggle = data[0] & 0x10
            self.reply(bytes([toggle | ((7 - len(chunk)) << 1) | (0 if self._upload else 1)]) + chunk)
        elif command == 1:                                 # download initiate
            if key in self.read_only:
                return self.abort(mux, 0x06010002)
            if data[0] & 0x02:
                size = 4 - ((data[0] >> 2) & 3) if data[0] & 0x01 else 4
                self.od[key] = bytes(data[4:4 + size])
            else:
                self._mux, self._download = key, bytearray()
            self.reply(b"\x60" + mux)
        elif command == 0:                                 # download segment
            unused = (data[0] >> 1) & 7
            self._download.extend(data[1:8 - unused])
            if data[0] & 1:
                self.od[self._mux] = bytes(self._download)
            self.reply(bytes([0x20 | (data[0] & 0x10)]))


def can_settings(**extra: Any) -> dict[str, Any]:
    return {"poll_ms": 30, "timeout_s": 0.3, "reconnect": {"initial_s": 0.05, "max_s": 0.1}, **extra}


CAN_TAGS = [
    TagDefinition("Rpm", "0x181:0", DataType.UINT16),
    TagDefinition("Temp", "0x181:2", DataType.INT16),
    TagDefinition("Run", "0x181:4.0", DataType.BOOL),
    TagDefinition("Fuel", "0x18FEF100:1", DataType.BYTE),
    TagDefinition("Set", "0x201:0", DataType.FLOAT, writable=True),
    TagDefinition("Cmd", "0x201:4.1", DataType.BOOL, writable=True),
    TagDefinition("Short", "0x181:6", DataType.INT32),
    TagDefinition("Bad", "0x181:9.9", DataType.BOOL),
]


async def test_can_frames_update_tags_and_write():
    network = FakeCanNetwork()
    device = FakeCanTransport(network)
    await device.open()
    transport = FakeCanTransport(network)
    source = CanTagSource(TagRegistry(CAN_TAGS), transport, rx_timeout_ms=300, tx_cycle_ms=50, name="bus", poll_ms=30, timeout_s=0.3)
    values: dict[str, Any] = {}
    try:
        for tag in CAN_TAGS:
            source.subscribe(tag.name, lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: source.connected and "Rpm" in values)
        assert "nessun frame 0x181" in values["Rpm"].status and "non valido" in values["Bad"].status
        await device.send(CanFrame(0x181, struct.pack("<Hh", 1450, -12) + b"\x01\x00"))
        await device.send(CanFrame(0x18FEF100, b"\xff\x50", True))
        await wait_for(lambda: values["Rpm"].value == 1450 and values["Fuel"].is_good)
        assert values["Temp"].value == -12 and values["Run"].value is True and values["Fuel"].value == 0x50
        assert values["Short"].quality is Quality.BAD and "6 byte" in values["Short"].status

        await source.write_tag("Set", 2.5)
        await source.write_tag("Cmd", True)
        sent = [f for f in network.log if f.arbitration_id == 0x201]
        assert sent[-1].data == struct.pack("<f", 2.5) + b"\x02"                   # 5 byte: fino all'ultimo usato
        await wait_for(lambda: values["Set"].value == 2.5 and values["Cmd"].value is True)
        count = len([f for f in network.log if f.arbitration_id == 0x201])
        await asyncio.sleep(0.2)
        assert len([f for f in network.log if f.arbitration_id == 0x201]) >= count + 2   # invio ciclico

        await wait_for(lambda: not values["Rpm"].is_good, timeout=2)               # frame non più ricevuto
        assert "non ricevuto da" in values["Rpm"].status

        transport.fail = ConnectionError("bus-off")                                # errore del bus: riapertura
        await wait_for(lambda: transport.opens >= 2, timeout=3)
        transport.fail = None
        await wait_for(lambda: source.connected, timeout=3)
    finally:
        await source.stop()


async def test_canopen_sdo_pdo_heartbeat_nmt():
    network = FakeCanNetwork()
    node = FakeCanopenNode(network, 5)
    node.od.update({(0x6041, 0): struct.pack("<H", 0x0237), (0x6064, 0): struct.pack("<i", -1000),
                    (0x1008, 0): b"Servo drive X200", (0x1000, 0): struct.pack("<I", 0x00020192),
                    (0x6060, 0): b"\x01", (0x6040, 0): struct.pack("<H", 0x06)})
    node.read_only.add((0x6041, 0))
    other = FakeCanTransport(network)
    await other.open()
    tags = [
        TagDefinition("Status", "6041:00", DataType.UINT16, writable=True),
        TagDefinition("Ready", "6041:00.0", DataType.BOOL),
        TagDefinition("Pos", "6064:00", DataType.INT32),
        TagDefinition("Name", "1008:00", DataType.STRING, writable=True),
        TagDefinition("Mode", "6060:00", DataType.INT16, writable=True),
        TagDefinition("Control", "6040:00", DataType.UINT16, writable=True),
        TagDefinition("Fault", "6040:00.7", DataType.BOOL, writable=True),
        TagDefinition("Missing", "2000:01", DataType.UINT16),
        TagDefinition("Ghost", "9/1000:00", DataType.UINT32),
        TagDefinition("PdoVel", "0x185:0", DataType.INT32),
        TagDefinition("State", "HB", DataType.UINT16),
        TagDefinition("StateText", "5/HB", DataType.STRING),
    ]
    transport = FakeCanTransport(network)
    source = CanOpenTagSource(TagRegistry(tags), transport, node_id=5, nmt_start="nodo", sync_ms=50,
                              name="co", poll_ms=40, timeout_s=0.2)
    values: dict[str, Any] = {}
    try:
        for tag in tags:
            source.subscribe(tag.name, lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: all(values.get(n) and values[n].is_good for n in ("Status", "Pos", "Name", "Mode")), timeout=4)
        assert node.nmt == [b"\x01\x05"]
        assert values["Status"].value == 0x0237 and values["Ready"].value is True and values["Pos"].value == -1000
        assert values["Name"].value == "Servo drive X200" and values["Mode"].value == 1
        await wait_for(lambda: "Ghost" in values and "Missing" in values)
        assert "inesistente nel dizionario" in values["Missing"].status and "nodo 9 non risponde" in values["Ghost"].status

        await other.send(CanFrame(0x185, struct.pack("<i", 3000)))
        await other.send(CanFrame(0x705, b"\x05"))
        await wait_for(lambda: values["PdoVel"].is_good and values["State"].is_good and values["StateText"].is_good)
        assert values["PdoVel"].value == 3000 and values["State"].value == 5 and values["StateText"].value == "operational"
        assert any(f.arbitration_id == 0x80 for f in network.log)                  # SYNC

        await source.write_tag("Control", 0x0F)
        await source.write_tag("Fault", True)
        await source.write_tag("Name", "Asse 1 - nastro trasportatore")           # SDO segmentato
        await source.write_tag("Mode", 3)
        assert node.od[(0x6040, 0)] == struct.pack("<H", 0x8F) and node.od[(0x6060, 0)] == struct.pack("<h", 3)
        assert node.od[(0x1008, 0)] == b"Asse 1 - nastro trasportatore"
        await wait_for(lambda: values["Name"].value == "Asse 1 - nastro trasportatore")
        with pytest.raises(TagCommunicationError, match="sola lettura"):
            await source.write_tag("Status", 1)
        with pytest.raises(TagCommunicationError, match="heartbeat"):
            await source._write(TagRegistry(tags).get("State"), 1)

        await asyncio.sleep(3.1)                                                   # heartbeat assente da oltre 3 s
        assert not values["State"].is_good
    finally:
        await source.stop()


def test_canopen_probe_and_settings(monkeypatch):
    network = FakeCanNetwork()

    async def run() -> str:
        node = FakeCanopenNode(network, 3)
        node.od.update({(0x1000, 0): struct.pack("<I", 0x00040191), (0x1008, 0): b"IO module"})
        return await asyncio.get_running_loop().run_in_executor(None, canbus.probe_canopen, ConfigFile(),
                                                                ConnectionSpec("co", "canopen", "", {"interface": "virtual", "node_id": 3}))

    real = canbus.make_transport

    def _fake(settings, name):
        real(settings, name)   # stessi controlli sulle impostazioni
        return FakeCanTransport(network)

    monkeypatch.setattr(canbus, "make_transport", _fake)
    assert asyncio.run(run()) == "nodo 3 su virtual test: profilo CiA 401, IO module"
    with pytest.raises(ConfigError, match="interfaccia"):
        canbus.CanTagSource.from_connection(TagRegistry(), ConfigFile(), ConnectionSpec("c", "can", "", {}))
    with pytest.raises(ConfigError, match="bitrate"):
        canbus.CanTagSource.from_connection(TagRegistry(), ConfigFile(), ConnectionSpec("c", "can", "", {"interface": "pcan", "bitrate": "veloce"}))
    with pytest.raises(ConfigError, match="node_id"):
        canbus.CanOpenTagSource.from_connection(TagRegistry(), ConfigFile(), ConnectionSpec("c", "canopen", "", {"interface": "pcan", "node_id": 200}))


def test_can_needs_python_can(monkeypatch):
    monkeypatch.setitem(sys.modules, "can", None)
    transport = canbus.make_transport({"interface": "socketcan", "channel": "can0", "bitrate": "500000"}, "c")
    assert transport.describe() == "socketcan can0 500000 bit/s"
    with pytest.raises(ConfigError, match="python-can"):
        asyncio.run(transport.open())


def test_fieldbus_drivers_registered():
    from scada_core.sources import _CONNECTION_FACTORIES

    for name in ("modbus_tcp", "modbus_rtu", "can", "canopen"):
        assert name in DRIVERS and name in _CONNECTION_FACTORIES
    assert DRIVERS["modbus_tcp"].validate_address("40001") == "" and DRIVERS["modbus_rtu"].validate_address("HR")
    assert DRIVERS["can"].validate_address("0x181:0") == "" and DRIVERS["canopen"].validate_address("6041:00") == ""
    assert DRIVERS["canopen"].validate_address("385:0")
    problems = check_connections([ConnectionSpec("a", "modbus_tcp", "", {}), ConnectionSpec("b", "modbus_rtu", "", {}),
                                  ConnectionSpec("c", "canopen", "", {}), ConnectionSpec("d", "can", "", {"interface": "pcan"})])
    assert problems == ["a: manca l'indirizzo IP del PLC", "b: manca la porta seriale", "c: manca l'interfaccia CAN"]
