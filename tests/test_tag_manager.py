"""Editor di tag e connessioni, allarmi e ricarica dell'HMI."""

from __future__ import annotations

import shutil
import time

import pytest

from scada_core.config import ConfigFile
from scada_core.models import DataType, Quality, TagValue
from scada_core.registry import TagRegistry, read_tag_file
from scada_core.tag_config import TagConfiguration

from .conftest import CONFIG_DIR

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from hmi.main_window import MainWindow  # noqa: E402
from hmi.project import HmiProject  # noqa: E402
from hmi.runtime import HmiRuntime  # noqa: E402
from hmi.tag_bus import TagBus  # noqa: E402
from hmi.tag_manager import S7AddressDialog, TagManagerDialog  # noqa: E402


@pytest.fixture
def cfg_dir(tmp_path):
    target = tmp_path / "cfg"
    shutil.copytree(CONFIG_DIR, target)
    return target


@pytest.fixture
def tag_config(cfg_dir):
    return TagConfiguration(ConfigFile.load(cfg_dir / "plant.yaml"))


@pytest.fixture
def dialog(qapp, tag_config):
    dlg = TagManagerDialog(tag_config, used_by=lambda name: ["btn_start"] if name == "Motor_Start" else [])
    yield dlg
    dlg._dirty = False
    dlg.close()


def row_of(dialog, name):
    return next(i for i, t in enumerate(dialog.tags) if t.name == name)


def select(dialog, name):
    dialog.table.clearSelection()
    dialog.table.selectRow(row_of(dialog, name))


def test_dialog_lists_tags_without_errors(dialog):
    assert dialog.table.rowCount() == 15 and dialog.tag_errors == {}
    assert dialog.table.item(row_of(dialog, "Tank_Level"), 7).text() == "< 15 · > 85"
    assert dialog.table.item(row_of(dialog, "Tank_Level"), 6).text() == "ogni 5 s"
    dialog.conn_filter.setCurrentIndex(dialog.conn_filter.findData("caldaia"))
    visible = [dialog.tags[r].name for r in range(dialog.table.rowCount()) if not dialog.table.isRowHidden(r)]
    assert visible == ["Boiler_Temp", "Boiler_Setpoint", "Boiler_Pressure", "Burner_On", "Boiler_Fault"]
    dialog.conn_filter.setCurrentIndex(0)
    dialog.search.setText("serbatoio")
    assert [dialog.tags[r].name for r in range(dialog.table.rowCount()) if not dialog.table.isRowHidden(r)] == ["Tank_Level"]


def test_form_shows_fields_by_type(dialog):
    select(dialog, "Tank_Level")
    form = dialog.form
    assert form.name_edit.text() == "Tank_Level" and form.data_type() is DataType.FLOAT
    assert form.low_check.isChecked() and form.low_spin.value() == 15 and form.high_spin.value() == 85
    assert not form.alarm_form.isRowVisible(form.alarm_bool) and form.alarm_form.isRowVisible(1)
    assert form.log_form.isRowVisible(form.log_interval) and form.poll_spin.value() == 250
    select(dialog, "Alarm_Active")
    assert form.alarm_form.isRowVisible(form.alarm_bool) and not form.alarm_form.isRowVisible(1)
    assert form.alarm_bool.currentData() is True


def test_edit_new_tag_and_save(dialog, tag_config):
    dialog.new_tag()
    form = dialog.form
    form.name_edit.setText("Valve_Open")
    form.name_edit.textEdited.emit("Valve_Open")
    form.address_edit.setText('ns=3;s="DB_HMI"."Valve_Open"')
    form.address_edit.textEdited.emit("")
    form.writable_check.setChecked(True)
    form.alarm_bool.setCurrentIndex(form.alarm_bool.findData(False))
    form.log_combo.setCurrentIndex(form.log_combo.findData("on_change"))
    form.poll_spin.setValue(200)
    assert dialog.tags[-1].name == "Valve_Open" and dialog.tag_errors == {}
    # soglie sul tag numerico
    select(dialog, "Temperature")
    form.low_check.setChecked(True)
    form.low_spin.setValue(20)
    form.alarm_text.setText("Temperatura olio fuori limiti")
    form.alarm_text.textEdited.emit("")
    assert dialog.save(confirm=False)
    saved = tag_config.registry()
    valve = saved.get("Valve_Open")
    assert valve.writable and valve.alarm.on is False and valve.log.mode == "on_change" and valve.poll_ms == 200
    assert valve.connection == "plc1"
    temperature = saved.get("Temperature")
    assert (temperature.alarm.low, temperature.alarm.high, temperature.alarm.text) == (20, 60, "Temperatura olio fuori limiti")


