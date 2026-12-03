from __future__ import annotations

import json
import time

import pytest

from scada_core.errors import ConfigError
from scada_core.mock_source import MockTagSource
from scada_core.models import Quality, TagValue

from .conftest import CONFIG_DIR

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from hmi.bridge import SourceBridge  # noqa: E402
from hmi.main_window import MainWindow  # noqa: E402
from hmi.project import HmiProject, WidgetSpec  # noqa: E402
from hmi.tag_bus import TagBus  # noqa: E402
from hmi.widgets import WIDGET_TYPES, UnknownWidget, create_widget  # noqa: E402


class Recorder:
    def __init__(self):
        self.writes = []

    def __call__(self, name, value):
        self.writes.append((name, value))


def process_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        QApplication.processEvents()
        if time.monotonic() > deadline:
            raise AssertionError("condizione non raggiunta")
        time.sleep(0.01)


@pytest.fixture
def bus(qapp):
    return TagBus(Recorder())


def make(bus, registry, type_, tag, **props):
    spec = WidgetSpec(id=f"w_{type_}", type=type_, x=10, y=10, width=200, height=50, tag=tag, label="L", props=props)
    return create_widget(spec, bus, registry)


def publish(bus, name, value, quality=Quality.GOOD):
    bus.publish(TagValue(name, value, quality))
    QApplication.processEvents()


# ---- progetto --------------------------------------------------------------
def test_example_project_is_valid(registry):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    assert [p.id for p in project.pages] == ["motore", "serbatoio"]
    assert project.validate(registry, WIDGET_TYPES) == []
    assert {"button", "led", "numeric_display", "numeric_input", "bar_gauge"} <= {w.type for w in project.all_widgets()}


@pytest.mark.parametrize("suffix", [".json", ".yaml"])
def test_project_roundtrip(tmp_path, suffix):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    target = project.save(tmp_path / f"copy{suffix}")
    assert HmiProject.load(target).to_dict() == project.to_dict()


def test_project_errors(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"pages": [{"id": "p", "widgets": [{"id": "a", "type": "led"}, {"id": "a", "type": "led"}]}]}))
    with pytest.raises(ConfigError, match="duplicato"):
        HmiProject.load(bad)
    bad.write_text(json.dumps({"pages": [{"id": "p", "widgets": [{"type": "led"}]}]}))
    with pytest.raises(ConfigError, match="id"):
        HmiProject.load(bad)


def test_validate_reports_unknown_tag_and_type(registry):
    project = HmiProject.from_dict({"pages": [{"id": "p", "widgets": [
        {"id": "a", "type": "led", "tag": "Ghost"}, {"id": "b", "type": "dial", "tag": "Tank_Level"}]}]})
    problems = project.validate(registry, WIDGET_TYPES)
    assert len(problems) == 2


# ---- widget -----------------------------------------------------------------
def test_led(bus, registry):
    led = make(bus, registry, "led", "Motor_Running", on_color="#00ff00", off_color="#ff0000")
    assert led.is_stale
    publish(bus, "Motor_Running", True)
    assert led.current_color.name() == "#00ff00"
    publish(bus, "Motor_Running", False)
    assert led.current_color.name() == "#ff0000"
    publish(bus, "Motor_Running", False, Quality.BAD)
    assert led.is_stale and led.current_color.name() != "#ff0000"


def test_button_modes(bus, registry):
    writes = bus._writer.writes
    momentary = make(bus, registry, "button", "Motor_Start")
    momentary.button.pressed.emit()
    momentary.button.released.emit()
    assert writes[-2:] == [("Motor_Start", True), ("Motor_Start", False)]

    toggle = make(bus, registry, "button", "Motor_Start", mode="toggle")
    publish(bus, "Motor_Start", True)
    toggle.button.click()
    assert writes[-1] == ("Motor_Start", False)

    pulse = make(bus, registry, "button", "Reset_Alarm", mode="pulse", pulse_ms=30)
    pulse.button.click()
    assert writes[-1] == ("Reset_Alarm", True)
    process_until(lambda: writes[-1] == ("Reset_Alarm", False))


def test_button_on_read_only_tag_is_disabled(bus, registry):
    button = make(bus, registry, "button", "Motor_Running", mode="toggle")
    assert not button.button.isEnabled()
    button.button.click()
    assert bus._writer.writes == []


def test_edit_mode_blocks_writes(bus, registry):
    button = make(bus, registry, "button", "Motor_Start", mode="set")
    button.set_edit_mode(True)
    button._on_click()
    assert bus._writer.writes == []


def test_numeric_display(bus, registry):
    display = make(bus, registry, "numeric_display", "Speed_Actual", decimals=2)
    publish(bus, "Speed_Actual", 1234.567)
    text = display.text()
    assert text.endswith("rpm")  # unità presa dalla colonna `unit` della tabella tag
    assert "1234" in text.replace(".", "").replace(",", "") and text.replace("rpm", "").strip()[-3] in ",."


