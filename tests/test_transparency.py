"""Pulsanti trasparenti (aree di click su immagini) e forme cliccabili solo dentro il disegno."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402

from hmi.main_window import MainWindow  # noqa: E402
from hmi.project import HmiProject  # noqa: E402
from hmi.tag_bus import TagBus  # noqa: E402
from hmi.widgets import WIDGET_TYPES, HmiWidget  # noqa: E402
from hmi.widgets.base import button_style, rgba  # noqa: E402
from scada_core.models import Quality, TagValue  # noqa: E402

from .test_hmi import Recorder, click  # noqa: E402

BUTTON_TYPES = ("button", "macro_button", "page_button", "recipe_button", "viewer_button")

# triangolo con la punta in alto: gli angoli in basso a sinistra e in alto a sinistra del
# riquadro sono fuori dalla forma
TRIANGLE = [[0.5, 0], [1, 1], [0, 1]]
WIDGETS = [
    {"id": "sotto", "type": "page_button", "x": 0, "y": 0, "width": 200, "height": 200, "props": {"page": "altra"}},
    {"id": "area", "type": "polygon", "x": 0, "y": 0, "width": 200, "height": 200,
     "props": {"points": TRIANGLE, "anim": {"touch": {"page": "terza"}}}},
    {"id": "trasparente", "type": "button", "tag": "Motor_Start", "label": "", "x": 300, "y": 0, "width": 100, "height": 60,
     "props": {"mode": "toggle", "transparent": True}},
]


@pytest.fixture
def window(qapp, registry, tmp_path):
    data = {"pages": [{"id": "p", "title": "P", "widgets": [dict(w) for w in WIDGETS]},
                      {"id": "altra", "title": "Altra", "widgets": []}, {"id": "terza", "title": "Terza", "widgets": []}]}
    project = HmiProject.from_dict(data)
    project.path = tmp_path / "p.json"
    win = MainWindow(TagBus(Recorder()), registry, project)
    win.set_edit_mode(False)
    return win


def widget(win: MainWindow, wid: str) -> HmiWidget:
    return next(w for w in win.canvases[0].widgets if w.spec.id == wid)


def test_rgba_and_button_style():
    assert rgba("#2e86de") == "#2e86de"
    assert rgba("#2e86de", 0.35) == "rgba(46,134,222,89)"
    assert rgba("#802e86de") == "rgba(46,134,222,128)"     # #AARRGGBB del selettore con trasparenza
    normal = button_style("#3b4450")
    assert "#3b4450" in normal and "border:1px solid" in normal
    invisible = button_style(None, transparent=True)
    assert "background:transparent" in invisible and "border:none" in invisible


@pytest.mark.parametrize("type_name", BUTTON_TYPES)
def test_every_button_has_the_transparent_option(type_name):
    assert "transparent" in {p.key for p in WIDGET_TYPES[type_name].props_schema}


def test_transparent_button_is_an_invisible_click_area(window):
    button = widget(window, "trasparente")
    assert button.button.text() == ""                        # niente nome del tag come testo
    assert "background:transparent" in button.button.styleSheet()
    button.on_value(TagValue("Motor_Start", True, Quality.GOOD))
    assert "rgba(46,134,222,89)" in button.button.styleSheet()  # attivo: velatura del colore attivo


def test_transparent_button_with_label_shows_only_the_label(qapp, registry):
    from hmi.widgets import create_widget
    from hmi.project import WidgetSpec

    bus = TagBus(Recorder())
    spec = WidgetSpec(id="b", type="page_button", x=0, y=0, width=100, height=40, label="", props={"page": "trend", "transparent": True})
    assert create_widget(spec, bus, registry).button.text() == ""
    spec = WidgetSpec(id="b", type="page_button", x=0, y=0, width=100, height=40, label="Vai", props={"page": "trend", "transparent": True})
    assert create_widget(spec, bus, registry).button.text() == "Vai"


def test_shape_click_only_inside_the_drawing(window):
    canvas = window.canvases[0]
    area = widget(window, "area")
    assert not area.mask().isEmpty()
    inside, corner = QPoint(100, 150), QPoint(5, 5)
    assert canvas.childAt(inside) is not None and _owner(canvas.childAt(inside)) is area
    assert _owner(canvas.childAt(corner)) is widget(window, "sotto")   # fuori dal triangolo: l'oggetto sotto
    assert area.hit_path().contains(QPointF(inside)) and not area.hit_path().contains(QPointF(corner))
    click(area)  # centro del riquadro (100, 100): dentro il triangolo
    assert window.current_canvas.page.id == "terza"


def test_shape_mask_only_in_operation(window):
    area = widget(window, "area")
    window.set_edit_mode(True)
    assert area.mask().isEmpty()                                     # in modifica si seleziona tutto il riquadro
    window.set_edit_mode(False)
    assert not area.mask().isEmpty()


def test_open_line_is_clickable_only_on_the_stroke(qapp, registry):
    from hmi.project import WidgetSpec
    from hmi.widgets import create_widget

    spec = WidgetSpec(id="l", type="line", x=0, y=0, width=200, height=100,
                      props={"points": [[0, 0.5], [1, 0.5]], "line": "#ffffff", "anim": {"touch": {"page": "trend"}}})
    line = create_widget(spec, TagBus(Recorder()), registry)
    line.set_edit_mode(False)
    assert line.hit_path().contains(QPointF(100, 50)) and not line.hit_path().contains(QPointF(100, 5))


def test_color_editor_keeps_transparency(qapp, monkeypatch):
    from PySide6.QtWidgets import QColorDialog

    from hmi.editor import _ColorEdit

    edit = _ColorEdit("", None)
    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **k: QColor(255, 0, 0, 77))
    edit._pick()
    assert edit.text() == "#4dff0000" and edit.swatch.text() == "30%"
    monkeypatch.setattr(QColorDialog, "getColor", lambda *a, **k: QColor(255, 0, 0))
    edit._pick()
    assert edit.text() == "#ff0000" and edit.swatch.text() == ""


def _owner(child):
    while child is not None and not isinstance(child, HmiWidget):
        child = child.parentWidget()
    return child
