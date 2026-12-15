"""Editor di tag e connessioni (modalità modifica dell'HMI).

- Scheda **Tag**: elenco filtrabile e, per il tag selezionato, nome, connessione, indirizzo nel
  PLC (con composizione guidata per S7-1500 e navigazione dello spazio OPC UA), tipo, scrivibilità, polling, registrazione
  storica e allarme (Bool: su TRUE/FALSE; numerici: soglie di minimo e massimo con isteresi).
  Nuovo, duplica, elimina, importazione ed esportazione CSV/XLSX, aggiunta di tag scegliendo le
  variabili dal server OPC UA.
- Scheda **Connessioni**: PLC/driver con le loro impostazioni e la prova di connessione.

Le modifiche restano nel dialogo finché non si preme "Salva e applica": allora tabella tag e
connections.yaml vengono validati e salvati insieme, e l'HMI (e il daemon) li ricaricano.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from scada_core.connections import DRIVERS, ConnectionSpec
from scada_core.errors import ConfigError
from scada_core.formulas import DERIVED_DRIVER, check_derived_tags
from scada_core.models import AlarmSpec, DataType, LogSpec, TagDefinition
from scada_core.registry import check_tag, read_tag_file, write_tag_file
from scada_core.tag_config import TagConfiguration

TAG_FILTER = "Tabella tag (*.csv *.xlsx *.xlsm);;Tutti i file (*)"
ERROR_COLOR = "#5c1f1f"
LOG_CHOICES = (
    ("", "come da configurazione del logger"),
    ("off", "nessuna"),
    ("on_change", "a ogni variazione"),
    ("periodic", "periodica"),
)
S7_ADDRESS = re.compile(r'^ns=(\d+);s="([^"]+)"\.(.+)$')
COLUMNS = ("Nome", "Connessione", "Indirizzo", "Tipo", "R/W", "Polling", "Registrazione", "Allarme", "Descrizione", "Unità")


def type_label(data_type: DataType) -> str:
    siemens = data_type.siemens_name
    return siemens if siemens == data_type.value else f"{siemens} ({data_type.value})"


def log_summary(tag: TagDefinition) -> str:
    log = tag.log
    if log.mode == "off":
        return "no"
    if log.mode == "periodic":
        return f"ogni {log.interval_s:g} s" if log.interval_s else "periodica"
    if log.mode == "on_change":
        return f"variazione ±{log.deadband:g}" if log.deadband else "variazione"
    return ""


def alarm_summary(tag: TagDefinition) -> str:
    alarm = tag.alarm
    parts = []
    if alarm.on is not None:
        parts.append(f"= {'TRUE' if alarm.on else 'FALSE'}")
    if alarm.low is not None:
        parts.append(f"< {alarm.low:g}")
    if alarm.high is not None:
        parts.append(f"> {alarm.high:g}")
    return " · ".join(parts)


def _spin(lo: float, hi: float, decimals: int = 3, suffix: str = "") -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(lo, hi)
    spin.setDecimals(decimals)
    spin.setSuffix(suffix)
    spin.setKeyboardTracking(False)
    return spin


# ---- composizione indirizzo S7 ------------------------------------------------------
class S7AddressDialog(QDialog):
    """NodeId di una variabile di DB S7-1500: ns=3;s="<DB>"."<variabile>"."""

    def __init__(self, address: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Indirizzo S7-1500 (OPC UA)")
        form = QFormLayout(self)
        self.ns_spin = QSpinBox()
        self.ns_spin.setRange(0, 99)
        self.ns_spin.setValue(3)
        self.db_edit = QLineEdit()
        self.db_edit.setPlaceholderText("es. DB_HMI")
        self.var_edit = QLineEdit()
        self.var_edit.setPlaceholderText('es. Motor_Start oppure Motore.Velocita')
        match = S7_ADDRESS.match(address.strip())
        if match:
            self.ns_spin.setValue(int(match.group(1)))
            self.db_edit.setText(match.group(2))
            self.var_edit.setText(".".join(part.strip('"') for part in match.group(3).split(".")))
        form.addRow("Namespace", self.ns_spin)
        form.addRow("Blocco dati (DB)", self.db_edit)
        form.addRow("Variabile", self.var_edit)
        self.preview = QLabel()
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("NodeId", self.preview)
        note = QLabel("Nel TIA Portal la variabile deve essere «Accessibile da HMI/OPC UA».\n"
                      "Gli elementi di struttura si separano con il punto (Motore.Velocita).")
        note.setStyleSheet("color:#8a949e;")
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        for signal in (self.ns_spin.valueChanged, self.db_edit.textChanged, self.var_edit.textChanged):
            signal.connect(self._update)
        self._update()

    def address(self) -> str:
        db, var = self.db_edit.text().strip().strip('"'), self.var_edit.text().strip()
        if not db or not var:
            return ""
        path = ".".join(f'"{part.strip().strip(chr(34))}"' for part in var.split("."))
        return f'ns={self.ns_spin.value()};s="{db}".{path}'

    def _update(self) -> None:
        self.preview.setText(self.address() or "—")


# ---- modulo del tag -------------------------------------------------------------------
class TagForm(QWidget):
    edited = Signal()
    browse_requested = Signal()   # «Sfoglia…»: scegliere l'indirizzo dal server OPC UA

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._loading = False
        self._tag: TagDefinition | None = None
        self.connections: list[ConnectionSpec] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        general = QGroupBox("Tag")
        form = QFormLayout(general)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("es. Tank_Level (senza spazi)")
        self.desc_edit = QLineEdit()
        self.unit_edit = QLineEdit()
        self.unit_edit.setMaximumWidth(120)
        form.addRow("Nome", self.name_edit)
        form.addRow("Descrizione", self.desc_edit)
        form.addRow("Unità", self.unit_edit)
        root.addWidget(general)

        plc = QGroupBox("Indirizzo nel PLC")
        self.plc_box = plc
        self.plc_form = QFormLayout(plc)
        self.conn_combo = QComboBox()
        self.address_edit = QLineEdit()
        self.s7_button = QToolButton()
        self.s7_button.setText("S7…")
        self.s7_button.setToolTip("Componi il NodeId da blocco dati e variabile (S7-1500)")
        self.s7_button.clicked.connect(self._compose_s7)
        self.browse_button = QToolButton()
        self.browse_button.setText("Sfoglia…")
        self.browse_button.setToolTip("Scegli la variabile navigando lo spazio OPC UA del server")
        self.browse_button.clicked.connect(self.browse_requested)
        address_row = QHBoxLayout()
        address_row.addWidget(self.address_edit, 1)
        address_row.addWidget(self.browse_button)
        address_row.addWidget(self.s7_button)
        self.address_hint = QLabel()
        self.address_hint.setWordWrap(True)
        self.address_hint.setStyleSheet("color:#8a949e;")
        self.type_combo = QComboBox()
        for data_type in DataType:
            self.type_combo.addItem(type_label(data_type), data_type.value)  # Qt trasforma le enum str in str
        self.writable_check = QCheckBox("scrivibile dall'HMI")
        self.write_edit = QLineEdit()
        self.write_edit.setPlaceholderText("es. Tank_Raw = (value - 2) / 0.1")
        self.write_edit.setToolTip("Tag calcolati scrivibili: «Tag_destinazione = espressione», dove value è il valore"
                                   " scritto dall'operatore; il risultato è scritto nel tag destinazione.")
        self.poll_spin = QSpinBox()
        self.poll_spin.setRange(0, 3_600_000)
        self.poll_spin.setSingleStep(100)
        self.poll_spin.setSuffix(" ms")
        self.poll_spin.setToolTip("Tempo di aggiornamento in lettura; 0 = quello della connessione")
        self.plc_form.addRow("Connessione", self.conn_combo)
        self.address_label = QLabel("Indirizzo")
        self.plc_form.addRow(self.address_label, address_row)
        self.plc_form.addRow("", self.address_hint)
        self.plc_form.addRow("Tipo", self.type_combo)
        self.plc_form.addRow("", self.writable_check)
        self.plc_form.addRow("Formula di scrittura", self.write_edit)
        self.plc_form.addRow("Polling lettura", self.poll_spin)
        root.addWidget(plc)

        log = QGroupBox("Registrazione storica")
        self.log_form = QFormLayout(log)
        self.log_combo = QComboBox()
        for value, label in LOG_CHOICES:
            self.log_combo.addItem(label, value)
        self.log_interval = _spin(0, 86_400, 1, " s")
        self.log_interval.setToolTip("Intervallo di registrazione")
        self.log_deadband = _spin(0, 1e9, 3)
        self.log_deadband.setSpecialValueText("nessuna")
        self.log_deadband.setToolTip("Variazione minima per registrare un nuovo valore")
        self.log_note = QLabel()
        self.log_note.setWordWrap(True)
        self.log_note.setStyleSheet("color:#f39c12;")
        self.log_form.addRow("Modalità", self.log_combo)
        self.log_form.addRow("Intervallo", self.log_interval)
        self.log_form.addRow("Banda morta", self.log_deadband)
        self.log_form.addRow(self.log_note)
        root.addWidget(log)

        alarm = QGroupBox("Allarme")
        self.alarm_form = QFormLayout(alarm)
        self.alarm_bool = QComboBox()
        self.alarm_bool.addItem("nessun allarme", None)
        self.alarm_bool.addItem("quando vale TRUE", True)
        self.alarm_bool.addItem("quando vale FALSE", False)
        self.low_check = QCheckBox("minimo")
        self.low_spin = _spin(-1e12, 1e12)
        self.high_check = QCheckBox("massimo")
        self.high_spin = _spin(-1e12, 1e12)
        low_row, high_row = QHBoxLayout(), QHBoxLayout()
        for row, check, spin, text in ((low_row, self.low_check, self.low_spin, "allarme se il valore scende sotto"),
                                       (high_row, self.high_check, self.high_spin, "allarme se il valore supera")):
            check.setToolTip(text)
            row.addWidget(check)
            row.addWidget(spin, 1)
        self.alarm_deadband = _spin(0, 1e9)
        self.alarm_deadband.setSpecialValueText("nessuna")
        self.alarm_deadband.setToolTip("Isteresi: l'allarme rientra quando il valore torna oltre la soglia di questa quantità")
        self.alarm_text = QLineEdit()
        self.alarm_text.setPlaceholderText("vuoto = descrizione del tag")
        self.alarm_na = QLabel("Allarmi non disponibili per i tag String")
        self.alarm_na.setStyleSheet("color:#8a949e;")
        self.alarm_form.addRow("Attivazione", self.alarm_bool)
        self.alarm_form.addRow("Soglia", low_row)
        self.alarm_form.addRow("Soglia", high_row)
        self.alarm_form.addRow("Isteresi", self.alarm_deadband)
        self.alarm_form.addRow("Testo", self.alarm_text)
        self.alarm_form.addRow(self.alarm_na)
        root.addWidget(alarm)

        self.problems = QLabel()
        self.problems.setWordWrap(True)
        self.problems.setStyleSheet("color:#e74c3c;")
        root.addWidget(self.problems)
        root.addStretch(1)

        for signal in (
            self.name_edit.textEdited, self.desc_edit.textEdited, self.unit_edit.textEdited,
            self.address_edit.textEdited, self.alarm_text.textEdited, self.write_edit.textEdited,
        ):
            signal.connect(self._changed)
        for signal in (
            self.conn_combo.currentIndexChanged, self.type_combo.currentIndexChanged, self.log_combo.currentIndexChanged,
            self.alarm_bool.currentIndexChanged,
        ):
            signal.connect(self._changed)
        for signal in (self.writable_check.toggled, self.low_check.toggled, self.high_check.toggled):
            signal.connect(self._changed)
        for spin in (self.poll_spin, self.log_interval, self.log_deadband, self.low_spin, self.high_spin, self.alarm_deadband):
            spin.valueChanged.connect(self._changed)
        self.setEnabled(False)

    # ---- caricamento ----
    def set_connections(self, connections: list[ConnectionSpec]) -> None:
        self.connections = connections
        self._loading = True
        current = self.conn_combo.currentData()
        self.conn_combo.clear()
        for spec in connections:
            label = spec.name + (f" — {spec.description}" if spec.description else "")
            self.conn_combo.addItem(label, spec.name)
        index = self.conn_combo.findData(current)
        self.conn_combo.setCurrentIndex(max(0, index))
        self._loading = False

    def set_tag(self, tag: TagDefinition | None, *, log_overridden: bool = False, problems: list[str] | None = None) -> None:
        self._tag = tag
        self.setEnabled(tag is not None)
        if tag is None:
            return
        self._loading = True
        self.name_edit.setText(tag.name)
        self.desc_edit.setText(tag.description)
        self.unit_edit.setText(tag.unit)
        connection = tag.connection or (self.connections[0].name if self.connections else "")
        index = self.conn_combo.findData(connection)
        if index < 0:
            self.conn_combo.addItem(f"{connection} (inesistente)", connection)
            index = self.conn_combo.count() - 1
        self.conn_combo.setCurrentIndex(index)
        self.address_edit.setText(tag.node_id)
        self.type_combo.setCurrentIndex(self.type_combo.findData(tag.data_type.value))
        self.writable_check.setChecked(tag.writable)
        self.write_edit.setText(tag.write_formula)
        self.poll_spin.setValue(tag.poll_ms or 0)
        self.log_combo.setCurrentIndex(max(0, self.log_combo.findData(tag.log.mode)))
        self.log_interval.setValue(tag.log.interval_s or 0)
        self.log_deadband.setValue(tag.log.deadband or 0)
        self.log_note.setText("Attenzione: logger.tags in plant.yaml sovrascrive questa impostazione" if log_overridden else "")
        self.log_note.setVisible(log_overridden)
        self.alarm_bool.setCurrentIndex(self.alarm_bool.findData(tag.alarm.on) if tag.alarm.on is not None else 0)
        self.low_check.setChecked(tag.alarm.low is not None)
        self.low_spin.setValue(tag.alarm.low if tag.alarm.low is not None else 0)
        self.high_check.setChecked(tag.alarm.high is not None)
        self.high_spin.setValue(tag.alarm.high if tag.alarm.high is not None else 0)
        self.alarm_deadband.setValue(tag.alarm.deadband)
        self.alarm_text.setText(tag.alarm.text)
        self._loading = False
        self._update_visibility()
        self.show_problems(problems or [])

    def show_problems(self, problems: list[str]) -> None:
        self.problems.setText("\n".join(f"• {p}" for p in problems))
        self.problems.setVisible(bool(problems))

    # ---- lettura del modulo ----
    def data_type(self) -> DataType:
        return DataType(self.type_combo.currentData())

    def driver(self):  # type: ignore[no-untyped-def]
        name = self.conn_combo.currentData()
        spec = next((c for c in self.connections if c.name == name), None)
        return spec.info if spec is not None else None

    def build(self) -> TagDefinition:
        assert self._tag is not None
        data_type = self.data_type()
        extra = {k: v for k, v in self._tag.extra.items() if k != "unit"}
        if self.unit_edit.text().strip():
            extra["unit"] = self.unit_edit.text().strip()
        mode = self.log_combo.currentData()
        log = LogSpec(
            mode,
            self.log_interval.value() if mode == "periodic" and self.log_interval.value() > 0 else None,
            self.log_deadband.value() if mode == "on_change" and self.log_deadband.value() > 0 else None,
        )
        if data_type.is_bool:
            alarm = AlarmSpec(on=self.alarm_bool.currentData(), text=self.alarm_text.text().strip())
        elif data_type.is_numeric:
            alarm = AlarmSpec(
                low=self.low_spin.value() if self.low_check.isChecked() else None,
                high=self.high_spin.value() if self.high_check.isChecked() else None,
                deadband=self.alarm_deadband.value(),
                text=self.alarm_text.text().strip(),
            )
        else:
            alarm = AlarmSpec()
        if not alarm.enabled:
            alarm = AlarmSpec()
        return TagDefinition(
            name=self.name_edit.text().strip(),
            node_id=self.address_edit.text().strip(),
            data_type=data_type,
            writable=self.writable_check.isChecked(),
            description=self.desc_edit.text().strip(),
            extra=extra,
            connection=self.conn_combo.currentData() or "",
            poll_ms=self.poll_spin.value() or None,
            log=log,
            alarm=alarm,
            write_formula=self.write_edit.text().strip() if self.is_derived() else "",
        )

    def is_derived(self) -> bool:
        info = self.driver()
        return info is not None and info.name == DERIVED_DRIVER

    def _changed(self) -> None:
        if self._loading or self._tag is None:
            return
        self._update_visibility()
        self._tag = self.build()
        self.edited.emit()

    def _update_visibility(self) -> None:
        data_type = self.data_type()
        mode = self.log_combo.currentData()
        self.log_form.setRowVisible(self.log_interval, mode == "periodic")
        self.log_form.setRowVisible(self.log_deadband, mode == "on_change" and data_type.is_numeric)
        is_bool, is_numeric = data_type.is_bool, data_type.is_numeric
        self.alarm_form.setRowVisible(self.alarm_bool, is_bool)
        self.alarm_form.setRowVisible(1, is_numeric)  # soglia di minimo
        self.alarm_form.setRowVisible(2, is_numeric)  # soglia di massimo
        self.alarm_form.setRowVisible(self.alarm_deadband, is_numeric)
        self.alarm_form.setRowVisible(self.alarm_text, is_bool or is_numeric)
        self.alarm_form.setRowVisible(self.alarm_na, not (is_bool or is_numeric))
        self.low_spin.setEnabled(self.low_check.isChecked())
        self.high_spin.setEnabled(self.high_check.isChecked())
        info = self.driver()
        self.address_hint.setText(info.address_help if info is not None else "connessione inesistente")
        self.s7_button.setVisible(info is not None and info.name == "opcua")
        self.browse_button.setVisible(info is not None and info.name == "opcua")
        derived = self.is_derived()
        self.plc_box.setTitle("Calcolo" if derived else "Indirizzo nel PLC")
        self.address_label.setText("Formula" if derived else "Indirizzo")
        self.plc_form.setRowVisible(self.write_edit, derived)
        self.plc_form.setRowVisible(self.poll_spin, not derived)
        default_poll = ""
        name = self.conn_combo.currentData()
        spec = next((c for c in self.connections if c.name == name), None)
        if spec is not None and spec.settings.get("poll_ms"):
            default_poll = f" ({spec.settings['poll_ms']} ms)"
        self.poll_spin.setSpecialValueText(f"della connessione{default_poll}")

    def _compose_s7(self) -> None:
        dialog = S7AddressDialog(self.address_edit.text(), self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.address():
            self.address_edit.setText(dialog.address())
            self._changed()

    def apply_browsed(self, node_id: str, data_type: DataType, writable: bool, description: str = "") -> None:
        """Indirizzo scelto navigando il server: anche tipo, scrivibilità e (se vuota) descrizione."""
        self._loading = True
        self.address_edit.setText(node_id)
        self.type_combo.setCurrentIndex(self.type_combo.findData(data_type.value))
        self.writable_check.setChecked(writable)
        if description and not self.desc_edit.text().strip():
            self.desc_edit.setText(description)
        self._loading = False
        self._changed()


# ---- modulo della connessione ------------------------------------------------------------
class _ProbeSignals(QObject):
    done = Signal(int, bool, str)


class ConnectionForm(QWidget):
    edited = Signal()

    def __init__(self, tag_config: TagConfiguration, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tag_config = tag_config
        self._spec: ConnectionSpec | None = None
        self._loading = False
        self._fields: dict[str, QWidget] = {}
        self._probe_token = 0
        self._signals = _ProbeSignals()
        self._signals.done.connect(self._probe_done)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        box = QGroupBox("Connessione")
        self.form = QFormLayout(box)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("es. plc1 (lettere, cifre, _ . -)")
        self.driver_combo = QComboBox()
        for info in DRIVERS.values():
            self.driver_combo.addItem(info.label, info.name)
        self.desc_edit = QLineEdit()
        self.form.addRow("Nome", self.name_edit)
        self.form.addRow("Driver", self.driver_combo)
        self.form.addRow("Descrizione", self.desc_edit)
        root.addWidget(box)
        self.settings_box = QGroupBox("Impostazioni")
        self.settings_form = QFormLayout(self.settings_box)
        root.addWidget(self.settings_box)
        self.tags_label = QLabel()
        self.tags_label.setStyleSheet("color:#8a949e;")
        root.addWidget(self.tags_label)
        probe_row = QHBoxLayout()
        self.probe_button = QPushButton("Prova connessione")
        self.probe_button.clicked.connect(self.probe)
        probe_row.addWidget(self.probe_button)
        probe_row.addStretch(1)
        root.addLayout(probe_row)
        self.probe_result = QLabel()
        self.probe_result.setWordWrap(True)
        root.addWidget(self.probe_result)
        note = QLabel("Sicurezza (certificati), timeout e riconnessione comuni a tutte le connessioni OPC UA "
                      "sono nella sezione opcua di plant.yaml. Per le password si può usare ${VARIABILE}.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#8a949e;")
        root.addWidget(note)
        root.addStretch(1)
        self.name_edit.textEdited.connect(self._changed)
        self.desc_edit.textEdited.connect(self._changed)
        self.driver_combo.currentIndexChanged.connect(self._driver_changed)
        self.setEnabled(False)

    def set_connection(self, spec: ConnectionSpec | None, tag_count: int = 0) -> None:
        self._spec = spec
        self.setEnabled(spec is not None)
        self.probe_result.clear()
        if spec is None:
            return
        self._loading = True
        self.name_edit.setText(spec.name)
        index = self.driver_combo.findData(spec.driver)
        if index < 0:
            self.driver_combo.addItem(f"{spec.driver} (sconosciuto)", spec.driver)
            index = self.driver_combo.count() - 1
        self.driver_combo.setCurrentIndex(index)
        self.desc_edit.setText(spec.description)
        self._build_fields(spec)
        self.tags_label.setText(f"{tag_count} tag usano questa connessione")
        self._loading = False

    def _build_fields(self, spec: ConnectionSpec) -> None:
        while self.settings_form.rowCount():
            self.settings_form.removeRow(0)
        self._fields = {}
        info = DRIVERS.get(spec.driver)
        for definition in info.fields if info else ():
            value = spec.settings.get(definition.key)
            text = "" if value is None else str(value)
            if definition.kind == "choice":
                editor: QWidget = QComboBox()
                editor.addItems(list(definition.choices))
                editor.setCurrentText(text or ("" if definition.default is None else str(definition.default)))
                editor.currentIndexChanged.connect(self._changed)
            else:
                editor = QLineEdit(text)
                placeholder = definition.help if definition.default is None else f"{definition.default}  ({definition.help})" if definition.help else str(definition.default)
                editor.setPlaceholderText(placeholder)
                if definition.kind == "password" and not text.startswith("${"):
                    editor.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
                editor.textEdited.connect(self._changed)
            editor.setToolTip(definition.help)
            self._fields[definition.key] = editor
            self.settings_form.addRow(definition.label, editor)
        self.settings_box.setVisible(bool(self._fields))
        self.probe_button.setEnabled(bool(info and info.probe))

    def build(self) -> ConnectionSpec:
        assert self._spec is not None
        settings = dict(self._spec.settings)  # conserva le chiavi non gestite dal modulo (es. security)
        info = DRIVERS.get(self.driver_combo.currentData())
        for definition in info.fields if info else ():
            editor = self._fields.get(definition.key)
            if editor is None:
                continue
            text = editor.currentText() if isinstance(editor, QComboBox) else editor.text().strip()  # type: ignore[attr-defined]
            if not text:
                settings.pop(definition.key, None)
            elif definition.kind == "int" and text.isdigit():
                settings[definition.key] = int(text)
            elif definition.kind == "float":
                try:
                    settings[definition.key] = float(text.replace(",", "."))
                except ValueError:
                    settings[definition.key] = text
            else:
                settings[definition.key] = text
        return ConnectionSpec(self.name_edit.text().strip(), self.driver_combo.currentData(), self.desc_edit.text().strip(), settings)

    def _driver_changed(self) -> None:
        if self._loading or self._spec is None:
            return
        old, new = DRIVERS.get(self._spec.driver), DRIVERS.get(self.driver_combo.currentData())
        if old is not None and new is not None and old is not new:
            # impostazioni del driver precedente che il nuovo non usa (es. endpoint OPC UA su Omron)
            kept = {f.key for f in new.fields}
            self._spec.settings = {k: v for k, v in self._spec.settings.items() if k in kept or k not in {f.key for f in old.fields}}
            self._spec.driver = new.name
            self._build_fields(self._spec)
        self._spec = self.build()
        self._build_fields(self._spec)
        self._changed()

    def _changed(self) -> None:
        if self._loading or self._spec is None:
            return
        self._spec = self.build()
        self.edited.emit()

    # ---- prova di connessione (in un thread: la GUI non si blocca) ----
    def probe(self) -> None:
        if self._spec is None:
            return
        spec = self.build()
        info = DRIVERS.get(spec.driver)
        if info is None or not info.probe:
            return
        self._probe_token += 1
        token = self._probe_token
        self.probe_button.setEnabled(False)
        self.probe_result.setStyleSheet("color:#c8ced4;")
        self.probe_result.setText("Connessione in corso…")
        config, signals = self.tag_config.config, self._signals

        class Probe(QRunnable):
            def run(self) -> None:  # noqa: D401
                try:
                    signals.done.emit(token, True, info.probe_connection(config, spec))
                except Exception as exc:
                    signals.done.emit(token, False, f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__)

        QThreadPool.globalInstance().start(Probe())

    def _probe_done(self, token: int, ok: bool, message: str) -> None:
        if token != self._probe_token:
            return
        self.probe_button.setEnabled(True)
        self.probe_result.setStyleSheet(f"color:{'#2ecc40' if ok else '#e74c3c'};")
        self.probe_result.setText(("✔ " if ok else "✖ ") + message)


# ---- dialogo ---------------------------------------------------------------------
class TagManagerDialog(QDialog):
    """`used_by(nome_tag)` restituisce gli oggetti dell'HMI che usano il tag (avviso su eliminazione)."""

    def __init__(
        self,
        tag_config: TagConfiguration,
        parent: QWidget | None = None,
        *,
        used_by: Callable[[str], list[str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.tag_config = tag_config
        self.used_by = used_by or (lambda _name: [])
        self.tags, self.connections = tag_config.load()
        self.origins: list[str | None] = [t.name for t in self.tags]   # nome nel file, None = nuovo
        self.original_names = set(self.origins)
        self.overrides = tag_config.yaml_log_overrides()
        self.tag_errors: dict[int, list[str]] = {}
        self.renames: dict[str, str] = {}
        self._dirty = False
        self.setWindowTitle(f"Tag e connessioni — {tag_config.tags_path.name}")
        self.resize(1280, 760)

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_tags_tab(), "Tag")
        self.tabs.addTab(self._build_connections_tab(), "Connessioni")

        self.status = QLabel()
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        buttons = QDialogButtonBox()
        self.save_button = buttons.addButton("Salva e applica", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._refresh_connections()
        self._validate_all()
        self._fill_table()
        if self.tags:
            self.table.selectRow(0)
        self._update_status()

    # ---- costruzione: scheda tag ----
    def _build_tags_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Cerca per nome, descrizione o indirizzo…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        self.conn_filter = QComboBox()
        self.conn_filter.currentIndexChanged.connect(self._apply_filter)
        self.only_errors = QCheckBox("solo con errori")
        self.only_errors.toggled.connect(self._apply_filter)
        bar.addWidget(self.search, 2)
        bar.addWidget(QLabel("Connessione"))
        bar.addWidget(self.conn_filter, 1)
        bar.addWidget(self.only_errors)
        for text, slot, tip in (
            ("＋ Nuovo", self.new_tag, "Nuovo tag"),
            ("Duplica", self.duplicate_tags, "Duplica i tag selezionati"),
            ("Elimina", self.delete_tags, "Elimina i tag selezionati"),
            ("Importa…", self.import_tags, "Importa da CSV o Excel (unisci o sostituisci)"),
            ("Esporta…", self.export_tags, "Esporta tutti i tag in CSV o Excel"),
            ("Sfoglia OPC UA…", self.browse_opcua, "Aggiungi tag scegliendo le variabili dal server OPC UA"),
        ):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            bar.addWidget(button)
        layout.addLayout(bar)

        splitter = QSplitter()
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        splitter.addWidget(self.table)
        self.form = TagForm()
        self.form.edited.connect(self._form_edited)
        self.form.browse_requested.connect(lambda: self.browse_opcua(assign=True))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.form)
        scroll.setMinimumWidth(430)
        splitter.addWidget(scroll)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)
        return page

    def _build_connections_tab(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        left = QVBoxLayout()
        self.conn_list = QListWidget()
        self.conn_list.currentRowChanged.connect(self._connection_selected)
        left.addWidget(self.conn_list, 1)
        row = QHBoxLayout()
        add = QPushButton("＋ Nuova")
        add.clicked.connect(self.new_connection)
        remove = QPushButton("Elimina")
        remove.clicked.connect(self.delete_connection)
        row.addWidget(add)
        row.addWidget(remove)
        left.addLayout(row)
        if not self.tag_config.has_connections_file:
            legacy = QLabel(f"Configurazione storica (sezione opcua di plant.yaml): salvando, le connessioni "
                            f"verranno scritte in {self.tag_config.connections_path.name}.")
            legacy.setWordWrap(True)
            legacy.setStyleSheet("color:#f39c12;")
            left.addWidget(legacy)
        layout.addLayout(left, 1)
        self.conn_form = ConnectionForm(self.tag_config)
        self.conn_form.edited.connect(self._connection_edited)
        layout.addWidget(self.conn_form, 2)
        return page

    # ---- tabella ----
    def _row_cells(self, tag: TagDefinition) -> tuple[str, ...]:
        return (
            tag.name,
            tag.connection or (self.connections[0].name if self.connections else ""),
            tag.node_id,
            tag.data_type.siemens_name,
            "RW" if tag.writable else "R",
            f"{tag.poll_ms} ms" if tag.poll_ms else "",
            log_summary(tag),
            alarm_summary(tag),
            tag.description,
            tag.unit,
        )

    def _fill_table(self) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.tags))
        for row in range(len(self.tags)):
            self._update_row(row)
        self.table.blockSignals(False)
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(2, min(self.table.columnWidth(2), 280))
        self._apply_filter()

    def _update_row(self, row: int) -> None:
        tag = self.tags[row]
        errors = self.tag_errors.get(row)
        for column, text in enumerate(self._row_cells(tag)):
            item = self.table.item(row, column)
            if item is None:
                item = QTableWidgetItem()
                self.table.setItem(row, column, item)
            item.setText(text)
            item.setToolTip("\n".join(errors) if errors else "")
            item.setBackground(QBrush(QColor(ERROR_COLOR)) if errors else QBrush())

    def _apply_filter(self) -> None:
        text = self.search.text().strip().lower()
        connection = self.conn_filter.currentData()
        default = self.connections[0].name if self.connections else ""
        for row, tag in enumerate(self.tags):
            visible = (
                (not text or text in tag.name.lower() or text in tag.description.lower() or text in tag.node_id.lower())
                and (not connection or (tag.connection or default) == connection)
                and (not self.only_errors.isChecked() or row in self.tag_errors)
            )
            self.table.setRowHidden(row, not visible)

    def selected_rows(self) -> list[int]:
        return sorted({index.row() for index in self.table.selectionModel().selectedRows()})

    def _selection_changed(self) -> None:
        rows = self.selected_rows()
        row = rows[0] if len(rows) == 1 else None
        tag = self.tags[row] if row is not None else None
        problems = self.tag_errors.get(row) if row is not None else None
        self.form.set_tag(tag, log_overridden=bool(tag and tag.name in self.overrides), problems=problems)

    def _form_edited(self) -> None:
        rows = self.selected_rows()
        if len(rows) != 1:
            return
        row = rows[0]
        self.tags[row] = self.form.build()
        self._validate_row(row)
        self._update_row(row)
        self.form.show_problems(self.tag_errors.get(row, []))
        self._mark_dirty()

    # ---- validazione ----
    def _derived_problems(self) -> dict[str, list[str]]:
        """Controlli dei tag calcolati che richiedono l'intera tabella (tag usati, cicli, scrittura)."""
        default = self.connections[0].name if self.connections else ""
        return check_derived_tags(self.tags, [c.name for c in self.connections if c.driver == DERIVED_DRIVER], default)

    def _validate_row(self, row: int, derived: dict[str, list[str]] | None = None) -> None:
        tag = self.tags[row]
        if derived is None:
            derived = self._derived_problems()
        problems = check_tag(tag) + derived.get(tag.name, [])
        if not tag.name:
            problems.append("nome vuoto")
        elif sum(1 for t in self.tags if t.name == tag.name) > 1:
            problems.append("nome duplicato")
        connection = tag.connection or (self.connections[0].name if self.connections else "")
        spec = next((c for c in self.connections if c.name == connection), None)
        if spec is None:
            problems.append(f"connessione {connection!r} inesistente")
        elif spec.info is not None:
            message = spec.info.validate_address(tag.node_id)
            if message:
                problems.append(message)
        if problems:
            self.tag_errors[row] = problems
        else:
            self.tag_errors.pop(row, None)

    def _validate_all(self) -> None:
        self.tag_errors = {}
        derived = self._derived_problems()
        for row in range(len(self.tags)):
            self._validate_row(row, derived)

    def _update_status(self) -> None:
        errors = len(self.tag_errors)
        parts = [f"{len(self.tags)} tag, {len(self.connections)} connessioni"]
        if errors:
            parts.append(f"<span style='color:#e74c3c'>{errors} tag con errori (filtro «solo con errori»)</span>")
        if self._dirty:
            parts.append("<span style='color:#f39c12'>modifiche non salvate</span>")
        self.status.setText(" · ".join(parts))

    def _mark_dirty(self) -> None:
        self._dirty = True
        self._update_status()

    # ---- comandi sui tag ----
    def _unique_name(self, base: str) -> str:
        names = {t.name for t in self.tags}
        if base not in names:
            return base
        n = 1
        while f"{base}_{n}" in names:
            n += 1
        return f"{base}_{n}"

    def _append(self, tag: TagDefinition, origin: str | None = None) -> int:
        self.tags.append(tag)
        self.origins.append(origin)
        row = len(self.tags) - 1
        self.table.insertRow(row)
        self._validate_row(row)
        self._update_row(row)
        return row

    def new_tag(self) -> TagDefinition:
        connection = self.conn_filter.currentData() or (self.connections[0].name if self.connections else "")
        spec = next((c for c in self.connections if c.name == connection), None)
        example = spec.info.example_address if spec is not None and spec.info is not None else ""
        tag = TagDefinition(self._unique_name("Nuovo_tag"), example, DataType.BOOL, connection=connection)
        row = self._append(tag)
        self._select(row)
        self.form.name_edit.setFocus()
        self.form.name_edit.selectAll()
        self._mark_dirty()
        return tag

    def duplicate_tags(self) -> None:
        rows = self.selected_rows()
        new_rows = [self._append(replace(self.tags[row], name=self._unique_name(self.tags[row].name + "_copia"))) for row in rows]
        if new_rows:
            self._select(new_rows[-1])
            self._mark_dirty()

    def delete_tags(self, *, confirm: bool = True) -> int:
        rows = self.selected_rows()
        if not rows:
            return 0
        if confirm:
            names = [self.tags[r].name for r in rows]
            used = {name: self.used_by(self.origins[r] or name) for name, r in zip(names, rows)}
            used = {name: ids for name, ids in used.items() if ids}
            text = f"Eliminare {len(rows)} tag ({', '.join(names[:6])}{'…' if len(names) > 6 else ''})?"
            if used:
                text += "\n\nUsati nell'HMI da: " + "; ".join(f"{n} → {', '.join(ids[:4])}" for n, ids in used.items())
                text += "\nQuegli oggetti resteranno senza tag (badge !)."
            if QMessageBox.question(self, "Elimina tag", text) != QMessageBox.StandardButton.Yes:
                return 0
        for row in reversed(rows):
            del self.tags[row]
            del self.origins[row]
            self.table.removeRow(row)
        self._validate_all()
        self._fill_table()
        self.form.set_tag(None)
        self._mark_dirty()
        return len(rows)

    def _select(self, row: int) -> None:
        self.table.setRowHidden(row, False)
        self.table.clearSelection()
        self.table.selectRow(row)
        self.table.scrollToItem(self.table.item(row, 0))

    # ---- navigazione OPC UA ----
    def _browse_connection(self, assign: bool) -> ConnectionSpec | None:
        """Connessione da navigare: quella del tag (assegnazione) o del filtro, altrimenti la prima OPC UA."""
        default = self.connections[0].name if self.connections else ""
        if assign:
            rows = self.selected_rows()
            name = (self.tags[rows[0]].connection or default) if len(rows) == 1 else ""
        else:
            name = self.conn_filter.currentData() or ""
        spec = next((c for c in self.connections if c.name == name), None)
        if spec is not None and spec.driver == "opcua":
            return spec
        if assign or name:
            return None
        return next((c for c in self.connections if c.driver == "opcua"), None)

    def browse_opcua(self, *, assign: bool = False, dialog_factory: Callable[..., Any] | None = None) -> int:
        """Apre la navigazione OPC UA; restituisce i tag aggiunti o modificati."""
        from hmi.opcua_browser import OpcUaBrowserDialog   # importati qui: asyncua solo se serve
        from plc_daemon.browse import suggest_tag_name

        spec = self._browse_connection(assign)
        if spec is None:
            QMessageBox.information(self, "Sfoglia OPC UA",
                                    "Serve una connessione OPC UA: selezionala nel filtro «Connessione» o creane una "
                                    "nella scheda Connessioni.")
            return 0
        default = self.connections[0].name if self.connections else ""
        existing = {t.node_id: t.name for t in self.tags if (t.connection or default) == spec.name}
        assign_to = None
        if assign:
            rows = self.selected_rows()
            assign_to = self.tags[rows[0]].name
            existing.pop(self.tags[rows[0]].node_id, None)  # l'indirizzo attuale si può riscegliere
        dialog = (dialog_factory or OpcUaBrowserDialog)(self.tag_config.config, spec, existing=existing, assign_to=assign_to, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return 0
        if dialog.assigned is not None:
            node = dialog.assigned
            self.form.apply_browsed(node.node_id, node.data_type, node.writable, node.display_name)
            return 1
        rows = []
        for node, path in dialog.added:
            name = suggest_tag_name(node.display_name)
            if name in {t.name for t in self.tags} and len(path) >= 2:  # stesso nome in un altro DB/struttura
                name = suggest_tag_name(f"{path[-2]}_{node.display_name}")
            tag = TagDefinition(self._unique_name(name), node.node_id, node.data_type, writable=node.writable,
                                description=" › ".join(path), connection=spec.name)
            rows.append(self._append(tag))
        if rows:
            self.table.clearSelection()
            self._select(rows[-1])
            self._mark_dirty()
            self.status.setText(f"Aggiunti {len(rows)} tag da {spec.name}: controlla nomi e impostazioni, poi «Salva e applica».")
        return len(rows)

    # ---- importazione / esportazione ----
    def import_tags(self, path: str | None = None, mode: str | None = None) -> tuple[int, int]:
        """Importa da CSV/XLSX. `mode`: "merge" (aggiunge e aggiorna) o "replace"; None = chiede."""
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, "Importa tag", str(self.tag_config.tags_path.parent), TAG_FILTER)
            if not path:
                return 0, 0
        try:
            imported = read_tag_file(path)
        except ConfigError as exc:
            QMessageBox.critical(self, "Importazione non riuscita", str(exc))
            return 0, 0
        if mode is None:
            box = QMessageBox(QMessageBox.Icon.Question, "Importa tag", f"{len(imported)} tag in {Path(path).name}.", parent=self)
            box.setInformativeText("Unisci: aggiunge i tag nuovi e aggiorna quelli con lo stesso nome.\n"
                                   "Sostituisci: la tabella diventa quella importata.")
            merge = box.addButton("Unisci", QMessageBox.ButtonRole.AcceptRole)
            replace_button = box.addButton("Sostituisci tutti", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            mode = "merge" if box.clickedButton() is merge else "replace" if box.clickedButton() is replace_button else None
            if mode is None:
                return 0, 0
        added = updated = 0
        if mode == "replace":
            self.tags = list(imported)
            self.origins = [t.name if t.name in self.original_names else None for t in imported]
            added = len(imported)
        else:
            index = {t.name: i for i, t in enumerate(self.tags)}
            for tag in imported:
                if tag.name in index:
                    self.tags[index[tag.name]] = tag
                    updated += 1
                else:
                    self.tags.append(tag)
                    self.origins.append(None)
                    added += 1
        missing = sorted({t.connection for t in imported if t.connection} - {c.name for c in self.connections})
        if missing:
            self.connections += [ConnectionSpec(name, "opcua", "creata dall'importazione") for name in missing]
            self._refresh_connections()
        self._validate_all()
        self._fill_table()
        self._mark_dirty()
        note = f" Create le connessioni {', '.join(missing)}: completane l'endpoint." if missing else ""
        self.status.setText(f"Importati da {Path(path).name}: {added} nuovi, {updated} aggiornati.{note}")
        return added, updated

    def export_tags(self, path: str | None = None) -> Path | None:
        if path is None:
            start = str(self.tag_config.tags_path.with_name("tags_export.xlsx"))
            path, chosen = QFileDialog.getSaveFileName(self, "Esporta tag", start, "Excel (*.xlsx);;CSV (*.csv)")
            if not path:
                return None
            if not Path(path).suffix:
                path += ".csv" if "csv" in chosen.lower() else ".xlsx"
        try:
            result = write_tag_file(self.tags, path, backup=False)
        except (ConfigError, OSError) as exc:
            QMessageBox.critical(self, "Esportazione non riuscita", str(exc))
            return None
        self.status.setText(f"Esportati {len(self.tags)} tag in {result}")
        return result

    # ---- connessioni ----
    def _refresh_connections(self) -> None:
        current = self.conn_list.currentRow()
        self.conn_list.blockSignals(True)
        self.conn_list.clear()
        for spec in self.connections:
            item = QListWidgetItem(f"{spec.name}  ·  {spec.driver}" + (f"\n{spec.description}" if spec.description else ""))
            self.conn_list.addItem(item)
        self.conn_list.blockSignals(False)
        self.conn_list.setCurrentRow(min(max(0, current), len(self.connections) - 1))
        selected = self.conn_filter.currentData()
        self.conn_filter.blockSignals(True)
        self.conn_filter.clear()
        self.conn_filter.addItem("tutte", "")
        for spec in self.connections:
            self.conn_filter.addItem(spec.name, spec.name)
        self.conn_filter.setCurrentIndex(max(0, self.conn_filter.findData(selected)))
        self.conn_filter.blockSignals(False)
        self.form.set_connections(self.connections)

    def _tag_count(self, name: str) -> int:
        default = self.connections[0].name if self.connections else ""
        return sum(1 for t in self.tags if (t.connection or default) == name)

    def _connection_selected(self, row: int) -> None:
        spec = self.connections[row] if 0 <= row < len(self.connections) else None
        self.conn_form.set_connection(spec, self._tag_count(spec.name) if spec else 0)

    def _connection_edited(self) -> None:
        row = self.conn_list.currentRow()
        if not 0 <= row < len(self.connections):
            return
        old, new = self.connections[row], self.conn_form.build()
        self.connections[row] = new
        if old.name != new.name:  # rinomina: i tag la seguono
            self.tags = [replace(t, connection=new.name) if t.connection == old.name else t for t in self.tags]
            self._fill_table()
        item = self.conn_list.item(row)
        item.setText(f"{new.name}  ·  {new.driver}" + (f"\n{new.description}" if new.description else ""))
        self.form.set_connections(self.connections)
        self._refresh_filter_names()
        self._validate_all()
        self._fill_table()
        self._mark_dirty()

    def _refresh_filter_names(self) -> None:
        selected = self.conn_filter.currentIndex()
        self.conn_filter.blockSignals(True)
        self.conn_filter.clear()
        self.conn_filter.addItem("tutte", "")
        for spec in self.connections:
            self.conn_filter.addItem(spec.name, spec.name)
        self.conn_filter.setCurrentIndex(min(selected, self.conn_filter.count() - 1))
        self.conn_filter.blockSignals(False)

    def new_connection(self) -> ConnectionSpec:
        names = {c.name for c in self.connections}
        n = len(self.connections) + 1
        while f"plc{n}" in names:
            n += 1
        spec = ConnectionSpec(f"plc{n}", "opcua", "", {"endpoint": "opc.tcp://127.0.0.1:4840", "poll_ms": 500})
        self.connections.append(spec)
        self._refresh_connections()
        self.conn_list.setCurrentRow(len(self.connections) - 1)
        self._mark_dirty()
        return spec

    def delete_connection(self) -> bool:
        row = self.conn_list.currentRow()
        if not 0 <= row < len(self.connections):
            return False
        spec = self.connections[row]
        count = self._tag_count(spec.name)
        if count:
            QMessageBox.information(self, "Elimina connessione",
                                    f"{count} tag usano la connessione {spec.name}: spostali su un'altra connessione o eliminali prima.")
            return False
        if len(self.connections) == 1:
            QMessageBox.information(self, "Elimina connessione", "Serve almeno una connessione.")
            return False
        del self.connections[row]
        self._refresh_connections()
        self._validate_all()
        self._fill_table()
        self._mark_dirty()
        return True

    # ---- salvataggio ----
    def save(self, *, confirm: bool = True) -> bool:
        result = self.tag_config.validate(self.tags, self.connections)
        if not result.ok:
            self._validate_all()
            self._fill_table()
            self.tabs.setCurrentIndex(0)
            if self.tag_errors:
                self.only_errors.setChecked(True)
                self._select(min(self.tag_errors))
            shown = "\n".join(result.errors[:12]) + ("\n…" if len(result.errors) > 12 else "")
            if confirm:
                QMessageBox.warning(self, "Configurazione non valida", f"Correggi prima questi problemi:\n\n{shown}")
            self.status.setText(f"<span style='color:#e74c3c'>{len(result.errors)} problemi: salvataggio annullato</span>")
            return False
        current = {origin for origin in self.origins if origin}
        removed = sorted(self.original_names - current)
        used = {name: self.used_by(name) for name in removed}
        used = {name: ids for name, ids in used.items() if ids}
        if confirm and (used or result.warnings):
            text = ""
            if used:
                text += "Tag eliminati ancora usati nell'HMI:\n" + "\n".join(f"  {n}: {', '.join(ids[:5])}" for n, ids in used.items()) + "\n\n"
            if result.warnings:
                text += "\n".join(result.warnings) + "\n\n"
            if QMessageBox.question(self, "Salva tag", text + "Salvare comunque?") != QMessageBox.StandardButton.Yes:
                return False
        try:
            self.tag_config.save(self.tags, self.connections)
        except (ConfigError, OSError) as exc:
            QMessageBox.critical(self, "Salvataggio non riuscito", str(exc))
            return False
        self.renames = {origin: tag.name for origin, tag in zip(self.origins, self.tags) if origin and origin != tag.name}
        self._dirty = False
        self.accept()
        return True

    def reject(self) -> None:
        if self._dirty and self.isVisible():
            answer = QMessageBox.question(self, "Tag e connessioni", "Abbandonare le modifiche non salvate?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        super().reject()
