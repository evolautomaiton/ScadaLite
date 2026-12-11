"""Inserimento numerico con validazione di range e tipo.

Si conferma con Invio (o con il pulsante ✓). Accetta sia `,` sia `.` come separatore decimale.
props: min, max (default: range del tipo del tag), decimals (default 1), unit,
       font_size (16), bold (false), color (#e6e6e6), caption_size (11)
Il campo occupa tutta l'altezza dell'oggetto: ridimensionandolo cresce anche l'area di inserimento.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout

from scada_core.errors import TagValueError
from scada_core.models import TagValue, coerce_value, int_range

from .base import ERROR_COLOR, MUTED_COLOR, HmiWidget, PropDef, format_number, register_widget

_NORMAL_BOX = "background:#0f1418; border:1px solid #56606b; border-radius:3px; padding:2px 4px;"
_ERROR_BOX = f"background:#2a1414; border:2px solid {ERROR_COLOR}; border-radius:3px; padding:1px 3px;"


@register_widget
class NumericInputWidget(HmiWidget):
    type_name = "numeric_input"
    display_name = "Inserimento numerico"
    default_size = (220, 56)
    tag_kind = "numeric"
    needs_writable = True
    props_schema = (
        PropDef("min", "Minimo", "float", None, help="vuoto = limite del tipo del tag"),
        PropDef("max", "Massimo", "float", None, help="vuoto = limite del tipo del tag"),
        PropDef("decimals", "Decimali", "int", 1, help="ignorato per i tag interi"),
        PropDef("unit", "Unità", "str", None, help="vuoto = colonna unit della tabella tag"),
        PropDef("font_size", "Dimensione carattere", "int", 16, help="valore, unità e pulsante ✓ [px]"),
        PropDef("bold", "Grassetto", "bool", False),
        PropDef("color", "Colore valore", "color", "#e6e6e6"),
        PropDef("caption_size", "Dimensione etichetta", "int", 11, help="0 = etichetta nascosta"),
    )
    error = ""  # ultimo messaggio di validazione (vuoto se valido)

    def build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)
        caption_size = int(self.prop("caption_size", 11))
        if caption_size > 0:
            caption = QLabel(self.caption, self)
            caption.setStyleSheet(f"color:{MUTED_COLOR}; font-size:{caption_size}px;")
            outer.addWidget(caption)
        font_size = max(6, int(self.prop("font_size", 16)))
        weight = "bold" if self.prop("bold", False) else "normal"
        self._font_css = f"font-size:{font_size}px; font-weight:{weight};"
        expanding = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        row = QHBoxLayout()
        row.setSpacing(4)
        self.editor = QLineEdit(self)
        self.editor.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.editor.setSizePolicy(expanding)
        self._set_error("")
        lo, hi = self.limits
        self.editor.setPlaceholderText(f"{format_number(lo, self.decimals)} … {format_number(hi, self.decimals)}")
        self.editor.returnPressed.connect(self.submit)
        self.editor.textEdited.connect(lambda _: self._set_error(""))
        self.send_button = QPushButton("✓", self)
        self.send_button.setFixedWidth(max(28, font_size + 14))
        self.send_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.send_button.setStyleSheet(
            f"QPushButton {{ background:#3b4450; color:#ffffff; border:1px solid #56606b; border-radius:3px; {self._font_css} }}"
            "QPushButton:pressed { background:#1b4f72; }"
            "QPushButton:disabled { background:#2b3138; color:#6c757d; }"
        )
        self.send_button.clicked.connect(self.submit)
        row.addWidget(self.editor, 1)
        if self.unit:
            unit_label = QLabel(self.unit, self)
            unit_label.setStyleSheet(f"color:{MUTED_COLOR}; {self._font_css}")
            row.addWidget(unit_label)
        row.addWidget(self.send_button)
        outer.addLayout(row, 1)

        if self.tag is None or not self.tag.writable:
            self.editor.setReadOnly(True)
            self.send_button.setEnabled(False)

    @property
    def decimals(self) -> int:
        if self.tag is not None and self.tag.data_type.is_integer:
            return 0
        return int(self.prop("decimals", 1))

    @property
    def limits(self) -> tuple[float, float]:
        type_range = int_range(self.tag.data_type) if self.tag is not None else None
        default_lo, default_hi = type_range if type_range else (-1e9, 1e9)
        return float(self.prop("min", default_lo)), float(self.prop("max", default_hi))

    def parse(self, text: str) -> Any:
        """Valida il testo; restituisce il valore convertito o solleva TagValueError."""
        text = text.strip()
        if not text:
            raise TagValueError("valore vuoto")
        try:
            number = float(text.replace(",", "."))
        except ValueError:
            raise TagValueError(f"{text!r} non è un numero") from None
        lo, hi = self.limits
        if not lo <= number <= hi:
            raise TagValueError(f"valore fuori range [{format_number(lo, self.decimals)}, {format_number(hi, self.decimals)}]")
        if self.tag is not None:
            return coerce_value(self.tag.data_type, number)
        return number

    def submit(self) -> bool:
        if not self.can_write:
            return False
        try:
            value = self.parse(self.editor.text())
        except TagValueError as exc:
            self._set_error(str(exc))
            return False
        self._set_error("")
        self.write(value)
        self.editor.clearFocus()
        return True

    def _set_error(self, message: str) -> None:
        box = _ERROR_BOX if message else _NORMAL_BOX
        color = self.prop("color", "#e6e6e6")
        self.editor.setStyleSheet(f"QLineEdit {{ {box} color:{color}; {self._font_css} }}")
        self.editor.setToolTip(message)
        self.error = message

    def on_value(self, value: TagValue) -> None:
        if not self.editor.hasFocus():  # non sovrascrivere ciò che l'operatore sta digitando
            self.editor.setText(format_number(value.value, self.decimals) if value.value is not None else "")
