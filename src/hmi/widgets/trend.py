"""Trend di uno o più tag: tempo reale dal bus, storico da MariaDB.

Alla creazione il grafico si riempie con i valori ricevuti dall'avvio dell'HMI e, se c'è uno
storico configurato, con i dati di `tag_log` per l'intervallo scelto. L'operatore cambia
l'intervallo dal menu in alto; passando il mouse sul grafico vede ora e valori in quel punto.

props:
  series:      [{"tag": "Tank_Level", "color": "#1abc9c", "label": "Livello"}, ...]
  span_s:      intervallo iniziale in secondi (default 600)
  y_min/y_max: limiti dell'asse Y (vuoto = automatico)
  history:     carica lo storico da MariaDB (default true)
  show_legend: legenda con valore attuale (default true)
  line_width:  spessore linee (default 1.5)
  background:  colore dell'area del grafico (default #141a1f)
"""

from __future__ import annotations

import math
import time
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QMouseEvent, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from scada_core.models import TagValue

from ..history import Point, history_loader
from .base import MUTED_COLOR, TEXT_COLOR, HmiWidget, PropDef, format_number, register_widget

SPANS = ((60, "1 min"), (300, "5 min"), (600, "10 min"), (1800, "30 min"), (3600, "1 h"), (8 * 3600, "8 h"), (86400, "24 h"))
SERIES_COLORS = ("#3fa7ff", "#f5b041", "#2ecc40", "#e74c3c", "#af7ac5", "#1abc9c", "#ff6f91", "#c8ced4")
TIME_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400)
MAX_POINTS = 60_000  # punti tenuti per serie; oltre si scartano i più vecchi fuori intervallo
HISTORY_POINTS = 1200


def normalize_series(raw: Any) -> list[dict[str, str]]:
    """Accetta ["Tag", ...] oppure [{"tag": ..., "color": ..., "label": ...}, ...]; assegna i colori mancanti."""
    series: list[dict[str, str]] = []
    for item in raw or ():
        entry = {"tag": str(item)} if not isinstance(item, dict) else {k: str(v) for k, v in item.items() if v}
        if not entry.get("tag"):
            continue
        entry.setdefault("color", SERIES_COLORS[len(series) % len(SERIES_COLORS)])
        series.append(entry)
    return series


def nice_step(span: float, target: int = 5) -> float:
    if span <= 0 or not math.isfinite(span):
        return 1.0
    raw = span / target
    magnitude = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if m * magnitude >= raw:
            return m * magnitude
    return 10 * magnitude


def step_decimals(step: float) -> int:
    """Decimali sufficienti a mostrare i multipli di `step` (2.5 -> 1, 0.25 -> 2, 50 -> 0)."""
    for decimals in range(5):
        scaled = step * 10**decimals
        if abs(scaled - round(scaled)) < 1e-6:
            return decimals
    return 4


def to_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


