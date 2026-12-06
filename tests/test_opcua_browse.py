"""Navigazione dello spazio OPC UA: backend contro il PLC simulato e dialogo dell'editor dei tag."""

from __future__ import annotations

import asyncio
import shutil
import threading
import time

import pytest

from plc_daemon.browse import OBJECTS_FOLDER, OpcUaBrowser, suggest_tag_name
from plc_daemon.config import OpcUaConfig
from plc_daemon.simulator import SimulatedPlc
from scada_core.config import ConfigFile
from scada_core.connections import ConnectionSpec
from scada_core.models import DataType
from scada_core.registry import TagRegistry
from scada_core.tag_config import TagConfiguration

from .conftest import CONFIG_DIR


@pytest.fixture
def sim_plc(free_port):
    """PLC simulato in un thread con il proprio loop (i test Qt sono sincroni)."""
    registry = TagRegistry.from_file(CONFIG_DIR / "tags.csv")
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    plc = SimulatedPlc(registry, f"opc.tcp://127.0.0.1:{free_port}", animate=False)
    asyncio.run_coroutine_threadsafe(plc.start(), loop).result(10)
    plc.loop = loop
    yield plc
    asyncio.run_coroutine_threadsafe(plc.stop(), loop).result(10)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(2)


@pytest.fixture
def browser(sim_plc):
    b = OpcUaBrowser(OpcUaConfig.from_dict({"endpoint": sim_plc.endpoint, "timeout_s": 2}))
    b.connect().result(10)
    yield b
    b.close()


def child(browser, parent, name):
    return next(n for n in browser.children(parent).result(10) if n.display_name == name)


def test_browse_s7_like_tree(browser):
    plc = child(browser, OBJECTS_FOLDER, "PLC_Simulato")
    assert not plc.is_variable and not plc.usable
    db = child(browser, child(browser, plc.node_id, "DataBlocksGlobal").node_id, "DB_HMI")
    variables = {n.display_name: n for n in browser.children(db.node_id).result(10)}
    start, level, recipe = variables["Motor_Start"], variables["Tank_Level"], variables["Recipe_Number"]
    assert start.node_id == 'ns=3;s="DB_HMI"."Motor_Start"'
    assert (start.data_type, start.writable, start.usable, start.value) == (DataType.BOOL, True, True, False)
    assert (level.data_type, level.writable, level.type_name) == (DataType.FLOAT, False, "Float")
    assert recipe.data_type is DataType.INT16 and recipe.writable


def test_read_refreshes_value_and_reports_unknown_nodes(browser, sim_plc):
    asyncio.run_coroutine_threadsafe(sim_plc.set_value("Tank_Level", 42.5), sim_plc.loop).result(10)
    node = browser.read('ns=3;s="DB_HMI"."Tank_Level"').result(10)
    assert node.display_name == "Tank_Level" and node.usable and node.value == pytest.approx(42.5)
    missing = browser.read('ns=3;s="NonEsiste"').result(10)
    assert not missing.usable and "BadNodeIdUnknown" in missing.error


def test_connect_failure_and_closed(free_port):
    b = OpcUaBrowser(OpcUaConfig.from_dict({"endpoint": f"opc.tcp://127.0.0.1:{free_port}", "timeout_s": 0.5}))
    with pytest.raises(ConnectionError):
        b.connect().result(10)
    b.close()
    with pytest.raises(RuntimeError):
        b.children().result(1)


def test_suggest_tag_name():
    assert suggest_tag_name("Motor Start") == "Motor_Start"
    assert suggest_tag_name('"Velocità"') == "Velocità"
    assert suggest_tag_name("1st") == "T_1st"
    assert suggest_tag_name("…") == "Tag"


# ---- dialogo ------------------------------------------------------------------------------
pytest.importorskip("PySide6")


