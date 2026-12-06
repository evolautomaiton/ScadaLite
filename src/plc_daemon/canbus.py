"""Driver CAN bus (frame grezzi) e CANopen (SDO, PDO, NMT, heartbeat).

L'accesso al bus usa python-can (interfacce socketcan, pcan, kvaser, ixxat, vector, slcan,
seriali, virtual...). Il protocollo CANopen è implementato qui sopra.

Indirizzi CAN (driver `can`):
  0x181:0       byte 0 del frame con ID 0x181 (anche decimale: 385:0)
  0x181:2.3     bit 3 del byte 2
  0x18FF50E5:0  ID esteso a 29 bit (automatico sopra 0x7FF; suffisso x per forzarlo: 0x100x:0)
  0x300:0[8]    stringa di 8 caratteri
  I byte usati seguono il tipo del tag (Byte 1, Int 2, DInt/Real 4, LInt/LReal 8);
  `byte_order` della connessione: little (Intel, il più comune) o big (Motorola).
Indirizzi CANopen (driver `canopen`), oltre ai frame (qui sempre con 0x o PDO:, es. 0x185:0):
  6041:00       oggetto 0x6041 sotto-indice 0 del nodo della connessione, letto/scritto via SDO
  5/6064:00     stesso oggetto del nodo 5            6041:00.3   bit 3 dell'oggetto
  1008:00[16]   stringa (SDO segmentato)             HB, 5/HB    stato NMT dall'heartbeat del nodo
I valori arrivati in un frame (PDO, heartbeat) aggiornano subito i tag; gli SDO sono letti a polling.
"""

from __future__ import annotations

import asyncio
import re
import struct
import time
from dataclasses import dataclass
from typing import Any, NamedTuple, Protocol

from loguru import logger

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError, TagCommunicationError
from scada_core.models import DataType, TagDefinition, TagValue
from scada_core.registry import TagRegistry

from .polling import PollingTagSource, describe, soft_coerce

NMT_STATES = {0: "boot-up", 4: "stopped", 5: "operational", 127: "pre-operational"}

_FRAME = re.compile(
    r"^\s*(?:PDO\s*:\s*)?(?P<id>0x[0-9a-f]{1,8}|\d{1,9})(?P<ext>x)?(?::(?P<byte>\d{1,2}))?"
    r"(?:\.(?P<bit>[0-7]))?(?:\[(?P<length>\d{1,2})\])?\s*$",
    re.IGNORECASE,
)
_SDO = re.compile(
    r"^\s*(?:(?P<node>\d{1,3})\s*/\s*)?(?:SDO\s*:\s*)?(?P<index>[0-9a-f]{4}):(?P<sub>[0-9a-f]{1,2})"
    r"(?:\.(?P<bit>\d{1,2}))?(?:\[(?P<length>\d{1,3})\])?\s*$",
    re.IGNORECASE,
)
_HB = re.compile(r"^\s*(?:(?P<node>\d{1,3})\s*/\s*)?HB\s*$", re.IGNORECASE)

SDO_ABORTS = {
    0x05030000: "bit di toggle non alternato",
    0x05040000: "timeout del protocollo SDO",
    0x05040001: "comando SDO non valido",
    0x06010000: "accesso non supportato",
    0x06010001: "oggetto di sola scrittura",
    0x06010002: "oggetto di sola lettura",
    0x06020000: "oggetto inesistente nel dizionario",
    0x06040041: "oggetto non mappabile nel PDO",
    0x06070010: "tipo di dato o lunghezza errati",
    0x06070012: "lunghezza eccessiva",
    0x06070013: "lunghezza insufficiente",
    0x06090011: "sotto-indice inesistente",
    0x06090030: "valore fuori intervallo",
    0x06090031: "valore troppo alto",
    0x06090032: "valore troppo basso",
    0x08000000: "errore generico",
    0x08000020: "dato non trasferibile",
    0x08000021: "dato non trasferibile (controllo locale)",
    0x08000022: "dato non trasferibile nello stato attuale del dispositivo",
}


