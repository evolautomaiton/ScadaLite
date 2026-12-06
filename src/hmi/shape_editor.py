"""Editor delle forme grafiche nel dialogo proprietà: vertici del poligono e animazioni.

- `PointsEdit`: area in cui si trascinano i vertici (doppio click aggiunge un vertice sul lato più
  vicino, tasto destro lo toglie), con forme pronte e aggancio a una griglia.
- `AnimationsEdit`: una scheda per animazione (colore, riempimento, posizione, dimensioni,
  rotazione, tocco); ogni scheda si attiva con la sua casella e sceglie il tag dall'elenco.
"""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from scada_core.registry import TagRegistry

from .macro_editor import tag_combo
from .params import is_param_ref
from .widgets.shapes import ANIMATION_LABELS, ANIMATIONS, FILL_DIRECTIONS, POLYGON_PRESETS, normalize_points


# ---- vertici --------------------------------------------------------------------------
class _PointsCanvas(QWidget):
    changed = Signal()
    HANDLE = 6
    MARGIN = 12

    def __init__(self, points: list[list[float]], closed: bool) -> None:
        super().__init__()
        self.points = [list(p) for p in points]
        self.closed = closed
        self.snap = True
        self._drag: int | None = None
        self.setMinimumSize(QSize(260, 200))
        self.setMouseTracking(True)
        self.setToolTip("Trascina i vertici · doppio click aggiunge un vertice · tasto destro su un vertice lo toglie")

    def area(self) -> QRectF:
        return QRectF(self.rect()).adjusted(self.MARGIN, self.MARGIN, -self.MARGIN, -self.MARGIN)

    def to_screen(self, p: list[float]) -> QPointF:
        a = self.area()
        return QPointF(a.x() + p[0] * a.width(), a.y() + p[1] * a.height())

    def to_unit(self, pos: QPointF) -> list[float]:
        a = self.area()
        x = (pos.x() - a.x()) / max(1.0, a.width())
        y = (pos.y() - a.y()) / max(1.0, a.height())
        if self.snap:
            x, y = round(x * 20) / 20, round(y * 20) / 20
        return [round(max(0.0, min(1.0, x)), 4), round(max(0.0, min(1.0, y)), 4)]

    def _hit(self, pos: QPointF) -> int | None:
        for index, point in enumerate(self.points):
            screen = self.to_screen(point)
            if abs(screen.x() - pos.x()) <= self.HANDLE + 2 and abs(screen.y() - pos.y()) <= self.HANDLE + 2:
                return index
        return None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        index = self._hit(event.position())
        if event.button() == Qt.MouseButton.RightButton and index is not None and len(self.points) > 2:
            del self.points[index]
            self.update()
            self.changed.emit()
        elif event.button() == Qt.MouseButton.LeftButton:
            self._drag = index

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag is not None:
            self.points[self._drag] = self.to_unit(event.position())
            self.update()
            self.changed.emit()
        else:
            self.setCursor(Qt.CursorShape.SizeAllCursor if self._hit(event.position()) is not None else Qt.CursorShape.CrossCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag = None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self._hit(event.position()) is not None:
            return
        self.insert_point(self.to_unit(event.position()))

    def insert_point(self, point: list[float]) -> None:
        """Aggiunge `point` sul lato più vicino (in coda se ci sono meno di 2 vertici)."""
        if len(self.points) < 2:
            self.points.append(point)
        else:
            count = len(self.points) if self.closed else len(self.points) - 1
            best, best_index = math.inf, len(self.points)
            for i in range(count):
                a, b = self.points[i], self.points[(i + 1) % len(self.points)]
                distance = _segment_distance(point, a, b)
                if distance < best:
                    best, best_index = distance, i + 1
            if not self.closed:   # su una linea, vicino a un estremo si allunga la linea
                if _dist(point, self.points[0]) <= best:
                    best_index = 0
                elif _dist(point, self.points[-1]) <= best:
                    best_index = len(self.points)
            self.points.insert(best_index, point)
        self.update()
        self.changed.emit()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#1e2329"))
        a = self.area()
        painter.setPen(QPen(QColor("#2f363d"), 1))
        for i in range(1, 10):
            x = a.x() + a.width() * i / 10
            y = a.y() + a.height() * i / 10
            painter.drawLine(QPointF(x, a.top()), QPointF(x, a.bottom()))
            painter.drawLine(QPointF(a.left(), y), QPointF(a.right(), y))
        painter.setPen(QPen(QColor("#56606b"), 1, Qt.PenStyle.DashLine))
        painter.drawRect(a)
        screen = [self.to_screen(p) for p in self.points]
        if len(screen) >= 2:
            painter.setPen(QPen(QColor("#c8ced4"), 2))
            if self.closed:
                painter.setBrush(QColor(90, 100, 112, 160))
                painter.drawPolygon(QPolygonF(screen))
            else:
                painter.drawPolyline(QPolygonF(screen))
        for index, point in enumerate(screen):
            painter.setPen(QPen(QColor("#111111"), 1))
            painter.setBrush(QColor("#f39c12") if index == 0 else QColor("#3fa7ff"))
            painter.drawRect(QRectF(point.x() - self.HANDLE / 2 - 1, point.y() - self.HANDLE / 2 - 1, self.HANDLE + 2, self.HANDLE + 2))


def _dist(p: list[float], q: list[float]) -> float:
    return math.hypot(p[0] - q[0], p[1] - q[1])


def _segment_distance(p: list[float], a: list[float], b: list[float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


class PointsEdit(QWidget):
    def __init__(self, points: Any, closed: bool = True) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self.preset = QComboBox()
        self.preset.addItem("Forme pronte…")
        if closed:
            self.preset.addItems(list(POLYGON_PRESETS))
        else:
            self.preset.addItems(["Orizzontale", "Verticale", "Diagonale", "A L", "A Z (tubo con due curve)"])
        self.preset.activated.connect(self._apply_preset)
        self.snap = QCheckBox("aggancia alla griglia")
        self.snap.setChecked(True)
        top.addWidget(self.preset, 1)
        top.addWidget(self.snap)
        layout.addLayout(top)
        start = normalize_points(points) or ([[0.5, 0], [1, 1], [0, 1]] if closed else [[0, 0.5], [1, 0.5]])
        self.canvas = _PointsCanvas(start, closed)
        self.snap.toggled.connect(lambda on: setattr(self.canvas, "snap", on))
        layout.addWidget(self.canvas, 1)
        hint = QLabel("Trascina i vertici · doppio click aggiunge · tasto destro toglie. Le coordinate seguono il riquadro: ridimensionando l'oggetto la forma si adatta.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8a949e;")
        layout.addWidget(hint)

    LINE_PRESETS = {
        "Orizzontale": [[0, 0.5], [1, 0.5]],
        "Verticale": [[0.5, 0], [0.5, 1]],
        "Diagonale": [[0, 1], [1, 0]],
        "A L": [[0, 0], [0, 1], [1, 1]],
        "A Z (tubo con due curve)": [[0, 0], [0.5, 0], [0.5, 1], [1, 1]],
    }

    def _apply_preset(self, index: int) -> None:
        if index <= 0:
            return
        name = self.preset.itemText(index)
        points = POLYGON_PRESETS.get(name) or self.LINE_PRESETS.get(name)
        if points:
            self.canvas.points = [list(p) for p in points]
            self.canvas.update()
        self.preset.setCurrentIndex(0)

    def value(self) -> list[list[float]]:
        if len(self.canvas.points) < 2:
            raise ValueError("servono almeno 2 vertici")
        return [[round(x, 4), round(y, 4)] for x, y in self.canvas.points]


# ---- animazioni ------------------------------------------------------------------------
def _float_spin(value: Any, lo: float, hi: float, decimals: int = 2, step: float = 1.0) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(lo, hi)
    spin.setDecimals(decimals)
    spin.setSingleStep(step)
    try:
        spin.setValue(float(value))
    except (TypeError, ValueError):
        spin.setValue(0.0)
    return spin


def _number_edit(value: Any, placeholder: str) -> QLineEdit:
    edit = QLineEdit("" if value is None else str(value))
    edit.setPlaceholderText(placeholder)
    return edit


def _parse_number(edit: QLineEdit, label: str, default: float) -> float:
    text = edit.text().strip().replace(",", ".")
    if not text:
        return default
    try:
        number = float(text)
    except ValueError:
        raise ValueError(f"{label}: {edit.text()!r} non è un numero") from None
    return int(number) if number.is_integer() else number


class _AnimationTab(QWidget):
    """Scheda di un'animazione: casella «attiva», tag (se serve) e campi propri."""

    def __init__(self, key: str, entry: dict[str, Any] | None, registry: TagRegistry, macros: dict[str, str], pages: dict[str, str]) -> None:
        super().__init__()
        from .editor import _ColorEdit   # import locale: editor importa questo modulo

        self.key = key
        self.registry = registry
        entry = dict(entry or {})
        layout = QVBoxLayout(self)
        self.enabled = QCheckBox(f"Animazione «{ANIMATION_LABELS[key]}» attiva")
        self.enabled.setChecked(bool(entry))
        layout.addWidget(self.enabled)
        self.body = QWidget()
        form = QFormLayout(self.body)
        form.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.body)
        layout.addStretch(1)
        self.fields: dict[str, Any] = {}
        self.ColorEdit = _ColorEdit

        if key != "touch":
            self.tag = tag_combo(registry, entry.get("tag", ""))
            form.addRow("Tag", self.tag)
        if key in ("fill", "x", "y", "width", "height", "rotation"):
            limits = QHBoxLayout()
            self.fields["min"] = _number_edit(entry.get("min", 0), "0")
            self.fields["max"] = _number_edit(entry.get("max", 100), "100")
            for label, name in (("da", "min"), ("a", "max")):
                limits.addWidget(QLabel(label))
                limits.addWidget(self.fields[name], 1)
            form.addRow("Valore del tag", limits)
        if key == "color":
            self._build_levels(form, entry.get("levels") or [{"value": 0, "fill": "#5a6470"}, {"value": 1, "fill": "#2ecc40"}])
        elif key == "fill":
            self.fields["direction"] = QComboBox()
            for code, label in zip(FILL_DIRECTIONS, ("dal basso verso l'alto", "dall'alto verso il basso", "da sinistra a destra", "da destra a sinistra")):
                self.fields["direction"].addItem(label, code)
            self.fields["direction"].setCurrentIndex(max(0, self.fields["direction"].findData(entry.get("direction", "up"))))
            form.addRow("Direzione", self.fields["direction"])
            self.fields["color"] = _ColorEdit(str(entry.get("color") or "#3fa7ff"), "#3fa7ff")
            form.addRow("Colore riempimento", self.fields["color"])
            form.addRow(self._hint("La parte non riempita usa il colore di riempimento normale (vuoto = trasparente)."))
        elif key in ("x", "y"):
            spin = QSpinBox()
            spin.setRange(-10000, 10000)
            spin.setValue(int(entry.get("offset", 100)))
            spin.setSuffix(" px")
            self.fields["offset"] = spin
            form.addRow("Spostamento al massimo", spin)
            form.addRow(self._hint("Al valore «da» l'oggetto sta dove è disegnato; al valore «a» si è spostato di questi pixel"
                                   + (" verso destra (negativo: sinistra)." if key == "x" else " verso il basso (negativo: alto).")))
        elif key in ("width", "height"):
            sizes = QHBoxLayout()
            self.fields["from"] = _float_spin(entry.get("from", 0), 0, 1000, 0, 5)
            self.fields["to"] = _float_spin(entry.get("to", 100), 0, 1000, 0, 5)
            for label, name in (("da", "from"), ("a", "to")):
                sizes.addWidget(QLabel(label))
                self.fields[name].setSuffix(" %")
                sizes.addWidget(self.fields[name], 1)
            form.addRow("Dimensione", sizes)
            anchors = (("left", "sinistra"), ("center", "centro"), ("right", "destra")) if key == "width" else (("top", "alto"), ("middle", "centro"), ("bottom", "basso"))
            self.fields["anchor"] = QComboBox()
            for code, label in anchors:
                self.fields["anchor"].addItem(f"bordo fermo: {label}", code)
            self.fields["anchor"].setCurrentIndex(max(0, self.fields["anchor"].findData(entry.get("anchor"))))
            form.addRow("Ancoraggio", self.fields["anchor"])
            form.addRow(self._hint("In percentuale della dimensione disegnata (100 % = come in modifica)."))
        elif key == "rotation":
            angles = QHBoxLayout()
            self.fields["from"] = _float_spin(entry.get("from", 0), -3600, 3600, 1, 15)
            self.fields["to"] = _float_spin(entry.get("to", 360), -3600, 3600, 1, 15)
            for label, name in (("da", "from"), ("a", "to")):
                angles.addWidget(QLabel(label))
                self.fields[name].setSuffix(" °")
                angles.addWidget(self.fields[name], 1)
            form.addRow("Angolo (orario)", angles)
            center = QHBoxLayout()
            self.fields["cx"] = _float_spin(entry.get("cx", 0.5), 0, 1, 2, 0.05)
            self.fields["cy"] = _float_spin(entry.get("cy", 0.5), 0, 1, 2, 0.05)
            for label, name in (("x", "cx"), ("y", "cy")):
                center.addWidget(QLabel(label))
                center.addWidget(self.fields[name], 1)
            form.addRow("Centro di rotazione", center)
            form.addRow(self._hint("Centro in frazioni del riquadro: 0,5 / 0,5 = centro; 0 / 0 = angolo in alto a sinistra."))
        elif key == "touch":
            self.fields["action"] = QComboBox()
            self.fields["action"].addItem("esegui macro", "macro")
            self.fields["action"].addItem("apri pagina", "page")
            self.fields["target"] = QComboBox()
            self.macros, self.pages = macros, pages
            self.fields["action"].currentIndexChanged.connect(lambda _i: self._fill_targets(None))
            action = "page" if entry.get("page") else "macro"
            self.fields["action"].setCurrentIndex(self.fields["action"].findData(action))
            self._fill_targets(entry.get(action))
            form.addRow("Al click", self.fields["action"])
            form.addRow("", self.fields["target"])
            form.addRow(self._hint("In esercizio l'oggetto diventa cliccabile (cursore a mano)."))
        self.enabled.toggled.connect(self.body.setEnabled)
        self.body.setEnabled(self.enabled.isChecked())

    @staticmethod
    def _hint(text: str) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet("color:#8a949e;")
        return label

    def _fill_targets(self, current: str | None) -> None:
        combo = self.fields["target"]
        combo.clear()
        items = self.macros if self.fields["action"].currentData() == "macro" else self.pages
        for code, name in items.items():
            combo.addItem(f"{name}  ({code})", code)
        if current and combo.findData(current) < 0:
            combo.addItem(f"{current}  (inesistente)", current)
        combo.setCurrentIndex(max(0, combo.findData(current)))

    # soglie di colore
    def _build_levels(self, form: QFormLayout, levels: list[dict[str, Any]]) -> None:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        self.levels = QTableWidget(0, 4)
        self.levels.setHorizontalHeaderLabels(["Da valore", "Riempimento", "Bordo", "Lampeggia"])
        self.levels.verticalHeader().hide()
        header = self.levels.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.levels.setMinimumHeight(150)
        layout.addWidget(self.levels)
        buttons = QHBoxLayout()
        add = QPushButton("+ Soglia")
        add.clicked.connect(lambda: self.add_level())
        remove = QPushButton("Rimuovi")
        remove.clicked.connect(self.remove_level)
        buttons.addWidget(add)
        buttons.addWidget(remove)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        for level in levels:
            self.add_level(level)
        form.addRow(box)
        form.addRow(self._hint("Vale la soglia più alta non superiore al valore del tag (Bool: 0 = FALSE, 1 = TRUE)."
                               " Riempimento o bordo vuoti = quelli normali dell'oggetto."))

    def add_level(self, level: dict[str, Any] | None = None) -> None:
        if level is None:
            values = [self._level_value(r) for r in range(self.levels.rowCount())]
            level = {"value": (max(v for v in values if v is not None) + 1) if any(v is not None for v in values) else 0}
        row = self.levels.rowCount()
        self.levels.insertRow(row)
        self.levels.setCellWidget(row, 0, _number_edit(level.get("value", 0), "0"))
        self.levels.setCellWidget(row, 1, self.ColorEdit(str(level.get("fill") or ""), None))
        self.levels.setCellWidget(row, 2, self.ColorEdit(str(level.get("line") or ""), None))
        blink = QCheckBox()
        blink.setChecked(bool(level.get("blink")))
        cell = QWidget()
        cell_layout = QHBoxLayout(cell)
        cell_layout.setContentsMargins(6, 0, 6, 0)
        cell_layout.addWidget(blink)
        self.levels.setCellWidget(row, 3, cell)
        self.levels.setRowHeight(row, 30)

    def remove_level(self) -> None:
        row = self.levels.currentRow()
        if row < 0:
            row = self.levels.rowCount() - 1
        if row >= 0:
            self.levels.removeRow(row)

    def _level_value(self, row: int) -> float | None:
        try:
            return float(self.levels.cellWidget(row, 0).text().replace(",", "."))
        except ValueError:
            return None

    def value(self) -> dict[str, Any] | None:
        if not self.enabled.isChecked():
            return None
        label = ANIMATION_LABELS[self.key]
        entry: dict[str, Any] = {}
        if self.key != "touch":
            tag = self.tag.currentText().strip()
            if not tag:
                raise ValueError(f"Animazione {label}: scegli il tag")
            if tag not in self.registry and not is_param_ref(tag):
                raise ValueError(f"Animazione {label}: il tag {tag!r} non è presente nella tabella tag")
            entry["tag"] = tag
        if "min" in self.fields:
            entry["min"] = _parse_number(self.fields["min"], f"Animazione {label}, valore da", 0)
            entry["max"] = _parse_number(self.fields["max"], f"Animazione {label}, valore a", 100)
            if entry["min"] == entry["max"]:
                raise ValueError(f"Animazione {label}: i valori «da» e «a» devono essere diversi")
        if self.key == "color":
            levels = []
            for row in range(self.levels.rowCount()):
                number = self._level_value(row)
                if number is None:
                    raise ValueError(f"Animazione {label}: soglia {self.levels.cellWidget(row, 0).text()!r} non valida")
                level: dict[str, Any] = {"value": int(number) if number.is_integer() else number}
                for column, key in ((1, "fill"), (2, "line")):
                    color = self.levels.cellWidget(row, column).text()
                    if color and not QColor(color).isValid():
                        raise ValueError(f"Animazione {label}: colore {color!r} non valido")
                    if color:
                        level[key] = color
                if self.levels.cellWidget(row, 3).findChild(QCheckBox).isChecked():
                    level["blink"] = True
                levels.append(level)
            if not levels:
                raise ValueError(f"Animazione {label}: aggiungi almeno una soglia")
            entry["levels"] = sorted(levels, key=lambda lv: lv["value"])
        elif self.key == "fill":
            entry["direction"] = self.fields["direction"].currentData()
            entry["color"] = self.fields["color"].text() or "#3fa7ff"
        elif self.key in ("x", "y"):
            entry["offset"] = self.fields["offset"].value()
        elif self.key in ("width", "height", "rotation"):
            for name in ("from", "to") + (("cx", "cy") if self.key == "rotation" else ()):
                number = round(self.fields[name].value(), 4)
                entry[name] = int(number) if float(number).is_integer() else number
            if self.key != "rotation":
                entry["anchor"] = self.fields["anchor"].currentData()
        elif self.key == "touch":
            target = self.fields["target"].currentData()
            if not target:
                raise ValueError(f"Animazione {label}: scegli " + ("la macro" if self.fields["action"].currentData() == "macro" else "la pagina"))
            entry[self.fields["action"].currentData()] = target
        return entry


class AnimationsEdit(QTabWidget):
    def __init__(self, anim: Any, registry: TagRegistry, macros: dict[str, str] | None, pages: dict[str, str] | None) -> None:
        super().__init__()
        anim = anim if isinstance(anim, dict) else {}
        self.tabs: dict[str, _AnimationTab] = {}
        for key in ANIMATIONS:
            tab = _AnimationTab(key, anim.get(key), registry, macros or {}, pages or {})
            self.tabs[key] = tab
            self.addTab(tab, "")
            tab.enabled.toggled.connect(lambda _on: self._refresh_titles())
        self.setMinimumHeight(330)
        self._refresh_titles()

    def _refresh_titles(self) -> None:
        for index, (key, tab) in enumerate(self.tabs.items()):
            self.setTabText(index, ("● " if tab.enabled.isChecked() else "") + ANIMATION_LABELS[key])

    def value(self) -> dict[str, Any]:
        result = {}
        for key, tab in self.tabs.items():
            entry = tab.value()
            if entry is not None:
                result[key] = entry
        return result
