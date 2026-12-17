"""Finestra principale: una scheda per pagina del progetto, modalità modifica, salvataggio."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable, Iterable

from loguru import logger
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QResizeEvent,
    QCloseEvent,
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
    QShortcut,
)
from PySide6.QtWidgets import (
    QDialog,
    QDockWidget,
    QFileDialog,
    QFrame,
    QGraphicsScene,
    QGraphicsView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from scada_core.cameras import CameraHub, cameras_path, current_hub, load_cameras, set_hub
from scada_core.config import ConfigFile
from scada_core.errors import ConfigError
from scada_core.licensing import UNRESTRICTED, LicenseStatus
from scada_core.log_paths import log_dir
from scada_core.logging_setup import setup_logging
from scada_core.registry import TagRegistry
from scada_core.tag_config import TagConfiguration

from .alarms import AlarmManager, AlarmPanel

from .editor import WIDGET_MIME, PageDialog, PropertiesDialog, WidgetPalette, new_widget_spec
from .line_draw import LineDrawLayer
from .graphics import load_image, resolve_path
from .log_viewer import LogSettingsDialog, LogViewerDialog
from .recipe_ui import LoadRecipeDialog, RecipeEditorDialog, SaveRecipeDialog
from .recipes import RecipeError, RecipeStore, collect_values, prepare_writes
from .macro_engine import MacroEngine, run_key
from .page_lock import DEFAULT_LOCK_MINUTES, MIN_LENGTH, UnlockTracker, hash_password, verify_password
from .page_lock_ui import LockScreen, PasswordDialog
from .params import params_key, substitute, substitute_text
from .project import PAGE_FITS, HmiProject, PageSpec, WidgetSpec
from .tag_bus import TagBus
from .widgets import (
    WIDGET_TYPES,
    CameraWidget,
    HmiWidget,
    ImageWidget,
    MacroButtonWidget,
    PageButtonWidget,
    RecipeButtonWidget,
    ShapeWidget,
    ViewerButtonWidget,
    create_widget,
)


class PageCanvas(QWidget):
    """Area a posizionamento assoluto che ospita i widget di una pagina.

    In modalità modifica gestisce selezione, inserimento dalla palette (drag & drop),
    dialogo proprietà, duplicazione, eliminazione e spostamento da tastiera.
    """

    changed = Signal()
    page_changed = Signal()                             # titolo, dimensioni o sfondo della pagina
    tags_changed = Signal()
    selection_changed = Signal(object)
    navigate = Signal(str)                              # pulsante pagina premuto: id della pagina
    macro_requested = Signal(str, str)                  # pulsante macro premuto: id macro, origine
    viewer_requested = Signal(str, str)                 # pulsante log / storico: scheda, tag
    recipe_requested = Signal(str, str)                 # pulsante ricetta: azione (save | load), id ricetta
    new_page_requested = Signal()

    def __init__(
        self, page: PageSpec, project: HmiProject, bus: TagBus, registry: TagRegistry, params: dict[str, Any] | None = None
    ) -> None:
        """`params`: parametri di una finestra pop-up, sostituiti nei segnaposto {nome} degli oggetti."""
        super().__init__()
        self.page = page
        self.project = project
        self.bus = bus
        self.registry = registry
        self.params = dict(params or {})
        self.edit_mode = False
        self.selected: HmiWidget | None = None
        self.setFixedSize(*project.page_size(page))
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.widgets: list[HmiWidget] = []
        self.drawing: LineDrawLayer | None = None          # linea in corso di disegno
        for spec in page.widgets:
            self._attach(self._create(spec))

    @property
    def base_dir(self) -> Path:
        """Cartella del progetto: i percorsi delle immagini sono relativi a questa."""
        return self.project.path.parent if self.project.path else Path.cwd()

    def _create(self, spec: WidgetSpec) -> HmiWidget:
        if self.params:   # pop-up: oggetti con i parametri al posto dei segnaposto
            spec = WidgetSpec.from_dict(substitute(spec.to_dict(), self.params), f"pop-up {self.page.id}")
        return create_widget(spec, self.bus, self.registry, self, base_dir=self.base_dir)

    # ---- widget ---------------------------------------------------------------
    def _attach(self, widget: HmiWidget) -> HmiWidget:
        widget.geometry_edited.connect(lambda _w: self.changed.emit())
        widget.selected.connect(self.select)
        widget.properties_requested.connect(self.edit_properties)
        widget.context_requested.connect(self._widget_menu)
        widget.set_edit_mode(self.edit_mode, self.project.canvas.grid)
        if isinstance(widget, PageButtonWidget):
            widget.navigate_requested.connect(self.navigate)
            widget.set_pages(self.page_titles(), self.page.id)
        if isinstance(widget, ShapeWidget):   # tocco: macro o pagina
            widget.run_requested.connect(self.macro_requested)
            widget.navigate_requested.connect(self.navigate)
        if isinstance(widget, ViewerButtonWidget):
            widget.viewer_requested.connect(self.viewer_requested)
        if isinstance(widget, RecipeButtonWidget):
            widget.recipe_requested.connect(self.recipe_requested)
            widget.set_recipes({r.id: r.name for r in self.project.recipes})
        if isinstance(widget, MacroButtonWidget):
            widget.run_requested.connect(self.macro_requested)
            widget.set_macros({m.id: m for m in self.project.macros})
        self.widgets.append(widget)
        return widget

    def page_titles(self) -> dict[str, str]:
        return {p.id: p.title for p in self.project.pages}

    def refresh_page_links(self) -> None:
        """Aggiorna i pulsanti pagina dopo aggiunta, rinomina o eliminazione di pagine."""
        titles = self.page_titles()
        for widget in self.widgets:
            if isinstance(widget, PageButtonWidget):
                widget.set_pages(titles, self.page.id)

    def refresh_recipes(self) -> None:
        """Aggiorna i pulsanti ricetta dopo una modifica delle ricette."""
        recipes = {r.id: r.name for r in self.project.recipes}
        for widget in self.widgets:
            if isinstance(widget, RecipeButtonWidget):
                widget.set_recipes(recipes)

    def refresh_macros(self, running: set[str] | frozenset[str] = frozenset()) -> None:
        """Aggiorna i pulsanti macro (macro modificate, avviate o terminate)."""
        macros = {m.id: m for m in self.project.macros}
        for widget in self.widgets:
            if isinstance(widget, MacroButtonWidget):
                widget.set_macros(macros)
                widget.set_running(run_key(widget.target, self.params) in running)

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
        widget = self._attach(self._create(spec))
        widget.show()
        self.select(widget)
        self.changed.emit()
        return widget

    def insert_widget(self, type_name: str, pos: QPoint | None = None) -> HmiWidget | None:
        """Inserimento dall'interfaccia: le linee si disegnano dal punto iniziale al finale
        (`pos`, se c'è, è il punto iniziale); gli altri oggetti compaiono subito."""
        if getattr(WIDGET_TYPES[type_name], "draw_by_points", False):
            self.start_drawing(type_name, pos)
            return None
        return self.add_widget(type_name, pos)

    def start_drawing(self, type_name: str, start: QPoint | None = None) -> LineDrawLayer:
        self.cancel_drawing()
        self.select(None)
        layer = LineDrawLayer(self, self.project.canvas.grid, start)
        layer.finished.connect(lambda a, b, t=type_name: self.add_drawn_widget(t, [a, b]))
        layer.cancelled.connect(self._drawing_done)
        self.drawing = layer
        return layer

    def cancel_drawing(self) -> None:
        if self.drawing is not None:
            self.drawing.cancel()
        self.drawing = None

    def _drawing_done(self) -> None:
        self.drawing = None
        self.setFocus()

    def add_drawn_widget(self, type_name: str, points: list[QPointF]) -> HmiWidget:
        """Nuovo oggetto (linea) che passa esattamente per i punti disegnati sulla pagina."""
        self._drawing_done()
        widget = self.add_widget(type_name, QPoint(int(points[0].x()), int(points[0].y())))
        widget.set_vertices(points)  # type: ignore[attr-defined]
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
        new = self._create(spec)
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
        if set(spec.tag_refs()) - set(widget.spec.tag_refs()):  # tag nuovi da iscrivere alla sorgente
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
        new = self._attach(self._create(spec))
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
            widget.spec,
            self.registry,
            self.taken_ids(),
            (self.width(), self.height()),
            self.window(),
            base_dir=self.base_dir,
            pages=self.page_titles(),
            macros={m.id: m.name for m in self.project.macros},
            recipes={r.id: r.name for r in self.project.recipes},
        )
        if dialog.exec() != PropertiesDialog.DialogCode.Accepted or dialog.result_spec is None:
            return False
        if dialog.result_spec != widget.spec:
            self._clamp(dialog.result_spec)
            self.replace_widget(widget, dialog.result_spec)
        return True

    def edit_page(self) -> bool:
        dialog = PageDialog(self.page, self.project.canvas, self.base_dir, self.window(),
                            macros={m.id: m.name for m in self.project.macros}, project=self.project)
        if dialog.exec() != PageDialog.DialogCode.Accepted:
            return False
        if dialog.apply():
            self.setFixedSize(*self.project.page_size(self.page))
            self.update()
            self.page_changed.emit()
            self.changed.emit()
        return True

    def _widget_menu(self, widget: HmiWidget, global_pos: QPoint) -> None:
        self.select(widget)
        menu = QMenu(self)
        menu.addAction("Proprietà…", lambda: self.edit_properties(widget))
        menu.addAction("Duplica", lambda: self.duplicate_widget(widget))
        menu.addSeparator()
        index, last = self.widgets.index(widget), len(self.widgets) - 1
        for text, where, enabled in (
            ("Porta in primo piano", "top", index < last),
            ("Porta avanti", "up", index < last),
            ("Porta indietro", "down", index > 0),
            ("Porta sullo sfondo", "bottom", index > 0),
        ):
            menu.addAction(text, lambda w=where: self.restack(widget, w)).setEnabled(enabled)
        if isinstance(widget, ImageWidget):
            action = menu.addAction("Usa come sfondo della pagina", lambda: self.use_as_background(widget))
            action.setEnabled(bool(widget.prop("file")))
        covered = self.widgets_at(self.mapFromGlobal(global_pos))
        others = [w for w in reversed(covered) if w is not widget]
        if others:   # oggetti nascosti sotto (o sopra) questo: selezionabili anche se coperti
            select_menu = menu.addMenu("Seleziona oggetto qui sotto")
            for other in others:
                name = other.display_name or other.type_name
                select_menu.addAction(f"{other.spec.id} ({name})", lambda o=other: self.select(o))
        menu.addSeparator()
        menu.addAction("Elimina", lambda: self.remove_widget(widget))
        menu.exec(global_pos)

    def widgets_at(self, pos: QPoint) -> list[HmiWidget]:
        """Widget che contengono il punto, dal più in basso al più in alto."""
        return [w for w in self.widgets if w.geometry().contains(pos)]

    def restack(self, widget: HmiWidget, where: str) -> bool:
        """Cambia l'ordine Z: top | bottom | up | down. L'ordine nella lista del progetto è l'ordine Z.

        up/down scavalcano il primo oggetto sovrapposto sopra/sotto (scavalcare uno che non
        si tocca non cambierebbe nulla a schermo); se nessuno si sovrappone, un posto.
        """
        index = self.widgets.index(widget)
        last = len(self.widgets) - 1
        if where == "top":
            target = last
        elif where == "bottom":
            target = 0
        elif where in ("up", "down"):
            step = 1 if where == "up" else -1
            others = range(index + 1, last + 1) if step > 0 else range(index - 1, -1, -1)
            overlapping = [i for i in others if self.widgets[i].geometry().intersects(widget.geometry())]
            target = overlapping[0] if overlapping else index + step
        else:
            raise ValueError(where)
        target = min(max(0, target), last)
        if target == index:
            return False
        self.widgets.pop(index)
        self.widgets.insert(target, widget)
        self.page.widgets.remove(widget.spec)
        self.page.widgets.insert(target, widget.spec)
        if target == last:
            widget.raise_()
        else:
            widget.stackUnder(self.widgets[target + 1])
        self.changed.emit()
        return True

    def use_as_background(self, widget: HmiWidget) -> bool:
        """Sposta l'immagine nello sfondo della pagina (sotto tutti gli oggetti, non selezionabile)."""
        file = str(widget.prop("file") or "")
        if not file:
            return False
        if self.page.background_image and self.page.background_image != file:
            answer = QMessageBox.question(
                self.window(), "Sfondo della pagina",
                f"La pagina ha già lo sfondo «{self.page.background_image}».\nSostituirlo con «{file}»?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        fit = str(widget.prop("fit", "contain"))
        self.page.background_image = file
        self.page.background_fit = fit if fit in PAGE_FITS else "cover"
        self.remove_widget(widget)
        self.update()
        self.page_changed.emit()
        return True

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
            add_menu.addAction(cls.display_name or type_name, lambda t=type_name, p=event.pos(): self.insert_widget(t, p))
        menu.addSeparator()
        menu.addAction("Proprietà pagina…", self.edit_page)
        menu.addAction("Nuova pagina…", self.new_page_requested.emit)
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
        self.insert_widget(type_name, event.position().toPoint())
        event.acceptProposedAction()

    # ---- stato ------------------------------------------------------------------
    def set_edit_mode(self, enabled: bool) -> None:
        self.edit_mode = enabled
        if not enabled:
            self.cancel_drawing()
            self.select(None)
        for widget in self.widgets:
            widget.set_edit_mode(enabled, self.project.canvas.grid)
        self.update()

    def detach(self) -> None:
        for widget in self.widgets:
            widget.detach()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self.page.background or self.project.canvas.background))
        if self.page.background_image:
            image = load_image(resolve_path(self.page.background_image, self.base_dir))
            if image.ok:
                image.draw(painter, QRectF(self.rect()), self.page.background_fit)
            elif self.edit_mode:
                painter.setPen(QColor("#f39c12"))
                painter.drawText(self.rect().adjusted(8, 0, 0, -8), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom), f"Sfondo: {image.error}")
        if self.edit_mode:
            painter.setPen(QColor(255, 255, 255, 35))
            grid = max(5, self.project.canvas.grid)
            for x in range(0, self.width(), grid):
                for y in range(0, self.height(), grid):
                    painter.drawPoint(x, y)