def wait(qapp, predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condizione non raggiunta entro il timeout")
        qapp.processEvents()
        time.sleep(0.01)


def open_path(qapp, dialog, *names):
    """Apre i nodi dell'albero nell'ordine dei nomi e attende che i figli siano caricati."""
    from hmi.opcua_browser import LOADED_ROLE

    item = dialog.tree.topLevelItem(0)
    for name in names:
        wait(qapp, lambda item=item: item.data(0, LOADED_ROLE) is True)
        item = next(item.child(i) for i in range(item.childCount()) if item.child(i).text(0) == name)
        item.setExpanded(True)
    wait(qapp, lambda: item.data(0, LOADED_ROLE) is True)
    return item


@pytest.fixture
def tag_dialog(qapp, tmp_path, sim_plc):
    from hmi.tag_manager import TagManagerDialog

    target = tmp_path / "cfg"
    shutil.copytree(CONFIG_DIR, target)
    dialog = TagManagerDialog(TagConfiguration(ConfigFile.load(target / "plant.yaml")))
    for spec in dialog.connections:   # il PLC simulato espone i tag di tutte le connessioni
        spec.settings = {**spec.settings, "endpoint": sim_plc.endpoint, "timeout_s": 2}
    yield dialog
    dialog._dirty = False
    dialog.close()


def make_browser_dialog(qapp, tag_dialog, actions):
    """Fabbrica che esegue `actions(dialog)` al posto dell'interazione dell'utente."""
    from hmi.opcua_browser import OpcUaBrowserDialog

    class Scripted(OpcUaBrowserDialog):
        def exec(self):  # noqa: A003
            wait(qapp, lambda: self.connected or "✖" in self.status.text())
            actions(self)
            return self.result()

    return Scripted


def test_dialog_adds_selected_variables_as_tags(qapp, tag_dialog):
    seen = {}

    def actions(dlg):
        db = open_path(qapp, dlg, "PLC_Simulato", "DataBlocksGlobal", "DB_Caldaia")
        items = {db.child(i).text(0): db.child(i) for i in range(db.childCount())}
        seen["tag_column"] = items["Temp"].text(4)
        assert items["Setpoint"].text(2) == "R/W" and items["Temp"].text(1) == "Float"
        # Boiler_Temp è già in tabella con lo stesso NodeId: non si riaggiunge
        items["Temp"].setSelected(True)
        assert not dlg.add_button.isEnabled()
        dlg.filter_edit.setText("burner")
        assert items["Temp"].isHidden() and not items["Burner_On"].isHidden()
        dlg.filter_edit.clear()
        items["Temp"].setSelected(False)
        hmi = open_path(qapp, dlg, "PLC_Simulato", "DataBlocksGlobal", "DB_HMI")
        assert hmi.childCount() == 10
        dlg.add_selected()   # niente selezionato: resta aperto
        assert dlg.result() == 0
        items["Burner_On"].setSelected(True)
        items["Setpoint"].setSelected(True)
        assert dlg.add_button.text() == "Aggiungi 2 tag"
        dlg.add_selected()

    tag_dialog.tags = [t for t in tag_dialog.tags if t.name not in ("Burner_On", "Boiler_Setpoint")]
    tag_dialog._fill_table()
    tag_dialog.conn_filter.setCurrentIndex(tag_dialog.conn_filter.findData("caldaia"))
    before = len(tag_dialog.tags)
    added = tag_dialog.browse_opcua(dialog_factory=make_browser_dialog(qapp, tag_dialog, actions))
    assert seen["tag_column"] == "Boiler_Temp"
    assert added == 2 and len(tag_dialog.tags) == before + 2
    new = {t.name: t for t in tag_dialog.tags[-2:]}
    assert set(new) == {"Burner_On", "Setpoint"}
    assert new["Setpoint"].node_id == 'ns=3;s="DB_Caldaia"."Setpoint"'
    assert new["Setpoint"].data_type is DataType.FLOAT and new["Setpoint"].writable
    assert not new["Burner_On"].writable and new["Burner_On"].connection == "caldaia"
    assert new["Setpoint"].description == "PLC_Simulato › DataBlocksGlobal › DB_Caldaia › Setpoint"
    assert tag_dialog._dirty and not any(tag_dialog.tag_errors.get(r) for r in range(before, before + 2))


def test_dialog_assigns_address_to_selected_tag(qapp, tag_dialog):
    def actions(dlg):
        assert dlg.assign_button.text() == "Usa per il tag «Batch_Count»"
        db = open_path(qapp, dlg, "PLC_Simulato", "DataBlocksGlobal", "DB_HMI")
        item = next(db.child(i) for i in range(db.childCount()) if db.child(i).text(0) == "Recipe_Number")
        item.setSelected(True)
        dlg.refresh_values()
        wait(qapp, lambda: dlg.pending == 0)
        dlg.assign_selected()

    row = next(i for i, t in enumerate(tag_dialog.tags) if t.name == "Batch_Count")
    tag_dialog.table.selectRow(row)
    assert tag_dialog.form.browse_button.isVisibleTo(tag_dialog.form)
    assert tag_dialog.browse_opcua(assign=True, dialog_factory=make_browser_dialog(qapp, tag_dialog, actions)) == 1
    tag = tag_dialog.tags[row]
    assert tag.name == "Batch_Count" and tag.node_id == 'ns=3;s="DB_HMI"."Recipe_Number"'
    assert tag.data_type is DataType.INT16 and tag.writable


def test_dialog_reports_connection_failure(qapp):
    from hmi.opcua_browser import OpcUaBrowserDialog

    config = ConfigFile.load(CONFIG_DIR / "plant.yaml")
    spec = ConnectionSpec("x", "opcua", "", {"endpoint": "opc.tcp://127.0.0.1:1", "timeout_s": 0.5})
    dialog = OpcUaBrowserDialog(config, spec)
    wait(qapp, lambda: "✖" in dialog.status.text())
    assert dialog.tree.topLevelItemCount() == 0 and not dialog.add_button.isEnabled()
    dialog.reject()
    bad = OpcUaBrowserDialog(config, ConnectionSpec("y", "opcua", "", {"endpoint": "http://x"}))
    assert "non valide" in bad.status.text()
    bad.reject()
