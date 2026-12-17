"""Linea disegnata dal punto iniziale al finale e vertici trascinati sulla pagina."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from hmi.line_draw import LineDrawLayer, constrain  # noqa: E402
from hmi.main_window import MainWindow  # noqa: E402
from hmi.project import HmiProject  # noqa: E402
from hmi.tag_bus import TagBus  # noqa: E402
from hmi.widgets.shapes import LineShape, fit_axis  # noqa: E402

from .test_hmi import Recorder  # noqa: E402

NO = Qt.KeyboardModifier.NoModifier


@pytest.fixture
def window(qapp, registry, tmp_path):
    data = {"pages": [{"id": "p", "title": "P", "widgets": [
        {"id": "img", "type": "text", "x": 0, "y": 0, "width": 400, "height": 300},
        {"id": "tri", "type": "polygon", "x": 300, "y": 300, "width": 100, "height": 100, "props": {"points": [[0.5, 0], [1, 1], [0, 1]]}},
    ]}]}
    project = HmiProject.from_dict(data)
    project.path = tmp_path / "p.json"
    win = MainWindow(TagBus(Recorder()), registry, project)
    win.set_edit_mode(True)
    return win


def send(widget, kind, x, y, button=Qt.MouseButton.LeftButton, modifiers=NO):
    pos = QPointF(x, y)
    buttons = Qt.MouseButton.NoButton if kind == QMouseEvent.Type.MouseMove else button
    QApplication.sendEvent(widget, QMouseEvent(kind, pos, widget.mapToGlobal(pos), button, buttons, modifiers))


PRESS, MOVE, RELEASE = QMouseEvent.Type.MouseButtonPress, QMouseEvent.Type.MouseMove, QMouseEvent.Type.MouseButtonRelease


def ends(line: LineShape) -> list[tuple[float, float]]:
    return [(round(p.x(), 1), round(p.y(), 1)) for p in line.page_vertices()]


def lines(canvas) -> list[LineShape]:
    return [w for w in canvas.widgets if isinstance(w, LineShape)]


def test_fit_axis_keeps_points_inside_padding():
    assert fit_axis([100, 300], 2) == (98, 204, [0.0, 1.0])
    start, size, (a, b) = fit_axis([50, 50], 2)              # verticale: x al centro del lato minimo
    assert size == 20 and a == b == 0.5 and start + 2 + 0.5 * (size - 4) == 50


def test_constrain_to_45_degrees():
    assert constrain(QPointF(0, 0), QPointF(100, 8)) == QPointF(100, 0)
    assert constrain(QPointF(0, 0), QPointF(60, -50)) == QPointF(60, -60)
    assert constrain(QPointF(0, 0), QPointF(-4, 90)) == QPointF(0, 90)


def test_palette_line_is_drawn_by_dragging(window):
    canvas = window.canvases[0]
    assert window.add_widget("line") is None and isinstance(canvas.drawing, LineDrawLayer)
    layer = canvas.drawing
    send(layer, PRESS, 102, 48)                       # sopra un altro oggetto: il livello prende il clic
    send(layer, MOVE, 251, 179, modifiers=NO)
    send(layer, RELEASE, 251, 179)
    assert canvas.drawing is None
    (line,) = lines(canvas)
    assert ends(line) == [(100.0, 50.0), (250.0, 180.0)]   # agganciati alla griglia di 10
    assert canvas.selected is line and line.spec.props["points"] == [[0.0, 0.0], [1.0, 1.0]]
    assert (line.spec.x, line.spec.y) == (line.x(), line.y())


def test_two_clicks_and_vertical_line(window):
    canvas = window.canvases[0]
    layer = canvas.start_drawing("line")
    send(layer, PRESS, 200, 40)
    send(layer, RELEASE, 200, 40)                    # primo clic: si aspetta il secondo
    assert canvas.drawing is layer and not lines(canvas)
    send(layer, PRESS, 200, 260)
    (line,) = lines(canvas)
    assert ends(line) == [(200.0, 40.0), (200.0, 260.0)]


def test_shift_and_ctrl(window):
    canvas = window.canvases[0]
    layer = canvas.start_drawing("line", QPoint(100, 100))     # da trascinamento della palette: inizio fissato
    send(layer, PRESS, 197, 113, modifiers=Qt.KeyboardModifier.ShiftModifier)
    assert ends(lines(canvas)[0]) == [(100.0, 100.0), (200.0, 100.0)]   # fine agganciata alla griglia, poi orizzontale
    layer = canvas.start_drawing("line")
    send(layer, PRESS, 13, 17, modifiers=Qt.KeyboardModifier.ControlModifier)
    send(layer, RELEASE, 77, 91, modifiers=Qt.KeyboardModifier.ControlModifier)
    assert ends(lines(canvas)[1]) == [(13.0, 17.0), (77.0, 91.0)]


def test_escape_cancels(window):
    canvas = window.canvases[0]
    layer = canvas.start_drawing("line")
    QApplication.sendEvent(layer, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, NO))
    assert canvas.drawing is None and not lines(canvas)
    layer = canvas.start_drawing("line")
    window.set_edit_mode(False)
    assert canvas.drawing is None and not lines(canvas)


def test_drop_from_palette_starts_at_drop_point(window):
    canvas = window.canvases[0]
    assert canvas.insert_widget("line", QPoint(41, 62)) is None
    assert canvas.drawing.start == QPointF(40, 60)
    assert canvas.insert_widget("led", QPoint(300, 200)) is not None   # gli altri oggetti compaiono subito


def test_drag_vertex_handle(window):
    canvas = window.canvases[0]
    line = canvas.add_drawn_widget("line", [QPointF(100, 100), QPointF(200, 100)])
    overlay = line._overlay
    start = line.edit_vertices()[1]
    send(overlay, PRESS, start.x(), start.y())
    target = overlay.mapFromGlobal(canvas.mapToGlobal(QPoint(160, 240)))
    send(overlay, MOVE, target.x(), target.y(), button=Qt.MouseButton.NoButton)
    send(overlay, RELEASE, target.x(), target.y())
    assert ends(line) == [(100.0, 100.0), (160.0, 240.0)]
    assert line.spec.width == line.width() and line.spec.height == line.height()
    saved = HmiProject.from_dict(window.project.to_dict())
    spec = next(w for w in saved.pages[0].widgets if w.type == "line")
    assert spec.props["points"] == line.spec.props["points"]


def test_polygon_vertices_have_handles_too(window):
    canvas = window.canvases[0]
    tri = next(w for w in canvas.widgets if w.spec.id == "tri")
    assert tri._overlay._vertices() == []            # solo quando è selezionato
    canvas.select(tri)
    assert len(tri._overlay._vertices()) == 3
    points = tri.page_vertices()
    points[0] = QPointF(350, 250)
    tri.set_vertices(points)
    assert [(round(p.x()), round(p.y())) for p in tri.page_vertices()][0] == (350, 250)
