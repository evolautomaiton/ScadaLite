"""Ordine dei livelli in modalità modifica: avanti/indietro, primo piano/sfondo, immagine come sfondo."""

from __future__ import annotations

import pytest

from .conftest import CONFIG_DIR

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402

from hmi.main_window import MainWindow  # noqa: E402
from hmi.project import HmiProject  # noqa: E402
from hmi.tag_bus import TagBus  # noqa: E402
from hmi.widgets import HmiWidget  # noqa: E402

from .test_hmi import Recorder, _mouse  # noqa: E402

# a, b, c si sovrappongono; far sta lontano da tutti
WIDGETS = [
    {"id": "a", "type": "text", "x": 0, "y": 0, "width": 100, "height": 100},
    {"id": "far", "type": "text", "x": 500, "y": 500, "width": 50, "height": 50},
    {"id": "b", "type": "text", "x": 50, "y": 50, "width": 100, "height": 100},
    {"id": "c", "type": "text", "x": 80, "y": 80, "width": 100, "height": 100},
]


@pytest.fixture
def window(qapp, registry, tmp_path):
    data = {"pages": [{"id": "p", "title": "P", "widgets": [dict(w) for w in WIDGETS]}]}
    project = HmiProject.from_dict(data)
    project.path = tmp_path / "p.json"
    (tmp_path / "sfondo.svg").write_text((CONFIG_DIR / "images" / "serbatoio.svg").read_text())
    win = MainWindow(TagBus(Recorder()), registry, project)
    win.set_edit_mode(True)
    return win


def order(canvas):
    """Ordine Z: lista del canvas, lista del progetto e figli Qt devono coincidere."""
    ids = [w.spec.id for w in canvas.widgets]
    assert [s.id for s in canvas.page.widgets] == ids
    assert [c.spec.id for c in canvas.children() if isinstance(c, HmiWidget) and not c.isHidden()] == ids
    return ids


def test_click_does_not_change_stacking(window):
    canvas = window.canvases[0]
    widget = canvas.widgets[0]
    start = QPoint(5, 5)
    widget._overlay.mousePressEvent(_mouse(QMouseEvent.Type.MouseButtonPress, start, QPoint(5, 5)))
    widget._overlay.mouseReleaseEvent(_mouse(QMouseEvent.Type.MouseButtonRelease, start, QPoint(5, 5)))
    assert canvas.selected is widget
    assert order(canvas) == ["a", "far", "b", "c"]


def test_restack_steps_over_overlapping_widgets(window):
    canvas = window.canvases[0]
    a = canvas.widgets[0]
    assert canvas.restack(a, "up")            # scavalca b (far non si sovrappone)
    assert order(canvas) == ["far", "b", "a", "c"]
    assert canvas.restack(a, "up")
    assert order(canvas) == ["far", "b", "c", "a"]
    assert not canvas.restack(a, "up")        # già in cima
    assert canvas.restack(a, "down")
    assert order(canvas) == ["far", "b", "a", "c"]
    assert canvas.restack(a, "bottom")
    assert order(canvas) == ["a", "far", "b", "c"]
    assert not canvas.restack(a, "bottom")
    far = canvas.widgets[1]
    assert canvas.restack(far, "up")          # nessuno sovrapposto: un posto
    assert order(canvas) == ["a", "b", "far", "c"]
    assert canvas.restack(far, "top")
    assert order(canvas) == ["a", "b", "c", "far"]
    assert window.dirty and window.save_project()
    saved = HmiProject.load(window.project.path)
    assert [w.id for w in saved.pages[0].widgets] == ["a", "b", "c", "far"]


def test_edit_menu_actions_follow_selection(window):
    canvas = window.canvases[0]
    assert not window.raise_action.isEnabled()
    canvas.select(canvas.widgets[-1])                # c
    assert window.lower_bottom_action.isEnabled()
    window.lower_action.trigger()
    assert order(canvas) == ["a", "far", "c", "b"]
    window.lower_bottom_action.trigger()
    assert order(canvas) == ["c", "a", "far", "b"]
    window.raise_top_action.trigger()
    assert order(canvas) == ["a", "far", "b", "c"]
    window.raise_action.trigger()                    # già in cima: nulla
    assert order(canvas) == ["a", "far", "b", "c"]


def test_widgets_at_finds_covered_widgets(window):
    canvas = window.canvases[0]
    assert [w.spec.id for w in canvas.widgets_at(QPoint(90, 90))] == ["a", "b", "c"]
    assert [w.spec.id for w in canvas.widgets_at(QPoint(520, 520))] == ["far"]


def test_image_used_as_page_background(window, monkeypatch):
    canvas = window.canvases[0]
    image = canvas.add_widget("image", QPoint(300, 300))
    image.spec.props.update(file="sfondo.svg", fit="stretch")
    assert order(canvas)[-1] == image.spec.id
    assert canvas.use_as_background(image)
    assert canvas.page.background_image == "sfondo.svg" and canvas.page.background_fit == "stretch"
    assert image not in canvas.widgets and order(canvas) == ["a", "far", "b", "c"]
    assert canvas.selected is None

    # sfondo già presente: si chiede conferma
    other = canvas.add_widget("image")
    other.spec.props.update(file="altro.png")
    monkeypatch.setattr("hmi.main_window.QMessageBox.question", lambda *a, **k: 0)
    assert not canvas.use_as_background(other)
    assert canvas.page.background_image == "sfondo.svg" and other in canvas.widgets
    assert window.save_project()
    assert HmiProject.load(window.project.path).pages[0].background_image == "sfondo.svg"