class CanFrame(NamedTuple):
    arbitration_id: int
    data: bytes
    extended: bool = False


class CanTransport(Protocol):
    async def open(self) -> None: ...
    async def close(self) -> None: ...
    async def send(self, frame: CanFrame) -> None: ...
    async def recv(self, timeout: float) -> CanFrame | None: ...
    def describe(self) -> str: ...


class SdoError(Exception):
    pass


class SdoAbort(SdoError):
    def __init__(self, code: int) -> None:
        self.code = code
        super().__init__(f"SDO abort 0x{code:08X}: {SDO_ABORTS.get(code, 'codice sconosciuto')}")


@dataclass(frozen=True)
class FrameAddress:
    can_id: int
    extended: bool
    byte: int = 0
    bit: int | None = None
    length: int | None = None
    heartbeat: bool = False

    @property
    def key(self) -> tuple[int, bool]:
        return (self.can_id, self.extended)


@dataclass(frozen=True)
class SdoAddress:
    index: int
    sub: int
    node: int | None = None
    bit: int | None = None
    length: int | None = None


def parse_frame_address(text: str) -> FrameAddress:
    match = _FRAME.match(str(text))
    if not match:
        raise ValueError(f"indirizzo CAN {text!r} non valido (es. 0x181:0, 0x181:2.3, 0x18FF50E5:0, 0x300:0[8])")
    can_id = int(match["id"], 0) if match["id"].lower().startswith("0x") else int(match["id"])
    if can_id > 0x1FFFFFFF:
        raise ValueError(f"indirizzo CAN {text!r}: ID oltre 29 bit")
    byte = int(match["byte"] or 0)
    if byte > 63:
        raise ValueError(f"indirizzo CAN {text!r}: byte {byte} oltre la lunghezza massima di un frame")
    bit = int(match["bit"]) if match["bit"] is not None else None
    length = int(match["length"]) if match["length"] else None
    if bit is not None and length:
        raise ValueError(f"indirizzo CAN {text!r}: un bit non può avere una lunghezza")
    return FrameAddress(can_id, bool(match["ext"]) or can_id > 0x7FF, byte, bit, length)


def parse_canopen_address(text: str) -> FrameAddress | SdoAddress:
    if match := _HB.match(str(text)):
        node = int(match["node"]) if match["node"] else None
        if node is not None and not 1 <= node <= 127:
            raise ValueError(f"indirizzo CANopen {text!r}: nodo {node} fuori intervallo 1-127")
        return FrameAddress(0x700 + (node or 0), False, 0, None, None, heartbeat=True)
    if match := _SDO.match(str(text)):
        node = int(match["node"]) if match["node"] else None
        if node is not None and not 1 <= node <= 127:
            raise ValueError(f"indirizzo CANopen {text!r}: nodo {node} fuori intervallo 1-127")
        bit = int(match["bit"]) if match["bit"] is not None else None
        length = int(match["length"]) if match["length"] else None
        if bit is not None and (bit > 63 or length):
            raise ValueError(f"indirizzo CANopen {text!r}: bit non valido")
        return SdoAddress(int(match["index"], 16), int(match["sub"], 16), node, bit, length)
    stripped = str(text).strip().lower()
    if stripped.startswith(("0x", "pdo:")):
        return parse_frame_address(text)
    raise ValueError(f"indirizzo CANopen {text!r} non valido: oggetto SDO (6041:00, 5/6064:00, 6041:00.3), "
                     "frame/PDO (0x185:0, 0x185:2.3) oppure HB / 5/HB (stato dall'heartbeat)")


def validate_address(text: str) -> str:
    try:
        parse_frame_address(text)
    except ValueError as exc:
        return str(exc)
    return ""


def validate_canopen_address(text: str) -> str:
    try:
        parse_canopen_address(text)
    except ValueError as exc:
        return str(exc)
    return ""


# ---- codifica dei valori -------------------------------------------------------------------
_FORMATS = {
    DataType.SBYTE: "b", DataType.BYTE: "B",
    DataType.INT16: "h", DataType.UINT16: "H", DataType.INT32: "i", DataType.UINT32: "I",
    DataType.INT64: "q", DataType.UINT64: "Q", DataType.FLOAT: "f", DataType.DOUBLE: "d",
}