def test_numeric_input_validation(bus, registry):
    writes = bus._writer.writes
    widget = make(bus, registry, "numeric_input", "Speed_Setpoint", min=0, max=3000)
    widget.editor.setText("abc")
    assert not widget.submit() and widget.error
    widget.editor.setText("3500")
    assert not widget.submit() and "range" in widget.error
    widget.editor.setText("1500,5")
    assert widget.submit() and widget.error == ""
    assert writes[-1] == ("Speed_Setpoint", 1500.5)

    recipe = make(bus, registry, "numeric_input", "Recipe_Number", min=1, max=20)
    recipe.editor.setText("2.5")
    assert not recipe.submit()  # Int: niente decimali
    recipe.editor.setText("12")
    assert recipe.submit() and writes[-1] == ("Recipe_Number", 12)


def test_numeric_input_read_only_tag(bus, registry):
    widget = make(bus, registry, "numeric_input", "Tank_Level")
    assert widget.editor.isReadOnly()
    widget.editor.setText("10")
    assert not widget.submit()


def test_bar_gauge(bus, registry):
    bar = make(bus, registry, "bar_gauge", "Tank_Level", min=0, max=200)
    publish(bus, "Tank_Level", 50.0)
    assert bar.fraction == pytest.approx(0.25)
    publish(bus, "Tank_Level", 999.0)
    assert bar.fraction == 1.0
    bar.grab()  # il paint non deve sollevare eccezioni


def test_unknown_type_and_tag_do_not_crash(bus, registry):
    widget = make(bus, registry, "dial", "Tank_Level")
    assert isinstance(widget, UnknownWidget)
    led = make(bus, registry, "led", "Ghost")
    assert led.tag is None and "Ghost" in led._badge.toolTip()
    led.grab()


def test_all_widgets_render(bus, registry):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    for spec in project.all_widgets():
        widget = create_widget(spec, bus, registry)
        widget.grab()


# ---- modalità modifica e finestra -------------------------------------------
def _mouse(kind, pos: QPoint, global_pos: QPoint):
    return QMouseEvent(kind, QPointF(pos), QPointF(global_pos), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)


def test_drag_in_edit_mode_snaps_and_marks_dirty(bus, registry, tmp_path):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    project.path = tmp_path / "p.json"
    window = MainWindow(bus, registry, project)
    window.set_edit_mode(True)
    widget = window.canvases[0].widgets[0]
    overlay = widget._overlay
    start = QPoint(5, 5)
    overlay.mousePressEvent(_mouse(QMouseEvent.Type.MouseButtonPress, start, QPoint(100, 100)))
    overlay.mouseMoveEvent(_mouse(QMouseEvent.Type.MouseMove, start, QPoint(133, 147)))
    overlay.mouseReleaseEvent(_mouse(QMouseEvent.Type.MouseButtonRelease, start, QPoint(133, 147)))
    assert (widget.spec.x, widget.spec.y) == (70, 90)  # 40+33 -> 70, 40+47 -> 90 con griglia 10
    assert window.dirty
    assert window.save_project() and not window.dirty
    saved = HmiProject.load(tmp_path / "p.json")
    assert (saved.pages[0].widgets[0].x, saved.pages[0].widgets[0].y) == (70, 90)


def test_bridge_end_to_end_with_mock(qapp, registry):
    bus = TagBus()
    source = MockTagSource(registry, update_interval_s=0.02, simulation={"Motor_Running": {"kind": "follow", "source": "Motor_Start"}})
    bridge = SourceBridge(source, bus)
    errors = []
    bus.write_failed.connect(lambda name, msg: errors.append((name, msg)))
    try:
        bridge.start(["Motor_Running", "Motor_Start"])
        process_until(lambda: bus.connected and bus.last_value("Motor_Running") is not None)
        bus.write("Motor_Start", True)
        process_until(lambda: bus.last_value("Motor_Running").value is True)
        bus.write("Tank_Level", 1)  # non scrivibile: l'errore torna alla GUI
        process_until(lambda: errors)
        assert errors[0][0] == "Tank_Level"
    finally:
        bridge.stop()


# ---- editor: palette e proprietà --------------------------------------------
from hmi.editor import WIDGET_MIME, PropertiesDialog, WidgetPalette  # noqa: E402


def _window(bus, registry, tmp_path, subscribed=None):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    project.path = tmp_path / "p.json"
    callback = (lambda p: subscribed.append(set(p.tag_names()))) if subscribed is not None else None
    window = MainWindow(bus, registry, project, on_project_loaded=callback)
    window.set_edit_mode(True)
    return window


def test_every_widget_type_has_editor_metadata():
    for type_name, cls in WIDGET_TYPES.items():
        assert cls.display_name, type_name
        keys = [d.key for d in cls.props_schema]
        assert len(keys) == len(set(keys)), type_name