def test_invalid_tags_block_save(dialog, tag_config):
    select(dialog, "Speed_Actual")
    dialog.form.address_edit.setText("ns=x;q=?")
    dialog.form.address_edit.textEdited.emit("")
    assert row_of(dialog, "Speed_Actual") in dialog.tag_errors
    assert "NodeId non valido" in dialog.form.problems.text()
    before = tag_config.tags_path.read_text()
    assert not dialog.save(confirm=False)
    assert tag_config.tags_path.read_text() == before and dialog.only_errors.isChecked()


def test_rename_and_delete_are_reported(dialog):
    select(dialog, "Speed_Setpoint")
    dialog.form.name_edit.setText("Speed_SP")
    dialog.form.name_edit.textEdited.emit("")
    select(dialog, "Recipe_Number")
    assert dialog.delete_tags(confirm=False) == 1
    assert dialog.save(confirm=False)
    assert dialog.renames == {"Speed_Setpoint": "Speed_SP"}
    names = [t.name for t in dialog.tag_config.registry()]
    assert "Speed_SP" in names and "Recipe_Number" not in names and "Speed_Setpoint" not in names


def test_duplicate_gets_unique_name(dialog):
    select(dialog, "Tank_Level")
    dialog.duplicate_tags()
    assert dialog.selected_rows() == [len(dialog.tags) - 1]  # selezionata la copia
    select(dialog, "Tank_Level")
    dialog.duplicate_tags()
    assert [t.name for t in dialog.tags[-2:]] == ["Tank_Level_copia", "Tank_Level_copia_1"]
    assert dialog.tag_errors == {}


def test_import_merge_replace_and_export(dialog, tmp_path):
    exported = dialog.export_tags(str(tmp_path / "export.xlsx"))
    assert [t.name for t in read_tag_file(exported)] == [t.name for t in dialog.tags]
    source = tmp_path / "nuovi.csv"
    source.write_text(
        "name;connection;address;data_type;description;alarm_high\n"
        'Tank_Level;plc1;"ns=3;s=""DB_HMI"".""Tank_Level""";Real;Livello (importato);95\n'
        'Pump_Run;linea2;"ns=3;s=""DB_L2"".""Pump""";Bool;Pompa linea 2;\n',
        encoding="utf-8",
    )
    added, updated = dialog.import_tags(str(source), "merge")
    assert (added, updated) == (1, 1) and len(dialog.tags) == 16
    assert dialog.tags[row_of(dialog, "Tank_Level")].alarm.high == 95
    assert "linea2" in [c.name for c in dialog.connections]  # connessione creata
    added, _ = dialog.import_tags(str(source), "replace")
    assert added == 2 and [t.name for t in dialog.tags] == ["Tank_Level", "Pump_Run"]
    assert dialog.origins == ["Tank_Level", None]


def test_connection_rename_follows_tags_and_delete_is_blocked(dialog, monkeypatch):
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    dialog.tabs.setCurrentIndex(1)
    dialog.conn_list.setCurrentRow(1)
    form = dialog.conn_form
    form.name_edit.setText("centrale")
    form.name_edit.textEdited.emit("")
    assert dialog.connections[1].name == "centrale"
    assert all(t.connection == "centrale" for t in dialog.tags if t.name.startswith(("Boiler", "Burner")))
    assert not dialog.delete_connection()  # usata da 5 tag
    spec = dialog.new_connection()
    assert spec.name == "plc3" and dialog.conn_list.currentRow() == 2
    endpoint = form._fields["endpoint"]
    endpoint.setText("opc.tcp://10.0.0.5:4840")
    endpoint.textEdited.emit("")
    assert dialog.connections[2].settings["endpoint"] == "opc.tcp://10.0.0.5:4840"
    assert dialog.delete_connection() and len(dialog.connections) == 2


def test_connection_probe_reports_failure(dialog, free_port):
    dialog.tabs.setCurrentIndex(1)
    dialog.conn_list.setCurrentRow(1)
    endpoint = dialog.conn_form._fields["endpoint"]
    endpoint.setText(f"opc.tcp://127.0.0.1:{free_port}")
    endpoint.textEdited.emit("")
    timeout = dialog.conn_form._fields["timeout_s"]
    timeout.setText("1")
    timeout.textEdited.emit("")
    dialog.conn_form.probe()
    deadline = time.monotonic() + 10
    while dialog.conn_form.probe_result.text().startswith("Connessione in corso") and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.02)
    assert dialog.conn_form.probe_result.text().startswith("✖")


def test_s7_address_composer(qapp):
    dialog = S7AddressDialog('ns=3;s="DB_Linea"."Motore"."Velocita"')
    assert (dialog.db_edit.text(), dialog.var_edit.text()) == ("DB_Linea", "Motore.Velocita")
    dialog.db_edit.setText("DB_HMI")
    dialog.var_edit.setText("Pompa.Avvio")
    assert dialog.address() == 'ns=3;s="DB_HMI"."Pompa"."Avvio"'


