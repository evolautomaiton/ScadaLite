"""Visualizzatore numerico.

props: decimals (default 1), unit (default: colonna `unit` della tabella tag),
       font_size (default 22), color (default #7fdbff)
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout

from scada_core.models import TagValue

from .base import MUTED_COLOR, STALE_COLOR, HmiWidget, PropDef, format_number, register_widget


@register_widget
class NumericDisplayWidget(HmiWidget):
    type_name = "numeric_display"
    display_name = "Visualizzatore numerico"
    default_size = (200, 56)
    tag_kind = "numeric"
    props_schema = (
        PropDef("decimals", "Decimali", "int", 1),
        PropDef("unit", "Unità", "str", None, help="vuoto = colonna unit della tabella tag"),
        PropDef("font_size", "Dimensione carattere", "int", 22),
        PropDef("color", "Colore valore", "color", "#7fdbff"),
    )

    def build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 2, 6, 2)
        layout.setSpacing(0)
        self.caption_label = QLabel(self.caption, self)
        self.caption_label.setStyleSheet(f"color:{MUTED_COLOR}; font-size:11px;")
        self.value_label = QLabel("—", self)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.caption_label)
        layout.addWidget(self.value_label, 1)
        self.setStyleSheet("NumericDisplayWidget { background:#141a1f; border:1px solid #39424c; border-radius:4px; }")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._style_value(False)

    def text(self) -> str:
        return self.value_label.text()

    def on_value(self, value: TagValue) -> None:
        number = format_number(value.value, int(self.prop("decimals", 1)))
        self.value_label.setText(f"{number} {self.unit}".rstrip())
        self._style_value(not value.is_good)

    def _style_value(self, stale: bool) -> None:
        color = STALE_COLOR if stale else self.prop("color", "#7fdbff")
        size = int(self.prop("font_size", 22))
        self.value_label.setStyleSheet(f"color:{color}; font-size:{size}px; font-weight:bold; font-family:monospace;")
