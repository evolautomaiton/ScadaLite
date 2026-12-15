"""Inserimento testo: oggetto HMI, tastiera a schermo e comando dall'accesso remoto."""

from __future__ import annotations

import pytest

from scada_core.errors import TagValueError
from scada_core.models import DataType, TagDefinition
from scada_core.registry import TagRegistry

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit  # noqa: E402

from hmi.keypad import TextKeyboard  # noqa: E402
from hmi.widgets import WIDGET_TYPES  # noqa: E402
from hmi.widgets.text_input import TextInputWidget, check_text  # noqa: E402

from .test_hmi import make, publish  # noqa: E402


@pytest.fixture
def text_registry(registry):   # Batch_Code (String scrivibile) è nella tabella d'esempio
    return TagRegistry([
        *registry,
        TagDefinition("Batch_Info", "ns=3;s=Info", DataType.STRING, description="Sola lettura"),
    ])


@pytest.fixture
def bus(qapp):
    from hmi.tag_bus import TagBus

    from .test_hmi import Recorder

    return TagBus(Recorder())


def _release():
    return QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(5, 5), QPointF(5, 5), Qt.MouseButton.LeftButton,
                       Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)


# ---- validazione ---------------------------------------------------------------------------
def test_check_text():
    assert check_text("Lotto 12 è ok") == "Lotto 12 è ok"
    assert check_text(None) == "" and check_text(12) == "12"
    assert check_text("abc", 3) == "abc"
    with pytest.raises(TagValueError, match="troppo lungo"):
        check_text("abcd", 3)
    for bad in ("riga\nnuova", "a\tb", "\x00"):
        with pytest.raises(TagValueError, match="non ammessi"):
            check_text(bad)


def test_registered_and_accepts_only_string_tags(text_registry):
    assert WIDGET_TYPES["text_input"] is TextInputWidget
    assert TextInputWidget.tag_problem(text_registry.get("Batch_Code")) == ""
    assert "tag String" in TextInputWidget.tag_problem(text_registry.get("Speed_Setpoint"))
    assert "non è scrivibile" in TextInputWidget.tag_problem(text_registry.get("Batch_Info"))


# ---- tastiera ----------------------------------------------------------------------------------
def test_keyboard_keys(qapp):
    keyboard = TextKeyboard("Codice", "AB", max_length=6)
    for row, column in ((1, 0), (1, 10)):        # q, è
        keyboard.char_buttons[row][column].click()
    assert keyboard.text == "ABqè"
    keyboard.press("⇧")
    keyboard.char_buttons[2][0].click()          # A maiuscola
    keyboard.press("Spazio")
    assert keyboard.text == "ABqèA "
    keyboard.insert("x")                         # oltre la lunghezza massima: ignorato
    assert keyboard.text == "ABqèA "
    keyboard.press("⌫")
    keyboard.press("?123")
    assert not keyboard.shift_button.isEnabled()
    keyboard.char_buttons[1][0].click()          # !
    assert keyboard.text == "ABqèA!"
    assert keyboard.char_buttons[1][5].text() == "&&"   # & non diventa un acceleratore
    keyboard.press("C")
    assert keyboard.text == ""
    assert "massimo 6 caratteri" in keyboard.hint_label.text()


def test_keyboard_physical_keys_and_validation(qapp):
    keyboard = TextKeyboard("Codice", validate=lambda t: "serve un testo" if not t else None)
    for text in ("C", "i", "à", " "):                # «C» è una lettera, non «cancella tutto»
        QApplication.sendEvent(keyboard, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_unknown, Qt.KeyboardModifier.NoModifier, text))
    assert keyboard.text == "Cià "
    QApplication.sendEvent(keyboard, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier))
    QApplication.sendEvent(keyboard, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier))
    assert keyboard.text == ""
    assert not keyboard.confirm() and keyboard.error_label.text() == "serve un testo"
    keyboard.insert("x")
    assert keyboard.error_label.isHidden() and keyboard.confirm()


def test_keyboard_password_and_long_text(qapp):
    secret = TextKeyboard("PIN", "4711", password=True)
    assert secret.display.text() == "••••▏" and secret.display.toolTip() == ""
    long_text = "x" * 300
    keyboard = TextKeyboard("Nota", long_text)
    keyboard.show()
    QApplication.processEvents()
    assert keyboard.width() < 1200                  # il testo lungo non allarga la finestra
    assert keyboard.display.text().startswith("…") and keyboard.display.text().endswith("x▏")
    keyboard.close()


