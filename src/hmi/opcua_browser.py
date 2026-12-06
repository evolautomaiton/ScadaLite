"""Navigazione dello spazio OPC UA per scegliere gli indirizzi dei tag (editor dei tag).

Albero a caricamento progressivo (i figli si leggono quando si apre un nodo) con tipo, accesso
e valore attuale delle variabili. Si può:
- impostare la variabile scelta come indirizzo del tag selezionato (con tipo e scrivibilità);
- aggiungere più variabili come nuovi tag.

Tutte le chiamate al server avvengono nel thread di `OpcUaBrowser`: la finestra non si blocca.
"""

from __future__ import annotations

from concurrent.futures import Future
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from plc_daemon.browse import OBJECTS_FOLDER, BrowseNode, OpcUaBrowser
from scada_core.config import ConfigFile
from scada_core.connections import ConnectionSpec

COLUMNS = ("Nome", "Tipo", "Accesso", "Valore", "Tag", "NodeId")
NODE_ROLE = Qt.ItemDataRole.UserRole
PATH_ROLE = Qt.ItemDataRole.UserRole + 1
LOADED_ROLE = Qt.ItemDataRole.UserRole + 2
DIM = QBrush(QColor("#8a949e"))


class _Signals(QObject):
    done = Signal(object, object)   # gestore, future completato


def _format_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        return f"{value:.6g}"
    text = str(value)
    return text if len(text) <= 40 else text[:39] + "…"


