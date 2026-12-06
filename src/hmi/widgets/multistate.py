"""Multistato: un tag numerico (Int, Word, Bool...) scelto tra stati programmati; ogni stato ha il
suo testo, i suoi colori, il suo bordo e un'immagine di sfondo facoltativa.

props:
  states: elenco degli stati, nell'ordine dell'editor
    {"value": 0, "text": "Fermo", "background": "#5a6470", "color": "#ffffff",
     "border_color": "#2b3036", "image": "images/pompa_ferma.svg", "image_fit": "contain",
     "blink": false}
    lo stato senza "value" (al massimo uno) vale per tutti i valori non programmati.
    Nel testo `{value}` e `{unit}` diventano il valore del tag e la sua unità.
  font_family, font_size (16), bold (true), align (left|center|right), border_width (2), radius (4)

Senza un valore valido in esercizio mostra "—" in grigio; con qualità non buona mostra lo stato
attenuato. In modifica, o se non c'è un tag collegato, mostra il primo stato programmato come anteprima.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPaintEvent, QPen

from ..graphics import FITS, load_image, resolve_path
from .base import STALE_COLOR, HmiWidget, PropDef, format_number, register_widget

STATE_FIELDS = ("value", "text", "background", "color", "border_color", "image", "image_fit", "blink")
STYLE_FIELDS = ("background", "color", "border_color", "image", "image_fit", "blink")   # "aspetto"
STATE_DEFAULTS: dict[str, Any] = {
    "text": "",
    "background": "#3b4450",
    "color": "#ffffff",
    "border_color": "#56606b",
    "image": "",
    "image_fit": "contain",
    "blink": False,
}
_HALIGN = {"left": Qt.AlignmentFlag.AlignLeft, "center": Qt.AlignmentFlag.AlignHCenter, "right": Qt.AlignmentFlag.AlignRight}
BLINK_MS = 500


def state_value(raw: Any) -> int | None:
    """Valore intero di uno stato (o di un tag); None se mancante o non intero."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        return int(raw)
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else None
    try:
        return int(str(raw).strip(), 0)   # accetta anche 0x10
    except ValueError:
        try:
            number = float(str(raw).strip().replace(",", "."))
        except ValueError:
            return None
        return int(number) if number.is_integer() else None


def normalize_states(raw: Any) -> list[dict[str, Any]]:
    """Stati completi di tutti i campi; elementi non validi scartati."""
    states: list[dict[str, Any]] = []
    for item in raw or ():
        if not isinstance(item, dict):
            continue
        state = dict(STATE_DEFAULTS)
        state.update({k: v for k, v in item.items() if k in STATE_FIELDS and k != "value" and v is not None})
        state["value"] = state_value(item.get("value"))
        state["blink"] = bool(state.get("blink"))
        states.append(state)
    return states


def compact_state(state: dict[str, Any]) -> dict[str, Any]:
    """Stato da salvare: solo i campi diversi dal default (value sempre, se c'è)."""
    data: dict[str, Any] = {}
    if state.get("value") is not None:
        data["value"] = state["value"]
    for key in STATE_FIELDS[1:]:
        value = state.get(key, STATE_DEFAULTS[key])
        if key == "text" or value != STATE_DEFAULTS[key]:
            data[key] = value
    return data


