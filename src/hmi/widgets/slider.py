"""Slider (potenziometro lineare) e manopola (potenziometro rotativo) per impostare un valore.

Pensati per i pannelli touch: si trascina **relativamente** (il cursore si sposta di quanto si
muove il dito, non salta dove si tocca), così un tocco involontario non cambia il valore.
Lo slider si trascina lungo il suo asse; la manopola girando attorno al centro (o in verticale).
Il valore si scrive **al rilascio** (default) o, con «Scrittura continua», anche durante il
trascinamento, al massimo ogni 250 ms. Con «Chiedi conferma» il rilascio chiede prima conferma.
Tastiera: frecce = ± passo, PagSu/PagGiù = ± 10 passi, Home/Fine = minimo/massimo.

props comuni: min (0), max (100), step (1), decimals (0), unit, color (#3fa7ff),
              show_value (true), font_size (14), write_mode (release | continuous), confirm (false),
              ticks (numero di divisioni, 0 = nessuna)
slider:       orientation (horizontal | vertical)
manopola:     sweep (angolo, 270)
"""

from __future__ import annotations

import math
import time
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QMessageBox

from scada_core.errors import TagValueError
from scada_core.models import TagValue, coerce_value

from .base import MUTED_COLOR, STALE_COLOR, TEXT_COLOR, HmiWidget, PropDef, format_number, register_widget

CONTINUOUS_MS = 250
TRACK = "#141a1f"
TRACK_BORDER = "#39424c"


def slider_limits(props: dict[str, Any]) -> tuple[float, float, float]:
    """(min, max, passo) validi da props: anche per il server dell'accesso remoto."""
    try:
        lo = float(props.get("min", 0) if props.get("min") not in (None, "") else 0)
        hi = float(props.get("max", 100) if props.get("max") not in (None, "") else 100)
        step = abs(float(props.get("step", 1) or 0))
    except (TypeError, ValueError):
        lo, hi, step = 0.0, 100.0, 1.0
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        lo, hi = 0.0, 100.0
    if not math.isfinite(step) or step <= 0 or step > hi - lo:
        step = 0.0                          # 0 = continuo (nessun arrotondamento)
    return lo, hi, step


def snap(value: float, props: dict[str, Any]) -> float:
    """Valore limitato a min/max e arrotondato al passo (a partire dal minimo)."""
    lo, hi, step = slider_limits(props)
    value = min(max(value, lo), hi)
    if step:
        value = lo + round((value - lo) / step) * step
        value = min(max(round(value, 9), lo), hi)
    return value