def byte_size(data_type: DataType, bit: int | None, length: int | None, default_string: int = 8) -> int:
    if bit is not None or data_type is DataType.BOOL:
        return 1
    if data_type is DataType.STRING:
        return length or default_string
    return struct.calcsize(_FORMATS[data_type])


def decode_bytes(raw: bytes, data_type: DataType, bit: int | None, little: bool = True) -> Any:
    if bit is not None:
        number = int.from_bytes(raw, "little" if little else "big")
        return bool(number >> bit & 1)
    if data_type is DataType.BOOL:
        return any(raw)
    if data_type is DataType.STRING:
        return raw.split(b"\x00", 1)[0].decode("latin-1").rstrip()
    return struct.unpack(("<" if little else ">") + _FORMATS[data_type], raw)[0]


def encode_bytes(value: Any, data_type: DataType, size: int, little: bool = True) -> bytes:
    if data_type is DataType.BOOL:
        return b"\x01" if value else b"\x00"
    if data_type is DataType.STRING:
        return str(value).encode("latin-1", "replace")[:size].ljust(size, b"\x00")
    return struct.pack(("<" if little else ">") + _FORMATS[data_type], value)


# ---- accesso al bus con python-can ------------------------------------------------------------
class PythonCanTransport:
    def __init__(self, interface: str, channel: str | None, bitrate: int | None, fd: bool = False) -> None:
        self.interface, self.channel, self.bitrate, self.fd = interface, channel, bitrate, fd
        self._bus: Any = None
        self._notifier: Any = None
        self._queue: asyncio.Queue[Any] | None = None

    def describe(self) -> str:
        return f"{self.interface}" + (f" {self.channel}" if self.channel else "") + (f" {self.bitrate} bit/s" if self.bitrate else "")

    async def open(self) -> None:
        try:
            import can
        except ImportError:
            raise ConfigError("driver CAN: manca la libreria python-can (pip install python-can)") from None
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Any] = asyncio.Queue()
        self._queue = queue

        class _Listener(can.Listener):
            def on_message_received(self, msg: Any) -> None:
                loop.call_soon_threadsafe(queue.put_nowait, msg)

            def on_error(self, exc: Exception) -> None:
                loop.call_soon_threadsafe(queue.put_nowait, exc)

        kwargs: dict[str, Any] = {"interface": self.interface}
        if self.channel:
            kwargs["channel"] = self.channel
        if self.bitrate:
            kwargs["bitrate"] = self.bitrate
        if self.fd:
            kwargs["fd"] = True
        self._bus = await asyncio.to_thread(lambda: can.Bus(**kwargs))
        self._notifier = can.Notifier(self._bus, [_Listener()])
        self._message = can.Message

    async def close(self) -> None:
        notifier, bus, self._notifier, self._bus = self._notifier, self._bus, None, None
        try:
            if notifier is not None:
                notifier.stop(timeout=0.5)
        finally:
            if bus is not None:
                await asyncio.to_thread(bus.shutdown)

    async def send(self, frame: CanFrame) -> None:
        if self._bus is None:
            raise ConnectionError("bus CAN chiuso")
        message = self._message(arbitration_id=frame.arbitration_id, data=frame.data, is_extended_id=frame.extended,
                                is_fd=self.fd and len(frame.data) > 8)
        await asyncio.to_thread(self._bus.send, message, 1.0)

    async def recv(self, timeout: float) -> CanFrame | None:
        assert self._queue is not None
        try:
            item = await asyncio.wait_for(self._queue.get(), timeout)
        except asyncio.TimeoutError:
            return None
        if isinstance(item, BaseException):
            raise ConnectionError(f"errore del bus CAN: {describe(item)}")
        if item.is_error_frame or item.is_remote_frame:
            return None
        return CanFrame(item.arbitration_id, bytes(item.data), bool(item.is_extended_id))


