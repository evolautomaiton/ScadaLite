"""Testo libero, formattabile, con valore di un tag facoltativo.

Nel testo `{value}` e `{unit}` vengono sostituiti dal valore del tag collegato (se presente).
props: text, font_family, font_size (14), bold, italic, underline, color (#e6e6e6),
       background (vuoto = trasparente), border_color (vuoto = nessuno), align (left|center|right),
       valign (top|middle|bottom), wrap (true), decimals (1, per {value})
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent, QPen

from .base import STALE_COLOR, HmiWidget, PropDef, format_number, register_widget

_HALIGN = {"left": Qt.AlignmentFlag.AlignLeft, "center": Qt.AlignmentFlag.AlignHCenter, "right": Qt.AlignmentFlag.AlignRight}
_VALIGN = {"top": Qt.AlignmentFlag.AlignTop, "middle": Qt.AlignmentFlag.AlignVCenter, "bottom": Qt.AlignmentFlag.AlignBottom}


@register_widget
class TextWidget(HmiWidget):
    type_name = "text"
    display_name = "Testo"
    default_size = (200, 40)
    default_props = {"text": "Testo"}
    tag_kind = "any"
    uses_label = False
    passive = True
    props_schema = (
        PropDef("text", "Testo", "text", "", help="{value} e {unit} mostrano il valore del tag collegato"),
        PropDef("font_family", "Carattere", "font", None, help="vuoto = carattere di sistema"),
        PropDef("font_size", "Dimensione", "int", 14),
        PropDef("bold", "Grassetto", "bool", False),
        PropDef("italic", "Corsivo", "bool", False),
        PropDef("underline", "Sottolineato", "bool", False),
        PropDef("color", "Colore testo", "color", "#e6e6e6"),
        PropDef("background", "Sfondo", "color", None, help="vuoto = trasparente"),
        PropDef("border_color", "Bordo", "color", None, help="vuoto = nessun bordo"),
        PropDef("align", "Allineamento", "choice", "left", tuple(_HALIGN)),
        PropDef("valign", "Allineamento verticale", "choice", "middle", tuple(_VALIGN)),
        PropDef("wrap", "A capo automatico", "bool", True),
        PropDef("decimals", "Decimali di {value}", "int", 1),
    )

    def text(self) -> str:
        raw = str(self.prop("text", ""))
        if "{" not in raw:
            return raw
        value = "—"
        if self.value is not None and self.value.value is not None:
            value = format_number(self.value.value, int(self.prop("decimals", 1)))
        return raw.replace("{value}", value).replace("{unit}", self.unit)

    def text_font(self) -> QFont:
        font = QFont(self.font())
        family = self.prop("font_family")
        if family:
            font.setFamily(str(family))
        font.setPixelSize(max(4, int(self.prop("font_size", 14))))
        font.setBold(bool(self.prop("bold", False)))
        font.setItalic(bool(self.prop("italic", False)))
        font.setUnderline(bool(self.prop("underline", False)))
        return font

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        background, border = self.prop("background"), self.prop("border_color")
        if background or border:
            painter.setBrush(QColor(background) if background else Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(border), 1) if border else Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 3, 3)
        stale = bool(self.spec.tag) and self.is_stale
        painter.setPen(QColor(STALE_COLOR if stale else self.prop("color", "#e6e6e6")))
        painter.setFont(self.text_font())
        flags = _HALIGN.get(str(self.prop("align", "left")), Qt.AlignmentFlag.AlignLeft) | _VALIGN.get(
            str(self.prop("valign", "middle")), Qt.AlignmentFlag.AlignVCenter
        )
        if self.prop("wrap", True):
            flags |= Qt.TextFlag.TextWordWrap
        painter.drawText(rect.adjusted(4, 2, -4, -2), int(flags), self.text())
