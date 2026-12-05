"""Pulsante di navigazione: apre un'altra pagina del progetto. Non usa tag.

props:
  page:         id della pagina di destinazione
  color:        colore del pulsante (default #3b4450)
  active_color: colore quando la pagina di destinazione è quella che contiene il pulsante,
                utile per le barre di navigazione ripetute su ogni pagina (default #2e86de)
  font_size:    dimensione del testo in punti (default: quella di sistema)

Il testo è l'etichetta del widget; se vuota, il titolo della pagina di destinazione.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QPushButton, QSizePolicy, QVBoxLayout

from .base import HmiWidget, PropDef, register_widget


@register_widget
class PageButtonWidget(HmiWidget):
    type_name = "page_button"
    display_name = "Pulsante pagina"
    default_size = (160, 50)
    tag_kind = "none"
    label_caption = "Testo"
    label_placeholder = "vuoto = titolo della pagina"
    props_schema = (
        PropDef("page", "Pagina di destinazione", "page", None, help="pagina aperta dal pulsante"),
        PropDef("color", "Colore", "color", "#3b4450"),
        PropDef("active_color", "Colore pagina attiva", "color", "#2e86de",
                help="quando il pulsante si trova sulla sua stessa pagina di destinazione"),
        PropDef("font_size", "Dimensione testo [pt]", "int", None, help="vuoto = dimensione di sistema"),
    )

    navigate_requested = Signal(str)  # id della pagina

    def build(self) -> None:
        self.pages: dict[str, str] = {}  # id -> titolo, fornito dalla pagina che lo contiene
        self.current_page = ""
        self.button = QPushButton(self)
        self.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)
        self.button.clicked.connect(self._on_click)
        self._refresh()

    @property
    def target(self) -> str:
        return str(self.prop("page") or "")

    def set_pages(self, pages: dict[str, str], current_page: str) -> None:
        """Pagine del progetto (id -> titolo) e pagina che contiene il pulsante."""
        self.pages = dict(pages)
        self.current_page = current_page
        self._refresh()
        self._refresh_quality()

    def config_problem(self) -> str:
        if not self.target:
            return "nessuna pagina di destinazione"
        if self.pages and self.target not in self.pages:
            return f"pagina {self.target!r} inesistente"
        return ""

    def _on_click(self) -> None:
        if not self.edit_mode and self.target in self.pages:
            self.navigate_requested.emit(self.target)

    def _refresh(self) -> None:
        text = self.spec.label or self.pages.get(self.target) or self.target or "Pagina"
        self.button.setText(text)
        self.button.setEnabled(not self.pages or self.target in self.pages)
        active = bool(self.target) and self.target == self.current_page
        background = self.prop("active_color", "#2e86de") if active else self.prop("color", "#3b4450")
        size = self.prop("font_size")
        font = f" font-size:{int(size)}pt;" if size else ""
        self.button.setStyleSheet(
            f"QPushButton {{ background:{background}; color:#ffffff; border:1px solid #56606b;"
            f" border-radius:4px; font-weight:bold;{font} }}"
            "QPushButton:hover { border-color:#8a949e; }"
            "QPushButton:pressed { background:#1b4f72; }"
            "QPushButton:disabled { background:#2b3138; color:#6c757d; }"
        )
