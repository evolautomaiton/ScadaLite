"""Driver Modbus TCP e Modbus RTU (seriale RS-485/RS-232 oppure RTU incapsulato su TCP), senza
librerie esterne per il protocollo (per la porta seriale serve pyserial).

Indirizzi dei tag (maiuscole o minuscole):
  HR100        holding register 100 (indirizzo di protocollo, da 0)    FC3, scrittura FC6/FC16
  IR5          input register 5                                         FC4, sola lettura
  CO10 / C10   coil 10                                                  FC1, scrittura FC5
  DI3          discrete input 3                                         FC2, sola lettura
  40001        notazione Modicon (da 1): 4xxxx HR, 3xxxx IR, 1xxxx DI, 0xxxx coil (anche 6 cifre: 400001)
  HR10.3       bit 3 del registro (scrittura: lettura-modifica-scrittura)
  HR200[20]    stringa di 20 caratteri (10 registri)
  2:HR10       registro del dispositivo (unit id) 2 invece di quello della connessione
I registri usati seguono il tipo del tag (Int/Word 1, DInt/Real 2, LInt/LReal 4). `byte_order`
della connessione: ABCD (standard, big endian), CDAB (parole scambiate), BADC, DCBA.
"""

from __future__ import annotations

import asyncio
import re
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError, TagCommunicationError
from scada_core.models import DataType, TagDefinition, TagValue
from scada_core.registry import TagRegistry

from .polling import PollingTagSource, describe, soft_coerce

TABLES = {  # tabella: (funzione di lettura, a bit)
    "CO": (1, True),
    "DI": (2, True),
    "HR": (3, False),
    "IR": (4, False),
}
MODICON = {"0": "CO", "1": "DI", "3": "IR", "4": "HR"}
BYTE_ORDERS = ("ABCD", "CDAB", "BADC", "DCBA")
MAX_REGISTERS = 125
MAX_BITS = 2000

EXCEPTIONS = {
    1: "funzione non supportata dal dispositivo",
    2: "indirizzo non valido nel dispositivo",
    3: "valore non valido",
    4: "guasto del dispositivo",
    5: "richiesta accettata, in elaborazione",
    6: "dispositivo occupato",
    8: "errore di parità della memoria",
    10: "gateway: percorso non disponibile",
    11: "gateway: il dispositivo non risponde",
}

_ADDRESS = re.compile(
    r"^\s*(?:(?P<unit>\d{1,3})\s*[:/]\s*)?"
    r"(?:(?P<area>HR|IR|DI|CO|C)\s*(?P<num>\d{1,5})|(?P<modicon>[0134]\d{4,5}))"
    r"(?:\.(?P<bit>\d{1,2}))?(?:\[(?P<length>\d{1,3})\])?\s*$",
    re.IGNORECASE,
)


class ModbusError(Exception):
    """Risposta Modbus non valida (CRC, funzione inattesa...)."""


class ModbusException(ModbusError):
    """Il dispositivo ha risposto con un codice di eccezione."""

    def __init__(self, code: int) -> None:
        self.code = code
        super().__init__(f"eccezione Modbus {code:02d}: {EXCEPTIONS.get(code, 'codice sconosciuto')}")


@dataclass(frozen=True)
class ModbusAddress:
    table: str               # CO, DI, HR, IR
    address: int             # indirizzo di protocollo (da 0)
    bit: int | None = None
    length: int | None = None
    unit: int | None = None  # None = unit id della connessione

    @property
    def is_bit_table(self) -> bool:
        return TABLES[self.table][1]

    @property
    def function(self) -> int:
        return TABLES[self.table][0]

    def __str__(self) -> str:
        text = f"{self.unit}:" if self.unit is not None else ""
        text += f"{self.table}{self.address}"
        if self.bit is not None:
            text += f".{self.bit}"
        if self.length:
            text += f"[{self.length}]"
        return text


