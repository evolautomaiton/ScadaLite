"""Consultazione di log e storico, e impostazione della cartella dei log.

- `LogViewerDialog`: scheda «Log» (file della cartella dei log, filtro per livello e testo,
  aggiornamento automatico) e scheda «Storico» (record della tabella `tag_log` su MariaDB,
  per tag e intervallo, esportabili in CSV). Si apre dal menu Visualizza o da un «Pulsante
  log / storico» sulle pagine; è a disposizione anche dell'operatore.
- `LogSettingsDialog`: cartella, livello, rotazione e conservazione dei log in plant.yaml,
  con il controllo del disco (meglio uno diverso da quello di sistema). Solo in modalità modifica.
"""

from __future__ import annotations

import csv
import itertools
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from PySide6.QtCore import QDateTime, QObject, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFontDatabase, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from scada_core.config import ConfigFile
from scada_core.log_paths import LEVELS, LogSettings, check_writable, disk_info, log_dir, write_settings
from scada_core.registry import TagRegistry

from .history import HistoryProvider, Record

TAIL_BYTES = 2 * 1024 * 1024     # di un file di log si mostrano gli ultimi 2 MB
LEVEL_ORDER = {"TRACE": 0, "DEBUG": 1, "INFO": 2, "SUCCESS": 2, "WARNING": 3, "ERROR": 4, "CRITICAL": 5}
_LEVEL_RE = re.compile(r"\|\s*(TRACE|DEBUG|INFO|SUCCESS|WARNING|ERROR|CRITICAL)\s*\|")
TABS = ("log", "storico")
RANGES = (("Ultima ora", 1), ("Ultime 8 ore", 8), ("Ultime 24 ore", 24), ("Ultimi 7 giorni", 24 * 7),
          ("Ultimi 30 giorni", 24 * 30), ("Intervallo personalizzato", 0))


# ---- file di log ------------------------------------------------------------------------------
def list_log_files(directory: Path) -> list[Path]:
    """File di log della cartella (anche quelli ruotati), dal più recente."""
    try:
        files = [p for p in directory.iterdir() if p.is_file() and ".log" in p.name and not p.name.startswith(".")]
    except OSError:
        return []
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def read_tail(path: Path, max_bytes: int = TAIL_BYTES) -> tuple[str, bool]:
    """Ultimi `max_bytes` del file; True se il file è stato troncato."""
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - max_bytes))
        data = handle.read()
    truncated = size > max_bytes
    if truncated:   # dalla prima riga completa
        data = data[data.find(b"\n") + 1:]
    return data.decode("utf-8", errors="replace"), truncated


def filter_lines(lines: Iterable[str], min_level: str = "", text: str = "") -> list[str]:
    """Righe con livello almeno `min_level` e che contengono `text` (senza maiuscole).
    Le righe senza livello (traceback, continuazioni) seguono quella che le precede."""
    threshold = LEVEL_ORDER.get(min_level.upper(), 0) if min_level else 0
    needle = text.lower()
    result, current = [], 0
    for line in lines:
        match = _LEVEL_RE.search(line)
        if match:
            current = LEVEL_ORDER[match.group(1)]
        if current >= threshold and (not needle or needle in line.lower()):
            result.append(line)
    return result


def _size_text(size: int) -> str:
    for unit in ("B", "kB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


class _LogHighlighter(QSyntaxHighlighter):
    COLORS = {"WARNING": "#f39c12", "ERROR": "#e74c3c", "CRITICAL": "#e74c3c", "DEBUG": "#8a949e"}

    def highlightBlock(self, text: str) -> None:  # noqa: N802 - API Qt
        match = _LEVEL_RE.search(text)
        if match and match.group(1) in self.COLORS:
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(self.COLORS[match.group(1)]))
            self.setFormat(0, len(text), fmt)