# ---- oggetto -------------------------------------------------------------------------------------
def test_widget_shows_tag_value_and_props(bus, text_registry):
    widget = make(bus, text_registry, "text_input", "Batch_Code", max_length=12, placeholder="codice",
                  font_size=24, bold=True, color="#ff0000", align="center")
    publish(bus, "Batch_Code", "L-42")
    assert widget.editor.text() == "L-42" and widget.editor.maxLength() == 12
    assert widget.editor.placeholderText() == "codice"
    assert widget.editor.alignment() & Qt.AlignmentFlag.AlignHCenter
    css = widget.editor.styleSheet()
    assert "font-size:24px" in css and "bold" in css and "#ff0000" in css
    secret = make(bus, text_registry, "text_input", "Batch_Code", password=True)
    assert secret.editor.echoMode() == QLineEdit.EchoMode.Password


def test_widget_keyboard_writes(bus, text_registry, monkeypatch):
    writes = bus._writer.writes
    widget = make(bus, text_registry, "text_input", "Batch_Code", max_length=8)
    publish(bus, "Batch_Code", "OLD")
    assert widget.keyboard and widget.editor.isReadOnly() and widget.send_button.isHidden()
    keyboard = widget.make_keyboard()
    assert keyboard.text == "OLD" and keyboard.max_length == 8

    def fake_exec(self):
        self.press("C")
        self.insert("NEW-1")
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(TextKeyboard, "exec", fake_exec)
    QApplication.sendEvent(widget.editor, _release())               # tocco sul campo
    assert writes[-1] == ("Batch_Code", "NEW-1") and widget.editor.text() == "NEW-1"
    monkeypatch.setattr(TextKeyboard, "exec", lambda self: QDialog.DialogCode.Rejected)
    count = len(writes)
    assert not widget.open_keyboard() and len(writes) == count     # Annulla: niente scritture


def test_widget_typed_without_keyboard(bus, text_registry):
    writes = bus._writer.writes
    widget = make(bus, text_registry, "text_input", "Batch_Code", keyboard=False, max_length=4)
    assert not widget.editor.isReadOnly() and not widget.send_button.isHidden()
    widget.editor.setText("ABCD")
    assert widget.submit() and writes[-1] == ("Batch_Code", "ABCD")
    widget.editor.setMaxLength(32767)                               # supera il limite del campo
    widget.editor.setText("ABCDE")
    assert not widget.submit() and "troppo lungo" in widget.error
    widget.editor.setText("")
    assert widget.submit() and writes[-1] == ("Batch_Code", "")       # il testo vuoto è ammesso


def test_widget_read_only_tag_and_edit_mode(bus, text_registry):
    writes = bus._writer.writes
    widget = make(bus, text_registry, "text_input", "Batch_Info")
    assert widget.editor.isReadOnly() and not widget.can_write and not widget.open_keyboard()
    assert writes == []


# ---- accesso remoto ------------------------------------------------------------------------------
@pytest.fixture
def remote(qapp, text_registry, tmp_path):
    from hmi.tag_bus import TagBus
    from web_remote.backend import Backend
    from web_remote.security import AuditLog

    from .test_hmi import Recorder
    from .test_popup import popup_project

    project = popup_project()
    page = project.page("motore")
    for spec in ({"id": "in_lotto5", "type": "text_input", "tag": "Batch_Code", "x": 0, "y": 0, "props": {"max_length": 5}},
                 {"id": "in_info", "type": "text_input", "tag": "Batch_Info", "x": 0, "y": 60}):
        page.widgets.append(page.widgets[0].__class__.from_dict(spec, "t"))
    path = project.save(tmp_path / "progetto.json")
    backend = Backend(TagBus(Recorder()), text_registry, path, AuditLog(tmp_path / "audit.log"), broadcast=lambda _m: None)
    yield backend
    for client in list(backend.clients):
        backend.detach(client)


def test_remote_text_input(remote):
    from web_remote.backend import CommandError

    from .test_remote_backend import session

    writes = remote.bus._writer.writes
    client = remote.attach(session(), lambda _m: None)
    assert client.handle({"action": "set", "page": "motore", "widget": "in_lotto5", "value": "L-7è"}) == {"ok": True}
    assert writes[-1] == ("Batch_Code", "L-7è")
    for value, error in (("ABCDEF", "troppo lungo"), ("a\nb", "non ammessi"), (12, "atteso un testo")):
        with pytest.raises(CommandError, match=error):
            client.handle({"action": "set", "page": "motore", "widget": "in_lotto5", "value": value})
    with pytest.raises(CommandError, match="scrivibile"):
        client.handle({"action": "set", "page": "motore", "widget": "in_info", "value": "x"})
    viewer = remote.attach(session("visualizzatore"), lambda _m: None)
    with pytest.raises(CommandError, match="solo visualizzare"):
        viewer.handle({"action": "set", "page": "motore", "widget": "in_lotto5", "value": "x"})
    assert writes == [("Batch_Code", "L-7è")]
