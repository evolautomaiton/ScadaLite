"""Driver a polling: Omron FINS (contro un PLC FINS simulato in rete locale) e Rockwell
EtherNet/IP (con una pycomm3 finta, per non dipendere da un PLC reale)."""

from __future__ import annotations

import asyncio
import socket
import struct
import sys
import types
from typing import Any, NamedTuple

import pytest

from plc_daemon import fins
from plc_daemon.fins import FinsAddress, decode, encode, parse_address, plan_reads, word_count
from plc_daemon.omron import OmronFinsTagSource
from plc_daemon.rockwell import RockwellTagSource, connection_path, validate_address
from scada_core.config import ConfigFile
from scada_core.connections import DRIVERS, ConnectionSpec, check_connections
from scada_core.errors import ConfigError, SourceNotConnectedError, TagCommunicationError
from scada_core.models import DataType, Quality, TagDefinition
from scada_core.registry import TagRegistry


async def wait_for(predicate, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condizione non raggiunta")
        await asyncio.sleep(0.01)


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def free_tcp_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---- FINS: indirizzi e codifica -----------------------------------------------------
def test_fins_addresses():
    assert parse_address("D100") == FinsAddress("D", 100)
    assert parse_address("d100.05") == FinsAddress("D", 100, 5)
    assert parse_address("10.01") == FinsAddress("CIO", 10, 1)
    assert parse_address("CIO200") == FinsAddress("CIO", 200)
    assert parse_address("W20") == parse_address("WR20") == FinsAddress("W", 20)
    assert parse_address("HR5.15") == FinsAddress("H", 5, 15)
    assert parse_address("E0_100") == parse_address("e0:100") == FinsAddress("E0", 100)
    assert parse_address("EC_7").word_code == 0xAC
    assert parse_address("D200[20]") == FinsAddress("D", 200, None, 20)
    assert parse_address("C5").wire_word == 0x8005 and parse_address("T5").wire_word == 5
    assert str(parse_address("e1_3.04")) == "E1_3.04" and str(parse_address("100")) == "100"
    for bad in ("X100", "D100.16", "D", "D70000", "D1.2[4]", "E_1", "ED_1"):
        assert fins.validate_address(bad), bad
    assert fins.validate_address("D0") == ""


@pytest.mark.parametrize(
    "data_type, value, words_low_first",
    [
        (DataType.INT16, -2, [0xFFFE]),
        (DataType.UINT16, 65000, [65000]),
        (DataType.INT32, 0x12345678, [0x5678, 0x1234]),
        (DataType.UINT32, 70000, [70000 & 0xFFFF, 1]),
        (DataType.FLOAT, 1.5, [0x0000, 0x3FC0]),
        (DataType.DOUBLE, -2.25, [0, 0, 0x0000, 0xC002]),
        (DataType.INT64, -1, [0xFFFF] * 4),
        (DataType.BYTE, 200, [200]),
        (DataType.SBYTE, -5, [251]),
    ],
)
def test_fins_encode_decode(data_type, value, words_low_first):
    address = FinsAddress("D", 0)
    assert word_count(address, data_type) == len(words_low_first)
    assert encode(value, address, data_type) == words_low_first
    assert decode(words_low_first, address, data_type) == value
    high_first = list(reversed(words_low_first)) if len(words_low_first) > 1 else words_low_first
    assert encode(value, address, data_type, high_first=True) == high_first
    assert decode(high_first, address, data_type, high_first=True) == value


def test_fins_strings_bits_and_read_plan():
    address = parse_address("D10[5]")
    assert word_count(address, DataType.STRING) == 3
    assert encode("ABCDE", address, DataType.STRING) == [0x4142, 0x4344, 0x4500]
    assert decode([0x4142, 0x4344, 0x4500], address, DataType.STRING) == "ABCDE"
    assert decode([0x4F4B, 0x0000, 0x4142], parse_address("D10[6]"), DataType.STRING) == "OK"
    assert decode([0b1010_0000], parse_address("D1.05"), DataType.BOOL) is True
    assert decode([0b1010_0000], parse_address("D1.04"), DataType.BOOL) is False
    assert decode([3], parse_address("D1"), DataType.BOOL) is True

    items = [(parse_address("D100"), 1), (parse_address("D102"), 2), (parse_address("D150"), 1), (parse_address("D1000"), 1),
             (parse_address("W3.01"), 1), (parse_address("W3"), 1)]
    assert sorted(plan_reads(items)) == [("D", 100, 4), ("D", 150, 1), ("D", 1000, 1), ("W", 3, 1)]
    assert sorted(plan_reads(items[:3] + [(parse_address("D130"), 1)])) == [("D", 100, 51)]   # buchi <= 32 parole: un blocco
    far = [(FinsAddress("D", i * 30), 1) for i in range(40)]           # 1171 parole: due letture
    blocks = plan_reads(far)
    assert len(blocks) == 2 and all(count <= fins.MAX_WORDS for _a, _s, count in blocks)


# ---- PLC FINS simulato ------------------------------------------------------------------
class FakeFinsPlc:
    """Risponde ai comandi FINS 0101 (lettura), 0102 (scrittura parole/bit) e 0501 (modello)."""

    AREA_BY_CODE = {code: area for area, (code, _bit) in fins.AREAS.items() if area != "T"}
    AREA_BY_BIT = {bit: area for area, (_code, bit) in fins.AREAS.items() if area != "T"}

    def __init__(self) -> None:
        self.memory: dict[tuple[str, int], int] = {}
        self.requests: list[bytes] = []
        self.reject_area: str | None = None
        self.silent = False

    def handle(self, frame: bytes) -> bytes | None:
        if self.silent:
            return None
        self.requests.append(frame)
        header, command, params = frame[:10], frame[10:12], frame[12:]
        reply = bytes([0xC0, 0, 2, header[6], header[7], header[8], header[3], header[4], header[5], header[9]]) + command
        if command == fins.CONTROLLER_DATA:
            return reply + b"\x00\x00" + b"CJ2M-CPU33".ljust(20, b"\x00") + b"02.10".ljust(20, b"\x00")
        code, word, bit, count = params[0], *struct.unpack(">HBH", params[1:6])
        area = self.AREA_BY_CODE.get(code) or self.AREA_BY_BIT.get(code)
        if area is None or area == self.reject_area:
            return reply + b"\x11\x01"
        if area == "C" and word >= 0x8000:
            word -= 0x8000
        if command == fins.READ:
            words = [self.memory.get((area, word + i), 0) for i in range(count)]
            return reply + b"\x00\x00" + struct.pack(f">{count}H", *words)
        if code in self.AREA_BY_BIT and code not in self.AREA_BY_CODE:   # scrittura di un bit
            current = self.memory.get((area, word), 0)
            self.memory[(area, word)] = current | (1 << bit) if params[6] else current & ~(1 << bit)
        else:
            for i, value in enumerate(struct.unpack(f">{count}H", params[6:6 + count * 2])):
                self.memory[(area, word + i)] = value
        return reply + b"\x00\x40"   # flag di errore CPU non fatale: la scrittura è comunque riuscita


async def start_udp_plc(plc: FakeFinsPlc, port: int):
    class Protocol(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            reply = plc.handle(data)
            if reply is not None:
                self.transport.sendto(reply, addr)

    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(Protocol, local_addr=("127.0.0.1", port))
    return transport


async def start_tcp_plc(plc: FakeFinsPlc, port: int):
    async def client(reader, writer):
        try:
            hello = await reader.readexactly(20)
            assert hello[:4] == b"FINS"
            writer.write(b"FINS" + struct.pack(">IIIII", 16, 1, 0, 0x20, 0x01))
            while True:
                head = await reader.readexactly(16)
                length = struct.unpack(">I", head[4:8])[0]
                frame = await reader.readexactly(length - 8)
                reply = plc.handle(frame)
                if reply is not None:
                    writer.write(b"FINS" + struct.pack(">III", len(reply) + 8, 2, 0) + reply)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    return await asyncio.start_server(client, "127.0.0.1", port)


OMRON_TAGS = [
    TagDefinition("Level", "D100", DataType.FLOAT),
    TagDefinition("Count", "D102", DataType.INT32, writable=True),
    TagDefinition("Speed", "D104", DataType.INT16, writable=True),
    TagDefinition("Run", "CIO10.03", DataType.BOOL, writable=True),
    TagDefinition("Recipe", "D200[8]", DataType.STRING, writable=True),
    TagDefinition("Hold", "H5", DataType.UINT16, poll_ms=50),
    TagDefinition("Wrong", "Q12", DataType.INT16),
]


def omron_source(port: int, protocol: str = "udp", **settings: Any) -> OmronFinsTagSource:
    spec = ConnectionSpec("omron1", "omron", "", {"host": "127.0.0.1", "port": port, "protocol": protocol, "poll_ms": 40,
                                                   "timeout_s": 0.3, "reconnect": {"initial_s": 0.05, "max_s": 0.1}, **settings})
    return OmronFinsTagSource.from_connection(TagRegistry(OMRON_TAGS), ConfigFile(), spec)


@pytest.mark.parametrize("protocol", ["udp", "tcp"])
async def test_omron_reads_writes_and_groups(protocol):
    plc = FakeFinsPlc()
    plc.memory.update({("D", 100): 0x0000, ("D", 101): 0x3FC0, ("D", 102): 5, ("D", 103): 0, ("D", 104): 0xFFFF,
                       ("CIO", 10): 0b1000, ("H", 5): 42, ("D", 200): 0x4142})
    if protocol == "udp":
        port = free_udp_port()
        server = await start_udp_plc(plc, port)
    else:
        port = free_tcp_port()
        server = await start_tcp_plc(plc, port)
    source = omron_source(port, protocol)
    values: dict[str, Any] = {}
    updates: list[str] = []
    try:
        for tag in OMRON_TAGS:
            source.subscribe(tag.name, lambda v: (values.__setitem__(v.name, v), updates.append(v.name)))
        await source.start()
        await wait_for(lambda: len(values) == len(OMRON_TAGS))
        assert source.connected
        assert {n: values[n].value for n in ("Level", "Count", "Speed", "Run", "Recipe", "Hold")} == {
            "Level": 1.5, "Count": 5, "Speed": -1, "Run": True, "Recipe": "AB", "Hold": 42}
        assert values["Wrong"].quality is Quality.BAD and "non valido" in values["Wrong"].status

        reads = [f for f in plc.requests if f[10:12] == fins.READ]
        d_reads = [f for f in reads if f[12] == 0x82]
        assert d_reads and struct.unpack(">H", d_reads[0][13:15])[0] == 100   # D100..D207 in un blocco
        before = len(updates)
        await asyncio.sleep(0.2)
        assert len(updates) == before                                         # valori fermi: nessuna notifica

        await source.write_tag("Count", 70000)
        await source.write_tag("Run", False)
        await source.write_tag("Recipe", "XYZ")
        assert (plc.memory[("D", 102)], plc.memory[("D", 103)]) == (70000 & 0xFFFF, 1)
        assert plc.memory[("CIO", 10)] == 0 and plc.memory[("D", 200)] == 0x5859
        await wait_for(lambda: values["Count"].value == 70000 and values["Run"].value is False and values["Recipe"].value == "XYZ")
        with pytest.raises(Exception, match="non è scrivibile"):
            await source.write_tag("Level", 3.0)

        plc.reject_area = "H"                                                 # area rifiutata: BAD solo quel tag
        await wait_for(lambda: values["Hold"].quality is Quality.BAD)
        assert "area di memoria inesistente" in values["Hold"].status and values["Level"].is_good and source.connected
    finally:
        await source.stop()
        server.close()


async def test_omron_reconnects_after_plc_silence():
    plc = FakeFinsPlc()
    port = free_udp_port()
    server = await start_udp_plc(plc, port)
    source = omron_source(port)
    values: dict[str, Any] = {}
    states: list[bool] = []
    source.add_connection_listener(states.append)
    try:
        source.subscribe("Speed", lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: "Speed" in values and values["Speed"].is_good)
        plc.silent = True
        await wait_for(lambda: not values["Speed"].is_good, timeout=4)
        assert not source.connected and "Omron assente" in values["Speed"].status
        with pytest.raises(SourceNotConnectedError):
            await source.write_tag("Speed", 1)
        plc.silent = False
        plc.memory[("D", 104)] = 7
        await wait_for(lambda: values["Speed"].is_good and values["Speed"].value == 7, timeout=4)
        assert states[:3] == [True, False, True]
    finally:
        await source.stop()
        server.close()


def test_omron_probe_and_settings():
    from plc_daemon.omron import probe_connection

    async def run() -> str:
        plc = FakeFinsPlc()
        port = free_udp_port()
        server = await start_udp_plc(plc, port)
        try:
            spec = ConnectionSpec("o", "omron", "", {"host": "127.0.0.1", "port": port, "timeout_s": 0.5})
            return await asyncio.get_running_loop().run_in_executor(None, probe_connection, ConfigFile(), spec)
        finally:
            server.close()

    assert "CJ2M-CPU33" in asyncio.run(run())
    with pytest.raises(ConfigError, match="host"):
        OmronFinsTagSource.from_connection(TagRegistry(), ConfigFile(), ConnectionSpec("o", "omron", "", {}))
    with pytest.raises(ConfigError, match="protocol"):
        OmronFinsTagSource.from_connection(TagRegistry(), ConfigFile(), ConnectionSpec("o", "omron", "", {"host": "1.2.3.4", "protocol": "ftp"}))


# ---- Rockwell con pycomm3 finta ---------------------------------------------------------
class FakeTag(NamedTuple):
    tag: str
    value: Any
    type: str | None = None
    error: str | None = None


class FakeDriver:
    instances: list["FakeDriver"] = []
    memory: dict[str, Any] = {}
    fail_open = False
    broken = False

    def __init__(self, path: str, *args: Any, **kwargs: Any) -> None:
        self.path, self.kwargs = path, kwargs
        self._cfg: dict[str, Any] = {}
        self.connected = False
        self.reads: list[tuple[str, ...]] = []
        self.info = {"product_name": "1769-L33ER/A", "revision": {"major": 33, "minor": 11}, "name": "Linea1", "keyswitch": "REMOTE RUN"}
        FakeDriver.instances.append(self)

    def open(self) -> bool:
        if FakeDriver.fail_open:
            raise OSError("failed to open a connection")
        self.connected = True
        return True

    def close(self) -> None:
        self.connected = False

    def read(self, *tags: str):
        self.reads.append(tags)
        if FakeDriver.broken:
            results = [FakeTag(t, None, None, "failed to receive reply: socket timed out") for t in tags]
        else:
            results = [FakeTag(t, self.memory[t], "DINT") if t in self.memory else FakeTag(t, None, None, "Object does not exist")
                       for t in tags]
        return results[0] if len(results) == 1 else results

    def write(self, *pairs):
        tag, value = pairs[0]
        if tag not in self.memory:
            return FakeTag(tag, None, None, "Object does not exist")
        self.memory[tag] = value
        return FakeTag(tag, value, "DINT")


@pytest.fixture
def fake_pycomm3(monkeypatch):
    module = types.ModuleType("pycomm3")
    module.LogixDriver = type("LogixDriver", (FakeDriver,), {})
    module.SLCDriver = type("SLCDriver", (FakeDriver,), {})
    monkeypatch.setitem(sys.modules, "pycomm3", module)
    FakeDriver.instances, FakeDriver.fail_open, FakeDriver.broken = [], False, False
    FakeDriver.memory = {"Motor_Start": False, "Speed": 1450, "Program:Main.Temp": 21.5, "Status.5": True, "N7:0": 12}
    return module


ROCKWELL_TAGS = [
    TagDefinition("Start", "Motor_Start", DataType.BOOL, writable=True),
    TagDefinition("Speed", "Speed", DataType.FLOAT, writable=True),
    TagDefinition("Temp", "Program:Main.Temp", DataType.FLOAT),
    TagDefinition("Ready", "Status.5", DataType.BOOL),
    TagDefinition("Ghost", "Not_There", DataType.INT32),
    TagDefinition("Bad", "1abc", DataType.INT32),
]


def rockwell_source(**settings: Any) -> RockwellTagSource:
    spec = ConnectionSpec("clx", "rockwell", "", {"host": "10.0.0.5", "slot": 2, "poll_ms": 40, "timeout_s": 0.5,
                                                   "reconnect": {"initial_s": 0.05, "max_s": 0.1}, **settings})
    return RockwellTagSource.from_connection(TagRegistry(ROCKWELL_TAGS), ConfigFile(), spec)


async def test_rockwell_reads_writes_and_reconnects(fake_pycomm3):
    source = rockwell_source()
    values: dict[str, Any] = {}
    try:
        for tag in ROCKWELL_TAGS:
            source.subscribe(tag.name, lambda v: values.__setitem__(v.name, v))
        await source.start()
        await wait_for(lambda: len(values) == len(ROCKWELL_TAGS))
        driver = FakeDriver.instances[-1]
        assert driver.path == "10.0.0.5/2" and driver.kwargs["init_program_tags"] is True and driver._cfg["socket_timeout"] == 0.5
        assert {n: values[n].value for n in ("Start", "Speed", "Temp", "Ready")} == {"Start": False, "Speed": 1450.0, "Temp": 21.5, "Ready": True}
        assert isinstance(values["Speed"].value, float)                       # convertito nel tipo della tabella tag
        assert values["Ghost"].quality is Quality.BAD and values["Ghost"].status == "Object does not exist"
        assert values["Bad"].quality is Quality.BAD and "non valido" in values["Bad"].status
        assert max(len(r) for r in driver.reads) == 5                         # una richiesta multipla per i tag validi

        await source.write_tag("Start", True)
        assert FakeDriver.memory["Motor_Start"] is True
        await wait_for(lambda: values["Start"].value is True)
        with pytest.raises(TagCommunicationError, match="Object does not exist"):
            await source._write(TagRegistry(ROCKWELL_TAGS).get("Ghost"), 1)

        FakeDriver.broken = True                                              # tutti i tag in errore di socket
        await wait_for(lambda: not source.connected and not values["Speed"].is_good)
        FakeDriver.broken = False
        FakeDriver.memory["Speed"] = 900
        await wait_for(lambda: values["Speed"].is_good and values["Speed"].value == 900.0)
        assert len(FakeDriver.instances) >= 2                                  # riaperta la connessione
    finally:
        await source.stop()


async def test_rockwell_families_and_failures(fake_pycomm3):
    slc = RockwellTagSource(TagRegistry([TagDefinition("N", "N7:0", DataType.INT16)]), path="10.0.0.9", family="slc", poll_ms=40, timeout_s=0.5)
    values: dict[str, Any] = {}
    try:
        slc.subscribe("N", lambda v: values.__setitem__(v.name, v))
        await slc.start()
        await wait_for(lambda: "N" in values)
        assert values["N"].value == 12 and type(FakeDriver.instances[-1]).__name__ == "SLCDriver"
    finally:
        await slc.stop()

    FakeDriver.fail_open = True
    states: list[bool] = []
    source = rockwell_source()
    source.add_connection_listener(states.append)
    values.clear()
    try:
        source.subscribe("Speed", lambda v: values.__setitem__(v.name, v))
        await source.start()
        await asyncio.sleep(0.3)
        assert not source.connected and states == []
        assert values.get("Speed") is None or not values["Speed"].is_good
    finally:
        await source.stop()
    with pytest.raises(ConfigError, match="family"):
        RockwellTagSource(TagRegistry(), path="1.2.3.4", family="plc5")


def test_rockwell_addresses_paths_and_probe(fake_pycomm3):
    from plc_daemon.rockwell import probe_connection

    for good in ("Motor_Start", "Program:MainProgram.Speed", "Recipe.Temp", "Values[3]", "Matrix[1,2]", "Status.5",
                 "UDT.Arr[2].Member", "Array{10}", "N7:0", "F8:2", "B3:0/5", "T4:0.ACC", "ST9:0", "B3/12", "n7:10"):
        assert validate_address(good) == "", good
    for bad in ("1abc", "Motor Start", "Program:.X", "N7:", "Tag..X", ""):
        assert validate_address(bad), bad
    assert connection_path({"host": "10.0.0.5"}) == "10.0.0.5"
    assert connection_path({"host": "10.0.0.5", "slot": 3}) == "10.0.0.5/3"
    assert connection_path({"host": "10.0.0.5", "slot": 3, "family": "micro800"}) == "10.0.0.5"
    assert connection_path({"host": "x", "path": "10.0.0.5/bp/2/enet/192.168.1.20/bp/0"}).endswith("/bp/0")
    with pytest.raises(ConfigError, match="host"):
        connection_path({}, "clx")
    text = probe_connection(ConfigFile(), ConnectionSpec("clx", "rockwell", "", {"host": "10.0.0.5"}))
    assert text == "connesso a 10.0.0.5: 1769-L33ER/A, rev. 33.11, programma Linea1, REMOTE RUN"
    FakeDriver.fail_open = True
    with pytest.raises(TagCommunicationError, match="non riuscita"):
        probe_connection(ConfigFile(), ConnectionSpec("clx", "rockwell", "", {"host": "10.0.0.5"}))


def test_rockwell_without_pycomm3(monkeypatch):
    monkeypatch.setitem(sys.modules, "pycomm3", None)
    source = rockwell_source()
    with pytest.raises(ConfigError, match="pip install pycomm3"):
        source._make_driver()


# ---- registrazione dei driver -------------------------------------------------------------
def test_drivers_registered_and_checked(tmp_path):
    from scada_core.sources import build_source

    assert {"rockwell", "omron"} <= set(DRIVERS)
    assert DRIVERS["omron"].validate_address("D100.01") == "" and "non valido" in DRIVERS["omron"].validate_address("Z9")
    assert DRIVERS["rockwell"].validate_address("Program:Main.X") == ""
    problems = check_connections([ConnectionSpec("a", "rockwell", "", {}), ConnectionSpec("b", "omron", "", {"host": "1.2.3.4"})])
    assert problems == ["a: manca l'indirizzo IP del PLC"]

    (tmp_path / "plant.yaml").write_text("tags_file: tags.csv\n")
    (tmp_path / "tags.csv").write_text("name,connection,node_id,data_type,writable\nA,clx,Speed,DInt,false\nB,omr,D100,Int,true\n")
    (tmp_path / "connections.yaml").write_text(
        "connections:\n- name: clx\n  driver: rockwell\n  host: 10.0.0.5\n- name: omr\n  driver: omron\n  host: 10.0.0.6\n")
    config = ConfigFile.load(tmp_path / "plant.yaml")
    source = build_source(TagRegistry.from_file(tmp_path / "tags.csv"), config)
    assert type(source.children["clx"]).__name__ == "RockwellTagSource"
    assert type(source.children["omr"]).__name__ == "OmronFinsTagSource"
    assert source.children["omr"].client.dest_node == 6 or source.children["omr"].client.dest_node is None
