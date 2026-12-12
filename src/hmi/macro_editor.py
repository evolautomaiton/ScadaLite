"""Editor delle macro del progetto (modalità modifica, menu Modifica > Macro…).

A sinistra l'elenco delle macro; a destra nome, conferma, evento di avvio e i passi. I passi
stanno in un albero: un "Se…" ha due rami, "allora" e "altrimenti", che contengono altri passi.
Sotto l'albero i campi del passo selezionato; ogni modifica si vede subito nell'albero.
"""

from __future__ import annotations

import copy
from typing import Any, Callable

import yaml
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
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
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from scada_core.registry import TagRegistry

from .macros import (
    MATCH_LABELS,
    MATCHES,
    OP_LABELS,
    OPS,
    STEP_LABELS,
    STEP_TYPES,
    WRITE_STEPS,
    MacroSpec,
    describe_step,
    format_value,
    new_macro_id,
    normalize_condition,
    normalize_steps,
)
from .project import HmiProject

ROLE = Qt.ItemDataRole.UserRole
BRANCH_LABELS = {"then": "allora", "else": "altrimenti"}


def parse_literal(text: str) -> Any:
    """Valore scritto dall'utente: true/false, numeri (anche con la virgola), altrimenti testo."""
    text = text.strip()
    if not text:
        return ""
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError:
        return text
    if isinstance(value, str):
        try:
            return float(text.replace(",", "."))   # 12,5 con la virgola decimale
        except ValueError:
            return text
    return value if isinstance(value, (bool, int, float)) else text


