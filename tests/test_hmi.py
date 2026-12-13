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
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from hmi.bridge import SourceBridge  # noqa: E402
from hmi.main_window import MainWindow  # noqa: E402
from hmi.project import HmiProject, PageSpec, WidgetSpec  # noqa: E402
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
    assert [p.id for p in project.pages] == ["motore", "serbatoio", "trend"]
    assert project.validate(registry, WIDGET_TYPES) == []
    assert set(WIDGET_TYPES) <= {w.type for w in project.all_widgets()}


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


def test_numeric_input_font(bus, registry):
    widget = make(bus, registry, "numeric_input", "Speed_Setpoint", font_size=30, bold=True, color="#ff0000")
    css = widget.editor.styleSheet()
    assert "font-size:30px" in css and "font-weight:bold" in css and "#ff0000" in css
    widget.editor.setText("abc")
    widget.submit()  # lo stile di errore mantiene il carattere scelto
    assert "font-size:30px" in widget.editor.styleSheet()
    hidden = make(bus, registry, "numeric_input", "Speed_Setpoint", caption_size=0)
    assert not [label for label in hidden.findChildren(QLabel) if label.text() == hidden.caption]


def test_numeric_input_read_only_tag(bus, registry):
    widget = make(bus, registry, "numeric_input", "Tank_Level")
    assert widget.editor.isReadOnly()
    widget.editor.setText("10")
    assert not widget.submit()


def test_numeric_input_keypad(bus, registry, monkeypatch):
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication, QDialog

    from hmi.keypad import NumericKeypad

    writes = bus._writer.writes
    widget = make(bus, registry, "numeric_input", "Speed_Setpoint", min=0, max=3000, decimals=1)
    assert widget.keypad and widget.editor.isReadOnly() and widget.send_button.isHidden()
    pad = widget.make_keypad()
    assert pad.buttons[","].isEnabled() and not pad.buttons["±"].isEnabled()     # min 0: niente segno meno
    for key in "1", "2", ",", ",", "5", "⌫", "7":
        pad.press(key)
    assert pad.text == "12,7"
    pad.press("C")
    for key in "4", "0", "0", "0":
        pad.press(key)
    assert not pad.confirm() and "range" in pad.error_label.text()               # 4000 > 3000: resta aperto
    pad.press("⌫")
    assert pad.confirm()

    def fake_exec(self):
        for key in "0", "0", "2", "5", "0", ",", "5":
            self.press(key)
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(NumericKeypad, "exec", fake_exec)
    release = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(5, 5), QPointF(5, 5), Qt.MouseButton.LeftButton,
                          Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget.editor, release)                               # tocco sul valore
    assert writes[-1] == ("Speed_Setpoint", 250.5)
    monkeypatch.setattr(NumericKeypad, "exec", lambda self: QDialog.DialogCode.Rejected)
    count = len(writes)
    assert not widget.open_keypad() and len(writes) == count                      # Annulla: niente scritture

    typed = make(bus, registry, "numeric_input", "Speed_Setpoint", keypad=False)
    assert not typed.editor.isReadOnly() and not typed.send_button.isHidden()


def test_numeric_input_up_down(bus, registry):
    writes = bus._writer.writes
    widget = make(bus, registry, "numeric_input", "Speed_Setpoint", min=0, max=100, updown=True, step=2.5)
    assert widget.up_button is not None and widget.down_button is not None and widget.up_button.autoRepeat()
    assert widget.step_by(+1) and writes[-1] == ("Speed_Setpoint", 0.0)          # senza valore: si parte da 0
    bus.publish(TagValue("Speed_Setpoint", 99.0, Quality.GOOD))
    process_until(lambda: bus.last_value("Speed_Setpoint") is not None)
    widget.up_button.click()
    assert writes[-1] == ("Speed_Setpoint", 100.0)                               # limitato al massimo
    bus.publish(TagValue("Speed_Setpoint", 100.0, Quality.GOOD))
    process_until(lambda: bus.last_value("Speed_Setpoint").value == 100.0)
    count = len(writes)
    assert not widget.step_by(+1) and len(writes) == count                        # già al limite
    widget.down_button.click()
    assert writes[-1] == ("Speed_Setpoint", 97.5)
    recipe = make(bus, registry, "numeric_input", "Recipe_Number", min=1, max=20, updown=True)
    bus.publish(TagValue("Recipe_Number", 5, Quality.GOOD))
    process_until(lambda: bus.last_value("Recipe_Number") is not None)
    assert recipe.step_by(-1) and writes[-1] == ("Recipe_Number", 4)
    assert make(bus, registry, "numeric_input", "Speed_Setpoint").up_button is None


def test_numeric_input_text_has_no_group_separator(bus, registry):
    from PySide6.QtCore import QLocale

    from hmi.widgets.numeric_input import edit_text

    previous = QLocale()
    QLocale.setDefault(QLocale("it_IT"))
    try:
        assert edit_text(1500.0, 0) == "1500" and edit_text(1234.5, 1) == "1234,5"
        widget = make(bus, registry, "numeric_input", "Speed_Setpoint", min=0, max=3000, decimals=0)
        widget.on_value(TagValue("Speed_Setpoint", 1500.0, Quality.GOOD))
        assert widget.editor.text() == "1500" and widget.parse(widget.editor.text()) == 1500.0
    finally:
        QLocale.setDefault(previous)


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


# ---- testo, immagini, trend -----------------------------------------------------
import math  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

from hmi.editor import PageDialog, copy_into_project  # noqa: E402
from hmi.graphics import load_image, project_relative, target_rect  # noqa: E402
from hmi.history import DbSettings, HistoryError, MariaDBHistory, MemoryHistory  # noqa: E402
from hmi.widgets.base import format_number  # noqa: E402
from hmi.widgets.trend import _decimate, nice_step, normalize_series, step_decimals  # noqa: E402
from PySide6.QtCore import QRectF, QSizeF  # noqa: E402

SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20"><rect width="40" height="20" fill="#f00"/></svg>'


def at(t):
    return datetime.fromtimestamp(t, timezone.utc)


def test_text_widget_formats_tag_value(bus, registry):
    text = make(bus, registry, "text", "Tank_Level", text="Livello {value} {unit}", decimals=2)
    assert text.text() == "Livello — %"
    publish(bus, "Tank_Level", 42.125)
    assert text.text() == f"Livello {format_number(42.125, 2)} %"
    plain = make(bus, registry, "text", None, text="Titolo", bold=True, background="#000000", border_color="#ffffff")
    assert plain.text() == "Titolo" and plain.text_font().bold()
    plain.grab()


def test_passive_widgets_let_clicks_through_only_in_operation(bus, registry):
    text = make(bus, registry, "text", None, text="x")
    assert text.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    text.set_edit_mode(True)
    assert not text.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    text.set_edit_mode(False)
    assert text.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    button = make(bus, registry, "button", "Motor_Start")
    assert not button.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)


def test_image_widget_svg_and_missing_file(bus, registry, tmp_path):
    (tmp_path / "logo.svg").write_text(SVG)
    spec = WidgetSpec(id="img", type="image", x=0, y=0, width=80, height=40, props={"file": "logo.svg", "fit": "contain"})
    image = create_widget(spec, bus, registry, base_dir=tmp_path)
    assert image.asset().ok and image.config_problem() == ""
    assert image.grab().toImage().pixelColor(40, 20).red() > 200
    spec_missing = WidgetSpec(id="img2", type="image", x=0, y=0, width=80, height=40, props={"file": "manca.png"})
    missing = create_widget(spec_missing, bus, registry, base_dir=tmp_path)
    assert "non trovato" in missing.config_problem()
    assert missing._badge.isVisibleTo(missing)
    missing.grab()


def test_image_fit_geometry_and_relative_paths(tmp_path):
    rect = QRectF(0, 0, 100, 100)
    assert target_rect(QSizeF(200, 100), rect, "contain") == QRectF(0, 25, 100, 50)
    assert target_rect(QSizeF(200, 100), rect, "cover") == QRectF(-50, 0, 200, 100)
    assert target_rect(QSizeF(200, 100), rect, "stretch") == rect
    assert target_rect(QSizeF(20, 10), rect, "center") == QRectF(40, 45, 20, 10)
    (tmp_path / "images").mkdir()
    inside = tmp_path / "images" / "a.svg"
    inside.write_text(SVG)
    assert project_relative(inside, tmp_path) == "images/a.svg"
    assert load_image(inside).ok and load_image(inside) is load_image(inside)  # cache


