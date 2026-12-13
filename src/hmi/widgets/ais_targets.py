"""Bersagli AIS: radar e/o elenco dei bersagli, dal tag String con indirizzo `AIS.targets`
(driver NMEA 0183 o NMEA 2000).

Radar centrato sulla nave propria, con cerchi di distanza, nord in alto o prua in alto e il
vettore di rotta di ogni bersaglio (spazio percorso in `vector_min` minuti). Elenco ordinato con
prima i bersagli pericolosi (CPA sotto `cpa_alarm_nm` entro `tcpa_alarm_min` minuti, in rosso),
poi per distanza. Toccando un bersaglio (sul radar o nell'elenco) se ne vedono i dettagli;
+ e − cambiano la portata del radar.

props: view (radar+elenco | radar | elenco), range_nm (6), orientation (nord | prua),
       cpa_alarm_nm (0.5), tcpa_alarm_min (15), vector_min (6), show_names (true), font_size (11)
"""

from __future__ import annotations

import json
import math
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPaintEvent, QPen, QPolygonF

from scada_core.models import TagDefinition, TagValue

from .base import MUTED_COLOR, STALE_COLOR, TEXT_COLOR, HmiWidget, PropDef, register_widget

RANGES = (0.25, 0.5, 1, 1.5, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48)
DANGER = "#e74c3c"
NORMAL = "#2ecc71"
CLASS_B = "#3fa7ff"
ATON = "#f1c40f"
SELECTED = "#f5b041"
BACKGROUND = "#0d1418"


def nice_range(value: float) -> int:
    """Indice in RANGES della portata più vicina a `value`."""
    return min(range(len(RANGES)), key=lambda i: abs(RANGES[i] - value))


def parse_targets(value: Any) -> tuple[dict[str, Any] | None, list[dict[str, Any]], int, str]:
    """(nave propria, bersagli, totale, errore) dal valore del tag."""
    if value is None:
        return None, [], 0, "in attesa dei dati AIS"
    try:
        data = json.loads(value) if isinstance(value, str) else value
        own = data.get("own")
        targets = [t for t in data.get("targets", []) if isinstance(t, dict) and "mmsi" in t]
        return own if isinstance(own, dict) else None, targets, int(data.get("total", len(targets))), ""
    except (TypeError, ValueError, AttributeError):
        return None, [], 0, "dati AIS non validi: collegare un tag String con indirizzo AIS.targets"


def is_danger(target: dict[str, Any], cpa_nm: float, tcpa_min: float) -> bool:
    cpa, tcpa = target.get("cpa"), target.get("tcpa")
    return cpa is not None and tcpa is not None and 0 <= tcpa <= tcpa_min and cpa <= cpa_nm


def sort_targets(targets: list[dict[str, Any]], cpa_nm: float, tcpa_min: float) -> list[dict[str, Any]]:
    return sorted(targets, key=lambda t: (not is_danger(t, cpa_nm, tcpa_min), t.get("dist", math.inf)))


def format_latlon(value: float | None, positive: str, negative: str) -> str:
    if value is None:
        return "—"
    degrees = int(abs(value))
    minutes = (abs(value) - degrees) * 60
    return f"{degrees}°{minutes:06.3f}'{positive if value >= 0 else negative}".replace(".", ",")


def _num(value: Any, decimals: int, unit: str = "") -> str:
    if value is None:
        return "—"
    return f"{value:.{decimals}f}".replace(".", ",") + (f" {unit}" if unit else "")


def target_label(target: dict[str, Any]) -> str:
    return str(target.get("name") or target.get("mmsi"))


