"""Inserimento testo: mostra e modifica il valore di un tag String scrivibile.

Con «Tastiera a schermo» (default, per pannelli touch) toccando il campo si apre una tastiera
alfanumerica con lettere accentate, maiuscole, simboli e spazio; senza, si scrive nel campo e si
conferma con Invio (o con il pulsante ✓).
props: max_length (0 = nessun limite), placeholder, password (false), keyboard (true),
       align (left), font_size (16), bold (false), color (#e6e6e6), caption_size (11)
Il campo occupa tutta l'altezza dell'oggetto: ridimensionandolo cresce anche l'area di inserimento.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout

from scada_core.errors import TagValueError
from scada_core.models import TagValue

from ..keypad import TextKeyboard
from .base import ERROR_COLOR, MUTED_COLOR, HmiWidget, PropDef, register_widget

_ALIGN = {"left": Qt.AlignmentFlag.AlignLeft, "center": Qt.AlignmentFlag.AlignHCenter, "right": Qt.AlignmentFlag.AlignRight}
_NORMAL_BOX = "background:#0f1418; border:1px solid #56606b; border-radius:3px; padding:2px 4px;"
_ERROR_BOX = f"background:#2a1414; border:2px solid {ERROR_COLOR}; border-radius:3px; padding:1px 3px;"


def check_text(text: Any, max_length: int = 0) -> str:
    """Testo da scrivere nel tag: niente caratteri di controllo (a capo, tabulazioni…), al più
    `max_length` caratteri (0 = nessun limite). Solleva TagValueError."""
    text = "" if text is None else str(text)
    if any(not ch.isprintable() for ch in text):
        raise TagValueError("il testo contiene caratteri non ammessi (a capo, tabulazioni…)")
    if max_length and len(text) > max_length:
        raise TagValueError(f"testo troppo lungo: {len(text)} caratteri, massimo {max_length}")
    return text


@register_widget
class TextInputWidget(HmiWidget):
    type_name = "text_input"
    display_name = "Inserimento testo"
    default_size = (260, 56)
    tag_kind = "string"
    needs_writable = True
    props_schema = (
        PropDef("max_length", "Lunghezza massima", "int", 0, help="numero massimo di caratteri; 0 = nessun limite"),
        PropDef("placeholder", "Suggerimento", "str", "", help="testo grigio mostrato quando il campo è vuoto"),
        PropDef("password", "Nascondi testo", "bool", False, help="mostra • al posto dei caratteri (codici, password)"),
        PropDef("keyboard", "Tastiera a schermo", "bool", True,
                help="toccando il campo si apre la tastiera alfanumerica (pannelli touch)"),
        PropDef("align", "Allineamento", "choice", "left", tuple(_ALIGN)),
        PropDef("font_size", "Dimensione carattere", "int", 16, help="testo e pulsante ✓ [px]"),
        PropDef("bold", "Grassetto", "bool", False),
        PropDef("color", "Colore testo", "color", "#e6e6e6"),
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

        row = QHBoxLayout()
        row.setSpacing(4)
        self.editor = QLineEdit(self)
        self.editor.setAlignment(_ALIGN.get(str(self.prop("align", "left")), Qt.AlignmentFlag.AlignLeft)
                                 | Qt.AlignmentFlag.AlignVCenter)
        self.editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        if self.max_length:
            self.editor.setMaxLength(self.max_length)
        self.editor.setPlaceholderText(str(self.prop("placeholder", "") or ""))
        if self.prop("password", False):
            self.editor.setEchoMode(QLineEdit.EchoMode.Password)
        self._set_error("")
        self.editor.returnPressed.connect(self.submit)
        self.editor.textEdited.connect(lambda _: self._set_error(""))
        self.keyboard = bool(self.prop("keyboard", True))
        if self.keyboard:        # si scrive solo dalla tastiera: il campo mostra sempre il valore del tag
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
        row.addWidget(self.editor, 1)
        if self.keyboard:
            self.send_button.hide()
        else:
            row.addWidget(self.send_button)
        outer.addLayout(row, 1)

        if self.tag is None or not self.tag.writable:
            self.editor.setReadOnly(True)
            self.send_button.setEnabled(False)

    @property
    def max_length(self) -> int:
        try:
            return max(0, int(self.prop("max_length", 0) or 0))
        except (TypeError, ValueError):
            return 0

    # ---- tastiera ----
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.editor and event.type() == QEvent.Type.MouseButtonRelease and self.can_write:
            self.open_keyboard()
            return True
        return super().eventFilter(watched, event)

    def make_keyboard(self) -> TextKeyboard:
        def validate(text: str) -> str | None:
            try:
                check_text(text, self.max_length)
            except TagValueError as exc:
                return str(exc)
            return None

        return TextKeyboard(self.caption or self.spec.tag or "Testo", self.editor.text(),
                            max_length=self.max_length, password=bool(self.prop("password", False)),
                            validate=validate, parent=self.dialog_parent())

    def open_keyboard(self) -> bool:
        """Tastiera a schermo; con OK scrive il testo. True se scritto."""
        if not self.can_write:
            return False
        keyboard = self.make_keyboard()
        keyboard.place_near(self)
        if keyboard.exec() != TextKeyboard.DialogCode.Accepted:
            return False
        text = check_text(keyboard.text, self.max_length)   # già validato dalla tastiera
        self._set_error("")
        self.write(text)
        self.editor.setText(text)
        return True

    def submit(self) -> bool:
        if not self.can_write:
            return False
        try:
            text = check_text(self.editor.text(), self.max_length)
        except TagValueError as exc:
            self._set_error(str(exc))
            return False
        self._set_error("")
        self.write(text)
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
            self.editor.setText("" if value.value is None else str(value.value))