def test_copy_into_project_never_overwrites(tmp_path):
    project, outside = tmp_path / "proj", tmp_path / "ext"
    project.mkdir(); outside.mkdir()
    first = outside / "pompa.svg"
    first.write_text(SVG)
    assert copy_into_project(first, project) == project / "images" / "pompa.svg"
    assert copy_into_project(first, project) == project / "images" / "pompa.svg"  # identico: riusato
    first.write_text(SVG.replace("#f00", "#0f0"))
    assert copy_into_project(first, project) == project / "images" / "pompa_1.svg"


def test_page_background_roundtrip_and_dialog(tmp_path, qapp):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    page = project.pages[0]
    dialog = PageDialog(page, project.canvas, tmp_path)
    dialog.title_edit.setText("Motore principale")
    dialog.color_edit.line.setText("#101010")
    dialog.image_edit.line.setText("images/sfondo.svg")
    dialog.fit_combo.setCurrentText("contain")
    assert dialog.apply() and not dialog.apply()
    saved = HmiProject.load(project.save(tmp_path / "p.json")).pages[0]
    assert (saved.title, saved.background, saved.background_image, saved.background_fit) == (
        "Motore principale", "#101010", "images/sfondo.svg", "contain")


def test_page_background_image_is_drawn(bus, registry, tmp_path):
    (tmp_path / "bg.svg").write_text(SVG)
    project = HmiProject.from_dict({"pages": [{"id": "p", "background_image": "bg.svg", "background_fit": "stretch", "widgets": []}]})
    project.path = tmp_path / "p.json"
    window = MainWindow(bus, registry, project)
    assert window.canvases[0].grab().toImage().pixelColor(10, 10).red() > 200


def test_trend_helpers():
    assert normalize_series(["A", {"tag": "B", "color": "#123456"}, {"tag": ""}]) == [
        {"tag": "A", "color": "#3fa7ff"}, {"tag": "B", "color": "#123456"}]
    assert nice_step(100, 5) == 20 and nice_step(1, 5) == 0.2 and nice_step(12, 5) == 2.5
    assert (step_decimals(20), step_decimals(2.5), step_decimals(0.25)) == (0, 1, 2)
    points = [(i / 100, float(i % 7)) for i in range(10_000)]
    reduced = _decimate(points, lambda t: t, 100)
    assert len(reduced) <= 400 and max(v for _, v in reduced) == 6 and min(v for _, v in reduced) == 0


def test_project_collects_trend_tags(registry):
    spec = WidgetSpec(id="t", type="trend", x=0, y=0, width=100, height=100, props={"series": [{"tag": "Tank_Level"}, "Ghost"]})
    project = HmiProject(name="x", pages=[PageSpec("p", "p", [spec])])
    assert {"Tank_Level", "Ghost"} <= project.tag_names()
    assert any("Ghost" in problem for problem in project.validate(registry, WIDGET_TYPES))


def _trend(bus, registry, span=600, **props):
    spec = WidgetSpec(id="tr", type="trend", x=0, y=0, width=500, height=250,
                      props={"series": [{"tag": "Tank_Level"}, {"tag": "Motor_Running"}], "span_s": span, **props})
    return create_widget(spec, bus, registry)


def test_trend_realtime_prefill_and_gaps(bus, registry):
    now = time.time()
    bus.publish(TagValue("Tank_Level", 10.0, Quality.GOOD, at(now - 30)))
    QApplication.processEvents()
    trend = _trend(bus, registry)
    assert trend.data["Tank_Level"] == [(pytest.approx(now - 30), 10.0)]  # dal buffer del bus
    bus.publish(TagValue("Tank_Level", 20.0, Quality.GOOD, at(now - 20)))
    bus.publish(TagValue("Tank_Level", None, Quality.BAD, at(now - 10)))
    bus.publish(TagValue("Motor_Running", True, Quality.GOOD, at(now - 5)))
    QApplication.processEvents()
    assert trend.value_at("Tank_Level", now - 15) == 20.0
    assert trend.value_at("Tank_Level", now - 5) is None  # qualità BAD: linea interrotta
    assert math.isnan(trend.data["Tank_Level"][-1][1])
    assert trend.value_at("Motor_Running", now) == 1.0 and trend.is_step("Motor_Running")
    assert trend.unit_of("Tank_Level") == "%"
    trend.plot.hover_x = 300
    trend.resize(500, 250)
    trend.grab()
    trend.detach()


def test_trend_loads_history_for_longer_spans(bus, registry):
    now = time.time()
    bus.history = MemoryHistory({"Tank_Level": [(now - 3000, 5.0), (now - 1000, 7.0), (now - 500, 8.0)]})
    bus.publish(TagValue("Tank_Level", 9.0, Quality.GOOD, at(now - 100)))
    QApplication.processEvents()
    trend = _trend(bus, registry, span=600)
    process_until(lambda: trend.history_status == "" and trend.data["Tank_Level"][0][1] == 7.0)
    assert [v for _, v in trend.data["Tank_Level"]] == [7.0, 8.0, 9.0]  # ultimo prima dell'intervallo + storico + tempo reale
    trend.set_span(3600)
    process_until(lambda: trend.data["Tank_Level"][0][1] == 5.0)
    assert [v for _, v in trend.data["Tank_Level"]] == [5.0, 7.0, 8.0, 9.0]
    queries = len(bus.history.queries)
    trend.set_span(300)  # intervallo già coperto: nessuna nuova query
    assert len(bus.history.queries) == queries
    trend.detach()


def test_trend_history_errors_are_shown_not_raised(bus, registry):
    bus.history = MariaDBHistory(DbSettings(host="127.0.0.1", port=1, connect_timeout_s=1))
    trend = _trend(bus, registry, span=600)
    process_until(lambda: trend.history_status == "storico non disponibile", timeout=10)
    assert "non disponibile" in trend.status_label.toolTip()
    with pytest.raises(HistoryError):
        bus.history.query("Tank_Level", at(time.time() - 60), at(time.time()))
    trend.detach()


def test_series_field_in_properties_dialog(bus, registry):
    spec = WidgetSpec(id="tr", type="trend", x=0, y=0, width=300, height=200, props={"series": []})
    dialog = PropertiesDialog(spec, registry, {"tr"}, (960, 560))
    assert not dialog.uses_tag
    series_field = next(f for f in dialog.fields if f.definition.key == "series")
    editor = series_field.editor
    editor.tag_combo.setCurrentText("Tank_Level")
    editor._add_current()
    editor.tag_combo.setCurrentText("Tank_Level")
    editor._add_current()  # doppione ignorato
    editor.tag_combo.setCurrentText("Temperature")
    editor._add_current()
    editor.list.setCurrentRow(1)
    editor._move(-1)
    result = dialog.build_spec()
    assert [s["tag"] for s in result.props["series"]] == ["Temperature", "Tank_Level"]
    assert result.tag is None and len({s["color"] for s in result.props["series"]}) == 2


def test_text_properties_dialog_multiline(bus, registry):
    spec = WidgetSpec(id="tx", type="text", x=0, y=0, width=100, height=40, props={"text": "a"})
    dialog = PropertiesDialog(spec, registry, {"tx"}, (960, 560))
    fields = {f.definition.key: f for f in dialog.fields}
    fields["text"].editor.setPlainText("riga 1\nriga 2")
    fields["font_family"].editor.setCurrentText("Monospace")
    fields["background"].editor.line.setText("#202020")
    assert dialog.build_spec().props == {"text": "riga 1\nriga 2", "font_family": "Monospace", "background": "#202020"}


# ---- pagine: dimensioni, nuova pagina, pulsante pagina ---------------------------
from hmi.widgets import PageButtonWidget  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402


def test_page_size_roundtrip_and_validation(tmp_path):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    trend = project.page("trend")
    assert project.page_size(trend) == (960, 620)
    assert project.page_size(project.page("motore")) == (project.canvas.width, project.canvas.height)
    saved = HmiProject.load(project.save(tmp_path / "p.json"))
    assert (saved.page("trend").width, saved.page("trend").height) == (None, 620)
    for bad in ({"id": "a", "width": 50}, {"id": "a", "height": "x"}):
        with pytest.raises(ConfigError):
            HmiProject.from_dict({"pages": [bad]})
    with pytest.raises(ConfigError, match="duplicato"):
        HmiProject.from_dict({"pages": [{"id": "a"}, {"id": "a"}]})
    assert project.new_page_id("Sala Pompe!") == "sala_pompe"
    assert project.new_page_id("Motore") == "motore_2"