@register_widget
class TrendWidget(HmiWidget):
    type_name = "trend"
    display_name = "Trend"
    default_size = (480, 260)
    default_props = {"series": []}
    tag_kind = "none"
    props_schema = (
        PropDef("series", "Serie", "series", None),
        PropDef("span_s", "Intervallo iniziale [s]", "int", 600, help="modificabile dall'operatore dal menu del trend"),
        PropDef("y_min", "Asse Y minimo", "float", None, help="vuoto = automatico"),
        PropDef("y_max", "Asse Y massimo", "float", None, help="vuoto = automatico"),
        PropDef("history", "Carica storico da MariaDB", "bool", True),
        PropDef("show_legend", "Mostra legenda", "bool", True),
        PropDef("line_width", "Spessore linee", "float", 1.5),
        PropDef("background", "Sfondo grafico", "color", "#141a1f"),
    )

    # ---- costruzione ---------------------------------------------------------
    def build(self) -> None:
        self.series = normalize_series(self.prop("series"))
        self.span = max(10, int(self.prop("span_s", 600)))
        self.data: dict[str, list[Point]] = {s["tag"]: [] for s in self.series}
        self.history_status = ""
        self._covered_from = time.time()  # da quando i dati sono già presenti o richiesti
        self._token = 0
        self._loader = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        header = QHBoxLayout()
        header.setContentsMargins(4, 0, 4, 0)
        self.caption_label = QLabel(self.spec.label, self)
        self.caption_label.setStyleSheet(f"color:{MUTED_COLOR}; font-size:11px;")
        self.status_label = QLabel("", self)
        self.status_label.setStyleSheet("color:#f39c12; font-size:11px;")
        self.span_combo = QComboBox(self)
        self.span_combo.setStyleSheet(
            "QComboBox { background:#262d34; color:#e6e6e6; border:1px solid #39424c; border-radius:3px; padding:0 6px; font-size:11px; }"
        )
        for seconds, text in SPANS:
            self.span_combo.addItem(text, seconds)
        if self.span not in [s for s, _ in SPANS]:
            self.span_combo.addItem(f"{self.span} s", self.span)
        self.span_combo.setCurrentIndex(self.span_combo.findData(self.span))
        self.span_combo.currentIndexChanged.connect(lambda _i: self.set_span(int(self.span_combo.currentData())))
        header.addWidget(self.caption_label)
        header.addStretch(1)
        header.addWidget(self.status_label)
        header.addWidget(self.span_combo)
        layout.addLayout(header)
        self.plot = _TrendPlot(self)
        layout.addWidget(self.plot, 1)

        for entry in self.series:
            name = entry["tag"]
            for value in self.bus.recent(name):
                self._append(name, value)
            self.bus.subscribe(name, self._on_series_value)
        first = [pts[0][0] for pts in self.data.values() if pts]
        self._covered_from = min(first) if first else time.time()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(self._refresh_ms())
        self._request_history()

    def _refresh_ms(self) -> int:
        return int(max(250, min(5000, self.span * 1000 / 600)))

    # ---- dati ------------------------------------------------------------------
    def _append(self, name: str, value: TagValue) -> None:
        points = self.data.setdefault(name, [])
        # un campione «nel futuro» (orologio della sorgente avanti) si disegna adesso, non fuori dal grafico
        t = min(value.timestamp.timestamp(), time.time())
        number = to_number(value.value) if value.is_good else None
        if points and t <= points[-1][0]:
            return  # già presente (es. valore in cache ripetuto all'iscrizione)
        points.append((t, number if number is not None else math.nan))  # NaN = interruzione della linea
        if len(points) > MAX_POINTS:
            keep_from = bisect_left(points, time.time() - self.span * 1.5, key=lambda p: p[0])
            del points[: max(len(points) - MAX_POINTS, min(keep_from, len(points) // 2))]
            self._covered_from = points[0][0] if points else time.time()

    def _on_series_value(self, value: TagValue) -> None:
        self._append(value.name, value)

    def visible_points(self, name: str, t0: float, t1: float) -> list[Point]:
        """Punti in [t0, t1] più l'ultimo prima di t0, da cui parte la linea."""
        points = self.data.get(name, [])
        lo = max(0, bisect_left(points, t0, key=lambda p: p[0]) - 1)
        hi = bisect_right(points, t1, key=lambda p: p[0])
        return points[lo:hi]

    def value_at(self, name: str, t: float) -> float | None:
        points = self.data.get(name, [])
        i = bisect_right(points, t, key=lambda p: p[0]) - 1
        if i < 0 or math.isnan(points[i][1]):
            return None
        return points[i][1]

    def is_step(self, name: str) -> bool:
        if self.registry is None or name not in self.registry:
            return False
        return self.registry.get(name).data_type.is_bool

    def unit_of(self, name: str) -> str:
        if self.registry is None or name not in self.registry:
            return ""
        return str(self.registry.get(name).extra.get("unit", "") or "")

    # ---- storico -------------------------------------------------------------
    def set_span(self, seconds: int) -> None:
        self.span = max(10, int(seconds))
        self._timer.setInterval(self._refresh_ms())
        self._request_history()
        self.plot.update()

    def _request_history(self) -> None:
        provider = self.bus.history
        start = time.time() - self.span
        if not self.series or provider is None or not self.prop("history", True) or start >= self._covered_from - 1:
            return
        end = self._covered_from
        loader = history_loader()
        if self._loader is None:
            loader.finished.connect(self._on_history)
            self._loader = loader
        self._token = loader.request(
            provider,
            [s["tag"] for s in self.series],
            datetime.fromtimestamp(start, timezone.utc),
            datetime.fromtimestamp(end, timezone.utc),
            HISTORY_POINTS,
        )
        self._covered_from = start
        self._set_status("storico…", "caricamento dello storico in corso")

    def _on_history(self, token: int, result: dict[str, list[Point]], error: str) -> None:
        if token != self._token:
            return
        for name, history in result.items():
            current = self.data.setdefault(name, [])
            first = current[0][0] if current else math.inf
            self.data[name] = [p for p in history if p[0] < first] + current
        if error:
            self._set_status("storico non disponibile", error)
        else:
            self._set_status("", "")
        self.plot.update()

    def _set_status(self, text: str, tooltip: str) -> None:
        self.history_status = text
        self.status_label.setText(text)
        self.status_label.setToolTip(tooltip)

    # ---- ciclo di vita ---------------------------------------------------------
    def _tick(self) -> None:
        if self.isVisible():
            self.plot.update()

    def config_problem(self) -> str:
        if self.registry is None:
            return ""
        missing = [s["tag"] for s in self.series if s["tag"] not in self.registry]
        return f"tag non presenti nella tabella tag: {', '.join(missing)}" if missing else ""

    def detach(self) -> None:
        super().detach()
        self._timer.stop()
        for entry in self.series:
            self.bus.unsubscribe(entry["tag"], self._on_series_value)
        if self._loader is not None:
            self._loader.finished.disconnect(self._on_history)
            self._loader = None


class _TrendPlot(QWidget):
    LEFT, RIGHT, TOP, BOTTOM = 52, 10, 6, 20

    def __init__(self, owner: TrendWidget) -> None:
        super().__init__(owner)
        self.owner = owner
        self.hover_x: float | None = None
        self.setMouseTracking(True)
        self.setMinimumHeight(60)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self.hover_x = event.position().x()
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self.hover_x = None
        self.update()

    def plot_rect(self) -> QRectF:
        return QRectF(self.LEFT, self.TOP, max(10, self.width() - self.LEFT - self.RIGHT), max(10, self.height() - self.TOP - self.BOTTOM))

    def y_range(self, visible: dict[str, list[Point]]) -> tuple[float, float]:
        y_min, y_max = self.owner.prop("y_min"), self.owner.prop("y_max")
        values = [v for pts in visible.values() for _, v in pts if not math.isnan(v)]
        lo = float(y_min) if y_min is not None else (min(values) if values else 0.0)
        hi = float(y_max) if y_max is not None else (max(values) if values else 1.0)
        if hi <= lo:
            lo, hi = lo - 1, hi + 1
        elif y_min is None or y_max is None:
            pad = (hi - lo) * 0.06
            lo = lo - pad if y_min is None else lo
            hi = hi + pad if y_max is None else hi
        return lo, hi

    def paintEvent(self, event: QPaintEvent) -> None:
        owner = self.owner
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(owner.prop("background", "#141a1f")))
        area = self.plot_rect()
        t1 = time.time()
        t0 = t1 - owner.span
        visible = {s["tag"]: owner.visible_points(s["tag"], t0, t1) for s in owner.series}
        lo, hi = self.y_range(visible)

        def x_of(t: float) -> float:
            return area.left() + (t - t0) / (t1 - t0) * area.width()

        def y_of(v: float) -> float:
            return area.bottom() - (v - lo) / (hi - lo) * area.height()

        font = painter.font()
        font.setPixelSize(10)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        grid_pen = QPen(QColor(255, 255, 255, 22), 1)
        label_color = QColor(MUTED_COLOR)

        # asse Y
        step = nice_step(hi - lo, max(2, int(area.height() / 40)))
        decimals = step_decimals(step)
        tick = math.ceil(lo / step) * step
        while tick <= hi + step * 1e-9:
            y = y_of(tick)
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            painter.setPen(label_color)
            painter.drawText(QRectF(0, y - 7, self.LEFT - 5, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, format_number(tick, decimals))
            tick += step

        # asse dei tempi (ora locale, tacche allineate all'orologio)
        offset = datetime.now().astimezone().utcoffset()
        tz = offset.total_seconds() if offset else 0.0
        target = max(2, int(area.width() / 90))
        t_step = next((s for s in TIME_STEPS if owner.span / s <= target), TIME_STEPS[-1])
        fmt = "%H:%M:%S" if t_step < 60 else ("%d/%m %H:%M" if owner.span >= 86400 else "%H:%M")
        tick = math.ceil((t0 + tz) / t_step) * t_step - tz
        while tick <= t1:
            x = x_of(tick)
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            painter.setPen(label_color)
            text = datetime.fromtimestamp(tick).strftime(fmt)
            width = metrics.horizontalAdvance(text)
            painter.drawText(QRectF(x - width / 2 - 2, area.bottom() + 3, width + 4, 14), Qt.AlignmentFlag.AlignCenter, text)
            tick += t_step

        painter.setPen(QPen(QColor("#39424c"), 1))
        painter.drawRect(area)

        if not owner.series:
            painter.setPen(label_color)
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, "Nessuna serie: aggiungi i tag dalle proprietà")
            return

        if not any(visible.values()):
            painter.setPen(label_color)
            text = "storico in caricamento…" if owner.history_status == "storico…" else "Nessun dato nell'intervallo: in attesa dei valori"
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, text)

        # serie
        painter.save()
        painter.setClipRect(area.adjusted(-1, -1, 1, 1))
        width = float(owner.prop("line_width", 1.5))
        for entry in owner.series:
            points = visible[entry["tag"]]
            if not points:
                continue
            path = self._path(points, x_of, y_of, owner.is_step(entry["tag"]), t1, area.width())
            painter.setPen(QPen(QColor(entry["color"]), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(path)
        painter.restore()

        if owner.prop("show_legend", True):
            self._legend(painter, area, metrics, None)
        if self.hover_x is not None and area.left() <= self.hover_x <= area.right():
            t = t0 + (self.hover_x - area.left()) / area.width() * (t1 - t0)
            painter.setPen(QPen(QColor(255, 255, 255, 90), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(self.hover_x, area.top()), QPointF(self.hover_x, area.bottom()))
            self._legend(painter, area, metrics, t)

    @staticmethod
    def _path(points: list[Point], x_of, y_of, step: bool, now: float, pixels: float) -> QPainterPath:  # type: ignore[no-untyped-def]
        # Molti più punti che pixel: per ogni colonna si tengono primo, minimo, massimo e ultimo.
        if len(points) > pixels * 4:
            points = _decimate(points, x_of, int(pixels))
        path = QPainterPath()
        pen_down = False
        last_y = None
        for t, v in points:
            if math.isnan(v):
                pen_down = False
                last_y = None
                continue
            x, y = x_of(t), y_of(v)
            if not pen_down:
                path.moveTo(x, y)
                pen_down = True
            else:
                if step and last_y is not None:
                    path.lineTo(x, last_y)
                path.lineTo(x, y)
            last_y = y
        if pen_down and last_y is not None and not math.isnan(points[-1][1]):
            path.lineTo(x_of(now), last_y)  # il valore resta valido fino al prossimo cambiamento
        return path

    def _legend(self, painter: QPainter, area: QRectF, metrics: QFontMetrics, at: float | None) -> None:
        owner = self.owner
        lines = []
        if at is not None:
            lines.append((None, datetime.fromtimestamp(at).strftime("%d/%m %H:%M:%S")))
        for entry in owner.series:
            name = entry["tag"]
            if at is None:
                last = owner.bus.last_value(name)
                number = to_number(last.value) if last is not None and last.is_good else None
            else:
                number = owner.value_at(name, at)
            decimals = 0 if owner.is_step(name) else 2
            value = format_number(number, decimals) if number is not None else "—"
            lines.append((entry["color"], f"{entry.get('label') or name}  {value} {owner.unit_of(name)}".rstrip()))
        line_h = metrics.height() + 2
        box_w = max(metrics.horizontalAdvance(text) for _, text in lines) + 22
        box = QRectF(area.left() + 6, area.top() + 6, box_w, line_h * len(lines) + 6)
        if at is not None and self.hover_x is not None and self.hover_x + 12 + box_w < area.right():
            box.moveLeft(self.hover_x + 12)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(20, 26, 31, 210))
        painter.drawRoundedRect(box, 3, 3)
        y = box.top() + 3
        for color, text in lines:
            if color is not None:
                painter.fillRect(QRectF(box.left() + 6, y + line_h / 2 - 2, 10, 3), QColor(color))
            painter.setPen(QColor(TEXT_COLOR))
            painter.drawText(QRectF(box.left() + 20, y, box_w - 20, line_h), Qt.AlignmentFlag.AlignVCenter, text)
            y += line_h


def _decimate(points: list[Point], x_of, columns: int) -> list[Point]:  # type: ignore[no-untyped-def]
    out: list[Point] = []
    bucket: list[Point] = []
    current = None
    for p in points:
        col = int(x_of(p[0]))
        if col != current and bucket:
            out.extend(_reduce(bucket))
            bucket = []
        current = col
        bucket.append(p)
    if bucket:
        out.extend(_reduce(bucket))
    return out


def _reduce(bucket: list[Point]) -> list[Point]:
    """Primo, minimo, massimo e ultimo punto della colonna; un'interruzione (NaN) resta visibile."""
    if len(bucket) <= 4:
        return bucket
    keep = {bucket[0], bucket[-1]}
    gaps = [p for p in bucket if math.isnan(p[1])]
    if gaps:
        keep.add(gaps[0])
    finite = [p for p in bucket if not math.isnan(p[1])]
    if finite:
        keep.add(min(finite, key=lambda p: p[1]))
        keep.add(max(finite, key=lambda p: p[1]))
    return sorted(keep, key=lambda p: p[0])