def parse_address(text: str) -> ModbusAddress:
    match = _ADDRESS.match(str(text))
    if not match:
        raise ValueError(f"indirizzo Modbus {text!r} non valido (es. HR100, IR5, CO10, DI3, 40001, HR10.3, HR200[20], 2:HR10)")
    if match["modicon"]:
        digits = match["modicon"]
        table = MODICON[digits[0]]
        number = int(digits[1:])
        limit = 9999 if len(digits) == 5 else 65536
        if not 1 <= number <= limit:
            raise ValueError(f"indirizzo Modbus {text!r}: nella notazione Modicon il numero parte da 1")
        address = number - 1
    else:
        table = match["area"].upper()
        table = "CO" if table == "C" else table
        address = int(match["num"])
        if address > 65535:
            raise ValueError(f"indirizzo Modbus {text!r}: oltre 65535")
    bit = int(match["bit"]) if match["bit"] is not None else None
    length = int(match["length"]) if match["length"] else None
    unit = int(match["unit"]) if match["unit"] else None
    if TABLES[table][1] and (bit is not None or length):
        raise ValueError(f"indirizzo Modbus {text!r}: coil e discrete input sono già bit")
    if bit is not None and bit > 15:
        raise ValueError(f"indirizzo Modbus {text!r}: bit {bit} fuori intervallo 0-15")
    if bit is not None and length:
        raise ValueError(f"indirizzo Modbus {text!r}: un bit non può avere una lunghezza")
    if unit is not None and unit > 255:
        raise ValueError(f"indirizzo Modbus {text!r}: unit id {unit} oltre 255")
    return ModbusAddress(table, address, bit, length, unit)


def validate_address(text: str) -> str:
    try:
        parse_address(text)
    except ValueError as exc:
        return str(exc)
    return ""


# ---- codifica dei valori ----------------------------------------------------------------
_FORMATS = {
    DataType.INT16: "h", DataType.UINT16: "H", DataType.INT32: "i", DataType.UINT32: "I",
    DataType.INT64: "q", DataType.UINT64: "Q", DataType.FLOAT: "f", DataType.DOUBLE: "d",
}


