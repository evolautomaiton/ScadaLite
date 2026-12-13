"""Parti comuni dei driver «in ascolto» (NMEA 0183, NMEA 2000): i dispositivi trasmettono da soli,
senza richieste. I tag si aggiornano a ogni messaggio ricevuto; il polling serve solo a controllare
che i dati continuino ad arrivare (`rx_timeout_ms`: oltre, il tag diventa BAD).

Trasporti a righe di testo, usati da NMEA 0183 e dai gateway NMEA 2000 in formato RAW:
  /dev/ttyUSB0, COM3          porta seriale (pyserial)
  tcp://192.168.1.20:10110    client TCP (multiplexer, gateway Wi-Fi/Ethernet)
  udp://:10110                ascolto UDP su tutte le interfacce (udp://192.168.1.5:10110 su una sola)
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from typing import Any, Protocol

from scada_core.errors import ConfigError, TagCommunicationError
from scada_core.models import TagDefinition, TagValue
from scada_core.registry import TagRegistry

from .polling import PollingTagSource, describe

SILENCE_RECONNECT_S = 30.0   # TCP: nessun dato per così tanto = connessione riaperta


class LineTransport(Protocol):
    reconnect_on_silence: bool

    async def open(self) -> None: ...
    async def close(self) -> None: ...
    async def readline(self, timeout: float) -> str | None: ...
    def describe(self) -> str: ...


class _QueueLines:
    """Righe raccolte in una coda (da un thread o da un protocollo asyncio)."""

    reconnect_on_silence = False

    def __init__(self) -> None:
        self._queue: asyncio.Queue[Any] | None = None

    async def readline(self, timeout: float) -> str | None:
        if self._queue is None:
            raise ConnectionError("porta chiusa")
        try:
            item = await asyncio.wait_for(self._queue.get(), timeout)
        except asyncio.TimeoutError:
            return None
        if isinstance(item, BaseException):
            raise ConnectionError(describe(item))
        return item


def _split_lines(buffer: bytearray, put: Any) -> None:
    """Estrae dal buffer le righe complete (CR/LF) e le passa a `put`; il resto resta nel buffer."""
    while True:
        positions = [p for p in (buffer.find(b"\n"), buffer.find(b"\r")) if p >= 0]
        if not positions:
            if len(buffer) > 4096:          # niente fine riga: dati non testuali o velocità sbagliata
                buffer.clear()
            return
        cut = min(positions)
        line = bytes(buffer[:cut]).decode("ascii", "replace").strip()
        del buffer[:cut + 1]
        if line:
            put(line)


class SerialLines(_QueueLines):
    """Porta seriale letta da un thread dedicato."""

    def __init__(self, port: str, baudrate: int) -> None:
        super().__init__()
        self.port, self.baudrate = port, baudrate
        self._serial: Any = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def describe(self) -> str:
        return f"{self.port} {self.baudrate} bit/s"

    async def open(self) -> None:
        try:
            import serial
        except ImportError:
            raise ConfigError("porta seriale: manca la libreria pyserial (pip install pyserial)") from None
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Any] = asyncio.Queue()
        self._serial = await asyncio.to_thread(lambda: serial.Serial(port=self.port, baudrate=self.baudrate, timeout=0.3))
        self._queue = queue
        self._stop = threading.Event()
        port, stop = self._serial, self._stop

        def reader() -> None:
            buffer = bytearray()
            put = lambda line: loop.call_soon_threadsafe(queue.put_nowait, line)  # noqa: E731
            while not stop.is_set():
                try:
                    chunk = port.read(max(1, port.in_waiting or 1))
                except Exception as exc:     # porta scollegata
                    if not stop.is_set():
                        loop.call_soon_threadsafe(queue.put_nowait, exc)
                    return
                if chunk:
                    buffer.extend(chunk)
                    _split_lines(buffer, put)

        self._thread = threading.Thread(target=reader, name=f"serial-{self.port}", daemon=True)
        self._thread.start()

    async def close(self) -> None:
        self._stop.set()
        port, self._serial = self._serial, None
        if port is not None:
            try:
                await asyncio.to_thread(port.close)
            except Exception:
                pass
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 1.0)
            self._thread = None
        self._queue = None


class TcpLines:
    reconnect_on_silence = True

    def __init__(self, host: str, port: int, timeout_s: float = 5.0) -> None:
        self.host, self.port, self.timeout_s = host, port, timeout_s
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    def describe(self) -> str:
        return f"tcp://{self.host}:{self.port}"

    async def open(self) -> None:
        self._reader, self._writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout_s)

    async def close(self) -> None:
        writer, self._writer, self._reader = self._writer, None, None
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 1.0)
            except Exception:
                pass

    async def readline(self, timeout: float) -> str | None:
        if self._reader is None:
            raise ConnectionError("connessione chiusa")
        try:
            raw = await asyncio.wait_for(self._reader.readline(), timeout)
        except asyncio.TimeoutError:
            return None
        except ValueError:                   # riga oltre il limite: dati non testuali
            raise ConnectionError("riga troppo lunga: il dispositivo non invia testo NMEA") from None
        if not raw:
            raise ConnectionError("connessione chiusa dal dispositivo")
        return raw.decode("ascii", "replace").strip()


class UdpLines(_QueueLines):
    def __init__(self, host: str, port: int) -> None:
        super().__init__()
        self.host, self.port = host or "0.0.0.0", port
        self._transport: asyncio.DatagramTransport | None = None

    def describe(self) -> str:
        return f"udp://{'' if self.host == '0.0.0.0' else self.host}:{self.port}"

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Any] = asyncio.Queue()

        class _Protocol(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr: Any) -> None:
                _split_lines(bytearray(data) + b"\n", queue.put_nowait)

            def error_received(self, exc: Exception) -> None:
                queue.put_nowait(exc)

        sock = socket.socket(socket.AF_INET6 if ":" in self.host else socket.AF_INET, socket.SOCK_DGRAM)
        try:   # più processi (HMI, accesso remoto, daemon) ricevono lo stesso traffico broadcast
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind((self.host, self.port))
            sock.setblocking(False)
        except OSError:
            sock.close()
            raise
        self._transport, _ = await loop.create_datagram_endpoint(_Protocol, sock=sock)
        self._queue = queue

    async def close(self) -> None:
        transport, self._transport = self._transport, None
        if transport is not None:
            transport.close()
        self._queue = None


def make_line_transport(port: str, baudrate: int | None, name: str, timeout_s: float = 5.0) -> LineTransport:
    text = str(port or "").strip()
    if not text:
        raise ConfigError(f"connessione {name}: manca la porta (seriale, tcp://host:porta o udp://:porta)")
    lower = text.lower()
    if lower.startswith(("tcp://", "udp://")):
        host, _, number = text[6:].rstrip("/").rpartition(":")
        try:
            port_number = int(number)
            if not 0 < port_number < 65536:
                raise ValueError
        except ValueError:
            raise ConfigError(f"connessione {name}: {text!r} non valido (atteso {lower[:6]}host:porta)") from None
        host = host.strip("[]")
        if lower.startswith("tcp://"):
            if not host:
                raise ConfigError(f"connessione {name}: {text!r} senza indirizzo (atteso tcp://host:porta)")
            return TcpLines(host, port_number, timeout_s)
        return UdpLines(host, port_number)
    return SerialLines(text, int(baudrate or 4800))


# ---- sorgente in ascolto --------------------------------------------------------------------
class ListeningTagSource(PollingTagSource):
    """Base dei driver in ascolto: `parse` (indirizzo → oggetto), `_open_transport`,
    `_close_transport`, `_receive_once` (riceve e chiama `_update`)."""

    driver_label = "bus"

    def __init__(self, registry: TagRegistry, *, rx_timeout_ms: float = 5000, **kwargs: Any) -> None:
        super().__init__(registry, **kwargs)
        self.rx_timeout_s = max(0.0, float(rx_timeout_ms)) / 1000
        self.addresses: dict[str, Any] = {}
        self.invalid: dict[str, str] = {}
        self._values: dict[str, tuple[TagValue, float]] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._error: BaseException | None = None
        self._last_rx = 0.0
        for definition in registry:
            try:
                self.addresses[definition.name] = self.parse(definition.node_id)
            except (ValueError, KeyError) as exc:
                self.invalid[definition.name] = str(exc)

    # ---- da implementare ----
    def parse(self, text: str) -> Any:
        raise NotImplementedError

    async def _open_transport(self) -> None:
        raise NotImplementedError

    async def _close_transport(self) -> None:
        raise NotImplementedError

    async def _receive_once(self) -> None:
        raise NotImplementedError

    @property
    def silence_reconnect(self) -> bool:
        """True se un lungo silenzio va trattato come connessione persa (client TCP)."""
        return bool(getattr(getattr(self, "transport", None), "reconnect_on_silence", False))

    def missing_text(self, name: str) -> str:
        return "nessun dato ricevuto"

    def _computed(self, name: str, address: Any) -> TagValue | None:
        """Valore calcolato alla lettura (es. bersagli AIS); None = valore dai messaggi ricevuti."""
        return None

    # ---- connessione ----
    async def _open(self) -> None:
        await self._stop_tasks()
        await self._close_transport()
        self._values.clear()
        self._error = None
        await self._open_transport()
        self._last_rx = time.monotonic()
        self._tasks = [asyncio.create_task(self._receive_loop(), name=f"rx-{self.name}")]

    async def _close(self) -> None:
        await self._stop_tasks()
        await self._close_transport()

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
                await self._receive_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._error = exc
            if self._wake is not None:
                self._wake.set()

    def _received(self) -> None:
        self._last_rx = time.monotonic()

    def _update(self, name: str, value: TagValue) -> None:
        self._values[name] = (value, time.monotonic())
        if name in self._subscribers:
            self._publish(value)

    # ---- lettura / scrittura ----
    async def _read(self, names: list[str]) -> dict[str, TagValue]:
        if self._error is not None:
            raise ConnectionError(describe(self._error))
        now = time.monotonic()
        if self.silence_reconnect and now - self._last_rx > SILENCE_RECONNECT_S:
            raise ConnectionError(f"nessun dato da {SILENCE_RECONNECT_S:.0f} s")
        results: dict[str, TagValue] = {}
        for name in names:
            if name in self.invalid:
                results[name] = TagValue.bad(name, self.invalid[name])
                continue
            computed = self._computed(name, self.addresses[name])
            if computed is not None:
                results[name] = computed
                continue
            cached = self._values.get(name)
            if cached is None:
                results[name] = TagValue.bad(name, self.missing_text(name))
            elif self.rx_timeout_s and now - cached[1] > self.rx_timeout_s:
                results[name] = TagValue.bad(name, f"dato non ricevuto da {now - cached[1]:.1f} s")
            else:
                results[name] = cached[0]
        return results

    async def _write(self, definition: TagDefinition, value: Any) -> None:
        raise TagCommunicationError(f"tag {definition.name}: il driver {self.driver_label} è di sola lettura")