# ---- integrazione con la finestra -------------------------------------------------------------
def test_window_applies_renames_and_reloads(qapp, cfg_dir):
    bus = TagBus()
    config = ConfigFile.load(cfg_dir / "plant.yaml")
    runtime = HmiRuntime(config, bus, "mock")
    project = HmiProject.load(cfg_dir / "hmi_project.json")
    runtime.start(project.tag_names())
    try:
        window = MainWindow(bus, runtime.registry, project, on_project_loaded=lambda p: runtime.subscribe(p.tag_names()),
                            tag_config=runtime.tag_config, on_tags_saved=runtime.reload)
        window.set_edit_mode(True)
        assert window.tags_action.isEnabled()
        tags, connections = runtime.tag_config.load()
        tags = [t if t.name != "Speed_Setpoint" else t.__class__(**{**t.__dict__, "name": "Speed_SP"}) for t in tags]
        runtime.tag_config.save(tags, connections)
        window.tabs.setCurrentIndex(1)
        window.apply_tag_changes({"Speed_Setpoint": "Speed_SP"})
        assert "Speed_SP" in window.registry and window.dirty and window.edit_mode and window.tabs.currentIndex() == 1
        assert {w.tag for w in project.all_widgets() if w.tag and w.tag.startswith("Speed_S")} == {"Speed_SP"}
        trend = next(w for w in project.all_widgets() if w.id == "trend_speed")
        assert {s["tag"] if isinstance(s, dict) else s for s in trend.props["series"]} >= {"Speed_SP"}
        widget = next(w for c in window.canvases for w in c.widgets if w.spec.id == "in_setpoint")
        assert widget.tag is not None and widget.tag.name == "Speed_SP"
        deadline = time.monotonic() + 5
        while bus.last_value("Speed_SP") is None and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.02)
        assert bus.last_value("Speed_SP") is not None  # nuova sorgente attiva e sottoscritta
    finally:
        runtime.stop()


def test_alarms_in_window(qapp, registry):
    bus = TagBus()
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    window = MainWindow(bus, registry, project)
    assert window._alarm_button.text() == "nessun allarme" and not window.alarm_dock.isVisibleTo(window)
    bus._deliver(TagValue("Tank_Level", 95.0))
    bus._deliver(TagValue("Boiler_Fault", True))
    assert window.alarms.active_count == 2 and window.alarm_dock.isVisibleTo(window)
    assert "2 allarmi attivi · 2 da riconoscere" in window._alarm_button.text()
    panel = window.alarm_panel
    assert panel.table.rowCount() == 2 and panel.history_table.rowCount() == 2
    panel.table.selectRow(0)
    panel.acknowledge_selected()
    assert window.alarms.unacked_count == 1
    bus._deliver(TagValue("Boiler_Fault", False))
    bus._deliver(TagValue("Tank_Level", 50.0, Quality.BAD))  # qualità BAD: nessun cambio
    panel.ack_all_button.click()
    assert [a.key for a in window.alarms.visible()] == ["Tank_Level:high"]
    assert "1 allarmi attivi" in window._alarm_button.text()


def test_connection_status_per_plc(qapp, registry):
    bus = TagBus()
    window = MainWindow(bus, registry, HmiProject.load(CONFIG_DIR / "hmi_project.json"), source_label="PLC")
    bus.reset_connections(["plc1", "caldaia"])
    bus._set_status("plc1", True)
    text = window._connection_label.text()
    assert "plc1" in text and "caldaia" in text and "#2ecc40" in text and "#e74c3c" in text


def test_tag_manager_needs_edit_mode_and_config(qapp, registry, tag_config):
    window = MainWindow(TagBus(), registry, HmiProject.load(CONFIG_DIR / "hmi_project.json"))
    window.set_edit_mode(True)
    assert not window.tags_action.isEnabled() and not window.open_tag_manager()
    window = MainWindow(TagBus(), registry, HmiProject.load(CONFIG_DIR / "hmi_project.json"), tag_config=tag_config)
    assert not window.tags_action.isEnabled()
    window.set_edit_mode(True)
    assert window.tags_action.isEnabled()


def test_remote_manager_menu_needs_edit_mode(qapp, registry, tag_config, monkeypatch):
    window = MainWindow(TagBus(), registry, HmiProject.load(CONFIG_DIR / "hmi_project.json"), tag_config=tag_config)
    assert not window.remote_action.isEnabled() and not window.open_remote_manager()
    window.set_edit_mode(True)
    assert window.remote_action.isEnabled()
    pytest.importorskip("web_remote.gui")
    from web_remote import gui

    opened = []
    monkeypatch.setattr(gui.RemoteManagerDialog, "exec", lambda self: opened.append(self.remote.port) or 0)
    assert window.open_remote_manager() and opened == [8443]


def test_registry_subset_and_by_connection(registry):
    groups = registry.by_connection("plc1")
    assert [t.name for t in groups["caldaia"]][:2] == ["Boiler_Temp", "Boiler_Setpoint"]
    assert isinstance(registry.subset(["Tank_Level"]), TagRegistry)
