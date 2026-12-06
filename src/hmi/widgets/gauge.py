"""Gauge analogico: lancetta e/o arco di riempimento su una scala circolare impostabile.

props:
  min (0), max (100)                      estremi della scala
  major_step                              intervallo delle tacche di misura numerate (vuoto = automatico)
  minor_step                              intervallo delle tacche di divisione (vuoto = 1/5 delle principali)
  scale_decimals                          decimali dei numeri della scala (vuoto = automatico)
  sweep (270)                             ampiezza dell'arco in gradi: 270 classico, 240 tachimetro, 180 semicerchio
  rotation (0)                            rotazione in gradi (positivo = orario); 0 = arco simmetrico, aperto in basso
  style (needle | arc | needle_arc)       lancetta, arco di riempimento o entrambi
  zones                                   fasce colorate sulla scala: "0-60 #2ecc40; 60-80 #f1c40f; 80-100 #e74c3c"
  needle_color, arc_color, track_color, scale_color, background (vuoto = trasparente)
  show_value (true), decimals (1), unit (vuoto = dalla tabella tag)
  pointers: indicatori aggiuntivi, ognuno con tag oppure valore fisso
    [{"tag": "Speed_Setpoint", "label": "Setpoint", "color": "#f5b041", "shape": "triangle"},
     {"value": 1450, "label": "Limite consigliato", "color": "#e74c3c", "shape": "line"}]
    shape: needle (lancetta sottile) | triangle (marcatore sulla scala) | line (tacca lunga) | dot (pallino)

Fuori scala la lancetta si ferma all'estremo; senza valore valido è grigia.
"""

from __future__ import annotations

import math
import re
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPaintEvent, QPen, QPolygonF

from scada_core.models import TagValue

from .base import MUTED_COLOR, STALE_COLOR, TEXT_COLOR, HmiWidget, PropDef, format_number, register_widget
from .trend import nice_step, step_decimals

STYLES = ("needle", "arc", "needle_arc")
POINTER_SHAPES = ("triangle", "needle", "line", "dot")
POINTER_COLORS = ("#f5b041", "#e74c3c", "#2ecc40", "#af7ac5", "#1abc9c", "#ff6f91")
MAX_TICKS = 400
_ZONE = re.compile(r"^\s*(-?[\d.,]+)\s*(?:-|\.\.|÷)\s*(-?[\d.,]+)\s+(\S+)\s*$")