def test_palette_lists_all_types_and_drags_type_name(bus, registry):
    palette = WidgetPalette(bus, registry, lambda _t: None)
    types = {palette.item(i).data(Qt.ItemDataRole.UserRole) for i in range(palette.count())}
    assert types == set(WIDGET_TYPES)
    mime = palette.mimeData([palette.item(0)])
    assert bytes(mime.data(WIDGET_MIME).data()).decode() == palette.item(0).data(Qt.ItemDataRole.UserRole)


def test_add_widget_from_palette_gets_unique_id_and_is_saved(bus, registry, tmp_path):
    window = _window(bus, registry, tmp_path)
    canvas = window.canvases[0]
    first = window.add_widget("led")
    second = canvas.add_widget("led", QPoint(500, 400))
    assert first.spec.id != second.spec.id
    assert first.spec.id not in {w.id for w in window.project.pages[1].widgets}
    assert (second.spec.x, second.spec.y) == (400, 380)  # centrato sul punto e agganciato alla griglia
    assert canvas.selected is second and second.edit_mode
    assert window.dirty and window.save_project()
    saved_ids = {w.id for w in HmiProject.load(tmp_path / "p.json").pages[0].widgets}
    assert {first.spec.id, second.spec.id} <= saved_ids


def test_add_widget_is_ignored_outside_edit_mode(bus, registry, tmp_path):
    window = _window(bus, registry, tmp_path)
    window.set_edit_mode(False)
    assert window.add_widget("led") is None


def test_properties_dialog_changes_tag_and_props(bus, registry, tmp_path):
    subscribed = []
    window = _window(bus, registry, tmp_path, subscribed)
    canvas = window.canvases[0]
    led = next(w for w in canvas.widgets if w.spec.id == "led_running")
    dialog = PropertiesDialog(led.spec, registry, canvas.taken_ids(), (960, 560))
    dialog.tag_combo.setCurrentText("Alarm_Active")
    dialog.label_edit.setText("Allarme 2")
    invert = next(f for f in dialog.fields if f.definition.key == "invert")
    invert.editor.setChecked(True)
    spec = dialog.build_spec()
    assert spec.tag == "Alarm_Active" and spec.label == "Allarme 2"
    assert spec.props == {"on_color": "#2ecc40", "off_color": "#e74c3c", "invert": True}

    new = canvas.replace_widget(led, spec)
    assert new in canvas.widgets and led not in canvas.widgets
    assert canvas.page.widgets[canvas.widgets.index(new)] is spec
    assert subscribed and "Alarm_Active" in subscribed[-1]
    publish(bus, "Alarm_Active", True)
    assert new.value.value is True and not new.is_on  # invert attivo


def test_properties_dialog_validation(bus, registry):
    spec = WidgetSpec(id="a", type="numeric_input", x=0, y=0, width=100, height=40, tag="Speed_Setpoint", props={"min": 0})
    dialog = PropertiesDialog(spec, registry, {"a", "b"}, (960, 560))
    dialog.id_edit.setText("b")
    with pytest.raises(ValueError, match="già"):
        dialog.build_spec()
    dialog.id_edit.setText("a")
    dialog.tag_combo.setCurrentText("Non_Esiste")
    with pytest.raises(ValueError, match="tabella tag"):
        dialog.build_spec()
    dialog.tag_combo.setCurrentText("Speed_Setpoint")
    fields = {f.definition.key: f for f in dialog.fields}
    fields["max"].editor.setText("2500,5")
    fields["min"].editor.setText("")  # vuoto = automatico: la chiave sparisce
    assert dialog.build_spec().props == {"max": 2500.5}
    fields["decimals"].editor.setText("x")
    with pytest.raises(ValueError, match="intero"):
        dialog.build_spec()


def test_properties_dialog_warns_on_incompatible_tag(bus, registry):
    spec = WidgetSpec(id="b", type="button", x=0, y=0, width=100, height=40, tag="Tank_Level")
    dialog = PropertiesDialog(spec, registry, set(), (960, 560))
    assert "⚠" in dialog.tag_info.text()
    dialog.tag_combo.setCurrentText("Motor_Start")
    assert "⚠" not in dialog.tag_info.text()


def test_duplicate_delete_and_keyboard_nudge(bus, registry, tmp_path):
    window = _window(bus, registry, tmp_path)
    canvas = window.canvases[0]
    original = canvas.widgets[0]
    canvas.select(original)
    window.duplicate_action.trigger()
    copy_ = canvas.selected
    assert copy_ is not original and copy_.spec.tag == original.spec.tag
    assert (copy_.spec.x, copy_.spec.y) == (original.spec.x + 20, original.spec.y + 20)
    from PySide6.QtGui import QKeyEvent
    canvas.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier))
    assert copy_.spec.x == original.spec.x + 30
    count = len(canvas.page.widgets)
    window.delete_action.trigger()
    assert len(canvas.page.widgets) == count - 1 and canvas.selected is None
    assert not window.delete_action.isEnabled()
