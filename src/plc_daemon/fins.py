"""Protocollo Omron FINS (UDP e TCP) per PLC CJ, CS, CP e NJ/NX (variabili mappate in memoria).

Indirizzi (maiuscole o minuscole):
  D100        parola dell'area DM                 D100.05    bit 5 di D100
  CIO100 o 100   parola CIO                       100.01     bit 1 di CIO100
  W10, H5, A200  aree Work, Holding, Auxiliary    W10.15     bit
  E0_100      parola 100 del banco EM 0 (banchi 0-C, anche E0:100)
  T5, C5      valore attuale (PV) di timer e contatori
  D200[20]    stringa di 20 caratteri (10 parole) a partire da D200
Le dimensioni seguono il tipo del tag: Int/UInt/Word 1 parola, DInt/UDInt/Real 2, LInt/LReal 4.
Nei valori su più parole la parola meno significativa è al primo indirizzo (convenzione
Omron); `word_order: high_first` per l'ordine opposto. Nelle stringhe il primo carattere è nel
byte alto della prima parola.
"""

from __future__ import annotations

import asyncio
import re
import socket
import struct
from dataclasses import dataclass
from typing import Any

from scada_core.models import DataType

# codici area (modalità CS/CJ): (parola, bit)
AREAS: dict[str, tuple[int, int]] = {
    "CIO": (0xB0, 0x30),
    "W": (0xB1, 0x31),
    "H": (0xB2, 0x32),
    "A": (0xB3, 0x33),
    "D": (0x82, 0x02),
    "T": (0x89, 0x09),   # PV timer (parola) / flag di completamento (bit)
    "C": (0x89, 0x09),   # PV contatori: indirizzo + 0x8000
}
for _bank in range(13):
    AREAS[f"E{_bank:X}"] = (0xA0 + _bank, 0x20 + _bank)
AREA_NAMES = {"CIO": "CIO", "W": "Work", "H": "Holding", "A": "Auxiliary", "D": "DM", "T": "Timer", "C": "Counter"}

MAX_WORDS = 990          # parole per lettura (limite pratico di un frame FINS)
MERGE_GAP = 32           # parole vuote accettate per unire due letture vicine
FINS_PORT = 9600

_ADDRESS = re.compile(
    r"^\s*(?:(?P<area>CIO|DM|D|W|WR|H|HR|A|AR|T|TIM|C|CNT)|E(?P<bank>[0-9A-C])[_:])?"
    r"(?P<word>\d+)(?:\.(?P<bit>\d{1,2}))?(?:\[(?P<length>\d+)\])?\s*$",
    re.IGNORECASE,
)
_AREA_ALIASES = {"DM": "D", "WR": "W", "HR": "H", "AR": "A", "TIM": "T", "CNT": "C"}


class FinsError(Exception):
    """Risposta FINS con codice di errore."""


@dataclass(frozen=True)
class FinsAddress:
    area: str            # CIO, W, H, A, D, T, C, E0..EC
    word: int
    bit: int | None = None
    length: int | None = None    # caratteri (stringhe)

    @property
    def word_code(self) -> int:
        return AREAS[self.area][0]

    @property
    def bit_code(self) -> int:
        return AREAS[self.area][1]

    @property
    def wire_word(self) -> int:
        return self.word + (0x8000 if self.area == "C" else 0)

    def __str__(self) -> str:
        area = f"{self.area}_" if self.area.startswith("E") else ("" if self.area == "CIO" else self.area)
        text = f"{area}{self.word}"
        if self.bit is not None:
            text += f".{self.bit:02d}"
        if self.length:
            text += f"[{self.length}]"
        return text


def parse_address(text: str) -> FinsAddress:
    match = _ADDRESS.match(str(text))
    if not match:
        raise ValueError(f"indirizzo Omron {text!r} non valido (es. D100, D100.05, CIO10.01, W20, H5, E0_100, D200[20])")
    if match["bank"]:
        area = f"E{match['bank'].upper()}"
    else:
        area = (match["area"] or "CIO").upper()
        area = _AREA_ALIASES.get(area, area)
    word = int(match["word"])
    bit = int(match["bit"]) if match["bit"] is not None else None
    length = int(match["length"]) if match["length"] else None
    limit = 0x7FFF if area == "C" else 0xFFFF
    if word > limit:
        raise ValueError(f"indirizzo {text!r}: parola {word} fuori intervallo")
    if bit is not None and bit > 15:
        raise ValueError(f"indirizzo {text!r}: bit {bit} fuori intervallo 0-15")
    if bit is not None and length:
        raise ValueError(f"indirizzo {text!r}: un bit non può avere una lunghezza")
    return FinsAddress(area, word, bit, length)


def validate_address(text: str) -> str:
    try:
        parse_address(text)
    except ValueError as exc:
        return str(exc)
    return ""