def make_transport(settings: dict[str, Any], name: str) -> PythonCanTransport:
    interface = str(settings.get("interface") or "").strip()
    if not interface:
        raise ConfigError(f"connessione {name}: manca l'interfaccia CAN (es. socketcan, pcan, kvaser)")
    channel = str(settings.get("channel") or "").strip() or None
    bitrate = settings.get("bitrate")
    try:
        bitrate = int(bitrate) if bitrate not in (None, "") else None
    except (TypeError, ValueError):
        raise ConfigError(f"connessione {name}: bitrate deve essere un intero (es. 250000)") from None
    return PythonCanTransport(interface, channel, bitrate, _yes(settings.get("fd")))


def _yes(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "si", "sì", "on")


# ---- sorgente CAN ---------------------------------------------------------------------------
class CanTagSource(PollingTagSource):
    """Tag sui frame CAN: aggiornati appena arriva il frame; il polling serve a controllare che
    i frame continuino ad arrivare (`rx_timeout_ms`) e, in CANopen, a leggere gli SDO."""

    driver_label = "CAN"

    def __init__(self, registry: TagRegistry, transport: Any, *, byte_order: str = "little", rx_timeout_ms: float = 0,
                 tx_cycle_ms: float = 0, **kwargs: Any) -> None:
        super().__init__(registry, **kwargs)
        if byte_order not in ("little", "big"):
            raise ConfigError("CAN: byte_order deve essere little o big")
        self.transport = transport
        self.little = byte_order == "little"
        self.rx_timeout_s = max(0.0, float(rx_timeout_ms)) / 1000
        self.tx_cycle_s = max(0.0, float(tx_cycle_ms)) / 1000
        self.addresses: dict[str, Any] = {}
        self.invalid: dict[str, str] = {}
        self._by_frame: dict[tuple[int, bool], list[str]] = {}
        self._frames: dict[tuple[int, bool], tuple[bytes, float]] = {}
        self._tx: dict[tuple[int, bool], bytearray] = {}
        self._tx_sent: set[tuple[int, bool]] = set()
        self._tasks: list[asyncio.Task[None]] = []
        self._bus_error: BaseException | None = None
        for definition in registry:
            try:
                address = self.parse(definition.node_id)
                if isinstance(address, FrameAddress):
                    end = address.byte + byte_size(definition.data_type, address.bit, address.length, 8 - address.byte)
                    if end > 64:
                        raise ValueError(f"il tag occupa i byte {address.byte}-{end - 1}: oltre la lunghezza di un frame")
                    self._by_frame.setdefault(address.key, []).append(definition.name)
                self.addresses[definition.name] = address
            except (ValueError, KeyError) as exc:
                self.invalid[definition.name] = str(exc)

    def parse(self, text: str) -> Any:
        return parse_frame_address(text)

    @classmethod
    def _common(cls, settings: dict[str, Any], spec: Any) -> dict[str, Any]:
        return {
            "byte_order": str(settings.get("byte_order") or "little").lower(),
            "rx_timeout_ms": float(settings.get("rx_timeout_ms") or 0),
            "tx_cycle_ms": float(settings.get("tx_cycle_ms") or 0),
            "name": spec.name,
            "poll_ms": float(settings.get("poll_ms") or 500),
            "timeout_s": float(settings.get("timeout_s") or 1.0),
            "reconnect": settings.get("reconnect") or None,
        }

    @classmethod
    def from_connection(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "CanTagSource":
        from scada_core.connections import driver_settings

        settings = driver_settings(config, spec)
        return cls(registry, make_transport(settings, spec.name), **cls._common(settings, spec))

    # ---- connessione ----
    async def _open(self) -> None:
        await self._stop_tasks()
        await self.transport.close()
        self._frames.clear()
        self._bus_error = None
        await self.transport.open()
        self._tasks = [asyncio.create_task(self._receive_loop(), name=f"can-rx-{self.name}")]
        if self._cyclic_period():
            self._tasks.append(asyncio.create_task(self._cyclic_loop(), name=f"can-tx-{self.name}"))

    async def _close(self) -> None:
        await self._stop_tasks()
        await self.transport.close()

    async def _stop_tasks(self) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _receive_loop(self) -> None:
        try:
            while True:
                frame = await self.transport.recv(1.0)
                if frame is not None:
                    self._on_frame(frame)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._bus_error = exc
            if self._wake is not None:
                self._wake.set()

    def _cyclic_period(self) -> float:
        return self.tx_cycle_s

    async def _cyclic_loop(self) -> None:
        """Rinvio periodico dei frame scritti (dispositivi che vogliono un comando ciclico)."""
        while True:
            await asyncio.sleep(self.tx_cycle_s)
            for key in sorted(self._tx_sent):
                await self.transport.send(CanFrame(key[0], bytes(self._tx[key]), key[1]))

    def _check_bus(self) -> None:
        if self._bus_error is not None:
            raise ConnectionError(describe(self._bus_error))

    def _on_frame(self, frame: CanFrame) -> None:
        key = (frame.arbitration_id, frame.extended)
        self._frames[key] = (frame.data, time.monotonic())
        for name in self._by_frame.get(key, ()):
            if name in self._subscribers:
                self._publish(self._frame_value(name, frame.data))

    def _frame_value(self, name: str, data: bytes) -> TagValue:
        address: FrameAddress = self.addresses[name]
        definition = self.registry.get(name)
        if address.heartbeat:
            state = data[0] & 0x7F if data else 0
            return TagValue(name, soft_coerce(definition, NMT_STATES.get(state, str(state)) if definition.data_type is DataType.STRING else state))
        size = byte_size(definition.data_type, address.bit, address.length, max(1, len(data) - address.byte))
        if len(data) < address.byte + size:
            return TagValue.bad(name, f"frame di {len(data)} byte: il tag ne richiede {address.byte + size}")
        try:
            raw = data[address.byte:address.byte + size]
            value = decode_bytes(raw, definition.data_type, address.bit, self.little)
        except (struct.error, ValueError) as exc:
            return TagValue.bad(name, f"decodifica fallita: {describe(exc)}")
        return TagValue(name, soft_coerce(definition, value))

    def _stale_after(self, address: FrameAddress) -> float:
        if address.heartbeat:
            return self.rx_timeout_s or 3.0
        return self.rx_timeout_s

    # ---- lettura / scrittura ----
    async def _read(self, names: list[str]) -> dict[str, TagValue]:
        self._check_bus()
        results: dict[str, TagValue] = {}
        now = time.monotonic()
        for name in names:
            if name in self.invalid:
                results[name] = TagValue.bad(name, self.invalid[name])
                continue
            address = self.addresses[name]
            if isinstance(address, FrameAddress):
                received = self._frames.get(address.key)
                limit = self._stale_after(address)
                if received is None:
                    results[name] = TagValue.bad(name, f"nessun frame 0x{address.can_id:X} ricevuto")
                elif limit and now - received[1] > limit:
                    results[name] = TagValue.bad(name, f"frame 0x{address.can_id:X} non ricevuto da {now - received[1]:.1f} s")
                else:
                    results[name] = self._frame_value(name, received[0])
            else:
                results[name] = await self._read_other(name, address)
        return results

    async def _read_other(self, name: str, address: Any) -> TagValue:
        return TagValue.bad(name, "indirizzo non supportato")

    async def _write(self, definition: TagDefinition, value: Any) -> None:
        self._check_bus()
        if definition.name in self.invalid:
            raise TagCommunicationError(f"tag {definition.name}: {self.invalid[definition.name]}")
        address = self.addresses[definition.name]
        if isinstance(address, FrameAddress):
            if address.heartbeat:
                raise TagCommunicationError(f"tag {definition.name}: l'heartbeat è di sola lettura")
            await self._write_frame(definition, address, value)
        else:
            await self._write_other(definition, address, value)

    async def _write_other(self, definition: TagDefinition, address: Any, value: Any) -> None:
        raise TagCommunicationError(f"tag {definition.name}: indirizzo non scrivibile")

    def _frame_length(self, key: tuple[int, bool]) -> int:
        """Lunghezza del frame trasmesso: fino all'ultimo byte usato dai tag con quell'ID."""
        end = 1
        for name in self._by_frame.get(key, ()):
            address = self.addresses[name]
            definition = self.registry.get(name)
            end = max(end, address.byte + byte_size(definition.data_type, address.bit, address.length, 8 - address.byte))
        return end

    async def _write_frame(self, definition: TagDefinition, address: FrameAddress, value: Any) -> None:
        key = address.key
        image = self._tx.get(key)
        if image is None:   # i byte non scritti partono dall'ultimo frame ricevuto con lo stesso ID, se c'è
            image = bytearray(self._frames.get(key, (b"", 0.0))[0][: self._frame_length(key)])
            image.extend(b"\x00" * (self._frame_length(key) - len(image)))
            self._tx[key] = image
        if address.bit is not None:
            if value:
                image[address.byte] |= 1 << address.bit
            else:
                image[address.byte] &= ~(1 << address.bit) & 0xFF
        else:
            size = byte_size(definition.data_type, None, address.length, len(image) - address.byte)
            image[address.byte:address.byte + size] = encode_bytes(value, definition.data_type, size, self.little)
        try:
            await self.transport.send(CanFrame(address.can_id, bytes(image), address.extended))
        except Exception as exc:
            raise TagCommunicationError(f"invio del frame 0x{address.can_id:X} fallito: {describe(exc)}") from exc
        self._tx_sent.add(key)
        self._frames[key] = (bytes(image), time.monotonic())   # rilettura: il valore scritto
        self._on_frame(CanFrame(address.can_id, bytes(image), address.extended))


# ---- sorgente CANopen ---------------------------------------------------------------------
class CanOpenTagSource(CanTagSource):
    driver_label = "CANopen"

    def __init__(self, registry: TagRegistry, transport: Any, *, node_id: int = 1, nmt_start: str = "no",
                 sync_ms: float = 0, **kwargs: Any) -> None:
        if not 1 <= node_id <= 127:
            raise ConfigError(f"CANopen: node_id {node_id} fuori intervallo 1-127")
        if nmt_start not in ("no", "nodo", "tutti"):
            raise ConfigError("CANopen: nmt_start deve essere no, nodo o tutti")
        self.node_id = node_id
        self.nmt_start = nmt_start
        self.sync_s = max(0.0, float(sync_ms)) / 1000
        self._sdo_queue: asyncio.Queue[bytes] | None = None
        self._sdo_cob = 0
        super().__init__(registry, transport, **kwargs)

    def parse(self, text: str) -> Any:
        address = parse_canopen_address(text)
        if isinstance(address, FrameAddress) and address.heartbeat and address.can_id == 0x700:
            address = FrameAddress(0x700 + self.node_id, False, heartbeat=True)
        return address

    @classmethod
    def from_connection(cls, registry: TagRegistry, config: ConfigFile, spec: Any) -> "CanOpenTagSource":
        from scada_core.connections import driver_settings

        settings = driver_settings(config, spec)
        return cls(
            registry,
            make_transport(settings, spec.name),
            node_id=int(settings.get("node_id") or 1),
            nmt_start=str(settings.get("nmt_start") or "no").lower(),
            sync_ms=float(settings.get("sync_ms") or 0),
            **cls._common(settings, spec),
        )

    async def _open(self) -> None:
        await super()._open()
        if self.nmt_start != "no":
            target = self.node_id if self.nmt_start == "nodo" else 0
            await self.transport.send(CanFrame(0x000, bytes([0x01, target])))
            logger.info("CANopen {}: NMT start inviato al nodo {}", self.name, target or "tutti")

    def _cyclic_period(self) -> float:
        return min(p for p in (self.tx_cycle_s, self.sync_s, 3600.0) if p)

    async def _cyclic_loop(self) -> None:
        next_tx = next_sync = time.monotonic()
        while True:
            now = time.monotonic()
            if self.sync_s and now >= next_sync:
                await self.transport.send(CanFrame(0x080, b""))
                next_sync = now + self.sync_s
            if self.tx_cycle_s and now >= next_tx:
                for key in sorted(self._tx_sent):
                    await self.transport.send(CanFrame(key[0], bytes(self._tx[key]), key[1]))
                next_tx = now + self.tx_cycle_s
            targets = [t for t, period in ((next_sync, self.sync_s), (next_tx, self.tx_cycle_s)) if period]
            await asyncio.sleep(max(0.001, min(targets) - time.monotonic()))

    def _on_frame(self, frame: CanFrame) -> None:
        if self._sdo_queue is not None and not frame.extended and frame.arbitration_id == self._sdo_cob:
            self._sdo_queue.put_nowait(frame.data)
        super()._on_frame(frame)

    # ---- SDO ----
    async def _sdo(self, node: int, request: bytes) -> bytes:
        self._check_bus()
        assert self._sdo_queue is not None
        while not self._sdo_queue.empty():
            self._sdo_queue.get_nowait()
        await self.transport.send(CanFrame(0x600 + node, request.ljust(8, b"\x00")))
        try:
            reply = await asyncio.wait_for(self._sdo_queue.get(), self.timeout_s)
        except asyncio.TimeoutError:
            raise SdoError(f"il nodo {node} non risponde all'SDO") from None
        if len(reply) < 8:
            raise SdoError(f"risposta SDO di {len(reply)} byte")
        if reply[0] == 0x80:
            raise SdoAbort(struct.unpack("<I", reply[4:8])[0])
        return reply

    async def _sdo_session(self, node: int) -> None:
        self._sdo_queue = asyncio.Queue()
        self._sdo_cob = 0x580 + node

    async def sdo_upload(self, node: int, index: int, sub: int) -> bytes:
        await self._sdo_session(node)
        mux = struct.pack("<HB", index, sub)
        reply = await self._sdo(node, b"\x40" + mux)
        command = reply[0]
        if command >> 5 != 2 or reply[1:4] != mux:
            raise SdoError(f"risposta SDO inattesa ({reply.hex()})")
        if command & 0x02:   # trasferimento accelerato
            unused = (command >> 2) & 0x03 if command & 0x01 else 0
            return bytes(reply[4:8 - unused])
        size = struct.unpack("<I", reply[4:8])[0] if command & 0x01 else None
        data = bytearray()
        toggle = 0
        while True:
            segment = await self._sdo(node, bytes([0x60 | (toggle << 4)]))
            if segment[0] >> 5 != 0 or (segment[0] >> 4) & 1 != toggle:
                raise SdoError("segmento SDO fuori sequenza")
            unused = (segment[0] >> 1) & 0x07
            data.extend(segment[1:8 - unused])
            if segment[0] & 0x01:
                break
            toggle ^= 1
            if len(data) > 4096:
                raise SdoError("oggetto SDO troppo lungo")
        return bytes(data[:size] if size is not None else data)

    async def sdo_download(self, node: int, index: int, sub: int, data: bytes) -> None:
        await self._sdo_session(node)
        mux = struct.pack("<HB", index, sub)
        if len(data) <= 4:
            command = 0x23 | ((4 - len(data)) << 2)
            reply = await self._sdo(node, bytes([command]) + mux + data)
            if reply[0] != 0x60:
                raise SdoError(f"risposta SDO inattesa ({reply.hex()})")
            return
        reply = await self._sdo(node, b"\x21" + mux + struct.pack("<I", len(data)))
        if reply[0] != 0x60:
            raise SdoError(f"risposta SDO inattesa ({reply.hex()})")
        toggle = 0
        for offset in range(0, len(data), 7):
            chunk = data[offset:offset + 7]
            last = offset + 7 >= len(data)
            command = (toggle << 4) | ((7 - len(chunk)) << 1) | (1 if last else 0)
            reply = await self._sdo(node, bytes([command]) + chunk)
            if reply[0] != (0x20 | (toggle << 4)):
                raise SdoError("conferma del segmento SDO errata")
            toggle ^= 1

    async def _read_other(self, name: str, address: SdoAddress) -> TagValue:
        definition = self.registry.get(name)
        node = address.node or self.node_id
        try:
            raw = await self.sdo_upload(node, address.index, address.sub)
        except SdoError as exc:
            return TagValue.bad(name, str(exc))
        try:
            if address.bit is not None:
                value: Any = bool(int.from_bytes(raw, "little") >> address.bit & 1)
            elif definition.data_type is DataType.STRING:
                value = decode_bytes(raw[: address.length or len(raw)], DataType.STRING, None)
            else:
                size = byte_size(definition.data_type, None, None)
                if len(raw) < size and definition.data_type.is_integer:   # oggetto più corto del tag (es. UINT8 letto come Int)
                    raw = raw.ljust(size, b"\x00")
                value = decode_bytes(raw[:size], definition.data_type, None, True)
        except (struct.error, ValueError) as exc:
            return TagValue.bad(name, f"decodifica fallita ({len(raw)} byte): {describe(exc)}")
        return TagValue(name, soft_coerce(definition, value))

    async def _write_other(self, definition: TagDefinition, address: SdoAddress, value: Any) -> None:
        node = address.node or self.node_id
        try:
            if address.bit is not None:
                current = await self.sdo_upload(node, address.index, address.sub)
                number = int.from_bytes(current, "little")
                number = number | (1 << address.bit) if value else number & ~(1 << address.bit)
                data = number.to_bytes(len(current), "little")
            else:
                size = byte_size(definition.data_type, None, address.length, len(str(value)))
                data = encode_bytes(value, definition.data_type, size, True)
            await self.sdo_download(node, address.index, address.sub, data)
        except SdoError as exc:
            raise TagCommunicationError(f"scrittura SDO di {definition.name} fallita: {exc}") from exc
        except Exception as exc:
            raise TagCommunicationError(f"scrittura SDO di {definition.name} fallita: {describe(exc)}") from exc


# ---- prove di connessione ---------------------------------------------------------------------
def probe_connection(config: ConfigFile, spec: Any) -> str:
    """Apre il bus e ascolta per un secondo."""
    source = CanTagSource.from_connection(TagRegistry(), config, spec)

    async def run() -> str:
        await source.transport.open()
        ids: dict[int, int] = {}
        try:
            deadline = time.monotonic() + 1.0
            while (remaining := deadline - time.monotonic()) > 0:
                frame = await source.transport.recv(remaining)
                if frame is not None:
                    ids[frame.arbitration_id] = ids.get(frame.arbitration_id, 0) + 1
        finally:
            await source.transport.close()
        if not ids:
            return f"bus {source.transport.describe()} aperto, nessun frame ricevuto in 1 s"
        shown = ", ".join(f"0x{i:X}" for i in sorted(ids)[:12]) + (" …" if len(ids) > 12 else "")
        return f"bus {source.transport.describe()} aperto: {sum(ids.values())} frame in 1 s, ID {shown}"

    return asyncio.run(run())


def probe_canopen(config: ConfigFile, spec: Any) -> str:
    """Legge via SDO tipo (0x1000) e nome (0x1008) del nodo della connessione."""
    source = CanOpenTagSource.from_connection(TagRegistry(), config, spec)

    async def run() -> str:
        source._wake = asyncio.Event()
        await CanTagSource._open(source)
        try:
            device_type = struct.unpack("<I", (await source.sdo_upload(source.node_id, 0x1000, 0)).ljust(4, b"\x00")[:4])[0]
            try:
                name = (await source.sdo_upload(source.node_id, 0x1008, 0)).split(b"\x00", 1)[0].decode("latin-1").strip()
            except SdoError:
                name = ""
        finally:
            await source._close()
        text = f"nodo {source.node_id} su {source.transport.describe()}: profilo CiA {device_type & 0xFFFF}"
        return text + (f", {name}" if name else "")

    try:
        return asyncio.run(run())
    except SdoError as exc:
        raise TagCommunicationError(str(exc)) from exc
