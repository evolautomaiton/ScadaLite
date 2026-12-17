"""Oggetti grafici vettoriali con animazioni legate ai tag: rettangolo, ellisse, poligono, linea.

Si disegnano sinottici dinamici: un serbatoio che si riempie, una valvola che cambia colore, un
carrello che si sposta, una paletta che ruota. In modifica si spostano e ridimensionano come gli
altri oggetti; in esercizio forma, colore, posizione e dimensioni seguono i tag.

props comuni:
  fill (colore, vuoto = trasparente), line (colore, vuoto = nessun bordo), line_width (2),
  line_style (solid | dash | dot | dashdot), opacity (0..1)
  rect:     radius (raggio degli angoli)
  polygon / line: points ([[x, y], ...] in frazioni 0..1 del riquadro), closed (poligono chiuso)
  line:     arrow (none | end | start | both)
  anim: animazioni, tutte facoltative; ognuna ha "tag" (numerico o Bool):
    color:    {"tag", "levels": [{"value": 0, "fill": "#..", "line": "#..", "blink": false}, ...]}
              vale la soglia più alta non superiore al valore del tag (Bool: 0 / 1)
    fill:     {"tag", "min", "max", "direction": up|down|left|right, "color"}  riempimento parziale
    x, y:     {"tag", "min", "max", "offset"}       spostamento in pixel da min a max (anche negativo)
    width, height: {"tag", "min", "max", "from", "to", "anchor"}  dimensione in % di quella disegnata;
              anchor: left|center|right (width), top|middle|bottom (height)
    rotation: {"tag", "min", "max", "from", "to", "cx", "cy"}  gradi orari; centro in frazioni del riquadro
    touch:    {"macro": "id"} oppure {"page": "id"}      click in esercizio, solo dentro la forma
              (anche trasparente: fuori dalla forma il click va all'oggetto sotto)
Un'animazione con il tag senza valore valido resta ferma sul disegno; quella di colore diventa grigia.
"""

from __future__ import annotations

import math
from typing import Any, ClassVar

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPainterPathStroker, QPaintEvent, QPen, QPolygonF, QRegion, QTransform

from scada_core.models import TagValue

from .base import STALE_COLOR, HmiWidget, PropDef, register_widget

ANIMATIONS = ("color", "fill", "x", "y", "width", "height", "rotation", "touch")
ANIMATION_LABELS = {
    "color": "Colore",
    "fill": "Riempimento",
    "x": "Posizione orizzontale",
    "y": "Posizione verticale",
    "width": "Larghezza",
    "height": "Altezza",
    "rotation": "Rotazione",
    "touch": "Tocco",
}
LINE_STYLES = {
    "solid": Qt.PenStyle.SolidLine,
    "dash": Qt.PenStyle.DashLine,
    "dot": Qt.PenStyle.DotLine,
    "dashdot": Qt.PenStyle.DashDotLine,
}
FILL_DIRECTIONS = ("up", "down", "left", "right")
ARROWS = ("none", "end", "start", "both")
BLINK_MS = 500

POLYGON_PRESETS: dict[str, list[list[float]]] = {
    "Triangolo": [[0.5, 0], [1, 1], [0, 1]],
    "Triangolo rettangolo": [[0, 0], [1, 1], [0, 1]],
    "Rombo": [[0.5, 0], [1, 0.5], [0.5, 1], [0, 0.5]],
    "Trapezio": [[0.2, 0], [0.8, 0], [1, 1], [0, 1]],
    "Pentagono": [],
    "Esagono": [],
    "Ottagono": [],
    "Freccia": [[0, 0.3], [0.6, 0.3], [0.6, 0], [1, 0.5], [0.6, 1], [0.6, 0.7], [0, 0.7]],
    "Stella": [],
    "Croce": [[0.35, 0], [0.65, 0], [0.65, 0.35], [1, 0.35], [1, 0.65], [0.65, 0.65], [0.65, 1], [0.35, 1], [0.35, 0.65], [0, 0.65], [0, 0.35], [0.35, 0.35]],
    "Valvola (farfalla)": [[0, 0], [0.5, 0.5], [1, 0], [1, 1], [0.5, 0.5], [0, 1]],
}


