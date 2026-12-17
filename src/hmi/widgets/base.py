"""Classe base dei widget HMI e registro dei tipi.

Per aggiungere un widget: sottoclasse di `HmiWidget` con `type_name` univoco, decorata con
`@register_widget`, implementando `build()` (costruzione) e `on_value()` (aggiornamento).
Binding al tag, indicazione di qualità, visibilità condizionata (hide_tag / disable_tag) e
spostamento/ridimensionamento in modalità modifica sono gestiti qui.

Visibilità condizionata, solo in esercizio (in modifica l'oggetto resta sempre visibile):
- hide_tag: se il tag vale `hide_when` l'oggetto sparisce; se il valore non è noto o la qualità
  non è buona resta visibile, così l'operatore lo vede;
- disable_tag: se vale `disable_when` l'oggetto è velato e non accetta click; se il valore non è
  noto resta disattivato, per non dare comandi senza sapere se sono permessi.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, TypeVar

from PySide6.QtCore import QLocale, QPoint, QPointF, QRect, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QContextMenuEvent, QMouseEvent, QPainter, QPaintEvent, QPen, QResizeEvent
from PySide6.QtWidgets import QLabel, QWidget

from scada_core.models import DataType, TagDefinition, TagValue, parse_bool
from scada_core.registry import TagRegistry

from ..project import WidgetSpec
from ..tag_bus import TagBus

TEXT_COLOR = "#e6e6e6"
MUTED_COLOR = "#8a949e"
STALE_COLOR = "#6c757d"
ERROR_COLOR = "#e74c3c"

WIDGET_TYPES: dict[str, type["HmiWidget"]] = {}


def rgba(color: str, alpha: float | None = None) -> str:
    """Colore per i fogli di stile Qt; `alpha` (0..1) sostituisce la trasparenza del colore."""
    c = QColor(color)
    if not c.isValid():
        c = QColor("#3b4450")
    if alpha is None and c.alpha() == 255:
        return c.name()
    a = c.alphaF() if alpha is None else alpha
    return f"rgba({c.red()},{c.green()},{c.blue()},{max(0, min(255, round(a * 255)))})"


def button_style(background: str | None, *, transparent: bool = False, font_size: Any = None) -> str:
    """Foglio di stile dei pulsanti. `transparent`: solo area di click, senza fondo né bordo;
    `background` (es. il colore «attivo») diventa una velatura, None = del tutto invisibile."""
    font = f" font-size:{int(font_size)}pt;" if font_size else ""
    if transparent:
        fill = rgba(background, 0.35) if background else "transparent"
        return (
            f"QPushButton {{ background:{fill}; color:#ffffff; border:none; border-radius:4px; font-weight:bold;{font} }}"
            "QPushButton:hover { border:1px solid rgba(255,255,255,70); }"
            "QPushButton:pressed { background:rgba(255,255,255,60); }"
            "QPushButton:disabled { background:transparent; color:rgba(255,255,255,90); }"
        )
    return (
        f"QPushButton {{ background:{rgba(background or '#3b4450')}; color:#ffffff; border:1px solid #56606b;"
        f" border-radius:4px; font-weight:bold;{font} }}"
        "QPushButton:hover { border-color:#8a949e; }"
        "QPushButton:pressed { background:#1b4f72; }"
        "QPushButton:disabled { background:#2b3138; color:#6c757d; }"
    )


@dataclass(frozen=True)
class PropDef:
    """Descrizione di una proprietà di `props`, usata dall'editor per costruire il modulo.

    kind: str | text (più righe) | int | float | bool | color | choice | font | file (immagine)
          | series (elenco di tag con colore) | literal (valore JSON/YAML: true, 12, "testo")
          | page (id di una pagina del progetto) | macro (id di una macro) | recipe (id di una ricetta)
    default: valore applicato dal widget quando la chiave manca; None = calcolato (es. dal tag).
    """

    key: str
    label: str
    kind: str = "str"
    default: Any = None
    choices: tuple[str, ...] = ()
    help: str = ""


TRANSPARENT_PROP = PropDef(
    "transparent", "Trasparente (solo area di click)", "bool", False,
    help="niente fondo né bordo, per cliccare su un'immagine o un disegno sotto; il testo si vede solo se scritto nell'etichetta",
)


def transparent_caption(widget: "HmiWidget", text: str) -> str:
    """Testo del pulsante: trasparente, solo l'etichetta scritta (niente testo automatico)."""
    return (widget.spec.label or "") if widget.prop("transparent", False) else text


