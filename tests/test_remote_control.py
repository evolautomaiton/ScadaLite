"""Gestione remota: plant.yaml, avvio/arresto del servizio da un altro processo, finestra."""

from __future__ import annotations

import json
import shutil
import socket

import pytest

from scada_core.config import ConfigFile
from web_remote import control
from web_remote.config import RemoteConfig
from web_remote.security import AuditLog, UserStore

from .conftest import CONFIG_DIR

PASSWORD = "una-password-lunga-42"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_set_enabled_changes_only_that_line(tmp_path):
    path = tmp_path / "plant.yaml"
    path.write_text("# impianto\nhmi:\n  project: p.json\n\nremote:\n  enabled: false   # commento\n  port: 8443\n\nmock: {}\n")
    control.set_enabled(path, True)
    text = path.read_text()
    assert "  enabled: true   # commento\n  port: 8443\n\nmock: {}" in text and text.startswith("# impianto\nhmi:")
    assert ConfigFile.load(path).section("remote")["enabled"] is True
    path.write_text("remote:\n  port: 9000\nmock: {}\n")                 # chiave mancante
    control.set_enabled(path, True)
    assert ConfigFile.load(path).section("remote") == {"enabled": True, "port": 9000}
    path.write_text("hmi:\n  project: p.json\n")                         # sezione mancante
    control.set_enabled(path, False)
    assert ConfigFile.load(path).section("remote") == {"enabled": False}


def test_audit_tail_newest_first(tmp_path):
    audit = AuditLog(tmp_path / "a.log")
    for i in range(5):
        audit.write("login", user=f"u{i}")
    (tmp_path / "a.log").open("a").write("riga rovinata\n")
    remote = RemoteConfig(audit_file=tmp_path / "a.log")
    assert [e["user"] for e in control.audit_tail(remote, 3)] == ["u4", "u3"]   # la riga rovinata conta ma è scartata
    assert control.audit_tail(RemoteConfig(audit_file=tmp_path / "manca.log")) == []


@pytest.fixture
def plant(tmp_path):
    pytest.importorskip("aiohttp")
    pytest.importorskip("PySide6")
    root = tmp_path / "impianto"
    shutil.copytree(CONFIG_DIR, root / "config")
    port = free_port()
    with (root / "config" / "plant.yaml").open("a") as handle:
        handle.write(f"\nremote:\n  enabled: true\n  host: 127.0.0.1\n  port: {port}\n  allow: [127.0.0.0/8]\n")
    config = ConfigFile.load(root / "config" / "plant.yaml")
    remote = RemoteConfig.from_config(config)
    UserStore(remote.users_file).add("mario", PASSWORD, "operatore")
    return config, remote


def test_start_and_stop_the_service_from_another_process(plant):
    config, remote = plant
    assert control.status(config, remote).text == "fermo"
    ok, message = control.start(config, remote, "mock")
    try:
        assert ok, message
        state = control.status(config, remote)
        assert state.running and state.port == remote.port and state.pid
        assert json.loads(control.pid_file(config).read_text())["port"] == remote.port
        assert control.start(config, remote, "mock") == (True, f"il servizio è già {state.text}")
    finally:
        ok, message = control.stop(config, remote)
    assert ok and message == "servizio fermato"          # uscita pulita con il file di arresto
    assert not control.pid_file(config).exists() and not control.port_open(remote.port)
    events = [json.loads(line)["event"] for line in remote.audit_file.read_text().splitlines()]
    assert events[-2:] == ["service_start", "service_stop"]
    assert control.stop(config, remote) == (True, "il servizio era già fermo")


def test_start_reports_why_the_service_did_not_start(plant):
    config, remote = plant
    control.set_enabled(config.path, False)
    ok, message = control.start(config, remote, "mock")
    assert not ok and "remote.enabled" in message


def test_manager_dialog_users_and_switch(qapp, plant, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from web_remote import gui

    config, remote = plant
    dialog = gui.RemoteManagerDialog(config)
    assert dialog.users_table.rowCount() == 1 and dialog.start_button.isEnabled() and not dialog.stop_button.isEnabled()
    assert dialog.urls.item(0).text() == f"https://127.0.0.1:{remote.port}"
    # nuovo utente: il pulsante si abilita solo con nome libero e password valida
    add = gui.AddUserDialog(dialog.store)
    ok = add.buttons.button(add.buttons.StandardButton.Ok)
    add.name.setText("mario")
    add.passwords.first.setText(PASSWORD)
    add.passwords.second.setText(PASSWORD)
    assert not ok.isEnabled()                              # nome già usato
    add.name.setText("vera")
    add.passwords.second.setText("diversa")
    assert not ok.isEnabled() and "non coincidono" in add.passwords.hint.text()
    add.passwords.second.setText(PASSWORD)
    add.role.setCurrentIndex(0)
    assert ok.isEnabled()
    add.accept()
    assert add.user.role == "visualizzatore" and dialog.store.get("vera")
    qr = gui.QrDialog(add.user)
    assert qr.findChildren(gui.QLabel)[1].pixmap() is not None
    # azioni sull'utente selezionato
    monkeypatch.setattr(gui.QMessageBox, "question", lambda *a, **k: gui.QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(gui.QrDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    dialog.refresh_users("vera")
    secret = dialog.store.get("vera").totp_secret
    dialog.change_role()
    dialog.toggle_enabled()
    dialog.new_qr()
    vera = dialog.store.get("vera")
    assert vera.role == "operatore" and not vera.enabled and vera.totp_secret != secret
    assert dialog.enable_button.text() == "Riattiva"
    dialog.remove_user()
    assert dialog.store.get("vera") is None
    # interruttore di plant.yaml
    dialog.enabled_box.setChecked(False)
    assert ConfigFile.load(config.path).section("remote")["enabled"] is False
    assert "disabilitato" in dialog.message_label.text()
    dialog.refresh_audit()
    dialog.timer.stop()