@register_widget
class MultiStateWidget(HmiWidget):
    type_name = "multistate"
    display_name = "Multistato"
    default_size = (180, 50)
    tag_kind = "numeric"
    uses_label = False
    passive = True
    default_props = {
        "states": [
            {"value": 0, "text": "Fermo", "background": "#5a6470"},
            {"value": 1, "text": "In marcia", "background": "#2ecc40", "color": "#10261a"},
            {"value": 2, "text": "Allarme", "background": "#e74c3c", "blink": True},
            {"text": "Stato {value}?", "background": "#2b3036", "color": "#f39c12", "border_color": "#f39c12"},
        ]
    }
    props_schema = (
        PropDef("states", "Stati", "states", None),
        PropDef("font_family", "Carattere", "font", None, help="vuoto = carattere di sistema"),
        PropDef("font_size", "Dimensione testo", "int", 16),
        PropDef("bold", "Grassetto", "bool", True),
        PropDef("align", "Allineamento", "choice", "center", tuple(_HALIGN)),
        PropDef("border_width", "Spessore bordo", "int", 2),
        PropDef("radius", "Raggio angoli", "int", 4),
    )

    def build(self) -> None:
        self._blink_on = True
        self._blink = QTimer(self)
        self._blink.setInterval(BLINK_MS)
        self._blink.timeout.connect(self._toggle_blink)

    # ---- stato corrente ----
    def states(self) -> list[dict[str, Any]]:
        return normalize_states(self.prop("states"))

    def state_for(self, raw: Any) -> dict[str, Any] | None:
        """Stato programmato per il valore `raw`, altrimenti quello per gli altri valori (o None)."""
        states = self.states()
        number = state_value(raw)
        if number is not None:
            for state in states:
                if state["value"] == number:
                    return state
        return next((s for s in states if s["value"] is None), None)

    def current_state(self) -> dict[str, Any] | None:
        """Stato da mostrare; None = nessun valore (trattino grigio)."""
        if self.value is None or self.value.value is None:
            if self.edit_mode or not self.spec.tag:
                states = self.states()
                return next((s for s in states if s["value"] is not None), states[0] if states else None)
            return None
        return self.state_for(self.value.value)

    def state_text(self, state: dict[str, Any]) -> str:
        raw = str(state.get("text") or "")
        if "{" not in raw:
            return raw
        value = "—"
        if self.value is not None and self.value.value is not None:
            value = format_number(self.value.value, 0 if state_value(self.value.value) is not None else 2)
        return raw.replace("{value}", value).replace("{unit}", self.unit)

    def on_value(self, value) -> None:  # type: ignore[no-untyped-def]
        self._update_blink()

    def set_edit_mode(self, enabled: bool, grid: int = 10) -> None:
        super().set_edit_mode(enabled, grid)
        self._update_blink()
        self.update()

    def _update_blink(self) -> None:
        state = self.current_state()
        blinking = bool(state and state.get("blink")) and not self.edit_mode and not self.is_stale
        if blinking and not self._blink.isActive():
            self._blink_on = True
            self._blink.start()
        elif not blinking and self._blink.isActive():
            self._blink.stop()
            self._blink_on = True

    def _toggle_blink(self) -> None:
        self._blink_on = not self._blink_on
        self.update()

    def config_problem(self) -> str:
        problems = []
        seen: set[int] = set()
        for state in self.states():
            number = state["value"]
            if number is not None and number in seen:
                problems.append(f"valore {number} programmato in più stati")
            if number is not None:
                seen.add(number)
            if state.get("image"):
                asset = load_image(resolve_path(str(state["image"]), self.base_dir))
                if not asset.ok:
                    problems.append(asset.error)
        if self.value is not None and self.value.is_good and self.value.value is not None and self.state_for(self.value.value) is None:
            problems.append(f"valore {self.value.value} senza stato programmato")
        return "\n".join(dict.fromkeys(problems))

    def text_font(self) -> QFont:
        font = QFont(self.font())
        family = self.prop("font_family")
        if family:
            font.setFamily(str(family))
        font.setPixelSize(max(4, int(self.prop("font_size", 16))))
        font.setBold(bool(self.prop("bold", True)))
        return font

    # ---- disegno ----
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        border_width = max(0, int(self.prop("border_width", 2)))
        inset = border_width / 2 if border_width else 0.5
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        radius = max(0, int(self.prop("radius", 4)))
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        state = self.current_state()
        if state is None:
            painter.setPen(QPen(QColor(STALE_COLOR), max(1, border_width)))
            painter.setBrush(QColor("#2b3036"))
            painter.drawPath(path)
            painter.setFont(self.text_font())
            painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), "—")
            return

        stale = bool(self.spec.tag) and self.value is not None and not self.value.is_good
        if stale:
            painter.setOpacity(0.45)
        elif not self._blink_on:
            painter.setOpacity(0.25)

        background = str(state.get("background") or "")
        if background and QColor(background).isValid():
            painter.fillPath(path, QColor(background))
        if state.get("image"):
            asset = load_image(resolve_path(str(state["image"]), self.base_dir))
            if asset.ok:
                painter.save()
                painter.setClipPath(path)
                fit = str(state.get("image_fit") or "contain")
                asset.draw(painter, rect, fit if fit in FITS else "contain")
                painter.restore()
        text = self.state_text(state)
        if text:
            painter.setFont(self.text_font())
            painter.setPen(QColor(STALE_COLOR if stale else (state.get("color") or STATE_DEFAULTS["color"])))
            flags = _HALIGN.get(str(self.prop("align", "center")), Qt.AlignmentFlag.AlignHCenter)
            flags |= Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap
            painter.drawText(rect.adjusted(4 + border_width, 2, -4 - border_width, -2), int(flags), text)
        border = str(state.get("border_color") or "")
        if border_width and border and QColor(border).isValid():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(border), border_width))
            painter.drawPath(path)