def literal_text(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return format_value(value).strip("'")


def tag_combo(registry: TagRegistry, current: str = "", *, writable: bool = False) -> QComboBox:
    """Elenco dei tag del progetto con ricerca; i tag scrivibili in testa se servono per scrivere."""
    combo = QComboBox()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    tags = sorted(registry, key=lambda t: (writable and not t.writable, t.name.lower()))
    for tag in tags:
        combo.addItem(tag.name)
        index = combo.count() - 1
        combo.setItemData(index, f"{tag.data_type.value}{' · scrivibile' if tag.writable else ''}\n{tag.description}", Qt.ItemDataRole.ToolTipRole)
        if writable and not tag.writable:
            combo.setItemData(index, QColor("#8a949e"), Qt.ItemDataRole.ForegroundRole)
    completer = QCompleter(registry.names(), combo)
    completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    completer.setFilterMode(Qt.MatchFlag.MatchContains)
    combo.setCompleter(completer)
    combo.setCurrentText(current)
    combo.lineEdit().setPlaceholderText("scegli un tag")
    return combo


# ---- condizioni ---------------------------------------------------------------------
class ConditionEdit(QWidget):
    """Confronti (tag, operatore, valore o altro tag) uniti con E oppure O."""

    changed = Signal()
    COLUMNS = ("Tag", "", "Confronta con", "Valore / tag")

    def __init__(self, registry: TagRegistry, condition: Any = None) -> None:
        super().__init__()
        self.registry = registry
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.addWidget(QLabel("Vera se sono"))
        self.match_combo = QComboBox()
        for match in MATCHES:
            self.match_combo.addItem(MATCH_LABELS[match], match)
        self.match_combo.currentIndexChanged.connect(self.changed)
        top.addWidget(self.match_combo)
        top.addStretch(1)
        add = QPushButton("+ Confronto")
        add.clicked.connect(lambda: self.add_row())
        remove = QPushButton("Rimuovi")
        remove.clicked.connect(self.remove_row)
        top.addWidget(add)
        top.addWidget(remove)
        layout.addLayout(top)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 64)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setMinimumHeight(118)   # intestazione e almeno tre confronti visibili
        layout.addWidget(self.table)
        self.set_value(condition)

    def set_value(self, condition: Any) -> None:
        group = normalize_condition(condition)
        self.match_combo.setCurrentIndex(max(0, self.match_combo.findData(group["match"])))
        self.table.setRowCount(0)
        for item in group["items"]:
            self.add_row(item)

    def add_row(self, item: dict[str, Any] | None = None) -> None:
        item = item or {"tag": "", "op": "=", "value": True}
        row = self.table.rowCount()
        self.table.insertRow(row)
        tag = tag_combo(self.registry, item.get("tag", ""))
        op = QComboBox()
        for code in OPS:
            op.addItem(OP_LABELS[code], code)
        op.setCurrentIndex(max(0, op.findData(item.get("op", "="))))
        kind = QComboBox()
        kind.addItem("valore", "value")
        kind.addItem("tag", "ref")
        target = QComboBox()
        target.setEditable(True)
        target.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.table.setCellWidget(row, 0, tag)
        self.table.setCellWidget(row, 1, op)
        self.table.setCellWidget(row, 2, kind)
        self.table.setCellWidget(row, 3, target)
        by_ref = bool(item.get("ref"))
        kind.setCurrentIndex(1 if by_ref else 0)
        self._fill_target(target, by_ref)
        target.setCurrentText(item["ref"] if by_ref else literal_text(item.get("value", True)))
        kind.currentIndexChanged.connect(lambda _i, k=kind, t=target: (self._fill_target(t, k.currentData() == "ref"), self.changed.emit()))
        for widget in (tag, target):
            widget.currentTextChanged.connect(lambda _t: self.changed.emit())
        op.currentIndexChanged.connect(lambda _i: self.changed.emit())
        self.table.setRowHeight(row, 30)
        self.changed.emit()

    def _fill_target(self, combo: QComboBox, by_ref: bool) -> None:
        text = combo.currentText()
        combo.clear()
        if by_ref:
            combo.addItems(sorted(self.registry.names(), key=str.lower))
            combo.lineEdit().setPlaceholderText("scegli un tag")
        else:
            combo.addItems(["true", "false", "0", "1"])
            combo.lineEdit().setPlaceholderText("es. true, 80, 12,5")
        combo.setCurrentText(text if not by_ref or text in self.registry else "")

    def remove_row(self) -> None:
        row = self.table.currentRow()
        if row < 0 and self.table.rowCount():
            row = self.table.rowCount() - 1
        if row >= 0:
            self.table.removeRow(row)
            self.changed.emit()

    def value(self) -> dict[str, Any]:
        items = []
        for row in range(self.table.rowCount()):
            tag = self.table.cellWidget(row, 0).currentText().strip()
            if not tag:
                continue
            entry: dict[str, Any] = {"tag": tag, "op": self.table.cellWidget(row, 1).currentData()}
            target = self.table.cellWidget(row, 3).currentText()
            if self.table.cellWidget(row, 2).currentData() == "ref":
                entry["ref"] = target.strip()
            else:
                entry["value"] = parse_literal(target)
            items.append(entry)
        return {"match": self.match_combo.currentData(), "items": items}