def detail_lines(target: dict[str, Any]) -> list[str]:
    """Righe di dettaglio di un bersaglio (anche per l'accesso remoto, che usa lo stesso testo)."""
    kind = " · ".join(x for x in (f"classe {target.get('cls', '?')}", target.get("type_text"), target.get("status_text")) if x)
    lines = [f"{target_label(target)}  (MMSI {target['mmsi']}" + (f", {target['callsign']}" if target.get("callsign") else "") + ")",
             kind,
             f"{format_latlon(target.get('lat'), 'N', 'S')}  {format_latlon(target.get('lon'), 'E', 'W')}",
             f"SOG {_num(target.get('sog'), 1, 'kn')}   COG {_num(target.get('cog'), 0, '°')}   prua {_num(target.get('hdg'), 0, '°')}",
             f"distanza {_num(target.get('dist'), 2, 'nm')}   rilevamento {_num(target.get('brg'), 0, '°')}",
             f"CPA {_num(target.get('cpa'), 2, 'nm')}   TCPA {_num(target.get('tcpa'), 1, 'min')}"]
    size = " × ".join(_num(target.get(k), 0, "") for k in ("len", "beam") if target.get(k))
    extra = "  ".join(x for x in ((f"{size} m" if size else ""), (f"→ {target['dest']}" if target.get("dest") else "")) if x)
    if extra:
        lines.append(extra)
    return lines


