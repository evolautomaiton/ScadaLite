"""Bus eventi Qt che disaccoppia i widget dalla sorgente dati.

I widget conoscono solo il `TagBus`: si iscrivono per nome tag e chiedono scritture.
Chi alimenta il bus (bridge verso una `TagSource` OPC UA, mock, o un test) è intercambiabile.
`publish` e `report_*` sono thread-safe: i segnali emessi da un altro thread vengono
consegnati nel thread GUI (connessione queued automatica di Qt).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal, Slot

from scada_core.models import TagValue

TagListener = Callable[[TagValue], None]
TagWriter = Callable[[str, Any], None]


class TagBus(QObject):
    tag_updated = Signal(object)  # TagValue, già nel thread GUI
    write_failed = Signal(str, str)  # nome tag, messaggio
    connection_changed = Signal(bool)

    _incoming = Signal(object)
    _incoming_error = Signal(str, str)
    _incoming_connection = Signal(bool)

    def __init__(self, writer: TagWriter | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._writer = writer
        self._listeners: dict[str, list[TagListener]] = defaultdict(list)
        self._cache: dict[str, TagValue] = {}
        self._connected = False
        self._incoming.connect(self._deliver)
        self._incoming_error.connect(self.write_failed)
        self._incoming_connection.connect(self._set_connected)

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

    # ---- interno ---------------------------------------------------------
    @Slot(object)
    def _deliver(self, value: TagValue) -> None:
        self._cache[value.name] = value
        for listener in list(self._listeners.get(value.name, ())):
            listener(value)
        self.tag_updated.emit(value)

    @Slot(bool)
    def _set_connected(self, connected: bool) -> None:
        if connected != self._connected:
            self._connected = connected
            self.connection_changed.emit(connected)