def register_count(address: ModbusAddress, data_type: DataType) -> int:
    if address.is_bit_table or address.bit is not None:
        return 1
    if data_type is DataType.STRING:
        return max(1, ((address.length or 2) + 1) // 2)
    return max(1, struct.calcsize(">" + _FORMATS[data_type]) // 2) if data_type in _FORMATS else 1


def _reorder(raw: bytes, order: str) -> bytes:
    """Da/verso big endian ABCD (operazione simmetrica)."""
    words = [raw[i:i + 2] for i in range(0, len(raw), 2)]
    if order in ("CDAB", "DCBA"):
        words.reverse()
    if order in ("BADC", "DCBA"):
        words = [w[::-1] for w in words]
    return b"".join(words)


def decode(registers: list[int], address: ModbusAddress, data_type: DataType, order: str = "ABCD") -> Any:
    if address.bit is not None:
        return bool((registers[0] >> address.bit) & 1)
    if data_type is DataType.BOOL:
        return registers[0] != 0
    raw = struct.pack(f">{len(registers)}H", *registers)
    if data_type is DataType.STRING:
        if order in ("BADC", "DCBA"):
            raw = _reorder(raw, "BADC")
        return raw[: address.length or len(raw)].split(b"\x00", 1)[0].decode("latin-1").rstrip()
    if data_type in (DataType.BYTE, DataType.SBYTE):
        low = registers[0] & 0xFF
        return low - 256 if data_type is DataType.SBYTE and low > 127 else low
    return struct.unpack(">" + _FORMATS[data_type], _reorder(raw, order))[0]


def encode(value: Any, address: ModbusAddress, data_type: DataType, order: str = "ABCD") -> list[int]:
    if data_type is DataType.BOOL:
        return [1 if value else 0]
    if data_type is DataType.STRING:
        count = register_count(address, data_type)
        raw = str(value).encode("latin-1", "replace")[: count * 2].ljust(count * 2, b"\x00")
        if order in ("BADC", "DCBA"):
            raw = _reorder(raw, "BADC")
    elif data_type in (DataType.BYTE, DataType.SBYTE):
        return [int(value) & 0xFF]
    else:
        raw = _reorder(struct.pack(">" + _FORMATS[data_type], value), order)
    return list(struct.unpack(f">{len(raw) // 2}H", raw))


def plan_reads(items: list[tuple[tuple[int, str], int, int]], max_gap: int) -> list[tuple[tuple[int, str], int, int]]:
    """Letture a blocchi: (chiave (unit, tabella), primo indirizzo, quanti) che coprono gli
    `items` (chiave, indirizzo, quanti), unendo quelli distanti al più `max_gap`."""
    by_key: dict[tuple[int, str], list[tuple[int, int]]] = {}
    for key, start, count in items:
        by_key.setdefault(key, []).append((start, start + count))
    blocks = []
    for key, spans in by_key.items():
        limit = MAX_BITS if TABLES[key[1]][1] else MAX_REGISTERS
        gap = max_gap * (16 if TABLES[key[1]][1] else 1)
        spans.sort()
        start, end = spans[0]
        for s, e in spans[1:]:
            if s <= end + gap and max(end, e) - start <= limit:
                end = max(end, e)
            else:
                blocks.append((key, start, end - start))
                start, end = s, e
        blocks.append((key, start, end - start))
    return blocks


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


# ---- trasporti ---------------------------------------------------------------------------
class TcpStream(asyncio.Protocol):
    """Flusso TCP con buffer proprio (svuotabile prima di ogni richiesta)."""

    def __init__(self, host: str, port: int, timeout_s: float) -> None:
        self.host, self.port, self.timeout_s = host, port, timeout_s
        self._buffer = bytearray()
        self._event = asyncio.Event()
        self._transport: asyncio.Transport | None = None
        self._closed = True

    def describe(self) -> str:
        return f"{self.host}:{self.port}"

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        self._event = asyncio.Event()
        await asyncio.wait_for(loop.create_connection(lambda: self, self.host, self.port), self.timeout_s)

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]
        self._closed = False
        self._buffer.clear()

    def data_received(self, data: bytes) -> None:
        self._buffer.extend(data)
        self._event.set()

    def connection_lost(self, exc: Exception | None) -> None:
        self._closed = True
        self._event.set()

    async def write(self, data: bytes) -> None:
        if self._transport is None or self._closed:
            raise ConnectionError(f"connessione con {self.describe()} chiusa")
        self._transport.write(data)

    async def readexactly(self, n: int, timeout: float) -> bytes:
        deadline = asyncio.get_running_loop().time() + timeout
        while len(self._buffer) < n:
            if self._closed:
                raise ConnectionError(f"connessione con {self.describe()} chiusa dal dispositivo")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"nessuna risposta da {self.describe()} entro {timeout:g} s")
            self._event.clear()
            try:
                await asyncio.wait_for(self._event.wait(), remaining)
            except asyncio.TimeoutError:
                pass
        data = bytes(self._buffer[:n])
        del self._buffer[:n]
        return data

    async def discard(self) -> None:
        self._buffer.clear()

    async def close(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        self._closed = True


class SerialStream:
    """Porta seriale (pyserial) usata da un thread dedicato."""

    is_serial = True

    def __init__(self, port: str, baudrate: int = 9600, parity: str = "N", stopbits: int = 1, bytesize: int = 8) -> None:
        self.port, self.baudrate, self.parity, self.stopbits, self.bytesize = port, baudrate, parity, stopbits, bytesize
        self._serial: Any = None
        self._executor: ThreadPoolExecutor | None = None

    def describe(self) -> str:
        return f"{self.port} {self.baudrate} {self.bytesize}{self.parity}{self.stopbits}"

    async def _run(self, func: Any, *args: Any) -> Any:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"serial-{self.port}")
        return await asyncio.get_running_loop().run_in_executor(self._executor, func, *args)

    def _open_sync(self) -> None:
        try:
            import serial
        except ImportError:
            raise ConfigError("Modbus RTU su seriale: manca la libreria pyserial (pip install pyserial)") from None
        self._serial = serial.Serial(port=self.port, baudrate=self.baudrate, parity=self.parity,
                                     stopbits=self.stopbits, bytesize=self.bytesize, timeout=0.02)

    async def open(self) -> None:
        await self._run(self._open_sync)

    def _write_sync(self, data: bytes) -> None:
        self._serial.reset_input_buffer()
        self._serial.write(data)
        self._serial.flush()

    async def write(self, data: bytes) -> None:
        if self._serial is None:
            raise ConnectionError(f"porta {self.port} chiusa")
        await self._run(self._write_sync, data)

    def _read_sync(self, n: int, timeout: float) -> bytes:
        data = bytearray()
        deadline = time.monotonic() + timeout
        while len(data) < n:
            chunk = self._serial.read(n - len(data))
            if chunk:
                data.extend(chunk)
            elif time.monotonic() > deadline:
                raise TimeoutError(f"nessuna risposta su {self.port} entro {timeout:g} s")
        return bytes(data)

    async def readexactly(self, n: int, timeout: float) -> bytes:
        return await self._run(self._read_sync, n, timeout)

    async def discard(self) -> None:
        if self._serial is not None:
            await self._run(self._serial.reset_input_buffer)

    async def close(self) -> None:
        serial_port, self._serial = self._serial, None
        if serial_port is not None:
            try:
                await self._run(serial_port.close)
            except Exception:
                pass
        if self._executor is not None:
            self._executor.shutdown(wait=False)
            self._executor = None


