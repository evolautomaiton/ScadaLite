"""Cartella dei log: lettura e scrittura in plant.yaml, disco, consultazione di log e storico."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from scada_core import log_paths
from scada_core.config import ConfigFile
from scada_core.log_paths import LogSettings, disk_info, log_dir, set_section_value, write_settings

PLANT = """\
# commento iniziale
tags_file: tags.csv

logging:
  level: INFO
  file: ../logs/{component}.log   # un file per componente
  rotation: 10 MB
  retention: 30 days

remote:
  enabled: false             # spento
  audit_file: ../logs/remote_audit.log
"""


def make_config(tmp_path: Path, text: str = PLANT) -> ConfigFile:
    folder = tmp_path / "config"
    folder.mkdir(exist_ok=True)
    (folder / "plant.yaml").write_text(text, encoding="utf-8")
    return ConfigFile.load(folder / "plant.yaml")


def test_default_log_dir(tmp_path):
    config = make_config(tmp_path)
    assert log_dir(config) == tmp_path / "logs"
    assert log_dir(make_config(tmp_path, "tags_file: tags.csv\n")) == tmp_path / "logs"


def test_settings_from_config(tmp_path):
    settings = LogSettings.from_config(make_config(tmp_path))
    assert settings.directory == "../logs"
    assert (settings.level, settings.rotation_mb, settings.retention_days, settings.move_audit) == ("INFO", 10, 30, True)


def test_write_settings_keeps_comments(tmp_path):
    config = make_config(tmp_path)
    target = tmp_path / "D disk" / "SCADA-log"
    write_settings(config.path, LogSettings(str(target), "WARNING", 50, 90, True))
    text = config.path.read_text(encoding="utf-8")
    assert "# commento iniziale" in text and "# un file per componente" in text and "# spento" in text
    data = yaml.safe_load(text)
    assert data["logging"] == {"level": "WARNING", "file": f"{target.as_posix()}/{{component}}.log",
                               "rotation": "50 MB", "retention": "90 days"}
    assert data["remote"]["audit_file"] == f"{target.as_posix()}/remote_audit.log"
    assert data["remote"]["enabled"] is False
    assert log_dir(ConfigFile.load(config.path)) == target
    assert config.path.with_suffix(".yaml.bak").read_text(encoding="utf-8") == PLANT


def test_windows_path_is_quoted():
    text = set_section_value(PLANT, "logging", "file", "D:/SCADA log/{component}.log")
    assert yaml.safe_load(text)["logging"]["file"] == "D:/SCADA log/{component}.log"
    text = set_section_value(text, "logging", "file", "E:\\o'k\\{component}.log")
    assert yaml.safe_load(text)["logging"]["file"] == "E:\\o'k\\{component}.log"


def test_missing_key_and_section_are_added():
    text = set_section_value("logging:\n  level: INFO\n", "logging", "file", "x/{component}.log")
    text = set_section_value(text, "remote", "audit_file", "x/remote_audit.log")
    data = yaml.safe_load(text)
    assert data == {"logging": {"level": "INFO", "file": "x/{component}.log"}, "remote": {"audit_file": "x/remote_audit.log"}}


def test_audit_not_moved_when_unchecked(tmp_path):
    config = make_config(tmp_path)
    write_settings(config.path, LogSettings("/var/log/scada", move_audit=False))
    assert yaml.safe_load(config.path.read_text())["remote"]["audit_file"] == "../logs/remote_audit.log"


def test_disk_info_and_writable(tmp_path):
    info = disk_info(tmp_path / "nuova" / "cartella")
    assert not info.exists and info.free_bytes and info.free_bytes > 0
    assert info.system_disk in (True, False)
    assert log_paths.check_writable(tmp_path / "nuova" / "cartella") == ""
    assert (tmp_path / "nuova" / "cartella").is_dir()


def test_command_line_prints_dir(tmp_path, capsys):
    config = make_config(tmp_path)
    write_settings(config.path, LogSettings(str(tmp_path / "altrove")))
    assert log_paths.main(["-c", str(config.path)]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "altrove")
    assert (tmp_path / "altrove").is_dir()


def test_remote_service_log_follows(tmp_path):
    from web_remote import control

    config = make_config(tmp_path)
    write_settings(config.path, LogSettings(str(tmp_path / "altrove")))
    assert control.service_log(ConfigFile.load(config.path)) == tmp_path / "altrove" / "remote_service.log"


# ---- consultazione (Qt) ----------------------------------------------------------------------
pytest.importorskip("PySide6")

from hmi.history import MemoryHistory  # noqa: E402
from hmi.log_viewer import (  # noqa: E402
    LogSettingsDialog,
    LogViewerDialog,
    filter_lines,
    list_log_files,
    read_tail,
    write_records_csv,
)

LINES = [
    "2026-12-11 10:00:00.000 | INFO     | plc_daemon | avvio",
    "2026-12-11 10:00:01.000 | WARNING  | plc_daemon | PLC lento",
    "2026-12-11 10:00:02.000 | ERROR    | tag_logger | MariaDB non raggiungibile",
    "Traceback (most recent call last):",
    "2026-12-11 10:00:03.000 | DEBUG    | hmi | dettaglio",
]


def test_filter_lines():
    assert filter_lines(LINES) == LINES
    assert filter_lines(LINES, "WARNING") == LINES[1:4]          # il traceback segue l'errore
    assert filter_lines(LINES, "ERROR") == LINES[2:4]
    assert filter_lines(LINES, "", "mariadb") == [LINES[2]]


def test_log_files_and_tail(tmp_path):
    (tmp_path / "daemon.log").write_text("\n".join(LINES), encoding="utf-8")
    (tmp_path / "hmi.console.log").write_text("x\n", encoding="utf-8")
    (tmp_path / "note.txt").write_text("no", encoding="utf-8")
    assert {p.name for p in list_log_files(tmp_path)} == {"daemon.log", "hmi.console.log"}
    text, truncated = read_tail(tmp_path / "daemon.log", max_bytes=80)
    assert truncated and text.splitlines()[-1] == LINES[-1] and len(text.encode()) <= 80


def test_records_and_csv(tmp_path, registry):
    now = datetime.now(timezone.utc)
    history = MemoryHistory({"Tank_Level": [((now - timedelta(minutes=m)).timestamp(), 10.5 + m) for m in range(5)]})
    rows = history.records(["Tank_Level"], now - timedelta(hours=1), now + timedelta(seconds=1), limit=3)
    assert [r[2] for r in rows] == [10.5, 11.5, 12.5]          # dal più recente
    write_records_csv(tmp_path / "s.csv", rows, registry)
    lines = (tmp_path / "s.csv").read_text(encoding="utf-8-sig").splitlines()
    assert lines[0] == "data_ora;tag;valore;unita;qualita"
    assert lines[1].split(";")[1:3] == ["Tank_Level", "10,5"]


def test_viewer_dialog(qapp, tmp_path, registry):
    config = make_config(tmp_path)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "daemon.log").write_text("\n".join(LINES), encoding="utf-8")
    now = datetime.now(timezone.utc)
    history = MemoryHistory({"Tank_Level": [(now.timestamp() - 60, 42.0)]})
    dialog = LogViewerDialog(config, history, registry)
    assert dialog.log_tab.current == tmp_path / "logs" / "daemon.log"
    assert "MariaDB non raggiungibile" in dialog.log_tab.view.toPlainText()
    dialog.log_tab.level.setCurrentIndex(dialog.log_tab.level.findData("ERROR"))
    assert "avvio" not in dialog.log_tab.view.toPlainText()
    dialog.history_tab.show_records(history.records(["Tank_Level"], now - timedelta(hours=1), now))
    assert dialog.history_tab.table.rowCount() == 1 and dialog.history_tab.table.item(0, 2).text() == "42"
    dialog.history_tab.set_tag("Tank_Level")
    assert dialog.history_tab.selected_tags() == ["Tank_Level"]
    dialog.show_view("storico")
    assert dialog.tabs.currentIndex() == 1


def test_viewer_without_history(qapp, tmp_path):
    dialog = LogViewerDialog(make_config(tmp_path), None, None)
    assert not dialog.history_tab.search_button.isEnabled()
    assert "non disponibile" in dialog.history_tab.status.text()


def test_settings_dialog_saves(qapp, tmp_path):
    config = make_config(tmp_path)
    dialog = LogSettingsDialog(config)
    dialog.directory.setText(str(tmp_path / "log-dati"))
    dialog.level.setCurrentText("DEBUG")
    assert "verrà creata" in dialog.info.text()
    dialog.accept()
    assert dialog.result() == dialog.DialogCode.Accepted
    assert log_dir(config) == tmp_path / "log-dati"      # configurazione in memoria aggiornata
    assert config.section("logging")["level"] == "DEBUG"
    assert (tmp_path / "log-dati").is_dir()