W = TypeVar("W", bound="type[HmiWidget]")


def register_widget(cls: W) -> W:
    if not cls.type_name:
        raise ValueError(f"{cls.__name__}: type_name mancante")
    WIDGET_TYPES[cls.type_name] = cls
    return cls


def create_widget(
    spec: WidgetSpec,
    bus: TagBus,
    registry: TagRegistry,
    parent: QWidget | None = None,
    *,
    base_dir: Path | None = None,
) -> "HmiWidget":
    """`base_dir`: cartella del progetto, per risolvere i percorsi relativi (immagini)."""
    cls = WIDGET_TYPES.get(spec.type, UnknownWidget)
    tag = registry.get(spec.tag) if spec.tag and spec.tag in registry else None
    return cls(spec, bus, tag, parent, registry=registry, base_dir=base_dir)


def format_number(value: Any, decimals: int) -> str:
    if isinstance(value, bool):
        value = int(value)
    if not isinstance(value, (int, float)):
        return "—" if value is None else str(value)
    return QLocale().toString(float(value), "f", max(0, decimals))  # separatore decimale della lingua di sistema


class HmiWidget(QWidget):
    type_name: ClassVar[str] = ""
    # Metadati per palette e dialogo proprietà dell'editor.
    display_name: ClassVar[str] = ""
    default_size: ClassVar[tuple[int, int]] = (160, 50)
    default_props: ClassVar[dict[str, Any]] = {}       # props di un widget appena creato dalla palette
    props_schema: ClassVar[tuple[PropDef, ...]] = ()
    tag_kind: ClassVar[str] = "any"                     # any | bool | numeric | string | none (nessun tag)
    needs_writable: ClassVar[bool] = False
    uses_label: ClassVar[bool] = True                   # False: il campo Etichetta non serve
    label_caption: ClassVar[str] = ""                   # nome del campo Etichetta nell'editor ("" = automatico)
    label_placeholder: ClassVar[str] = ""
    passive: ClassVar[bool] = False                     # True: in esercizio i click passano agli oggetti sotto

    geometry_edited = Signal(object)
    selected = Signal(object)                           # click in modalità modifica
    properties_requested = Signal(object)               # doppio click in modalità modifica
    context_requested = Signal(object, QPoint)          # tasto destro in modalità modifica (pos. globale)

    def __init__(
        self,
        spec: WidgetSpec,
        bus: TagBus,
        tag: TagDefinition | None,
        parent: QWidget | None = None,
        *,
        registry: TagRegistry | None = None,
        base_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.spec = spec
        self.bus = bus
        self.tag = tag
        self.registry = registry
        self.base_dir = base_dir or Path.cwd()
        self.value: TagValue | None = None
        self.edit_mode = False
        self.is_selected = False
        self.setObjectName(spec.id)
        self.setGeometry(spec.x, spec.y, spec.width, spec.height)
        self.build()

        self._badge = QLabel("!", self)
        self._badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._badge.setStyleSheet(
            "background:#f39c12; color:#1e1e1e; border-radius:7px; font-weight:bold; font-size:10px;"
        )
        self._badge.resize(14, 14)
        self._veil = _DisabledVeil(self)
        self._veil.hide()
        self._overlay = _EditOverlay(self)
        self._overlay.hide()
        self.hidden_by_tag = False
        self.disabled_by_tag = False
        self._hidden_applied = False
        self._conditions: dict[str, TagValue | None] = {}

        if self.passive:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if spec.tag and tag is not None:
            bus.subscribe(spec.tag, self._on_tag_value)
        for name in spec.condition_tags():
            if name not in self._conditions:
                self._conditions[name] = None
                bus.subscribe(name, self._on_condition_value)
        self._apply_conditions()
        self._refresh_quality()

    # ---- da implementare nelle sottoclassi --------------------------------
    def build(self) -> None:
        """Crea i figli del widget."""

    def on_value(self, value: TagValue) -> None:
        """Aggiorna la visualizzazione con un nuovo valore."""

    def config_problem(self) -> str:
        """Problema di configurazione da segnalare con il badge (es. file mancante); "" se nessuno."""
        return ""

    # ---- utilità per le sottoclassi ---------------------------------------
    def prop(self, key: str, default: Any = None) -> Any:
        return self.spec.props.get(key, default)

    @property
    def caption(self) -> str:
        return self.spec.label or (self.spec.tag or "")

    @property
    def unit(self) -> str:
        """Unità: da `props.unit`, altrimenti dalla colonna `unit` della tabella tag."""
        unit = self.prop("unit")
        if unit is None and self.tag is not None:
            unit = self.tag.extra.get("unit", "")
        return str(unit or "")

    @property
    def is_stale(self) -> bool:
        return self.value is None or not self.value.is_good

    @property
    def can_write(self) -> bool:
        return self.tag is not None and self.tag.writable and not self.edit_mode

    def dialog_parent(self) -> QWidget:
        """Genitore per i dialoghi: la finestra principale. Se la pagina è scalata (dentro una
        QGraphicsView) un dialogo figlio del widget finirebbe dentro la scena, scalato e tagliato."""
        proxy = self.window().graphicsProxyWidget()
        scene = proxy.scene() if proxy is not None else None
        if scene is not None and scene.views():
            return scene.views()[0].window()
        return self

    def write(self, value: Any) -> None:
        if self.can_write and self.spec.tag:
            self.bus.write(self.spec.tag, value)

    # ---- binding e qualità ------------------------------------------------
    def _on_tag_value(self, value: TagValue) -> None:
        self.value = value
        self.on_value(value)
        self._refresh_quality()
        self.update()

    def _refresh_quality(self) -> None:
        if self.spec.tag and self.tag is None:
            problem = f"tag {self.spec.tag!r} non presente nella tabella tag"
        elif self.spec.tag and self.value is None:
            problem = "in attesa del primo valore"
        elif self.value is not None and not self.value.is_good:
            problem = f"qualità {self.value.quality.value}" + (f": {self.value.status}" if self.value.status else "")
        else:
            problem = ""
        problem = "\n".join(p for p in (problem, self.config_problem(), self._condition_problem()) if p)
        self._badge.setVisible(bool(problem))
        self._badge.setToolTip(problem)
        self._badge.raise_()
        tooltip = self.tag.description if self.tag else ""
        self.setToolTip("\n".join(t for t in (f"{self.spec.tag}" if self.spec.tag else "", tooltip, problem) if t))

    def detach(self) -> None:
        if self.spec.tag and self.tag is not None:
            self.bus.unsubscribe(self.spec.tag, self._on_tag_value)
        for name in self._conditions:
            self.bus.unsubscribe(name, self._on_condition_value)

    # ---- visibilità condizionata --------------------------------------------
    def _on_condition_value(self, value: TagValue) -> None:
        if value.name in self._conditions:
            self._conditions[value.name] = value
            self._apply_conditions()
            self._refresh_quality()

    def _condition(self, name: str | None, when: bool) -> bool | None:
        """True/False se il tag vale/non vale `when`; None se non c'è un valore buono."""
        if not name:
            return False
        value = self._conditions.get(name)
        if value is None or not value.is_good or value.value is None:
            return None
        raw = value.value
        try:
            state = parse_bool(raw) if isinstance(raw, str) else bool(raw)
        except ValueError:
            return None
        return state == when

    def _apply_conditions(self) -> None:
        hide = self._condition(self.spec.hide_tag, self.spec.hide_when)
        disable = self._condition(self.spec.disable_tag, self.spec.disable_when)
        self.hidden_by_tag = hide is True
        self.disabled_by_tag = disable is not False   # valore sconosciuto: disattivato
        active = not self.edit_mode
        hide = active and self.hidden_by_tag
        if hide != self._hidden_applied:  # solo se cambia: un widget senza genitore non va mostrato
            self._hidden_applied = hide
            self.setVisible(not hide)
        self.setEnabled(not (active and self.disabled_by_tag))
        self._veil.setVisible(active and self.disabled_by_tag)
        if self._veil.isVisible():
            self._veil.raise_()
            self._badge.raise_()

    def _condition_problem(self) -> str:
        problems = []
        for label, name in (("visibilità", self.spec.hide_tag), ("attivazione", self.spec.disable_tag)):
            if not name:
                continue
            if self.registry is not None and name not in self.registry:
                problems.append(f"tag di {label} {name!r} non presente nella tabella tag")
            elif self._condition(name, True) is None:
                problems.append(f"tag di {label} {name!r} senza valore valido" + (": oggetto disattivato" if label == "attivazione" else ""))
        return "\n".join(problems)

    # ---- modalità modifica ------------------------------------------------
    def set_edit_mode(self, enabled: bool, grid: int = 10) -> None:
        self.edit_mode = enabled
        if self.passive:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not enabled)
        self._overlay.grid = max(1, grid)
        self._apply_conditions()
        self._overlay.setVisible(enabled)
        self._overlay.raise_()
        self._badge.raise_()

    def set_selected(self, selected: bool) -> None:
        self.is_selected = selected
        self._overlay.update()

    @classmethod
    def tag_problem(cls, tag: TagDefinition | None) -> str:
        """Motivo per cui `tag` non è adatto a questo tipo di widget ("" se va bene)."""
        if tag is None or cls.tag_kind == "none":
            return ""
        if cls.tag_kind == "bool" and not tag.data_type.is_bool:
            return f"{cls.display_name or cls.type_name} si aspetta un tag Bool, {tag.name} è {tag.data_type.value}"
        if cls.tag_kind == "numeric" and not (tag.data_type.is_numeric or tag.data_type.is_bool):
            return f"{cls.display_name or cls.type_name} si aspetta un tag numerico, {tag.name} è {tag.data_type.value}"
        if cls.tag_kind == "string" and tag.data_type is not DataType.STRING:
            return f"{cls.display_name or cls.type_name} si aspetta un tag String, {tag.name} è {tag.data_type.value}"
        if cls.needs_writable and not tag.writable:
            return f"{tag.name} non è scrivibile: il comando resterà disabilitato"
        return ""

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._overlay.setGeometry(self.rect())
        self._veil.setGeometry(self.rect())
        self._badge.move(self.width() - self._badge.width() - 1, 1)

    def commit_geometry(self) -> None:
        geo = self.geometry()
        self.spec.x, self.spec.y, self.spec.width, self.spec.height = geo.x(), geo.y(), geo.width(), geo.height()
        self.geometry_edited.emit(self)