# ---- passo selezionato ----------------------------------------------------------------
class StepEditor(QGroupBox):
    """Campi del passo selezionato; a ogni modifica emette `changed` con il passo aggiornato."""

    changed = Signal(dict)

    def __init__(
        self,
        registry: TagRegistry,
        pages: dict[str, str],
        macros: Callable[[], dict[str, str]],
        popups: dict[str, list[str]] | None = None,
        recipes: dict[str, str] | None = None,
    ) -> None:
        """`popups`: pagine pop-up con i parametri che usano (id -> nomi); `recipes`: ricette (id -> nome)."""
        super().__init__("Passo selezionato")
        self.registry = registry
        self.pages = pages
        self.macros = macros
        self.popups = popups or {}
        self.recipes = recipes or {}
        self.step: dict[str, Any] | None = None
        self.form = QFormLayout(self)
        self._show_empty()

    def _clear(self) -> None:
        while self.form.rowCount():
            self.form.removeRow(0)

    def _show_empty(self, text: str = "Seleziona un passo, oppure aggiungine uno con «Aggiungi passo».") -> None:
        self._clear()
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet("color:#8a949e;")
        self.form.addRow(label)

    def set_step(self, step: dict[str, Any] | None, branch: str | None = None) -> None:
        self.step = dict(step) if step else None
        if branch:
            self._show_empty(f"Ramo «{BRANCH_LABELS[branch]}»: i passi aggiunti con questo ramo selezionato finiscono qui dentro.")
            return
        if step is None:
            self._show_empty()
            return
        self._clear()
        kind = step["do"]
        self.form.addRow("Tipo", QLabel(f"<b>{STEP_LABELS[kind]}</b>"))
        if kind in WRITE_STEPS:
            combo = tag_combo(self.registry, step.get("tag", ""), writable=True)
            combo.currentTextChanged.connect(lambda text: self._set("tag", text.strip()))
            self.form.addRow("Tag", combo)
        if kind == "set":
            source = QComboBox()
            source.addItem("un valore", "value")
            source.addItem("il valore di un altro tag", "ref")
            value_edit = QLineEdit(literal_text(step.get("value", "")))
            value_edit.setPlaceholderText("es. true, 1, 12,5, testo")
            ref = tag_combo(self.registry, step.get("ref", ""))
            by_ref = bool(step.get("ref"))
            source.setCurrentIndex(1 if by_ref else 0)
            value_edit.setVisible(not by_ref)
            ref.setVisible(by_ref)

            def on_source(_i: int) -> None:
                use_ref = source.currentData() == "ref"
                value_edit.setVisible(not use_ref)
                ref.setVisible(use_ref)
                if use_ref:
                    self._set_many(ref=ref.currentText().strip(), value=None)
                else:
                    self._set_many(ref=None, value=parse_literal(value_edit.text()))

            source.currentIndexChanged.connect(on_source)
            value_edit.textChanged.connect(lambda text: self._set("value", parse_literal(text)))
            ref.currentTextChanged.connect(lambda text: self._set("ref", text.strip()))
            box = QWidget()
            row = QHBoxLayout(box)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(value_edit, 1)
            row.addWidget(ref, 1)
            self.form.addRow("Scrivi", source)
            self.form.addRow("", box)
        elif kind == "add":
            amount = QLineEdit(literal_text(step.get("value", 1)))
            amount.setPlaceholderText("es. 1, -5, 0,5")
            amount.textChanged.connect(lambda text: self._set("value", parse_literal(text)))
            self.form.addRow("Quantità", amount)
        elif kind in ("pulse", "wait"):
            self.form.addRow("Durata [ms]", self._ms_spin("ms", int(step.get("ms", 500 if kind == "pulse" else 1000))))
        elif kind in ("wait_until", "if"):
            condition = ConditionEdit(self.registry, step.get("when"))
            condition.changed.connect(lambda: self._set("when", condition.value()))
            self.form.addRow("Condizione", condition)
            if kind == "wait_until":
                self.form.addRow("Tempo massimo [ms]", self._ms_spin("timeout_ms", int(step.get("timeout_ms", 10000) or 0), "0 = senza limite"))
                hint = QLabel("Scaduto il tempo la macro si ferma con un errore.")
                hint.setStyleSheet("color:#8a949e;")
                self.form.addRow("", hint)
        elif kind == "page":
            combo = QComboBox()
            for page_id, title in self.pages.items():
                combo.addItem(f"{title}  ({page_id})", page_id)
            combo.setCurrentIndex(max(0, combo.findData(step.get("page"))))
            combo.currentIndexChanged.connect(lambda _i: self._set("page", combo.currentData()))
            if not step.get("page") and combo.count():
                self._set("page", combo.currentData())
            self.form.addRow("Pagina", combo)
        elif kind == "popup":
            self._popup_fields(step)
        elif kind == "close_popup":
            hint = QLabel("Chiude la finestra pop-up da cui è partita la macro (es. dopo il comando); "
                          "se la macro non è partita da una pop-up le chiude tutte.")
            hint.setWordWrap(True)
            self.form.addRow(hint)
        elif kind in ("recipe_save", "recipe_load"):
            self._recipe_fields(step, save=kind == "recipe_save")
        elif kind == "message":
            text = QLineEdit(str(step.get("text", "")))
            text.setPlaceholderText("testo mostrato nella barra di stato")
            text.textChanged.connect(lambda value: self._set("text", value))
            self.form.addRow("Testo", text)
        elif kind == "macro":
            combo = QComboBox()
            for macro_id, name in self.macros().items():
                combo.addItem(f"{name}  ({macro_id})", macro_id)
            combo.setCurrentIndex(max(0, combo.findData(step.get("macro"))))
            combo.currentIndexChanged.connect(lambda _i: self._set("macro", combo.currentData()))
            if not step.get("macro") and combo.count():
                self._set("macro", combo.currentData())
            self.form.addRow("Macro", combo)
        elif kind == "stop":
            self.form.addRow(QLabel("La macro termina qui (utile dentro un ramo «se»)."))

    def _recipe_fields(self, step: dict[str, Any], *, save: bool) -> None:
        combo = QComboBox()
        for recipe_id, name in self.recipes.items():
            combo.addItem(f"{name}  ({recipe_id})", recipe_id)
        current = step.get("recipe")
        if current and combo.findData(current) < 0:
            combo.addItem(f"{current}  (inesistente)", current)
        if not combo.count():
            self.form.addRow(QLabel("Nessuna ricetta nel progetto: creala da Modifica › Ricette…"))
            return
        combo.setCurrentIndex(max(0, combo.findData(current)))
        combo.currentIndexChanged.connect(lambda _i: self._set("recipe", combo.currentData()))
        if not current:
            self._set("recipe", combo.currentData())
        self.form.addRow("Ricetta", combo)
        name = QLineEdit(str(step.get("name") or ""))
        name.setPlaceholderText("vuoto = lo sceglie l'operatore")
        name.textChanged.connect(lambda text: self._set("name", text.strip() or None))
        self.form.addRow("Nome", name)
        hint = QLabel(
            "Salva i valori attuali dei tag della ricetta con questo nome (sovrascrive se esiste già)."
            if save else
            "Scrive nei tag della ricetta i valori salvati con questo nome."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8a949e;")
        self.form.addRow("", hint)

    def _popup_fields(self, step: dict[str, Any]) -> None:
        combo = QComboBox()
        for page_id in self.popups:
            combo.addItem(f"{self.pages.get(page_id, page_id)}  ({page_id})", page_id)
        current = step.get("page")
        if current and combo.findData(current) < 0:
            combo.addItem(f"{current}  (non è una pop-up)", current)
        combo.setCurrentIndex(max(0, combo.findData(current)))
        if not combo.count():
            self.form.addRow(QLabel("Nessuna finestra pop-up nel progetto: creala da Pagina › Nuova finestra pop-up…"))
            return
        if not current:
            self.step["page"] = combo.currentData()   # type: ignore[index]
            self.changed.emit(dict(self.step))         # type: ignore[arg-type]

        def page_changed(_i: int) -> None:
            self._set("page", combo.currentData())
            self.set_step(self.step)    # parametri della nuova pagina

        combo.currentIndexChanged.connect(page_changed)
        self.form.addRow("Pop-up", combo)
        params = dict(step.get("params") or {})
        used = self.popups.get(combo.currentData(), [])
        names = used + [n for n in params if n not in used]
        if not names:
            hint = QLabel("La pagina non usa parametri: scrivi negli oggetti {nome} al posto del tag per renderla parametrica.")
            hint.setWordWrap(True)
            hint.setStyleSheet("color:#8a949e;")
            self.form.addRow("Parametri", hint)
            return
        hint = QLabel("Per ogni parametro: il nome di un tag (es. M1_Start) oppure un testo (es. 1, Pompa nord).")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8a949e;")
        self.form.addRow("Parametri", hint)
        self._params = params
        for name in names:
            value = tag_combo(self.registry, params.get(name, ""))
            value.lineEdit().setPlaceholderText("tag o testo")
            value.currentTextChanged.connect(lambda text, n=name: self._set_param(n, text))
            label = QLabel(f"{{{name}}}")
            if name not in used:
                label.setStyleSheet("color:#8a949e;")
                label.setToolTip("parametro non usato dalla pagina: lascialo vuoto per toglierlo")
            elif not params.get(name):
                label.setStyleSheet("color:#f39c12;")
                label.setToolTip("parametro usato dalla pagina: manca il valore")
            self.form.addRow(label, value)

    def _set_param(self, name: str, text: str) -> None:
        params = dict((self.step or {}).get("params") or {})
        if text.strip():
            params[name] = text.strip()
        else:
            params.pop(name, None)
        self._set("params", params)

    def _ms_spin(self, key: str, value: int, special: str = "") -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(0, 24 * 3600 * 1000)
        spin.setSingleStep(100)
        spin.setValue(value)
        if special:
            spin.setSpecialValueText(special)
        spin.valueChanged.connect(lambda v: self._set(key, v))
        if key not in (self.step or {}):
            self._set(key, value)
        return spin

    def _set(self, key: str, value: Any) -> None:
        self._set_many(**{key: value})

    def _set_many(self, **values: Any) -> None:
        if self.step is None:
            return
        for key, value in values.items():
            if value is None:
                self.step.pop(key, None)
            else:
                self.step[key] = value
        self.changed.emit(dict(self.step))


# ---- dialogo --------------------------------------------------------------------------
class MacroEditorDialog(QDialog):
    def __init__(
        self,
        project: HmiProject,
        registry: TagRegistry,
        parent: QWidget | None = None,
        *,
        run_macro: Callable[[MacroSpec], bool] | None = None,
    ) -> None:
        """`run_macro`: esegue subito una macro (pulsante «Esegui ora»); None = pulsante assente."""
        super().__init__(parent)
        self.project = project
        self.registry = registry
        self.run_macro = run_macro
        self.setWindowTitle("Macro")
        self.resize(1100, 840)
        self._loading = False
        self.macros: list[MacroSpec] = [copy.deepcopy(m) for m in project.macros]
        self.result_macros: list[MacroSpec] | None = None

        root = QVBoxLayout(self)
        splitter = QSplitter()
        root.addWidget(splitter, 1)

        # elenco macro
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.macro_list = QListWidget()
        left_layout.addWidget(self.macro_list, 1)
        buttons = QHBoxLayout()
        for text, slot in (("Nuova", self.new_macro), ("Duplica", self.duplicate_macro), ("Elimina", self.delete_macro)):
            button = QPushButton(text)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        left_layout.addLayout(buttons)
        splitter.addWidget(left)

        # macro selezionata
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        general = QGroupBox("Macro")
        form = QFormLayout(general)
        self.name_edit = QLineEdit()
        self.id_label = QLabel()
        self.id_label.setStyleSheet("color:#8a949e;")
        name_row = QHBoxLayout()
        name_row.addWidget(self.name_edit, 1)
        name_row.addWidget(self.id_label)
        form.addRow("Nome", name_row)
        self.confirm_edit = QLineEdit()
        self.confirm_edit.setPlaceholderText("vuoto = nessuna conferma (vale per l'avvio da pulsante)")
        form.addRow("Conferma", self.confirm_edit)
        self.trigger_check = QCheckBox("Avvia da sola quando questa condizione diventa vera (evento, solo in esercizio)")
        form.addRow("Evento", self.trigger_check)
        self.trigger_edit = ConditionEdit(registry)
        self.trigger_edit.setMaximumHeight(160)
        form.addRow("", self.trigger_edit)
        self.users_label = QLabel()
        self.users_label.setWordWrap(True)
        self.users_label.setStyleSheet("color:#8a949e;")
        form.addRow("Avviata da", self.users_label)
        right_layout.addWidget(general)

        steps_box = QGroupBox("Passi (eseguiti dall'alto in basso)")
        steps_layout = QVBoxLayout(steps_box)
        tools = QHBoxLayout()
        self.add_button = QToolButton()
        self.add_button.setText("＋ Aggiungi passo")
        self.add_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.add_button)
        for kind in STEP_TYPES:
            menu.addAction(STEP_LABELS[kind], lambda k=kind: self.add_step(k))
        self.add_button.setMenu(menu)
        tools.addWidget(self.add_button)
        for text, tip, slot in (
            ("Duplica", "Copia il passo selezionato (con il suo contenuto)", self.duplicate_step),
            ("Elimina", "Elimina il passo selezionato", self.delete_step),
            ("↑", "Sposta su", lambda: self.move_step(-1)),
            ("↓", "Sposta giù", lambda: self.move_step(1)),
        ):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            tools.addWidget(button)
        tools.addStretch(1)
        steps_layout.addLayout(tools)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumHeight(150)
        steps_layout.addWidget(self.tree, 1)
        self.step_editor = StepEditor(registry, {p.id: p.title for p in project.pages}, self._macro_names,
                                      {p.id: project.page_params(p) for p in project.pages if p.popup},
                                      {r.id: r.name for r in project.recipes})
        steps_layout.addWidget(self.step_editor)
        right_layout.addWidget(steps_box, 1)
        splitter.addWidget(right)
        splitter.setSizes([230, 850])

        bottom = QHBoxLayout()
        self.run_button = QPushButton("▶ Esegui ora")
        self.run_button.setToolTip("Esegue la macro così come è impostata qui: scrive davvero sui tag del PLC")
        self.run_button.clicked.connect(self.run_current)
        self.run_button.setVisible(run_macro is not None)
        bottom.addWidget(self.run_button)
        bottom.addStretch(1)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        bottom.addWidget(box)
        root.addLayout(bottom)

        self.macro_list.currentRowChanged.connect(self._load_macro)
        self.name_edit.textChanged.connect(self._store_general)
        self.confirm_edit.textChanged.connect(self._store_general)
        self.trigger_check.toggled.connect(self._store_general)
        self.trigger_edit.changed.connect(self._store_general)
        self.tree.currentItemChanged.connect(lambda item, _prev: self._select_step(item))
        self.step_editor.changed.connect(self._step_changed)

        for macro in self.macros:
            self._add_macro_item(macro)
        if self.macros:
            self.macro_list.setCurrentRow(0)
        else:
            self._load_macro(-1)

    # ---- elenco macro ----
    @property
    def current(self) -> MacroSpec | None:
        row = self.macro_list.currentRow()
        return self.macros[row] if 0 <= row < len(self.macros) else None

    def _macro_names(self) -> dict[str, str]:
        return {m.id: m.name for m in self.macros}

    def _add_macro_item(self, macro: MacroSpec) -> None:
        item = QListWidgetItem()
        self.macro_list.addItem(item)
        self._refresh_macro_item(self.macro_list.count() - 1)

    def _refresh_macro_item(self, row: int) -> None:
        macro = self.macros[row]
        item = self.macro_list.item(row)
        item.setText(macro.name + ("   ⚡" if macro.trigger else ""))
        item.setToolTip(f"id {macro.id}" + ("\nha un evento di avvio" if macro.trigger else ""))

    def new_macro(self) -> MacroSpec:
        name = f"Macro {len(self.macros) + 1}"
        macro = MacroSpec(id=new_macro_id(name, [m.id for m in self.macros]), name=name)
        self.macros.append(macro)
        self._add_macro_item(macro)
        self.macro_list.setCurrentRow(len(self.macros) - 1)
        self.name_edit.setFocus()
        self.name_edit.selectAll()
        return macro

    def duplicate_macro(self) -> None:
        source = self.current
        if source is None:
            return
        self._commit_steps()
        macro = copy.deepcopy(source)
        macro.name = f"{source.name} (copia)"
        macro.id = new_macro_id(macro.name, [m.id for m in self.macros])
        self.macros.append(macro)
        self._add_macro_item(macro)
        self.macro_list.setCurrentRow(len(self.macros) - 1)

    def delete_macro(self) -> None:
        macro = self.current
        if macro is None:
            return
        users = self.project.macro_users(macro.id) + [f"macro {m.name}" for m in self.macros if m is not macro and macro.id in m.called_macros()]
        users = list(dict.fromkeys(users))
        text = f"Eliminare la macro «{macro.name}»?"
        if users:
            text += "\n\nÈ usata da: " + ", ".join(users) + ".\nQuei comandi resteranno senza macro."
        if QMessageBox.question(self, "Elimina macro", text) != QMessageBox.StandardButton.Yes:
            return
        row = self.macro_list.currentRow()
        self._loading = True
        del self.macros[row]
        self.macro_list.takeItem(row)
        self._loading = False
        self._load_macro(self.macro_list.currentRow())

    def _load_macro(self, row: int) -> None:
        self._loading = True
        try:
            macro = self.macros[row] if 0 <= row < len(self.macros) else None
            for widget in (self.name_edit, self.confirm_edit, self.trigger_check, self.trigger_edit, self.tree, self.add_button, self.run_button):
                widget.setEnabled(macro is not None)
            self.name_edit.setText(macro.name if macro else "")
            self.id_label.setText(f"id {macro.id}" if macro else "")
            self.confirm_edit.setText(macro.confirm if macro else "")
            self.trigger_check.setChecked(bool(macro and macro.trigger))
            self.trigger_edit.set_value(macro.trigger if macro else None)
            self.trigger_edit.setEnabled(bool(macro and macro.trigger))
            users = self.project.macro_users(macro.id) if macro else []
            self.users_label.setText(", ".join(users) if users else "nessun pulsante o pagina: aggiungi un «Pulsante macro», imposta la macro nelle proprietà di una pagina o un evento")
            self.tree.clear()
            if macro:
                self._fill_tree(self.tree.invisibleRootItem(), macro.steps)
                self.tree.expandAll()
            self.step_editor.set_step(None)
        finally:
            self._loading = False
        self._last_row = row

    def _store_general(self) -> None:
        macro = self.current
        if self._loading or macro is None:
            return
        macro.name = self.name_edit.text().strip() or macro.id
        macro.confirm = self.confirm_edit.text().strip()
        self.trigger_edit.setEnabled(self.trigger_check.isChecked())
        if self.trigger_check.isChecked() and not self.trigger_edit.table.rowCount():
            self._loading = True
            self.trigger_edit.add_row()
            self._loading = False
        trigger = self.trigger_edit.value() if self.trigger_check.isChecked() else None
        macro.trigger = trigger if trigger and trigger["items"] else None
        self._refresh_macro_item(self.macro_list.currentRow())

    # ---- albero dei passi ----
    def _fill_tree(self, parent: QTreeWidgetItem, steps: list[dict[str, Any]]) -> None:
        for step in steps:
            self._make_step_item(parent, step)

    def _make_step_item(self, parent: QTreeWidgetItem, step: dict[str, Any], index: int | None = None) -> QTreeWidgetItem:
        data = {k: v for k, v in step.items() if k not in ("then", "else")}
        item = QTreeWidgetItem()
        item.setData(0, ROLE, data)
        item.setText(0, describe_step(data))
        if index is None:
            parent.addChild(item)
        else:
            parent.insertChild(index, item)
        if data["do"] == "if":
            for branch in ("then", "else"):
                child = QTreeWidgetItem([BRANCH_LABELS[branch]])
                child.setData(0, ROLE, {"branch": branch})
                font = QFont(child.font(0))
                font.setItalic(True)
                child.setFont(0, font)
                child.setForeground(0, QColor("#8a949e"))
                item.addChild(child)
                self._fill_tree(child, step.get(branch) or [])
            item.setExpanded(True)
        return item

    def _steps_of(self, parent: QTreeWidgetItem) -> list[dict[str, Any]]:
        steps = []
        for i in range(parent.childCount()):
            item = parent.child(i)
            step = dict(item.data(0, ROLE))
            if step.get("do") == "if":
                for j in range(item.childCount()):
                    branch = item.child(j)
                    step[branch.data(0, ROLE)["branch"]] = self._steps_of(branch)
            steps.append(step)
        return steps

    def _commit_steps(self) -> None:
        macro = self.current
        if macro is not None and not self._loading:
            macro.steps = normalize_steps(self._steps_of(self.tree.invisibleRootItem()))

    def add_step(self, kind: str) -> QTreeWidgetItem | None:
        if self.current is None:
            return None
        step: dict[str, Any] = {"do": kind}
        if kind in ("if", "wait_until"):
            step["when"] = {"match": "all", "items": []}
        if kind == "if":
            step.update(then=[], **{"else": []})
        if kind == "set":
            step["value"] = True
        selected = self.tree.currentItem()
        if selected is None:
            parent, index = self.tree.invisibleRootItem(), None
        elif "branch" in (selected.data(0, ROLE) or {}):
            parent, index = selected, None
        else:
            parent = selected.parent() or self.tree.invisibleRootItem()
            index = parent.indexOfChild(selected) + 1
        item = self._make_step_item(parent, step, index)
        parent.setExpanded(True)
        self.tree.setCurrentItem(item)
        self._commit_steps()
        return item

    def duplicate_step(self) -> None:
        item = self.tree.currentItem()
        if item is None or "branch" in (item.data(0, ROLE) or {}):
            return
        parent = item.parent() or self.tree.invisibleRootItem()
        step = copy.deepcopy(self._steps_of_single(item))
        copy_item = self._make_step_item(parent, step, parent.indexOfChild(item) + 1)
        self.tree.expandAll()
        self.tree.setCurrentItem(copy_item)
        self._commit_steps()

    def _steps_of_single(self, item: QTreeWidgetItem) -> dict[str, Any]:
        holder = QTreeWidgetItem()
        clone = item.clone()
        holder.addChild(clone)
        return self._steps_of(holder)[0]

    def delete_step(self) -> None:
        item = self.tree.currentItem()
        if item is None or "branch" in (item.data(0, ROLE) or {}):
            return
        parent = item.parent() or self.tree.invisibleRootItem()
        parent.removeChild(item)
        self._commit_steps()
        self._select_step(self.tree.currentItem())

    def move_step(self, delta: int) -> None:
        item = self.tree.currentItem()
        if item is None or "branch" in (item.data(0, ROLE) or {}):
            return
        parent = item.parent() or self.tree.invisibleRootItem()
        index = parent.indexOfChild(item)
        target = index + delta
        if not 0 <= target < parent.childCount():
            return
        expanded = [c.isExpanded() for c in self._all_items(item)]
        parent.takeChild(index)
        parent.insertChild(target, item)
        for child, state in zip(self._all_items(item), expanded):
            child.setExpanded(state)
        self.tree.setCurrentItem(item)
        self._commit_steps()

    def _all_items(self, item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
        items = [item]
        for i in range(item.childCount()):
            items += self._all_items(item.child(i))
        return items

    def _select_step(self, item: QTreeWidgetItem | None) -> None:
        data = item.data(0, ROLE) if item is not None else None
        if data and "branch" in data:
            self.step_editor.set_step(None, branch=data["branch"])
        else:
            self.step_editor.set_step(data)

    def _step_changed(self, step: dict[str, Any]) -> None:
        item = self.tree.currentItem()
        if item is None or "branch" in (item.data(0, ROLE) or {}):
            return
        item.setData(0, ROLE, step)
        item.setText(0, describe_step(step))
        self._commit_steps()

    # ---- esecuzione e conferma ----
    def run_current(self) -> None:
        macro = self.current
        if macro is None or self.run_macro is None:
            return
        self._commit_steps()
        problems = macro.problems(self.registry, {p.id for p in self.project.pages}, {m.id for m in self.macros},
                                  recipe_ids={r.id for r in self.project.recipes})
        text = f"Eseguire ora «{macro.name}»?\nI comandi vengono scritti davvero sui tag del PLC."
        if problems:
            text += "\n\nAttenzione:\n• " + "\n• ".join(problems)
        if QMessageBox.question(self, "Esegui macro", text) == QMessageBox.StandardButton.Yes:
            self.run_macro(copy.deepcopy(macro))

    def problems(self) -> list[str]:
        page_ids, macro_ids = {p.id for p in self.project.pages}, {m.id for m in self.macros}
        recipe_ids = {r.id for r in self.project.recipes}
        return [p for m in self.macros for p in m.problems(self.registry, page_ids, macro_ids, recipe_ids=recipe_ids)]

    def accept(self) -> None:
        self._commit_steps()
        problems = self.problems()
        if problems:
            shown = problems[:12] + ([f"… e altri {len(problems) - 12}"] if len(problems) > 12 else [])
            answer = QMessageBox.question(
                self,
                "Macro incomplete",
                "Alcune macro hanno problemi:\n\n• " + "\n• ".join(shown) + "\n\nSalvare comunque? I passi con problemi"
                " fermeranno la macro quando vengono eseguiti.",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.result_macros = self.macros
        super().accept()