class _PotentiometerBase(HmiWidget):
    tag_kind = "numeric"
    needs_writable = True
    common_schema = (
        PropDef("min", "Minimo", "float", 0),
        PropDef("max", "Massimo", "float", 100),
        PropDef("step", "Passo", "float", 1, help="0 = nessun arrotondamento"),
        PropDef("decimals", "Decimali", "int", 0, help="ignorato per i tag interi"),
        PropDef("unit", "Unità", "str", None, help="vuoto = colonna unit della tabella tag"),
        PropDef("color", "Colore", "color", "#3fa7ff"),
        PropDef("show_value", "Mostra valore", "bool", True),
        PropDef("font_size", "Dimensione carattere", "int", 14, help="valore [px]"),
        PropDef("ticks", "Divisioni", "int", 10, help="tacche della scala; 0 = nessuna"),
        PropDef("write_mode", "Scrittura", "choice", "release", ("release", "continuous"),
                help="release = al rilascio; continuous = anche mentre si trascina (max ogni 250 ms)"),
        PropDef("confirm", "Chiedi conferma", "bool", False, help="al rilascio chiede conferma prima di scrivere"),
    )

    def build(self) -> None:
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.dragging = False
        self.preview: float | None = None   # valore mostrato mentre si trascina / attende conferma
        self._last_sent = 0.0
        self._press_value = 0.0

    # ---- valori ----
    @property
    def limits(self) -> tuple[float, float, float]:
        return slider_limits(self.spec.props)

    @property
    def decimals(self) -> int:
        if self.tag is not None and self.tag.data_type.is_integer:
            return 0
        return max(0, int(self.prop("decimals", 0) or 0))

    @property
    def current(self) -> float | None:
        """Valore del tag (numero) o None se non noto."""
        if self.value is None or not isinstance(self.value.value, (int, float)) or isinstance(self.value.value, bool):
            return None
        return float(self.value.value)

    @property
    def shown(self) -> float | None:
        return self.preview if self.preview is not None else self.current

    def fraction(self, value: float | None) -> float:
        lo, hi, _step = self.limits
        if value is None:
            return 0.0
        return max(0.0, min(1.0, (value - lo) / (hi - lo)))

    def value_text(self, value: float | None) -> str:
        if value is None:
            return "—"
        return f"{format_number(value, self.decimals)} {self.unit}".rstrip()

    @property
    def interactive(self) -> bool:
        return self.can_write and self.isEnabled()

    # ---- scrittura ----
    def coerce(self, number: float) -> Any:
        value = snap(number, self.spec.props)
        if self.tag is not None:
            return coerce_value(self.tag.data_type, value)
        return value

    def commit(self, number: float, *, confirm: bool | None = None) -> bool:
        """Scrive il valore (limitato e arrotondato al passo). True se scritto."""
        if not self.can_write:
            return False
        try:
            value = self.coerce(number)
        except TagValueError:
            return False
        ask = self.prop("confirm", False) if confirm is None else confirm
        if ask and not self.ask_confirm(value):
            self.preview = None
            self.update()
            return False
        self.write(value)
        self.preview = float(value)        # resta finché il PLC non conferma il nuovo valore
        self.update()
        return True

    def ask_confirm(self, value: Any) -> bool:
        name = self.caption or self.spec.tag or "valore"
        answer = QMessageBox.question(self.dialog_parent(), "Conferma",
                                      f"Impostare {name} a {self.value_text(float(value))}?")
        return answer == QMessageBox.StandardButton.Yes

    def on_value(self, value: TagValue) -> None:
        if not self.dragging:
            self.preview = None

    # ---- trascinamento (relativo) ----
    def drag_delta(self, start: QPointF, pos: QPointF) -> float:
        """Variazione di valore per lo spostamento da `start` a `pos` (sottoclassi)."""
        raise NotImplementedError

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self.interactive:
            return super().mousePressEvent(event)
        self.setFocus()
        lo, _hi, _step = self.limits
        base = self.current if self.current is not None else lo
        self.dragging = True
        self._press_value = base
        self._press_pos = event.position()
        self._drag_state()
        self.preview = snap(base, self.spec.props)
        self.update()
        event.accept()

    def _drag_state(self) -> None:
        """Stato iniziale del trascinamento (sottoclassi)."""

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self.dragging:
            return super().mouseMoveEvent(event)
        value = snap(self._press_value + self.drag_delta(self._press_pos, event.position()), self.spec.props)
        if value != self.preview:
            self.preview = value
            self.update()
            if self.prop("write_mode", "release") == "continuous" and not self.prop("confirm", False):
                now = time.monotonic()
                if now - self._last_sent >= CONTINUOUS_MS / 1000:
                    self._last_sent = now
                    self.commit(value, confirm=False)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self.dragging:
            return super().mouseReleaseEvent(event)
        self.dragging = False
        target = self.preview
        if target is not None and target != self.current:
            self.commit(target)
        else:
            self.preview = None
            self.update()
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self.interactive:
            return super().keyPressEvent(event)
        lo, hi, step = self.limits
        unit = step or (hi - lo) / 100
        base = self.shown if self.shown is not None else lo
        key = event.key()
        moves = {Qt.Key.Key_Right: unit, Qt.Key.Key_Up: unit, Qt.Key.Key_Left: -unit, Qt.Key.Key_Down: -unit,
                 Qt.Key.Key_PageUp: 10 * unit, Qt.Key.Key_PageDown: -10 * unit}
        if key in moves:
            self.commit(base + moves[key])
        elif key == Qt.Key.Key_Home:
            self.commit(lo)
        elif key == Qt.Key.Key_End:
            self.commit(hi)
        else:
            return super().keyPressEvent(event)
        event.accept()

    # ---- disegno ----
    def accent(self) -> QColor:
        return QColor(STALE_COLOR if self.is_stale and self.preview is None else self.prop("color", "#3fa7ff"))

    def value_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(max(6, int(self.prop("font_size", 14) or 14)))
        font.setBold(True)
        return font