def _regular(sides: int, star: bool = False) -> list[list[float]]:
    points = []
    count = sides * 2 if star else sides
    for i in range(count):
        radius = 0.5 if not star or i % 2 == 0 else 0.2
        angle = -math.pi / 2 + 2 * math.pi * i / count
        points.append([round(0.5 + radius * math.cos(angle), 4), round(0.5 + radius * math.sin(angle), 4)])
    return points


POLYGON_PRESETS.update({"Pentagono": _regular(5), "Esagono": _regular(6), "Ottagono": _regular(8), "Stella": _regular(5, star=True)})


# ---- funzioni delle animazioni (pure, provate dai test) ------------------------------
def _number(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return float(raw)
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(raw) else None
    try:
        return float(str(raw).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None


def fraction(value: Any, lo: Any, hi: Any) -> float | None:
    """Posizione 0..1 di `value` tra lo e hi (saturata); None se non numerico o intervallo nullo."""
    v, a, b = _number(value), _number(lo), _number(hi)
    if v is None or a is None or b is None or a == b:
        return None
    return max(0.0, min(1.0, (v - a) / (b - a)))


def color_level(levels: Any, value: Any) -> dict[str, Any] | None:
    """Soglia di colore per `value`: la più alta con value >= soglia; se nessuna, la più bassa."""
    v = _number(value)
    valid = [lv for lv in levels or () if isinstance(lv, dict) and _number(lv.get("value")) is not None]
    if v is None or not valid:
        return None
    valid.sort(key=lambda lv: _number(lv["value"]))
    chosen = valid[0]
    for level in valid:
        if v >= _number(level["value"]):
            chosen = level
    return chosen


def normalize_points(raw: Any) -> list[list[float]]:
    points = []
    for item in raw or ():
        try:
            x, y = float(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        points.append([max(0.0, min(1.0, x)), max(0.0, min(1.0, y))])
    return points


MIN_BOX = 20   # lato minimo del riquadro di un oggetto (come in modifica)


def fit_axis(values: list[float], pad: float, min_size: int = MIN_BOX) -> tuple[int, int, list[float]]:
    """Riquadro intero (inizio, lato) su un asse che contiene `values` a `pad` pixel dal bordo,
    e le posizioni come frazioni 0..1 dell'area interna (un segmento più corto del minimo resta
    centrato: una linea verticale ha x = 0.5)."""
    lo, hi = min(values), max(values)
    span = hi - lo
    size = max(min_size, math.ceil(span + 2 * pad), math.ceil(2 * pad) + 2)
    start = math.floor(lo - (size - span) / 2)
    if start + size - pad < hi:
        size += 1
    inner = size - 2 * pad
    return start, size, [round((v - start - pad) / inner, 4) for v in values]


def animation_tags(anim: Any) -> list[str]:
    names: list[str] = []
    for key in ANIMATIONS:
        entry = (anim or {}).get(key) if isinstance(anim, dict) else None
        if isinstance(entry, dict) and entry.get("tag") and entry["tag"] not in names:
            names.append(str(entry["tag"]))
    return names


class ShapeWidget(HmiWidget):
    """Base delle forme: geometria animata, colori, riempimento parziale, rotazione, tocco."""

    tag_kind = "none"
    uses_label = False
    shape_props: tuple[PropDef, ...] = ()
    run_requested = Signal(str, str)      # tocco: id macro, origine
    navigate_requested = Signal(str)      # tocco: id pagina

    @classmethod
    def schema(cls, *extra: PropDef, fill: bool = True) -> tuple[PropDef, ...]:
        common = []
        if fill:
            common.append(PropDef("fill", "Riempimento", "color", None, help="vuoto = trasparente"))
        common += [
            PropDef("line", "Colore bordo" if fill else "Colore linea", "color", None, help="vuoto = nessun bordo"),
            PropDef("line_width", "Spessore" if not fill else "Spessore bordo", "int", 2),
            PropDef("line_style", "Tratto", "choice", "solid", tuple(LINE_STYLES)),
            PropDef("opacity", "Opacità (0–1)", "float", 1.0),
        ]
        return (*common, *extra, PropDef("anim", "Animazioni", "animations", None, help="colore, riempimento, movimento… legati ai tag"))

    def build(self) -> None:
        anim = self.prop("anim")
        self.anim: dict[str, dict[str, Any]] = {k: dict(v) for k, v in (anim or {}).items() if k in ANIMATIONS and isinstance(v, dict)} if isinstance(anim, dict) else {}
        touch = self.anim.get("touch") or {}
        self.touch_target = ("macro", str(touch["macro"])) if touch.get("macro") else ("page", str(touch["page"])) if touch.get("page") else None
        self.passive = self.touch_target is None          # senza tocco i click passano agli oggetti sotto
        self.anim_values: dict[str, TagValue | None] = {}
        for name in animation_tags(self.anim):
            self.anim_values[name] = None
            self.bus.subscribe(name, self._on_anim_value)
        self._blink_on = True
        self._blink = QTimer(self)
        self._blink.setInterval(BLINK_MS)
        self._blink.timeout.connect(self._toggle_blink)
        self.shape_rect = QRectF()       # riquadro della forma, in coordinate locali
        self.angle = 0.0
        self.pivot = QPointF()
        if self.touch_target is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._layout()

    def detach(self) -> None:
        super().detach()
        for name in self.anim_values:
            self.bus.unsubscribe(name, self._on_anim_value)

    def _on_anim_value(self, value: TagValue) -> None:
        if value.name in self.anim_values:
            self.anim_values[value.name] = value
            self._layout()
            self.update()

    def anim_value(self, key: str) -> Any:
        """Valore del tag dell'animazione `key`; None se assente o senza valore valido (o in modifica)."""
        entry = self.anim.get(key)
        if self.edit_mode or not entry or not entry.get("tag"):
            return None
        value = self.anim_values.get(entry["tag"])
        if value is None or not value.is_good:
            return None
        return value.value

    def set_edit_mode(self, enabled: bool, grid: int = 10) -> None:
        super().set_edit_mode(enabled, grid)
        self._layout()
        self.update()

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        if self.edit_mode or not self.anim:
            self.shape_rect = QRectF(0, 0, self.width(), self.height())
            self.pivot = self.shape_rect.center()
            self._update_hit_area()

    def commit_geometry(self) -> None:
        super().commit_geometry()
        self._layout()

    # ---- geometria animata ----
    def _layout(self) -> None:
        """Calcola posizione, dimensione e rotazione correnti e adatta il riquadro del widget."""
        spec = self.spec
        rect = QRectF(spec.x, spec.y, spec.width, spec.height)
        self.angle = 0.0
        if not self.edit_mode:
            for key, horizontal in (("width", True), ("height", False)):
                entry = self.anim.get(key) or {}
                f = fraction(self.anim_value(key), entry.get("min", 0), entry.get("max", 100))
                if f is None:
                    continue
                pct = (_number(entry.get("from", 0)) or 0) + f * ((_number(entry.get("to", 100)) or 0) - (_number(entry.get("from", 0)) or 0))
                anchor = str(entry.get("anchor") or ("left" if horizontal else "top"))
                if horizontal:
                    new = max(1.0, spec.width * pct / 100)
                    shift = {"center": (spec.width - new) / 2, "right": spec.width - new}.get(anchor, 0.0)
                    rect = QRectF(rect.x() + shift, rect.y(), new, rect.height())
                else:
                    new = max(1.0, spec.height * pct / 100)
                    shift = {"middle": (spec.height - new) / 2, "bottom": spec.height - new}.get(anchor, 0.0)
                    rect = QRectF(rect.x(), rect.y() + shift, rect.width(), new)
            for key in ("x", "y"):
                entry = self.anim.get(key) or {}
                f = fraction(self.anim_value(key), entry.get("min", 0), entry.get("max", 100))
                if f is not None:
                    offset = f * (_number(entry.get("offset", 100)) or 0)
                    rect.translate(offset if key == "x" else 0, offset if key == "y" else 0)
            entry = self.anim.get("rotation") or {}
            f = fraction(self.anim_value("rotation"), entry.get("min", 0), entry.get("max", 100))
            if f is not None:
                start, end = _number(entry.get("from", 0)) or 0, _number(entry.get("to", 360)) or 0
                self.angle = start + f * (end - start)
        cx, cy = _number((self.anim.get("rotation") or {}).get("cx", 0.5)), _number((self.anim.get("rotation") or {}).get("cy", 0.5))
        pivot = QPointF(rect.x() + rect.width() * (0.5 if cx is None else cx), rect.y() + rect.height() * (0.5 if cy is None else cy))
        bounds = rect
        if self.angle:
            transform = QTransform().translate(pivot.x(), pivot.y()).rotate(self.angle).translate(-pivot.x(), -pivot.y())
            bounds = transform.mapRect(rect)
        geometry = bounds.toAlignedRect()
        self.shape_rect = rect.translated(-geometry.x(), -geometry.y())
        self.pivot = pivot - QPointF(geometry.x(), geometry.y())
        if geometry != self.geometry():
            self.setGeometry(geometry)
        self._update_blink()
        self._update_hit_area()

    # ---- colori ----
    def colors(self) -> tuple[QColor | None, QColor | None, bool]:
        """Riempimento, bordo e lampeggio correnti (animazione colore compresa)."""
        fill = QColor(self.prop("fill")) if self.prop("fill") else None
        line = QColor(self.prop("line")) if self.prop("line") else None
        blink = False
        entry = self.anim.get("color")
        if entry and entry.get("tag") and not self.edit_mode:
            level = color_level(entry.get("levels"), self.anim_value("color"))
            if level is None:
                stale = QColor(STALE_COLOR)
                return (stale if fill is not None else None), (stale if line is not None else None), False
            if level.get("fill"):
                fill = QColor(level["fill"])
            if level.get("line"):
                line = QColor(level["line"])
            blink = bool(level.get("blink"))
        return fill, line, blink

    def _update_blink(self) -> None:
        blinking = self.colors()[2]
        if blinking and not self._blink.isActive():
            self._blink.start()
        elif not blinking and self._blink.isActive():
            self._blink.stop()
            self._blink_on = True

    def _toggle_blink(self) -> None:
        self._blink_on = not self._blink_on
        self.update()

    def config_problem(self) -> str:
        missing = [n for n in animation_tags(self.anim) if self.registry is not None and n not in self.registry]
        return f"animazioni con tag non presenti nella tabella tag: {', '.join(missing)}" if missing else ""

    # ---- disegno ----
    def shape_path(self, rect: QRectF) -> QPainterPath:
        raise NotImplementedError

    def pen(self, color: QColor | None) -> QPen:
        if color is None or int(self.prop("line_width", 2) or 0) <= 0:
            return QPen(Qt.PenStyle.NoPen)
        pen = QPen(color, max(1, int(self.prop("line_width", 2))))
        pen.setStyle(LINE_STYLES.get(str(self.prop("line_style", "solid")), Qt.PenStyle.SolidLine))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        return pen

    def inner_rect(self) -> QRectF:
        pad = max(0, int(self.prop("line_width", 2) or 0)) / 2 if self.prop("line") else 0
        return self.shape_rect.adjusted(pad, pad, -pad, -pad)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        opacity = _number(self.prop("opacity", 1.0))
        painter.setOpacity(max(0.0, min(1.0, 1.0 if opacity is None else opacity)) * (1.0 if self._blink_on else 0.25))
        if self.angle:
            painter.translate(self.pivot)
            painter.rotate(self.angle)
            painter.translate(-self.pivot)
        rect = self.inner_rect()
        path = self.shape_path(rect)
        fill, line, _blink = self.colors()
        if fill is not None:
            painter.fillPath(path, fill)
        self._paint_fill_level(painter, path, rect)
        painter.strokePath(path, self.pen(line))
        self.paint_extra(painter, rect, line)

    def _paint_fill_level(self, painter: QPainter, path: QPainterPath, rect: QRectF) -> None:
        entry = self.anim.get("fill")
        if not entry:
            return
        f = fraction(self.anim_value("fill"), entry.get("min", 0), entry.get("max", 100))
        if f is None and self.edit_mode:
            f = 0.5   # anteprima in modifica: metà riempito
        if not f:
            return
        direction = str(entry.get("direction") or "up")
        clip = QRectF(rect)
        if direction == "up":
            clip.setTop(rect.bottom() - rect.height() * f)
        elif direction == "down":
            clip.setBottom(rect.top() + rect.height() * f)
        elif direction == "right":
            clip.setRight(rect.left() + rect.width() * f)
        else:
            clip.setLeft(rect.right() - rect.width() * f)
        painter.save()
        painter.setClipRect(clip)
        painter.fillPath(path, QColor(entry.get("color") or "#3fa7ff"))
        painter.restore()

    def paint_extra(self, painter: QPainter, rect: QRectF, line: QColor | None) -> None:
        """Dettagli propri della forma (es. frecce della linea)."""

    # ---- tocco ----
    filled_hit: ClassVar[bool] = True     # False: si clicca solo sulla linea

    def hit_path(self) -> QPainterPath:
        """Zona cliccabile in coordinate del widget: l'interno della forma (anche senza
        riempimento) più il bordo, con qualche pixel di margine per le dita."""
        path = self.shape_path(self.inner_rect())
        stroker = QPainterPathStroker()
        stroker.setWidth(max(12, int(self.prop("line_width", 2) or 0) + 6))
        stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
        hit = stroker.createStroke(path)
        if self.filled_hit:
            hit = hit.united(path)
        if self.angle:
            hit = QTransform().translate(self.pivot.x(), self.pivot.y()).rotate(self.angle).translate(-self.pivot.x(), -self.pivot.y()).map(hit)
        return hit

    def _update_hit_area(self) -> None:
        """In esercizio, con un'azione al tocco, il widget riceve i click solo dentro la forma
        (maschera): fuori passano agli oggetti sotto. In modifica si seleziona tutto il riquadro."""
        if self.edit_mode or getattr(self, "touch_target", None) is None:
            if not self.mask().isEmpty():
                self.clearMask()
            return
        path = self.hit_path()
        region = QRegion()
        for polygon in path.toFillPolygons():
            region = region.united(QRegion(polygon.toPolygon()))
        self.setMask(region if not region.isEmpty() else QRegion(self.rect()))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.edit_mode or self.touch_target is None:
            return super().mousePressEvent(event)
        event.accept()   # il rilascio arriva solo se la pressione è accettata

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self.edit_mode or self.touch_target is None or event.button() != Qt.MouseButton.LeftButton:
            return super().mouseReleaseEvent(event)
        if not self.hit_path().contains(event.position()):
            return
        kind, target = self.touch_target
        if kind == "macro":
            self.run_requested.emit(target, f"oggetto {self.spec.id}")
        else:
            self.navigate_requested.emit(target)


@register_widget
class RectShape(ShapeWidget):
    type_name = "rect"
    display_name = "Rettangolo"
    default_size = (160, 100)
    default_props = {"fill": "#5a6470", "line": "#c8ced4"}
    props_schema = ShapeWidget.schema(PropDef("radius", "Raggio angoli", "int", 0))

    def shape_path(self, rect: QRectF) -> QPainterPath:
        path = QPainterPath()
        radius = max(0, int(self.prop("radius", 0) or 0))
        path.addRoundedRect(rect, radius, radius)
        return path


@register_widget
class EllipseShape(ShapeWidget):
    type_name = "ellipse"
    display_name = "Ellisse / cerchio"
    default_size = (100, 100)
    default_props = {"fill": "#5a6470", "line": "#c8ced4"}
    props_schema = ShapeWidget.schema()

    def shape_path(self, rect: QRectF) -> QPainterPath:
        path = QPainterPath()
        path.addEllipse(rect)
        return path


@register_widget
class PolygonShape(ShapeWidget):
    type_name = "polygon"
    display_name = "Poligono"
    default_size = (120, 100)
    default_props = {"fill": "#5a6470", "line": "#c8ced4", "points": POLYGON_PRESETS["Triangolo"]}
    props_schema = ShapeWidget.schema(
        PropDef("points", "Vertici", "points", None, help="trascina i vertici; doppio click aggiunge, tasto destro toglie"),
        PropDef("closed", "Chiuso", "bool", True),
    )

    @property
    def filled_hit(self) -> bool:  # type: ignore[override]
        return bool(self.prop("closed", True))

    def points(self, rect: QRectF) -> list[QPointF]:
        return [QPointF(rect.x() + x * rect.width(), rect.y() + y * rect.height()) for x, y in normalize_points(self.prop("points"))]

    # ---- vertici sul foglio, in modifica ----
    def edit_vertices(self) -> list[QPointF]:
        """Vertici in coordinate del widget: le maniglie che si trascinano sulla pagina."""
        return self.points(self.inner_rect())

    def page_vertices(self) -> list[QPointF]:
        offset = QPointF(self.x(), self.y())
        return [p + offset for p in self.edit_vertices()]

    def set_vertices(self, points: list[QPointF]) -> None:
        """Riposiziona e ridimensiona l'oggetto perché i vertici cadano nei punti dati
        (coordinate della pagina): il riquadro segue i punti, non il contrario."""
        if len(points) < 2:
            return
        pad = self.inner_rect().left() - self.shape_rect.left()
        x, width, fx = fit_axis([p.x() for p in points], pad)
        y, height, fy = fit_axis([p.y() for p in points], pad)
        self.spec.props["points"] = [[a, b] for a, b in zip(fx, fy)]
        self.setGeometry(x, y, width, height)
        self.shape_rect = QRectF(0, 0, width, height)
        self.commit_geometry()
        self.update()

    def shape_path(self, rect: QRectF) -> QPainterPath:
        points = self.points(rect)
        path = QPainterPath()
        if len(points) < 2:
            return path
        if self.prop("closed", True):
            path.addPolygon(QPolygonF(points))
            path.closeSubpath()
        else:
            path.moveTo(points[0])
            for point in points[1:]:
                path.lineTo(point)
        return path

    def config_problem(self) -> str:
        problems = [p for p in (super().config_problem(), "servono almeno 2 vertici" if len(normalize_points(self.prop("points"))) < 2 else "") if p]
        return "\n".join(problems)


@register_widget
class LineShape(PolygonShape):
    type_name = "line"
    display_name = "Linea"
    draw_by_points = True    # si inserisce disegnandola: punto iniziale e finale sul foglio
    default_size = (160, 40)
    default_props = {"line": "#c8ced4", "line_width": 4, "points": [[0, 0.5], [1, 0.5]]}
    props_schema = ShapeWidget.schema(
        PropDef("points", "Punti", "polyline", None, help="trascina i punti; doppio click aggiunge, tasto destro toglie"),
        PropDef("arrow", "Frecce", "choice", "none", ARROWS),
        fill=False,
    )

    def shape_path(self, rect: QRectF) -> QPainterPath:
        points = self.points(rect)
        path = QPainterPath()
        if len(points) >= 2:
            path.moveTo(points[0])
            for point in points[1:]:
                path.lineTo(point)
        return path

    filled_hit = False  # type: ignore[assignment]

    def colors(self) -> tuple[QColor | None, QColor | None, bool]:
        _fill, line, blink = super().colors()
        return None, line, blink

    def inner_rect(self) -> QRectF:
        pad = max(1, int(self.prop("line_width", 4) or 1)) * 1.5 if self.prop("arrow", "none") != "none" else max(0, int(self.prop("line_width", 4) or 0)) / 2
        return self.shape_rect.adjusted(pad, pad, -pad, -pad)

    def paint_extra(self, painter: QPainter, rect: QRectF, line: QColor | None) -> None:
        arrow = str(self.prop("arrow", "none"))
        points = self.points(rect)
        if arrow == "none" or line is None or len(points) < 2:
            return
        size = max(6.0, int(self.prop("line_width", 4) or 1) * 3.0)
        ends = []
        if arrow in ("end", "both"):
            ends.append((points[-2], points[-1]))
        if arrow in ("start", "both"):
            ends.append((points[1], points[0]))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(line)
        for before, tip in ends:
            angle = math.atan2(tip.y() - before.y(), tip.x() - before.x())
            left = QPointF(tip.x() - size * math.cos(angle - 0.45), tip.y() - size * math.sin(angle - 0.45))
            right = QPointF(tip.x() - size * math.cos(angle + 0.45), tip.y() - size * math.sin(angle + 0.45))
            painter.drawPolygon(QPolygonF([tip, left, right]))
