"""Pulsante ricetta: salva con un nome i valori dei tag della ricetta, oppure li reimposta.

props:
  recipe:     id della ricetta (Modifica › Ricette…)
  action:     save (salva con nome) | load (carica: scelta del file e anteprima dei valori)
  color:      colore del pulsante (default #3b4450)
  font_size:  dimensione del testo in punti (default: quella di sistema)

Il testo è l'etichetta del widget; se vuota, «Salva …» o «Carica …» con il nome della ricetta.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QPushButton, QSizePolicy, QVBoxLayout

from .base import HmiWidget, PropDef, register_widget

ACTIONS = ("save", "load")


@register_widget
class RecipeButtonWidget(HmiWidget):
    type_name = "recipe_button"
    display_name = "Pulsante ricetta"
    default_size = (160, 50)
    default_props = {"action": "load"}
    tag_kind = "none"
    label_caption = "Testo"
    label_placeholder = "vuoto = Salva / Carica + nome della ricetta"
    props_schema = (
        PropDef("recipe", "Ricetta", "recipe", None, help="ricetta del progetto (Modifica › Ricette…)"),
        PropDef("action", "Azione", "choice", "load", ACTIONS,
                help="save: salva con nome i valori attuali; load: sceglie un file e scrive i valori nei tag"),
        PropDef("color", "Colore", "color", "#3b4450"),
        PropDef("font_size", "Dimensione testo [pt]", "int", None, help="vuoto = dimensione di sistema"),
    )

    recipe_requested = Signal(str, str)   # azione (save | load), id ricetta

    def build(self) -> None:
        self.recipes: dict[str, str] = {}   # id -> nome, fornito dalla pagina che lo contiene
        self.button = QPushButton(self)
        self.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)
        self.button.clicked.connect(self._on_click)
        size = self.prop("font_size")
        font = f" font-size:{int(size)}pt;" if size else ""
        self.button.setStyleSheet(
            f"QPushButton {{ background:{self.prop('color', '#3b4450')}; color:#ffffff; border:1px solid #56606b;"
            f" border-radius:4px; font-weight:bold;{font} }}"
            "QPushButton:hover { border-color:#8a949e; }"
            "QPushButton:pressed { background:#1b4f72; }"
            "QPushButton:disabled { background:#2b3138; color:#6c757d; }"
        )
        self._refresh()

    @property
    def recipe_id(self) -> str:
        return str(self.prop("recipe") or "")

    @property
    def action(self) -> str:
        action = str(self.prop("action", "load") or "load")
        return action if action in ACTIONS else "load"

    def set_recipes(self, recipes: dict[str, str]) -> None:
        self.recipes = dict(recipes)
        self._refresh()
        self._refresh_quality()

    def config_problem(self) -> str:
        if not self.recipe_id:
            return "nessuna ricetta selezionata"
        if self.recipes and self.recipe_id not in self.recipes:
            return f"ricetta {self.recipe_id!r} inesistente"
        if self.prop("action", "load") not in ACTIONS:
            return f"azione {self.prop('action')!r} sconosciuta (save | load)"
        return ""

    def _refresh(self) -> None:
        name = self.recipes.get(self.recipe_id, self.recipe_id) or "ricetta"
        verb = "Salva" if self.action == "save" else "Carica"
        self.button.setText(self.spec.label or f"{verb} {name}")
        self.button.setEnabled(bool(self.recipe_id) and (not self.recipes or self.recipe_id in self.recipes))

    def _on_click(self) -> None:
        if not self.edit_mode and self.recipe_id:
            self.recipe_requested.emit(self.action, self.recipe_id)