class PageHost(QStackedWidget):
    """Contenitore di una pagina in una scheda.

    In modifica, o con adattamento "none", la pagina sta in un'area a scorrimento a dimensione
    reale. In esercizio con "fit"/"stretch" passa in una QGraphicsView che la scala alla finestra:
    gli oggetti restano interattivi (click, inserimento valori) e i testi restano nitidi.
    """

    BACKGROUND = "#161b20"

    def __init__(self, canvas: PageCanvas) -> None:
        super().__init__()
        self.canvas = canvas
        self.scroll = QScrollArea()
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll.setStyleSheet(f"QScrollArea {{ background:{self.BACKGROUND}; border:none; }}")
        self.scroll.setWidget(canvas)
        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setBackgroundBrush(QColor(self.BACKGROUND))
        self.view.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.addWidget(self.scroll)
        self.addWidget(self.view)
        self.lock_screen = LockScreen(canvas.page.title)
        self.addWidget(self.lock_screen)
        self._proxy = None
        self.mode = "none"
        self.locked = False

    def set_locked(self, locked: bool) -> None:
        """Pagina protetta non sbloccata: al posto della pagina la richiesta di password."""
        self.locked = locked
        if locked:
            self.lock_screen.set_title(self.canvas.page.title)
            self.lock_screen.reset()
            self.setCurrentWidget(self.lock_screen)
        else:
            self.update_mode()

    @property
    def scaled(self) -> bool:
        return self._proxy is not None

    def update_mode(self) -> None:
        """Sceglie contenitore e scala in base a modalità modifica e adattamento della pagina."""
        canvas = self.canvas
        mode = "none" if canvas.edit_mode else canvas.project.page_scale(canvas.page)
        self.mode = mode
        if self.locked:
            mode = "locked"
        if mode == "locked":
            self.setCurrentWidget(self.lock_screen)
            return
        if mode == "none":
            if self._proxy is not None:
                self._proxy.setWidget(None)
                self.scene.removeItem(self._proxy)
                self._proxy = None
                self.scroll.setWidget(canvas)
                canvas.show()
            self.setCurrentWidget(self.scroll)
            return
        if self._proxy is None:
            self.scroll.takeWidget()
            self._proxy = self.scene.addWidget(canvas)
        self.setCurrentWidget(self.view)
        self.fit()

    def fit(self) -> None:
        if self._proxy is None:
            return
        width, height = self.canvas.width(), self.canvas.height()
        self.scene.setSceneRect(0, 0, width, height)
        area = self.view.viewport().size()
        if width <= 0 or height <= 0 or area.width() <= 0 or area.height() <= 0:
            return
        sx, sy = area.width() / width, area.height() / height
        if self.mode == "fit":
            sx = sy = min(sx, sy)
        self.view.resetTransform()
        self.view.scale(sx, sy)

    def scale_factors(self) -> tuple[float, float]:
        transform = self.view.transform() if self.scaled else None
        return (transform.m11(), transform.m22()) if transform is not None else (1.0, 1.0)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.fit()

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self.fit()


