"""Allarmi nell'HMI: valutazione sui valori del bus, elenco allarmi e riconoscimento.

`AlarmManager` alimenta un `AlarmEngine` con i valori del `TagBus` e tiene uno storico degli
eventi della sessione. `AlarmPanel` mostra gli allarmi attivi o da riconoscere e lo storico.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from scada_core.alarms import KIND_LABELS, Alarm, AlarmEngine, AlarmEvent
from scada_core.models import TagValue
from scada_core.registry import TagRegistry

from .tag_bus import TagBus
from .widgets.base import format_number

HISTORY_MAX = 1000
ACTIVE_COLOR = "#c0392b"
ACKED_COLOR = "#a0522d"
CLEARED_COLOR = "#4a5560"
EVENT_LABELS = {"raise": "attivato", "clear": "rientrato", "ack": "riconosciuto"}


def _time(ts: datetime | None) -> str:
    return ts.astimezone().strftime("%d/%m %H:%M:%S") if ts else ""


def _value(value: object) -> str:
    if isinstance(value, bool) or value is None:
        return "" if value is None else ("true" if value else "false")
    if isinstance(value, float):
        return format_number(value, 2)
    return str(value)


class AlarmManager(QObject):
    changed = Signal()                 # elenco o stato degli allarmi cambiato
    event = Signal(object)             # AlarmEvent

    def __init__(self, bus: TagBus, registry: TagRegistry, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.bus = bus
        self.history: deque[AlarmEvent] = deque(maxlen=HISTORY_MAX)
        self.engine = AlarmEngine(())
        self._names: list[str] = []
        self.set_registry(registry)

    def set_registry(self, registry: TagRegistry) -> None:
        """Nuove definizioni (tabella tag modificata): si ricalcola lo stato dai valori correnti."""
        for name in self._names:
            self.bus.unsubscribe(name, self._on_value)
        self.engine = AlarmEngine(registry.alarm_tags())
        self._names = self.engine.tag_names()
        for name in self._names:
            self.bus.subscribe(name, self._on_value)  # riceve subito l'ultimo valore noto
        self.changed.emit()

    def tag_names(self) -> list[str]:
        return list(self._names)

    def _on_value(self, value: TagValue) -> None:
        events = self.engine.update(value)
        if events:
            self._record(events)

    def acknowledge(self, key: str | None = None) -> int:
        events = self.engine.acknowledge(key)
        if events:
            self._record(events)
        return len(events)

    def _record(self, events: list[AlarmEvent]) -> None:
        for item in events:
            self.history.appendleft(item)
            self.event.emit(item)
        self.changed.emit()

    def visible(self) -> list[Alarm]:
        return self.engine.visible()

    @property
    def active_count(self) -> int:
        return self.engine.active_count

    @property
    def unacked_count(self) -> int:
        return self.engine.unacked_count


class AlarmPanel(QWidget):
    """Elenco allarmi (attivi / da riconoscere) e storico della sessione."""

    COLUMNS = ("Stato", "Attivato", "Rientrato", "Tag", "Allarme", "Tipo", "Condizione", "Valore")

    def __init__(self, manager: AlarmManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.manager = manager
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        current = QWidget()
        current_layout = QVBoxLayout(current)
        current_layout.setContentsMargins(0, 4, 0, 0)
        self.table = self._table(self.COLUMNS)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemDoubleClicked.connect(lambda _item: self.acknowledge_selected())
        current_layout.addWidget(self.table)
        buttons = QHBoxLayout()
        self.summary = QLabel()
        buttons.addWidget(self.summary, 1)
        self.ack_button = QPushButton("Riconosci")
        self.ack_button.clicked.connect(self.acknowledge_selected)
        self.ack_all_button = QPushButton("Riconosci tutti")
        self.ack_all_button.clicked.connect(lambda: self.manager.acknowledge(None))
        buttons.addWidget(self.ack_button)
        buttons.addWidget(self.ack_all_button)
        current_layout.addLayout(buttons)
        self.tabs.addTab(current, "Allarmi")

        self.history_table = self._table(("Ora", "Evento", "Tag", "Allarme", "Tipo", "Valore"))
        self.tabs.addTab(self.history_table, "Storico")

        self.setStyleSheet(
            "QTableWidget { background:#161b20; color:#e6e6e6; gridline-color:#2b3138; }"
            "QHeaderView::section { background:#262d34; color:#c8ced4; border:none; padding:3px; }"
            "QLabel { color:#c8ced4; }"
        )
        manager.changed.connect(self.refresh)
        manager.event.connect(self._add_history)
        self._blink = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._toggle_blink)
        self._timer.start(600)
        self.refresh()

    @staticmethod
    def _table(columns: tuple[str, ...]) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.verticalHeader().hide()
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    def refresh(self) -> None:
        selected = self.selected_key()
        alarms = self.manager.visible()
        self.table.setRowCount(len(alarms))
        for row, alarm in enumerate(alarms):
            if alarm.active:
                state = "ATTIVO" if not alarm.acked else "attivo, riconosciuto"
            else:
                state = "rientrato, da riconoscere"
            cells = (
                state,
                _time(alarm.raised_at),
                _time(alarm.cleared_at),
                alarm.tag,
                alarm.text,
                KIND_LABELS[alarm.kind],
                alarm.condition,
                _value(alarm.value),
            )
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, alarm.key)
                self.table.setItem(row, column, item)
            if alarm.key == selected:
                self.table.selectRow(row)
        self._paint_rows()
        unacked = self.manager.unacked_count
        self.summary.setText(f"{self.manager.active_count} attivi · {unacked} da riconoscere")
        self._update_buttons()

    def _paint_rows(self) -> None:
        alarms = {a.key: a for a in self.manager.visible()}
        for row in range(self.table.rowCount()):
            alarm = alarms.get(self.table.item(row, 0).data(Qt.ItemDataRole.UserRole))
            if alarm is None:
                continue
            if alarm.active and not alarm.acked:
                color = ACTIVE_COLOR if self._blink else "#7b241c"
            elif alarm.active:
                color = ACKED_COLOR
            else:
                color = CLEARED_COLOR
            for column in range(self.table.columnCount()):
                self.table.item(row, column).setBackground(QBrush(QColor(color)))

    def _toggle_blink(self) -> None:
        self._blink = not self._blink
        if self.manager.unacked_count:
            self._paint_rows()

    def _add_history(self, event: AlarmEvent) -> None:
        self.history_table.insertRow(0)
        cells = (_time(event.timestamp), EVENT_LABELS[event.event], event.tag, event.text, KIND_LABELS[event.kind], _value(event.value))
        for column, text in enumerate(cells):
            self.history_table.setItem(0, column, QTableWidgetItem(text))
        if self.history_table.rowCount() > HISTORY_MAX:
            self.history_table.removeRow(self.history_table.rowCount() - 1)

    def selected_key(self) -> str | None:
        items = self.table.selectedItems()
        return items[0].data(Qt.ItemDataRole.UserRole) if items else None

    def acknowledge_selected(self) -> None:
        key = self.selected_key()
        if key is not None:
            self.manager.acknowledge(key)

    def _update_buttons(self) -> None:
        key = self.selected_key()
        alarm = self.manager.engine.get(key) if key else None
        self.ack_button.setEnabled(alarm is not None and not alarm.acked)
        self.ack_all_button.setEnabled(self.manager.unacked_count > 0)
