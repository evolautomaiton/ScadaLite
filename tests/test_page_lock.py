"""Pagine protette da password: hash, sblocchi, editor della pagina, HMI locale e accesso remoto."""

from __future__ import annotations

import json

import pytest

from hmi.page_lock import (
    LOCKOUT_S,
    MAX_FAILURES,
    UnlockTracker,
    hash_password,
    is_password_hash,
    verify_password,
)
from hmi.project import HmiProject
from scada_core.errors import ConfigError

from .conftest import CONFIG_DIR
from .test_hmi import bus  # noqa: F401  (fixture)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def fast_hash(password: str) -> str:
    return hash_password(password, iterations=1000)


def test_hash_and_verify() -> None:
    stored = hash_password("1234")
    assert is_password_hash(stored) and "1234" not in stored
    assert verify_password("1234", stored) and not verify_password("1235", stored)
    assert stored != hash_password("1234")              # sale casuale
    assert not verify_password("1234", None) and not verify_password("1234", "rovinato")
    with pytest.raises(ValueError, match="almeno"):
        hash_password("12")


def test_tracker_minutes_after_leaving_and_lockout() -> None:
    clock = Clock()
    tracker = UnlockTracker(clock=clock)
    stored = fast_hash("4321")
    assert not tracker.is_unlocked("p")
    assert tracker.attempt("p", "4321", stored) == "" and tracker.is_unlocked("p")
    clock.t += 3600
    assert tracker.is_unlocked("p")                  # aperta: resta sbloccata
    tracker.left("p", 5)
    clock.t += 299
    assert tracker.is_unlocked("p")
    clock.t += 2
    assert not tracker.is_unlocked("p")              # 5 minuti dopo l'uscita
    tracker.attempt("p", "4321", stored)
    tracker.left("p", 0)
    assert not tracker.is_unlocked("p")              # 0 = chiedi ogni volta
    for _ in range(MAX_FAILURES - 1):
        assert tracker.attempt("p", "0000", stored) == "password errata"
    assert "troppi tentativi" in tracker.attempt("p", "0000", stored)
    assert "troppi tentativi" in tracker.attempt("p", "4321", stored)   # anche quella giusta, per ora
    clock.t += LOCKOUT_S + 1
    assert tracker.attempt("p", "4321", stored) == ""
    tracker.lock_all()
    assert not tracker.is_unlocked("p")


def protected_project(tmp_path, minutes: int = 0) -> HmiProject:  # type: ignore[no-untyped-def]
    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    page = project.page("serbatoio")
    page.password, page.lock_minutes = fast_hash("2468"), minutes
    project.path = tmp_path / "p.json"
    return project


def test_project_roundtrip_and_plain_password_refused(tmp_path) -> None:  # type: ignore[no-untyped-def]
    project = protected_project(tmp_path, 7)
    project.edit_password = fast_hash("abcd")
    project.save()
    data = json.loads(project.path.read_text())
    page = next(p for p in data["pages"] if p["id"] == "serbatoio")
    assert is_password_hash(page["password"]) and page["lock_minutes"] == 7
    assert "password" not in next(p for p in data["pages"] if p["id"] == "motore")
    again = HmiProject.load(project.path)
    assert again.page("serbatoio").protected and again.page("serbatoio").lock_minutes == 7
    assert verify_password("abcd", again.edit_password)
    page["password"] = "2468"                          # scritta in chiaro nel file: rifiutata
    project.path.write_text(json.dumps(data))
    with pytest.raises(ConfigError, match="impostata dall'HMI"):
        HmiProject.load(project.path)


def test_page_dialog_sets_and_keeps_password(qapp, tmp_path) -> None:  # type: ignore[no-untyped-def]
    from hmi.editor import PageDialog

    project = HmiProject.load(CONFIG_DIR / "hmi_project.json")
    page = project.page("motore")
    dialog = PageDialog(page, project.canvas, tmp_path, project=project)
    assert not dialog.protect_check.isChecked() and not dialog.password_edit.isEnabled()
    dialog.protect_check.setChecked(True)
    assert dialog.protection_error() == "Inserire la password della pagina"
    dialog.password_edit.setText("1357")
    dialog.password_confirm.setText("1358")
    assert "non coincidono" in dialog.protection_error()
    dialog.password_confirm.setText("1357")
    dialog.lock_spin.setValue(0)
    assert dialog.apply()
    assert verify_password("1357", page.password) and page.lock_minutes == 0
    stored = page.password
    dialog = PageDialog(page, project.canvas, tmp_path, project=project)   # riaperta: password vuota = invariata
    assert dialog.protect_check.isChecked() and dialog.protection_error() == ""
    assert not dialog.apply() and page.password == stored
    dialog.protect_check.setChecked(False)
    assert dialog.apply() and page.password is None


# ---- HMI locale -----------------------------------------------------------------------------------
def make_window(bus, registry, project):  # type: ignore[no-untyped-def]
    from hmi.main_window import MainWindow

    window = MainWindow(bus, registry, project)
    window.unlocks.clock = Clock()
    return window