def test_page_dialog_size_presets_and_outside_warning(tmp_path, qapp):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    page = project.page("motore")
    dialog = PageDialog(page, project.canvas, tmp_path)
    assert dialog.preset_combo.currentIndex() == 1  # dimensione del progetto
    dialog.width_spin.setValue(1920)
    dialog.height_spin.setValue(1080)
    assert dialog.preset_combo.currentText() == "1920 × 1080" and not dialog.widgets_outside()
    dialog.width_spin.setValue(500)
    assert {w.id for w in dialog.widgets_outside()} >= {"btn_reset", "bar_speed"}
    assert "escono" in dialog.size_info.text()
    dialog.preset_combo.setCurrentIndex(1)
    dialog._apply_preset(1)
    dialog.height_spin.setValue(700)
    assert dialog.apply() and (page.width, page.height) == (None, 700)


def test_canvas_takes_page_size_and_resizes(bus, registry, tmp_path, monkeypatch):
    window = _window(bus, registry, tmp_path)
    sizes = {c.page.id: (c.width(), c.height()) for c in window.canvases}
    assert sizes["trend"] == (960, 620) and sizes["motore"] == (960, 560)
    canvas = window.canvases[0]
    window.set_edit_mode(True)

    def fake_exec(dialog):
        dialog.width_spin.setValue(1280)
        dialog.height_spin.setValue(800)
        return PageDialog.DialogCode.Accepted

    monkeypatch.setattr(PageDialog, "exec", fake_exec)
    assert canvas.edit_page()
    assert (canvas.width(), canvas.height()) == (1280, 800) and window.dirty


def test_new_move_and_delete_page(bus, registry, tmp_path, monkeypatch):
    window = _window(bus, registry, tmp_path)
    window.set_edit_mode(False)
    assert window.new_page(ask=False) is None  # solo in modalità modifica
    window.set_edit_mode(True)
    assert window.edit_toolbar.isVisibleTo(window) and window.new_page_action.isEnabled()
    window.tabs.setCurrentIndex(0)
    canvas = window.new_page(ask=False, title="Sala pompe")
    assert [p.id for p in window.project.pages] == ["motore", "sala_pompe", "serbatoio", "trend"]
    assert window.current_canvas is canvas and canvas.edit_mode and window.tabs.tabText(1) == "Sala pompe"
    assert window.dirty
    # i pulsanti delle altre pagine conoscono la nuova pagina
    button = window.canvases[0].add_widget("page_button")
    assert "sala_pompe" in button.pages
    # spostamento: progetto, canvas e schede restano allineati
    window.move_page(1)
    assert [p.id for p in window.project.pages] == ["motore", "serbatoio", "sala_pompe", "trend"]
    assert [c.page.id for c in window.canvases] == [p.id for p in window.project.pages]
    assert window.tabs.tabText(2) == "Sala pompe" and window.current_canvas is canvas
    # eliminazione: i pulsanti che la puntavano mostrano il problema
    button.spec.props["page"] = "sala_pompe"
    button.set_pages(button.pages, "motore")
    assert window.delete_page(confirm=False)
    assert [p.id for p in window.project.pages] == ["motore", "serbatoio", "trend"]
    assert "inesistente" in button.config_problem() and not button.button.isEnabled()
    saved = HmiProject.load(window.project.save())
    assert [p.id for p in saved.pages] == ["motore", "serbatoio", "trend"]
    assert any("inesistente" in problem for problem in saved.validate(registry, WIDGET_TYPES))


def test_last_page_cannot_be_deleted(bus, registry, tmp_path, monkeypatch):
    project = HmiProject.from_dict({"pages": [{"id": "solo", "widgets": []}]})
    window = MainWindow(bus, registry, project)
    window.set_edit_mode(True)
    assert not window.delete_page_action.isEnabled()
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    assert not window.delete_page(confirm=False) and len(window.project.pages) == 1


def test_page_button_navigates_only_in_operation(bus, registry, tmp_path):
    window = _window(bus, registry, tmp_path)
    window.set_edit_mode(False)
    motore = window.canvases[0]
    nav = next(w for w in motore.widgets if isinstance(w, PageButtonWidget) and w.target == "trend")
    own = next(w for w in motore.widgets if isinstance(w, PageButtonWidget) and w.target == "motore")
    assert nav.button.text() == "Trend" and not nav.config_problem()
    assert "#2e86de" in own.button.styleSheet()  # pagina corrente evidenziata
    nav.button.click()
    assert window.current_canvas.page.id == "trend"
    window.tabs.setCurrentIndex(0)
    window.set_edit_mode(True)
    nav.button.click()
    assert window.current_canvas.page.id == "motore"
    # il titolo della pagina rinominata si aggiorna nei pulsanti
    window.canvases[2].page.title = "Grafici"
    window.canvases[2].page_changed.emit()
    assert nav.button.text() == "Grafici" and window.tabs.tabText(2) == "Grafici"


def test_page_button_properties_dialog_lists_pages(bus, registry, tmp_path):
    window = _window(bus, registry, tmp_path)
    canvas = window.canvases[0]
    window.set_edit_mode(True)
    button = canvas.add_widget("page_button")
    assert "nessuna pagina" in button.config_problem()
    dialog = PropertiesDialog(button.spec, registry, canvas.taken_ids(), (960, 560), pages=canvas.page_titles())
    combo = next(f.editor for f in dialog.fields if f.definition.key == "page")
    assert [combo.itemData(i) for i in range(combo.count())] == ["", "motore", "serbatoio", "trend"]
    combo.setCurrentIndex(combo.findData("serbatoio"))
    dialog.label_edit.setText("")
    dialog.accept()
    spec = dialog.result_spec
    assert spec.props["page"] == "serbatoio" and not dialog.uses_tag
    new = canvas.replace_widget(button, spec)
    assert new.button.text() == "Serbatoio" and not new.config_problem()


# ---- visibilità condizionata -------------------------------------------------
def _conditional(bus, registry, **fields):
    spec = WidgetSpec(id="cmd", type="button", x=10, y=10, width=120, height=40, tag="Motor_Start", **fields)
    return create_widget(spec, bus, registry)


def test_conditions_roundtrip_rename_and_refs(tmp_path):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    spec = project.pages[0].widgets[0]
    spec.hide_tag, spec.hide_when = "Alarm_Active", False
    spec.disable_tag = "Motor_Running"
    project.pages[0].scale = "stretch"
    project.canvas.scale = "none"
    loaded = HmiProject.load(project.save(tmp_path / "p.json"))
    again = loaded.pages[0].widgets[0]
    assert (again.hide_tag, again.hide_when, again.disable_tag, again.disable_when) == ("Alarm_Active", False, "Motor_Running", True)
    assert loaded.page_scale(loaded.pages[0]) == "stretch" and loaded.page_scale(loaded.pages[1]) == "none"
    assert {"Alarm_Active", "Motor_Running"} <= set(again.tag_refs())
    assert again.id in loaded.widgets_using("Alarm_Active")
    assert loaded.rename_tags({"Alarm_Active": "Allarme"}) >= 1 and again.hide_tag == "Allarme"
    # senza chiavi: nessuna condizione, adattamento "fit"
    plain = HmiProject.from_dict({"pages": [{"id": "a", "widgets": [{"id": "w", "type": "led"}]}]})
    assert plain.pages[0].widgets[0].condition_tags() == [] and plain.page_scale(plain.pages[0]) == "fit"
    assert "hide_tag" not in plain.pages[0].widgets[0].to_dict()


def test_hide_tag_hides_only_in_operation(bus, registry, qapp):
    from PySide6.QtWidgets import QWidget

    parent = QWidget()
    widget = _conditional(bus, registry, hide_tag="Alarm_Active")
    widget.setParent(parent)
    parent.show()
    assert widget.isVisible()                      # valore sconosciuto: resta visibile
    publish(bus, "Alarm_Active", True)
    assert not widget.isVisible() and widget.hidden_by_tag
    widget.set_edit_mode(True)
    assert widget.isVisible()                      # in modifica sempre visibile
    widget.set_edit_mode(False)
    assert not widget.isVisible()
    publish(bus, "Alarm_Active", False)
    assert widget.isVisible()
    publish(bus, "Alarm_Active", True, Quality.BAD)
    assert widget.isVisible()                      # qualità non buona: visibile