def word_count(address: FinsAddress, data_type: DataType) -> int:
    if address.bit is not None:
        return 1
    if data_type is DataType.STRING:
        return max(1, ((address.length or 2) + 1) // 2)
    if data_type in (DataType.INT32, DataType.UINT32, DataType.FLOAT):
        return 2
    if data_type in (DataType.INT64, DataType.UINT64, DataType.DOUBLE):
        return 4
    return 1


_FORMATS = {
    DataType.INT16: "h", DataType.UINT16: "H", DataType.INT32: "i", DataType.UINT32: "I",
    DataType.INT64: "q", DataType.UINT64: "Q", DataType.FLOAT: "f", DataType.DOUBLE: "d",
}


def decode(words: list[int], address: FinsAddress, data_type: DataType, high_first: bool = False) -> Any:
    """Valore Python dalle parole lette (già della lunghezza giusta)."""
    if address.bit is not None:
        return bool((words[0] >> address.bit) & 1)
    if data_type is DataType.BOOL:
        return words[0] != 0
    if data_type is DataType.STRING:
        raw = b"".join(struct.pack(">H", w) for w in words)[: address.length or len(words) * 2]
        return raw.split(b"\x00", 1)[0].decode("latin-1").rstrip()
    if data_type in (DataType.BYTE, DataType.SBYTE):
        low = words[0] & 0xFF
        return low - 256 if data_type is DataType.SBYTE and low > 127 else low
    ordered = words if high_first else list(reversed(words))
    raw = b"".join(struct.pack(">H", w) for w in ordered)
    return struct.unpack(">" + _FORMATS[data_type], raw)[0]


def encode(value: Any, address: FinsAddress, data_type: DataType, high_first: bool = False) -> list[int]:
    """Parole da scrivere per `value` (già convertito nel tipo del tag). Non per i bit."""
    if data_type is DataType.BOOL:
        return [1 if value else 0]
    if data_type is DataType.STRING:
        count = word_count(address, data_type)
        raw = str(value).encode("latin-1", "replace")[: count * 2].ljust(count * 2, b"\x00")
        return [struct.unpack(">H", raw[i:i + 2])[0] for i in range(0, len(raw), 2)]
    if data_type in (DataType.BYTE, DataType.SBYTE):
        return [int(value) & 0xFF]
    raw = struct.pack(">" + _FORMATS[data_type], value)
    words = [struct.unpack(">H", raw[i:i + 2])[0] for i in range(0, len(raw), 2)]
    return words if high_first else list(reversed(words))


def plan_reads(items: list[tuple[FinsAddress, int]]) -> list[tuple[str, int, int]]:
    """Letture a blocchi: (area, prima parola, quante parole) che coprono tutti gli `items`
    (indirizzo, parole), unendo quelli vicini della stessa area."""
    by_area: dict[str, list[tuple[int, int]]] = {}
    for address, count in items:
        by_area.setdefault(address.area, []).append((address.word, address.word + count))
    blocks = []
    for area, spans in by_area.items():
        spans.sort()
        start, end = spans[0]
        for s, e in spans[1:]:
            if s <= end + MERGE_GAP and max(end, e) - start <= MAX_WORDS:
                end = max(end, e)
            else:
                blocks.append((area, start, end - start))
                start, end = s, e
        blocks.append((area, start, end - start))
    return blocks


# ---- frame ----------------------------------------------------------------------------
def build_frame(command: bytes, params: bytes, *, dna: int, da1: int, da2: int, sa1: int, sid: int) -> bytes:
    header = bytes([0x80, 0x00, 0x02, dna & 0xFF, da1 & 0xFF, da2 & 0xFF, 0x00, sa1 & 0xFF, 0x00, sid & 0xFF])
    return header + command + params


def parse_response(frame: bytes, command: bytes) -> tuple[int, bytes]:
    """(sid, dati) di una risposta; FinsError se il PLC segnala un errore."""
    if len(frame) < 14:
        raise FinsError(f"risposta FINS troppo corta ({len(frame)} byte)")
    if frame[10:12] != command:
        raise FinsError(f"risposta FINS a un altro comando ({frame[10:12].hex()})")
    main, sub = frame[12] & 0x7F, frame[13] & 0x3F   # tolti i flag di relè di rete e di errore CPU
    if main or sub:
        raise FinsError(f"il PLC ha risposto con il codice di errore {main:02X}{sub:02X} ({_END_CODES.get((main, sub), 'vedi manuale FINS')})")
    return frame[9], frame[14:]


_END_CODES = {
    (0x01, 0x01): "nodo locale non in rete",
    (0x02, 0x01): "nodo di destinazione non in rete",
    (0x02, 0x05): "timeout di risposta",
    (0x04, 0x01): "comando non supportato",
    (0x11, 0x01): "area di memoria inesistente",
    (0x11, 0x03): "indirizzo fuori intervallo",
    (0x11, 0x04): "indirizzo fuori intervallo",
    (0x21, 0x01): "area protetta in scrittura",
    (0x22, 0x01): "non eseguibile in modalità RUN",
    (0x22, 0x02): "non eseguibile in modalità MONITOR",
}

READ = b"\x01\x01"
WRITE = b"\x01\x02"
CONTROLLER_DATA = b"\x05\x01"


class FinsClient:
    """Client FINS asincrono. Le richieste sono una alla volta (chi lo usa le serializza)."""

    def __init__(
        self,
        host: str,
        port: int = FINS_PORT,
        *,
        protocol: str = "udp",
        dest_node: int | None = None,
        source_node: int | None = None,
        dest_net: int = 0,
        dest_unit: int = 0,
        timeout_s: float = 2.0,
    ) -> None:
        self.host = host
        self.port = port
        self.protocol = protocol.lower()
        self.dest_node = dest_node
        self.source_node = source_node
        self.dest_net = dest_net
        self.dest_unit = dest_unit
        self.timeout_s = timeout_s
        self._sid = 0
        self._udp: asyncio.DatagramTransport | None = None
        self._queue: asyncio.Queue[bytes] | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        if self.dest_node is None:
            self.dest_node = _last_octet(self.host)
        if self.protocol == "tcp":
            self._reader, self._writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout_s)
            client = struct.pack(">I", self.source_node or 0)   # 0 = nodo assegnato dal PLC
            self._writer.write(b"FINS" + struct.pack(">III", 12, 0, 0) + client)
            await self._writer.drain()
            reply = await asyncio.wait_for(self._reader.readexactly(24), self.timeout_s)
            if reply[:4] != b"FINS" or struct.unpack(">I", reply[12:16])[0] != 0:
                raise FinsError(f"handshake FINS/TCP rifiutato ({reply[12:16].hex()})")
            self.source_node = struct.unpack(">I", reply[16:20])[0] & 0xFF
            self.dest_node = struct.unpack(">I", reply[20:24])[0] & 0xFF
            return
        self._queue = asyncio.Queue()
        queue = self._queue

        class _Protocol(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr: Any) -> None:
                queue.put_nowait(data)

        transport, _ = await loop.create_datagram_endpoint(_Protocol, remote_addr=(self.host, self.port))
        self._udp = transport  # type: ignore[assignment]
        if self.source_node is None:
            sockname = transport.get_extra_info("sockname")
            self.source_node = _last_octet(sockname[0]) if sockname else 1

    async def close(self) -> None:
        if self._udp is not None:
            self._udp.close()
            self._udp = None
        if self._writer is not None:
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except Exception:
                pass
            self._writer = self._reader = None

    @property
    def is_open(self) -> bool:
        return self._udp is not None or self._writer is not None

    async def request(self, command: bytes, params: bytes = b"") -> bytes:
        if not self.is_open:
            raise ConnectionError("connessione FINS non aperta")
        self._sid = (self._sid + 1) % 256
        frame = build_frame(command, params, dna=self.dest_net, da1=self.dest_node or 0, da2=self.dest_unit,
                            sa1=self.source_node or 0, sid=self._sid)
        if self._writer is not None:
            assert self._reader is not None
            self._writer.write(b"FINS" + struct.pack(">III", len(frame) + 8, 2, 0) + frame)
            await self._writer.drain()
            while True:
                head = await asyncio.wait_for(self._reader.readexactly(16), self.timeout_s)
                length, cmd, err = struct.unpack(">III", head[4:16])
                body = await asyncio.wait_for(self._reader.readexactly(length - 8), self.timeout_s)
                if err:
                    raise FinsError(f"errore FINS/TCP {err}")
                if cmd == 2:
                    sid, data = parse_response(body, command)
                    if sid == self._sid:
                        return data
        assert self._udp is not None and self._queue is not None
        while not self._queue.empty():   # risposte tardive di richieste scadute
            self._queue.get_nowait()
        self._udp.sendto(frame)
        deadline = asyncio.get_running_loop().time() + self.timeout_s
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"nessuna risposta FINS da {self.host}:{self.port} entro {self.timeout_s} s")
            response = await asyncio.wait_for(self._queue.get(), remaining)
            sid, data = parse_response(response, command)
            if sid == self._sid:
                return data

    async def read_words(self, area: str, word: int, count: int) -> list[int]:
        address = FinsAddress(area, word)
        params = bytes([address.word_code]) + struct.pack(">HBH", address.wire_word, 0, count)
        data = await self.request(READ, params)
        if len(data) < count * 2:
            raise FinsError(f"risposta FINS incompleta ({len(data)} byte invece di {count * 2})")
        return list(struct.unpack(f">{count}H", data[: count * 2]))

    async def write_words(self, address: FinsAddress, words: list[int]) -> None:
        params = bytes([address.word_code]) + struct.pack(">HBH", address.wire_word, 0, len(words))
        await self.request(WRITE, params + struct.pack(f">{len(words)}H", *words))

    async def write_bit(self, address: FinsAddress, value: bool) -> None:
        params = bytes([address.bit_code]) + struct.pack(">HBH", address.wire_word, address.bit or 0, 1)
        await self.request(WRITE, params + (b"\x01" if value else b"\x00"))

    async def controller_model(self) -> str:
        data = await self.request(CONTROLLER_DATA, b"\x00")
        return data[:20].split(b"\x00", 1)[0].decode("latin-1").strip() or "modello sconosciuto"


def _last_octet(host: str) -> int:
    try:
        return int(socket.gethostbyname(host).rsplit(".", 1)[1])
    except (OSError, ValueError, IndexError):
        return 0