class PopupWindow(QWidget):
    """Finestra pop-up: una pagina a dimensione reale, chiusa con X o Esc.

    È una finestra Tool figlia della finestra principale: resta sopra l'HMI (anche quando si
    clicca sulla pagina sotto) ma non sopra le altre applicazioni, e si riduce a icona con l'HMI."""

    closed = Signal(object)

    def __init__(self, canvas: PageCanvas, parent: QWidget) -> None:
        flags = (Qt.WindowType.Tool | Qt.WindowType.CustomizeWindowHint
                 | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        super().__init__(parent, flags)
        self.canvas = canvas
        self.page = canvas.page
        self.params = canvas.params
        self.key = (canvas.page.id, params_key(canvas.params))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(substitute_text(canvas.page.title, canvas.params))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(canvas)
        self.setFixedSize(canvas.size())
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.close)
        self._closed = False

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._closed:
            self._closed = True
            self.canvas.detach()
            self.closed.emit(self)
        event.accept()


class MainWindow(QMainWindow):
    def __init__(
        self,
        bus: TagBus,
        registry: TagRegistry,
        project: HmiProject,
        *,
        source_label: str = "",
        on_project_loaded: Callable[[HmiProject], None] | None = None,
        tag_config: TagConfiguration | None = None,
        on_tags_saved: Callable[[], TagRegistry] | None = None,
        subscribe_tags: Callable[[Iterable[str]], None] | None = None,
        license_status: Callable[[], LicenseStatus] | None = None,
    ) -> None:
        """`on_project_loaded` riceve il progetto dopo un caricamento e dopo ogni modifica dei
        tag collegati (nuovo widget, tag cambiato): serve a iscrivere i tag nuovi alla sorgente.
        `tag_config` abilita l'editor di tag e connessioni; dopo il salvataggio `on_tags_saved`
        ricarica tabella e sorgente e restituisce il nuovo registro. `subscribe_tags` iscrive alla
        sorgente i tag di una finestra pop-up appena aperta. `license_status` restituisce la
        licenza in vigore (senza: nessuna restrizione, per test e strumenti)."""
        super().__init__()
        self._license = license_status or (lambda: LicenseStatus(UNRESTRICTED))
        self.bus = bus
        self.registry = registry
        self.project = project
        self.source_label = self._source_label = source_label
        self._on_project_loaded = on_project_loaded
        self.tag_config = tag_config
        self._on_tags_saved = on_tags_saved
        self._subscribe_tags = subscribe_tags
        self.popups: dict[tuple[str, str], PopupWindow] = {}
        self.unlocks = UnlockTracker()        # pagine protette sbloccate su questo pannello
        self._shown_page: str | None = None
        self.edit_mode_active = False
        self.alarms = AlarmManager(bus, registry, self)
        self._dirty = False
        self._rebuilding = False
        self.canvases: list[PageCanvas] = []
        self.macro_engine = MacroEngine(bus, registry, project, self.show_page, self,
                                        open_popup=self.open_popup, close_popup=self.close_popup,
                                        recipe_action=lambda action, recipe, name: self.run_recipe(action, recipe, name,
                                                                                                   interactive=False))
        self.macro_engine.started.connect(lambda _id, _src: self._refresh_macro_buttons())
        self.macro_engine.finished.connect(lambda _id, _ok, _err: self._refresh_macro_buttons())
        self.macro_engine.message.connect(self._show_macro_message)

        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(lambda _i: self._update_edit_actions())
        self.tabs.currentChanged.connect(lambda _i: self._on_tab_changed())
        self.tabs.tabBar().tabMoved.connect(self._on_tab_moved)
        self.setCentralWidget(self.tabs)
        self.palette_dock = QDockWidget("Oggetti", self)
        self.palette_dock.setObjectName("palette")
        self.palette_dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable | QDockWidget.DockWidgetFeature.DockWidgetFloatable)
        self.palette = WidgetPalette(bus, registry, self.add_widget)
        self.palette_dock.setWidget(self.palette)
        self.palette_dock.setStyleSheet("QDockWidget { color:#c8ced4; } QDockWidget::title { background:#262d34; padding:4px; }")
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.palette_dock)
        self.palette_dock.hide()
        self.alarm_panel = AlarmPanel(self.alarms)
        self.alarm_dock = QDockWidget("Allarmi", self)
        self.alarm_dock.setObjectName("alarms")
        self.alarm_dock.setWidget(self.alarm_panel)
        self.alarm_dock.setStyleSheet("QDockWidget { color:#c8ced4; } QDockWidget::title { background:#262d34; padding:4px; }")
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.alarm_dock)
        self.alarm_dock.hide()
        self._build_menu()
        self._build_toolbar()
        self._alarm_button = QPushButton()
        self._alarm_button.setFlat(True)
        self._alarm_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._alarm_button.clicked.connect(lambda: self.show_alarms(True))
        self.statusBar().addPermanentWidget(self._alarm_button)
        self.alarms.changed.connect(self._show_alarm_summary)
        self.alarms.event.connect(self._on_alarm_event)
        self._show_alarm_summary()
        self._license_button = QPushButton()
        self._license_button.setFlat(True)
        self._license_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._license_button.clicked.connect(self.open_license_dialog)
        self.statusBar().addPermanentWidget(self._license_button)
        self._connection_label = QLabel()
        self.statusBar().addPermanentWidget(self._connection_label)
        bus.connection_changed.connect(self._show_connection)
        bus.connection_status_changed.connect(lambda _n, _v: self._show_connection(bus.connected))
        bus.write_failed.connect(self._show_write_error)
        self._show_connection(bus.connected)
        self.setStyleSheet(
            "QMainWindow, QTabWidget::pane { background:#161b20; }"
            "QTabBar::tab { background:#262d34; color:#c8ced4; padding:6px 16px; }"
            "QTabBar::tab:selected { background:#3b4450; color:#ffffff; }"
            "QStatusBar { background:#11161a; color:#c8ced4; }"
        )
        self._build_pages()
        self.refresh_license()

    # ---- costruzione ----------------------------------------------------
    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        self.open_action = self._add_action(file_menu, "&Apri progetto…", QKeySequence.StandardKey.Open, self.open_project_dialog)
        self._add_action(file_menu, "&Ricarica", QKeySequence("F5"), self.reload_project)
        self.save_action = self._add_action(file_menu, "&Salva", QKeySequence.StandardKey.Save, self.save_project)
        self.save_as_action = self._add_action(file_menu, "Salva &con nome…", QKeySequence.StandardKey.SaveAs, self.save_project_as)
        file_menu.addSeparator()
        self._add_action(file_menu, "&Esci", QKeySequence.StandardKey.Quit, self.close)

        view_menu = self.menuBar().addMenu("&Visualizza")
        self.edit_action = self._add_action(view_menu, "&Modalità modifica", QKeySequence("Ctrl+E"), self.set_edit_mode)
        self.edit_action.setCheckable(True)
        self.alarms_action = self.alarm_dock.toggleViewAction()
        self.alarms_action.setText("&Allarmi")
        self.alarms_action.setShortcut(QKeySequence("F8"))
        view_menu.addAction(self.alarms_action)
        self._add_action(view_menu, "&Log e storico…", QKeySequence("F9"), lambda: self.open_log_viewer("log"))
        self.lock_action = self._add_action(view_menu, "&Blocca pagine protette", QKeySequence("Ctrl+L"), self.lock_pages)
        view_menu.addSeparator()
        self.fullscreen_action = self._add_action(view_menu, "Schermo &intero", QKeySequence("F11"), self.set_fullscreen)
        self.fullscreen_action.setCheckable(True)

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
        edit_menu.addSeparator()
        self.raise_top_action = self._add_action(
            edit_menu, "Porta in pri&mo piano", QKeySequence("Alt+Home"), lambda: self._restack_selected("top")
        )
        self.raise_action = self._add_action(
            edit_menu, "Porta &avanti", QKeySequence("Alt+PgUp"), lambda: self._restack_selected("up")
        )
        self.lower_action = self._add_action(
            edit_menu, "Porta i&ndietro", QKeySequence("Alt+PgDown"), lambda: self._restack_selected("down")
        )
        self.lower_bottom_action = self._add_action(
            edit_menu, "Porta sullo s&fondo", QKeySequence("Alt+End"), lambda: self._restack_selected("bottom")
        )
        self.selection_actions = (
            self.properties_action, self.duplicate_action, self.delete_action,
            self.raise_top_action, self.raise_action, self.lower_action, self.lower_bottom_action,
        )
        edit_menu.addSeparator()
        self.tags_action = self._add_action(edit_menu, "&Tag e connessioni…", QKeySequence("Ctrl+Shift+T"), self.open_tag_manager)
        self.macros_action = self._add_action(edit_menu, "&Macro…", QKeySequence("Ctrl+M"), self.open_macro_editor)
        self.recipes_action = self._add_action(edit_menu, "R&icette…", QKeySequence("Ctrl+R"), self.open_recipe_editor)
        self.cameras_action = self._add_action(edit_menu, "Te&lecamere…", QKeySequence(), self.open_camera_editor)
        edit_menu.addSeparator()
        self.remote_action = self._add_action(edit_menu, "Gestione &remota…", QKeySequence(), self.open_remote_manager)

        settings_menu = self.menuBar().addMenu("&Impostazioni")
        self.log_settings_action = self._add_action(settings_menu, "Cartella e opzioni dei &log…", QKeySequence(),
                                                    self.open_log_settings)
        self.edit_password_action = self._add_action(settings_menu, "&Password della modalità modifica…", QKeySequence(),
                                                     self.set_edit_password)

        page_menu = self.menuBar().addMenu("&Pagina")
        self.new_page_action = self._add_action(page_menu, "&Nuova pagina…", QKeySequence("Ctrl+T"), self.new_page)
        self.new_popup_action = self._add_action(page_menu, "Nuova &finestra pop-up…", QKeySequence("Ctrl+Shift+N"),
                                                 lambda: self.new_page(popup=True))
        self.page_action = self._add_action(
            page_menu, "&Proprietà pagina…", QKeySequence("Ctrl+P"), lambda: self.current_canvas and self.current_canvas.edit_page()
        )
        page_menu.addSeparator()
        self.page_left_action = self._add_action(page_menu, "Sposta a &sinistra", QKeySequence("Ctrl+Shift+PgUp"), lambda: self.move_page(-1))
        self.page_right_action = self._add_action(page_menu, "Sposta a &destra", QKeySequence("Ctrl+Shift+PgDown"), lambda: self.move_page(1))
        page_menu.addSeparator()
        self.delete_page_action = self._add_action(page_menu, "&Elimina pagina…", QKeySequence(), self.delete_page)
        self.page_actions = (
            self.new_page_action,
            self.new_popup_action,
            self.page_action,
            self.page_left_action,
            self.page_right_action,
            self.delete_page_action,
        )

        info_menu = self.menuBar().addMenu("&Info")
        self._add_action(info_menu, "&Informazioni su scada-lite…", QKeySequence("F1"), lambda: self.show_about("info"))
        self._add_action(info_menu, "&Sistema…", QKeySequence(), lambda: self.show_about("sistema"))
        info_menu.addSeparator()
        self._add_action(info_menu, "&Attivazione licenza…", QKeySequence(), self.open_license_dialog)
        self._add_action(info_menu, "&Termini di licenza…", QKeySequence(), lambda: self.show_about("licenza"))
        self._add_action(info_menu, "&EULA…", QKeySequence(), lambda: self.show_about("eula"))
        self._add_action(info_menu, "Licenze &GNU di terze parti (LGPL, GPL)…", QKeySequence(), lambda: self.show_about("lgpl"))
        self._update_edit_actions()

    def show_about(self, tab: str = "info") -> None:
        from .about import AboutDialog

        AboutDialog(self, tab).exec()

    def _build_toolbar(self) -> None:
        """Comandi di modifica a portata di click; visibile solo in modalità modifica."""
        self.edit_toolbar = QToolBar("Modifica", self)
        self.edit_toolbar.setObjectName("edit_toolbar")
        self.edit_toolbar.setMovable(False)
        self.edit_toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.edit_toolbar.setStyleSheet(
            "QToolBar { background:#262d34; border:none; spacing:4px; padding:2px; }"
            "QToolButton { color:#e6e6e6; padding:4px 10px; border-radius:3px; }"
            "QToolButton:hover { background:#3b4450; } QToolButton:disabled { color:#6c757d; }"
        )
        for action, text in (
            (self.new_page_action, "＋ Nuova pagina"),
            (self.page_action, "Proprietà pagina"),
            (self.delete_page_action, "Elimina pagina"),
            (None, ""),
            (self.properties_action, "Proprietà oggetto"),
            (self.duplicate_action, "Duplica"),
            (self.delete_action, "Elimina oggetto"),
            (None, ""),
            (self.raise_top_action, "▲▲"),
            (self.raise_action, "▲"),
            (self.lower_action, "▼"),
            (self.lower_bottom_action, "▼▼"),
            (None, ""),
            (self.tags_action, "Tag e connessioni"),
            (self.macros_action, "Macro"),
            (None, ""),
            (self.save_action, "Salva"),
        ):
            if action is None:
                self.edit_toolbar.addSeparator()
                continue
            button_action = QAction(text, self)  # testo breve per la barra, stesso comando del menu
            shortcut = action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
            button_action.setToolTip(action.text().replace("&", "") + (f" ({shortcut})" if shortcut else ""))
            button_action.triggered.connect(action.trigger)
            button_action.setEnabled(action.isEnabled())
            action.changed.connect(lambda a=action, b=button_action: b.setEnabled(a.isEnabled()))
            self.edit_toolbar.addAction(button_action)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.edit_toolbar)
        self.edit_toolbar.hide()

    def _add_action(self, menu, text: str, shortcut, slot) -> QAction:  # type: ignore[no-untyped-def]
        action = QAction(text, self)
        action.setShortcut(shortcut)
        action.triggered.connect(slot)
        menu.addAction(action)
        return action

    def _build_pages(self) -> None:
        self.close_popups()
        self._shown_page = None
        self._rebuilding = True   # svuotare e riempire le schede non conta come cambio di pagina
        for canvas in self.canvases:
            canvas.detach()
        hosts = [self.tabs.widget(i) for i in range(self.tabs.count())]
        self.tabs.clear()
        for host in hosts:
            host.deleteLater()
        self.canvases = []
        for page in self.project.pages:
            self._add_page_tab(page)
        for problem in self.project.validate(self.registry, WIDGET_TYPES):
            logger.warning("Progetto HMI: {}", problem)
        self.edit_action.setChecked(False)
        self.edit_mode_active = False
        self.palette_dock.hide()
        self.edit_toolbar.hide()
        self.macro_engine.active = True
        self._rebuilding = False
        self._update_tabs()
        self._update_edit_actions()
        self._dirty = False
        self._update_title()
        self._refresh_macro_buttons()
        self._on_tab_changed()

    def _add_page_tab(self, page: PageSpec, index: int | None = None) -> PageCanvas:
        canvas = PageCanvas(page, self.project, self.bus, self.registry)
        canvas.changed.connect(self._mark_dirty)
        canvas.tags_changed.connect(self._ensure_subscribed)
        canvas.selection_changed.connect(lambda _w: self._update_edit_actions())
        canvas.page_changed.connect(lambda c=canvas: self._on_page_changed(c))
        canvas.navigate.connect(self.show_page)
        canvas.macro_requested.connect(self.macro_engine.run)
        canvas.viewer_requested.connect(self.open_log_viewer)
        canvas.recipe_requested.connect(lambda action, recipe: self.run_recipe(action, recipe))
        canvas.new_page_requested.connect(self.new_page)
        host = PageHost(canvas)
        index = len(self.canvases) if index is None else index
        self.canvases.insert(index, canvas)
        self.tabs.insertTab(index, host, self._tab_title(page))
        host.lock_screen.unlock_requested.connect(lambda pw, c=canvas: self._unlock_from_screen(c, pw))
        host.locked = self._needs_unlock(page)
        host.update_mode()
        return canvas

    def host(self, canvas: PageCanvas) -> PageHost:
        return self.tabs.widget(self.canvases.index(canvas))  # type: ignore[return-value]

    def _update_hosts(self) -> None:
        for index in range(self.tabs.count()):
            host = self.tabs.widget(index)
            if isinstance(host, PageHost):
                host.update_mode()

    def set_fullscreen(self, enabled: bool) -> None:
        self.fullscreen_action.setChecked(enabled)
        if enabled:
            self.showFullScreen()
        else:
            self.showNormal()

    def _on_page_changed(self, canvas: PageCanvas) -> None:
        self.tabs.setTabText(self.canvases.index(canvas), self._tab_title(canvas.page))
        self._update_tabs()
        self._refresh_page_links()
        self._update_hosts()  # dimensioni o adattamento cambiati (anche il predefinito del progetto)

    def _refresh_page_links(self) -> None:
        for canvas in self.canvases:
            canvas.refresh_page_links()

    @staticmethod
    def _tab_title(page: PageSpec) -> str:
        title = f"🔒 {page.title}" if page.protected else page.title
        return f"{title}  ⧉" if page.popup else title

    def _update_tabs(self) -> None:
        """Le pagine pop-up hanno una scheda solo in modifica; in esercizio si aprono come finestre."""
        edit = self.edit_mode
        for index, canvas in enumerate(self.canvases):
            self.tabs.setTabVisible(index, edit or not canvas.page.popup)
            self.tabs.setTabToolTip(index, "Finestra pop-up: in esercizio si apre sopra le altre pagine" if canvas.page.popup else "")
        current = self.current_canvas
        if not edit and current is not None and current.page.popup:
            index = next((i for i, c in enumerate(self.canvases) if not c.page.popup), -1)
            if index >= 0:
                self.tabs.setCurrentIndex(index)

    # ---- pagine ------------------------------------------------------------
    def show_page(self, page_id: str) -> bool:
        index = next((i for i, c in enumerate(self.canvases) if c.page.id == page_id), -1)
        if index < 0:
            self.statusBar().showMessage(f"Pagina {page_id!r} inesistente", 5000)
            return False
        if self.canvases[index].page.popup and not self.edit_mode:
            return self.open_popup(page_id, {})
        self.tabs.setCurrentIndex(index)
        return True

    # ---- finestre pop-up -------------------------------------------------
    def open_popup(self, page_id: str, params: dict[str, Any] | None = None, source: str = "") -> bool:
        """Apre (o porta in primo piano, se già aperta con gli stessi parametri) una finestra pop-up."""
        page = self.project.page(page_id)
        if page is None:
            self.statusBar().showMessage(f"Finestra pop-up {page_id!r} inesistente", 5000)
            return False
        params = {str(k): v for k, v in (params or {}).items()}
        key = (page.id, params_key(params))
        popup = self.popups.get(key)
        if popup is None and not self.ask_page_password(page):
            return False
        if popup is None:
            canvas = PageCanvas(page, self.project, self.bus, self.registry, params)
            popup = PopupWindow(canvas, self)
            canvas.navigate.connect(self.show_page)
            canvas.viewer_requested.connect(self.open_log_viewer)
            canvas.recipe_requested.connect(lambda action, recipe: self.run_recipe(action, recipe))
            canvas.macro_requested.connect(lambda macro_id, src, p=popup: self.macro_engine.run(macro_id, src, p.params, p))
            popup.closed.connect(self._popup_closed)
            self.popups[key] = popup
            if self._subscribe_tags is not None:
                self._subscribe_tags(self.project.popup_tag_refs(page.id, params))
            canvas.refresh_macros(frozenset(self.macro_engine.runs))
            offset = 30 * (len(self.popups) - 1)
            center = self.geometry().center()
            popup.move(center.x() - popup.width() // 2 + offset, center.y() - popup.height() // 2 + offset)
            popup.show()
            logger.info("Pop-up {} aperta{}", page.id, f" ({params_key(params)})" if params else "")
            if page.on_open:
                self.macro_engine.run(page.on_open, f"apertura pop-up {popup.windowTitle()}", params, popup)
        popup.raise_()
        popup.activateWindow()
        return True

    def close_popup(self, popup: Any = None) -> None:
        """Chiude la pop-up indicata; None (macro non partita da una pop-up) = tutte."""
        if isinstance(popup, PopupWindow):
            popup.close()
        else:
            self.close_popups()

    def close_popups(self) -> None:
        for popup in list(self.popups.values()):
            popup.close()

    def _popup_closed(self, popup: PopupWindow) -> None:
        if popup.page.protected and not any(p is not popup and p.page.id == popup.page.id for p in self.popups.values()):
            self.unlocks.left(popup.page.id, popup.page.lock_minutes)
        if self.popups.get(popup.key) is popup:
            del self.popups[popup.key]
        page = popup.page
        if page.on_close and self.project.page(page.id) is page:
            self.macro_engine.run(page.on_close, f"chiusura pop-up {popup.windowTitle()}", popup.params)

    def new_page(self, *, ask: bool = True, title: str | None = None, popup: bool = False) -> PageCanvas | None:
        """Nuova pagina dopo quella corrente. `ask=False` salta il dialogo (test, automazioni).
        `popup`: finestra pop-up, piccola (400 × 300)."""
        if not self.edit_mode:
            return None
        limit = self.license.license.max_pages
        if limit and len(self.project.pages) >= limit:
            QMessageBox.warning(self, "Limite della licenza",
                                f"La licenza consente al massimo {limit} pagine (pop-up comprese).")
            return None
        base = "Pop-up" if popup else "Pagina"
        n = len(self.project.pages) + 1
        while any(p.title == f"{base} {n}" for p in self.project.pages):
            n += 1
        page = PageSpec(id="", title=title or f"{base} {n}", popup=popup)
        current = self.current_canvas
        if popup:
            page.width, page.height = 400, 300
        elif current is not None and not current.page.popup:  # stesse dimensioni della pagina da cui si parte
            page.width, page.height = current.page.width, current.page.height
        if ask:
            dialog = PageDialog(page, self.project.canvas, self._base_dir(), self, new=True, project=self.project)
            if dialog.exec() != PageDialog.DialogCode.Accepted:
                return None
            dialog.apply()
        page.id = self.project.new_page_id(page.title)
        index = self.tabs.currentIndex() + 1
        self.project.pages.insert(index, page)
        canvas = self._add_page_tab(page, index)
        canvas.set_edit_mode(True)
        self.tabs.setCurrentIndex(index)
        self._update_tabs()
        self._refresh_page_links()
        self._mark_dirty()
        self.statusBar().showMessage(f"{'Finestra pop-up' if page.popup else 'Pagina'} «{page.title}» creata (id {page.id})", 5000)
        return canvas

    def delete_page(self, *, confirm: bool = True) -> bool:
        canvas = self.current_canvas
        if canvas is None or not self.edit_mode:
            return False
        if len(self.canvases) == 1:
            QMessageBox.information(self, "Elimina pagina", "Il progetto deve contenere almeno una pagina.")
            return False
        if confirm:
            links = [w.id for w in self.project.page_links(canvas.page.id)]
            text = f"Eliminare la pagina «{canvas.page.title}» con i suoi {len(canvas.page.widgets)} oggetti?"
            if links:
                text += f"\n\nI pulsanti {', '.join(links)} punteranno a una pagina inesistente."
            answer = QMessageBox.question(self, "Elimina pagina", text)
            if answer != QMessageBox.StandardButton.Yes:
                return False
        index = self.canvases.index(canvas)
        canvas.detach()
        self.canvases.pop(index)
        self.project.pages.remove(canvas.page)
        host = self.tabs.widget(index)
        self.tabs.removeTab(index)
        host.deleteLater()
        self._refresh_page_links()
        self._mark_dirty()
        self._update_edit_actions()
        return True

    def move_page(self, delta: int) -> None:
        index = self.tabs.currentIndex()
        if self.edit_mode and 0 <= index + delta < len(self.canvases):
            self.tabs.tabBar().moveTab(index, index + delta)  # _on_tab_moved riallinea progetto e canvas

    def _on_tab_moved(self, src: int, dst: int) -> None:
        self.canvases.insert(dst, self.canvases.pop(src))
        self.project.pages.insert(dst, self.project.pages.pop(src))
        self._mark_dirty()
        self._update_edit_actions()

    def _base_dir(self) -> Path:
        return self.project.path.parent if self.project.path else Path.cwd()

    # ---- progetto --------------------------------------------------------
    def load_project(self, path: str | Path) -> bool:
        try:
            project = HmiProject.load(path)
        except ConfigError as exc:
            QMessageBox.critical(self, "Progetto non valido", str(exc))
            return False
        self.project = project
        self.macro_engine.set_project(project)
        if self._on_project_loaded is not None:
            self._on_project_loaded(project)
        self._build_pages()
        self.statusBar().showMessage(f"Caricato {project.path}", 5000)
        return True

    def open_project_dialog(self) -> None:
        if not self.license.editor or not self._check_edit_password() or not self._confirm_discard():
            return
        start = str(self.project.path.parent) if self.project.path else ""
        path, _ = QFileDialog.getOpenFileName(self, "Apri progetto HMI", start, "Progetto HMI (*.json *.yaml *.yml)")
        if path:
            self.load_project(path)

    def reload_project(self) -> None:
        if self.project.path and self._confirm_discard():
            self.load_project(self.project.path)

    def save_project(self) -> bool:
        if not self.license.editor:
            return False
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
        if enabled and not self.license.editor:
            self.edit_action.setChecked(False)
            self.statusBar().showMessage("Modifica non disponibile: licenza Runtime (solo esecuzione)", 6000)
            return
        if enabled and not self.edit_mode_active and not self._check_edit_password():
            self.edit_action.setChecked(False)
            return
        if not enabled and self.edit_mode_active and self.project.edit_password:
            self.unlocks.left("__modifica__", DEFAULT_LOCK_MINUTES)
        self.edit_mode_active = enabled
        self.macro_engine.active = not enabled   # in modifica eventi e macro di pagina non partono
        if enabled:
            self.close_popups()
        for canvas in self.canvases:
            canvas.set_edit_mode(enabled)
        self._update_hosts()
        self.edit_action.setChecked(enabled)
        self._update_tabs()
        self.palette_dock.setVisible(enabled)
        self.edit_toolbar.setVisible(enabled)
        self.tabs.setMovable(enabled)  # in modifica le schede si riordinano trascinandole
        for canvas in self.canvases:   # in modifica tutte le pagine sono visibili; in esercizio si ribloccano
            host = self.host(canvas)
            locked = self._needs_unlock(canvas.page) and canvas is self.current_canvas
            if host.locked != locked:
                host.set_locked(locked)
        if not enabled:
            self._on_tab_changed()
        self._update_edit_actions()
        self.statusBar().showMessage(
            "Modalità modifica: trascina gli oggetti dalla palette; doppio click o tasto destro su un oggetto"
            " per le proprietà; frecce per spostare; Ctrl+T nuova pagina; Ctrl+S salva"
            if enabled
            else "Modalità operatore",
            0 if enabled else 3000,
        )

    @property
    def edit_mode(self) -> bool:
        return self.edit_action.isChecked()

    @property
    def admin_mode(self) -> bool:
        """Impostazioni d'impianto (utenti remoti, log): in modifica, o sempre nella Runtime che
        non ha la modalità modifica."""
        return self.edit_mode or not self.license.editor

    @property
    def current_canvas(self) -> PageCanvas | None:
        index = self.tabs.currentIndex()
        return self.canvases[index] if 0 <= index < len(self.canvases) else None

    def add_widget(self, type_name: str) -> HmiWidget | None:
        """Aggiunge un widget alla pagina corrente (doppio click nella palette)."""
        canvas = self.current_canvas
        if canvas is None or not self.edit_mode:
            return None
        widget = canvas.insert_widget(type_name)
        host = self.tabs.currentWidget()
        if widget is not None and isinstance(host, PageHost):
            host.scroll.ensureWidgetVisible(widget)
        return widget

    def _on_selected(self, action: Callable[[PageCanvas], object]) -> None:
        canvas = self.current_canvas
        if self.edit_mode and canvas is not None and canvas.selected is not None:
            action(canvas)

    def _restack_selected(self, where: str) -> None:
        self._on_selected(lambda c: c.restack(c.selected, where))

    def _update_edit_actions(self) -> None:
        canvas = self.current_canvas
        has_selection = self.edit_mode and canvas is not None and canvas.selected is not None
        for action in getattr(self, "selection_actions", ()):
            action.setEnabled(has_selection)
        if hasattr(self, "tags_action"):
            self.tags_action.setEnabled(self.edit_mode and self.tag_config is not None)
        if hasattr(self, "macros_action"):
            self.macros_action.setEnabled(self.edit_mode)
        if hasattr(self, "recipes_action"):
            self.recipes_action.setEnabled(self.edit_mode)
        if hasattr(self, "cameras_action"):
            self.cameras_action.setEnabled(self.edit_mode and self.tag_config is not None)
        if hasattr(self, "remote_action"):
            self.remote_action.setEnabled(self.admin_mode and self.tag_config is not None)
        if hasattr(self, "log_settings_action"):
            self.log_settings_action.setEnabled(self.admin_mode and self.tag_config is not None)
        if hasattr(self, "edit_password_action"):
            self.edit_password_action.setEnabled(self.edit_mode)
        if hasattr(self, "page_actions"):
            index = self.tabs.currentIndex()
            for action in self.page_actions:
                action.setEnabled(self.edit_mode and (canvas is not None or action in (self.new_page_action, self.new_popup_action)))
            self.delete_page_action.setEnabled(self.edit_mode and len(self.canvases) > 1)
            self.page_left_action.setEnabled(self.edit_mode and index > 0)
            self.page_right_action.setEnabled(self.edit_mode and 0 <= index < len(self.canvases) - 1)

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
        demo = " [DEMO]" if self.license.license.is_demo else ""
        self.setWindowTitle(f"{self.project.name}{mark} — scada-lite HMI{demo}")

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
            self.close_popups()
            self.macro_engine.stop_all()   # un impulso in corso viene chiuso (FALSE)
            event.accept()
        else:
            event.ignore()

    # ---- macro ----------------------------------------------------------------
    def _on_tab_changed(self) -> None:
        if self._rebuilding:
            return
        canvas = self.current_canvas
        page_id = canvas.page.id if canvas else None
        if self._shown_page and self._shown_page != page_id:
            self._page_left(self._shown_page)
        self._shown_page = page_id
        if canvas is not None and self._needs_unlock(canvas.page):
            self.host(canvas).set_locked(True)
            self.macro_engine.page_shown(None)   # macro d'apertura solo dopo lo sblocco
            return
        if canvas is not None and self.host(canvas).locked:
            self.host(canvas).set_locked(False)
        self.macro_engine.page_shown(page_id)

    # ---- pagine protette ---------------------------------------------------------
    def _needs_unlock(self, page: PageSpec) -> bool:
        return page.protected and not self.edit_mode and not self.unlocks.is_unlocked(page.id)

    def _page_left(self, page_id: str) -> None:
        page = self.project.page(page_id)
        if page is None or not page.protected:
            return
        self.unlocks.left(page_id, page.lock_minutes)
        canvas = next((c for c in self.canvases if c.page.id == page_id), None)
        if canvas is not None and self._needs_unlock(page):
            self.host(canvas).set_locked(True)   # già coperta se ci si torna

    def try_unlock(self, page: PageSpec, password: str) -> str:
        """Verifica la password di una pagina: "" se sbloccata, altrimenti il messaggio."""
        message = self.unlocks.attempt(page.id, password, page.password)
        if message:
            logger.warning("Pagina protetta {}: sblocco non riuscito ({})", page.id, message)
        else:
            logger.info("Pagina protetta {} sbloccata", page.id)
        return message

    def _unlock_from_screen(self, canvas: PageCanvas, password: str) -> None:
        message = self.try_unlock(canvas.page, password)
        host = self.host(canvas)
        if message:
            host.lock_screen.show_error(message)
            return
        host.set_locked(False)
        if canvas is self.current_canvas:
            self.macro_engine.page_shown(canvas.page.id)

    def lock_pages(self) -> None:
        """Blocca subito tutte le pagine protette (fine turno, pannello lasciato incustodito)."""
        self.unlocks.lock_all()
        for popup in list(self.popups.values()):
            if popup.page.protected:
                popup.close()
        if not self.edit_mode:
            for canvas in self.canvases:
                if canvas.page.protected:
                    self.host(canvas).set_locked(True)
            current = self.current_canvas
            if current is not None and current.page.protected:
                self.macro_engine.page_shown(None)
        logger.info("Pagine protette bloccate")
        self.statusBar().showMessage("Pagine protette bloccate", 4000)

    def ask_page_password(self, page: PageSpec) -> bool:
        """Finestra di sblocco (pop-up protette): True se la password è giusta."""
        if not self._needs_unlock(page):
            return True
        dialog = PasswordDialog(page.title, lambda pw: self.try_unlock(page, pw), self)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def _check_edit_password(self) -> bool:
        stored = self.project.edit_password
        if not stored or self.unlocks.is_unlocked("__modifica__"):
            return True

        def check(password: str) -> str:
            message = self.unlocks.attempt("__modifica__", password, stored)
            if message:
                logger.warning("Modalità modifica: password non accettata ({})", message)
            return message

        dialog = PasswordDialog("Modalità modifica", check, self, hint="Inserire la password di modifica del progetto")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        logger.info("Modalità modifica sbloccata")
        return True

    def set_edit_password(self) -> bool:
        """Imposta, cambia o toglie la password della modalità modifica (si salva con il progetto)."""
        if not self.edit_mode:
            return False
        first, ok = QInputDialog.getText(
            self, "Password della modalità modifica",
            "Nuova password per entrare in modifica e aprire altri progetti\n"
            f"(almeno {MIN_LENGTH} caratteri; vuota = nessuna password):", QLineEdit.EchoMode.Password)
        if not ok:
            return False
        if first:
            second, ok = QInputDialog.getText(self, "Password della modalità modifica", "Ripeti la password:",
                                              QLineEdit.EchoMode.Password)
            if not ok:
                return False
            if second != first or len(first) < MIN_LENGTH:
                QMessageBox.warning(self, "Password", "Le password non coincidono" if second != first
                                    else f"La password deve avere almeno {MIN_LENGTH} caratteri")
                return False
        self.project.edit_password = hash_password(first) if first else None
        self._mark_dirty()
        self.statusBar().showMessage(("Password di modifica impostata" if first else "Password di modifica tolta")
                                     + ": salvare il progetto", 8000)
        return True

    def _refresh_macro_buttons(self) -> None:
        running = set(self.macro_engine.runs)
        for canvas in self.canvases + [p.canvas for p in self.popups.values()]:
            canvas.refresh_macros(running)

    def _show_macro_message(self, text: str, error: bool) -> None:
        self.statusBar().showMessage(text, 10000 if error else 5000)

    def open_macro_editor(self) -> bool:
        """Editor delle macro; le modifiche valgono subito e si salvano con il progetto."""
        if not self.edit_mode:
            return False
        from .macro_editor import MacroEditorDialog

        dialog = MacroEditorDialog(self.project, self.registry, self, run_macro=lambda m: self.macro_engine.run_spec(m, "editor"))
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.result_macros is None:
            return False
        before = [m.to_dict() for m in self.project.macros]
        self.project.macros = dialog.result_macros
        if [m.to_dict() for m in self.project.macros] != before:
            self.macro_engine.refresh_triggers()
            self._refresh_macro_buttons()
            self._mark_dirty()
            self._ensure_subscribed()   # tag nuovi usati dalle macro
        return True

    # ---- ricette ---------------------------------------------------------------
    @property
    def recipe_store(self) -> RecipeStore:
        """File delle ricette: cartella `ricette` accanto al progetto."""
        return RecipeStore.for_project(self.project.path)

    def open_recipe_editor(self) -> bool:
        """Ricette del progetto (nome e tag); le modifiche valgono subito e si salvano con il progetto."""
        if not self.edit_mode:
            return False
        dialog = RecipeEditorDialog(self.project, self.registry, self.recipe_store, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.result_recipes is None:
            return False
        before = [r.to_dict() for r in self.project.recipes]
        self.project.recipes = dialog.result_recipes
        if [r.to_dict() for r in self.project.recipes] != before:
            for canvas in self.canvases + [p.canvas for p in self.popups.values()]:
                canvas.refresh_recipes()
            self._mark_dirty()
            self._ensure_subscribed()   # i tag delle ricette devono avere un valore da salvare
        return True

    def open_camera_editor(self) -> bool:
        """Telecamere di cameras.yaml: salvate subito (non fanno parte del progetto HMI)."""
        from .camera_editor import CameraEditorDialog

        config = self.config
        if config is None or not self.edit_mode:
            return False
        try:
            cameras = load_cameras(config, raw=True)
        except ConfigError as exc:
            QMessageBox.critical(self, "Telecamere", f"{exc}\n\nCorreggere il file a mano prima di modificarlo da qui.")
            return False
        dialog = CameraEditorDialog(cameras_path(config), cameras, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        try:
            specs = load_cameras(config)
        except ConfigError as exc:   # es. ${VARIABILE} non definita
            QMessageBox.warning(self, "Telecamere", f"Telecamere salvate, ma non utilizzabili: {exc}")
            specs = []
        hub = current_hub()
        if hub is None:
            set_hub(CameraHub(specs))
        else:
            hub.reload(specs)
        self.refresh_cameras()
        return True

    def refresh_cameras(self) -> None:
        for canvas in self.canvases + [p.canvas for p in self.popups.values()]:
            for widget in canvas.widgets:
                if isinstance(widget, CameraWidget):
                    widget.refresh_camera()

    def run_recipe(self, action: str, recipe_id: str, name: str = "", *, interactive: bool = True) -> str | None:
        """Salva ("save") o carica ("load") una ricetta. Senza `name` lo chiede all'operatore.

        Restituisce "" se riuscita, il messaggio d'errore, oppure None se l'operatore ha annullato.
        `interactive`: errori e avvisi in una finestra (pulsante) invece che solo nella barra di
        stato (macro, che segnala da sé gli errori)."""
        if not self.license.allows("ricette"):
            return self._recipe_error("ricette non incluse nella licenza", interactive)
        recipe = self.project.recipe(recipe_id)
        if recipe is None:
            return self._recipe_error(f"ricetta {recipe_id!r} inesistente", interactive)
        store = self.recipe_store
        if action == "save":
            values, missing = collect_values(recipe, self.bus.last_value)
            if not name:
                dialog = SaveRecipeDialog(recipe, store, values, missing, self.registry, self)
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return None
                name = dialog.chosen_name
            if not values:
                return self._recipe_error(f"ricetta «{recipe.name}»: nessun tag ha un valore valido da salvare", interactive)
            try:
                data = store.save(recipe, name, values)
            except RecipeError as exc:
                return self._recipe_error(str(exc), interactive)
            logger.info("Ricetta {} salvata come «{}» ({} valori){}", recipe.id, data.name, len(values),
                        f", senza valore: {', '.join(missing)}" if missing else "")
            text = f"Ricetta «{data.name}» salvata ({len(values)} valori)"
            if missing:
                text += f" — senza valore valido: {', '.join(missing)}"
            self.statusBar().showMessage(text, 8000)
            return ""
        if action != "load":
            return self._recipe_error(f"azione {action!r} sconosciuta", interactive)
        if not name:
            loader = LoadRecipeDialog(recipe, store, self.registry, self.bus.last_value, self)
            if loader.exec() != QDialog.DialogCode.Accepted or loader.chosen is None:
                return None
            data = loader.chosen
        else:
            try:
                data = store.load(recipe, name)
            except RecipeError as exc:
                return self._recipe_error(str(exc), interactive)
        writes, problems = prepare_writes(recipe, data, self.registry)
        if not writes:
            return self._recipe_error(f"ricetta «{data.name}»: nessun valore da scrivere\n" + "\n".join(problems), interactive)
        for tag, value in writes:
            self.bus.write(tag, value)
        logger.info("Ricetta {} «{}» caricata: {} valori scritti{}", recipe.id, data.name, len(writes),
                    f"; problemi: {'; '.join(problems)}" if problems else "")
        self.statusBar().showMessage(f"Ricetta «{data.name}» caricata: {len(writes)} valori scritti"
                                     + (f", {len(problems)} non scritti" if problems else ""), 8000)
        if problems and interactive:
            QMessageBox.warning(self, "Carica ricetta",
                                f"Ricetta «{data.name}»: {len(writes)} valori scritti.\n\nNon scritti:\n• " + "\n• ".join(problems))
        return ""

    def _recipe_error(self, message: str, interactive: bool) -> str:
        logger.warning("Ricetta: {}", message)
        if interactive:
            QMessageBox.critical(self, "Ricetta", message)
        return message

    # ---- accesso remoto ------------------------------------------------------
    def open_remote_manager(self) -> bool:
        """Utenti remoti, avvio/arresto del servizio di accesso remoto e registro delle attività."""
        if self.tag_config is None or not self.admin_mode:
            return False
        try:
            from web_remote.gui import RemoteManagerDialog

            dialog = RemoteManagerDialog(self.tag_config.config, self)
        except Exception as exc:  # noqa: BLE001 - configurazione o librerie mancanti
            QMessageBox.critical(self, "Gestione remota", f"Gestione remota non disponibile: {exc}")
            return False
        dialog.exec()
        return True

    # ---- log e storico --------------------------------------------------------
    @property
    def config(self) -> ConfigFile | None:
        return self.tag_config.config if self.tag_config is not None else None

    def open_log_viewer(self, view: str = "log", tag: str = "") -> LogViewerDialog:
        """Finestra «Log e storico» (non modale, una sola): dal menu o da un pulsante sulle pagine."""
        dialog = getattr(self, "_log_viewer", None)
        if dialog is None:
            dialog = LogViewerDialog(self.config, self.bus.history, self.registry, self)
            self._log_viewer = dialog
        dialog.history_tab.registry = self.registry   # dopo una modifica della tabella tag
        dialog.show_view(view, tag)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def open_log_settings(self) -> bool:
        """Cartella, livello, rotazione e conservazione dei log (plant.yaml). Solo in modalità modifica."""
        config = self.config
        if config is None or not self.admin_mode:
            return False
        dialog = LogSettingsDialog(config, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        setup_logging(config.section("logging"), base_dir=config.base_dir, component="hmi")
        logger.info("Cartella dei log: {}", log_dir(config))
        viewer = getattr(self, "_log_viewer", None)
        if viewer is not None:   # la prossima apertura mostra la nuova cartella
            viewer.close()
            viewer.deleteLater()
            self._log_viewer = None
        QMessageBox.information(
            self, "Impostazioni dei log",
            f"Log salvati in {log_dir(config)}.\n\nL'HMI li scrive già lì. Daemon, logger e accesso remoto "
            "useranno la nuova cartella dal prossimo avvio (scada restart).",
        )
        return True

    # ---- tag e connessioni --------------------------------------------------
    def open_tag_manager(self) -> bool:
        """Editor dei tag; dopo il salvataggio ricarica registro, sorgente e pagine."""
        if self.tag_config is None or not self.edit_mode:
            return False
        from .tag_manager import TagManagerDialog

        dialog = TagManagerDialog(self.tag_config, self, used_by=self.project.widgets_using)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        self.apply_tag_changes(dialog.renames)
        return True

    def apply_tag_changes(self, renames: dict[str, str] | None = None) -> None:
        if renames and self.project.rename_tags(renames):
            self._mark_dirty()
            self.statusBar().showMessage(
                f"Tag rinominati aggiornati nelle pagine ({', '.join(f'{a} → {b}' for a, b in renames.items())}): salva il progetto", 8000
            )
        if self._on_tags_saved is None:
            return
        try:
            registry = self._on_tags_saved()
        except ConfigError as exc:
            QMessageBox.critical(self, "Tag salvati ma non applicati", f"La nuova configurazione non è utilizzabile:\n{exc}")
            return
        self.set_registry(registry)
        limits = self.refresh_license()
        if limits:
            QMessageBox.warning(self, "Limiti della licenza superati",
                                "Comunicazione con i PLC disattivata (valori simulati):\n• " + "\n• ".join(limits))

    def set_registry(self, registry: TagRegistry) -> None:
        """Nuova tabella tag: si ricreano le pagine mantenendo pagina corrente, modalità e modifiche."""
        self.registry = registry
        self.alarms.set_registry(registry)
        self.macro_engine.set_registry(registry)
        index, edit, dirty = self.tabs.currentIndex(), self.edit_mode, self._dirty
        self._build_pages()
        self.tabs.setCurrentIndex(index)
        if edit:
            self.set_edit_mode(True)
        self._dirty = dirty
        self._update_title()
        self._ensure_subscribed()

    # ---- licenza ---------------------------------------------------------------
    @property
    def license(self) -> LicenseStatus:
        return self._license()

    def refresh_license(self) -> list[str]:
        """Aggiorna indicatore, titolo e comandi dopo un cambio di licenza; restituisce i limiti superati."""
        status = self.license
        lic = status.license
        if lic.is_demo:
            text, color = "DEMO", "#f39c12"
        elif status.limit_problems:
            text, color = "LIMITI LICENZA SUPERATI", "#e74c3c"
        elif not lic.editor:
            text, color = "Runtime", "#8a949e"
        else:
            text, color = "", "#8a949e"
        self._license_button.setText(text)
        self._license_button.setVisible(bool(text))
        self._license_button.setToolTip(status.summary())
        self._license_button.setStyleSheet(f"QPushButton {{ color:{color}; font-weight:bold; border:none; padding:0 8px; }}")
        self.edit_action.setEnabled(lic.editor)
        for action in (self.open_action, self.save_action, self.save_as_action):
            action.setEnabled(lic.editor)
        if self.edit_mode and not lic.editor:
            self.set_edit_mode(False)
        self._update_edit_actions()
        self._update_title()
        self.source_label = self._source_label if status.plc_allowed else "SIMULAZIONE"
        self._show_connection(self.bus.connected)
        return list(status.limit_problems)

    def open_license_dialog(self) -> bool:
        from .license_dialog import LicenseDialog

        def installed() -> LicenseStatus:
            self.apply_tag_changes()   # ricarica tabella e sorgente: la licenza nuova vale subito
            self.refresh_license()
            return self.license

        dialog = LicenseDialog(self.license, self.config, self, tags=len(self.registry), pages=len(self.project.pages),
                               on_installed=installed if self._on_tags_saved is not None else None)
        dialog.exec()
        return dialog.installed

    # ---- allarmi --------------------------------------------------------------
    def show_alarms(self, visible: bool = True) -> None:
        self.alarm_dock.setVisible(visible)
        if visible:
            self.alarm_dock.raise_()

    def _on_alarm_event(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.event == "raise":
            self.show_alarms(True)

    def _show_alarm_summary(self) -> None:
        active, unacked = self.alarms.active_count, self.alarms.unacked_count
        if not active and not unacked:
            self._alarm_button.setText("nessun allarme")
            self._alarm_button.setStyleSheet("QPushButton { color:#8a949e; border:none; padding:0 8px; }")
            return
        text = f"⚠ {active} allarmi attivi" + (f" · {unacked} da riconoscere" if unacked else "")
        color = "#e74c3c" if unacked else "#f39c12"
        self._alarm_button.setText(text)
        self._alarm_button.setStyleSheet(f"QPushButton {{ color:{color}; font-weight:bold; border:none; padding:0 8px; }}")

    # ---- stato ------------------------------------------------------------
    def _show_connection(self, connected: bool) -> None:
        states = self.bus.connection_states
        if len(states) > 1 or (states and self.source_label.upper() in ("", "OPCUA")):
            dots = [
                f"<span style='color:{'#2ecc40' if ok else '#e74c3c'}'>●</span> {name}" for name, ok in states.items()
            ]
            self._connection_label.setText("&nbsp;&nbsp;".join(dots))
            self._connection_label.setToolTip("\n".join(f"{n}: {'connesso' if ok else 'non connesso'}" for n, ok in states.items()))
            return
        color, text = ("#2ecc40", "connesso") if connected else ("#e74c3c", "non connesso")
        self._connection_label.setText(f"<span style='color:{color}'>●</span> {self.source_label} {text}")

    def _show_write_error(self, name: str, message: str) -> None:
        self.statusBar().showMessage(f"Scrittura {name} fallita: {message}", 8000)
