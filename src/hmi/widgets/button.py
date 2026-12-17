"""Pulsante che scrive un bit su un tag writable.

props:
  mode:     momentary | toggle | pulse | set   (default: momentary)
            momentary = True alla pressione, False al rilascio
            toggle    = inverte il valore attuale del tag
            pulse     = True, poi False dopo pulse_ms
            set       = scrive sempre `value`
  pulse_ms: durata dell'impulso (default 500)
  value:    valore scritto in modalità set (default true)
  confirm:  testo di conferma prima della scrittura (es. "Avviare il motore?")
  on_color: colore del pulsante quando il tag vale True (default #2e86de)
  transparent: solo area di click, senza fondo né bordo (attivo = velatura di on_color)
"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox, QPushButton, QSizePolicy, QVBoxLayout

from scada_core.models import TagValue

from .base import TRANSPARENT_PROP, HmiWidget, PropDef, button_style, register_widget, transparent_caption

MODES = ("momentary", "toggle", "pulse", "set")


@register_widget
class ButtonWidget(HmiWidget):
    type_name = "button"
    display_name = "Pulsante"
    default_size = (160, 50)
    default_props = {"mode": "toggle"}
    tag_kind = "bool"
    needs_writable = True
    props_schema = (
        PropDef("mode", "Modalità", "choice", "momentary", MODES,
                "momentary: True finché premuto · toggle: inverte · pulse: impulso · set: scrive «Valore»"),
        PropDef("pulse_ms", "Durata impulso [ms]", "int", 500),
        PropDef("value", "Valore (modalità set)", "literal", True, help="es. true, 0, 12.5"),
        PropDef("confirm", "Testo di conferma", "str", None, help="vuoto = nessuna conferma"),
        PropDef("on_color", "Colore attivo", "color", "#2e86de"),
        TRANSPARENT_PROP,
    )

    def build(self) -> None:
        self.mode = str(self.prop("mode", "momentary")).lower()
        if self.mode not in MODES:
            self.mode = "momentary"
        self.button = QPushButton(transparent_caption(self, self.caption), self)
        self.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)
        if self.mode == "momentary":
            self.button.pressed.connect(lambda: self.write(True))
            self.button.released.connect(lambda: self.write(False))
        else:
            self.button.clicked.connect(self._on_click)
        if self.tag is not None and not self.tag.writable:
            self.button.setEnabled(False)
        self._apply_style(False)

    def _on_click(self) -> None:
        if not self.can_write or not self._confirmed():
            return
        if self.mode == "toggle":
            current = bool(self.value.value) if self.value is not None and self.value.is_good else False
            self.write(not current)
        elif self.mode == "pulse":
            self.write(True)
            QTimer.singleShot(int(self.prop("pulse_ms", 500)), lambda: self.write(False))
        else:
            self.write(self.prop("value", True))

    def _confirmed(self) -> bool:
        message = self.prop("confirm")
        if not message:
            return True
        answer = QMessageBox.question(self.dialog_parent(), "Conferma comando", str(message))
        return answer == QMessageBox.StandardButton.Yes

    def on_value(self, value: TagValue) -> None:
        self._apply_style(bool(value.value) and value.is_good)

    def _apply_style(self, active: bool) -> None:
        transparent = bool(self.prop("transparent", False))
        on_color = self.prop("on_color", "#2e86de")
        background = on_color if active else (None if transparent else "#3b4450")
        self.button.setStyleSheet(button_style(background, transparent=transparent, font_size=self.prop("font_size")))
