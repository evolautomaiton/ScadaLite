"""Finestra principale: una scheda per pagina del progetto, modalità modifica, salvataggio."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from loguru import logger
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QColor, QKeySequence, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QTabWidget,
    QWidget,
)

from scada_core.errors import ConfigError
from scada_core.registry import TagRegistry

from .project import HmiProject, PageSpec
from .tag_bus import TagBus
from .widgets import WIDGET_TYPES, HmiWidget, create_widget


class PageCanvas(QWidget):
    """Area a posizionamento assoluto che ospita i widget di una pagina."""

    changed = Signal()

    def __init__(self, page: PageSpec, project: HmiProject, bus: TagBus, registry: TagRegistry) -> None:
        super().__init__()
        self.page = page
        self.project = project
        self.edit_mode = False
        self.setFixedSize(project.canvas.width, project.canvas.height)
        self.widgets: list[HmiWidget] = []
        for spec in page.widgets:
            widget = create_widget(spec, bus, registry, self)
            widget.geometry_edited.connect(lambda _w: self.changed.emit())
            self.widgets.append(widget)

    def set_edit_mode(self, enabled: bool) -> None:
        self.edit_mode = enabled
        for widget in self.widgets:
            widget.set_edit_mode(enabled, self.project.canvas.grid)
        self.update()

    def detach(self) -> None:
        for widget in self.widgets:
            widget.detach()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self.project.canvas.background))
        if self.edit_mode:
            painter.setPen(QColor(255, 255, 255, 35))
            grid = max(5, self.project.canvas.grid)
            for x in range(0, self.width(), grid):
                for y in range(0, self.height(), grid):
                    painter.drawPoint(x, y)


class MainWindow(QMainWindow):
    def __init__(
        self,
        bus: TagBus,
        registry: TagRegistry,
        project: HmiProject,
        *,
        source_label: str = "",
        on_project_loaded: Callable[[HmiProject], None] | None = None,
    ) -> None:
        super().__init__()
        self.bus = bus
        self.registry = registry
        self.project = project
        self.source_label = source_label
        self._on_project_loaded = on_project_loaded
        self._dirty = False
        self.canvases: list[PageCanvas] = []

        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self._build_menu()
        self._connection_label = QLabel()
        self.statusBar().addPermanentWidget(self._connection_label)
        bus.connection_changed.connect(self._show_connection)
        bus.write_failed.connect(self._show_write_error)
        self._show_connection(bus.connected)
        self.setStyleSheet(
            "QMainWindow, QTabWidget::pane { background:#161b20; }"
            "QTabBar::tab { background:#262d34; color:#c8ced4; padding:6px 16px; }"
            "QTabBar::tab:selected { background:#3b4450; color:#ffffff; }"
            "QStatusBar { background:#11161a; color:#c8ced4; }"
        )
        self._build_pages()

    # ---- costruzione ----------------------------------------------------
    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        self._add_action(file_menu, "&Apri progetto…", QKeySequence.StandardKey.Open, self.open_project_dialog)
        self._add_action(file_menu, "&Ricarica", QKeySequence("F5"), self.reload_project)
        self._add_action(file_menu, "&Salva", QKeySequence.StandardKey.Save, self.save_project)
        self._add_action(file_menu, "Salva &con nome…", QKeySequence.StandardKey.SaveAs, self.save_project_as)
        file_menu.addSeparator()
        self._add_action(file_menu, "&Esci", QKeySequence.StandardKey.Quit, self.close)

        view_menu = self.menuBar().addMenu("&Visualizza")
        self.edit_action = self._add_action(view_menu, "&Modalità modifica", QKeySequence("Ctrl+E"), self.set_edit_mode)
        self.edit_action.setCheckable(True)

    def _add_action(self, menu, text: str, shortcut, slot) -> QAction:  # type: ignore[no-untyped-def]
        action = QAction(text, self)
        action.setShortcut(shortcut)
        action.triggered.connect(slot)
        menu.addAction(action)
        return action

    def _build_pages(self) -> None:
        for canvas in self.canvases:
            canvas.detach()
        self.tabs.clear()
        self.canvases = []
        for page in self.project.pages:
            canvas = PageCanvas(page, self.project, self.bus, self.registry)
            canvas.changed.connect(self._mark_dirty)
            scroll = QScrollArea()
            scroll.setWidget(canvas)
            scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
            scroll.setStyleSheet("QScrollArea { background:#161b20; border:none; }")
            self.tabs.addTab(scroll, page.title)
            self.canvases.append(canvas)
        for problem in self.project.validate(self.registry, WIDGET_TYPES):
            logger.warning("Progetto HMI: {}", problem)
        self.edit_action.setChecked(False)
        self._dirty = False
        self._update_title()

    # ---- progetto --------------------------------------------------------
    def load_project(self, path: str | Path) -> bool:
        try:
            project = HmiProject.load(path)
        except ConfigError as exc:
            QMessageBox.critical(self, "Progetto non valido", str(exc))
            return False
        self.project = project
        if self._on_project_loaded is not None:
            self._on_project_loaded(project)
        self._build_pages()
        self.statusBar().showMessage(f"Caricato {project.path}", 5000)
        return True

    def open_project_dialog(self) -> None:
        if not self._confirm_discard():
            return
        start = str(self.project.path.parent) if self.project.path else ""
        path, _ = QFileDialog.getOpenFileName(self, "Apri progetto HMI", start, "Progetto HMI (*.json *.yaml *.yml)")
        if path:
            self.load_project(path)

    def reload_project(self) -> None:
        if self.project.path and self._confirm_discard():
            self.load_project(self.project.path)

    def save_project(self) -> bool:
        if self.project.path is None:
            return self.save_project_as()
        try:
            path = self.project.save()
        except OSError as exc:
            QMessageBox.critical(self, "Salvataggio non riuscito", str(exc))
            return False
        self._dirty = False
        self._update_title()
        self.statusBar().showMessage(f"Salvato {path}", 5000)
        return True

    def save_project_as(self) -> bool:
        start = str(self.project.path) if self.project.path else "hmi_project.json"
        path, _ = QFileDialog.getSaveFileName(self, "Salva progetto HMI", start, "JSON (*.json);;YAML (*.yaml *.yml)")
        if not path:
            return False
        self.project.path = Path(path)
        return self.save_project()

    # ---- modalità modifica ---------------------------------------------
    def set_edit_mode(self, enabled: bool) -> None:
        for canvas in self.canvases:
            canvas.set_edit_mode(enabled)
        self.edit_action.setChecked(enabled)
        self.statusBar().showMessage(
            "Modalità modifica: trascina per spostare, angolo in basso a destra per ridimensionare; Ctrl+S salva"
            if enabled
            else "Modalità operatore",
            0 if enabled else 3000,
        )

    def _mark_dirty(self) -> None:
        self._dirty = True
        self._update_title()

    @property
    def dirty(self) -> bool:
        return self._dirty

    def _update_title(self) -> None:
        mark = " *" if self._dirty else ""
        self.setWindowTitle(f"{self.project.name}{mark} — scada-lite HMI")

    def _confirm_discard(self) -> bool:
        if not self._dirty:
            return True
        answer = QMessageBox.question(
            self,
            "Modifiche non salvate",
            "Il layout è stato modificato. Salvare prima di continuare?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self.save_project()
        return answer == QMessageBox.StandardButton.Discard

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._confirm_discard():
            event.accept()
        else:
            event.ignore()

    # ---- stato ------------------------------------------------------------
    def _show_connection(self, connected: bool) -> None:
        color, text = ("#2ecc40", "connesso") if connected else ("#e74c3c", "non connesso")
        self._connection_label.setText(f"<span style='color:{color}'>●</span> {self.source_label} {text}")

    def _show_write_error(self, name: str, message: str) -> None:
        self.statusBar().showMessage(f"Scrittura {name} fallita: {message}", 8000)
