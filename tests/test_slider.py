"""Slider e manopola: limiti, passo, trascinamento relativo, scrittura al rilascio, conferma, remoto."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from hmi.project import WidgetSpec
from hmi.widgets import WIDGET_TYPES, create_widget
from hmi.widgets.slider import slider_limits, snap

from .test_hmi import bus, publish  # noqa: F401  (fixture)


def make(bus, registry, type_, tag="Speed_Setpoint", w=300, h=70, **props):  # type: ignore[no-untyped-def]
    spec = WidgetSpec(id=f"w_{type_}", type=type_, x=0, y=0, width=w, height=h, tag=tag, label="Velocità", props=props)
    widget = create_widget(spec, bus, registry)
    widget.show()
    return widget


def test_limits_and_snap() -> None:
    assert slider_limits({}) == (0.0, 100.0, 1.0)
    assert slider_limits({"min": 10, "max": 5}) == (0.0, 100.0, 1.0)       # limiti non validi: default
    assert slider_limits({"min": 0, "max": 3000, "step": 0}) == (0.0, 3000.0, 0.0)
    assert snap(47.4, {"step": 5}) == 45 and snap(47.6, {"step": 5}) == 50
    assert snap(-3, {}) == 0 and snap(130, {}) == 100
    assert snap(12.34, {"min": 10, "max": 20, "step": 0.5}) == 12.5
    assert snap(1234.5, {"max": 3000, "step": 0}) == 1234.5


def test_registered_in_palette() -> None:
    assert WIDGET_TYPES["slider"].display_name.startswith("Slider")
    assert WIDGET_TYPES["knob"].display_name.startswith("Manopola")


def test_slider_relative_drag_writes_on_release(qapp, bus, registry) -> None:  # type: ignore[no-untyped-def]
    slider = make(bus, registry, "slider", min=0, max=3000, step=10, ticks=10)
    publish(bus, "Speed_Setpoint", 1500.0)
    _top, track, _labels = slider.layout_rects()
    y = int(track.center().y())
    QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=QPoint(20, y))   # tocco lontano dal cursore: non salta
    assert slider.dragging and slider.preview == 1500
    dx = round(track.width() / 10)
    QTest.mouseMove(slider, QPoint(20 + dx, y))                            # circa 1/10 della corsa = +300
    assert abs(slider.preview - 1800) <= 10 and slider.preview % 10 == 0
    assert bus._writer.writes == []                                        # nessuna scrittura durante il trascinamento
    target = slider.preview
    QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=QPoint(20 + dx, y))
    assert bus._writer.writes == [("Speed_Setpoint", target)]
    publish(bus, "Speed_Setpoint", target)
    assert slider.preview is None
    QTest.keyClick(slider, Qt.Key.Key_Right)
    assert bus._writer.writes[-1] == ("Speed_Setpoint", target + 10)
    QTest.keyClick(slider, Qt.Key.Key_End)
    assert bus._writer.writes[-1] == ("Speed_Setpoint", 3000.0)


def test_vertical_slider_continuous_and_integer_tag(qapp, bus, registry) -> None:  # type: ignore[no-untyped-def]
    slider = make(bus, registry, "slider", tag="Recipe_Number", w=80, h=300, min=1, max=20, step=1,
                  orientation="vertical", write_mode="continuous")
    publish(bus, "Recipe_Number", 5)
    _top, track, _labels = slider.layout_rects()
    x, y = int(track.center().x()), int(track.center().y())
    QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=QPoint(x, y))
    QTest.mouseMove(slider, QPoint(x, y - round(track.height() * 5 / 19)))  # verso l'alto = aumenta
    assert bus._writer.writes and bus._writer.writes[-1] == ("Recipe_Number", 10)
    assert isinstance(bus._writer.writes[-1][1], int)
    QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=QPoint(x, y - round(track.height() * 5 / 19)))


def test_knob_rotation_and_confirm(qapp, bus, registry, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    knob = make(bus, registry, "knob", w=200, h=220, min=0, max=100, step=1, confirm=True)
    publish(bus, "Speed_Setpoint", 0.0)
    center, radius, _c, _v = knob.geometry_()
    cx, cy, r = int(center.x()), int(center.y()), int(radius * 0.8)
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: answers.pop(0))
    for expected_writes in (0, 1):
        QTest.mousePress(knob, Qt.MouseButton.LeftButton, pos=QPoint(cx - r, cy))   # a sinistra (ore 9)
        QTest.mouseMove(knob, QPoint(cx - int(r * 0.7), cy - int(r * 0.7)))
        QTest.mouseMove(knob, QPoint(cx, cy - r))                                  # in alto: +90° in senso orario
        assert 30 <= knob.preview <= 36                                              # 90° su 270° = 1/3
        QTest.mouseRelease(knob, Qt.MouseButton.LeftButton, pos=QPoint(cx, cy - r))
        assert len(bus._writer.writes) == expected_writes                           # prima risposta No, poi Sì
    assert bus._writer.writes[-1][0] == "Speed_Setpoint" and 30 <= bus._writer.writes[-1][1] <= 36


def test_read_only_tag_does_not_write(qapp, bus, registry) -> None:  # type: ignore[no-untyped-def]
    slider = make(bus, registry, "slider", tag="Speed_Actual")
    publish(bus, "Speed_Actual", 10.0)
    QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=QPoint(50, 40))
    assert not slider.dragging
    QTest.keyClick(slider, Qt.Key.Key_Right)
    assert bus._writer.writes == []
    assert "non è scrivibile" in WIDGET_TYPES["slider"].tag_problem(registry.get("Speed_Actual"))


def test_remote_slider_checks_range_and_step(qapp, registry, tmp_path) -> None:  # type: ignore[no-untyped-def]
    from hmi.project import HmiProject
    from hmi.tag_bus import TagBus
    from web_remote.backend import Backend, CommandError
    from web_remote.security import AuditLog

    from .conftest import CONFIG_DIR
    from .test_hmi import Recorder
    from .test_remote_backend import session

    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    project.pages[0].widgets.append(WidgetSpec(id="sl", type="slider", x=0, y=0, width=300, height=70,
                                               tag="Speed_Setpoint", props={"min": 0, "max": 3000, "step": 50}))
    path = project.save(tmp_path / "p.json")
    backend = Backend(TagBus(Recorder()), registry, path, AuditLog(tmp_path / "a.log"))
    client = backend.attach(session(), lambda _m: None)
    try:
        client.handle({"action": "set", "page": "motore", "widget": "sl", "value": 1234})
        assert backend.bus._writer.writes[-1] == ("Speed_Setpoint", 1250.0)
        with pytest.raises(CommandError, match="fuori range"):
            client.handle({"action": "set", "page": "motore", "widget": "sl", "value": 4000})
        viewer = backend.attach(session("visualizzatore"), lambda _m: None)
        with pytest.raises(CommandError, match="solo visualizzare"):
            viewer.handle({"action": "set", "page": "motore", "widget": "sl", "value": 100})
    finally:
        for c in list(backend.clients):
            backend.detach(c)
