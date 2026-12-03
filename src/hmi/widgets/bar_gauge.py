"""Barra orizzontale o verticale.

props: min (default 0), max (default 100), orientation (horizontal | vertical),
       color (default #3fa7ff), show_value (default true), decimals (default 1), unit
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen

from .base import MUTED_COLOR, STALE_COLOR, TEXT_COLOR, HmiWidget, PropDef, format_number, register_widget


@register_widget
class BarGaugeWidget(HmiWidget):
    type_name = "bar_gauge"
    display_name = "Barra"
    default_size = (300, 50)
    tag_kind = "numeric"
    props_schema = (
        PropDef("min", "Minimo", "float", 0),
        PropDef("max", "Massimo", "float", 100),
        PropDef("orientation", "Orientamento", "choice", "horizontal", ("horizontal", "vertical")),
        PropDef("color", "Colore", "color", "#3fa7ff"),
        PropDef("show_value", "Mostra valore", "bool", True),
        PropDef("decimals", "Decimali", "int", 1),
        PropDef("unit", "Unità", "str", None, help="vuoto = colonna unit della tabella tag"),
    )

    @property
    def vertical(self) -> bool:
        return str(self.prop("orientation", "horizontal")).lower().startswith("v")

    @property
    def fraction(self) -> float:
        """Riempimento 0..1, saturato ai limiti."""
        if self.value is None or not isinstance(self.value.value, (int, float)):
            return 0.0
        lo, hi = float(self.prop("min", 0)), float(self.prop("max", 100))
        if hi <= lo:
            return 0.0
        return max(0.0, min(1.0, (float(self.value.value) - lo) / (hi - lo)))

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        caption_h = 16 if self.caption else 0
        if self.caption:
            painter.setPen(QColor(MUTED_COLOR))
            painter.drawText(QRectF(0, 0, self.width(), caption_h), Qt.AlignmentFlag.AlignLeft, self.caption)

        track = QRectF(1, caption_h + 1, self.width() - 2, self.height() - caption_h - 2)
        painter.setPen(QPen(QColor("#39424c"), 1))
        painter.setBrush(QColor("#141a1f"))
        painter.drawRoundedRect(track, 3, 3)

        fill = QRectF(track)
        if self.vertical:
            fill.setTop(track.bottom() - track.height() * self.fraction)
        else:
            fill.setWidth(track.width() * self.fraction)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(STALE_COLOR if self.is_stale else self.prop("color", "#3fa7ff")))
        if fill.width() > 0 and fill.height() > 0:
            painter.drawRoundedRect(fill, 3, 3)

        if self.prop("show_value", True) and self.value is not None:
            text = f"{format_number(self.value.value, int(self.prop('decimals', 1)))} {self.unit}".rstrip()
            painter.setPen(QColor(TEXT_COLOR))
            painter.drawText(track, Qt.AlignmentFlag.AlignCenter, text)
