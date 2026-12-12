"""Finestre delle ricette.

- `RecipeEditorDialog` (Modifica › Ricette…, modalità modifica): crea le ricette e sceglie i tag.
- `SaveRecipeDialog` (esercizio): nome con cui salvare i valori attuali, con anteprima.
- `LoadRecipeDialog` (esercizio): scelta di una ricetta salvata, confronto con i valori attuali
  e conferma prima di scrivere nei tag.
"""

from __future__ import annotations

import copy
from typing import Any, Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from scada_core.models import TagValue
from scada_core.registry import TagRegistry

from .macros import format_value
from .project import HmiProject
from .recipes import RecipeData, RecipeError, RecipeSpec, RecipeStore, clean_name, new_recipe_id

MUTED = "color:#8a949e;"
WARN = "#e67e22"


def _value_text(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:g}".replace(".", ",")
    return format_value(value) if isinstance(value, bool) else str(value)


def _unit(registry: TagRegistry, name: str) -> str:
    return registry.get(name).extra.get("unit", "") if name in registry else ""


# ---- editor (modalità modifica) ---------------------------------------------------------------
class RecipeEditorDialog(QDialog):
    """Ricette del progetto: nome, descrizione e tag. Le modifiche valgono con OK."""

    def __init__(self, project: HmiProject, registry: TagRegistry, store: RecipeStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project = project
        self.registry = registry
        self.store = store
        self.recipes: list[RecipeSpec] = [copy.deepcopy(r) for r in project.recipes]
        self.result_recipes: list[RecipeSpec] | None = None
        self._loading = False
        self.setWindowTitle("Ricette")
        self.resize(980, 640)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.recipe_list = QListWidget()
        left_layout.addWidget(self.recipe_list, 1)
        buttons = QHBoxLayout()
        for text, slot in (("Nuova", self.new_recipe), ("Duplica", self.duplicate_recipe), ("Elimina", self.delete_recipe)):
            button = QPushButton(text)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        left_layout.addLayout(buttons)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        general = QGroupBox("Ricetta")
        form = QFormLayout(general)
        self.name_edit = QLineEdit()
        self.id_label = QLabel()
        self.id_label.setStyleSheet(MUTED)
        name_row = QHBoxLayout()
        name_row.addWidget(self.name_edit, 1)
        name_row.addWidget(self.id_label)
        form.addRow("Nome", name_row)
        self.description_edit = QLineEdit()
        self.description_edit.setPlaceholderText("facoltativa, es. parametri del formato in produzione")
        form.addRow("Descrizione", self.description_edit)
        self.folder_label = QLabel()
        self.folder_label.setStyleSheet(MUTED)
        self.folder_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("File salvati in", self.folder_label)
        self.users_label = QLabel()
        self.users_label.setStyleSheet(MUTED)
        self.users_label.setWordWrap(True)
        form.addRow("Usata da", self.users_label)
        right_layout.addWidget(general)

        tags_box = QGroupBox("Tag della ricetta")
        tags_layout = QVBoxLayout(tags_box)
        tools = QHBoxLayout()
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filtra per nome o descrizione…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._apply_filter)
        tools.addWidget(self.filter_edit, 1)
        select_all = QPushButton("Seleziona visibili")
        select_all.clicked.connect(lambda: self._check_visible(True))
        select_none = QPushButton("Deseleziona visibili")
        select_none.clicked.connect(lambda: self._check_visible(False))
        tools.addWidget(select_all)
        tools.addWidget(select_none)
        tags_layout.addLayout(tools)
        self.tag_list = QListWidget()
        for tag in registry:
            text = tag.name + (f"  —  {tag.description}" if tag.description else "")
            if not tag.writable:
                text += "   (sola lettura: non si può reimpostare)"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, tag.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            if not tag.writable:
                item.setForeground(QColor("#8a949e"))
            self.tag_list.addItem(item)
        self.tag_list.itemChanged.connect(self._on_tag_checked)
        tags_layout.addWidget(self.tag_list, 1)
        self.count_label = QLabel()
        self.count_label.setStyleSheet(MUTED)
        tags_layout.addWidget(self.count_label)
        hint = QLabel("Si possono scegliere anche tag di sola lettura: il loro valore viene salvato "
                      "(come riferimento) ma al caricamento non viene scritto.")
        hint.setWordWrap(True)
        hint.setStyleSheet(MUTED)
        tags_layout.addWidget(hint)
        right_layout.addWidget(tags_box, 1)
        self.detail = right

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([240, 740])
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        root = QVBoxLayout(self)
        root.addWidget(splitter, 1)
        root.addWidget(box)

        self.recipe_list.currentRowChanged.connect(self._load_recipe)
        self.name_edit.textChanged.connect(self._store_general)
        self.description_edit.textChanged.connect(self._store_general)
        for recipe in self.recipes:
            self.recipe_list.addItem(recipe.name)
        if self.recipes:
            self.recipe_list.setCurrentRow(0)
        else:
            self._load_recipe(-1)

    @property
    def current(self) -> RecipeSpec | None:
        row = self.recipe_list.currentRow()
        return self.recipes[row] if 0 <= row < len(self.recipes) else None

    def new_recipe(self, name: str = "") -> RecipeSpec:
        name = name or f"Ricetta {len(self.recipes) + 1}"
        recipe = RecipeSpec(new_recipe_id(name, [r.id for r in self.recipes]), name)
        self.recipes.append(recipe)
        self.recipe_list.addItem(recipe.name)
        self.recipe_list.setCurrentRow(len(self.recipes) - 1)
        self.name_edit.setFocus()
        self.name_edit.selectAll()
        return recipe

    def duplicate_recipe(self) -> None:
        source = self.current
        if source is None:
            return
        copy_ = copy.deepcopy(source)
        copy_.name = f"{source.name} (copia)"
        copy_.id = new_recipe_id(copy_.name, [r.id for r in self.recipes])
        self.recipes.append(copy_)
        self.recipe_list.addItem(copy_.name)
        self.recipe_list.setCurrentRow(len(self.recipes) - 1)

    def delete_recipe(self) -> None:
        recipe = self.current
        if recipe is None:
            return
        users = self.project.recipe_users(recipe.id)
        saved = len(self.store.list(recipe))
        text = f"Eliminare la ricetta «{recipe.name}»?"
        if users:
            text += "\n\nÈ usata da: " + ", ".join(users) + " (resteranno senza ricetta)."
        if saved:
            text += f"\n\nI {saved} file salvati in {self.store.folder(recipe)} non vengono cancellati."
        if QMessageBox.question(self, "Elimina ricetta", text) != QMessageBox.StandardButton.Yes:
            return
        row = self.recipe_list.currentRow()
        del self.recipes[row]
        self.recipe_list.takeItem(row)

    def _load_recipe(self, row: int) -> None:
        recipe = self.recipes[row] if 0 <= row < len(self.recipes) else None
        self.detail.setEnabled(recipe is not None)
        self._loading = True
        try:
            self.name_edit.setText(recipe.name if recipe else "")
            self.description_edit.setText(recipe.description if recipe else "")
            self.id_label.setText(f"id: {recipe.id}" if recipe else "")
            self.folder_label.setText(str(self.store.folder(recipe)) if recipe else "")
            users = self.project.recipe_users(recipe.id) if recipe else []
            self.users_label.setText(", ".join(users) if users else "nessun pulsante o macro (aggiungi un «Pulsante ricetta»)")
            selected = set(recipe.tags) if recipe else set()
            for i in range(self.tag_list.count()):
                item = self.tag_list.item(i)
                item.setCheckState(Qt.CheckState.Checked if item.data(Qt.ItemDataRole.UserRole) in selected else Qt.CheckState.Unchecked)
        finally:
            self._loading = False
        self._update_count()

    def _store_general(self) -> None:
        recipe = self.current
        if recipe is None or self._loading:
            return
        recipe.name = self.name_edit.text().strip() or recipe.id
        recipe.description = self.description_edit.text().strip()
        self.recipe_list.item(self.recipe_list.currentRow()).setText(recipe.name)

    def _on_tag_checked(self, item: QListWidgetItem) -> None:
        recipe = self.current
        if recipe is None or self._loading:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked and name not in recipe.tags:
            recipe.tags.append(name)
        elif item.checkState() != Qt.CheckState.Checked and name in recipe.tags:
            recipe.tags.remove(name)
        self._update_count()

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for i in range(self.tag_list.count()):
            item = self.tag_list.item(i)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    def _check_visible(self, checked: bool) -> None:
        for i in range(self.tag_list.count()):
            item = self.tag_list.item(i)
            if not item.isHidden():
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def _update_count(self) -> None:
        recipe = self.current
        if recipe is None:
            self.count_label.setText("")
            return
        missing = [t for t in recipe.tags if t not in self.registry]
        text = f"{len(recipe.tags)} tag selezionati"
        if missing:
            text += f" — non più nella tabella tag: {', '.join(missing)}"
        self.count_label.setText(text)

    def accept(self) -> None:
        problems = [p for r in self.recipes for p in r.problems(self.registry) if "sola lettura" not in p and "non è scrivibile" not in p]
        if problems:
            answer = QMessageBox.question(self, "Ricette incomplete", "• " + "\n• ".join(problems[:12]) + "\n\nSalvare comunque?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.result_recipes = self.recipes
        super().accept()


# ---- esercizio --------------------------------------------------------------------------------
def _fill_table(table: QTableWidget, rows: list[list[str]], highlight: set[int] | None = None) -> None:
    table.setRowCount(len(rows))
    for r, cells in enumerate(rows):
        for c, text in enumerate(cells):
            item = QTableWidgetItem(text)
            if "Valore" in table.horizontalHeaderItem(c).text():
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if highlight and r in highlight:
                item.setForeground(QColor(WARN))
            table.setItem(r, c, item)


def _table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    table.verticalHeader().hide()
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    return table


class SaveRecipeDialog(QDialog):
    """Nome con cui salvare; mostra i valori che verranno salvati."""

    def __init__(
        self, recipe: RecipeSpec, store: RecipeStore, values: dict[str, Any], missing: list[str],
        registry: TagRegistry, parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.recipe = recipe
        self.store = store
        self.setWindowTitle(f"Salva ricetta — {recipe.name}")
        self.resize(560, 480)
        self.name_combo = QComboBox()
        self.name_combo.setEditable(True)
        self.name_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.name_combo.addItem("")
        for data in store.list(recipe):
            self.name_combo.addItem(data.name)
        self.name_combo.setCurrentIndex(0)
        self.name_combo.lineEdit().setPlaceholderText("nome della ricetta, es. Vasetto 250 g")
        form = QFormLayout()
        form.addRow("Nome", self.name_combo)
        table = _table(["Tag", "Valore attuale", "Unità"])
        rows = [[n, _value_text(values.get(n)) if n in values else "non disponibile", _unit(registry, n)] for n in recipe.tags]
        _fill_table(table, rows, {i for i, n in enumerate(recipe.tags) if n in missing})
        note = QLabel()
        note.setWordWrap(True)
        if missing:
            note.setText(f"<span style='color:{WARN}'>Senza un valore valido (non verranno salvati): "
                         f"{', '.join(missing)}</span>")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Salva", QDialogButtonBox.ButtonRole.AcceptRole).setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(table, 1)
        layout.addWidget(note)
        layout.addWidget(buttons)
        self.chosen_name = ""

    def accept(self) -> None:
        try:
            name = clean_name(self.name_combo.currentText())
        except RecipeError as exc:
            QMessageBox.warning(self, "Salva ricetta", f"Nome non valido: {exc}")
            return
        if self.store.exists(self.recipe, name):
            answer = QMessageBox.question(self, "Salva ricetta", f"La ricetta «{name}» esiste già. Sovrascriverla?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.chosen_name = name
        super().accept()


class LoadRecipeDialog(QDialog):
    """Elenco delle ricette salvate e confronto con i valori attuali; il caricamento si conferma."""

    def __init__(
        self, recipe: RecipeSpec, store: RecipeStore, registry: TagRegistry,
        last_value: Callable[[str], TagValue | None], parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.recipe = recipe
        self.store = store
        self.registry = registry
        self.last_value = last_value
        self.chosen: RecipeData | None = None
        self.setWindowTitle(f"Carica ricetta — {recipe.name}")
        self.resize(820, 520)

        self.files = QListWidget()
        self.files.currentRowChanged.connect(self._show)
        self.delete_button = QPushButton("Elimina…")
        self.delete_button.clicked.connect(self._delete)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(QLabel("Ricette salvate"))
        left_layout.addWidget(self.files, 1)
        left_layout.addWidget(self.delete_button)

        self.table = _table(["Tag", "Valore salvato", "Valore attuale", "Unità"])
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setStyleSheet(MUTED)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(self.table, 1)
        right_layout.addWidget(self.info)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([250, 570])
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.load_button = self.buttons.addButton("Carica nei tag", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(splitter, 1)
        layout.addWidget(self.buttons)
        self.saved: list[RecipeData] = []
        self.refresh()

    def refresh(self) -> None:
        self.saved = self.store.list(self.recipe)
        self.files.clear()
        for data in self.saved:
            self.files.addItem(f"{data.name}\n   {data.saved_text}")
        if self.saved:
            self.files.setCurrentRow(0)
        else:
            self._show(-1)
            self.info.setText(f"Nessuna ricetta salvata in {self.store.folder(self.recipe)}")

    @property
    def current(self) -> RecipeData | None:
        row = self.files.currentRow()
        return self.saved[row] if 0 <= row < len(self.saved) else None

    def _show(self, row: int) -> None:
        data = self.saved[row] if 0 <= row < len(self.saved) else None
        self.load_button.setEnabled(data is not None)
        self.delete_button.setEnabled(data is not None)
        if data is None:
            self.table.setRowCount(0)
            return
        rows, changed = [], set()
        for i, name in enumerate(self.recipe.tags):
            saved = data.values.get(name)
            current = self.last_value(name)
            current_value = current.value if current is not None and current.is_good else None
            rows.append([name, _value_text(saved) if name in data.values else "non salvato",
                         _value_text(current_value), _unit(self.registry, name)])
            if name in data.values and str(_value_text(saved)) != str(_value_text(current_value)):
                changed.add(i)
        _fill_table(self.table, rows, changed)
        extra = [n for n in data.values if n not in self.recipe.tags]
        text = f"{len(changed)} valori diversi da quelli attuali (in arancione). File: {data.path}"
        if extra:
            text += f"\nNel file ci sono tag che non fanno più parte della ricetta (ignorati): {', '.join(extra)}"
        self.info.setText(text)

    def _delete(self) -> None:
        data = self.current
        if data is None:
            return
        if QMessageBox.question(self, "Elimina ricetta", f"Eliminare la ricetta salvata «{data.name}»?") != QMessageBox.StandardButton.Yes:
            return
        try:
            if data.path is not None:
                data.path.unlink()
        except OSError as exc:
            QMessageBox.critical(self, "Elimina ricetta", f"Eliminazione non riuscita: {exc}")
        self.refresh()

    def accept(self) -> None:
        data = self.current
        if data is None:
            return
        answer = QMessageBox.question(
            self, "Carica ricetta",
            f"Scrivere nei tag i valori della ricetta «{data.name}»?\nI valori vengono inviati subito al PLC.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.chosen = data
        super().accept()
