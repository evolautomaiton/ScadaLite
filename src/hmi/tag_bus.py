"""Bus eventi Qt che disaccoppia i widget dalla sorgente dati.

I widget conoscono solo il `TagBus`: si iscrivono per nome tag e chiedono scritture.
Chi alimenta il bus (bridge verso una `TagSource` OPC UA, mock, o un test) è intercambiabile.
`publish` e `report_*` sono thread-safe: i segnali emessi da un altro thread vengono
consegnati nel thread GUI (connessione queued automatica di Qt).
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any, Callable

from PySide6.QtCore import QObject, Signal, Slot

from scada_core.models import TagValue

if TYPE_CHECKING:
    from .history import HistoryProvider

RECENT_MAX = 20_000  # campioni recenti tenuti per tag (trend aperti dopo l'avvio)

TagListener = Callable[[TagValue], None]
TagWriter = Callable[[str, Any], None]


class TagBus(QObject):
    tag_updated = Signal(object)  # TagValue, già nel thread GUI
    write_failed = Signal(str, str)  # nome tag, messaggio
    connection_changed = Signal(bool)
    connection_status_changed = Signal(str, bool)  # nome connessione, connessa

    _incoming = Signal(object)
    _incoming_error = Signal(str, str)
    _incoming_connection = Signal(bool)
    _incoming_status = Signal(str, bool)

    def __init__(self, writer: TagWriter | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._writer = writer
        self._listeners: dict[str, list[TagListener]] = defaultdict(list)
        self._cache: dict[str, TagValue] = {}
        self._recent: dict[str, deque[TagValue]] = defaultdict(lambda: deque(maxlen=RECENT_MAX))
        self.history: HistoryProvider | None = None  # storico su DB per i trend (facoltativo)
        self._connected = False
        self._incoming.connect(self._deliver)
        self._incoming_error.connect(self.write_failed)
        self._incoming_connection.connect(self._set_connected)
        self._incoming_status.connect(self._set_status)
        self.connection_states: dict[str, bool] = {}  # per connessione (PLC)

    # ---- lato widget (thread GUI) -----------------------------------------
    def subscribe(self, name: str, listener: TagListener) -> None:
        self._listeners[name].append(listener)
        cached = self._cache.get(name)
        if cached is not None:
            listener(cached)

    def unsubscribe(self, name: str, listener: TagListener) -> None:
        listeners = self._listeners.get(name, [])
        if listener in listeners:
            listeners.remove(listener)

    def last_value(self, name: str) -> TagValue | None:
        return self._cache.get(name)

    def recent(self, name: str) -> list[TagValue]:
        """Valori ricevuti dall'avvio dell'HMI (al massimo RECENT_MAX), dal più vecchio."""
        return list(self._recent.get(name, ()))

    def write(self, name: str, value: Any) -> None:
        if self._writer is None:
            self.write_failed.emit(name, "nessuna sorgente collegata")
            return
        try:
            self._writer(name, value)
        except Exception as exc:  # errori sincroni (validazione)
            self.write_failed.emit(name, str(exc))

    def set_writer(self, writer: TagWriter | None) -> None:
        self._writer = writer

    @property
    def connected(self) -> bool:
        return self._connected

    # ---- lato sorgente (qualunque thread) ---------------------------------
    def publish(self, value: TagValue) -> None:
        self._incoming.emit(value)

    def report_write_error(self, name: str, message: str) -> None:
        self._incoming_error.emit(name, message)

    def report_connection(self, connected: bool) -> None:
        self._incoming_connection.emit(connected)

    def report_connection_status(self, name: str, connected: bool) -> None:
        self._incoming_status.emit(name, connected)

    def reset_connections(self, names: list[str]) -> None:
        """Nuovo elenco di connessioni (dopo una modifica della configurazione), tutte non connesse."""
        self.connection_states = {name: False for name in names}
        self._connected = False
        self.connection_changed.emit(False)

    # ---- interno ---------------------------------------------------------
    @Slot(object)
    def _deliver(self, value: TagValue) -> None:
        self._cache[value.name] = value
        self._recent[value.name].append(value)
        for listener in list(self._listeners.get(value.name, ())):
            listener(value)
        self.tag_updated.emit(value)

    @Slot(str, bool)
    def _set_status(self, name: str, connected: bool) -> None:
        self.connection_states[name] = connected
        self.connection_status_changed.emit(name, connected)

    @Slot(bool)
    def _set_connected(self, connected: bool) -> None:
        if connected != self._connected:
            self._connected = connected
            self.connection_changed.emit(connected)