class ModbusClient:
    """Richieste Modbus una alla volta, con framing TCP (MBAP) o RTU (CRC16)."""

    def __init__(self, stream: Any, *, framing: str = "tcp", timeout_s: float = 2.0, delay_s: float = 0.0) -> None:
        self.stream = stream
        self.framing = framing
        self.timeout_s = timeout_s
        self.delay_s = delay_s
        self._tid = 0
        self._last = 0.0

    @property
    def is_serial(self) -> bool:
        return getattr(self.stream, "is_serial", False)

    async def open(self) -> None:
        await self.stream.open()

    async def close(self) -> None:
        await self.stream.close()

    async def request(self, unit: int, pdu: bytes) -> bytes:
        wait = self._last + self.delay_s - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            await self.stream.discard()
            reply = await (self._tcp(unit, pdu) if self.framing == "tcp" else self._rtu(unit, pdu))
        finally:
            self._last = time.monotonic()
        if reply[0] == pdu[0] | 0x80:
            raise ModbusException(reply[1] if len(reply) > 1 else 0)
        if reply[0] != pdu[0]:
            raise ModbusError(f"risposta alla funzione {reply[0]} invece di {pdu[0]}")
        return reply

    async def _tcp(self, unit: int, pdu: bytes) -> bytes:
        self._tid = (self._tid + 1) % 65536
        await self.stream.write(struct.pack(">HHHB", self._tid, 0, len(pdu) + 1, unit) + pdu)
        while True:
            tid, protocol, length, _unit = struct.unpack(">HHHB", await self.stream.readexactly(7, self.timeout_s))
            if protocol != 0 or not 2 <= length <= 260:
                raise ModbusError(f"intestazione Modbus TCP non valida (protocollo {protocol}, lunghezza {length})")
            body = await self.stream.readexactly(length - 1, self.timeout_s)
            if tid == self._tid:
                return body

    async def _rtu(self, unit: int, pdu: bytes) -> bytes:
        frame = bytes([unit]) + pdu
        await self.stream.write(frame + crc16(frame).to_bytes(2, "little"))
        if unit == 0:
            return pdu[:1] + b"\x00"   # broadcast: nessuna risposta
        head = await self.stream.readexactly(2, self.timeout_s)
        function = head[1]
        if function & 0x80:
            rest = await self.stream.readexactly(3, self.timeout_s)
        elif function in (1, 2, 3, 4):
            count = await self.stream.readexactly(1, self.timeout_s)
            rest = count + await self.stream.readexactly(count[0] + 2, self.timeout_s)
        elif function in (5, 6, 15, 16):
            rest = await self.stream.readexactly(6, self.timeout_s)
        else:
            raise ModbusError(f"risposta RTU con funzione inattesa {function}")
        full = head + rest
        if crc16(full[:-2]) != int.from_bytes(full[-2:], "little"):
            raise ModbusError("CRC della risposta RTU errato (disturbi sulla linea o velocità errata)")
        if full[0] != unit:
            raise ModbusError(f"risposta dal dispositivo {full[0]} invece di {unit}")
        return full[1:-2]

    async def read_registers(self, unit: int, function: int, address: int, count: int) -> list[int]:
        reply = await self.request(unit, struct.pack(">BHH", function, address, count))
        if len(reply) < 2 + count * 2 or reply[1] != count * 2:
            raise ModbusError(f"risposta incompleta: {len(reply) - 2} byte invece di {count * 2}")
        return list(struct.unpack(f">{count}H", reply[2:2 + count * 2]))

    async def read_bits(self, unit: int, function: int, address: int, count: int) -> list[bool]:
        reply = await self.request(unit, struct.pack(">BHH", function, address, count))
        if len(reply) < 2 + (count + 7) // 8:
            raise ModbusError("risposta incompleta")
        return [bool(reply[2 + i // 8] >> (i % 8) & 1) for i in range(count)]

    async def write_coil(self, unit: int, address: int, value: bool) -> None:
        await self.request(unit, struct.pack(">BHH", 5, address, 0xFF00 if value else 0))

    async def write_register(self, unit: int, address: int, value: int) -> None:
        await self.request(unit, struct.pack(">BHH", 6, address, value))

    async def write_registers(self, unit: int, address: int, values: list[int]) -> None:
        await self.request(unit, struct.pack(f">BHHB{len(values)}H", 16, address, len(values), len(values) * 2, *values))


# ---- sorgente ----------------------------------------------------------------------------
class ModbusTagSource(PollingTagSource):
    driver_label = "Modbus"

    def __init__(self, registry: TagRegistry, client: ModbusClient, *, unit_id: int = 1, byte_order: str = "ABCD",
                 max_gap: int = 8, single_write: bool = True, **kwargs: Any) -> None:
        super().__init__(registry, **kwargs)
        if byte_order not in BYTE_ORDERS:
            raise ConfigError(f"Modbus: byte_order {byte_order!r} non valido (ammessi {', '.join(BYTE_ORDERS)})")
        self.client = client
        self.unit_id = unit_id
        self.byte_order = byte_order
        self.max_gap = max(0, max_gap)
        self.single_write = single_write
        self.addresses: dict[str, ModbusAddress] = {}
        self.invalid: dict[str, str] = {}
        self._split: set[tuple[tuple[int, str], int, int]] = set()   # blocchi rifiutati: letti tag per tag
        for definition in registry:
            try:
                self.addresses[definition.name] = parse_address(definition.node_id)
            except ValueError as exc:
                self.invalid[definition.name] = str(exc)

    @classmethod
    def from_connection(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "ModbusTagSource":
        from scada_core.connections import driver_settings

        settings = driver_settings(config, spec)
        timeout = float(settings.get("timeout_s") or (2.0 if spec.driver == "modbus_tcp" else 1.0))
        if spec.driver == "modbus_rtu":
            port = str(settings.get("port") or "").strip()
            if not port:
                raise ConfigError(f"connessione {spec.name}: manca la porta seriale (es. /dev/ttyUSB0, COM3) o tcp://host:porta")
            if port.lower().startswith("tcp://"):
                host, _, tcp_port = port[6:].rpartition(":")
                if not host or not tcp_port.isdigit():
                    raise ConfigError(f"connessione {spec.name}: gateway RTU {port!r} non valido (atteso tcp://host:porta)")
                stream: Any = TcpStream(host, int(tcp_port), timeout)
                delay = float(settings.get("delay_ms") or 0) / 1000
            else:
                baudrate = int(settings.get("baudrate") or 9600)
                parity = str(settings.get("parity") or "N").upper()[:1]
                if parity not in "NEO":
                    raise ConfigError(f"connessione {spec.name}: parity deve essere N, E o O")
                stream = SerialStream(port, baudrate, parity, int(settings.get("stopbits") or 1))
                default_delay = max(0.002, 38.5 / baudrate)   # silenzio di 3,5 caratteri tra i frame
                delay = float(settings["delay_ms"]) / 1000 if settings.get("delay_ms") not in (None, "") else default_delay
            client = ModbusClient(stream, framing="rtu", timeout_s=timeout, delay_s=delay)
        else:
            host = str(settings.get("host") or "").strip()
            if not host:
                raise ConfigError(f"connessione {spec.name}: manca l'indirizzo IP del dispositivo (host)")
            client = ModbusClient(TcpStream(host, int(settings.get("port") or 502), timeout), framing="tcp", timeout_s=timeout)
        return cls(
            registry,
            client,
            unit_id=int(settings.get("unit_id") if settings.get("unit_id") not in (None, "") else 1),
            byte_order=str(settings.get("byte_order") or "ABCD").upper(),
            max_gap=int(settings.get("max_gap") if settings.get("max_gap") not in (None, "") else 8),
            single_write=str(settings.get("write_function") or "auto") != "fc16",
            name=spec.name,
            poll_ms=float(settings.get("poll_ms") or 500),
            timeout_s=timeout,
            reconnect=settings.get("reconnect") or None,
        )

    def unit_of(self, address: ModbusAddress) -> int:
        return self.unit_id if address.unit is None else address.unit

    async def _open(self) -> None:
        await self.client.close()
        await self.client.open()

    async def _close(self) -> None:
        await self.client.close()

    async def _read_block(self, key: tuple[int, str], start: int, count: int) -> list[Any]:
        unit, table = key
        function, bits = TABLES[table]
        if bits:
            return await self.client.read_bits(unit, function, start, count)
        return await self.client.read_registers(unit, function, start, count)

    async def _read(self, names: list[str]) -> dict[str, TagValue]:
        results: dict[str, TagValue] = {}
        items: list[tuple[str, ModbusAddress, tuple[int, str], int]] = []
        for name in names:
            if name in self.invalid:
                results[name] = TagValue.bad(name, self.invalid[name])
                continue
            address = self.addresses[name]
            size = register_count(address, self.registry.get(name).data_type)
            items.append((name, address, (self.unit_of(address), address.table), size))

        memory: dict[tuple[int, str, int], Any] = {}
        failures: dict[tuple[int, str, int], str] = {}
        blocks = plan_reads([(k, a.address, s) for _n, a, k, s in items], self.max_gap)
        queue = []
        for block in blocks:
            if block in self._split:
                queue.extend(((k, a.address, s), False) for _n, a, k, s in items
                             if k == block[0] and block[1] <= a.address < block[1] + block[2])
            else:
                queue.append((block, True))
        timeouts = 0
        for (key, start, count), mergeable in queue:
            try:
                values = await self._read_block(key, start, count)
            except ModbusException as exc:
                inside = [a for _n, a, k, _s in items if k == key and start <= a.address < start + count]
                if exc.code == 2 and mergeable and len({a.address for a in inside}) > 1:
                    # blocco unito che copre indirizzi inesistenti: da ora si legge tag per tag
                    self._split.add((key, start, count))
                    queue.extend(((key, a.address, register_count(a, self.registry.get(n).data_type)), False)
                                 for n, a, k, _s in items if k == key and start <= a.address < start + count)
                    continue
                for i in range(count):
                    failures[(key[0], key[1], start + i)] = str(exc)
                continue
            except (TimeoutError, asyncio.TimeoutError, ModbusError) as exc:
                timeouts += 1
                text = f"dispositivo {key[0]} non risponde" if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) else str(exc)
                for i in range(count):
                    failures[(key[0], key[1], start + i)] = text
                continue
            memory.update({(key[0], key[1], start + i): v for i, v in enumerate(values)})
        if queue and timeouts == len(queue) and not self.client.is_serial:
            raise TimeoutError(f"{self.client.stream.describe()}: nessuna risposta")   # connessione persa: si riapre

        for name, address, key, size in items:
            cells = [(key[0], key[1], address.address + i) for i in range(size)]
            failed = next((failures[c] for c in cells if c in failures), None)
            if failed is not None:
                results[name] = TagValue.bad(name, failed)
                continue
            definition = self.registry.get(name)
            try:
                raw = [memory[c] for c in cells]
                value = raw[0] if address.is_bit_table else decode(raw, address, definition.data_type, self.byte_order)
            except (KeyError, ValueError, struct.error) as exc:
                results[name] = TagValue.bad(name, f"decodifica fallita: {describe(exc)}")
                continue
            results[name] = TagValue(name, soft_coerce(definition, value))
        return results

    async def _write(self, definition: TagDefinition, value: Any) -> None:
        if definition.name in self.invalid:
            raise TagCommunicationError(f"tag {definition.name}: {self.invalid[definition.name]}")
        address = self.addresses[definition.name]
        unit = self.unit_of(address)
        try:
            if address.table in ("DI", "IR"):
                raise TagCommunicationError(f"tag {definition.name}: {address.table} è un'area di sola lettura")
            if address.table == "CO":
                await self.client.write_coil(unit, address.address, bool(value))
            elif address.bit is not None:
                current = (await self.client.read_registers(unit, 3, address.address, 1))[0]
                mask = 1 << address.bit
                await self._write_words(unit, address.address, [(current | mask) if value else (current & ~mask)])
            else:
                await self._write_words(unit, address.address, encode(value, address, definition.data_type, self.byte_order))
        except ModbusError as exc:
            raise TagCommunicationError(f"scrittura di {definition.name} rifiutata: {exc}") from exc
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise TagCommunicationError(f"scrittura di {definition.name}: dispositivo {unit} non risponde") from exc

    async def _write_words(self, unit: int, address: int, words: list[int]) -> None:
        if len(words) == 1 and self.single_write:
            await self.client.write_register(unit, address, words[0])
        else:
            await self.client.write_registers(unit, address, words)


def probe_connection(config: ConfigFile, spec: Any) -> str:
    """Prova di connessione: legge HR0 del dispositivo (anche un'eccezione prova che risponde)."""
    source = ModbusTagSource.from_connection(TagRegistry(), config, spec)
    client = source.client

    async def run() -> str:
        try:
            await client.open()
            where = f"{client.stream.describe()}, dispositivo {source.unit_id}"
            try:
                value = (await client.read_registers(source.unit_id, 3, 0, 1))[0]
            except ModbusException as exc:
                return f"{where}: risponde ({exc})"
            return f"{where}: risponde, HR0 = {value}"
        finally:
            await client.close()

    return asyncio.run(run())