@register_widget
class AisTargetsWidget(HmiWidget):
    type_name = "ais_targets"
    display_name = "Bersagli AIS"
    default_size = (680, 400)
    tag_kind = "any"
    label_placeholder = "es. Traffico AIS"
    props_schema = (
        PropDef("view", "Vista", "choice", "radar+elenco", ("radar+elenco", "radar", "elenco")),
        PropDef("range_nm", "Portata radar [nm]", "float", 6.0, help="si cambia in esercizio con + e −"),
        PropDef("orientation", "Orientamento radar", "choice", "nord", ("nord", "prua"),
                help="nord in alto, oppure prua (o rotta) della nave propria in alto"),
        PropDef("cpa_alarm_nm", "CPA di allarme [nm]", "float", 0.5, help="bersagli più vicini di così al CPA: in rosso"),
        PropDef("tcpa_alarm_min", "TCPA di allarme [min]", "float", 15.0, help="…se il CPA avviene entro questi minuti"),
        PropDef("vector_min", "Vettore di rotta [min]", "int", 6, help="linea di rotta lunga quanto lo spazio percorso in… (0 = nessuna)"),
        PropDef("show_names", "Nomi sul radar", "bool", True),
        PropDef("font_size", "Dimensione carattere", "int", 11),
    )

    def build(self) -> None:
        self.own: dict[str, Any] | None = None
        self.targets: list[dict[str, Any]] = []
        self.total = 0
        self.error = "in attesa dei dati AIS"
        self.selected_mmsi: int | None = None
        self.range_index = nice_range(float(self.prop("range_nm", 6.0) or 6.0))
        self._hits: list[tuple[QPointF, int]] = []
        self._rows: list[tuple[QRectF, int]] = []
        self._zoom: dict[str, QRectF] = {}

    @classmethod
    def tag_problem(cls, tag: TagDefinition | None) -> str:
        if tag is None:
            return ""
        if tag.node_id.strip().upper() != "AIS.TARGETS":
            return f"Bersagli AIS si aspetta un tag con indirizzo AIS.targets (driver NMEA), {tag.name} ha {tag.node_id!r}"
        if not tag.data_type.value == "String":
            return f"il tag {tag.name} deve essere di tipo String"
        return ""

    # ---- dati ----
    @property
    def range_nm(self) -> float:
        return float(RANGES[self.range_index])

    @property
    def cpa_alarm(self) -> float:
        return float(self.prop("cpa_alarm_nm", 0.5) or 0)

    @property
    def tcpa_alarm(self) -> float:
        return float(self.prop("tcpa_alarm_min", 15.0) or 0)

    def on_value(self, value: TagValue) -> None:
        self.own, self.targets, self.total, self.error = parse_targets(value.value)
        if self.selected_mmsi is not None and all(t["mmsi"] != self.selected_mmsi for t in self.targets):
            self.selected_mmsi = None

    def danger(self, target: dict[str, Any]) -> bool:
        return is_danger(target, self.cpa_alarm, self.tcpa_alarm)

    def selected_target(self) -> dict[str, Any] | None:
        return next((t for t in self.targets if t["mmsi"] == self.selected_mmsi), None)

    # ---- geometria ----
    def areas(self) -> tuple[QRectF, QRectF | None, QRectF | None]:
        """(didascalia, radar, elenco)."""
        caption_h = 18.0 if self.caption else 0.0
        body = QRectF(0, caption_h, self.width(), self.height() - caption_h)
        view = str(self.prop("view", "radar+elenco"))
        if view == "radar":
            return QRectF(0, 0, self.width(), caption_h), body, None
        if view == "elenco":
            return QRectF(0, 0, self.width(), caption_h), None, body
        side = min(body.height(), body.width() * 0.55)
        radar = QRectF(body.left(), body.top(), side, side)
        return QRectF(0, 0, self.width(), caption_h), radar, QRectF(radar.right() + 8, body.top(), body.width() - side - 8, body.height())

    def rotation(self) -> float:
        if str(self.prop("orientation", "nord")) != "prua" or not self.own:
            return 0.0
        return float(self.own.get("hdg", self.own.get("cog", 0.0)) or 0.0)

    def target_point(self, center: QPointF, scale: float, target: dict[str, Any]) -> QPointF | None:
        if target.get("dist") is None or target.get("brg") is None:
            return None
        angle = math.radians(target["brg"] - self.rotation())
        return QPointF(center.x() + target["dist"] * scale * math.sin(angle), center.y() - target["dist"] * scale * math.cos(angle))

    # ---- interazione ----
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.edit_mode or event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        pos = event.position()
        for name, rect in self._zoom.items():
            if rect.contains(pos):
                step = -1 if name == "+" else 1
                self.range_index = min(len(RANGES) - 1, max(0, self.range_index + step))
                self.update()
                return event.accept()
        best = min(self._hits, key=lambda h: math.hypot(h[0].x() - pos.x(), h[0].y() - pos.y()), default=None)
        if best is not None and math.hypot(best[0].x() - pos.x(), best[0].y() - pos.y()) <= 16:
            self.select_target(best[1])
            return event.accept()
        for rect, mmsi in self._rows:
            if rect.contains(pos):
                self.select_target(mmsi)
                return event.accept()
        self.select_target(None)
        event.accept()

    def select_target(self, mmsi: int | None) -> None:
        self.selected_mmsi = None if mmsi == self.selected_mmsi else mmsi
        self.update()

    # ---- disegno ----
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont(self.font())
        font.setPixelSize(max(7, int(self.prop("font_size", 11) or 11)))
        painter.setFont(font)
        caption, radar, listing = self.areas()
        if self.caption:
            painter.setPen(QColor(MUTED_COLOR))
            painter.drawText(caption, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.caption)
            count = f"{self.total} bersagli" if not self.error else ""
            painter.drawText(caption, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, count)
        self._hits, self._rows, self._zoom = [], [], {}
        if radar is not None:
            self.paint_radar(painter, radar)
        if listing is not None:
            self.paint_list(painter, listing)

    def paint_radar(self, painter: QPainter, area: QRectF) -> None:
        side = min(area.width(), area.height())
        square = QRectF(area.left() + (area.width() - side) / 2, area.top() + (area.height() - side) / 2, side, side)
        painter.setPen(QPen(QColor("#39424c"), 1))
        painter.setBrush(QColor(BACKGROUND))
        painter.drawRoundedRect(square, 4, 4)
        center = square.center()
        radius = side / 2 - 14
        scale = radius / self.range_nm
        stale = self.is_stale or bool(self.error)
        rotation = self.rotation()
        # cerchi di distanza
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for i in (1, 2, 3):
            r = radius * i / 3
            painter.setPen(QPen(QColor("#2a3640"), 1, Qt.PenStyle.DashLine if i < 3 else Qt.PenStyle.SolidLine))
            painter.drawEllipse(center, r, r)
            painter.setPen(QColor("#56606b"))
            label = f"{self.range_nm * i / 3:g}".replace(".", ",")
            painter.drawText(QPointF(center.x() + r * 0.71 + 3, center.y() + r * 0.71 + 12), label)   # in basso a destra
        # nord
        north = math.radians(-rotation)
        tip = QPointF(center.x() + (radius + 7) * math.sin(north), center.y() - (radius + 7) * math.cos(north))
        painter.setPen(QColor(MUTED_COLOR))
        painter.drawText(QRectF(tip.x() - 8, tip.y() - 8, 16, 16), Qt.AlignmentFlag.AlignCenter, "N")
        # nave propria
        if self.own:
            own_course = self.own.get("hdg", self.own.get("cog"))
            if own_course is not None:
                a = math.radians(own_course - rotation)
                painter.setPen(QPen(QColor("#8a949e"), 1))
                painter.drawLine(center, QPointF(center.x() + radius * math.sin(a), center.y() - radius * math.cos(a)))
            self._ship(painter, center, own_course or 0.0, rotation, QColor("#ffffff"), 9)
        # bersagli
        vector_min = max(0, int(self.prop("vector_min", 6) or 0))
        names = bool(self.prop("show_names", True))
        for target in reversed(sort_targets(self.targets, self.cpa_alarm, self.tcpa_alarm)):
            point = self.target_point(center, scale, target)
            if point is None or target["dist"] > self.range_nm:
                continue
            self._hits.append((point, target["mmsi"]))
            color = QColor(STALE_COLOR if stale else DANGER if self.danger(target) else
                           ATON if target.get("cls") in ("AtoN", "base") else CLASS_B if target.get("cls") == "B" else NORMAL)
            course = target.get("hdg", target.get("cog"))
            if vector_min and target.get("sog") and target.get("cog") is not None:
                length = target["sog"] * vector_min / 60 * scale
                a = math.radians(target["cog"] - rotation)
                painter.setPen(QPen(color, 1.5))
                painter.drawLine(point, QPointF(point.x() + length * math.sin(a), point.y() - length * math.cos(a)))
            if target.get("cls") in ("AtoN", "base"):
                painter.setPen(QPen(color, 1.5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolygon(QPolygonF([point + QPointF(0, -6), point + QPointF(6, 0), point + QPointF(0, 6), point + QPointF(-6, 0)]))
            elif course is None or (target.get("sog") or 0) < 0.5 and target.get("hdg") is None:
                painter.setPen(QPen(color, 1.5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(point, 5, 5)
            else:
                self._ship(painter, point, course, rotation, color, 7 if target.get("cls") == "B" else 8, filled=False)
            if target["mmsi"] == self.selected_mmsi:
                painter.setPen(QPen(QColor(SELECTED), 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(QRectF(point.x() - 11, point.y() - 11, 22, 22))
            if names and target.get("name"):
                painter.setPen(QColor(TEXT_COLOR if not stale else STALE_COLOR))
                painter.drawText(point + QPointF(9, 4), target["name"])
        # portata e zoom
        painter.setPen(QColor(MUTED_COLOR))
        painter.drawText(QRectF(square.left() + 6, square.bottom() - 20, 120, 16),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{self.range_nm:g} nm".replace(".", ","))
        size = max(24.0, min(34.0, side / 9))
        for i, name in enumerate(("+", "−")):
            rect = QRectF(square.right() - (size + 4) * (2 - i), square.top() + 4, size, size)
            self._zoom[name] = rect
            painter.setPen(QPen(QColor("#56606b"), 1))
            painter.setBrush(QColor("#2b333b"))
            painter.drawRoundedRect(rect, 3, 3)
            painter.setPen(QColor(TEXT_COLOR))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, name)
        message = self.error or ("" if self.own else "posizione propria non disponibile")
        if message:
            painter.setPen(QColor(MUTED_COLOR))
            painter.drawText(square.adjusted(10, 0, -10, -40), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom
                             | Qt.TextFlag.TextWordWrap, message)
        selected = self.selected_target()
        if selected is not None and str(self.prop("view", "radar+elenco")) == "radar":
            self.paint_details(painter, square.adjusted(6, 0, -6, -26), selected, bottom=True)

    def _ship(self, painter: QPainter, point: QPointF, course: float, rotation: float, color: QColor, size: float,
              filled: bool = True) -> None:
        a = math.radians(course - rotation)
        sin, cos = math.sin(a), math.cos(a)

        def rotate(x: float, y: float) -> QPointF:
            return QPointF(point.x() + x * cos - y * sin, point.y() + x * sin + y * cos)

        path = QPainterPath()
        path.addPolygon(QPolygonF([rotate(0, -size * 1.6), rotate(size * 0.55, size * 0.9), rotate(0, size * 0.5), rotate(-size * 0.55, size * 0.9)]))
        path.closeSubpath()
        painter.setPen(QPen(color, 1.5))
        painter.setBrush(color if filled else QColor(color.red(), color.green(), color.blue(), 60))
        painter.drawPath(path)

    def paint_list(self, painter: QPainter, area: QRectF) -> None:
        metrics = painter.fontMetrics()
        line = metrics.height() + 6
        selected = self.selected_target()
        details_h = (line - 4) * 7 + 12 if selected is not None else 0
        table = QRectF(area.left(), area.top(), area.width(), area.height() - details_h)
        columns = (("Nome", 0.31, "left"), ("Dist", 0.13, "right"), ("Rlv", 0.14, "right"), ("SOG", 0.12, "right"),
                   ("CPA", 0.14, "right"), ("TCPA", 0.16, "right"))
        painter.setPen(QColor(MUTED_COLOR))
        x = table.left()
        for title, share, align in columns:
            width = table.width() * share
            flag = Qt.AlignmentFlag.AlignLeft if align == "left" else Qt.AlignmentFlag.AlignRight
            painter.drawText(QRectF(x + 3, table.top(), width - 6, line), flag | Qt.AlignmentFlag.AlignVCenter, title)
            x += width
        painter.setPen(QPen(QColor("#39424c"), 1))
        painter.drawLine(QPointF(table.left(), table.top() + line), QPointF(table.right(), table.top() + line))
        y = table.top() + line + 2
        stale = self.is_stale or bool(self.error)
        rows = sort_targets(self.targets, self.cpa_alarm, self.tcpa_alarm)
        shown = 0
        for target in rows:
            if y + line > table.bottom():
                break
            rect = QRectF(table.left(), y, table.width(), line)
            self._rows.append((rect, target["mmsi"]))
            if target["mmsi"] == self.selected_mmsi:
                painter.fillRect(rect, QColor(245, 176, 65, 60))
            elif shown % 2:
                painter.fillRect(rect, QColor(255, 255, 255, 10))
            danger = self.danger(target)
            painter.setPen(QColor(STALE_COLOR if stale else DANGER if danger else TEXT_COLOR))
            cells = (target_label(target), _num(target.get("dist"), 2), _num(target.get("brg"), 0, "°"),
                     _num(target.get("sog"), 1), _num(target.get("cpa"), 2),
                     _num(target.get("tcpa"), 1) if target.get("tcpa") is None or target["tcpa"] >= 0 else "—")
            x = table.left()
            for (title, share, align), text in zip(columns, cells):
                width = table.width() * share
                flag = Qt.AlignmentFlag.AlignLeft if align == "left" else Qt.AlignmentFlag.AlignRight
                shown_text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(width - 6))
                painter.drawText(QRectF(x + 3, y, width - 6, line), flag | Qt.AlignmentFlag.AlignVCenter, shown_text)
                x += width
            y += line
            shown += 1
        if not rows:
            painter.setPen(QColor(MUTED_COLOR))
            painter.drawText(QRectF(table.left(), y, table.width(), line * 2), Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
                             self.error or "nessun bersaglio")
        elif shown < len(rows):
            painter.setPen(QColor(MUTED_COLOR))
            painter.drawText(QRectF(table.left(), y, table.width() - 4, line), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             f"… altri {len(rows) - shown}")
        if selected is not None:
            self.paint_details(painter, QRectF(area.left(), area.bottom() - details_h, area.width(), details_h), selected)

    def paint_details(self, painter: QPainter, area: QRectF, target: dict[str, Any], bottom: bool = False) -> None:
        lines = detail_lines(target)
        line = painter.fontMetrics().height() + 2
        height = line * len(lines) + 10
        box = QRectF(area.left(), area.bottom() - height if bottom else area.top(), area.width(), height)
        painter.setPen(QPen(QColor(SELECTED), 1))
        painter.setBrush(QColor(20, 26, 31, 230))
        painter.drawRoundedRect(box, 4, 4)
        for i, text in enumerate(lines):
            painter.setPen(QColor(DANGER if i == 5 and self.danger(target) else TEXT_COLOR if i == 0 else MUTED_COLOR if i == 1 else TEXT_COLOR))
            if i == 0:
                bold = QFont(painter.font())
                bold.setBold(True)
                painter.setFont(bold)
            rect = QRectF(box.left() + 8, box.top() + 5 + i * line, box.width() - 16, line)
            painter.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(rect.width())))
            if i == 0:
                bold.setBold(False)
                painter.setFont(bold)
