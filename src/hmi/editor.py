"""Strumenti della modalità modifica: palette dei widget e dialogo delle proprietà.

- `WidgetPalette`: elenco dei tipi registrati con anteprima; si trascina un elemento sulla
  pagina, oppure doppio click per aggiungerlo alla pagina corrente.
- `PropertiesDialog`: modifica id, tag, etichetta, geometria e `props` di un widget, con i
  campi generati dallo `props_schema` della classe. Restituisce un nuovo `WidgetSpec`; le
  chiavi di `props` non descritte dallo schema vengono conservate.
"""

from __future__ import annotations

import copy
from typing import Any, Callable

import yaml
from PySide6.QtCore import QMimeData, QPoint, QSize, Qt
from PySide6.QtGui import QColor, QDrag, QIcon, QPainter, QPixmap, QRegion
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from scada_core.models import TagDefinition
from scada_core.registry import TagRegistry

from .project import WidgetSpec
from .tag_bus import TagBus
from .widgets import WIDGET_TYPES, HmiWidget, PropDef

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
        label=cls.display_name or type_name,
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
    spec.width = min(spec.width, 170)  # i widget molto larghi (barra) diventerebbero una riga illeggibile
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
        self.line.setPlaceholderText(default or "")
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
        color = QColor(self.line.text().strip() or (self._default or "#000000"))
        shown = color.name() if color.isValid() else "transparent"
        self.swatch.setStyleSheet(f"background:{shown}; border:1px solid #56606b; border-radius:3px;")

    def _pick(self) -> None:
        start = QColor(self.line.text().strip() or (self._default or "#ffffff"))
        color = QColorDialog.getColor(start, self, "Colore")
        if color.isValid():
            self.line.setText(color.name())

    def text(self) -> str:
        return self.line.text().strip()


class _PropField:
    """Campo del modulo per una `PropDef`; `value()` restituisce (presente, valore) o solleva ValueError."""

    def __init__(self, definition: PropDef, current: Any, present: bool) -> None:
        self.definition = definition
        kind = definition.kind
        default = definition.default
        shown = current if present else default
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
        elif kind == "color":
            self.editor = _ColorEdit(str(current) if present else "", default)
        else:
            text = ""
            if present and current is not None:
                text = yaml.safe_dump(current, default_flow_style=True).strip().removesuffix("...").strip() if kind == "literal" else str(current)
            self.editor = QLineEdit(text)
            if default is None:
                placeholder = definition.help or "automatico"
            else:
                placeholder = str(default).lower() if isinstance(default, bool) else str(default)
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
        else:
            text = self.editor.text().strip()  # type: ignore[attr-defined]
            if not text:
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
    ) -> None:
        super().__init__(parent)
        self.spec = spec
        self.registry = registry
        self.taken_ids = taken_ids
        self.cls = widget_class(spec.type)
        self.result_spec: WidgetSpec | None = None
        title = self.cls.display_name if self.cls else spec.type
        self.setWindowTitle(f"Proprietà — {spec.id} ({title})")
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)

        # generale
        general = QGroupBox("Generale")
        form = QFormLayout(general)
        self.id_edit = QLineEdit(spec.id)
        form.addRow("Id", self.id_edit)
        form.addRow("Tipo", QLabel(f"{title}  <span style='color:#8a949e'>({spec.type})</span>"))
        self.tag_combo = self._build_tag_combo(spec.tag)
        form.addRow("Tag", self.tag_combo)
        self.tag_info = QLabel()
        self.tag_info.setWordWrap(True)
        self.tag_info.setTextFormat(Qt.TextFormat.RichText)
        form.addRow("", self.tag_info)
        self.label_edit = QLineEdit(spec.label)
        self.label_edit.setPlaceholderText("vuoto = nome del tag")
        form.addRow("Etichetta", self.label_edit)
        root.addWidget(general)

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
        root.addWidget(geometry)

        # proprietà specifiche
        self.fields: list[_PropField] = []
        schema = self.cls.props_schema if self.cls else ()
        if schema:
            props_box = QGroupBox(f"Proprietà {title}")
            props_form = QFormLayout(props_box)
            for definition in schema:
                present = definition.key in spec.props
                prop_field = _PropField(definition, spec.props.get(definition.key), present)
                self.fields.append(prop_field)
                props_form.addRow(definition.label, prop_field.editor)
            root.addWidget(props_box)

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
        if tag_name is not None and tag_name not in self.registry:
            raise ValueError(f"Il tag {tag_name!r} non è presente nella tabella tag")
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
        )

    def accept(self) -> None:
        try:
            self.result_spec = self.build_spec()
        except ValueError as exc:
            self.error_label.setText(str(exc))
            self.error_label.show()
            return
        super().accept()
