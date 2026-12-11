"""Pulsante che apre la finestra «Log e storico».

props:
  view:       log | storico (scheda aperta, default log)
  color:      colore del pulsante (default #3b4450)
  font_size:  dimensione del testo in punti (default: quella di sistema)

Tag facoltativo: con la scheda storico, apre lo storico di quel tag e lo cerca subito.
Il testo è l'etichetta del widget; se vuota, «Log» o «Storico».
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QPushButton, QSizePolicy, QVBoxLayout

from .base import HmiWidget, PropDef, register_widget

VIEWS = ("log", "storico")


@register_widget
class ViewerButtonWidget(HmiWidget):
    type_name = "viewer_button"
    display_name = "Pulsante log / storico"
    default_size = (160, 50)
    tag_kind = "any"
    label_caption = "Testo"
    label_placeholder = "vuoto = Log o Storico"
    props_schema = (
        PropDef("view", "Apre", "choice", "log", VIEWS, help="log: file di log; storico: dati registrati su MariaDB"),
        PropDef("color", "Colore", "color", "#3b4450"),
        PropDef("font_size", "Dimensione testo [pt]", "int", None, help="vuoto = dimensione di sistema"),
    )

    viewer_requested = Signal(str, str)  # scheda, tag ("" = nessuno)

    def build(self) -> None:
        self.button = QPushButton(self)
        self.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)
        self.button.clicked.connect(self._on_click)
        view = self.view
        self.button.setText(self.spec.label or ("Storico" if view == "storico" else "Log"))
        size = self.prop("font_size")
        font = f" font-size:{int(size)}pt;" if size else ""
        self.button.setStyleSheet(
            f"QPushButton {{ background:{self.prop('color', '#3b4450')}; color:#ffffff; border:1px solid #56606b;"
            f" border-radius:4px; font-weight:bold;{font} }}"
            "QPushButton:hover { border-color:#8a949e; }"
            "QPushButton:pressed { background:#1b4f72; }"
        )

    @property
    def view(self) -> str:
        view = str(self.prop("view", "log") or "log")
        return view if view in VIEWS else "log"

    def config_problem(self) -> str:
        view = self.prop("view", "log")
        return "" if view in VIEWS else f"scheda {view!r} sconosciuta (log | storico)"

    def _on_click(self) -> None:
        if not self.edit_mode:
            self.viewer_requested.emit(self.view, self.spec.tag or "")