class LogTab(QWidget):
    def __init__(self, directory: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.directory = directory
        self.current: Path | None = None
        self._lines: list[str] = []
        self._signature: tuple[int, float] | None = None

        self.folder_label = QLabel()
        self.folder_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        browse = QPushButton("Altra cartella…")
        browse.clicked.connect(self._choose_folder)
        open_folder = QPushButton("Apri cartella")
        open_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.directory))))
        top = QHBoxLayout()
        top.addWidget(self.folder_label, 1)
        top.addWidget(browse)
        top.addWidget(open_folder)

        self.files = QTableWidget(0, 3)
        self.files.setHorizontalHeaderLabels(["File", "Dimensione", "Modificato"])
        self.files.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.files.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.files.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.files.verticalHeader().hide()
        header = self.files.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.files.setTextElideMode(Qt.TextElideMode.ElideMiddle)   # i log ruotati hanno nomi lunghi
        self.files.itemSelectionChanged.connect(self._on_file_selected)

        self.level = QComboBox()
        self.level.addItem("Tutti i livelli", "")
        for name in ("INFO", "WARNING", "ERROR"):
            self.level.addItem(f"{name} e superiori", name)
        self.level.currentIndexChanged.connect(lambda _i: self._render())
        self.search = QLineEdit()
        self.search.setPlaceholderText("Cerca nel log…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self._render())
        self.follow = QCheckBox("Aggiorna automaticamente")
        self.follow.setChecked(True)
        refresh = QPushButton("Aggiorna")
        refresh.clicked.connect(self.refresh)
        filters = QHBoxLayout()
        filters.addWidget(self.level)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.follow)
        filters.addWidget(refresh)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.view.setStyleSheet("QPlainTextEdit { background:#11161a; color:#d6dbe0; }")
        self._highlighter = _LogHighlighter(self.view.document())
        self.status = QLabel()
        self.status.setStyleSheet("color:#8a949e;")

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addLayout(filters)
        right_layout.addWidget(self.view, 1)
        right_layout.addWidget(self.status)
        splitter = QSplitter()
        splitter.addWidget(self.files)
        splitter.addWidget(right)
        splitter.setSizes([420, 680])

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(splitter, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self._poll)
        self.timer.start()
        self.refresh()

    def refresh(self) -> None:
        self.folder_label.setText(f"Cartella: {self.directory}")
        selected = self.current
        files = list_log_files(self.directory)
        self.files.blockSignals(True)
        self.files.setRowCount(len(files))
        for row, path in enumerate(files):
            stat = path.stat()
            name = QTableWidgetItem(path.name)
            name.setData(Qt.ItemDataRole.UserRole, str(path))
            name.setToolTip(path.name)
            self.files.setItem(row, 0, name)
            self.files.setItem(row, 1, QTableWidgetItem(_size_text(stat.st_size)))
            self.files.setItem(row, 2, QTableWidgetItem(datetime.fromtimestamp(stat.st_mtime).strftime("%d/%m/%Y %H:%M:%S")))
        self.files.blockSignals(False)
        if not files:
            self.current = None
            self._lines = []
            self._render()
            self.status.setText("nessun file di log in questa cartella")
            return
        row = next((i for i, p in enumerate(files) if p == selected), 0)
        self.files.selectRow(row)
        if files[row] == selected:
            self._load(force=True)

    def select_file(self, name: str) -> bool:
        for row in range(self.files.rowCount()):
            if self.files.item(row, 0).text() == name:
                self.files.selectRow(row)
                return True
        return False

    def _choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Cartella dei log", str(self.directory))
        if folder:
            self.directory = Path(folder)
            self.current = None
            self.refresh()

    def _on_file_selected(self) -> None:
        items = self.files.selectedItems()
        if not items:
            return
        self.current = Path(self.files.item(items[0].row(), 0).data(Qt.ItemDataRole.UserRole))
        self._signature = None
        self._load(force=True)

    def _load(self, force: bool = False) -> None:
        if self.current is None:
            return
        try:
            stat = self.current.stat()
            signature = (stat.st_size, stat.st_mtime)
            if not force and signature == self._signature:
                return
            text, truncated = read_tail(self.current)
        except OSError as exc:
            self._lines = []
            self._render()
            self.status.setText(f"impossibile leggere {self.current.name}: {exc.strerror or exc}")
            return
        self._signature = signature
        self._lines = text.splitlines()
        self._truncated = truncated
        self._render()

    def _render(self) -> None:
        bar = self.view.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 2
        lines = filter_lines(self._lines, self.level.currentData() or "", self.search.text())
        self.view.setPlainText("\n".join(lines))
        if at_end or self.follow.isChecked():
            bar.setValue(bar.maximum())
        if self.current is not None:
            note = " (mostrati solo gli ultimi 2 MB)" if getattr(self, "_truncated", False) else ""
            self.status.setText(f"{self.current.name}: {len(lines)} righe su {len(self._lines)}{note}")

    def _poll(self) -> None:
        if self.follow.isChecked() and self.isVisible():
            self._load()