class OpcUaBrowserDialog(QDialog):
    """`existing`: NodeId → nome dei tag già presenti sulla connessione (marcati nell'albero).

    `assign_to`: nome del tag a cui si può assegnare l'indirizzo (None = solo aggiunta).
    Alla chiusura con OK: `assigned` (un nodo) oppure `added` (lista di (nodo, percorso)).
    """

    def __init__(
        self,
        config: ConfigFile,
        spec: ConnectionSpec,
        *,
        existing: dict[str, str] | None = None,
        assign_to: str | None = None,
        parent: QWidget | None = None,
        browser_factory: Callable[[ConfigFile, ConnectionSpec], OpcUaBrowser] = OpcUaBrowser.from_connection,
    ) -> None:
        super().__init__(parent)
        self.spec = spec
        self.existing = dict(existing or {})
        self.assign_to = assign_to
        self.assigned: BrowseNode | None = None
        self.added: list[tuple[BrowseNode, list[str]]] = []
        self.pending = 0            # richieste in corso (per i test e l'indicatore)
        self.connected = False
        self._closed = False
        self._signals = _Signals()
        self._signals.done.connect(self._dispatch)
        self.setWindowTitle(f"Sfoglia OPC UA — {spec.name}")
        self.resize(1000, 640)

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.status = QLabel()
        self.status.setWordWrap(True)
        top.addWidget(self.status, 1)
        self.reconnect_button = QPushButton("Riconnetti")
        self.reconnect_button.clicked.connect(self.reconnect)
        top.addWidget(self.reconnect_button)
        root.addLayout(top)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filtra per nome o NodeId fra i nodi già aperti…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._apply_filter)
        root.addWidget(self.filter_edit)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(COLUMNS))
        self.tree.setHeaderLabels(COLUMNS)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.resizeSection(0, 300)
        header.resizeSection(1, 110)
        header.resizeSection(2, 70)
        header.resizeSection(3, 120)
        header.resizeSection(4, 130)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        self.tree.itemDoubleClicked.connect(self._double_clicked)
        root.addWidget(self.tree, 1)

        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.details)

        buttons = QDialogButtonBox()
        self.refresh_button = buttons.addButton("Aggiorna valori", QDialogButtonBox.ButtonRole.ActionRole)
        self.refresh_button.clicked.connect(self.refresh_values)
        self.assign_button = buttons.addButton("Usa per il tag", QDialogButtonBox.ButtonRole.AcceptRole)
        self.assign_button.clicked.connect(self.assign_selected)
        self.assign_button.setVisible(assign_to is not None)
        if assign_to is not None:
            self.assign_button.setText(f"Usa per il tag «{assign_to}»")
        self.add_button = buttons.addButton("Aggiungi come nuovi tag", QDialogButtonBox.ButtonRole.AcceptRole)
        self.add_button.clicked.connect(self.add_selected)
        buttons.addButton("Chiudi", QDialogButtonBox.ButtonRole.RejectRole).clicked.connect(self.reject)
        root.addWidget(buttons)

        self.browser: OpcUaBrowser | None = None
        try:
            self.browser = browser_factory(config, spec)
        except Exception as exc:
            self._set_status(f"✖ Impostazioni della connessione non valide: {exc}", error=True)
        self._selection_changed()
        if self.browser is not None:
            self.reconnect()

    # ---- richieste asincrone ----
    def _request(self, future: "Future[Any]", handler: Callable[[Any, BaseException | None], None]) -> None:
        self.pending += 1
        future.add_done_callback(lambda f: self._signals.done.emit(handler, f))

    def _dispatch(self, handler: Callable[[Any, BaseException | None], None], future: "Future[Any]") -> None:
        self.pending -= 1
        if self._closed:
            return
        error = future.exception()
        handler(None if error else future.result(), error)

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status.setStyleSheet("color:#e74c3c;" if error else "")  # testo normale: colore del tema
        self.status.setText(text)

    # ---- connessione e caricamento ----
    def reconnect(self) -> None:
        if self.browser is None:
            return
        self.connected = False
        self.tree.clear()
        self.reconnect_button.setEnabled(False)
        self._set_status(f"Connessione a {self.browser.config.endpoint}…")
        self._request(self.browser.connect(), self._connected)

    def _connected(self, endpoint: str | None, error: BaseException | None) -> None:
        self.reconnect_button.setEnabled(True)
        if error is not None:
            self._set_status(f"✖ Connessione non riuscita: {error}", error=True)
            return
        self.connected = True
        self._set_status(f"Connesso a {endpoint}. Apri le cartelle per vedere le variabili "
                         "(S7-1500: PLC › DataBlocksGlobal › blocco dati).")
        root = QTreeWidgetItem(["Objects", "", "", "", "", OBJECTS_FOLDER])
        root.setData(0, NODE_ROLE, None)
        root.setData(0, PATH_ROLE, [])
        root.setData(0, LOADED_ROLE, False)
        root.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        root.setFlags(root.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        self.tree.addTopLevelItem(root)
        root.setExpanded(True)

    def _node_id(self, item: QTreeWidgetItem) -> str:
        return item.text(5)

    def _expand(self, item: QTreeWidgetItem) -> None:
        if item.data(0, LOADED_ROLE) is not False or self.browser is None:
            return
        item.setData(0, LOADED_ROLE, None)  # in caricamento
        placeholder = QTreeWidgetItem(["caricamento…"])
        placeholder.setForeground(0, DIM)
        placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
        item.addChild(placeholder)
        self._request(self.browser.children(self._node_id(item)), lambda nodes, error: self._loaded(item, nodes, error))

    def _loaded(self, item: QTreeWidgetItem, nodes: list[BrowseNode] | None, error: BaseException | None) -> None:
        item.takeChildren()
        if error is not None:
            item.setData(0, LOADED_ROLE, False)  # si riprova riaprendo il nodo
            item.setExpanded(False)
            self._set_status(f"✖ Lettura di {item.text(0)} non riuscita: {error}", error=True)
            return
        item.setData(0, LOADED_ROLE, True)
        path = list(item.data(0, PATH_ROLE) or [])
        for node in nodes or []:
            item.addChild(self._make_item(node, path + [node.display_name]))
        if not nodes:
            item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator)
        self._apply_filter()

    def _make_item(self, node: BrowseNode, path: list[str]) -> QTreeWidgetItem:
        item = QTreeWidgetItem()
        item.setData(0, NODE_ROLE, node)
        item.setData(0, PATH_ROLE, path)
        item.setData(0, LOADED_ROLE, False)
        self._fill_item(item, node)
        # le strutture e gli array dell'S7-1500 sono variabili con figli
        if not node.is_variable or not node.usable:
            item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        return item

    def _fill_item(self, item: QTreeWidgetItem, node: BrowseNode) -> None:
        access = ("R/W" if node.writable else "R") if node.is_variable else ""
        tag = self.existing.get(node.node_id, "")
        item.setText(0, node.display_name)
        item.setText(1, node.type_name if node.is_variable else "cartella")
        item.setText(2, access)
        item.setText(3, _format_value(node.value) if node.usable else node.error)
        item.setText(4, tag)
        item.setText(5, node.node_id)
        if node.is_variable and not node.usable:
            for column in range(len(COLUMNS)):
                item.setForeground(column, DIM)
            item.setToolTip(0, node.error or f"tipo {node.type_name} non gestito dai tag: aprire per vedere gli elementi")
        elif tag:
            item.setToolTip(0, f"già usata dal tag {tag}")
            item.setForeground(4, QBrush(QColor("#2ecc40")))
        if not node.is_variable:
            item.setForeground(1, DIM)

    # ---- filtro ----
    def _apply_filter(self) -> None:
        text = self.filter_edit.text().strip().lower()

        def visit(item: QTreeWidgetItem) -> bool:
            match = not text or text in item.text(0).lower() or text in item.text(5).lower() or text in item.text(4).lower()
            child_match = False
            for i in range(item.childCount()):
                child_match = visit(item.child(i)) or child_match
            item.setHidden(not (match or child_match))
            return match or child_match

        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            visit(top)
            top.setHidden(False)

    # ---- selezione ----
    def selected_nodes(self) -> list[tuple[BrowseNode, list[str]]]:
        result = []
        for item in self.tree.selectedItems():
            node = item.data(0, NODE_ROLE)
            if isinstance(node, BrowseNode) and node.usable:
                result.append((node, list(item.data(0, PATH_ROLE) or [])))
        return result

    def _selection_changed(self) -> None:
        usable = self.selected_nodes()
        new = [n for n, _ in usable if n.node_id not in self.existing]
        self.assign_button.setEnabled(len(usable) == 1)
        self.add_button.setEnabled(bool(new))
        self.add_button.setText(f"Aggiungi {len(new)} tag" if len(new) > 1 else "Aggiungi come nuovo tag")
        items = self.tree.selectedItems()
        node = items[0].data(0, NODE_ROLE) if len(items) == 1 else None
        if isinstance(node, BrowseNode):
            path = " › ".join(items[0].data(0, PATH_ROLE) or [])
            lines = [f"<b>{path}</b>", f"NodeId: <code>{node.node_id}</code>"]
            if node.is_variable:
                lines.append(f"Tipo: {node.type_name} · {'lettura e scrittura' if node.writable else 'sola lettura'}"
                             + (f" · valore: {_format_value(node.value)}" if node.usable else ""))
                if not node.usable:
                    lines.append(node.error or "Tipo non gestito dai tag (struttura o array): aprire il nodo e scegliere i singoli elementi.")
            if node.node_id in self.existing:
                lines.append(f"Già usata dal tag <b>{self.existing[node.node_id]}</b>.")
            self.details.setText("<br>".join(lines))
        elif len(usable) > 1:
            skipped = len(usable) - len(new)
            self.details.setText(f"{len(usable)} variabili selezionate" + (f", {skipped} già presenti fra i tag" if skipped else ""))
        else:
            self.details.setText("Seleziona una variabile (più variabili con Ctrl o Maiusc per aggiungerle come tag).")

    def _double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        node = item.data(0, NODE_ROLE)
        if not (isinstance(node, BrowseNode) and node.usable):
            return
        if self.assign_to is not None:
            self.assign_selected()
        elif node.node_id not in self.existing:
            self.add_selected()

    # ---- comandi ----
    def assign_selected(self) -> None:
        nodes = self.selected_nodes()
        if len(nodes) != 1 or self.assign_to is None:
            return
        self.assigned = nodes[0][0]
        self.accept()

    def add_selected(self) -> None:
        self.added = [(n, path) for n, path in self.selected_nodes() if n.node_id not in self.existing]
        if self.added:
            self.accept()

    def refresh_values(self) -> None:
        """Rilegge i valori delle variabili selezionate (o di quelle visibili, al massimo 200)."""
        if self.browser is None or not self.connected:
            return
        items = [i for i in self.tree.selectedItems() if isinstance(i.data(0, NODE_ROLE), BrowseNode)]
        if not items:
            items = []
            iterator = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
            while iterator and len(items) < 200:
                item = iterator.pop(0)
                if isinstance(item.data(0, NODE_ROLE), BrowseNode) and item.data(0, NODE_ROLE).usable and not item.isHidden():
                    items.append(item)
                if item.isExpanded():
                    iterator += [item.child(i) for i in range(item.childCount())]
        for item in items:
            node = item.data(0, NODE_ROLE)
            if node.usable:
                self._request(self.browser.read(node.node_id), lambda fresh, error, item=item: self._refreshed(item, fresh, error))

    def _refreshed(self, item: QTreeWidgetItem, node: BrowseNode | None, error: BaseException | None) -> None:
        if error is not None or node is None:
            item.setText(3, "errore di lettura")
            item.setToolTip(3, str(error))
            return
        old = item.data(0, NODE_ROLE)
        node = BrowseNode(**{**node.__dict__, "display_name": old.display_name})
        item.setData(0, NODE_ROLE, node)
        self._fill_item(item, node)

    # ---- chiusura ----
    def done(self, result: int) -> None:  # chiamato da accept/reject e dalla chiusura della finestra
        self._shutdown()
        super().done(result)

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.browser is not None:
            self.browser.close()
