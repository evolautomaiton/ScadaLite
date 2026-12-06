"""Pulsante macro: esegue una macro del progetto (sequenza di comandi sui tag).

props:
  macro:         id della macro
  color:         colore del pulsante (default #3b4450)
  running_color: colore mentre la macro è in esecuzione (default #d68910)
  on_color:      colore quando il tag facoltativo vale TRUE (default #2e86de): il pulsante può
                 mostrare lo stato che la macro comanda (es. pompa in marcia)
  font_size:     dimensione del testo in punti (default: quella di sistema)

Il testo è l'etichetta; se vuota, il nome della macro. Prima dell'avvio chiede la conferma
impostata nella macro. Mentre la macro è in corso un nuovo click viene ignorato.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QMessageBox, QPushButton, QSizePolicy, QVBoxLayout

from scada_core.models import TagValue

from .base import HmiWidget, PropDef, register_widget


@register_widget
class MacroButtonWidget(HmiWidget):
    type_name = "macro_button"
    display_name = "Pulsante macro"
    default_size = (160, 50)
    tag_kind = "bool"
    label_caption = "Testo"
    label_placeholder = "vuoto = nome della macro"
    props_schema = (
        PropDef("macro", "Macro", "macro", None, help="macro eseguita alla pressione"),
        PropDef("color", "Colore", "color", "#3b4450"),
        PropDef("running_color", "Colore in esecuzione", "color", "#d68910"),
        PropDef("on_color", "Colore con tag TRUE", "color", "#2e86de", help="solo se è collegato un tag (facoltativo)"),
        PropDef("font_size", "Dimensione testo [pt]", "int", None, help="vuoto = dimensione di sistema"),
    )

    run_requested = Signal(str, str)   # id macro, origine

    def build(self) -> None:
        self.macros: dict[str, Any] = {}   # id -> MacroSpec, fornito dalla pagina
        self.running = False
        self.button = QPushButton(self)
        self.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)
        self.button.clicked.connect(self._on_click)
        self._refresh()

    @property
    def target(self) -> str:
        return str(self.prop("macro") or "")

    def set_macros(self, macros: dict[str, Any]) -> None:
        self.macros = dict(macros)
        self._refresh()
        self._refresh_quality()

    def set_running(self, running: bool) -> None:
        self.running = running
        self._refresh()

    def config_problem(self) -> str:
        if not self.target:
            return "nessuna macro scelta"
        if self.target not in self.macros:
            return f"macro {self.target!r} inesistente"
        return ""

    def _on_click(self) -> None:
        macro = self.macros.get(self.target)
        if self.edit_mode or macro is None or self.running:
            return
        if macro.confirm:
            answer = QMessageBox.question(self.dialog_parent(), "Conferma macro", macro.confirm)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.run_requested.emit(self.target, f"pulsante {self.spec.id}")

    def on_value(self, value: TagValue) -> None:
        self._refresh()

    def _refresh(self) -> None:
        macro = self.macros.get(self.target)
        self.button.setText(self.spec.label or (macro.name if macro is not None else "") or self.target or "Macro")
        self.button.setEnabled(macro is not None)
        active = self.value is not None and self.value.is_good and bool(self.value.value)
        if self.running:
            background = self.prop("running_color", "#d68910")
        elif active:
            background = self.prop("on_color", "#2e86de")
        else:
            background = self.prop("color", "#3b4450")
        size = self.prop("font_size")
        font = f" font-size:{int(size)}pt;" if size else ""
        self.button.setStyleSheet(
            f"QPushButton {{ background:{background}; color:#ffffff; border:1px solid #56606b;"
            f" border-radius:4px; font-weight:bold;{font} }}"
            "QPushButton:hover { border-color:#8a949e; }"
            "QPushButton:pressed { background:#1b4f72; }"
            "QPushButton:disabled { background:#2b3138; color:#6c757d; }"
        )