def test_hmi_protected_page_shows_lock_screen(qapp, bus, registry, tmp_path) -> None:  # type: ignore[no-untyped-def]
    project = protected_project(tmp_path, minutes=5)
    window = make_window(bus, registry, project)
    index = next(i for i, c in enumerate(window.canvases) if c.page.id == "serbatoio")
    assert window.tabs.tabText(index).startswith("🔒")
    window.show_page("serbatoio")
    host = window.host(window.canvases[index])
    assert host.locked and host.currentWidget() is host.lock_screen
    host.lock_screen.password.setText("1111")
    host.lock_screen.submit()
    assert host.locked and "errata" in host.lock_screen.error.text()
    host.lock_screen.press("2"), host.lock_screen.press("4"), host.lock_screen.press("6"), host.lock_screen.press("8")
    host.lock_screen.submit()
    assert not host.locked and host.currentWidget() is not host.lock_screen
    window.show_page("motore")
    window.unlocks.clock.t += 60
    window.show_page("serbatoio")
    assert not host.locked                              # entro 5 minuti dall'uscita
    window.show_page("motore")
    window.unlocks.clock.t += 301
    window.show_page("serbatoio")
    assert host.locked
    window.unlocks.unlock("serbatoio")
    window._on_tab_changed()
    window.lock_pages()                                  # Ctrl+L
    assert host.locked
    window.set_edit_mode(True)                           # in modifica si vede tutto
    assert not host.locked
    window.set_edit_mode(False)
    assert host.locked


def test_hmi_open_macro_runs_after_unlock(qapp, bus, registry, tmp_path) -> None:  # type: ignore[no-untyped-def]
    project = protected_project(tmp_path)
    window = make_window(bus, registry, project)
    shown = []
    window.macro_engine.page_shown = lambda page_id: shown.append(page_id)  # type: ignore[method-assign]
    window.show_page("serbatoio")
    assert shown[-1] is None
    canvas = next(c for c in window.canvases if c.page.id == "serbatoio")
    window._unlock_from_screen(canvas, "2468")
    assert shown[-1] == "serbatoio"


def test_hmi_edit_password_and_protected_popup(qapp, bus, registry, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from hmi.page_lock_ui import PasswordDialog

    project = protected_project(tmp_path)
    project.edit_password = fast_hash("abcd")
    project.page("serbatoio").popup = True
    window = make_window(bus, registry, project)
    answers = ["sbagliata", "abcd"]
    monkeypatch.setattr(PasswordDialog, "exec", lambda self: (
        PasswordDialog.Accepted if not self.check(answers.pop(0)) else PasswordDialog.Rejected))
    window.edit_action.setChecked(True)
    window.set_edit_mode(True)
    assert not window.edit_mode                          # password sbagliata
    window.edit_action.setChecked(True)
    window.set_edit_mode(True)
    assert window.edit_mode
    window.set_edit_mode(False)
    answers[:] = ["0000"]
    assert not window.open_popup("serbatoio") and not window.popups
    answers[:] = ["2468"]
    assert window.open_popup("serbatoio") and window.popups


# ---- accesso remoto -------------------------------------------------------------------------------
@pytest.fixture
def remote(qapp, registry, tmp_path):  # type: ignore[no-untyped-def]
    from hmi.tag_bus import TagBus
    from web_remote.backend import Backend
    from web_remote.security import AuditLog

    from .test_hmi import Recorder

    project = protected_project(tmp_path, minutes=0)
    path = project.save(tmp_path / "progetto.json")
    backend = Backend(TagBus(Recorder()), registry, path, AuditLog(tmp_path / "audit.log"))
    backend.audit_path = tmp_path / "audit.log"
    yield backend
    for client in list(backend.clients):
        backend.detach(client)


def test_remote_protected_page(remote) -> None:  # type: ignore[no-untyped-def]
    from web_remote.backend import CommandError

    from .test_remote_backend import session

    page = next(p for p in remote.payload["pages"] if p["id"] == "serbatoio")
    assert page["locked"] and page["widgets"] == [] and page["background_image"] == ""
    assert "pbkdf2" not in json.dumps(remote.payload)
    client = remote.attach(session(), lambda _m: None)
    command = {"action": "set", "page": "serbatoio", "widget": "in_recipe", "value": 3}
    with pytest.raises(CommandError, match="pagina protetta"):
        client.handle(command)
    with pytest.raises(CommandError, match="password richiesta"):      # verifica silenziosa: non conta
        client.handle({"action": "unlock", "page": "serbatoio", "password": ""})
    with pytest.raises(CommandError, match="password errata"):
        client.handle({"action": "unlock", "page": "serbatoio", "password": "1111"})
    result = client.handle({"action": "unlock", "page": "serbatoio", "password": "2468"})
    assert result["page"]["widgets"] and not result["page"]["locked"]
    client.handle(command)
    assert remote.bus._writer.writes[-1] == ("Recipe_Number", 3)
    other = remote.attach(session("visualizzatore"), lambda _m: None)  # ogni utente sblocca per sé
    with pytest.raises(CommandError, match="password richiesta"):
        other.handle({"action": "unlock", "page": "serbatoio", "password": ""})
    client.handle({"action": "page_left", "page": "serbatoio"})       # lock_minutes 0: subito ribloccata
    with pytest.raises(CommandError, match="pagina protetta"):
        client.handle(command)
    audit = remote.audit_path.read_text()
    assert '"page_unlock"' in audit and '"ok": false' in audit and '"ok": true' in audit