# ---- storico ----------------------------------------------------------------------------------
class RecordLoader(QObject):
    finished = Signal(int, object, str)   # token, record, errore

    def __init__(self) -> None:
        super().__init__()
        self._tokens = itertools.count(1)

    def request(self, provider: HistoryProvider, tags: list[str], start: datetime, end: datetime, limit: int) -> int:
        token = next(self._tokens)

        def run() -> None:
            try:
                rows, error = provider.records(tags, start, end, limit), ""
            except Exception as exc:  # noqa: BLE001 - il messaggio va all'operatore
                rows, error = [], str(exc)
            self.finished.emit(token, rows, error)

        QThreadPool.globalInstance().start(run)
        return token


def format_record_value(record: Record, decimals: int | None = None) -> str:
    _t, _name, value, text, _q = record
    if text is not None:
        return text
    if value is None:
        return ""
    if decimals is not None:
        return f"{value:.{decimals}f}".replace(".", ",")
    return f"{value:g}".replace(".", ",")


def write_records_csv(path: Path, records: list[Record], registry: TagRegistry | None = None) -> None:
    """CSV per Excel in italiano: separatore `;`, virgola decimale, ora locale."""
    with Path(path).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["data_ora", "tag", "valore", "unita", "qualita"])
        for record in records:
            unit = registry.get(record[1]).extra.get("unit", "") if registry is not None and record[1] in registry else ""
            stamp = datetime.fromtimestamp(record[0]).strftime("%d/%m/%Y %H:%M:%S.%f")[:-3]
            writer.writerow([stamp, record[1], format_record_value(record), unit or "", record[4]])


