"""Finestra principale: una scheda per pagina del progetto, modalità modifica, salvataggio."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Callable

from loguru import logger
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QContextMenuEvent,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
)
from PySide6.QtWidgets import (
    QDockWidget,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QScrollArea,
    QTabWidget,
    QWidget,
)

from scada_core.errors import ConfigError
from scada_core.registry import TagRegistry

from .editor import WIDGET_MIME, PropertiesDialog, WidgetPalette, new_widget_spec
from .project import HmiProject, PageSpec, WidgetSpec
from .tag_bus import TagBus
from .widgets import WIDGET_TYPES, HmiWidget, create_widget


class PageCanvas(QWidget):
    """Area a posizionamento assoluto che ospita i widget di una pagina.

    In modalità modifica gestisce selezione, inserimento dalla palette (drag & drop),
    dialogo proprietà, duplicazione, eliminazione e spostamento da tastiera.
    """

    changed = Signal()
    tags_changed = Signal()
    selection_changed = Signal(object)

    def __init__(self, page: PageSpec, project: HmiProject, bus: TagBus, registry: TagRegistry) -> None:
        super().__init__()
        self.page = page
        self.project = project
        self.bus = bus
        self.registry = registry
        self.edit_mode = False
        self.selected: HmiWidget | None = None
        self.setFixedSize(project.canvas.width, project.canvas.height)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.widgets: list[HmiWidget] = []
        for spec in page.widgets:
            self._attach(create_widget(spec, bus, registry, self))

    # ---- widget ---------------------------------------------------------------
    def _attach(self, widget: HmiWidget) -> HmiWidget:
        widget.geometry_edited.connect(lambda _w: self.changed.emit())
        widget.selected.connect(self.select)
        widget.properties_requested.connect(self.edit_properties)
        widget.context_requested.connect(self._widget_menu)
        widget.set_edit_mode(self.edit_mode, self.project.canvas.grid)
        self.widgets.append(widget)
        return widget

    def _snap(self, value: int) -> int:
        grid = max(1, self.project.canvas.grid)
        return int(round(value / grid) * grid)

    def _clamp(self, spec: WidgetSpec) -> None:
        spec.width = min(spec.width, self.width())
        spec.height = min(spec.height, self.height())
        spec.x = min(max(0, spec.x), self.width() - spec.width)
        spec.y = min(max(0, spec.y), self.height() - spec.height)

    def taken_ids(self) -> set[str]:
        return {w.id for w in self.project.all_widgets()}

    def unique_id(self, prefix: str) -> str:
        taken = self.taken_ids()
        n = 1
        while f"{prefix}_{n}" in taken:
            n += 1
        return f"{prefix}_{n}"

    def _free_position(self, width: int, height: int) -> QPoint:
        """Prima posizione a cascata non occupata dall'angolo di un altro widget."""
        corners = {(w.spec.x, w.spec.y) for w in self.widgets}
        step = self._snap(20) or 20
        x = y = self._snap(20)
        while (x, y) in corners and x + width < self.width() and y + height < self.height():
            x += step
            y += step
        return QPoint(x, y)

    def add_widget(self, type_name: str, pos: QPoint | None = None) -> HmiWidget:
        """Nuovo widget del tipo dato; `pos` è il centro desiderato (None = posizione libera)."""
        cls = WIDGET_TYPES[type_name]
        width, height = cls.default_size
        if pos is None:
            pos = self._free_position(width, height)
        else:
            pos = QPoint(self._snap(pos.x() - width // 2), self._snap(pos.y() - height // 2))
        spec = new_widget_spec(type_name, self.unique_id(type_name), pos.x(), pos.y())
        self._clamp(spec)
        self.page.widgets.append(spec)
        widget = self._attach(create_widget(spec, self.bus, self.registry, self))
        widget.show()
        self.select(widget)
        self.changed.emit()
        return widget

    def remove_widget(self, widget: HmiWidget) -> None:
        if widget is self.selected:
            self.select(None)
        widget.detach()
        self.widgets.remove(widget)
        self.page.widgets.remove(widget.spec)
        widget.hide()
        widget.deleteLater()
        self.changed.emit()

    def replace_widget(self, widget: HmiWidget, spec: WidgetSpec) -> HmiWidget:
        """Ricrea il widget con una nuova spec (il tipo può aver cambiato i figli), stesso ordine Z."""
        self.page.widgets[self.page.widgets.index(widget.spec)] = spec
        position = self.widgets.index(widget)
        new = create_widget(spec, self.bus, self.registry, self)
        new.stackUnder(widget)
        widget.detach()
        self._attach(new)  # lo aggiunge in coda: lo si rimette al posto del vecchio
        self.widgets.pop()
        self.widgets[position] = new
        widget.hide()
        widget.deleteLater()
        new.show()
        if self.selected is widget:
            self.selected = None
            self.select(new)
        self.changed.emit()
        if spec.tag != widget.spec.tag:
            self.tags_changed.emit()
        return new

    def duplicate_widget(self, widget: HmiWidget) -> HmiWidget:
        spec = copy.deepcopy(widget.spec)
        spec.id = self.unique_id(spec.type)
        grid = max(1, self.project.canvas.grid)
        offset = grid * max(1, round(20 / grid))
        spec.x += offset
        spec.y += offset
        self._clamp(spec)
        self.page.widgets.append(spec)
        new = self._attach(create_widget(spec, self.bus, self.registry, self))
        new.show()
        self.select(new)
        self.changed.emit()
        return new

    # ---- selezione e proprietà ----------------------------------------------
    def select(self, widget: HmiWidget | None) -> None:
        if widget is self.selected:
            return
        if self.selected is not None:
            self.selected.set_selected(False)
        self.selected = widget
        if widget is not None:
            widget.set_selected(True)
            self.setFocus()
        self.selection_changed.emit(widget)

    def edit_properties(self, widget: HmiWidget | None = None) -> bool:
        widget = widget or self.selected
        if widget is None or not self.edit_mode:
            return False
        self.select(widget)
        dialog = PropertiesDialog(
            widget.spec, self.registry, self.taken_ids(), (self.width(), self.height()), self.window()
        )
        if dialog.exec() != PropertiesDialog.DialogCode.Accepted or dialog.result_spec is None:
            return False
        if dialog.result_spec != widget.spec:
            self._clamp(dialog.result_spec)
            self.replace_widget(widget, dialog.result_spec)
        return True

    def _widget_menu(self, widget: HmiWidget, global_pos: QPoint) -> None:
        self.select(widget)
        menu = QMenu(self)
        menu.addAction("Proprietà…", lambda: self.edit_properties(widget))
        menu.addAction("Duplica", lambda: self.duplicate_widget(widget))
        menu.addSeparator()
        menu.addAction("Porta in primo piano", lambda: self._restack(widget, top=True))
        menu.addAction("Porta sullo sfondo", lambda: self._restack(widget, top=False))
        menu.addSeparator()
        menu.addAction("Elimina", lambda: self.remove_widget(widget))
        menu.exec(global_pos)

    def _restack(self, widget: HmiWidget, *, top: bool) -> None:
        """L'ordine nella lista del progetto è l'ordine Z: l'ultimo sta sopra."""
        self.page.widgets.remove(widget.spec)
        self.widgets.remove(widget)
        if top:
            self.page.widgets.append(widget.spec)
            self.widgets.append(widget)
            widget.raise_()
        else:
            self.page.widgets.insert(0, widget.spec)
            self.widgets.insert(0, widget)
            widget.lower()
        self.changed.emit()

    # ---- eventi in modalità modifica ------------------------------------------
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.edit_mode:
            self.select(None)
            self.setFocus()
        super().mousePressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if not self.edit_mode:
            return
        menu = QMenu(self)
        add_menu = menu.addMenu("Aggiungi qui")
        for type_name, cls in sorted(WIDGET_TYPES.items(), key=lambda kv: kv[1].display_name or kv[0]):
            add_menu.addAction(cls.display_name or type_name, lambda t=type_name, p=event.pos(): self.add_widget(t, p))
        menu.exec(event.globalPos())

    def keyPressEvent(self, event: QKeyEvent) -> None:
        widget = self.selected
        if not self.edit_mode or widget is None:
            super().keyPressEvent(event)
            return
        key = event.key()
        step = 1 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else max(1, self.project.canvas.grid)
        moves = {Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0), Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step)}
        if key in moves:
            dx, dy = moves[key]
            x = min(max(0, widget.x() + dx), self.width() - widget.width())
            y = min(max(0, widget.y() + dy), self.height() - widget.height())
            widget.move(x, y)
            widget.commit_geometry()
        elif key == Qt.Key.Key_Escape:
            self.select(None)
        else:
            super().keyPressEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.edit_mode and event.mimeData().hasFormat(WIDGET_MIME):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        self.dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        type_name = bytes(event.mimeData().data(WIDGET_MIME).data()).decode()
        if not self.edit_mode or type_name not in WIDGET_TYPES:
            event.ignore()
            return
        self.add_widget(type_name, event.position().toPoint())
        event.acceptProposedAction()

    # ---- stato ------------------------------------------------------------------
    def set_edit_mode(self, enabled: bool) -> None:
        self.edit_mode = enabled
        if not enabled:
            self.select(None)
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
        """`on_project_loaded` riceve il progetto dopo un caricamento e dopo ogni modifica dei
        tag collegati (nuovo widget, tag cambiato): serve a iscrivere i tag nuovi alla sorgente."""
        super().__init__()
        self.bus = bus
        self.registry = registry
        self.project = project
        self.source_label = source_label
        self._on_project_loaded = on_project_loaded
        self._dirty = False
        self.canvases: list[PageCanvas] = []

        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(lambda _i: self._update_edit_actions())
        self.setCentralWidget(self.tabs)
        self.palette_dock = QDockWidget("Oggetti", self)
        self.palette_dock.setObjectName("palette")
        self.palette_dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable | QDockWidget.DockWidgetFeature.DockWidgetFloatable)
        self.palette = WidgetPalette(bus, registry, self.add_widget)
        self.palette_dock.setWidget(self.palette)
        self.palette_dock.setStyleSheet("QDockWidget { color:#c8ced4; } QDockWidget::title { background:#262d34; padding:4px; }")
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.palette_dock)
        self.palette_dock.hide()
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

        edit_menu = self.menuBar().addMenu("&Modifica")
        self.properties_action = self._add_action(
            edit_menu, "&Proprietà…", QKeySequence("Alt+Return"), lambda: self._on_selected(lambda c: c.edit_properties())
        )
        self.duplicate_action = self._add_action(
            edit_menu, "&Duplica", QKeySequence("Ctrl+D"), lambda: self._on_selected(lambda c: c.duplicate_widget(c.selected))
        )
        self.delete_action = self._add_action(
            edit_menu, "&Elimina", QKeySequence.StandardKey.Delete, lambda: self._on_selected(lambda c: c.remove_widget(c.selected))
        )
        self.selection_actions = (self.properties_action, self.duplicate_action, self.delete_action)
        self._update_edit_actions()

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
            canvas.tags_changed.connect(self._ensure_subscribed)
            canvas.selection_changed.connect(lambda _w: self._update_edit_actions())
            scroll = QScrollArea()
            scroll.setWidget(canvas)
            scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
            scroll.setStyleSheet("QScrollArea { background:#161b20; border:none; }")
            self.tabs.addTab(scroll, page.title)
            self.canvases.append(canvas)
        for problem in self.project.validate(self.registry, WIDGET_TYPES):
            logger.warning("Progetto HMI: {}", problem)
        self.edit_action.setChecked(False)
        self.palette_dock.hide()
        self._update_edit_actions()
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
        self.palette_dock.setVisible(enabled)
        self._update_edit_actions()
        self.statusBar().showMessage(
            "Modalità modifica: trascina gli oggetti dalla palette; doppio click o tasto destro su un oggetto"
            " per le proprietà; frecce per spostare; Ctrl+S salva"
            if enabled
            else "Modalità operatore",
            0 if enabled else 3000,
        )

    @property
    def edit_mode(self) -> bool:
        return self.edit_action.isChecked()

    @property
    def current_canvas(self) -> PageCanvas | None:
        index = self.tabs.currentIndex()
        return self.canvases[index] if 0 <= index < len(self.canvases) else None

    def add_widget(self, type_name: str) -> HmiWidget | None:
        """Aggiunge un widget alla pagina corrente (doppio click nella palette)."""
        canvas = self.current_canvas
        if canvas is None or not self.edit_mode:
            return None
        widget = canvas.add_widget(type_name)
        scroll = self.tabs.currentWidget()
        if isinstance(scroll, QScrollArea):
            scroll.ensureWidgetVisible(widget)
        return widget

    def _on_selected(self, action: Callable[[PageCanvas], object]) -> None:
        canvas = self.current_canvas
        if self.edit_mode and canvas is not None and canvas.selected is not None:
            action(canvas)

    def _update_edit_actions(self) -> None:
        canvas = self.current_canvas
        has_selection = self.edit_mode and canvas is not None and canvas.selected is not None
        for action in getattr(self, "selection_actions", ()):
            action.setEnabled(has_selection)

    def _ensure_subscribed(self) -> None:
        if self._on_project_loaded is not None:
            self._on_project_loaded(self.project)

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
