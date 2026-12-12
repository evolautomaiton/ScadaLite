"""Inserimento numerico con validazione di range e tipo.

Con «Tastierino a schermo» (default, per pannelli touch) toccando il valore si apre un
tastierino numerico; senza, si scrive nel campo e si conferma con Invio (o con il pulsante ✓).
Accetta sia `,` sia `.` come separatore decimale.
Con «Pulsanti ▲▼» ai bordi del campo ci sono ▼ (a sinistra) e ▲ (a destra): ogni tocco scrive
subito il valore attuale ± passo, entro min/max; tenendoli premuti si ripetono.
props: min, max (default: range del tipo del tag), decimals (default 1), unit,
       font_size (16), bold (false), color (#e6e6e6), caption_size (11),
       keypad (true), updown (false), step (1)
Il campo occupa tutta l'altezza dell'oggetto: ridimensionandolo cresce anche l'area di inserimento.
"""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QEvent, QLocale, QObject, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout

from scada_core.errors import TagValueError
from scada_core.models import TagValue, coerce_value, int_range

from ..keypad import NumericKeypad
from .base import ERROR_COLOR, MUTED_COLOR, HmiWidget, PropDef, format_number, register_widget

def edit_text(value: Any, decimals: int) -> str:
    """Valore da modificare: separatore decimale della lingua, ma senza separatore delle migliaia
    (in italiano «1.500» si rileggerebbe come 1,5)."""
    if isinstance(value, bool):
        value = int(value)
    if not isinstance(value, (int, float)):
        return "" if value is None else str(value)
    locale = QLocale()
    locale.setNumberOptions(QLocale.NumberOption.OmitGroupSeparator)
    return locale.toString(float(value), "f", max(0, decimals))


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
        PropDef("keypad", "Tastierino a schermo", "bool", True,
                help="toccando il valore si apre il tastierino numerico (pannelli touch)"),
        PropDef("updown", "Pulsanti ▲▼", "bool", False, help="▼ e ▲ ai bordi: valore attuale ± passo"),
        PropDef("step", "Passo ▲▼", "float", 1.0, help="incremento di ogni tocco di ▲ o ▼"),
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
        self.keypad = bool(self.prop("keypad", True))
        if self.keypad:          # si scrive solo dal tastierino: il campo mostra sempre il valore del tag
            self.editor.setReadOnly(True)
            self.editor.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.editor.setCursor(Qt.CursorShape.PointingHandCursor)
            self.editor.installEventFilter(self)
        self.send_button = QPushButton("✓", self)
        self.send_button.setFixedWidth(max(28, font_size + 14))
        self.send_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.send_button.setStyleSheet(
            f"QPushButton {{ background:#3b4450; color:#ffffff; border:1px solid #56606b; border-radius:3px; {self._font_css} }}"
            "QPushButton:pressed { background:#1b4f72; }"
            "QPushButton:disabled { background:#2b3138; color:#6c757d; }"
        )
        self.send_button.clicked.connect(self.submit)
        self.down_button = self.up_button = None
        if self.prop("updown", False):
            self.down_button = self._step_button("▼", -1, font_size)
            row.addWidget(self.down_button)
        row.addWidget(self.editor, 1)
        if self.unit:
            unit_label = QLabel(self.unit, self)
            unit_label.setStyleSheet(f"color:{MUTED_COLOR}; {self._font_css}")
            row.addWidget(unit_label)
        if not self.keypad:
            row.addWidget(self.send_button)
        else:
            self.send_button.hide()
        if self.prop("updown", False):
            self.up_button = self._step_button("▲", +1, font_size)
            row.addWidget(self.up_button)
        outer.addLayout(row, 1)

        if self.tag is None or not self.tag.writable:
            self.editor.setReadOnly(True)
            for button in (self.send_button, self.up_button, self.down_button):
                if button is not None:
                    button.setEnabled(False)

    def _step_button(self, text: str, direction: int, font_size: int) -> QPushButton:
        button = QPushButton(text, self)
        button.setFixedWidth(max(34, font_size + 22))
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setAutoRepeat(True)                 # tenuto premuto: si ripete
        button.setAutoRepeatDelay(450)
        button.setAutoRepeatInterval(150)
        button.setStyleSheet(
            f"QPushButton {{ background:#3b4450; color:#ffffff; border:1px solid #56606b; border-radius:3px; {self._font_css} }}"
            "QPushButton:pressed { background:#1b4f72; }"
            "QPushButton:disabled { background:#2b3138; color:#6c757d; }"
        )
        button.clicked.connect(lambda _=False, d=direction: self.step_by(d))
        return button

    # ---- tastierino e ▲▼ ----
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.editor and event.type() == QEvent.Type.MouseButtonRelease and self.can_write:
            self.open_keypad()
            return True
        return super().eventFilter(watched, event)

    def make_keypad(self) -> NumericKeypad:
        lo, hi = self.limits
        unit = f" [{self.unit}]" if self.unit else ""
        decimals = self.decimals
        hint = f"da {format_number(lo, decimals)} a {format_number(hi, decimals)}" if max(abs(lo), abs(hi)) < 1e9 else ""

        def validate(text: str) -> str | None:
            try:
                self.parse(text)
            except TagValueError as exc:
                return str(exc)
            return None

        return NumericKeypad((self.caption or self.spec.tag or "Valore") + unit, self.editor.text(),
                             decimals=decimals > 0, negative=lo < 0, hint=hint, validate=validate,
                             parent=self.dialog_parent())

    def open_keypad(self) -> bool:
        """Tastierino a schermo; con OK scrive il valore. True se scritto."""
        if not self.can_write:
            return False
        pad = self.make_keypad()
        pad.place_near(self)
        if pad.exec() != NumericKeypad.DialogCode.Accepted:
            return False
        value = self.parse(pad.text)       # già validato dal tastierino
        self._set_error("")
        self.write(value)
        self.editor.setText(edit_text(value, self.decimals))
        return True

    def step_by(self, direction: int) -> bool:
        """▲ (+1) o ▼ (-1): valore attuale ± passo, limitato a min/max. True se scritto."""
        if not self.can_write:
            return False
        step = abs(float(self.prop("step", 1.0) or 1.0))
        current = self.bus.last_value(self.spec.tag) if self.spec.tag else None
        if current is not None and current.is_good and isinstance(current.value, (int, float)):
            base: float | None = float(current.value)
        else:
            try:
                base = float(self.editor.text().strip().replace(",", "."))
            except ValueError:
                base = None
        lo, hi = self.limits
        if base is None or not math.isfinite(base):
            number = min(max(0.0, lo), hi)     # nessun valore: si parte da 0 (o dal limite più vicino)
        else:
            number = min(max(round(base + direction * step, 9), lo), hi)
            if number == base:
                return False                   # già al limite
        try:
            value = self.check(number)
        except TagValueError as exc:
            self._set_error(str(exc))
            return False
        self._set_error("")
        self.write(value)
        self.editor.setText(edit_text(value, self.decimals))
        return True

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
        return self.check(number)

    def check(self, number: float) -> Any:
        """Controlla il range e converte al tipo del tag (TagValueError se non valido)."""
        if not math.isfinite(number):
            raise TagValueError("valore non valido")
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
            self.editor.setText(edit_text(value.value, self.decimals))