def test_disable_tag_blocks_clicks(bus, registry):
    writes = bus._writer.writes
    widget = _conditional(bus, registry, disable_tag="Motor_Running", disable_when=False)
    assert not widget.isEnabled()                  # valore sconosciuto: disattivato
    assert "attivazione" in widget._badge.toolTip()
    publish(bus, "Motor_Running", False)
    assert not widget.isEnabled() and widget._veil.isVisibleTo(widget)
    publish(bus, "Motor_Running", True)
    assert widget.isEnabled() and not widget._veil.isVisibleTo(widget)
    widget.button.pressed.emit()
    assert writes[-1] == ("Motor_Start", True)
    publish(bus, "Motor_Running", False)
    widget.set_edit_mode(True)
    assert widget.isEnabled() and not widget._veil.isVisibleTo(widget)
    widget.detach()
    publish(bus, "Motor_Running", True)
    assert widget._conditions["Motor_Running"].value is False   # non più iscritto


def test_condition_on_missing_tag_is_reported(bus, registry):
    widget = _conditional(bus, registry, disable_tag="Ghost")
    assert not widget.isEnabled() and "non presente" in widget._badge.toolTip()
    project = HmiProject.from_dict({"pages": [{"id": "a", "widgets": [
        {"id": "w", "type": "led", "tag": "Motor_Running", "hide_tag": "Ghost", "disable_tag": "Tank_Level"}]}]})
    problems = project.validate(registry, WIDGET_TYPES)
    assert any("Ghost" in p for p in problems) and not any("Tank_Level" in p for p in problems)


def test_properties_dialog_conditions(bus, registry, tmp_path):
    from hmi.editor import PropertiesDialog

    window = _window(bus, registry, tmp_path)
    canvas = window.canvases[0]
    led = canvas.widgets[0]
    dialog = PropertiesDialog(led.spec, registry, canvas.taken_ids(), (960, 560))
    assert not dialog.hide_when.isEnabled()
    dialog.hide_combo.setCurrentText("Alarm_Active")
    assert dialog.hide_when.isEnabled()
    dialog.hide_when.setCurrentIndex(1)
    dialog.disable_combo.setCurrentText("Motor_Running")
    spec = dialog.build_spec()
    assert (spec.hide_tag, spec.hide_when, spec.disable_tag, spec.disable_when) == ("Alarm_Active", False, "Motor_Running", True)
    dialog.disable_combo.setCurrentText("Ghost")
    with pytest.raises(ValueError, match="Ghost"):
        dialog.build_spec()


# ---- adattamento allo schermo ------------------------------------------------
def test_page_scales_to_window_in_operation(bus, registry, tmp_path):
    from hmi.main_window import PageHost

    window = _window(bus, registry, tmp_path)
    window.resize(700, 500)
    window.show()
    window.set_edit_mode(False)
    QApplication.processEvents()
    host = window.tabs.currentWidget()
    canvas = window.canvases[0]
    assert isinstance(host, PageHost) and host.scaled and host.currentWidget() is host.view
    sx, sy = host.scale_factors()
    area = host.view.viewport().size()
    assert sx == sy < 1 and abs(min(area.width() / canvas.width(), area.height() / canvas.height()) - sx) < 1e-6

    window.resize(1400, 1000)                      # finestra più grande: si ingrandisce
    QApplication.processEvents()
    assert host.scale_factors()[0] > 1

    canvas.page.scale = "stretch"
    host.update_mode()
    sx, sy = host.scale_factors()
    assert abs(sx - host.view.viewport().width() / canvas.width()) < 1e-6 and sx != sy

    canvas.page.scale = "none"
    host.update_mode()
    assert not host.scaled and host.scroll.widget() is canvas

    canvas.page.scale = None
    window.set_edit_mode(True)                     # in modifica: dimensione reale, scorrimento
    assert not host.scaled and host.scroll.widget() is canvas and host.scale_factors() == (1.0, 1.0)
    window.set_edit_mode(False)
    assert host.scaled and canvas.graphicsProxyWidget() is not None