def _number(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return float(raw)
    if raw is None or raw == "":
        return None
    try:
        number = float(str(raw).strip().replace(",", "."))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def parse_zones(text: Any) -> list[tuple[float, float, str]]:
    """'0-60 #2ecc40; 60-80 yellow' -> [(0, 60, '#2ecc40'), (60, 80, 'yellow')]. ValueError se non valido."""
    zones = []
    for part in str(text or "").replace("\n", ";").split(";"):
        if not part.strip():
            continue
        match = _ZONE.match(part)
        if not match:
            raise ValueError(f"fascia {part.strip()!r} non valida (formato: 0-60 #2ecc40)")
        lo, hi = float(match[1].replace(",", ".")), float(match[2].replace(",", "."))
        if not QColor(match[3]).isValid():
            raise ValueError(f"fascia {part.strip()!r}: colore {match[3]!r} non valido")
        zones.append((min(lo, hi), max(lo, hi), match[3]))
    return zones


def normalize_pointers(raw: Any) -> list[dict[str, Any]]:
    """Indicatori aggiuntivi completi di colore e forma; scartati quelli senza tag né valore."""
    pointers: list[dict[str, Any]] = []
    for item in raw or ():
        if not isinstance(item, dict):
            continue
        tag = str(item.get("tag") or "").strip()
        value = _number(item.get("value"))
        if not tag and value is None:
            continue
        shape = str(item.get("shape") or "triangle")
        pointers.append({
            "tag": tag,
            "value": None if tag else value,
            "label": str(item.get("label") or ""),
            "color": str(item.get("color") or POINTER_COLORS[len(pointers) % len(POINTER_COLORS)]),
            "shape": shape if shape in POINTER_SHAPES else "triangle",
        })
    return pointers


def compact_pointer(pointer: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if pointer.get("tag"):
        data["tag"] = pointer["tag"]
    elif pointer.get("value") is not None:
        value = float(pointer["value"])
        data["value"] = int(value) if value.is_integer() else value
    for key in ("label", "color", "shape"):
        if pointer.get(key):
            data[key] = pointer[key]
    return data


def _ticks(lo: float, hi: float, step: float) -> list[float]:
    if step <= 0 or hi <= lo or (hi - lo) / step > MAX_TICKS:
        return []
    first = math.ceil(lo / step - 1e-9)
    values, n = [], first
    while n * step <= hi + step * 1e-9:
        values.append(round(n * step, 10))
        n += 1
    return values


@register_widget
class GaugeWidget(HmiWidget):
    type_name = "gauge"
    display_name = "Gauge"
    default_size = (220, 200)
    tag_kind = "numeric"
    label_caption = "Titolo"
    label_placeholder = "vuoto = nome del tag"
    props_schema = (
        PropDef("min", "Minimo", "float", 0),
        PropDef("max", "Massimo", "float", 100),
        PropDef("major_step", "Tacche di misura ogni", "float", None, help="intervallo delle tacche numerate; vuoto = automatico"),
        PropDef("minor_step", "Tacche di divisione ogni", "float", None, help="vuoto = 1/5 delle tacche di misura; 0 = nessuna"),
        PropDef("scale_decimals", "Decimali della scala", "int", None, help="vuoto = automatico"),
        PropDef("sweep", "Ampiezza arco (°)", "float", 270, help="270 classico, 240 tachimetro, 180 semicerchio, 90 quadrante"),
        PropDef("rotation", "Rotazione (°)", "float", 0, help="0 = arco simmetrico aperto in basso; positivo = orario"),
        PropDef("style", "Indicatore", "choice", "needle", STYLES, help="needle lancetta, arc arco di riempimento, needle_arc entrambi"),
        PropDef("zones", "Fasce colorate", "str", None, help="es. 0-60 #2ecc40; 60-80 #f1c40f; 80-100 #e74c3c"),
        PropDef("needle_color", "Colore lancetta", "color", "#e74c3c"),
        PropDef("arc_color", "Colore arco valore", "color", "#3fa7ff"),
        PropDef("track_color", "Colore fondo scala", "color", "#39424c"),
        PropDef("scale_color", "Colore tacche e numeri", "color", "#c8ced4"),
        PropDef("background", "Sfondo", "color", None, help="vuoto = trasparente"),
        PropDef("show_value", "Mostra valore", "bool", True),
        PropDef("decimals", "Decimali valore", "int", 1),
        PropDef("unit", "Unità", "str", None, help="vuoto = colonna unit della tabella tag"),
        PropDef("pointers", "Indicatori aggiuntivi", "pointers", None, help="setpoint, limiti… da un tag o con valore fisso"),
    )

    def build(self) -> None:
        self.pointers = normalize_pointers(self.prop("pointers"))
        self.pointer_values: dict[str, TagValue | None] = {}
        for pointer in self.pointers:
            name = pointer["tag"]
            if name and name not in self.pointer_values:
                self.pointer_values[name] = None
                self.bus.subscribe(name, self._on_pointer_value)

    def _on_pointer_value(self, value: TagValue) -> None:
        if value.name in self.pointer_values:
            self.pointer_values[value.name] = value
            self.update()

    def detach(self) -> None:
        super().detach()
        for name in self.pointer_values:
            self.bus.unsubscribe(name, self._on_pointer_value)

    # ---- scala ----
    @property
    def range(self) -> tuple[float, float]:
        lo, hi = _number(self.prop("min", 0)), _number(self.prop("max", 100))
        lo = 0.0 if lo is None else lo
        hi = lo + 100 if hi is None or hi <= lo else hi
        return lo, hi

    def steps(self) -> tuple[float, float]:
        lo, hi = self.range
        major = _number(self.prop("major_step"))
        if major is None or major <= 0 or (hi - lo) / major > MAX_TICKS:
            major = nice_step(hi - lo, 6)
        minor = _number(self.prop("minor_step"))
        if minor is None:
            minor = major / 5
        return major, max(0.0, minor)

    @property
    def sweep(self) -> float:
        sweep = _number(self.prop("sweep", 270))
        return max(10.0, min(360.0, 270.0 if sweep is None else sweep))

    def fraction(self, value: float) -> float:
        lo, hi = self.range
        return max(0.0, min(1.0, (value - lo) / (hi - lo)))

    def angle(self, value: float) -> float:
        """Angolo (gradi, antiorario da ore 3) del valore sulla scala."""
        rotation = _number(self.prop("rotation", 0)) or 0.0
        return 90 + self.sweep / 2 - self.fraction(value) * self.sweep - rotation

    def pointer_value(self, pointer: dict[str, Any]) -> float | None:
        if not pointer["tag"]:
            return pointer["value"]
        value = self.pointer_values.get(pointer["tag"])
        if value is None or not value.is_good:
            return None
        return _number(value.value)

    def zones(self) -> list[tuple[float, float, str]]:
        try:
            return parse_zones(self.prop("zones"))
        except ValueError:
            return []

    def config_problem(self) -> str:
        problems = []
        try:
            parse_zones(self.prop("zones"))
        except ValueError as exc:
            problems.append(str(exc))
        missing = [p["tag"] for p in self.pointers if p["tag"] and self.registry is not None and p["tag"] not in self.registry]
        if missing:
            problems.append(f"indicatori con tag non presenti nella tabella tag: {', '.join(missing)}")
        return "\n".join(problems)

    def geometry_for(self, rect: QRectF) -> tuple[QPointF, float]:
        """Centro e raggio che fanno stare arco e mozzo nel rettangolo (un semicerchio usa tutta la larghezza)."""
        start = self.angle(self.range[0])
        angles = [start, start - self.sweep]
        base = math.floor((start - self.sweep) / 90) * 90
        angles += [a for a in range(int(base), int(start) + 1, 90) if start - self.sweep <= a <= start]
        xs = [0.0] + [math.cos(math.radians(a)) for a in angles]
        ys = [0.0] + [-math.sin(math.radians(a)) for a in angles]
        hub = 0.18   # spazio per il mozzo
        x0, x1 = min(min(xs), -hub), max(max(xs), hub)
        bottom = self.value_box()[1] if self.prop("show_value", True) else hub
        y0, y1 = min(min(ys), -hub), max(max(ys), bottom)
        radius = min(rect.width() / (x1 - x0), rect.height() / (y1 - y0))
        center = QPointF(
            rect.left() + (rect.width() - (x1 - x0) * radius) / 2 - x0 * radius,
            rect.top() + (rect.height() - (y1 - y0) * radius) / 2 - y0 * radius,
        )
        return center, radius

    def value_box(self) -> tuple[float, float]:
        """Alto e basso del valore digitale, in raggi sotto il centro: negli archi ampi sta
        nell'apertura in basso, lontano dai numeri della scala; negli altri subito sotto il mozzo."""
        return (0.5, 0.82) if self.sweep >= 200 else (0.14, 0.42)

    # ---- disegno ----
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        background = self.prop("background")
        if background and QColor(background).isValid():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(background))
            painter.drawRoundedRect(QRectF(self.rect()), 6, 6)
        caption_h = 0.0
        if self.caption:
            caption_h = max(12.0, min(18.0, area.height() * 0.09))
            font = QFont(self.font())
            font.setPixelSize(int(caption_h * 0.85))
            painter.setFont(font)
            painter.setPen(QColor(MUTED_COLOR))
            painter.drawText(QRectF(area.left(), area.top(), area.width(), caption_h), int(Qt.AlignmentFlag.AlignCenter), self.caption)
        legend = [p for p in self.pointers if p["label"]]
        legend_h = 0.0
        if legend:
            legend_h = max(11.0, min(15.0, area.height() * 0.07))
        dial = area.adjusted(0, caption_h + 2, 0, -legend_h - (2 if legend else 0))
        if dial.width() < 20 or dial.height() < 20:
            return
        center, radius = self.geometry_for(dial)
        ring = radius * 0.85               # raggio della fascia della scala (fuori restano i marcatori)
        thickness = max(3.0, radius * 0.09)
        lo, hi = self.range
        stale = self.is_stale

        def arc(r: float, a0: float, span: float, color: QColor, width: float) -> None:
            pen = QPen(color, width)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(QRectF(center.x() - r, center.y() - r, 2 * r, 2 * r), int(a0 * 16), int(span * 16))

        def point(a: float, r: float) -> QPointF:
            return QPointF(center.x() + r * math.cos(math.radians(a)), center.y() - r * math.sin(math.radians(a)))

        start = self.angle(lo)
        arc(ring, start, -self.sweep, QColor(self.prop("track_color", "#39424c")), thickness)
        for z_lo, z_hi, color in self.zones():
            a0, a1 = self.angle(max(lo, z_lo)), self.angle(min(hi, z_hi))
            if z_hi > lo and z_lo < hi:
                arc(ring, a0, a1 - a0, QColor(color), thickness)

        style = str(self.prop("style", "needle"))
        number = _number(self.value.value) if self.value is not None else None
        if style in ("arc", "needle_arc") and number is not None:
            a1 = self.angle(number)
            arc(ring, start, a1 - start, QColor(STALE_COLOR if stale else self.prop("arc_color", "#3fa7ff")), thickness)

        # tacche e numeri
        scale_color = QColor(self.prop("scale_color", "#c8ced4"))
        major, minor = self.steps()
        inner = ring - thickness / 2
        majors = _ticks(lo, hi, major)
        painter.setPen(QPen(scale_color, max(1.0, radius * 0.012)))
        for v in _ticks(lo, hi, minor) if minor else ():
            if any(abs(v - m) < minor * 1e-6 for m in majors):
                continue
            a = self.angle(v)
            painter.drawLine(point(a, inner), point(a, inner - radius * 0.06))
        painter.setPen(QPen(scale_color, max(1.5, radius * 0.025)))
        for v in majors:
            a = self.angle(v)
            painter.drawLine(point(a, inner), point(a, inner - radius * 0.12))
        decimals = self.prop("scale_decimals")
        decimals = step_decimals(major) if decimals in (None, "") else int(decimals)
        font = QFont(self.font())
        font.setPixelSize(max(7, int(radius * 0.13)))
        painter.setFont(font)
        painter.setPen(scale_color)
        label_r = inner - radius * 0.27
        box = radius * 0.3
        full_circle = self.sweep >= 359.5
        for v in majors:
            if full_circle and v == majors[-1] and len(majors) > 1 and abs(self.fraction(v) - 1) < 1e-9:
                continue   # su 360° massimo e minimo coincidono
            p = point(self.angle(v), label_r)
            painter.drawText(QRectF(p.x() - box, p.y() - box / 2, 2 * box, box), int(Qt.AlignmentFlag.AlignCenter), format_number(v, decimals))

        # indicatori aggiuntivi (sotto la lancetta principale)
        for pointer in self.pointers:
            value = self.pointer_value(pointer)
            if value is not None:
                self._draw_pointer(painter, pointer, self.angle(value), point, radius, ring, thickness)

        # valore
        if self.prop("show_value", True):
            text = "—" if number is None else f"{format_number(number, int(self.prop('decimals', 1)))} {self.unit}".rstrip()
            font.setPixelSize(max(8, int(radius * 0.2)))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor(STALE_COLOR if stale else TEXT_COLOR))
            top, bottom = self.value_box()
            box_w = radius * (1.2 if self.sweep >= 200 else 2.0)
            painter.drawText(QRectF(center.x() - box_w / 2, center.y() + radius * top, box_w, radius * (bottom - top)),
                             int(Qt.AlignmentFlag.AlignCenter), text)

        # lancetta principale
        if style in ("needle", "needle_arc"):
            a = self.angle(number if number is not None else lo)
            color = QColor(STALE_COLOR if stale else self.prop("needle_color", "#e74c3c"))
            self._needle(painter, center, a, radius * 0.82, max(3.0, radius * 0.07), color)
            painter.setPen(QPen(QColor("#111111"), 1))
            painter.setBrush(QColor("#5a6470"))
            hub = max(3.0, radius * 0.08)
            painter.drawEllipse(center, hub, hub)

        # legenda degli indicatori con etichetta
        if legend:
            font = QFont(self.font())
            font.setPixelSize(int(legend_h * 0.85))
            painter.setFont(font)
            metrics = painter.fontMetrics()
            items = []
            for p in legend:
                value = self.pointer_value(p)
                shown = "—" if value is None else format_number(value, int(self.prop("decimals", 1)))
                items.append((p, f"{p['label']} {shown}"))
            total = sum(metrics.horizontalAdvance(t) + legend_h + 10 for _, t in items) - 10
            x = area.left() + max(0.0, (area.width() - total) / 2)
            y = area.bottom() - legend_h
            for p, text in items:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(p["color"]))
                painter.drawRect(QRectF(x, y + legend_h * 0.25, legend_h * 0.6, legend_h * 0.5))
                x += legend_h * 0.8
                painter.setPen(QColor(TEXT_COLOR))
                width = metrics.horizontalAdvance(text)
                painter.drawText(QRectF(x, y, width + 2, legend_h), int(Qt.AlignmentFlag.AlignVCenter), text)
                x += width + 10

    @staticmethod
    def _needle(painter: QPainter, center: QPointF, angle: float, length: float, width: float, color: QColor) -> None:
        rad = math.radians(angle)
        dx, dy = math.cos(rad), -math.sin(rad)
        nx, ny = -dy, dx
        tail = length * 0.15
        polygon = QPolygonF([
            QPointF(center.x() + dx * length, center.y() + dy * length),
            QPointF(center.x() + nx * width / 2 - dx * tail, center.y() + ny * width / 2 - dy * tail),
            QPointF(center.x() - nx * width / 2 - dx * tail, center.y() - ny * width / 2 - dy * tail),
        ])
        painter.setPen(QPen(color.darker(140), 1))
        painter.setBrush(color)
        painter.drawPolygon(polygon)

    def _draw_pointer(self, painter: QPainter, pointer: dict[str, Any], angle: float, point, radius: float, ring: float, thickness: float) -> None:  # type: ignore[no-untyped-def]
        color = QColor(pointer["color"])
        shape = pointer["shape"]
        if shape == "needle":
            center = point(angle, 0)
            self._needle(painter, center, angle, radius * 0.78, max(2.0, radius * 0.035), color)
        elif shape == "line":
            pen = QPen(color, max(2.0, radius * 0.03))
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            painter.setPen(pen)
            painter.drawLine(point(angle, ring + thickness * 0.9), point(angle, ring - thickness * 1.6))
        elif shape == "dot":
            painter.setPen(QPen(QColor("#111111"), 1))
            painter.setBrush(color)
            size = max(3.0, thickness * 0.75)
            painter.drawEllipse(point(angle, ring), size, size)
        else:  # triangle: marcatore fuori dalla scala che punta verso il centro
            tip = ring + thickness / 2
            size = max(5.0, radius * 0.1)
            spread = math.degrees(size * 0.6 / max(1.0, tip + size))
            path = QPainterPath(point(angle, tip))
            path.lineTo(point(angle - spread, tip + size))
            path.lineTo(point(angle + spread, tip + size))
            path.closeSubpath()
            painter.setPen(QPen(color.darker(150), 1))
            painter.setBrush(color)
            painter.drawPath(path)
