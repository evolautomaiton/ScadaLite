"""Strumenti della modalità modifica: palette dei widget e dialogo delle proprietà.

- `WidgetPalette`: elenco dei tipi registrati con anteprima; si trascina un elemento sulla
  pagina, oppure doppio click per aggiungerlo alla pagina corrente.
- `PropertiesDialog`: modifica id, tag, etichetta, geometria e `props` di un widget, con i
  campi generati dallo `props_schema` della classe. Restituisce un nuovo `WidgetSpec`; le
  chiavi di `props` non descritte dallo schema vengono conservate.
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any, Callable

import yaml
from PySide6.QtCore import QMimeData, QModelIndex, QPoint, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QDrag, QFontDatabase, QIcon, QPainter, QPen, QPixmap, QRegion
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from scada_core.models import TagDefinition
from scada_core.registry import TagRegistry

from .graphics import IMAGE_FILTER, project_relative
from .page_lock import MIN_LENGTH, hash_password
from .params import is_param_ref
from .project import MAX_PAGE_SIZE, MIN_PAGE_SIZE, PAGE_FITS, SCALE_LABELS, SCALE_MODES, CanvasSpec, HmiProject, PageSpec, WidgetSpec
from .tag_bus import TagBus
from .widgets import WIDGET_TYPES, HmiWidget, PropDef
from .graphics import FITS
from .widgets.gauge import POINTER_COLORS, POINTER_SHAPES, compact_pointer, normalize_pointers
from .widgets.multistate import STATE_DEFAULTS, STYLE_FIELDS, compact_state, normalize_states
from .widgets.trend import SERIES_COLORS, normalize_series

WIDGET_MIME = "application/x-scada-lite-widget"
NO_TAG = "(nessun tag)"


def widget_class(type_name: str) -> type[HmiWidget] | None:
    return WIDGET_TYPES.get(type_name)


def new_widget_spec(type_name: str, widget_id: str, x: int, y: int) -> WidgetSpec:
    """Spec di un widget appena inserito dalla palette."""
    cls = WIDGET_TYPES[type_name]
    width, height = cls.default_size
    return WidgetSpec(
        id=widget_id,
        type=type_name,
        x=x,
        y=y,
        width=width,
        height=height,
        label="" if cls.label_placeholder else (cls.display_name or type_name),  # vuoto = valore automatico
        props=copy.deepcopy(cls.default_props),
    )


# ---- palette -------------------------------------------------------------------
class WidgetPalette(QListWidget):
    """Tipi di widget disponibili: trascinabili sulla pagina."""

    ICON_SIZE = QSize(84, 40)

    def __init__(self, bus: TagBus, registry: TagRegistry, on_activate: Callable[[str], None]) -> None:
        super().__init__()
        self.setDragEnabled(True)
        self.setDragDropMode(QListWidget.DragDropMode.DragOnly)
        self.setIconSize(self.ICON_SIZE)
        self.setSpacing(2)
        self.setStyleSheet(
            "QListWidget { background:#1b2127; color:#e6e6e6; border:none; }"
            "QListWidget::item { padding:4px; border-radius:3px; }"
            "QListWidget::item:hover { background:#262d34; }"
            "QListWidget::item:selected { background:#3b4450; }"
        )
        for type_name, cls in sorted(WIDGET_TYPES.items(), key=lambda kv: kv[1].display_name or kv[0]):
            item = QListWidgetItem(_preview_icon(cls, bus, registry, self.ICON_SIZE), cls.display_name or type_name)
            item.setData(Qt.ItemDataRole.UserRole, type_name)
            item.setToolTip(f"{type_name}\nTrascina sulla pagina, o doppio click per aggiungerlo")
            self.addItem(item)
        self.itemDoubleClicked.connect(lambda item: on_activate(item.data(Qt.ItemDataRole.UserRole)))

    def mimeData(self, items: list[QListWidgetItem]) -> QMimeData:  # type: ignore[override]
        data = QMimeData()
        if items:
            data.setData(WIDGET_MIME, str(items[0].data(Qt.ItemDataRole.UserRole)).encode())
        return data

    def mimeTypes(self) -> list[str]:
        return [WIDGET_MIME]

    def startDrag(self, supported_actions) -> None:  # type: ignore[no-untyped-def]
        item = self.currentItem()
        if item is None:
            return
        drag = QDrag(self)
        drag.setMimeData(self.mimeData([item]))
        drag.setPixmap(item.icon().pixmap(self.ICON_SIZE))
        drag.exec(Qt.DropAction.CopyAction)


def _preview_icon(cls: type[HmiWidget], bus: TagBus, registry: TagRegistry, size: QSize) -> QIcon:
    """Anteprima del widget disegnata da un'istanza non collegata a nessun tag."""
    spec = new_widget_spec(cls.type_name, f"__preview_{cls.type_name}", 0, 0)
    spec.width, spec.height = min(spec.width, 170), min(spec.height, 90)  # anteprima leggibile anche dei widget grandi
    try:
        widget = cls(spec, bus, None)
        widget._badge.hide()
        pixmap = QPixmap(widget.size())
        pixmap.fill(QColor("#1e2329"))
        widget.render(pixmap, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)  # senza lo sfondo della finestra
        widget.deleteLater()
    except Exception:  # un widget di terze parti che non si disegna da solo non deve bloccare la palette
        pixmap = QPixmap(size)
        pixmap.fill(QColor("#3b4450"))
    canvas = QPixmap(size)
    canvas.fill(QColor("#1e2329"))
    scaled = pixmap.scaled(size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    painter = QPainter(canvas)
    painter.drawPixmap((size.width() - scaled.width()) // 2, (size.height() - scaled.height()) // 2, scaled)
    painter.end()
    return QIcon(canvas)


# ---- editor dei singoli valori --------------------------------------------------
class _ColorEdit(QWidget):
    def __init__(self, value: str, default: str | None) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.line = QLineEdit(value)
        self.line.setPlaceholderText(default or "nessuno")
        self.swatch = QPushButton()
        self.swatch.setFixedSize(28, 22)
        self.swatch.setToolTip("Scegli colore…")
        self.swatch.clicked.connect(self._pick)
        self.line.textChanged.connect(self._refresh)
        layout.addWidget(self.line, 1)
        layout.addWidget(self.swatch)
        self._default = default
        self._refresh()

    def _refresh(self) -> None:
        text = self.line.text().strip() or (self._default or "")
        color = QColor(text)
        if text and color.isValid():
            self.swatch.setStyleSheet(
                f"background:rgba({color.red()},{color.green()},{color.blue()},{color.alpha()}); border:1px solid #56606b; border-radius:3px;"
            )
            self.swatch.setText("" if color.alpha() == 255 else f"{round(color.alphaF() * 100)}%")
        else:
            self.swatch.setText("∅")  # nessun colore: trasparente
            self.swatch.setStyleSheet("border:1px solid #56606b; border-radius:3px;")

    def _pick(self) -> None:
        start = QColor(self.line.text().strip() or (self._default or "#ffffff"))
        color = QColorDialog.getColor(start, self, "Colore (Alpha = opacità: 0 trasparente, 255 pieno)", QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if color.isValid():
            # #RRGGBB se pieno, altrimenti #AARRGGBB (formato Qt; il browser lo converte)
            self.line.setText(color.name() if color.alpha() == 255 else color.name(QColor.NameFormat.HexArgb))

    def text(self) -> str:
        return self.line.text().strip()


class _FileEdit(QWidget):
    """Percorso di un'immagine; scegliendo un file fuori dal progetto si propone di copiarlo in images/."""

    def __init__(self, value: str, base_dir: Path, placeholder: str = "") -> None:
        super().__init__()
        self.base_dir = base_dir
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.line = QLineEdit(value)
        self.line.setPlaceholderText(placeholder or "nessun file")
        browse = QPushButton("Sfoglia…")
        browse.clicked.connect(self._browse)
        layout.addWidget(self.line, 1)
        layout.addWidget(browse)

    def _browse(self) -> None:
        images = self.base_dir / "images"
        start = images if images.is_dir() else self.base_dir
        path, _ = QFileDialog.getOpenFileName(self, "Scegli immagine", str(start), IMAGE_FILTER)
        if not path:
            return
        chosen = Path(path)
        if project_relative(chosen, self.base_dir) == str(chosen.resolve()):  # fuori dal progetto
            answer = QMessageBox.question(
                self,
                "Copia nel progetto",
                f"{chosen.name} è fuori dalla cartella del progetto.\n"
                "Copiarlo in images/ così il progetto resta trasferibile su un'altra postazione?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                chosen = copy_into_project(chosen, self.base_dir)
        self.line.setText(project_relative(chosen, self.base_dir))

    def text(self) -> str:
        return self.line.text().strip()


def copy_into_project(source: Path, base_dir: Path) -> Path:
    """Copia `source` in base_dir/images senza sovrascrivere file diversi con lo stesso nome."""
    target_dir = base_dir / "images"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / source.name
    n = 1
    while target.exists() and target.read_bytes() != source.read_bytes():
        target = target_dir / f"{source.stem}_{n}{source.suffix}"
        n += 1
    if not target.exists():
        shutil.copy2(source, target)
    return target


class _SeriesEdit(QWidget):
    """Elenco delle serie di un trend: tag, colore, ordine."""

    def __init__(self, series: list[dict[str, str]], registry: TagRegistry) -> None:
        super().__init__()
        self.registry = registry
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.setFixedHeight(110)
        layout.addWidget(self.list)

        add_row = QHBoxLayout()
        self.tag_combo = QComboBox()
        self.tag_combo.setEditable(True)
        self.tag_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        names = [t.name for t in sorted(registry, key=lambda t: t.name.lower()) if t.data_type.is_numeric or t.data_type.is_bool]
        self.tag_combo.addItems(names)
        completer = QCompleter(names, self.tag_combo)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.tag_combo.setCompleter(completer)
        self.tag_combo.setCurrentText("")
        add = QPushButton("Aggiungi")
        add.clicked.connect(self._add_current)
        add_row.addWidget(self.tag_combo, 1)
        add_row.addWidget(add)
        layout.addLayout(add_row)

        tools = QHBoxLayout()
        for text, tip, slot in (
            ("Colore…", "Colore della serie selezionata", self._pick_color),
            ("↑", "Sposta su", lambda: self._move(-1)),
            ("↓", "Sposta giù", lambda: self._move(1)),
            ("Rimuovi", "Rimuovi la serie selezionata", self._remove),
        ):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            tools.addWidget(button)
        tools.addStretch(1)
        layout.addLayout(tools)
        for entry in normalize_series(series):
            self._add_item(entry)

    def _add_item(self, entry: dict[str, str]) -> None:
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, dict(entry))
        self._refresh_item(item)
        self.list.addItem(item)

    def _refresh_item(self, item: QListWidgetItem) -> None:
        entry = item.data(Qt.ItemDataRole.UserRole)
        pixmap = QPixmap(14, 14)
        pixmap.fill(QColor(entry["color"]))
        item.setIcon(QIcon(pixmap))
        known = entry["tag"] in self.registry
        item.setText(entry["tag"] + ("" if known else "  (non nella tabella tag)"))
        if entry.get("label"):
            item.setText(f"{item.text()} — {entry['label']}")

    def _add_current(self) -> None:
        name = self.tag_combo.currentText().strip()
        if not name:
            return
        if name not in self.registry and not is_param_ref(name):
            QMessageBox.warning(self, "Tag sconosciuto", f"Il tag {name!r} non è presente nella tabella tag.")
            return
        if name in [e["tag"] for e in self.value()]:
            return
        used = {e["color"] for e in self.value()}
        color = next((c for c in SERIES_COLORS if c not in used), SERIES_COLORS[self.list.count() % len(SERIES_COLORS)])
        self._add_item({"tag": name, "color": color})
        self.tag_combo.setCurrentText("")

    def _pick_color(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        entry = item.data(Qt.ItemDataRole.UserRole)
        color = QColorDialog.getColor(QColor(entry["color"]), self, f"Colore di {entry['tag']}")
        if color.isValid():
            entry["color"] = color.name()
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self._refresh_item(item)

    def _move(self, delta: int) -> None:
        row = self.list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self.list.count():
            return
        item = self.list.takeItem(row)
        self.list.insertItem(target, item)
        self.list.setCurrentRow(target)

    def _remove(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            self.list.takeItem(row)

    def value(self) -> list[dict[str, str]]:
        return [dict(self.list.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(self.list.count())]


POINTER_SHAPE_LABELS = {"triangle": "triangolo sulla scala", "needle": "lancetta sottile", "line": "tacca lunga", "dot": "pallino"}


class _PointersEdit(QWidget):
    """Indicatori aggiuntivi di un gauge (setpoint, limiti…): ognuno da un tag o con valore fisso,
    con etichetta, colore e forma."""

    def __init__(self, pointers: list[dict[str, Any]], registry: TagRegistry) -> None:
        super().__init__()
        self.registry = registry
        self._loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.setFixedHeight(96)
        layout.addWidget(self.list)
        tools = QHBoxLayout()
        for text, tip, slot in (
            ("Aggiungi", "Nuovo indicatore", self.add_pointer),
            ("Duplica", "Copia l'indicatore selezionato", self.duplicate_pointer),
            ("Rimuovi", "Rimuovi l'indicatore selezionato", self.remove_pointer),
        ):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            tools.addWidget(button)
        tools.addStretch(1)
        layout.addLayout(tools)

        self.detail = QGroupBox("Indicatore selezionato")
        form = QFormLayout(self.detail)
        self.source_combo = QComboBox()
        self.source_combo.addItem("Tag", "tag")
        self.source_combo.addItem("Valore fisso", "value")
        form.addRow("Origine", self.source_combo)
        self.tag_combo = QComboBox()
        self.tag_combo.setEditable(True)
        self.tag_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        names = [t.name for t in sorted(registry, key=lambda t: t.name.lower()) if t.data_type.is_numeric or t.data_type.is_bool]
        self.tag_combo.addItems(names)
        completer = QCompleter(names, self.tag_combo)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.tag_combo.setCompleter(completer)
        form.addRow("Tag", self.tag_combo)
        self.value_edit = QLineEdit()
        self.value_edit.setPlaceholderText("es. 1450")
        form.addRow("Valore fisso", self.value_edit)
        self.label_edit = QLineEdit()
        self.label_edit.setPlaceholderText("es. Setpoint (vuoto = non in legenda)")
        form.addRow("Etichetta", self.label_edit)
        self.color_edit = _ColorEdit("", None)
        form.addRow("Colore", self.color_edit)
        self.shape_combo = QComboBox()
        for shape in POINTER_SHAPES:
            self.shape_combo.addItem(POINTER_SHAPE_LABELS[shape], shape)
        form.addRow("Forma", self.shape_combo)
        layout.addWidget(self.detail)

        self.source_combo.currentIndexChanged.connect(self._source_changed)
        self.tag_combo.currentTextChanged.connect(self._store)
        self.value_edit.textChanged.connect(self._store)
        self.label_edit.textChanged.connect(self._store)
        self.color_edit.line.textChanged.connect(self._store)
        self.shape_combo.currentIndexChanged.connect(self._store)
        self.list.currentRowChanged.connect(self._load)
        for pointer in normalize_pointers(pointers):
            self._add_item(self._editable(pointer))
        if self.list.count():
            self.list.setCurrentRow(0)
        self._update_enabled()

    @staticmethod
    def _editable(pointer: dict[str, Any]) -> dict[str, Any]:
        """Forma interna: origine esplicita e valore come testo (anche se non ancora valido)."""
        value = pointer.get("value")
        return {
            "source": "tag" if pointer.get("tag") else "value",
            "tag": pointer.get("tag") or "",
            "value": "" if value is None else format_number_plain(value),
            "label": pointer.get("label") or "",
            "color": pointer.get("color") or POINTER_COLORS[0],
            "shape": pointer.get("shape") or "triangle",
        }

    def pointers(self) -> list[dict[str, Any]]:
        return [dict(self.list.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(self.list.count())]

    def _add_item(self, pointer: dict[str, Any], row: int | None = None) -> QListWidgetItem:
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, dict(pointer))
        self._refresh_item(item)
        self.list.addItem(item) if row is None else self.list.insertItem(row, item)
        return item

    def _refresh_item(self, item: QListWidgetItem) -> None:
        p = item.data(Qt.ItemDataRole.UserRole)
        pixmap = QPixmap(14, 14)
        color = QColor(p["color"])
        pixmap.fill(color if color.isValid() else QColor("#000000"))
        item.setIcon(QIcon(pixmap))
        source = p["tag"] or "(tag?)" if p["source"] == "tag" else f"= {p['value'] or '?'}"
        item.setText(f"{p['label'] or '(senza etichetta)'}  —  {source}  ·  {POINTER_SHAPE_LABELS.get(p['shape'], p['shape'])}")

    def add_pointer(self) -> None:
        used = {p["color"] for p in self.pointers()}
        color = next((c for c in POINTER_COLORS if c not in used), POINTER_COLORS[self.list.count() % len(POINTER_COLORS)])
        item = self._add_item({"source": "tag", "tag": "", "value": "", "label": "", "color": color, "shape": "triangle"})
        self.list.setCurrentItem(item)
        self._update_enabled()

    def duplicate_pointer(self) -> None:
        item = self.list.currentItem()
        if item is not None:
            self.list.setCurrentItem(self._add_item(dict(item.data(Qt.ItemDataRole.UserRole)), self.list.currentRow() + 1))

    def remove_pointer(self) -> None:
        if self.list.currentRow() >= 0:
            self.list.takeItem(self.list.currentRow())
        self._update_enabled()

    def _update_enabled(self) -> None:
        has = self.list.currentItem() is not None
        self.detail.setEnabled(has)
        by_tag = self.source_combo.currentData() == "tag"
        self.tag_combo.setEnabled(has and by_tag)
        self.value_edit.setEnabled(has and not by_tag)

    def _load(self, row: int) -> None:
        self._update_enabled()
        if row < 0:
            return
        p = self.list.item(row).data(Qt.ItemDataRole.UserRole)
        self._loading = True
        try:
            self.source_combo.setCurrentIndex(self.source_combo.findData(p["source"]))
            self.tag_combo.setCurrentText(p["tag"])
            self.value_edit.setText(p["value"])
            self.label_edit.setText(p["label"])
            self.color_edit.line.setText(p["color"])
            self.shape_combo.setCurrentIndex(max(0, self.shape_combo.findData(p["shape"])))
        finally:
            self._loading = False
        self._update_enabled()

    def _source_changed(self) -> None:
        self._update_enabled()
        self._store()

    def _store(self, *_: Any) -> None:
        item = self.list.currentItem()
        if self._loading or item is None:
            return
        item.setData(Qt.ItemDataRole.UserRole, {
            "source": self.source_combo.currentData(),
            "tag": self.tag_combo.currentText().strip(),
            "value": self.value_edit.text().strip(),
            "label": self.label_edit.text().strip(),
            "color": self.color_edit.text(),
            "shape": self.shape_combo.currentData(),
        })
        self._refresh_item(item)

    def value(self) -> list[dict[str, Any]]:
        """Indicatori da salvare; ValueError con un messaggio leggibile se uno non è valido."""
        result = []
        for index, p in enumerate(self.pointers(), start=1):
            name = f"Indicatore {index}" + (f" ({p['label']})" if p["label"] else "")
            entry: dict[str, Any] = {"label": p["label"], "color": p["color"], "shape": p["shape"]}
            if p["source"] == "tag":
                if not p["tag"]:
                    raise ValueError(f"{name}: scegli il tag")
                if p["tag"] not in self.registry and not is_param_ref(p["tag"]):
                    raise ValueError(f"{name}: il tag {p['tag']!r} non è presente nella tabella tag")
                entry["tag"] = p["tag"]
            else:
                try:
                    entry["value"] = float(p["value"].replace(",", "."))
                except ValueError:
                    raise ValueError(f"{name}: valore fisso {p['value']!r} non valido") from None
            if not QColor(p["color"]).isValid():
                raise ValueError(f"{name}: colore {p['color']!r} non valido")
            result.append(compact_pointer(entry))
        return result


def format_number_plain(value: Any) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else str(number)


class _StateItemDelegate(QStyledItemDelegate):
    """Riga di uno stato disegnata con i suoi colori di fondo, testo e bordo (anteprima);
    la selezione è un contorno arancione, così i colori restano visibili."""

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        size = super().sizeHint(option, index)
        return QSize(size.width(), max(size.height(), option.fontMetrics.height()) + 10)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        state = index.data(Qt.ItemDataRole.UserRole) or {}
        rect = option.rect.adjusted(2, 2, -2, -2)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        background = QColor(state.get("background") or "")
        border = QColor(state.get("border_color") or "")
        painter.setBrush(background if background.isValid() else Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border, 2) if border.isValid() else Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 3, 3)
        if option.state & QStyle.StateFlag.State_Selected:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#f39c12"), 2, Qt.PenStyle.DashLine))
            painter.drawRoundedRect(QRectF(option.rect).adjusted(1, 1, -1, -1), 4, 4)
        color = QColor(state.get("color") or "")
        painter.setPen(color if color.isValid() else QColor(STATE_DEFAULTS["color"]))
        painter.drawText(rect.adjusted(8, 0, -6, 0), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), index.data())
        painter.restore()


class _StatesEdit(QWidget):
    """Stati di un multistato: elenco (con anteprima dei colori) e, sotto, i parametri dello stato
    selezionato. Duplica copia lo stato con il valore successivo; "Copia su tutti" porta i
    parametri dello stato selezionato su tutti gli altri, da ritoccare poi uno per uno."""

    def __init__(self, states: list[dict[str, Any]], base_dir: Path) -> None:
        super().__init__()
        self._loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.setMinimumHeight(150)
        self.list.setSpacing(1)
        self.list.setStyleSheet("QListWidget { background:#1e2329; }")
        self.list.setItemDelegate(_StateItemDelegate(self.list))
        layout.addWidget(self.list)

        tools = QHBoxLayout()
        self.add_button = QPushButton("Aggiungi")
        self.add_button.setToolTip("Nuovo stato con il valore successivo")
        self.add_button.clicked.connect(self.add_state)
        self.duplicate_button = QPushButton("Duplica")
        self.duplicate_button.setToolTip("Copia lo stato selezionato con il valore successivo")
        self.duplicate_button.clicked.connect(self.duplicate_state)
        self.copy_button = QToolButton()
        self.copy_button.setText("Copia su tutti")
        self.copy_button.setToolTip("Applica i parametri dello stato selezionato a tutti gli altri stati")
        self.copy_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.copy_button)
        menu.addAction("Aspetto (colori, bordo, immagine, lampeggio)", lambda: self.copy_to_all(STYLE_FIELDS))
        menu.addAction("Aspetto e testo", lambda: self.copy_to_all(STYLE_FIELDS + ("text",)))
        self.copy_button.setMenu(menu)
        tools.addWidget(self.add_button)
        tools.addWidget(self.duplicate_button)
        tools.addWidget(self.copy_button)
        for text, tip, slot in (
            ("↑", "Sposta su", lambda: self._move(-1)),
            ("↓", "Sposta giù", lambda: self._move(1)),
            ("Rimuovi", "Rimuovi lo stato selezionato", self.remove_state),
        ):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            if len(text) == 1:
                button.setFixedWidth(30)
            tools.addWidget(button)
        tools.addStretch(1)
        layout.addLayout(tools)

        # parametri dello stato selezionato
        self.detail = QGroupBox("Stato selezionato")
        form = QFormLayout(self.detail)
        value_row = QHBoxLayout()
        self.value_spin = QSpinBox()
        self.value_spin.setRange(-2_147_483_648, 2_147_483_647)
        self.other_check = QCheckBox("tutti gli altri valori")
        self.other_check.setToolTip("Stato mostrato quando il tag ha un valore non programmato (uno solo)")
        value_row.addWidget(self.value_spin, 1)
        value_row.addWidget(self.other_check)
        form.addRow("Valore", value_row)
        self.text_edit = QLineEdit()
        self.text_edit.setPlaceholderText("{value} e {unit}: valore e unità del tag")
        form.addRow("Testo", self.text_edit)
        self.background_edit = _ColorEdit("", None)
        form.addRow("Colore di fondo", self.background_edit)
        self.color_edit = _ColorEdit("", None)
        form.addRow("Colore testo", self.color_edit)
        self.border_edit = _ColorEdit("", None)
        form.addRow("Colore bordo", self.border_edit)
        self.image_edit = _FileEdit("", base_dir, "nessuna immagine")
        form.addRow("Immagine di fondo", self.image_edit)
        self.fit_combo = QComboBox()
        self.fit_combo.addItems(list(FITS))
        form.addRow("Adattamento immagine", self.fit_combo)
        self.blink_check = QCheckBox("lampeggiante")
        form.addRow("", self.blink_check)
        layout.addWidget(self.detail)

        self.value_spin.valueChanged.connect(self._store)
        self.other_check.toggled.connect(self._other_toggled)
        self.text_edit.textChanged.connect(self._store)
        for edit in (self.background_edit, self.color_edit, self.border_edit, self.image_edit):
            edit.line.textChanged.connect(self._store)
        self.fit_combo.currentTextChanged.connect(self._store)
        self.blink_check.toggled.connect(self._store)
        self.list.currentRowChanged.connect(self._load)

        for state in normalize_states(states):
            self._add_item(state)
        if self.list.count():
            self.list.setCurrentRow(0)
        self._update_buttons()

    # ---- elenco ----
    def states(self) -> list[dict[str, Any]]:
        return [dict(self.list.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(self.list.count())]

    def _add_item(self, state: dict[str, Any], row: int | None = None) -> QListWidgetItem:
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, dict(state))
        self._refresh_item(item)
        if row is None:
            self.list.addItem(item)
        else:
            self.list.insertItem(row, item)
        return item

    @staticmethod
    def _refresh_item(item: QListWidgetItem) -> None:
        state = item.data(Qt.ItemDataRole.UserRole)
        value = "altri valori" if state.get("value") is None else str(state["value"])
        extras = [w for w, on in (("immagine", state.get("image")), ("lampeggia", state.get("blink"))) if on]
        item.setText(f"{value:>6}   {state.get('text') or '(senza testo)'}" + (f"   [{', '.join(extras)}]" if extras else ""))
        item.setToolTip(f"bordo {state.get('border_color') or 'nessuno'}")

    def _next_value(self) -> int:
        values = [s["value"] for s in self.states() if s.get("value") is not None]
        return max(values) + 1 if values else 0

    def _insert_row(self) -> int:
        """Riga dove inserire un nuovo stato: prima di "altri valori", che conviene resti in fondo."""
        for i, state in enumerate(self.states()):
            if state.get("value") is None:
                return i
        return self.list.count()

    def add_state(self) -> None:
        state = dict(STATE_DEFAULTS)
        state["value"] = self._next_value()
        state["text"] = f"Stato {state['value']}"
        self.list.setCurrentItem(self._add_item(state, self._insert_row()))
        self._update_buttons()

    def duplicate_state(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        state = dict(item.data(Qt.ItemDataRole.UserRole))
        state["value"] = self._next_value()
        row = self.list.currentRow() + 1 if item.data(Qt.ItemDataRole.UserRole).get("value") is not None else self._insert_row()
        self.list.setCurrentItem(self._add_item(state, row))
        self._update_buttons()

    def copy_to_all(self, fields: tuple[str, ...]) -> None:
        current = self.list.currentItem()
        if current is None:
            return
        source = current.data(Qt.ItemDataRole.UserRole)
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item is current:
                continue
            state = dict(item.data(Qt.ItemDataRole.UserRole))
            state.update({key: source.get(key, STATE_DEFAULTS[key]) for key in fields})
            item.setData(Qt.ItemDataRole.UserRole, state)
            self._refresh_item(item)

    def remove_state(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            self.list.takeItem(row)
        self._update_buttons()

    def _move(self, delta: int) -> None:
        row = self.list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self.list.count():
            return
        item = self.list.takeItem(row)
        self.list.insertItem(target, item)
        self.list.setCurrentRow(target)

    def _update_buttons(self) -> None:
        has = self.list.currentItem() is not None
        for widget in (self.duplicate_button, self.copy_button, self.detail):
            widget.setEnabled(has)
        self.copy_button.setEnabled(has and self.list.count() > 1)

    # ---- parametri dello stato selezionato ----
    def _load(self, row: int) -> None:
        self._update_buttons()
        if row < 0:
            return
        state = self.list.item(row).data(Qt.ItemDataRole.UserRole)
        self._loading = True
        try:
            other = state.get("value") is None
            self.other_check.setChecked(other)
            self.value_spin.setEnabled(not other)
            self.value_spin.setValue(0 if other else int(state["value"]))
            self.text_edit.setText(str(state.get("text") or ""))
            self.background_edit.line.setText(str(state.get("background") or ""))
            self.color_edit.line.setText(str(state.get("color") or ""))
            self.border_edit.line.setText(str(state.get("border_color") or ""))
            self.image_edit.line.setText(str(state.get("image") or ""))
            self.fit_combo.setCurrentText(str(state.get("image_fit") or "contain"))
            self.blink_check.setChecked(bool(state.get("blink")))
        finally:
            self._loading = False

    def _other_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        self.value_spin.setEnabled(not checked)
        if checked:  # un solo stato per gli altri valori: quello che c'era prende un valore libero
            current = self.list.currentItem()
            for i in range(self.list.count()):
                item = self.list.item(i)
                state = item.data(Qt.ItemDataRole.UserRole)
                if item is not current and state.get("value") is None:
                    state = dict(state, value=self._next_value())
                    item.setData(Qt.ItemDataRole.UserRole, state)
                    self._refresh_item(item)
        else:
            self._loading = True
            self.value_spin.setValue(self._next_value())
            self._loading = False
        self._store()

    def _store(self, *_: Any) -> None:
        item = self.list.currentItem()
        if self._loading or item is None:
            return
        state = dict(item.data(Qt.ItemDataRole.UserRole))
        state.update(
            value=None if self.other_check.isChecked() else self.value_spin.value(),
            text=self.text_edit.text(),
            background=self.background_edit.text(),
            color=self.color_edit.text(),
            border_color=self.border_edit.text(),
            image=self.image_edit.text(),
            image_fit=self.fit_combo.currentText(),
            blink=self.blink_check.isChecked(),
        )
        item.setData(Qt.ItemDataRole.UserRole, state)
        self._refresh_item(item)

    def value(self) -> list[dict[str, Any]]:
        """Stati da salvare; ValueError se due stati hanno lo stesso valore o un colore non è valido."""
        seen: dict[int, str] = {}
        for state in self.states():
            number = state.get("value")
            label = state.get("text") or f"valore {number}"
            if number is not None:
                if number in seen:
                    raise ValueError(f"Stati: il valore {number} è usato sia da {seen[number]!r} sia da {label!r}")
                seen[number] = label
            for key, name in (("background", "colore di fondo"), ("color", "colore testo"), ("border_color", "colore bordo")):
                if state.get(key) and not QColor(state[key]).isValid():
                    raise ValueError(f"Stati: {name} {state[key]!r} non valido ({label})")
        return [compact_state(s) for s in self.states()]


class _PropField:
    """Campo del modulo per una `PropDef`; `value()` restituisce (presente, valore) o solleva ValueError."""

    def __init__(
        self,
        definition: PropDef,
        current: Any,
        present: bool,
        registry: TagRegistry,
        base_dir: Path,
        pages: dict[str, str] | None = None,
        macros: dict[str, str] | None = None,
        recipes: dict[str, str] | None = None,
    ) -> None:
        self.definition = definition
        kind = definition.kind
        default = definition.default
        shown = current if present else default
        if default is None:
            placeholder = definition.help or "automatico"
        else:
            placeholder = str(default).lower() if isinstance(default, bool) else str(default)
        if kind == "bool":
            self.editor: QWidget = QCheckBox()
            self.editor.setChecked(bool(shown))
        elif kind == "choice":
            self.editor = QComboBox()
            self.editor.addItems(list(definition.choices))
            text = str(shown) if shown is not None else ""
            if text and self.editor.findText(text) < 0:
                self.editor.addItem(text)
            self.editor.setCurrentText(text)
        elif kind == "page":
            self.editor = QComboBox()
            self.editor.addItem("(nessuna)", "")
            for page_id, title in (pages or {}).items():
                self.editor.addItem(f"{title}  ({page_id})", page_id)
            target = str(shown or "")
            if target and self.editor.findData(target) < 0:
                self.editor.addItem(f"{target}  (inesistente)", target)
            self.editor.setCurrentIndex(max(0, self.editor.findData(target)))
        elif kind == "macro":
            self.editor = QComboBox()
            self.editor.addItem("(nessuna)", "")
            for macro_id, name in (macros or {}).items():
                self.editor.addItem(f"{name}  ({macro_id})", macro_id)
            target = str(shown or "")
            if target and self.editor.findData(target) < 0:
                self.editor.addItem(f"{target}  (inesistente)", target)
            self.editor.setCurrentIndex(max(0, self.editor.findData(target)))
            if not macros:
                self.editor.setToolTip("Nessuna macro nel progetto: creale da Modifica > Macro…")
        elif kind == "recipe":
            self.editor = QComboBox()
            self.editor.addItem("(nessuna)", "")
            for recipe_id, name in (recipes or {}).items():
                self.editor.addItem(f"{name}  ({recipe_id})", recipe_id)
            target = str(shown or "")
            if target and self.editor.findData(target) < 0:
                self.editor.addItem(f"{target}  (inesistente)", target)
            self.editor.setCurrentIndex(max(0, self.editor.findData(target)))
            if not recipes:
                self.editor.setToolTip("Nessuna ricetta nel progetto: creale da Modifica > Ricette…")
        elif kind == "camera":
            from scada_core.cameras import current_hub

            hub = current_hub()
            names = hub.names if hub is not None else []
            self.editor = QComboBox()
            self.editor.setEditable(True)   # nelle pop-up anche {parametro}
            self.editor.addItem("")
            self.editor.addItems(names)
            self.editor.setCurrentText(str(shown or ""))
            self.editor.lineEdit().setPlaceholderText("scegliere una telecamera")
            if not names:
                self.editor.setToolTip("Nessuna telecamera configurata: aggiungile da Modifica > Telecamere…")
        elif kind == "color":
            self.editor = _ColorEdit(str(current) if present and current else "", default)
        elif kind == "text":
            self.editor = QPlainTextEdit(str(current) if present and current is not None else "")
            self.editor.setPlaceholderText(placeholder)
            self.editor.setFixedHeight(70)
        elif kind == "font":
            self.editor = QComboBox()
            self.editor.setEditable(True)
            self.editor.addItem("")
            self.editor.addItems(QFontDatabase.families())
            self.editor.setCurrentText(str(current) if present and current else "")
            self.editor.lineEdit().setPlaceholderText(placeholder)
        elif kind == "file":
            self.editor = _FileEdit(str(current) if present and current else "", base_dir, placeholder)
        elif kind == "series":
            self.editor = _SeriesEdit(list(current or []) if present else [], registry)
        elif kind == "states":
            self.editor = _StatesEdit(list(current or []) if present else [], base_dir)
        elif kind == "pointers":
            self.editor = _PointersEdit(list(current or []) if present else [], registry)
        elif kind in ("points", "polyline"):
            from .shape_editor import PointsEdit

            self.editor = PointsEdit(current if present else definition.default, closed=kind == "points")
        elif kind == "animations":
            from .shape_editor import AnimationsEdit

            self.editor = AnimationsEdit(current if present else {}, registry, macros, pages)
        else:
            text = ""
            if present and current is not None:
                text = yaml.safe_dump(current, default_flow_style=True).strip().removesuffix("...").strip() if kind == "literal" else str(current)
            self.editor = QLineEdit(text)
            self.editor.setPlaceholderText(placeholder)
        if definition.help:
            self.editor.setToolTip(definition.help)
        self._initially_present = present

    def value(self) -> tuple[bool, Any]:
        d = self.definition
        if d.kind == "bool":
            value: Any = self.editor.isChecked()  # type: ignore[attr-defined]
        elif d.kind == "choice":
            value = self.editor.currentText()  # type: ignore[attr-defined]
        elif d.kind in ("page", "macro", "recipe"):
            value = self.editor.currentData() or None  # type: ignore[attr-defined]
            if value is None:
                return False, None
        elif d.kind == "camera":
            value = self.editor.currentText().strip()  # type: ignore[attr-defined]
            if not value:
                return False, None
        elif d.kind == "series":
            series = self.editor.value()  # type: ignore[attr-defined]
            return (bool(series) or self._initially_present), series
        elif d.kind in ("points", "polyline"):
            return True, self.editor.value()  # type: ignore[attr-defined]
        elif d.kind == "animations":
            anim = self.editor.value()  # type: ignore[attr-defined]
            return (bool(anim) or self._initially_present), anim
        elif d.kind == "pointers":
            pointers = self.editor.value()  # type: ignore[attr-defined]
            return (bool(pointers) or self._initially_present), pointers
        elif d.kind == "states":
            states = self.editor.value()  # type: ignore[attr-defined]
            return (bool(states) or self._initially_present), states
        else:
            if d.kind == "text":
                text = self.editor.toPlainText()  # type: ignore[attr-defined]
            elif d.kind == "font":
                text = self.editor.currentText().strip()  # type: ignore[attr-defined]
            else:
                text = self.editor.text().strip()  # type: ignore[attr-defined]
            if not text.strip():
                return False, None
            if d.kind == "int":
                try:
                    value = int(text)
                except ValueError:
                    raise ValueError(f"{d.label}: {text!r} non è un intero") from None
            elif d.kind == "float":
                try:
                    number = float(text.replace(",", "."))
                except ValueError:
                    raise ValueError(f"{d.label}: {text!r} non è un numero") from None
                value = int(number) if number.is_integer() else number
            elif d.kind == "color":
                if not QColor(text).isValid():
                    raise ValueError(f"{d.label}: colore {text!r} non valido")
                value = text
            elif d.kind == "literal":
                try:
                    value = yaml.safe_load(text)
                except yaml.YAMLError:
                    value = text
            else:
                value = text
        # Un valore uguale al default non si scrive, a meno che fosse già esplicito nel progetto.
        if value == d.default and not self._initially_present:
            return False, None
        return True, value


# ---- dialogo proprietà ----------------------------------------------------------
class PropertiesDialog(QDialog):
    def __init__(
        self,
        spec: WidgetSpec,
        registry: TagRegistry,
        taken_ids: set[str],
        canvas_size: tuple[int, int],
        parent: QWidget | None = None,
        *,
        base_dir: Path | None = None,
        pages: dict[str, str] | None = None,
        macros: dict[str, str] | None = None,
        recipes: dict[str, str] | None = None,
    ) -> None:
        """`pages`: pagine del progetto (id -> titolo), per i pulsanti di navigazione;
        `macros`: macro del progetto (id -> nome), per i pulsanti macro; `recipes`: ricette (id -> nome)."""
        super().__init__(parent)
        self.base_dir = base_dir or Path.cwd()
        self.spec = spec
        self.registry = registry
        self.taken_ids = taken_ids
        self.cls = widget_class(spec.type)
        self.result_spec: WidgetSpec | None = None
        title = self.cls.display_name if self.cls else spec.type
        self.setWindowTitle(f"Proprietà — {spec.id} ({title})")
        self.setMinimumWidth(420)
        self.uses_tag = self.cls is None or self.cls.tag_kind != "none"

        root = QVBoxLayout(self)
        columns = QHBoxLayout()
        left = QVBoxLayout()
        columns.addLayout(left)
        root.addLayout(columns, 1)

        # generale
        general = QGroupBox("Generale")
        form = QFormLayout(general)
        self.id_edit = QLineEdit(spec.id)
        form.addRow("Id", self.id_edit)
        form.addRow("Tipo", QLabel(f"{title}  <span style='color:#8a949e'>({spec.type})</span>"))
        self.tag_combo = self._build_tag_combo(spec.tag)
        self.tag_info = QLabel()
        self.tag_info.setWordWrap(True)
        self.tag_info.setTextFormat(Qt.TextFormat.RichText)
        if self.uses_tag:
            form.addRow("Tag", self.tag_combo)
            form.addRow("", self.tag_info)
        self.label_edit = QLineEdit(spec.label)
        if self.cls is not None and self.cls.label_caption:
            self.label_edit.setPlaceholderText(self.cls.label_placeholder)
            label_caption = self.cls.label_caption
        else:
            self.label_edit.setPlaceholderText("vuoto = nome del tag" if self.uses_tag else "")
            label_caption = "Titolo" if self.cls is not None and self.cls.tag_kind == "none" else "Etichetta"
        if self.cls is None or self.cls.uses_label:
            form.addRow(label_caption, self.label_edit)
        left.addWidget(general)

        # geometria
        geometry = QGroupBox("Posizione e dimensioni")
        geo_form = QFormLayout(geometry)
        cw, ch = canvas_size
        self.x_spin = self._spin(spec.x, 0, cw)
        self.y_spin = self._spin(spec.y, 0, ch)
        self.w_spin = self._spin(spec.width, 10, cw)
        self.h_spin = self._spin(spec.height, 10, ch)
        row1, row2 = QHBoxLayout(), QHBoxLayout()
        for row, (a_label, a), (b_label, b) in ((row1, ("X", self.x_spin), ("Y", self.y_spin)), (row2, ("L", self.w_spin), ("A", self.h_spin))):
            row.addWidget(QLabel(a_label))
            row.addWidget(a, 1)
            row.addWidget(QLabel(b_label))
            row.addWidget(b, 1)
        geo_form.addRow("Posizione", row1)
        geo_form.addRow("Dimensioni", row2)
        left.addWidget(geometry)

        # visibilità condizionata (solo in esercizio)
        conditions = QGroupBox("Visibilità in esercizio")
        cond_form = QFormLayout(conditions)
        self.hide_combo, self.hide_when = self._condition_row(spec.hide_tag, spec.hide_when)
        self.disable_combo, self.disable_when = self._condition_row(spec.disable_tag, spec.disable_when)
        cond_form.addRow("Nascondi se", self._pair(self.hide_combo, self.hide_when))
        cond_form.addRow("Disattiva se", self._pair(self.disable_combo, self.disable_when))
        hint = QLabel("Tag Bool facoltativi. Nascosto: l'oggetto sparisce. Disattivato: resta visibile, velato e non"
                      " cliccabile; senza un valore valido del tag resta disattivato.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8a949e;")
        cond_form.addRow(hint)
        left.addWidget(conditions)
        left.addStretch(1)

        # proprietà specifiche
        self.fields: list[_PropField] = []
        schema = self.cls.props_schema if self.cls else ()
        if schema:
            props_box = QGroupBox(f"Proprietà {title}")
            props_form = QFormLayout(props_box)
            for definition in schema:
                present = definition.key in spec.props
                prop_field = _PropField(definition, spec.props.get(definition.key), present, registry, self.base_dir, pages, macros,
                                        recipes)
                self.fields.append(prop_field)
                props_form.addRow(definition.label, prop_field.editor)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(props_box)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setMinimumWidth(max(400, props_box.sizeHint().width() + 24))
            self.setMinimumWidth(820)
            scroll.setMinimumHeight(min(props_box.sizeHint().height() + 4, 520))
            columns.addWidget(scroll, 1)

        self.error_label = QLabel()
        self.error_label.setStyleSheet("color:#e74c3c;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        root.addWidget(self.error_label)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.tag_combo.currentTextChanged.connect(self._update_tag_info)
        self._update_tag_info()

    # ---- costruzione ----
    @staticmethod
    def _spin(value: int, lo: int, hi: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(lo, max(hi, value, lo))
        spin.setValue(value)
        return spin

    def _condition_row(self, current: str | None, when: bool) -> tuple[QComboBox, QComboBox]:
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo.addItem(NO_TAG)
        tags = sorted(self.registry, key=lambda t: (not t.data_type.is_bool, t.name.lower()))
        for tag in tags:
            if tag.data_type.is_bool or tag.data_type.is_numeric:
                combo.addItem(tag.name)
                if not tag.data_type.is_bool:
                    combo.setItemData(combo.count() - 1, QColor("#8a949e"), Qt.ItemDataRole.ForegroundRole)
        completer = QCompleter(self.registry.names(), combo)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        combo.setCompleter(completer)
        combo.setCurrentText(current or NO_TAG)
        state = QComboBox()
        state.addItem("= TRUE", True)
        state.addItem("= FALSE", False)
        state.setCurrentIndex(0 if when else 1)
        state.setEnabled(bool(current))
        combo.currentTextChanged.connect(lambda text: state.setEnabled(text.strip() not in ("", NO_TAG)))
        return combo, state

    @staticmethod
    def _pair(first: QWidget, second: QWidget) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(first, 1)
        row.addWidget(second)
        return box

    def _condition_tag(self, combo: QComboBox, what: str) -> str | None:
        text = combo.currentText().strip()
        if text in ("", NO_TAG):
            return None
        if is_param_ref(text):
            return text   # parametro di una pop-up
        if text not in self.registry:
            raise ValueError(f"Il tag {text!r} ({what}) non è presente nella tabella tag")
        tag = self.registry.get(text)
        if not (tag.data_type.is_bool or tag.data_type.is_numeric):
            raise ValueError(f"Il tag {text!r} ({what}) deve essere Bool, è {tag.data_type.value}")
        return text

    def _build_tag_combo(self, current: str | None) -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo.addItem(NO_TAG)
        compatible, other = [], []
        for tag in sorted(self.registry, key=lambda t: t.name.lower()):
            fits = self.cls is None or not self.cls.tag_problem(tag)
            (compatible if fits else other).append(tag)
        for tag in compatible + other:
            combo.addItem(tag.name)
            index = combo.count() - 1
            combo.setItemData(index, f"{tag.data_type.value}{' · scrivibile' if tag.writable else ''}\n{tag.description}", Qt.ItemDataRole.ToolTipRole)
            if tag in other:
                combo.setItemData(index, QColor("#8a949e"), Qt.ItemDataRole.ForegroundRole)
        completer = QCompleter(self.registry.names(), combo)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        combo.setCompleter(completer)
        combo.setCurrentText(current or NO_TAG)
        return combo

    # ---- tag ----
    def selected_tag_name(self) -> str | None:
        if not self.uses_tag:
            return None
        text = self.tag_combo.currentText().strip()
        return None if text in ("", NO_TAG) else text

    def _selected_tag(self) -> TagDefinition | None:
        name = self.selected_tag_name()
        return self.registry.get(name) if name and name in self.registry else None

    def _update_tag_info(self) -> None:
        name = self.selected_tag_name()
        tag = self._selected_tag()
        if name is None:
            text = "<span style='color:#8a949e'>widget non collegato</span>"
        elif tag is None and is_param_ref(name):
            text = ("<span style='color:#3498db'>parametro della finestra pop-up: il tag lo passa la macro che la apre"
                    "</span>")
        elif tag is None:
            text = f"<span style='color:#e74c3c'>tag {name!r} non presente nella tabella tag</span>"
        else:
            parts = [f"<b>{tag.data_type.value}</b>", "scrivibile" if tag.writable else "sola lettura"]
            if tag.extra.get("unit"):
                parts.append(f"unità {tag.extra['unit']}")
            text = " · ".join(parts)
            if tag.description:
                text += f"<br><span style='color:#8a949e'>{tag.description}</span>"
            problem = self.cls.tag_problem(tag) if self.cls else ""
            if problem:
                text += f"<br><span style='color:#f39c12'>⚠ {problem}</span>"
        self.tag_info.setText(text)

    # ---- conferma ----
    def build_spec(self) -> WidgetSpec:
        """Spec risultante dai campi; ValueError con un messaggio leggibile se non valida."""
        widget_id = self.id_edit.text().strip()
        if not widget_id:
            raise ValueError("L'id non può essere vuoto")
        if widget_id != self.spec.id and widget_id in self.taken_ids:
            raise ValueError(f"Esiste già un widget con id {widget_id!r}")
        tag_name = self.selected_tag_name()
        if tag_name is not None and tag_name not in self.registry and not is_param_ref(tag_name):
            raise ValueError(f"Il tag {tag_name!r} non è presente nella tabella tag")
        hide_tag = self._condition_tag(self.hide_combo, "nascondi se")
        disable_tag = self._condition_tag(self.disable_combo, "disattiva se")
        schema_keys = {f.definition.key for f in self.fields}
        props = {k: v for k, v in self.spec.props.items() if k not in schema_keys}
        for prop_field in self.fields:
            present, value = prop_field.value()
            if present:
                props[prop_field.definition.key] = value
        return WidgetSpec(
            id=widget_id,
            type=self.spec.type,
            x=self.x_spin.value(),
            y=self.y_spin.value(),
            width=self.w_spin.value(),
            height=self.h_spin.value(),
            tag=tag_name,
            label=self.label_edit.text(),
            props=props,
            hide_tag=hide_tag,
            hide_when=bool(self.hide_when.currentData()),
            disable_tag=disable_tag,
            disable_when=bool(self.disable_when.currentData()),
        )

    def accept(self) -> None:
        try:
            self.result_spec = self.build_spec()
        except ValueError as exc:
            self.error_label.setText(str(exc))
            self.error_label.show()
            return
        super().accept()


# ---- dialogo pagina -------------------------------------------------------------
PAGE_PRESETS = ((800, 480), (1024, 600), (1024, 768), (1280, 800), (1366, 768), (1600, 900), (1920, 1080))


class PageDialog(QDialog):
    """Titolo, dimensioni in pixel e sfondo (colore e/o immagine) di una pagina.

    Le dimensioni uguali a quelle del canvas del progetto non vengono salvate nella pagina,
    così la pagina segue il canvas se questo cambia.
    """

    def __init__(
        self,
        page: PageSpec,
        canvas: CanvasSpec,
        base_dir: Path,
        parent: QWidget | None = None,
        *,
        new: bool = False,
        macros: dict[str, str] | None = None,
        project: HmiProject | None = None,
    ) -> None:
        """`macros`: macro del progetto (id -> nome) avviabili all'apertura/chiusura della pagina.
        `project`: per mostrare i parametri usati da una finestra pop-up."""
        super().__init__(parent)
        self.page = page
        self.canvas = canvas
        self.project = project
        self.setWindowTitle("Nuova pagina" if new else f"Proprietà pagina — {page.title}")
        self.setMinimumWidth(460)
        form = QFormLayout(self)
        self.title_edit = QLineEdit(page.title)
        self.title_edit.selectAll()
        form.addRow("Titolo", self.title_edit)
        if not new:
            id_label = QLabel(f"<span style='color:#8a949e'>{page.id}</span>")
            id_label.setToolTip("Identificativo usato dai pulsanti di navigazione: non cambia rinominando la pagina")
            form.addRow("Id", id_label)
        self.popup_check = QCheckBox("Finestra pop-up: piccola, sopra l'HMI, aperta da una macro con i parametri")
        self.popup_check.setChecked(page.popup)
        self.popup_check.setToolTip("In esercizio non ha una scheda: si apre sopra le altre pagine e si chiude con la X, con Esc\n"
                                    "o con il passo macro «Chiudi finestra pop-up».")
        form.addRow("Tipo", self.popup_check)
        self.params_label = QLabel()
        self.params_label.setWordWrap(True)
        self.params_label.setTextFormat(Qt.TextFormat.RichText)
        form.addRow("", self.params_label)
        self.popup_check.toggled.connect(self._update_params_info)

        self.width_spin = QSpinBox()
        self.height_spin = QSpinBox()
        for spin, value in ((self.width_spin, page.width or canvas.width), (self.height_spin, page.height or canvas.height)):
            spin.setRange(MIN_PAGE_SIZE, MAX_PAGE_SIZE)
            spin.setSingleStep(10)
            spin.setSuffix(" px")
            spin.setValue(value)
            spin.valueChanged.connect(self._update_size_info)
        self.preset_combo = QComboBox()
        self.preset_combo.addItem("Personalizzata", None)
        self.preset_combo.addItem(f"Progetto ({canvas.width} × {canvas.height})", (canvas.width, canvas.height))
        for w, h in PAGE_PRESETS:
            self.preset_combo.addItem(f"{w} × {h}", (w, h))
        self.preset_combo.activated.connect(self._apply_preset)
        size_row = QHBoxLayout()
        size_row.addWidget(QLabel("L"))
        size_row.addWidget(self.width_spin, 1)
        size_row.addWidget(QLabel("A"))
        size_row.addWidget(self.height_spin, 1)
        size_row.addWidget(self.preset_combo, 1)
        form.addRow("Dimensioni", size_row)
        self.size_info = QLabel()
        self.size_info.setWordWrap(True)
        form.addRow("", self.size_info)

        self.scale_combo = QComboBox()
        self.scale_combo.addItem(f"Come il progetto — {SCALE_LABELS[canvas.scale]}", None)
        for mode in SCALE_MODES:
            self.scale_combo.addItem(SCALE_LABELS[mode], mode)
        self.scale_combo.setCurrentIndex(max(0, self.scale_combo.findData(page.scale)) if page.scale else 0)
        self.scale_combo.setToolTip("In esercizio la pagina si adatta alla finestra; in modifica resta a dimensione reale")
        self.scale_default = QCheckBox("Usa come predefinito per tutte le pagine del progetto")
        self.scale_default.setToolTip("Le pagine con un adattamento proprio lo mantengono")
        scale_box = QVBoxLayout()
        scale_box.addWidget(self.scale_combo)
        scale_box.addWidget(self.scale_default)
        form.addRow("Adatta allo schermo", scale_box)

        self.color_edit = _ColorEdit(page.background or "", canvas.background)
        self.color_edit.setToolTip("vuoto = colore del canvas del progetto")
        form.addRow("Colore di sfondo", self.color_edit)
        self.image_edit = _FileEdit(page.background_image or "", base_dir)
        form.addRow("Immagine di sfondo", self.image_edit)
        self.fit_combo = QComboBox()
        self.fit_combo.addItems(PAGE_FITS)
        self.fit_combo.setCurrentText(page.background_fit)
        form.addRow("Adattamento", self.fit_combo)
        self.open_combo = self._macro_combo(macros or {}, page.on_open)
        self.close_combo = self._macro_combo(macros or {}, page.on_close)
        form.addRow("Macro all'apertura", self.open_combo)
        form.addRow("Macro alla chiusura", self.close_combo)
        self._build_protection(form)
        self.error_label = QLabel()
        self.error_label.setStyleSheet("color:#e74c3c;")
        self.error_label.hide()
        form.addRow(self.error_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self._update_size_info()
        self._update_params_info()

    def _build_protection(self, form: QFormLayout) -> None:
        """Password d'apertura facoltativa (si salva solo l'hash)."""
        page = self.page
        self.protect_check = QCheckBox("Chiedi una password per aprire la pagina")
        self.protect_check.setChecked(page.protected)
        form.addRow("Protezione", self.protect_check)
        self.password_edit = QLineEdit()
        self.password_confirm = QLineEdit()
        for edit in (self.password_edit, self.password_confirm):
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.setPlaceholderText("lasciare vuoto per non cambiarla" if page.protected else f"almeno {MIN_LENGTH} caratteri")
        self.lock_spin = QSpinBox()
        self.lock_spin.setRange(0, 24 * 60)
        self.lock_spin.setSuffix(" min")
        self.lock_spin.setSpecialValueText("chiedi ogni volta")
        self.lock_spin.setValue(page.lock_minutes)
        self.lock_spin.setToolTip("La pagina resta sbloccata finché è aperta; dopo averla lasciata, per questi minuti.\n"
                                  "Per un tastierino numerico a schermo usare una password di sole cifre (PIN).")
        self._protection_rows = [("Password", self.password_edit), ("Ripeti password", self.password_confirm),
                                 ("Sblocco valido dopo l'uscita", self.lock_spin)]
        for label, widget in self._protection_rows:
            form.addRow(label, widget)
        self.protect_check.toggled.connect(self._update_protection)
        self._update_protection()

    def _update_protection(self) -> None:
        on = self.protect_check.isChecked()
        for _label, widget in self._protection_rows:
            widget.setEnabled(on)

    def protection_error(self) -> str:
        if not self.protect_check.isChecked():
            return ""
        first, second = self.password_edit.text(), self.password_confirm.text()
        if not first and not second:
            return "" if self.page.protected else "Inserire la password della pagina"
        if first != second:
            return "Le due password non coincidono"
        if len(first) < MIN_LENGTH:
            return f"La password deve avere almeno {MIN_LENGTH} caratteri"
        return ""

    def _protection_values(self) -> tuple[str | None, int]:
        if not self.protect_check.isChecked():
            return None, self.page.lock_minutes
        password = self.password_edit.text()
        return (hash_password(password) if password else self.page.password), self.lock_spin.value()

    def _update_params_info(self) -> None:
        popup = self.popup_check.isChecked()
        names = self.project.page_params(self.page) if self.project is not None else []
        if popup and names:
            text = "Parametri usati: " + ", ".join(f"<b>{{{n}}}</b>" for n in names) + ". La macro che apre la pop-up passa un valore per ognuno."
        elif popup:
            text = ("Negli oggetti scrivi i parametri fra graffe al posto dei tag e nei testi: tag <b>{start}</b>, "
                    "<b>{m}_Start</b>, etichetta «Motore <b>{nome}</b>». La macro che apre la pop-up passa i valori.")
        else:
            text = ""
        self.params_label.setText(f"<span style='color:#8a949e'>{text}</span>")
        self.params_label.setVisible(bool(text))

    def _apply_preset(self, index: int) -> None:
        size = self.preset_combo.itemData(index)
        if size:
            self.width_spin.setValue(size[0])
            self.height_spin.setValue(size[1])

    def _update_size_info(self) -> None:
        size = (self.width_spin.value(), self.height_spin.value())
        index = next((i for i in range(1, self.preset_combo.count()) if self.preset_combo.itemData(i) == size), 0)
        self.preset_combo.setCurrentIndex(index)
        outside = self.widgets_outside()
        if outside:
            self.size_info.setStyleSheet("color:#f39c12;")
            names = ", ".join(w.id for w in outside[:4]) + ("…" if len(outside) > 4 else "")
            self.size_info.setText(f"{len(outside)} oggetti escono dai bordi ({names}): resteranno tagliati finché non li sposti")
        else:
            self.size_info.setStyleSheet("color:#8a949e;")
            self.size_info.setText("Dimensione di disegno: in esercizio la pagina si adatta alla finestra secondo l'impostazione qui sotto")

    def widgets_outside(self) -> list[WidgetSpec]:
        w, h = self.width_spin.value(), self.height_spin.value()
        return [spec for spec in self.page.widgets if spec.x + spec.width > w or spec.y + spec.height > h]

    def chosen_size(self) -> tuple[int | None, int | None]:
        """Dimensioni da salvare: None dove coincidono con il canvas del progetto."""
        w, h = self.width_spin.value(), self.height_spin.value()
        return (None if w == self.canvas.width else w), (None if h == self.canvas.height else h)

    @staticmethod
    def _macro_combo(macros: dict[str, str], current: str | None) -> QComboBox:
        combo = QComboBox()
        combo.addItem("(nessuna)", "")
        for macro_id, name in macros.items():
            combo.addItem(f"{name}  ({macro_id})", macro_id)
        if current and combo.findData(current) < 0:
            combo.addItem(f"{current}  (inesistente)", current)
        combo.setCurrentIndex(max(0, combo.findData(current or "")))
        combo.setToolTip("Solo in esercizio. Chiusura = si passa a un'altra pagina." if macros else "Nessuna macro nel progetto: creale da Modifica > Macro…")
        return combo

    def apply(self) -> bool:
        """Scrive i valori nella pagina; restituisce True se qualcosa è cambiato."""
        title = self.title_edit.text().strip()
        color = self.color_edit.text()
        if not title:
            raise ValueError("Il titolo non può essere vuoto")
        if color and not QColor(color).isValid():
            raise ValueError(f"Colore {color!r} non valido")
        width, height = self.chosen_size()
        scale = self.scale_combo.currentData()
        changed = False
        if self.scale_default.isChecked() and scale and scale != self.canvas.scale:
            self.canvas.scale = scale
            changed = True
        if self.scale_default.isChecked() or scale == self.canvas.scale:
            scale = None  # segue il predefinito del progetto
        values = (title, color or None, self.image_edit.text() or None, self.fit_combo.currentText(), width, height, scale,
                  self.open_combo.currentData() or None, self.close_combo.currentData() or None, self.popup_check.isChecked())
        page = self.page
        current = (page.title, page.background, page.background_image, page.background_fit, page.width, page.height, page.scale,
                   page.on_open, page.on_close, page.popup)
        changed = changed or values != current
        (page.title, page.background, page.background_image, page.background_fit, page.width, page.height, page.scale,
         page.on_open, page.on_close, page.popup) = values
        error = self.protection_error()
        if error:
            raise ValueError(error)
        protection = self._protection_values()
        if protection != (page.password, page.lock_minutes):
            page.password, page.lock_minutes = protection
            changed = True
        return changed

    def accept(self) -> None:
        title, color = self.title_edit.text().strip(), self.color_edit.text()
        if not title or (color and not QColor(color).isValid()):
            self.error_label.setText("Titolo vuoto" if not title else f"Colore {color!r} non valido")
            self.error_label.show()
            return
        error = self.protection_error()
        if error:
            self.error_label.setText(error)
            self.error_label.show()
            return
        super().accept()