@register_widget
class SliderWidget(_PotentiometerBase):
    type_name = "slider"
    display_name = "Slider (potenziometro)"
    default_size = (300, 70)
    default_props = {"min": 0, "max": 100, "step": 1}
    props_schema = (PropDef("orientation", "Orientamento", "choice", "horizontal", ("horizontal", "vertical")),
                    *_PotentiometerBase.common_schema)
    HANDLE = 22

    @property
    def vertical(self) -> bool:
        return str(self.prop("orientation", "horizontal")).lower().startswith("v")

    def layout_rects(self) -> tuple[QRectF, QRectF, QRectF]:
        """(didascalia+valore, corsia del cursore, etichette min/max)."""
        w, h = self.width(), self.height()
        fs = max(6, int(self.prop("font_size", 14) or 14))
        if self.vertical:   # stretto: didascalia e valore su due righe, massimo sopra la corsa
            head = (16 if self.caption else 0) + ((fs + 6) if self.prop("show_value", True) else 0)
            top = QRectF(0, 0, w, head)
            track = QRectF(0, head + 12 + self.HANDLE / 2, w, max(10.0, h - head - 12 - self.HANDLE - 14))
            labels = QRectF(0, track.bottom() + self.HANDLE / 2, w, 14)
        else:
            head = (fs + 8) if (self.caption or self.prop("show_value", True)) else 0
            top = QRectF(0, 0, w, head)
            track = QRectF(self.HANDLE / 2, head, max(10.0, w - self.HANDLE), max(10.0, h - head - 14))
            labels = QRectF(0, track.bottom(), w, 14)
        return top, track, labels

    def drag_delta(self, start: QPointF, pos: QPointF) -> float:
        lo, hi, _step = self.limits
        _top, track, _labels = self.layout_rects()
        if self.vertical:
            return (start.y() - pos.y()) / max(1.0, track.height()) * (hi - lo)
        return (pos.x() - start.x()) / max(1.0, track.width()) * (hi - lo)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        top, track, labels = self.layout_rects()
        lo, hi, _step = self.limits
        changed = self.preview is not None and self.preview != self.current
        if self.vertical:
            cap_rect = QRectF(0, 0, self.width(), 16 if self.caption else 0)
            val_rect = QRectF(0, cap_rect.bottom(), self.width(), top.height() - cap_rect.height())
            cap_align = val_align = Qt.AlignmentFlag.AlignHCenter
        else:
            cap_rect = val_rect = top
            cap_align = Qt.AlignmentFlag.AlignLeft
            val_align = Qt.AlignmentFlag.AlignRight if self.caption else Qt.AlignmentFlag.AlignHCenter
        if self.caption:
            painter.setPen(QColor(MUTED_COLOR))
            painter.drawText(cap_rect, cap_align | Qt.AlignmentFlag.AlignVCenter, self.caption)
        if self.prop("show_value", True):
            painter.setFont(self.value_font())
            painter.setPen(QColor("#f5b041") if changed else QColor(TEXT_COLOR))
            painter.drawText(val_rect, val_align | Qt.AlignmentFlag.AlignVCenter, self.value_text(self.shown))
            painter.setFont(self.font())
        accent = self.accent()
        frac = self.fraction(self.shown)
        thickness = 8.0
        if self.vertical:
            cx = track.center().x()
            groove = QRectF(cx - thickness / 2, track.top(), thickness, track.height())
            pos = QPointF(cx, track.bottom() - track.height() * frac)
            filled = QRectF(groove.left(), pos.y(), thickness, track.bottom() - pos.y())
        else:
            cy = track.center().y()
            groove = QRectF(track.left(), cy - thickness / 2, track.width(), thickness)
            pos = QPointF(track.left() + track.width() * frac, cy)
            filled = QRectF(groove.left(), groove.top(), pos.x() - track.left(), thickness)
        painter.setPen(QPen(QColor(TRACK_BORDER), 1))
        painter.setBrush(QColor(TRACK))
        painter.drawRoundedRect(groove, 4, 4)
        ticks = max(0, int(self.prop("ticks", 10) or 0))
        if ticks:
            painter.setPen(QPen(QColor("#56606b"), 1))
            for i in range(ticks + 1):
                f = i / ticks
                if self.vertical:
                    y = track.bottom() - track.height() * f
                    painter.drawLine(QPointF(groove.right() + 4, y), QPointF(groove.right() + (9 if i % 5 == 0 else 6), y))
                else:
                    x = track.left() + track.width() * f
                    painter.drawLine(QPointF(x, groove.bottom() + 4), QPointF(x, groove.bottom() + (9 if i % 5 == 0 else 6)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        if filled.width() > 0 and filled.height() > 0:
            painter.drawRoundedRect(filled, 4, 4)
        if self.shown is not None:
            painter.setPen(QPen(QColor("#ffffff") if self.dragging else QColor("#d0d6dc"), 2))
            painter.setBrush(QColor("#2c343d"))
            painter.drawEllipse(pos, self.HANDLE / 2, self.HANDLE / 2)
            painter.setBrush(accent)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(pos, self.HANDLE / 5, self.HANDLE / 5)
        small = QFont(self.font())
        small.setPixelSize(10)
        painter.setFont(small)
        painter.setPen(QColor(MUTED_COLOR))
        lo_text, hi_text = format_number(lo, self.decimals), format_number(hi, self.decimals)
        if self.vertical:
            painter.drawText(labels, Qt.AlignmentFlag.AlignCenter, lo_text)
            painter.drawText(QRectF(0, top.bottom(), self.width(), 12), Qt.AlignmentFlag.AlignCenter, hi_text)
        else:
            painter.drawText(labels, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, lo_text)
            painter.drawText(labels, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom, hi_text)


@register_widget
class KnobWidget(_PotentiometerBase):
    type_name = "knob"
    display_name = "Manopola (potenziometro rotativo)"
    default_size = (160, 180)
    default_props = {"min": 0, "max": 100, "step": 1}
    props_schema = (PropDef("sweep", "Angolo di rotazione", "int", 270, help="gradi, da 90 a 340"),
                    *_PotentiometerBase.common_schema)

    @property
    def sweep(self) -> float:
        try:
            return float(min(340, max(90, int(self.prop("sweep", 270) or 270))))
        except (TypeError, ValueError):
            return 270.0

    def geometry_(self) -> tuple[QPointF, float, QRectF, QRectF]:
        """(centro, raggio, riga della didascalia, riga del valore)."""
        w, h = self.width(), self.height()
        fs = max(6, int(self.prop("font_size", 14) or 14))
        cap_h = 16 if self.caption else 0
        val_h = (fs + 6) if self.prop("show_value", True) else 0
        size = max(20.0, min(w, h - cap_h - val_h) - 8)
        center = QPointF(w / 2, cap_h + 4 + size / 2)
        return center, size / 2, QRectF(0, 0, w, cap_h), QRectF(0, cap_h + size + 6, w, val_h)

    def angle_for(self, fraction: float) -> float:
        """Angolo (gradi, 0 = destra, antiorario) del cursore per una frazione 0..1."""
        start = 90 + self.sweep / 2          # dal basso a sinistra, in senso orario
        return start - self.sweep * fraction

    def _drag_state(self) -> None:
        center, _r, _c, _v = self.geometry_()
        self._last_angle = self._angle_at(self._press_pos, center)
        self._turned = 0.0

    @staticmethod
    def _angle_at(pos: QPointF, center: QPointF) -> float:
        return math.degrees(math.atan2(center.y() - pos.y(), pos.x() - center.x()))

    def drag_delta(self, start: QPointF, pos: QPointF) -> float:
        """Rotazione relativa attorno al centro (orario = aumenta); vicino al centro, dove l'angolo
        è instabile, conta lo spostamento verticale."""
        lo, hi, _step = self.limits
        center, radius, _c, _v = self.geometry_()
        if math.hypot(pos.x() - center.x(), pos.y() - center.y()) < radius * 0.25:
            return (start.y() - pos.y()) / max(1.0, 2 * radius) * (hi - lo)
        angle = self._angle_at(pos, center)
        step = self._last_angle - angle
        step = (step + 180) % 360 - 180      # attraversamento di ±180°
        self._last_angle = angle
        self._turned += step
        return self._turned / self.sweep * (hi - lo)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center, radius, cap_rect, val_rect = self.geometry_()
        if self.caption:
            painter.setPen(QColor(MUTED_COLOR))
            painter.drawText(cap_rect, Qt.AlignmentFlag.AlignCenter, self.caption)
        accent = self.accent()
        arc = QRectF(center.x() - radius, center.y() - radius, 2 * radius, 2 * radius).adjusted(4, 4, -4, -4)
        start = self.angle_for(0.0)
        frac = self.fraction(self.shown)
        painter.setPen(QPen(QColor(TRACK), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(arc, int(start * 16), int(-self.sweep * 16))
        if self.shown is not None and frac > 0:
            painter.setPen(QPen(accent, 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(arc, int(start * 16), int(-self.sweep * frac * 16))
        ticks = max(0, int(self.prop("ticks", 10) or 0))
        if ticks:
            painter.setPen(QPen(QColor("#56606b"), 1))
            for i in range(ticks + 1):
                a = math.radians(self.angle_for(i / ticks))
                r1, r2 = radius - 14, radius - (20 if i % 5 == 0 else 17)
                painter.drawLine(QPointF(center.x() + r1 * math.cos(a), center.y() - r1 * math.sin(a)),
                                 QPointF(center.x() + r2 * math.cos(a), center.y() - r2 * math.sin(a)))
        body = radius - 24
        if body > 6:
            painter.setPen(QPen(QColor("#ffffff") if self.dragging else QColor("#56606b"), 2))
            painter.setBrush(QColor("#2c343d"))
            painter.drawEllipse(center, body, body)
            if self.shown is not None:
                a = math.radians(self.angle_for(frac))
                painter.setPen(QPen(accent, 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(QPointF(center.x() + body * 0.25 * math.cos(a), center.y() - body * 0.25 * math.sin(a)),
                                 QPointF(center.x() + body * 0.85 * math.cos(a), center.y() - body * 0.85 * math.sin(a)))
        lo, hi, _step = self.limits
        small = QFont(self.font())
        small.setPixelSize(10)
        painter.setFont(small)
        painter.setPen(QColor(MUTED_COLOR))
        for frac_, text in ((0.0, format_number(lo, self.decimals)), (1.0, format_number(hi, self.decimals))):
            a = math.radians(self.angle_for(frac_))
            p = QPointF(center.x() + (radius + 2) * math.cos(a), center.y() - (radius + 2) * math.sin(a) + 10)
            painter.drawText(QRectF(p.x() - 30, p.y() - 7, 60, 14), Qt.AlignmentFlag.AlignCenter, text)
        if self.prop("show_value", True):
            painter.setFont(self.value_font())
            painter.setPen(QColor("#f5b041") if self.preview is not None and self.preview != self.current else QColor(TEXT_COLOR))
            painter.drawText(val_rect, Qt.AlignmentFlag.AlignCenter, self.value_text(self.shown))