class HistoryTab(QWidget):
    def __init__(self, history: HistoryProvider | None, registry: TagRegistry | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.registry = registry
        self.records: list[Record] = []
        self.loader = RecordLoader()
        self.loader.finished.connect(self._on_loaded)
        self._token = 0

        self.tag = QComboBox()
        self.tag.setEditable(True)
        self.tag.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.tag.addItem("Tutti i tag", "")
        for tag in registry or []:
            self.tag.addItem(f"{tag.name}" + (f" — {tag.description}" if tag.description else ""), tag.name)
        self.tag.setMinimumWidth(260)
        self.range = QComboBox()
        for label, hours in RANGES:
            self.range.addItem(label, hours)
        self.range.setCurrentIndex(2)
        self.range.currentIndexChanged.connect(self._on_range)
        now = QDateTime.currentDateTime()
        self.start = QDateTimeEdit(now.addDays(-1))
        self.end = QDateTimeEdit(now)
        for edit in (self.start, self.end):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat("dd/MM/yyyy HH:mm")
        self.limit = QSpinBox()
        self.limit.setRange(100, 200000)
        self.limit.setSingleStep(1000)
        self.limit.setValue(5000)
        self.limit.setSuffix(" record")
        self.search_button = QPushButton("Cerca")
        self.search_button.setDefault(True)
        self.search_button.clicked.connect(self.search)
        self.export_button = QPushButton("Esporta CSV…")
        self.export_button.clicked.connect(self.export_csv)
        self.export_button.setEnabled(False)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Tag"))
        row1.addWidget(self.tag, 1)
        row1.addWidget(QLabel("Periodo"))
        row1.addWidget(self.range)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Dal"))
        row2.addWidget(self.start)
        row2.addWidget(QLabel("al"))
        row2.addWidget(self.end)
        row2.addWidget(QLabel("Massimo"))
        row2.addWidget(self.limit)
        row2.addStretch(1)
        row2.addWidget(self.search_button)
        row2.addWidget(self.export_button)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Data e ora", "Tag", "Valore", "Unità", "Qualità"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.status = QLabel()
        self.status.setStyleSheet("color:#8a949e;")

        layout = QVBoxLayout(self)
        layout.addLayout(row1)
        layout.addLayout(row2)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        self._on_range()
        if history is None:
            self.search_button.setEnabled(False)
            self.status.setText("Storico non disponibile: database non configurato o disattivato (hmi.history in plant.yaml).")

    def set_tag(self, name: str) -> None:
        index = self.tag.findData(name)
        if index >= 0:
            self.tag.setCurrentIndex(index)

    def _on_range(self) -> None:
        hours = self.range.currentData()
        custom = not hours
        self.start.setEnabled(custom)
        self.end.setEnabled(custom)
        if not custom:
            now = QDateTime.currentDateTime()
            self.end.setDateTime(now)
            self.start.setDateTime(now.addSecs(-3600 * int(hours)))

    def interval(self) -> tuple[datetime, datetime]:
        hours = self.range.currentData()
        if hours:
            end = datetime.now().astimezone()
            return end - timedelta(hours=int(hours)), end
        start = self.start.dateTime().toPython().astimezone()
        end = self.end.dateTime().toPython().astimezone()
        return start, end

    def selected_tags(self) -> list[str]:
        data = self.tag.currentData()
        if self.tag.currentText() != self.tag.itemText(self.tag.currentIndex()):   # testo scritto a mano
            data = self.tag.currentText().split(" — ")[0].strip()
        return [data] if data else []

    def search(self) -> None:
        if self.history is None:
            return
        start, end = self.interval()
        if end <= start:
            self.status.setText("Intervallo non valido: la fine deve essere dopo l'inizio.")
            return
        self.search_button.setEnabled(False)
        self.status.setText("Ricerca nello storico…")
        self._token = self.loader.request(self.history, self.selected_tags(), start, end, self.limit.value())

    def _on_loaded(self, token: int, rows: Any, error: str) -> None:
        if token != self._token:
            return
        self.search_button.setEnabled(True)
        if error:
            self.status.setText(f"Errore: {error}")
            return
        self.show_records(list(rows))

    def show_records(self, rows: list[Record]) -> None:
        self.records = rows
        self.table.setRowCount(len(rows))
        for i, record in enumerate(rows):
            tag = self.registry.get(record[1]) if self.registry is not None and record[1] in self.registry else None
            cells = [
                datetime.fromtimestamp(record[0]).strftime("%d/%m/%Y %H:%M:%S"),
                record[1],
                format_record_value(record),
                tag.extra.get("unit", "") if tag is not None else "",
                record[4],
            ]
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if column == 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if column == 4 and text != "GOOD":
                    item.setForeground(QColor("#e67e22"))
                self.table.setItem(i, column, item)
        self.table.resizeColumnToContents(0)
        self.export_button.setEnabled(bool(rows))
        more = " (raggiunto il massimo: restringi il periodo o aumenta il limite)" if len(rows) >= self.limit.value() else ""
        self.status.setText(f"{len(rows)} record, dal più recente{more}")

    def export_csv(self) -> None:
        if not self.records:
            return
        name = f"storico_{datetime.now():%Y%m%d_%H%M}.csv"
        path, _ = QFileDialog.getSaveFileName(self, "Esporta storico", str(Path.home() / name), "CSV (*.csv)")
        if not path:
            return
        try:
            write_records_csv(Path(path), self.records, self.registry)
        except OSError as exc:
            QMessageBox.critical(self, "Esporta storico", f"Salvataggio non riuscito: {exc}")
            return
        self.status.setText(f"{len(self.records)} record esportati in {path}")


class LogViewerDialog(QDialog):
    """Log e storico. Non modale: si può tenere aperta accanto all'HMI."""

    def __init__(
        self,
        config: ConfigFile | None,
        history: HistoryProvider | None,
        registry: TagRegistry | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Log e storico")
        self.resize(1100, 680)
        directory = log_dir(config) if config is not None else Path.cwd() / "logs"
        self.tabs = QTabWidget()
        self.log_tab = LogTab(directory)
        self.history_tab = HistoryTab(history, registry)
        self.tabs.addTab(self.log_tab, "Log")
        self.tabs.addTab(self.history_tab, "Storico")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(buttons)

    def show_view(self, view: str = "log", tag: str = "") -> None:
        self.tabs.setCurrentIndex(TABS.index(view) if view in TABS else 0)
        if view == "storico" and tag:
            self.history_tab.set_tag(tag)
            self.history_tab.search()
        elif view == "log":
            self.log_tab.refresh()


# ---- impostazioni -----------------------------------------------------------------------------
class LogSettingsDialog(QDialog):
    def __init__(self, config: ConfigFile, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("Impostazioni dei log")
        self.resize(640, 0)
        settings = LogSettings.from_config(config)

        self.directory = QLineEdit(settings.directory)
        self.directory.textChanged.connect(lambda _t: self._update_info())
        browse = QPushButton("Sfoglia…")
        browse.clicked.connect(self._browse)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.directory, 1)
        folder_row.addWidget(browse)
        self.info = QLabel()     # senza a capo automatico: con il testo HTML Qt ne sbaglia l'altezza
        self.info.setTextFormat(Qt.TextFormat.RichText)

        self.level = QComboBox()
        self.level.addItems(LEVELS)
        self.level.setCurrentText(settings.level if settings.level in LEVELS else "INFO")
        self.rotation = QSpinBox()
        self.rotation.setRange(1, 1000)
        self.rotation.setSuffix(" MB")
        self.rotation.setValue(settings.rotation_mb)
        self.retention = QSpinBox()
        self.retention.setRange(1, 3650)
        self.retention.setSuffix(" giorni")
        self.retention.setValue(settings.retention_days)
        self.audit = QCheckBox("Anche il registro dell'accesso remoto (remote_audit.log)")
        self.audit.setChecked(settings.move_audit)

        form = QFormLayout()
        form.addRow("Cartella dei log", folder_row)
        form.addRow("", self.info)
        form.addRow("Livello", self.level)
        form.addRow("Nuovo file oltre", self.rotation)
        form.addRow("Conserva i file per", self.retention)
        form.addRow("", self.audit)
        note = QLabel(
            "Consigliato un disco diverso da quello di sistema: le scritture continue e un disco pieno "
            "non devono fermare il PC. I percorsi relativi partono dalla cartella di plant.yaml.<br>"
            "L'HMI usa subito la nuova cartella; daemon, logger e accesso remoto dal prossimo avvio "
            "(<b>scada restart</b>). I log già scritti restano nella cartella precedente."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color:#8a949e;")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Salva", QDialogButtonBox.ButtonRole.AcceptRole).setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(buttons)
        self._update_info()

    def settings(self) -> LogSettings:
        return LogSettings(
            directory=self.directory.text().strip() or ".",
            level=self.level.currentText(),
            rotation_mb=self.rotation.value(),
            retention_days=self.retention.value(),
            move_audit=self.audit.isChecked(),
        )

    def _browse(self) -> None:
        start = str(self.settings().resolved(self.config))
        folder = QFileDialog.getExistingDirectory(self, "Cartella dei log", start)
        if folder:
            self.directory.setText(folder)

    def _update_info(self) -> None:
        path = self.settings().resolved(self.config)
        disk = disk_info(path)
        lines = [f"{path}" + ("" if disk.exists else " (verrà creata)"), disk.free_text]
        if disk.system_disk:
            lines.append(f"<span style='color:#e67e22'>⚠ È sul disco di sistema ({disk.system_label}):<br>"
                         "meglio una cartella su un altro disco, ad esempio D:\\SCADA-log</span>")
        elif disk.system_disk is False:
            lines.append("<span style='color:#27ae60'>✓ Disco diverso da quello di sistema</span>")
        if disk.free_bytes is not None and disk.free_bytes < 1e9:
            lines.append("<span style='color:#e74c3c'>Meno di 1 GB libero</span>")
        self.info.setText("<br>".join(lines))
        self.adjustSize()

    def accept(self) -> None:
        settings = self.settings()
        path = settings.resolved(self.config)
        error = check_writable(path)
        if error:
            QMessageBox.critical(self, "Impostazioni dei log", error)
            return
        if self.config.path is None:
            QMessageBox.critical(self, "Impostazioni dei log", "file di configurazione sconosciuto")
            return
        try:
            write_settings(self.config.path, settings)
            self.config.data = ConfigFile.load(self.config.path).data
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Impostazioni dei log", f"Salvataggio non riuscito: {exc}")
            return
        super().accept()
