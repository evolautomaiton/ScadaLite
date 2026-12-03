"""LED: stato booleano.

props: on_color (default verde), off_color (default rosso), invert (default false)
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPaintEvent, QPen, QRadialGradient

from .base import STALE_COLOR, TEXT_COLOR, HmiWidget, PropDef, register_widget


@register_widget
class LedWidget(HmiWidget):
    type_name = "led"
    display_name = "LED"
    default_size = (200, 40)
    tag_kind = "bool"
    props_schema = (
        PropDef("on_color", "Colore ON", "color", "#2ecc40"),
        PropDef("off_color", "Colore OFF", "color", "#e74c3c"),
        PropDef("invert", "Logica invertita", "bool", False),
    )

    @property
    def is_on(self) -> bool:
        state = bool(self.value.value) if self.value is not None else False
        return state != bool(self.prop("invert", False))

    @property
    def current_color(self) -> QColor:
        if self.is_stale:
            return QColor(STALE_COLOR)
        return QColor(self.prop("on_color", "#2ecc40") if self.is_on else self.prop("off_color", "#e74c3c"))

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        diameter = max(8, min(self.height(), self.width()) - 8)
        circle = QRectF(4, (self.height() - diameter) / 2, diameter, diameter)
        color = self.current_color
        gradient = QRadialGradient(circle.center(), diameter / 2)
        gradient.setColorAt(0.0, color.lighter(150))
        gradient.setColorAt(1.0, color.darker(130))
        painter.setBrush(QBrush(gradient))
        painter.setPen(QPen(QColor("#111111"), 1.5))
        painter.drawEllipse(circle)
        if self.caption and self.width() > diameter + 16:
            painter.setPen(QColor(TEXT_COLOR))
            text_rect = self.rect().adjusted(int(diameter) + 12, 0, 0, 0)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.caption)