def test_scaled_page_widgets_stay_clickable_and_dialogs_use_main_window(bus, registry, tmp_path):
    from PySide6.QtTest import QTest

    window = _window(bus, registry, tmp_path)
    window.resize(600, 420)
    window.show()
    window.set_edit_mode(False)
    QApplication.processEvents()
    host = window.tabs.currentWidget()
    canvas = window.canvases[0]
    button = next(w for w in canvas.widgets if w.type_name == "button" and w.can_write)
    assert button.dialog_parent() is window
    writes = bus._writer.writes
    count = len(writes)
    center = button.geometry().center()
    pos = host.view.mapFromScene(button.mapTo(canvas, button.button.geometry().center()).toPointF())
    QTest.mousePress(host.view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    QTest.mouseRelease(host.view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    QApplication.processEvents()
    assert len(writes) > count and writes[count][0] == button.spec.tag, center


def test_page_dialog_scale_and_project_default(tmp_path, qapp):
    from hmi.editor import PageDialog

    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    page = project.page("motore")
    dialog = PageDialog(page, project.canvas, tmp_path)
    assert dialog.scale_combo.currentData() is None
    dialog.scale_combo.setCurrentIndex(dialog.scale_combo.findData("stretch"))
    assert dialog.apply() and page.scale == "stretch"
    dialog = PageDialog(page, project.canvas, tmp_path)
    assert dialog.scale_combo.currentData() == "stretch"
    dialog.scale_combo.setCurrentIndex(dialog.scale_combo.findData("none"))
    dialog.scale_default.setChecked(True)
    assert dialog.apply() and project.canvas.scale == "none" and page.scale is None
    assert project.page_scale(project.page("trend")) == "none"


# ---- multistato ------------------------------------------------------------------
MS_STATES = [
    {"value": 0, "text": "Fermo", "background": "#5a6470"},
    {"value": 1, "text": "Marcia", "background": "#2ecc40", "blink": True},
    {"value": 2, "text": "Ricetta {value}", "image": "images/missing.svg"},
    {"text": "Sconosciuto {value}", "background": "#2b3036"},
]


def test_multistate_picks_state_by_value(bus, registry):
    widget = make(bus, registry, "multistate", "Recipe_Number", states=MS_STATES)
    assert widget.current_state() is None                       # in esercizio senza valore: trattino
    publish(bus, "Recipe_Number", 1)
    state = widget.current_state()
    assert state["text"] == "Marcia" and state["background"] == "#2ecc40"
    assert widget._blink.isActive()                              # stato lampeggiante
    publish(bus, "Recipe_Number", 2)
    assert widget.state_text(widget.current_state()) == "Ricetta 2" and not widget._blink.isActive()
    assert "missing.svg" in widget.config_problem()              # immagine dello stato non trovata
    publish(bus, "Recipe_Number", 7)                            # valore non programmato
    assert widget.state_text(widget.current_state()) == "Sconosciuto 7"
    publish(bus, "Recipe_Number", 0.0)                          # float intero e bool valgono come interi
    assert widget.current_state()["text"] == "Fermo"
    publish(bus, "Recipe_Number", True)
    assert widget.current_state()["text"] == "Marcia"
    publish(bus, "Recipe_Number", 1, Quality.BAD)               # qualità non buona: stato attenuato, niente lampeggio
    assert widget.current_state()["text"] == "Marcia" and not widget._blink.isActive()

    no_other = make(bus, registry, "multistate", "Recipe_Number", states=MS_STATES[:2])
    publish(bus, "Recipe_Number", 9)
    assert no_other.current_state() is None and "senza stato programmato" in no_other.config_problem()
    widget.grab()                                               # si disegna in tutti i casi senza errori
    no_other.grab()


def test_multistate_preview_in_edit_mode(bus, registry):
    widget = make(bus, registry, "multistate", "Recipe_Number", states=MS_STATES)
    widget.set_edit_mode(True)
    assert widget.current_state()["text"] == "Fermo"            # anteprima del primo stato
    unbound = make(bus, registry, "multistate", None, states=MS_STATES)
    assert unbound.current_state()["text"] == "Fermo"


def test_multistate_states_editor(bus, registry, tmp_path):
    from hmi.editor import PropertiesDialog

    spec = WidgetSpec(id="ms", type="multistate", x=0, y=0, width=180, height=50, tag="Recipe_Number",
                      props={"states": [dict(s) for s in MS_STATES], "font_size": 20})
    dialog = PropertiesDialog(spec, registry, {"ms"}, (960, 560), base_dir=tmp_path)
    editor = next(f.editor for f in dialog.fields if f.definition.key == "states")
    assert editor.list.count() == 4 and editor.list.currentRow() == 0

    editor.duplicate_state()                                     # copia di "Fermo" con valore 3, subito sotto
    assert editor.list.currentRow() == 1
    copy = editor.states()[1]
    assert (copy["value"], copy["text"], copy["background"]) == (3, "Fermo", "#5a6470")

    editor.text_edit.setText("Manutenzione")                     # le modifiche vanno sullo stato selezionato
    editor.background_edit.line.setText("#f1c40f")
    editor.blink_check.setChecked(True)
    assert editor.states()[1]["text"] == "Manutenzione" and editor.states()[1]["blink"]

    editor.copy_to_all(("background", "color", "border_color", "image", "image_fit", "blink"))
    assert all(s["background"] == "#f1c40f" and s["blink"] for s in editor.states())
    assert [s["text"] for s in editor.states()] == ["Fermo", "Manutenzione", "Marcia", "Ricetta {value}", "Sconosciuto {value}"]

    editor.add_state()                                           # nuovo stato prima di "altri valori"
    assert editor.states()[-2]["value"] == 4 and editor.states()[-1]["value"] is None

    editor.list.setCurrentRow(0)                                 # "altri valori" passa a un altro stato
    editor.other_check.setChecked(True)
    values = [s["value"] for s in editor.states()]
    assert values.count(None) == 1 and values[0] is None and values[-1] == 5

    built = dialog.build_spec()
    assert built.props["font_size"] == 20
    saved = built.props["states"]
    assert "value" not in saved[0] and saved[1] == {"value": 3, "text": "Manutenzione", "background": "#f1c40f", "blink": True}

    editor.list.setCurrentRow(1)
    editor.value_spin.setValue(1)                                # valore già usato da "Marcia"
    with pytest.raises(ValueError, match="valore 1"):
        dialog.build_spec()


# ---- gauge -----------------------------------------------------------------------
GAUGE_POINTERS = [
    {"tag": "Speed_Setpoint", "label": "Setpoint", "color": "#f5b041", "shape": "triangle"},
    {"value": 2500, "label": "Limite", "shape": "line"},
]


def test_gauge_scale_geometry_and_pointers(bus, registry):
    from hmi.widgets.gauge import parse_zones

    widget = make(bus, registry, "gauge", "Speed_Actual", min=0, max=3000, major_step=500, sweep=240, pointers=GAUGE_POINTERS)
    assert widget.steps() == (500, 100)                                  # divisioni: 1/5 delle tacche di misura
    assert widget.angle(0) == pytest.approx(210) and widget.angle(3000) == pytest.approx(-30)
    assert widget.angle(1500) == pytest.approx(90)                       # metà scala in alto
    assert widget.angle(9999) == widget.angle(3000)                      # fuori scala: fermo all'estremo
    widget.spec.props["rotation"] = 30
    assert widget.angle(1500) == pytest.approx(60)                       # rotazione oraria
    widget.spec.props.update(rotation=0, major_step=None)
    assert widget.steps()[0] == 500                                      # passo automatico

    assert [p["color"] for p in widget.pointers] == ["#f5b041", "#e74c3c"]  # colore assegnato se manca
    assert widget.pointer_value(widget.pointers[0]) is None
    publish(bus, "Speed_Setpoint", 1800.0)
    assert widget.pointer_value(widget.pointers[0]) == 1800.0
    assert widget.pointer_value(widget.pointers[1]) == 2500
    publish(bus, "Speed_Setpoint", 1800.0, Quality.BAD)
    assert widget.pointer_value(widget.pointers[0]) is None              # qualità non buona: nascosto

    assert parse_zones("0-60 #2ecc40; 60,5..80 yellow") == [(0, 60, "#2ecc40"), (60.5, 80, "yellow")]
    with pytest.raises(ValueError):
        parse_zones("0-60")
    widget.spec.props["zones"] = "0-60 nocolor"
    assert "colore" in widget.config_problem()

    for sweep in (270, 240, 180, 90, 360):                               # si disegna con ogni forma
        widget.spec.props["sweep"] = sweep
        publish(bus, "Speed_Actual", 2150.0)
        widget.grab()
    widget.detach()
    assert widget._on_pointer_value not in bus._listeners["Speed_Setpoint"]


def test_gauge_pointers_follow_tag_rename(registry):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    gauge = next(w for w in project.all_widgets() if w.type == "gauge")
    assert "Speed_Setpoint" in gauge.tag_refs()
    project.rename_tags({"Speed_Setpoint": "SP_Velocita"})
    assert gauge.props["pointers"][0]["tag"] == "SP_Velocita" and "SP_Velocita" in gauge.tag_refs()


def test_gauge_pointers_editor(bus, registry, tmp_path):
    from hmi.editor import PropertiesDialog

    spec = WidgetSpec(id="g", type="gauge", x=0, y=0, width=220, height=200, tag="Speed_Actual",
                      props={"max": 3000, "pointers": [dict(p) for p in GAUGE_POINTERS]})
    dialog = PropertiesDialog(spec, registry, {"g"}, (960, 560), base_dir=tmp_path)
    editor = next(f.editor for f in dialog.fields if f.definition.key == "pointers")
    assert editor.list.count() == 2 and editor.tag_combo.isEnabled() and not editor.value_edit.isEnabled()

    editor.list.setCurrentRow(1)                                         # valore fisso
    assert editor.value_edit.text() == "2500" and not editor.tag_combo.isEnabled()
    editor.duplicate_pointer()
    editor.value_edit.setText("2800,5")
    editor.label_edit.setText("Massimo")
    editor.shape_combo.setCurrentIndex(editor.shape_combo.findData("dot"))
    editor.add_pointer()                                                 # nuovo indicatore senza tag: rifiutato
    with pytest.raises(ValueError, match="scegli il tag"):
        dialog.build_spec()
    editor.tag_combo.setCurrentText("Ghost")
    with pytest.raises(ValueError, match="Ghost"):
        dialog.build_spec()
    editor.source_combo.setCurrentIndex(editor.source_combo.findData("value"))
    editor.value_edit.setText("abc")
    with pytest.raises(ValueError, match="abc"):
        dialog.build_spec()
    editor.remove_pointer()

    pointers = dialog.build_spec().props["pointers"]
    assert pointers[0] == GAUGE_POINTERS[0]
    assert pointers[1] == {"value": 2500, "label": "Limite", "color": "#e74c3c", "shape": "line"}
    assert pointers[2] == {"value": 2800.5, "label": "Massimo", "color": "#e74c3c", "shape": "dot"}


# ---- macro -------------------------------------------------------------------------
def _macro_engine(bus, registry, macros, pages=None):
    from hmi.macro_engine import MacroEngine
    from hmi.macros import MacroSpec

    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    project.macros = [MacroSpec.from_dict(m, "test") for m in macros]
    shown = []
    engine = MacroEngine(bus, registry, project, lambda page: shown.append(page) or project.page(page) is not None)
    messages = []
    engine.message.connect(lambda text, error: messages.append((text, error)))
    return engine, shown, messages


def test_macro_model_roundtrip_rename_and_problems(registry, tmp_path):
    from hmi.macros import compare, describe_condition, describe_step

    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    assert [m.id for m in project.macros] == ["avvio_motore", "livello_alto"]
    assert {"Alarm_Active", "Speed_Setpoint", "Motor_Start", "Tank_Level"} <= project.tag_names()
    assert project.macro_users("avvio_motore") == ["pulsante macro_avvio"]
    target = project.save(tmp_path / "m.json")
    assert HmiProject.load(target).to_dict() == project.to_dict()

    project.rename_tags({"Motor_Running": "Motore_In_Marcia", "Tank_Level": "Livello"})
    macro = project.macro("avvio_motore")
    assert "Motore_In_Marcia" in macro.tag_refs() and "Motor_Running" not in macro.tag_refs()
    assert project.macro("livello_alto").trigger["items"][0]["tag"] == "Livello"
    assert any("macro avvio_motore" in p and "Motore_In_Marcia" for p in project.validate(registry, WIDGET_TYPES))

    assert describe_condition({"match": "any", "items": [{"tag": "A", "op": ">=", "value": 5}, {"tag": "B", "op": "!=", "ref": "C"}]}) == "A ≥ 5 O B ≠ C"
    assert describe_step({"do": "add", "tag": "N", "value": -2}) == "N −= 2"
    assert compare(True, "=", "true") and compare(3, "<", 3.5) and compare("Auto", "=", "auto")
    assert not compare("abc", "<", 3) and compare(1.0, "!=", 2)

    bad = HmiProject.from_dict({"pages": [{"id": "p"}], "macros": [{"id": "m", "steps": [
        {"do": "set", "tag": "Motor_Running", "value": 1},
        {"do": "set", "tag": "Ghost", "value": 1},
        {"do": "page", "page": "nowhere"},
        {"do": "macro", "macro": "nessuna"},
        {"do": "if", "when": {}, "then": [{"do": "toggle"}]}]}]})
    problems = " | ".join(bad.validate(registry, WIDGET_TYPES))
    for text in ("non è scrivibile", "'Ghost'", "'nowhere'", "'nessuna'", "condizione vuota", "manca il tag"):
        assert text in problems
    with pytest.raises(ConfigError, match="duplicato"):
        HmiProject.from_dict({"pages": [{"id": "p"}], "macros": [{"id": "m"}, {"id": "m"}]})


def test_macro_runs_steps_in_sequence(bus, registry):
    engine, shown, messages = _macro_engine(bus, registry, [
        {"id": "seq", "name": "Sequenza", "steps": [
            {"do": "set", "tag": "Speed_Setpoint", "value": "1500"},
            {"do": "set", "tag": "Boiler_Setpoint", "ref": "Speed_Setpoint"},   # usa il valore appena scritto
            {"do": "toggle", "tag": "Reset_Alarm"},
            {"do": "toggle", "tag": "Reset_Alarm"},
            {"do": "add", "tag": "Recipe_Number", "value": 2},
            {"do": "pulse", "tag": "Motor_Start", "ms": 30},
            {"do": "wait_until", "when": {"items": [{"tag": "Motor_Running", "op": "=", "value": True}]}, "timeout_ms": 2000},
            {"do": "if", "when": {"items": [{"tag": "Tank_Level", "op": ">", "value": 50}]},
             "then": [{"do": "message", "text": "alto"}], "else": [{"do": "message", "text": "basso"}, {"do": "page", "page": "serbatoio"}]},
            {"do": "stop"},
            {"do": "message", "text": "mai"},
        ]},
    ])
    writes = bus._writer.writes
    publish(bus, "Reset_Alarm", False)
    publish(bus, "Recipe_Number", 3)
    publish(bus, "Tank_Level", 20.0)
    assert engine.run("seq", "test")
    assert engine.is_running("seq") and not engine.run("seq")               # già in corso: ignorata
    assert writes[:5] == [("Speed_Setpoint", 1500.0), ("Boiler_Setpoint", 1500.0), ("Reset_Alarm", True),
                          ("Reset_Alarm", False), ("Recipe_Number", 5)]
    assert writes[5] == ("Motor_Start", True)
    process_until(lambda: ("Motor_Start", False) in writes)                 # fine impulso
    assert engine.is_running("seq")                                          # attende Motor_Running
    publish(bus, "Motor_Running", True)
    process_until(lambda: not engine.is_running("seq"))
    assert messages == [("basso", False)] and shown == ["serbatoio"]


def test_macro_errors_stop_the_run(bus, registry):
    engine, _shown, messages = _macro_engine(bus, registry, [
        {"id": "ro", "name": "Sola lettura", "steps": [{"do": "set", "tag": "Motor_Running", "value": True}, {"do": "message", "text": "no"}]},
        {"id": "bad", "name": "Valore", "steps": [{"do": "set", "tag": "Recipe_Number", "value": "abc"}]},
        {"id": "late", "name": "Attesa", "steps": [{"do": "wait_until", "when": {"items": [{"tag": "Alarm_Active", "op": "=", "value": True}]}, "timeout_ms": 50}]},
        {"id": "loop", "name": "Ricorsiva", "steps": [{"do": "macro", "macro": "loop"}]},
        {"id": "unknown", "name": "Senza valore", "steps": [{"do": "toggle", "tag": "Motor_Start"}]},
        {"id": "pulse", "name": "Impulso", "steps": [{"do": "pulse", "tag": "Motor_Start", "ms": 5000}]},
    ])
    for macro_id, text in (("ro", "non è scrivibile"), ("bad", "abc"), ("loop", "richiama se stessa"), ("unknown", "valore valido")):
        engine.run(macro_id)
        process_until(lambda: not engine.is_running(macro_id))
        assert messages[-1][1] and text in messages[-1][0], messages[-1]
    assert ("no", False) not in messages
    engine.run("late")
    process_until(lambda: not engine.is_running("late"))
    assert "entro 50 ms" in messages[-1][0]

    writes = bus._writer.writes
    engine.run("pulse")
    assert writes[-1] == ("Motor_Start", True)
    engine.stop_all()                                                        # interrotta: il tag torna FALSE
    assert writes[-1] == ("Motor_Start", False) and not engine.runs


def test_macro_event_trigger_on_rising_edge(bus, registry):
    engine, shown, _messages = _macro_engine(bus, registry, [
        {"id": "alto", "name": "Alto", "trigger": {"items": [{"tag": "Tank_Level", "op": ">=", "value": 95}]},
         "steps": [{"do": "page", "page": "serbatoio"}]},
    ])
    engine.set_project(engine.project)
    publish(bus, "Tank_Level", 97.0)          # primo valore già oltre la soglia: non è un fronte
    assert shown == []
    publish(bus, "Tank_Level", 50.0)
    publish(bus, "Tank_Level", 96.0)          # da falsa a vera: parte
    process_until(lambda: not engine.runs)
    assert shown == ["serbatoio"]
    publish(bus, "Tank_Level", 98.0)          # resta vera: nessun nuovo avvio
    engine.active = False                     # in modifica gli eventi non partono
    publish(bus, "Tank_Level", 10.0)
    publish(bus, "Tank_Level", 99.0)
    assert shown == ["serbatoio"]


def test_page_macros_and_macro_button(bus, registry, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from hmi.macros import MacroSpec

    window = _window(bus, registry, tmp_path)
    project = window.project
    project.macros.append(MacroSpec.from_dict({"id": "apri", "name": "Apri", "steps": [{"do": "set", "tag": "Recipe_Number", "value": 1}]}, "t"))
    project.macros.append(MacroSpec.from_dict({"id": "chiudi", "name": "Chiudi", "steps": [{"do": "set", "tag": "Recipe_Number", "value": 0}]}, "t"))
    project.page("serbatoio").on_open, project.page("serbatoio").on_close = "apri", "chiudi"
    writes = bus._writer.writes
    window.show_page("serbatoio")                     # in modifica: nessuna macro
    window.show_page("motore")
    assert writes == []
    window.set_edit_mode(False)
    window.show_page("serbatoio")
    window.show_page("trend")
    assert writes == [("Recipe_Number", 1), ("Recipe_Number", 0)]

    window.show_page("motore")
    button = next(w for w in window.canvases[0].widgets if w.type_name == "macro_button")
    assert button.button.text() == "Avvio sequenza" and button.button.isEnabled() and not button.config_problem()
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.StandardButton.No)
    button.button.click()
    assert asked == ["Avviare il motore?"] and window.macro_engine.runs == {}
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    publish(bus, "Alarm_Active", False)
    publish(bus, "Motor_Running", False)
    button.button.click()
    assert window.macro_engine.is_running("avvio_motore") and button.running   # attende Motor_Running
    assert ("Speed_Setpoint", 1500.0) in writes and ("Motor_Start", True) in writes
    publish(bus, "Motor_Running", True)
    process_until(lambda: not window.macro_engine.runs)
    assert not button.running


def test_macro_editor_dialog(bus, registry, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QComboBox, QLineEdit, QMessageBox

    from hmi.macro_editor import MacroEditorDialog, parse_literal

    assert [parse_literal(t) for t in ("true", "12", "12,5", "-3", "testo", "")] == [True, 12, 12.5, -3, "testo", ""]
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    ran = []
    dialog = MacroEditorDialog(project, registry, run_macro=ran.append)
    assert dialog.macro_list.count() == 2 and dialog.tree.topLevelItemCount() == 5
    if_item = dialog.tree.topLevelItem(0)
    assert if_item.text(0).startswith("se Alarm_Active = TRUE O Motor_Running")
    assert [if_item.child(i).text(0) for i in range(2)] == ["allora", "altrimenti"] and if_item.child(0).childCount() == 2

    macro = dialog.new_macro()
    dialog.name_edit.setText("Lavaggio filtro")
    assert macro.name == "Lavaggio filtro" and macro.id == "macro_3"
    dialog.trigger_check.setChecked(True)                        # evento: una riga pronta da compilare
    dialog.trigger_edit.table.cellWidget(0, 0).setCurrentText("Tank_Level")
    dialog.trigger_edit.table.cellWidget(0, 1).setCurrentIndex(4)          # >
    dialog.trigger_edit.table.cellWidget(0, 3).setCurrentText("80")
    assert macro.trigger == {"match": "all", "items": [{"tag": "Tank_Level", "op": ">", "value": 80}]}

    dialog.add_step("set")
    editor = dialog.step_editor
    editor.findChildren(QComboBox)[0].setCurrentText("Speed_Setpoint")
    value_edit = next(w for w in editor.findChildren(QLineEdit) if w.placeholderText().startswith("es. true"))
    value_edit.setText("12,5")
    assert macro.steps == [{"do": "set", "tag": "Speed_Setpoint", "value": 12.5}]
    if_item = dialog.add_step("if")
    dialog.tree.setCurrentItem(if_item.child(1))                 # ramo "altrimenti": il passo va dentro
    dialog.add_step("wait")
    assert macro.steps[1]["else"] == [{"do": "wait", "ms": 1000}] and macro.steps[1]["then"] == []
    dialog.tree.setCurrentItem(if_item)
    dialog.duplicate_step()
    assert len(macro.steps) == 3 and macro.steps[2]["else"] == [{"do": "wait", "ms": 1000}]
    dialog.move_step(-1)
    dialog.delete_step()
    assert len(macro.steps) == 2

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    dialog.run_current()                                         # dopo la conferma esegue una copia
    assert ran[-1].id == "macro_3" and ran[-1] is not macro

    dialog.accept()                                              # "se" senza condizione: si chiede, Sì salva
    assert dialog.result_macros is not None and dialog.result_macros[-1].trigger["items"][0]["tag"] == "Tank_Level"
    assert len(project.macros) == 2                              # il progetto cambia solo dopo l'OK, nella finestra


def test_macro_editor_from_window_updates_project(bus, registry, tmp_path, monkeypatch):
    from hmi import macro_editor

    window = _window(bus, registry, tmp_path)

    class FakeDialog:
        def __init__(self, project, registry, parent, run_macro):
            from hmi.macros import MacroSpec
            self.result_macros = project.macros + [MacroSpec.from_dict(
                {"id": "nuova", "name": "Nuova", "steps": [{"do": "set", "tag": "Boiler_Setpoint", "value": 60}]}, "t")]

        def exec(self):
            from PySide6.QtWidgets import QDialog
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(macro_editor, "MacroEditorDialog", FakeDialog)
    assert window.open_macro_editor()
    assert window.dirty and window.project.macro("nuova") and "Boiler_Setpoint" in window.project.tag_names()


# ---- forme grafiche ----------------------------------------------------------------
def _shape(bus, registry, type_, anim=None, **props):
    spec = WidgetSpec(id=f"s_{type_}", type=type_, x=100, y=100, width=100, height=50, props={**props, "anim": anim or {}})
    return create_widget(spec, bus, registry)


def test_shape_animation_helpers():
    from hmi.widgets.shapes import POLYGON_PRESETS, color_level, fraction, normalize_points

    assert fraction(50, 0, 100) == 0.5 and fraction(150, 0, 100) == 1 and fraction(-5, 0, 100) == 0
    assert fraction(25, 100, 0) == 0.75 and fraction("x", 0, 1) is None and fraction(1, 5, 5) is None
    assert fraction(True, 0, 1) == 1
    levels = [{"value": 90, "fill": "red"}, {"value": 0, "fill": "grey"}, {"value": 50, "fill": "yellow"}]
    assert [color_level(levels, v)["fill"] for v in (-10, 0, 49.9, 50, 1000)] == ["grey", "grey", "grey", "yellow", "red"]
    assert color_level(levels, None) is None and color_level([], 3) is None
    assert normalize_points([[0, 0], [2, -1], "x", [0.5]]) == [[0, 0], [1, 0]]
    assert all(len(points) >= 3 and normalize_points(points) == points for points in POLYGON_PRESETS.values())


def test_shape_geometry_follows_tags(bus, registry):
    widget = _shape(bus, registry, "rect", {
        "x": {"tag": "Tank_Level", "min": 0, "max": 100, "offset": 200},
        "width": {"tag": "Speed_Actual", "min": 0, "max": 1000, "from": 0, "to": 200, "anchor": "center"},
    }, fill="#123456")
    assert widget.geometry().getRect() == (100, 100, 100, 50)        # senza valori: come disegnato
    publish(bus, "Tank_Level", 25.0)
    assert widget.geometry().getRect() == (150, 100, 100, 50)        # 25 % di 200 px
    publish(bus, "Speed_Actual", 250.0)                              # 50 % della larghezza, centrato
    assert widget.geometry().getRect() == (175, 100, 50, 50)
    widget.set_edit_mode(True)                                       # in modifica: geometria del progetto
    assert widget.geometry().getRect() == (100, 100, 100, 50)
    widget.set_edit_mode(False)
    assert widget.geometry().getRect() == (175, 100, 50, 50)
    publish(bus, "Tank_Level", 25.0, Quality.BAD)                    # qualità non buona: torna al disegno
    assert widget.geometry().x() == 125

    rotating = _shape(bus, registry, "polygon", {"rotation": {"tag": "Temperature", "min": 0, "max": 100, "from": 0, "to": 360}},
                      points=[[0, 0], [1, 0], [1, 1]])
    publish(bus, "Temperature", 25.0)                                # 90°: il riquadro diventa 50 x 100
    assert rotating.angle == 90 and rotating.geometry().getRect() == (125, 75, 50, 100)
    rotating.grab()
    widget.grab()


def test_shape_colors_fill_and_blink(bus, registry):
    widget = _shape(bus, registry, "ellipse", {
        "color": {"tag": "Tank_Level", "levels": [{"value": 0, "fill": "#00ff00"}, {"value": 90, "fill": "#ff0000", "line": "#ffffff", "blink": True}]},
        "fill": {"tag": "Tank_Level", "min": 0, "max": 100, "color": "#0000ff"},
    }, fill="#333333", line="#999999")
    fill, line, blink = widget.colors()
    assert fill.name() == line.name() == "#6c757d" and not blink     # colore animato senza valore: grigio
    publish(bus, "Tank_Level", 40.0)
    fill, line, blink = widget.colors()
    assert (fill.name(), line.name(), blink) == ("#00ff00", "#999999", False)
    publish(bus, "Tank_Level", 95.0)
    fill, line, blink = widget.colors()
    assert (fill.name(), line.name(), blink) == ("#ff0000", "#ffffff", True) and widget._blink.isActive()
    image = widget.grab().toImage()
    assert QColor_at(image, 50, 40) == "#0000ff"                      # riempito al 95 % dal basso
    widget.set_edit_mode(True)
    assert widget.colors()[0].name() == "#333333" and not widget._blink.isActive()

    line_widget = _shape(bus, registry, "line", None, line="#abcdef", arrow="both", points=[[0, 0.5], [1, 0.5]])
    assert line_widget.colors()[0] is None and line_widget.passive
    line_widget.grab()


def QColor_at(image, x, y):
    return image.pixelColor(x, y).name()


def test_shape_touch_runs_macro_or_opens_page(bus, registry, tmp_path):
    window = _window(bus, registry, tmp_path)
    canvas = window.canvases[1]
    pump = next(w for w in canvas.widgets if w.spec.id == "shape_pump")
    tank = next(w for w in canvas.widgets if w.spec.id == "shape_tank")
    assert not pump.passive and tank.passive                       # cliccabile solo con il tocco
    window.set_edit_mode(False)
    window.show_page("serbatoio")
    click(pump)
    assert window.current_canvas.page.id == "motore"

    pump.anim["touch"] = {"macro": "avvio_motore"}
    pump.touch_target = ("macro", "avvio_motore")
    started = []
    window.macro_engine.started.connect(lambda macro_id, source: started.append((macro_id, source)))
    click(pump)
    assert started == [("avvio_motore", "oggetto shape_pump")]
    window.macro_engine.stop_all()


def click(widget):
    center = QPointF(widget.width() / 2, widget.height() / 2)
    for kind in (QMouseEvent.Type.MouseButtonPress, QMouseEvent.Type.MouseButtonRelease):
        QApplication.sendEvent(widget, QMouseEvent(kind, center, widget.mapToGlobal(center), Qt.MouseButton.LeftButton,
                                                   Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))


def test_shape_animations_in_project(registry):
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    fan = next(w for w in project.all_widgets() if w.id == "shape_fan")
    assert "Speed_Actual" in fan.tag_refs() and "shape_fan" in project.widgets_using("Speed_Actual")
    project.rename_tags({"Speed_Actual": "Velocita"})
    assert fan.props["anim"]["rotation"]["tag"] == "Velocita"
    pump = next(w for w in project.all_widgets() if w.id == "shape_pump")
    pump.props["anim"]["touch"] = {"macro": "avvio_motore"}
    assert "oggetto shape_pump (tocco)" in project.macro_users("avvio_motore")
    pump.props["anim"]["touch"] = {"macro": "nessuna"}
    assert any("macro del tocco 'nessuna'" in p for p in project.validate(registry, WIDGET_TYPES))


def test_shape_editors(registry, tmp_path):
    from hmi.editor import PropertiesDialog
    from hmi.shape_editor import AnimationsEdit, PointsEdit

    points = PointsEdit([[0, 0], [1, 0], [1, 1]])
    points.canvas.insert_point([0.5, 0.0])                         # sul lato più vicino (il primo)
    assert points.value()[:3] == [[0, 0], [0.5, 0.0], [1, 0]]
    points._apply_preset(points.preset.findText("Rombo"))
    assert len(points.value()) == 4
    line = PointsEdit(None, closed=False)
    line.canvas.insert_point([1, 1])                               # vicino a un estremo: allunga la linea
    assert line.value() == [[0, 0.5], [1, 0.5], [1, 1]]

    anim = {"color": {"tag": "Motor_Running", "levels": [{"value": 0, "fill": "#ff0000"}, {"value": 1, "fill": "#00ff00", "blink": True}]},
            "rotation": {"tag": "Speed_Actual", "min": 0, "max": 3000, "from": 0, "to": 720, "cx": 0.5, "cy": 1},
            "touch": {"page": "trend"}}
    editor = AnimationsEdit(anim, registry, {"m": "Macro"}, {"motore": "Motore", "trend": "Trend"})
    assert editor.tabText(0) == "● Colore" and editor.tabText(2) == "Posizione orizzontale"
    assert editor.value() == anim
    tab = editor.tabs["x"]
    tab.enabled.setChecked(True)
    with pytest.raises(ValueError, match="scegli il tag"):
        editor.value()
    tab.tag.setCurrentText("Tank_Level")
    tab.fields["max"].setText("abc")
    with pytest.raises(ValueError, match="abc"):
        editor.value()
    tab.fields["max"].setText("100")
    tab.fields["offset"].setValue(-80)
    assert editor.value()["x"] == {"tag": "Tank_Level", "min": 0, "max": 100, "offset": -80}
    editor.tabs["color"].add_level()
    assert editor.value()["color"]["levels"][-1] == {"value": 2}

    spec = WidgetSpec(id="r", type="rect", x=0, y=0, width=100, height=60, props={"fill": "#5a6470"})
    dialog = PropertiesDialog(spec, registry, {"r"}, (960, 560), base_dir=tmp_path, pages={"motore": "Motore"})
    fill_tab = next(f.editor for f in dialog.fields if f.definition.key == "anim").tabs["fill"]
    fill_tab.enabled.setChecked(True)
    fill_tab.tag.setCurrentText("Tank_Level")
    built = dialog.build_spec()
    assert built.props["anim"] == {"fill": {"tag": "Tank_Level", "min": 0, "max": 100, "direction": "up", "color": "#3fa7ff"}}
    assert "anim" not in PropertiesDialog(spec, registry, {"r"}, (960, 560), base_dir=tmp_path).build_spec().props


# ---- finestra Info ------------------------------------------------------------
def test_about_dialog_and_info_menu(bus, registry, tmp_path, monkeypatch):
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QPushButton

    from hmi import about

    dialog = about.AboutDialog(tab="eula")
    assert [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())] == ["Informazioni", "Sistema", "Licenza", "EULA", "LGPL v3", "GPL v3"]
    assert dialog.tabs.currentIndex() == 3
    text = dialog.info_label.text()
    assert "Frederic Alfano" in text and "Evol Automation Italia" in text and "mailto:evolautomatio@libero.it" in text
    assert about.version() in text and about.version() != "sviluppo"
    assert "scada-lite: " in dialog.system_text and "python-can: " in dialog.system_text
    assert "EULA" in about.legal_text("eula") and "LICENZA D'USO COMMERCIALE" in about.legal_text("licenza")
    for name in ("eula", "licenza"):
        text_ = about.legal_text(name)
        assert "Frederic Alfano" in text_ and "evolautomatio@libero.it" in text_ and "in preparazione" not in text_
    assert "Tutti i diritti riservati" in text
    assert "mancante" in about.legal_text("inesistente")
    assert about.legal_text("lgpl-3.0").lstrip().startswith("GNU LESSER GENERAL PUBLIC LICENSE")
    assert about.legal_text("gpl-3.0").lstrip().startswith("GNU GENERAL PUBLIC LICENSE")
    assert about.AboutDialog(tab="gpl").tabs.currentIndex() == 5
    assert about.AboutDialog(tab="boh").tabs.currentIndex() == 0
    dialog.tabs.setCurrentIndex(1)
    dialog.tabs.currentWidget().findChild(QPushButton).click()
    assert QGuiApplication.clipboard().text() == dialog.system_text

    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    project.path = tmp_path / "p.json"
    window = MainWindow(bus, registry, project)
    menus = {a.text().replace("&", ""): a.menu() for a in window.menuBar().actions()}
    assert list(menus)[-1] == "Info"
    items = [a.text().replace("&", "") for a in menus["Info"].actions() if a.text()]
    assert items == ["Informazioni su scada-lite…", "Sistema…", "Attivazione licenza…", "Termini di licenza…", "EULA…", "Licenze GNU di terze parti (LGPL, GPL)…"]
    opened = []
    monkeypatch.setattr(about.AboutDialog, "exec", lambda self: opened.append(self.tabs.currentIndex()))
    from hmi.license_dialog import LicenseDialog

    monkeypatch.setattr(LicenseDialog, "exec", lambda self: opened.append("licenza"))
    for action in menus["Info"].actions():
        if action.text():
            action.trigger()
    assert opened == [0, 1, "licenza", 2, 3, 4]


def test_viewer_button_opens_log_and_history(bus, registry, tmp_path):
    from hmi.history import MemoryHistory
    from hmi.log_viewer import LogViewerDialog

    bus.history = MemoryHistory({"Tank_Level": []})
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    project.pages[0].widgets.append(WidgetSpec(id="vb", type="viewer_button", x=0, y=0, width=120, height=40,
                                               tag="Tank_Level", props={"view": "storico"}))
    window = MainWindow(bus, registry, project)
    button = next(w for w in window.canvases[0].widgets if w.spec.id == "vb")
    assert button.button.text() == "Storico" and not button.config_problem()
    button.set_edit_mode(True)
    button.button.click()                       # in modifica il pulsante non apre nulla
    assert getattr(window, "_log_viewer", None) is None
    button.set_edit_mode(False)
    button.button.click()
    dialog = window._log_viewer
    assert isinstance(dialog, LogViewerDialog) and dialog.isVisible()
    assert dialog.tabs.currentIndex() == 1 and dialog.history_tab.selected_tags() == ["Tank_Level"]
    assert window.open_log_viewer("log") is dialog and dialog.tabs.currentIndex() == 0
    assert not window.open_log_settings()      # senza configurazione e fuori dalla modalità modifica
    dialog.close()