class _DisabledVeil(QWidget):
    """Velo sopra un oggetto disattivato da tag: lo scurisce e lo tratteggia."""

    def __init__(self, owner: QWidget) -> None:
        super().__init__(owner)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(20, 24, 28, 150))
        painter.fillRect(self.rect(), QBrush(QColor(255, 255, 255, 28), Qt.BrushStyle.BDiagPattern))


class _EditOverlay(QWidget):
    """Strato trasparente sopra il widget in modalità modifica: trascina per spostare,
    angolo in basso a destra per ridimensionare, con aggancio alla griglia."""

    HANDLE = 12
    MIN_SIZE = 20

    def __init__(self, owner: HmiWidget) -> None:
        super().__init__(owner)
        self.owner = owner
        self.grid = 10
        self._press: QPoint | None = None
        self._start = QRect()
        self._resizing = False
        self._vertex: int | None = None          # maniglia di un vertice (linee, poligoni) trascinata
        self._vertex_start: list = []
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setMouseTracking(True)

    def _snap(self, v: int) -> int:
        return int(round(v / self.grid) * self.grid)

    def _in_handle(self, pos: QPoint) -> bool:
        return pos.x() >= self.width() - self.HANDLE and pos.y() >= self.height() - self.HANDLE

    VERTEX_RADIUS = 5

    def _vertices(self) -> list:
        """Vertici dell'oggetto selezionato che si trascinano sulla pagina (linee e poligoni)."""
        getter = getattr(self.owner, "edit_vertices", None)
        return getter() if getter is not None and self.owner.is_selected else []

    def _vertex_at(self, pos: QPoint) -> int | None:
        best, index = float(self.VERTEX_RADIUS + 3) ** 2, None
        for i, v in enumerate(self._vertices()):
            d = (v.x() - pos.x()) ** 2 + (v.y() - pos.y()) ** 2
            if d <= best:
                best, index = d, i
        return index

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.globalPosition().toPoint()
            self._start = self.owner.geometry()
            self._vertex = self._vertex_at(event.position().toPoint())
            self._vertex_start = self.owner.page_vertices() if self._vertex is not None else []  # type: ignore[attr-defined]
            self._resizing = self._vertex is None and self._in_handle(event.position().toPoint())
            # niente raise_(): l'ordine a schermo resta quello del progetto (cambia solo dal menu)
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            self.owner.selected.emit(self.owner)
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = None
            self.owner.properties_requested.emit(self.owner)
        event.accept()

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self.owner.context_requested.emit(self.owner, event.globalPos())
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._press is None:
            pos = event.position().toPoint()
            self.setCursor(
                Qt.CursorShape.CrossCursor if self._vertex_at(pos) is not None
                else Qt.CursorShape.SizeFDiagCursor if self._in_handle(pos) else Qt.CursorShape.SizeAllCursor
            )
            return
        delta = event.globalPosition().toPoint() - self._press
        if self._vertex is not None:
            # il vertice segue il mouse agganciandosi alla griglia (Ctrl: senza griglia); il riquadro si adatta
            point = self._vertex_start[self._vertex] + QPointF(delta)
            if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                point = QPointF(self._snap(round(point.x())), self._snap(round(point.y())))
            parent = self.owner.parentWidget()
            if parent is not None:
                point = QPointF(min(max(0.0, point.x()), parent.width()), min(max(0.0, point.y()), parent.height()))
            points = list(self._vertex_start)
            points[self._vertex] = point
            self.owner.set_vertices(points)  # type: ignore[attr-defined]
            event.accept()
            return
        parent = self.owner.parentWidget()
        max_w = parent.width() if parent else 10_000
        max_h = parent.height() if parent else 10_000
        if self._resizing:
            w = max(self.MIN_SIZE, self._snap(self._start.width() + delta.x()))
            h = max(self.MIN_SIZE, self._snap(self._start.height() + delta.y()))
            self.owner.resize(min(w, max_w - self._start.x()), min(h, max_h - self._start.y()))
        else:
            x = min(max(0, self._snap(self._start.x() + delta.x())), max(0, max_w - self._start.width()))
            y = min(max(0, self._snap(self._start.y() + delta.y())), max(0, max_h - self._start.height()))
            self.owner.move(x, y)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._press is not None and self._vertex is None and self.owner.geometry() != self._start:
            self.owner.commit_geometry()
        self._press = None
        self._vertex = None
        event.accept()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        accent = QColor("#f39c12") if self.owner.is_selected else QColor("#3498db")
        fill = QColor(accent)
        fill.setAlpha(55 if self.owner.is_selected else 40)
        painter.fillRect(self.rect(), fill)
        if self.owner.is_selected:
            painter.setPen(QPen(accent, 2, Qt.PenStyle.SolidLine))
            painter.drawRect(self.rect().adjusted(1, 1, -1, -1))
        else:
            painter.setPen(QPen(accent, 1, Qt.PenStyle.DashLine))
            painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.fillRect(self.width() - self.HANDLE, self.height() - self.HANDLE, self.HANDLE, self.HANDLE, accent)
        vertices = self._vertices()
        if vertices:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor("#1b2026"), 1.5))
            painter.setBrush(QColor("#ffffff"))
            for v in vertices:
                painter.drawEllipse(v, self.VERTEX_RADIUS, self.VERTEX_RADIUS)
            painter.restore()
        painter.setPen(QColor("#ffffff"))
        painter.drawText(self.rect().adjusted(3, 2, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, self.owner.spec.id)
        spec = self.owner.spec
        notes = []
        if spec.hide_tag:
            notes.append(f"nascosto se {spec.hide_tag}={'1' if spec.hide_when else '0'}")
        if spec.disable_tag:
            notes.append(f"disattivo se {spec.disable_tag}={'1' if spec.disable_when else '0'}")
        if notes:
            font = painter.font()
            font.setPointSizeF(max(6.0, font.pointSizeF() - 2))
            painter.setFont(font)
            painter.setPen(QColor("#9ad0ff"))
            painter.drawText(self.rect().adjusted(3, 0, -self.HANDLE, -2), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, "  ".join(notes))


class UnknownWidget(HmiWidget):
    """Segnaposto per tipi non registrati: il progetto si apre comunque."""

    type_name = "__unknown__"
    display_name = "Sconosciuto"

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setPen(QPen(QColor(ERROR_COLOR), 1, Qt.PenStyle.DashLine))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, f"tipo '{self.spec.type}'\nsconosciuto")
